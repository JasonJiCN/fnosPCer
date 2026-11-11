"""SFTP 后端：基于 SSH，支持真正的随机写入续传（上传/下载均可断点续传）。"""

from __future__ import annotations

import posixpath
import socket
import stat
import threading
from typing import Iterator

import paramiko

from ..models import Connection, RemoteEntry
from .base import (
    AuthError,
    StorageBackend,
    StorageError,
    TransferAborted,
    UploadHandle,
    normalize_path,
)

CHUNK = 256 * 1024


class SftpBackend(StorageBackend):
    def __init__(self, connection: Connection) -> None:
        super().__init__(connection)
        self._ssh: paramiko.SSHClient | None = None
        self._sftp: paramiko.SFTPClient | None = None
        self._lock = threading.RLock()
        self._known_dirs: set[str] = {"/"}

    # -- 生命周期 -------------------------------------------------
    def connect(self) -> None:
        with self._lock:
            if self._sftp is not None:
                return
            ssh = paramiko.SSHClient()
            ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            try:
                ssh.connect(
                    hostname=self.connection.host,
                    port=int(self.connection.port),
                    username=self.connection.username,
                    password=self.connection.password,
                    timeout=15,
                    banner_timeout=20,
                    auth_timeout=20,
                    look_for_keys=False,
                    allow_agent=False,
                )
            except paramiko.AuthenticationException as exc:
                raise AuthError("用户名或密码错误") from exc
            except (paramiko.SSHException, socket.error, OSError) as exc:
                raise StorageError(f"无法连接 SFTP 服务器：{exc}") from exc
            try:
                self._ssh = ssh
                self._sftp = ssh.open_sftp()
            except (paramiko.SSHException, socket.error) as exc:
                ssh.close()
                raise StorageError(f"无法建立 SFTP 通道：{exc}") from exc

    @property
    def sftp(self) -> paramiko.SFTPClient:
        if self._sftp is None:
            self.connect()
        assert self._sftp is not None
        return self._sftp

    @property
    def initial_path(self) -> str:
        return normalize_path(self.connection.root or "/")

    def close(self) -> None:
        with self._lock:
            if self._sftp is not None:
                try:
                    self._sftp.close()
                except Exception:
                    pass
                self._sftp = None
            if self._ssh is not None:
                try:
                    self._ssh.close()
                except Exception:
                    pass
                self._ssh = None

    # -- 浏览 -----------------------------------------------------
    def list_dir(self, path: str) -> list[RemoteEntry]:
        target = normalize_path(path)
        try:
            attrs = self.sftp.listdir_attr(target)
        except FileNotFoundError as exc:
            raise StorageError("路径不存在") from exc
        except PermissionError as exc:
            raise StorageError("没有访问权限") from exc
        except (paramiko.SSHException, OSError) as exc:
            raise StorageError(f"读取目录失败：{exc}") from exc

        entries: list[RemoteEntry] = []
        for attr in attrs:
            name = attr.filename
            if name in (".", ".."):
                continue
            item_path = posixpath.join(target, name)
            mode = attr.st_mode or 0
            is_dir = stat.S_ISDIR(mode)
            if stat.S_ISLNK(mode):
                try:
                    is_dir = stat.S_ISDIR(self.sftp.stat(item_path).st_mode or 0)
                except OSError:
                    is_dir = False
            entries.append(
                RemoteEntry(
                    name=name,
                    path=item_path,
                    is_dir=is_dir,
                    size=0 if is_dir else int(attr.st_size or 0),
                    mtime=float(attr.st_mtime or 0),
                )
            )
        entries.sort(key=lambda e: (not e.is_dir, e.name.lower()))
        return entries

    def stat(self, path: str) -> RemoteEntry | None:
        target = normalize_path(path)
        try:
            attr = self.sftp.stat(target)
        except FileNotFoundError:
            return None
        except (paramiko.SSHException, OSError) as exc:
            raise StorageError(f"读取文件信息失败：{exc}") from exc
        is_dir = stat.S_ISDIR(attr.st_mode or 0)
        return RemoteEntry(
            name=posixpath.basename(target) or "/",
            path=target,
            is_dir=is_dir,
            size=0 if is_dir else int(attr.st_size or 0),
            mtime=float(attr.st_mtime or 0),
        )

    def size(self, path: str) -> int:
        entry = self.stat(path)
        if entry is None:
            raise StorageError("远程文件不存在")
        if entry.is_dir:
            raise StorageError("目标是文件夹，无法作为文件传输")
        return entry.size

    # -- 下载 -----------------------------------------------------
    def iter_range(self, path: str, start: int, end: int) -> Iterator[bytes]:
        if end <= start:
            return
        try:
            remote = self.sftp.file(normalize_path(path), "rb")
        except (paramiko.SSHException, OSError) as exc:
            raise StorageError(f"打开远程文件失败：{exc}") from exc
        try:
            remote.seek(start)
            remaining = end - start
            while remaining > 0:
                data = remote.read(min(CHUNK, remaining))
                if not data:
                    break
                remaining -= len(data)
                yield data
        except (paramiko.SSHException, OSError) as exc:
            raise StorageError(f"读取远程文件失败：{exc}") from exc
        finally:
            try:
                remote.close()
            except Exception:
                pass

    # -- 上传 -----------------------------------------------------
    def open_upload(self, remote_tmp_path: str, final_path: str, total: int) -> UploadHandle:
        tmp = normalize_path(remote_tmp_path)
        self.mkdirs(posixpath.dirname(tmp))
        return _SftpUpload(self, tmp, normalize_path(final_path), total)

    def upload_stream(self, local_path: str, remote_tmp_path: str, total: int, progress, stopped) -> None:
        tmp = normalize_path(remote_tmp_path)
        self.mkdirs(posixpath.dirname(tmp))
        sent = 0
        try:
            with open(local_path, "rb") as source, self.sftp.file(tmp, "wb") as target:
                while True:
                    if stopped():
                        raise TransferAborted("传输已取消")
                    data = source.read(1024 * 1024)
                    if not data:
                        break
                    target.write(data)
                    sent += len(data)
                    progress(sent)
                target.flush()
        except TransferAborted:
            raise
        except (paramiko.SSHException, OSError) as exc:
            raise StorageError(f"上传失败：{exc}") from exc

    def mkdirs(self, path: str) -> None:
        target = normalize_path(path)
        if target == "/":
            return
        current = ""
        for part in [p for p in target.split("/") if p]:
            current += "/" + part
            if current in self._known_dirs:
                continue
            try:
                self.sftp.stat(current)
                self._known_dirs.add(current)
            except FileNotFoundError:
                try:
                    self.sftp.mkdir(current)
                    self._known_dirs.add(current)
                except (paramiko.SSHException, OSError) as exc:
                    if not self.exists(current):
                        raise StorageError(f"创建远程目录失败：{exc}") from exc
                    self._known_dirs.add(current)
            except (paramiko.SSHException, OSError):
                pass

    def move(self, src: str, dst: str) -> None:
        src, dst = normalize_path(src), normalize_path(dst)
        try:
            if hasattr(self.sftp, "posix_rename"):
                self.sftp.posix_rename(src, dst)
                return
        except (paramiko.SSHException, OSError):
            pass
        try:
            if self.exists(dst):
                self.sftp.remove(dst)
            self.sftp.rename(src, dst)
        except (paramiko.SSHException, OSError) as exc:
            raise StorageError(f"重命名失败：{exc}") from exc

    def delete(self, path: str, recursive: bool = False) -> None:
        target = normalize_path(path)
        try:
            entry = self.stat(target)
            if entry is not None and entry.is_dir:
                if not recursive:
                    raise StorageError("目标是文件夹，请确认后删除")
                self._rmtree(target)
            else:
                self.sftp.remove(target)
        except FileNotFoundError:
            pass
        except StorageError:
            raise
        except (paramiko.SSHException, OSError) as exc:
            raise StorageError(f"删除失败：{exc}") from exc

    def _rmtree(self, path: str) -> None:
        for attr in self.sftp.listdir_attr(path):
            child = posixpath.join(path, attr.filename)
            if stat.S_ISDIR(attr.st_mode or 0):
                self._rmtree(child)
            else:
                self.sftp.remove(child)
        self.sftp.rmdir(path)


class _SftpUpload(UploadHandle):
    def __init__(self, backend: SftpBackend, tmp_path: str, final_path: str, total: int) -> None:
        self.backend = backend
        self.tmp_path = tmp_path
        self.final_path = final_path
        self.total = total
        self.offset = 0
        self._closed = False
        existing = backend.stat(tmp_path)
        if existing is not None and not existing.is_dir:
            self.offset = existing.size
            self._fh = backend.sftp.file(tmp_path, "r+b")
        else:
            self._fh = backend.sftp.file(tmp_path, "wb")
        self._fh.set_pipelined(True)
        self._fh.seek(self.offset)

    def write(self, data: bytes) -> None:
        if not data:
            return
        self._fh.seek(self.offset)
        self._fh.write(data)
        self.offset += len(data)

    def sync(self) -> None:
        try:
            self._fh.flush()
        except (paramiko.SSHException, OSError) as exc:
            raise StorageError(f"上传数据失败：{exc}") from exc

    def commit(self) -> None:
        self._close_handle()
        entry = self.backend.stat(self.tmp_path)
        if entry is None:
            raise StorageError("上传的临时文件丢失")
        if entry.size != self.total:
            raise StorageError(
                f"上传数据不完整（服务器 {entry.size} 字节，本地 {self.total} 字节）"
            )
        self.backend.move(self.tmp_path, self.final_path)

    def close(self) -> None:
        self._close_handle()

    def _close_handle(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._fh.close()
        except Exception:
            pass

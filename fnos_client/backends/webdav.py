"""WebDAV 后端：基于 HTTP，天然支持 Range 断点续传与分段并发下载。"""

from __future__ import annotations

import posixpath
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from typing import Iterator, Tuple
from urllib.parse import quote, unquote, urlparse

import requests

from ..models import Connection, RemoteEntry
from .base import (
    AuthError,
    ResumeUnsupported,
    StorageBackend,
    StorageError,
    TransferAborted,
    UploadHandle,
    normalize_path,
)

DAV = "{DAV:}"
PROPFIND_BODY = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<d:propfind xmlns:d="DAV:"><d:prop>'
    "<d:displayname/><d:getcontentlength/><d:getlastmodified/>"
    "<d:resourcetype/><d:getcontenttype/>"
    "</d:prop></d:propfind>"
)


class WebDavBackend(StorageBackend):
    def __init__(self, connection: Connection) -> None:
        super().__init__(connection)
        root = (connection.root or "/").strip()
        root = "/" + root.strip("/") if root.strip("/") else ""
        self.prefix = root
        self.base = connection.base_url().rstrip("/")
        self.timeout: Tuple[int, int] = (10, 60)
        self.session = requests.Session()
        self.session.auth = (connection.username, connection.password)
        self.session.headers.update({"User-Agent": "fnosPCer/0.1", "Accept": "*/*"})
        self._known_dirs: set[str] = {"/"}

    # -- 基础 -----------------------------------------------------
    def _url(self, path: str) -> str:
        return self.base + self.prefix + quote(normalize_path(path), safe="/")

    def _href_to_path(self, href: str) -> str:
        raw = unquote(urlparse(href).path)
        if self.prefix:
            if raw == self.prefix:
                raw = "/"
            elif raw.startswith(self.prefix + "/"):
                raw = raw[len(self.prefix):]
        path = normalize_path(raw or "/")
        if path != "/":
            path = path.rstrip("/")
        return path

    def _check(self, response: requests.Response, action: str) -> None:
        if response.status_code in (401, 403):
            raise AuthError("认证失败，请检查用户名和密码")
        if response.status_code >= 400 and response.status_code not in (404,):
            raise StorageError(f"{action}失败（HTTP {response.status_code}）")

    # -- 生命周期 -------------------------------------------------
    def connect(self) -> None:
        self.list_dir("/")

    @property
    def initial_path(self) -> str:
        return "/"

    def close(self) -> None:
        try:
            self.session.close()
        except Exception:
            pass

    # -- 浏览 -----------------------------------------------------
    def _propfind(self, path: str, depth: int) -> list[dict]:
        try:
            response = self.session.request(
                "PROPFIND",
                self._url(path),
                data=PROPFIND_BODY.encode("utf-8"),
                headers={"Depth": str(depth), "Content-Type": "application/xml; charset=utf-8"},
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise StorageError(f"连接服务器失败：{exc}") from exc
        self._check(response, "读取目录")
        if response.status_code == 404:
            raise StorageError("路径不存在")
        if response.status_code not in (200, 207):
            raise StorageError(f"服务器返回异常状态：HTTP {response.status_code}")
        try:
            root = ET.fromstring(response.content)
        except ET.ParseError as exc:
            raise StorageError(f"无法解析服务器响应：{exc}") from exc

        result: list[dict] = []
        for node in root.findall(DAV + "response"):
            href = node.findtext(DAV + "href")
            if not href:
                continue
            prop = None
            for propstat in node.findall(DAV + "propstat"):
                status = propstat.findtext(DAV + "status") or ""
                if "200" in status:
                    prop = propstat.find(DAV + "prop")
                    break
            if prop is None:
                prop = node.find(DAV + "prop")
            if prop is None:
                continue
            rtype = prop.find(DAV + "resourcetype")
            is_dir = rtype is not None and rtype.find(DAV + "collection") is not None
            try:
                size = int(prop.findtext(DAV + "getcontentlength") or 0)
            except ValueError:
                size = 0
            mtime = 0.0
            raw_date = prop.findtext(DAV + "getlastmodified")
            if raw_date:
                try:
                    mtime = parsedate_to_datetime(raw_date).timestamp()
                except (TypeError, ValueError):
                    mtime = 0.0
            item_path = self._href_to_path(href)
            result.append(
                {
                    "path": item_path,
                    "name": posixpath.basename(item_path) or "/",
                    "is_dir": is_dir,
                    "size": size,
                    "mtime": mtime,
                }
            )
        return result

    def list_dir(self, path: str) -> list[RemoteEntry]:
        target = normalize_path(path)
        entries = []
        for item in self._propfind(target, 1):
            if item["path"] == target:
                continue
            entries.append(
                RemoteEntry(
                    name=item["name"],
                    path=item["path"],
                    is_dir=item["is_dir"],
                    size=item["size"],
                    mtime=item["mtime"],
                )
            )
        entries.sort(key=lambda e: (not e.is_dir, e.name.lower()))
        return entries

    def stat(self, path: str) -> RemoteEntry | None:
        target = normalize_path(path)
        try:
            items = self._propfind(target, 0)
        except StorageError as exc:
            if "不存在" in str(exc):
                return None
            raise
        for item in items:
            if item["path"] == target:
                return RemoteEntry(
                    name=item["name"],
                    path=item["path"],
                    is_dir=item["is_dir"],
                    size=item["size"],
                    mtime=item["mtime"],
                )
        return None

    def size(self, path: str) -> int:
        entry = self.stat(path)
        if entry is None:
            raise StorageError("远程文件不存在")
        if entry.is_dir:
            raise StorageError("目标是文件夹，无法作为文件传输")
        return entry.size

    def size_or_zero(self, path: str) -> int:
        try:
            return self.size(path)
        except StorageError:
            return 0

    # -- 下载 -----------------------------------------------------
    def probe_range(self, path: str) -> bool:
        try:
            response = self.session.get(
                self._url(path), headers={"Range": "bytes=0-0"}, stream=True, timeout=self.timeout
            )
            supported = response.status_code == 206
            response.close()
            return supported
        except requests.RequestException:
            return False

    def iter_range(self, path: str, start: int, end: int) -> Iterator[bytes]:
        if end <= start:
            return
        headers = {"Range": f"bytes={start}-{end - 1}"}
        try:
            with self.session.get(
                self._url(path), headers=headers, stream=True, timeout=self.timeout
            ) as response:
                if response.status_code in (401, 403):
                    raise AuthError("认证失败，请检查用户名和密码")
                if response.status_code == 416:
                    raise StorageError("文件大小已变化，请重试")
                if response.status_code == 200 and start > 0:
                    raise ResumeUnsupported("服务器不支持断点续传")
                if response.status_code not in (200, 206):
                    raise StorageError(f"下载失败（HTTP {response.status_code}）")
                for chunk in response.iter_content(chunk_size=256 * 1024):
                    if chunk:
                        yield chunk
        except requests.RequestException as exc:
            raise StorageError(f"网络错误：{exc}") from exc

    # -- 上传 -----------------------------------------------------
    def open_upload(self, remote_tmp_path: str, final_path: str, total: int) -> UploadHandle:
        return _WebDavUpload(self, remote_tmp_path, final_path, total)

    def upload_stream(self, local_path: str, remote_tmp_path: str, total: int, progress, stopped) -> None:
        reader = _ProgressReader(local_path, total, progress, stopped)
        try:
            response = self.session.put(
                self._url(remote_tmp_path),
                data=reader,
                headers={
                    "Content-Length": str(total),
                    "Content-Type": "application/octet-stream",
                },
                timeout=(10, 120),
            )
        except TransferAborted:
            raise
        except requests.RequestException as exc:
            raise StorageError(f"网络错误：{exc}") from exc
        finally:
            reader.close()
        if response.status_code >= 400:
            raise StorageError(f"上传失败（HTTP {response.status_code}）")

    def mkdirs(self, path: str) -> None:
        target = normalize_path(path)
        if target == "/":
            return
        current = ""
        for part in [p for p in target.split("/") if p]:
            current += "/" + part
            if current in self._known_dirs:
                continue
            response = self.session.request("MKCOL", self._url(current), timeout=self.timeout)
            if response.status_code < 400 or response.status_code in (301, 405):
                self._known_dirs.add(current)
                continue
            # 并发创建时服务器可能返回 5xx，只要目录最终存在即可
            if self.exists(current):
                self._known_dirs.add(current)
                continue
            raise StorageError(f"创建目录失败（HTTP {response.status_code}）")

    def move(self, src: str, dst: str) -> None:
        response = self.session.request(
            "MOVE",
            self._url(src),
            headers={"Destination": self._url(dst), "Overwrite": "T"},
            timeout=self.timeout,
        )
        if response.status_code >= 400:
            raise StorageError(f"重命名失败（HTTP {response.status_code}）")

    def delete(self, path: str, recursive: bool = False) -> None:
        # WebDAV 对集合的 DELETE 本身就是递归删除
        response = self.session.delete(self._url(path), timeout=self.timeout)
        if response.status_code >= 400 and response.status_code != 404:
            raise StorageError(f"删除失败（HTTP {response.status_code}）")


class _WebDavUpload(UploadHandle):
    """通过 Content-Range 的分片 PUT 实现续传；服务器不支持时抛 ResumeUnsupported。"""

    def __init__(self, backend: WebDavBackend, tmp_path: str, final_path: str, total: int) -> None:
        self.backend = backend
        self.tmp_path = normalize_path(tmp_path)
        self.final_path = normalize_path(final_path)
        self.total = total
        self.offset = backend.size_or_zero(self.tmp_path)

    def write(self, data: bytes) -> None:
        if not data:
            return
        start = self.offset
        end = start + len(data) - 1
        headers = {
            "Content-Range": f"bytes {start}-{end}/{self.total}",
            "Content-Type": "application/octet-stream",
        }
        try:
            response = self.backend.session.put(
                self.backend._url(self.tmp_path), data=data, headers=headers, timeout=(10, 120)
            )
        except requests.RequestException as exc:
            raise StorageError(f"网络错误：{exc}") from exc
        if response.status_code >= 400:
            if response.status_code in (400, 405, 411, 416, 501):
                raise ResumeUnsupported(
                    f"服务器不支持分片上传（HTTP {response.status_code}）"
                )
            raise StorageError(f"上传失败（HTTP {response.status_code}）")
        self.offset = start + len(data)

    def sync(self) -> None:
        actual = self.backend.size_or_zero(self.tmp_path)
        if actual != self.offset:
            raise ResumeUnsupported("服务器不支持分片续传（已改为完整上传）")

    def commit(self) -> None:
        self.backend.move(self.tmp_path, self.final_path)

    def close(self) -> None:
        pass


class _ProgressReader:
    """把本地文件包装成带进度与取消能力的可读对象。"""

    def __init__(self, path: str, total: int, progress, stopped) -> None:
        self._fh = open(path, "rb")
        self._total = total
        self._sent = 0
        self._progress = progress
        self._stopped = stopped

    def __len__(self) -> int:
        return self._total

    def read(self, size: int = -1) -> bytes:
        if self._stopped():
            raise TransferAborted("传输已取消")
        if size is None or size < 0:
            size = 256 * 1024
        data = self._fh.read(size)
        if data:
            self._sent += len(data)
            self._progress(self._sent)
        return data

    def close(self) -> None:
        try:
            self._fh.close()
        except Exception:
            pass

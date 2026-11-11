"""存储后端抽象层：WebDAV 与 SFTP 共用同一套传输引擎接口。"""

from __future__ import annotations

import posixpath
from abc import ABC, abstractmethod
from typing import Iterator

from ..models import Connection, RemoteEntry


class StorageError(Exception):
    """后端通用错误，消息会直接展示给用户。"""


class AuthError(StorageError):
    """认证失败。"""


class ResumeUnsupported(StorageError):
    """服务器不支持断点续传（或内容范围写入）。"""


class TransferAborted(StorageError):
    """用户取消传输。"""


def normalize_path(path: str) -> str:
    path = posixpath.normpath("/" + (path or "/").replace("\\", "/").lstrip("/"))
    return path if path.startswith("/") else "/" + path


def join_path(parent: str, name: str) -> str:
    return normalize_path(posixpath.join(parent, name))


class UploadHandle(ABC):
    """可分片写入的远程临时文件句柄，支持从任意偏移继续写入。"""

    offset: int = 0

    @abstractmethod
    def write(self, data: bytes) -> None: ...

    @abstractmethod
    def sync(self) -> None:
        """确认数据已落到服务器；发现服务器覆盖写时抛出 ResumeUnsupported。"""

    @abstractmethod
    def commit(self) -> None:
        """把临时文件重命名为目标文件。"""

    @abstractmethod
    def close(self) -> None:
        """关闭句柄但保留临时文件，便于下次续传。"""


class StorageBackend(ABC):
    supports_range: bool = True
    supports_resumable_upload: bool = True

    def __init__(self, connection: Connection) -> None:
        self.connection = connection

    @property
    def initial_path(self) -> str:
        """首次连接后展示的目录。"""
        return "/"

    # -- 生命周期 -------------------------------------------------
    @abstractmethod
    def connect(self) -> None: ...

    @abstractmethod
    def close(self) -> None: ...

    # -- 浏览 -----------------------------------------------------
    @abstractmethod
    def list_dir(self, path: str) -> list[RemoteEntry]: ...

    @abstractmethod
    def stat(self, path: str) -> RemoteEntry | None: ...

    @abstractmethod
    def size(self, path: str) -> int:
        """返回文件字节数；不存在时抛 StorageError。"""

    # -- 下载 -----------------------------------------------------
    @abstractmethod
    def iter_range(self, path: str, start: int, end: int) -> Iterator[bytes]:
        """产出 [start, end) 区间的数据。"""

    def probe_range(self, path: str) -> bool:
        """探测该文件是否支持按范围读取。"""
        return True

    # -- 上传 -----------------------------------------------------
    @abstractmethod
    def open_upload(self, remote_tmp_path: str, final_path: str, total: int) -> UploadHandle:
        """打开（或创建）远程临时文件，句柄 offset 为已上传字节数。"""

    @abstractmethod
    def upload_stream(self, local_path: str, remote_tmp_path: str, total: int, progress, stopped) -> None:
        """整文件流式上传（不支持续传时的兜底方案）。"""

    @abstractmethod
    def mkdirs(self, path: str) -> None: ...

    @abstractmethod
    def move(self, src: str, dst: str) -> None: ...

    @abstractmethod
    def delete(self, path: str, recursive: bool = False) -> None:
        """删除文件；recursive=True 时用于删除整个文件夹。"""

    # -- 工具 -----------------------------------------------------
    def exists(self, path: str) -> bool:
        try:
            return self.stat(path) is not None
        except StorageError:
            return False

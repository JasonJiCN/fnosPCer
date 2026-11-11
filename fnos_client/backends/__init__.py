"""后端工厂。"""

from __future__ import annotations

from ..models import Connection, Protocol
from .base import (
    AuthError,
    ResumeUnsupported,
    StorageBackend,
    StorageError,
    TransferAborted,
    UploadHandle,
    join_path,
    normalize_path,
)


def create_backend(connection: Connection) -> StorageBackend:
    if connection.protocol is Protocol.WEBDAV:
        from .webdav import WebDavBackend

        return WebDavBackend(connection)
    if connection.protocol is Protocol.SFTP:
        from .sftp import SftpBackend

        return SftpBackend(connection)
    raise StorageError(f"不支持的协议: {connection.protocol}")


__all__ = [
    "AuthError",
    "ResumeUnsupported",
    "StorageBackend",
    "StorageError",
    "TransferAborted",
    "UploadHandle",
    "create_backend",
    "join_path",
    "normalize_path",
]

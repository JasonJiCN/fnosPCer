"""数据模型。"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum


class Protocol(str, Enum):
    WEBDAV = "webdav"
    SFTP = "sftp"

    @property
    def label(self) -> str:
        return {"webdav": "WebDAV", "sftp": "SFTP"}.get(self.value, self.value)

    @property
    def default_port(self) -> int:
        return 5005 if self is Protocol.WEBDAV else 22


@dataclass
class Connection:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    name: str = ""
    protocol: Protocol = Protocol.WEBDAV
    host: str = ""
    port: int = 5005
    username: str = ""
    password: str = ""
    root: str = "/"
    secure: bool = False  # WebDAV 使用 https
    extra: dict = field(default_factory=dict)

    def base_url(self) -> str:
        scheme = "https" if self.secure else "http"
        return f"{scheme}://{self.host}:{self.port}"

    def describe(self) -> str:
        return f"{self.protocol.label} · {self.host}:{self.port}"

    def to_json(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "protocol": self.protocol.value,
            "host": self.host,
            "port": self.port,
            "username": self.username,
            "root": self.root,
            "secure": self.secure,
            "extra": self.extra,
        }


@dataclass
class RemoteEntry:
    name: str
    path: str
    is_dir: bool
    size: int = 0
    mtime: float = 0.0

    @property
    def kind_label(self) -> str:
        if self.is_dir:
            return "文件夹"
        ext = self.name.rsplit(".", 1)[-1].lower() if "." in self.name else ""
        return f"{ext.upper()} 文件" if ext else "文件"


class TaskKind(str, Enum):
    DOWNLOAD = "download"
    UPLOAD = "upload"

    @property
    def label(self) -> str:
        return "下载" if self is TaskKind.DOWNLOAD else "上传"


class TaskState(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELED = "canceled"

    @property
    def label(self) -> str:
        return {
            "queued": "等待中",
            "running": "传输中",
            "paused": "已暂停",
            "completed": "已完成",
            "failed": "失败",
            "canceled": "已取消",
        }[self.value]

    @property
    def finished(self) -> bool:
        return self in (TaskState.COMPLETED, TaskState.FAILED, TaskState.CANCELED)

    @property
    def active(self) -> bool:
        return self in (TaskState.RUNNING, TaskState.QUEUED, TaskState.PAUSED)


@dataclass
class TransferTask:
    id: str
    kind: TaskKind
    connection_id: str
    connection_name: str
    remote_path: str
    local_path: str
    size: int = 0
    transferred: int = 0
    state: TaskState = TaskState.QUEUED
    error: str = ""
    resumable: bool = True
    segments: list = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    # 运行期字段（不持久化）
    speed: float = 0.0

    @property
    def name(self) -> str:
        return self.remote_path.rstrip("/").rsplit("/", 1)[-1] or self.remote_path

    @property
    def progress(self) -> float:
        if self.size <= 0:
            return 0.0 if self.state is not TaskState.COMPLETED else 1.0
        return min(1.0, self.transferred / self.size)

    def to_record(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind.value,
            "connection_id": self.connection_id,
            "connection_name": self.connection_name,
            "remote_path": self.remote_path,
            "local_path": self.local_path,
            "size": self.size,
            "transferred": self.transferred,
            "state": self.state.value,
            "error": self.error,
            "resumable": 1 if self.resumable else 0,
            "segments": _encode_segments(self.segments),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_record(cls, row: dict) -> "TransferTask":
        return cls(
            id=row["id"],
            kind=TaskKind(row["kind"]),
            connection_id=row["connection_id"],
            connection_name=row["connection_name"],
            remote_path=row["remote_path"],
            local_path=row["local_path"],
            size=int(row["size"] or 0),
            transferred=int(row["transferred"] or 0),
            state=TaskState(row["state"]),
            error=row["error"] or "",
            resumable=bool(row["resumable"]),
            segments=_decode_segments(row["segments"]),
            created_at=float(row["created_at"] or 0),
            updated_at=float(row["updated_at"] or 0),
        )


def _encode_segments(segments: list) -> str:
    import json

    return json.dumps(segments, separators=(",", ":"))


def _decode_segments(raw: str) -> list:
    import json

    if not raw:
        return []
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return []
    return data if isinstance(data, list) else []

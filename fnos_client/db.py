"""传输任务的 SQLite 持久化，保证应用重启后可以继续断点续传。"""

from __future__ import annotations

import sqlite3
import threading
from typing import Any

from . import paths
from .models import TransferTask

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id              TEXT PRIMARY KEY,
    kind            TEXT NOT NULL,
    connection_id   TEXT NOT NULL,
    connection_name TEXT NOT NULL,
    remote_path     TEXT NOT NULL,
    local_path      TEXT NOT NULL,
    size            INTEGER NOT NULL DEFAULT 0,
    transferred     INTEGER NOT NULL DEFAULT 0,
    state           TEXT NOT NULL,
    error           TEXT NOT NULL DEFAULT '',
    resumable       INTEGER NOT NULL DEFAULT 1,
    segments        TEXT NOT NULL DEFAULT '[]',
    created_at      REAL NOT NULL DEFAULT 0,
    updated_at      REAL NOT NULL DEFAULT 0
);
"""


class TaskStore:
    def __init__(self, path: str | None = None) -> None:
        self.path = path or paths.db_path()
        self._lock = threading.RLock()
        self._init()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        return conn

    def _init(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(_SCHEMA)

    def upsert(self, task: TransferTask) -> None:
        self.upsert_many([task])

    def upsert_many(self, tasks: list[TransferTask]) -> None:
        """批量写入（单事务），避免大量任务逐条提交拖慢界面。"""
        records = [task.to_record() for task in tasks]
        if not records:
            return
        columns = ", ".join(records[0])
        placeholders = ", ".join(f":{key}" for key in records[0])
        updates = ", ".join(f"{key}=excluded.{key}" for key in records[0] if key != "id")
        statement = (
            f"INSERT INTO tasks ({columns}) VALUES ({placeholders}) "
            f"ON CONFLICT(id) DO UPDATE SET {updates}"
        )
        with self._lock, self._connect() as conn:
            conn.executemany(statement, records)

    def update(self, task_id: str, **fields: Any) -> None:
        if fields:
            self.update_many({task_id: fields})

    def update_many(self, updates: dict[str, dict[str, Any]]) -> None:
        if not updates:
            return
        with self._lock, self._connect() as conn:
            for task_id, fields in updates.items():
                assignments = ", ".join(f"{key}=:{key}" for key in fields)
                conn.execute(
                    f"UPDATE tasks SET {assignments} WHERE id=:task_id",
                    {**fields, "task_id": task_id},
                )

    def delete(self, task_id: str) -> None:
        self.delete_many([task_id])

    def delete_many(self, task_ids: list[str]) -> None:
        """单事务批量删除，避免逐条提交（上千条任务时界面会明显卡顿）。"""
        if not task_ids:
            return
        with self._lock, self._connect() as conn:
            conn.executemany(
                "DELETE FROM tasks WHERE id=?", [(task_id,) for task_id in task_ids]
            )

    def load_all(self) -> list[TransferTask]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM tasks ORDER BY created_at ASC").fetchall()
        return [TransferTask.from_record(dict(row)) for row in rows]

    def clear_finished(self) -> list[str]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id FROM tasks WHERE state IN ('completed','failed','canceled')"
            ).fetchall()
            ids = [row["id"] for row in rows]
            conn.execute("DELETE FROM tasks WHERE state IN ('completed','failed','canceled')")
        return ids

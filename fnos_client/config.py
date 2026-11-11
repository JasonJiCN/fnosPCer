"""连接配置与应用设置的持久化。"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass

from . import crypto, paths
from .models import Connection, Protocol


@dataclass
class AppConfig:
    max_concurrent: int = 3
    segments_per_task: int = 4
    auto_resume: bool = True
    download_dir: str = ""
    close_to_tray: bool = True
    autostart: bool = False

    def effective_download_dir(self) -> str:
        return self.download_dir or paths.default_download_dir()


class SettingsStore:
    def __init__(self, path: str | None = None) -> None:
        self.path = path or paths.settings_path()

    def load(self) -> AppConfig:
        if not os.path.exists(self.path):
            return AppConfig()
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            allowed = {f for f in AppConfig.__dataclass_fields__}
            return AppConfig(**{k: v for k, v in data.items() if k in allowed})
        except (OSError, ValueError, TypeError):
            return AppConfig()

    def save(self, config: AppConfig) -> None:
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump(asdict(config), handle, ensure_ascii=False, indent=2)


class ConnectionStore:
    def __init__(self, path: str | None = None) -> None:
        self.path = path or paths.config_path()
        self._items: list[Connection] = []
        self.load()

    def load(self) -> None:
        self._items = []
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return
        for raw in data.get("connections", []):
            try:
                item = Connection(
                    id=raw.get("id") or Connection().id,
                    name=raw.get("name", ""),
                    protocol=Protocol(raw.get("protocol", "webdav")),
                    host=raw.get("host", ""),
                    port=int(raw.get("port") or 5005),
                    username=raw.get("username", ""),
                    password=crypto.decrypt(raw.get("password", "")),
                    root=raw.get("root") or "/",
                    secure=bool(raw.get("secure")),
                    extra=raw.get("extra") or {},
                )
            except (ValueError, TypeError):
                continue
            self._items.append(item)

    def save(self) -> None:
        payload = {"connections": [dict(c.to_json(), password=crypto.encrypt(c.password)) for c in self._items]}
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def all(self) -> list[Connection]:
        return list(self._items)

    def get(self, connection_id: str) -> Connection | None:
        for item in self._items:
            if item.id == connection_id:
                return item
        return None

    def upsert(self, connection: Connection) -> None:
        for index, item in enumerate(self._items):
            if item.id == connection.id:
                self._items[index] = connection
                break
        else:
            self._items.append(connection)
        self.save()

    def remove(self, connection_id: str) -> None:
        self._items = [c for c in self._items if c.id != connection_id]
        self.save()

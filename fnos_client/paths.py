"""应用目录与默认路径。"""

from __future__ import annotations

import os
import sys

APP_DIR_NAME = "fnosPCer"


def app_data_dir() -> str:
    if sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.getenv("APPDATA") or os.path.expanduser("~")
    path = os.path.join(base, APP_DIR_NAME)
    os.makedirs(path, exist_ok=True)
    return path


def config_path() -> str:
    return os.path.join(app_data_dir(), "connections.json")


def settings_path() -> str:
    return os.path.join(app_data_dir(), "settings.json")


def db_path() -> str:
    return os.path.join(app_data_dir(), "tasks.db")


def secret_key_path() -> str:
    return os.path.join(app_data_dir(), "secret.key")


def default_download_dir() -> str:
    downloads = os.path.join(os.path.expanduser("~"), "Downloads")
    if not os.path.isdir(downloads):
        downloads = os.path.expanduser("~")
    return os.path.join(downloads, "飞牛云盘")


def ensure_dir(path: str) -> str:
    os.makedirs(path, exist_ok=True)
    return path


def unique_local_path(directory: str, name: str) -> str:
    """避免同名文件相互覆盖，生成 name(1).ext 形式的路径。"""
    target = os.path.join(directory, name)
    if not os.path.exists(target):
        return target
    stem, ext = os.path.splitext(name)
    for index in range(1, 10000):
        candidate = os.path.join(directory, f"{stem}({index}){ext}")
        if not os.path.exists(candidate):
            return candidate
    return target

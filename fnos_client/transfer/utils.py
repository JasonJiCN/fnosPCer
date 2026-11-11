"""格式化与通用工具。"""

from __future__ import annotations

import os
import re
import subprocess
import sys


def human_size(value: float) -> str:
    if value is None or value < 0:
        return "-"
    units = ["B", "KB", "MB", "GB", "TB", "PB"]
    size = float(value)
    for unit in units:
        if size < 1024 or unit == units[-1]:
            if unit == "B":
                return f"{int(size)} B"
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} PB"


def human_speed(value: float) -> str:
    if not value or value <= 0:
        return "0 B/s"
    return f"{human_size(value)}/s"


def human_eta(seconds: float) -> str:
    if seconds is None or seconds <= 0 or seconds > 86400 * 30:
        return "--"
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds} 秒"
    if seconds < 3600:
        return f"{seconds // 60} 分 {seconds % 60} 秒"
    return f"{seconds // 3600} 小时 {(seconds % 3600) // 60} 分"


def human_time(timestamp: float) -> str:
    import time

    if not timestamp:
        return "-"
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(timestamp))


_ILLEGAL = re.compile(r'[\\/:*?"<>|\r\n\t]')


def safe_local_name(name: str) -> str:
    cleaned = _ILLEGAL.sub("_", name).strip().strip(".")
    return cleaned or "未命名"


def open_in_explorer(path: str, select: bool = False) -> None:
    """在文件管理器（资源管理器 / Finder）中打开文件或目录。"""
    if not path or not os.path.exists(path):
        return
    try:
        if os.name == "nt":
            if select:
                os.system(f'explorer /select,"{os.path.normpath(path)}"')
            else:
                target = os.path.dirname(path) if os.path.isfile(path) else path
                os.startfile(target)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            args = ["open", "-R", path] if select else ["open", path]
            subprocess.Popen(args)
        else:
            subprocess.Popen(["xdg-open", path])
    except Exception:
        pass

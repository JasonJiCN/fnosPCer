"""开机自动启动。

* Windows：注册表 ``HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run``
* macOS：``~/Library/LaunchAgents/com.fnospcer.app.plist``
"""

from __future__ import annotations

import os
import subprocess
import sys

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "fnosPCer"

LAUNCH_AGENT_NAME = "com.fnospcer.app"
LAUNCH_AGENT_LABEL = "com.fnospcer.app"


def is_supported() -> bool:
    return sys.platform in ("win32", "darwin")


# ----------------------------------------------------------------------
# 启动命令
# ----------------------------------------------------------------------
def program_arguments() -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable]
    script = os.path.abspath(sys.argv[0])
    return [sys.executable, script]


def command_line() -> str:
    """Windows 注册表里需要的命令行字符串。"""
    args = program_arguments()
    if len(args) > 1 and sys.platform == "win32":
        interpreter = args[0]
        pythonw = os.path.join(os.path.dirname(interpreter), "pythonw.exe")
        if os.path.exists(pythonw):
            interpreter = pythonw
        return f'"{interpreter}" "{args[1]}"'
    return " ".join(f'"{item}"' for item in args)


# ----------------------------------------------------------------------
# macOS LaunchAgent
# ----------------------------------------------------------------------
def launch_agent_path() -> str:
    return os.path.join(
        os.path.expanduser("~/Library/LaunchAgents"), f"{LAUNCH_AGENT_NAME}.plist"
    )


def pl
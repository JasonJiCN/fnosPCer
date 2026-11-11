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


def plist_content(arguments: list[str] | None = None) -> str:
    args = arguments or program_arguments()
    items = "".join(f"        <string>{_xml_escape(arg)}</string>\n" for arg in args)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0">\n'
        "<dict>\n"
        f"    <key>Label</key>\n    <string>{LAUNCH_AGENT_LABEL}</string>\n"
        "    <key>ProgramArguments</key>\n"
        "    <array>\n"
        f"{items}"
        "    </array>\n"
        "    <key>RunAtLoad</key>\n    <true/>\n"
        "    <key>ProcessType</key>\n    <string>Interactive</string>\n"
        "</dict>\n"
        "</plist>\n"
    )


def _xml_escape(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


# ----------------------------------------------------------------------
# 对外接口
# ----------------------------------------------------------------------
def is_enabled() -> bool:
    if sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
                value, _kind = winreg.QueryValueEx(key, VALUE_NAME)
                return bool(value)
        except OSError:
            return False
    if sys.platform == "darwin":
        return os.path.exists(launch_agent_path())
    return False


def set_enabled(enabled: bool) -> bool:
    if sys.platform == "win32":
        return _set_windows(enabled)
    if sys.platform == "darwin":
        return _set_macos(enabled)
    return False


def _set_windows(enabled: bool) -> bool:
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE
        ) as key:
            if enabled:
                winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, command_line())
            else:
                try:
                    winreg.DeleteValue(key, VALUE_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


def _set_macos(enabled: bool) -> bool:
    path = launch_agent_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if enabled:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(plist_content())
            os.chmod(path, 0o644)
            _launchctl("load", path)
        else:
            if os.path.exists(path):
                _launchctl("unload", path)
                os.remove(path)
        return True
    except OSError:
        return False


def _launchctl(action: str, path: str) -> None:
    try:
        subprocess.run(
            ["launchctl", action, "-w", path],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        pass

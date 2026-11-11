"""生成应用图标资源（assets/app.ico、assets/app.png）。

用法： .venv\\Scripts\\python.exe tools\\make_icon.py
"""

from __future__ import annotations

import os
import struct
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QBuffer, QIODevice  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402

from fnos_client.ui.icon import render_pixmap  # noqa: E402

ICONSET_FILES = {
    "icon_16x16.png": 16,
    "icon_16x16@2x.png": 32,
    "icon_32x32.png": 32,
    "icon_32x32@2x.png": 64,
    "icon_128x128.png": 128,
    "icon_128x128@2x.png": 256,
    "icon_256x256.png": 256,
    "icon_256x256@2x.png": 512,
    "icon_512x512.png": 512,
    "icon_512x512@2x.png": 1024,
}


def write_ico(path: str, sizes: list[int]) -> None:
    """把多张 PNG 打包成 ICO（Vista 起的 PNG 压缩格式）。"""
    payloads = []
    for size in sizes:
        pixmap = render_pixmap(size)
        buffer = QBuffer()
        buffer.open(QIODevice.WriteOnly)
        pixmap.save(buffer, "PNG")
        payloads.append((size, bytes(buffer.data())))
        buffer.close()

    header = struct.pack("<HHH", 0, 1, len(payloads))
    offset = 6 + 16 * len(payloads)
    entries = b""
    for size, data in payloads:
        dimension = 0 if size >= 256 else size
        entries += struct.pack(
            "<BBBBHHII", dimension, dimension, 0, 0, 1, 32, len(data), offset
        )
        offset += len(data)

    with open(path, "wb") as handle:
        handle.write(header + entries + b"".join(data for _size, data in payloads))


def main() -> int:
    _app = QGuiApplication(sys.argv)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    assets = os.path.join(root, "assets")
    os.makedirs(assets, exist_ok=True)

    ico_path = os.path.join(assets, "app.ico")
    write_ico(ico_path, [16, 24, 32, 48, 64, 128, 256])
    render_pixmap(256).save(os.path.join(assets, "app.png"), "PNG")
    render_pixmap(32).save(os.path.join(assets, "app_32.png"), "PNG")
    print(f"已生成 {ico_path}")

    # macOS 图标集（iconutil 生成 .icns 需要这套文件）
    iconset = os.path.join(assets, "app.iconset")
    os.makedirs(iconset, exist_ok=True)
    for name, size in ICONSET_FILES.items():
        render_pixmap(size).save(os.path.join(iconset, name), "PNG")
    print(f"已生成 {iconset}")

    if sys.platform == "darwin":
        icns = os.path.join(assets, "app.icns")
        try:
            subprocess.run(
                ["iconutil", "-c", "icns", iconset, "-o", icns],
                check=True,
                stdout=subprocess.DEVNULL,
            )
            print(f"已生成 {icns}")
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"生成 .icns 失败（可稍后在 macOS 上重试）：{exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

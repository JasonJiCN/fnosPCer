"""飞牛云盘 桌面客户端入口。"""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from fnos_client import APP_NAME
from fnos_client.ui.icon import app_icon
from fnos_client.ui.main_window import MainWindow
from fnos_client.ui.theme import apply_theme


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setOrganizationName("fnosPCer")
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(app_icon())
    apply_theme(app)

    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())

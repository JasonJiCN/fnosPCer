"""界面主题（QSS）。"""

from __future__ import annotations

import os
import sys

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPalette, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QApplication

from .. import paths

ACCENT = "#2f6bff"
ACCENT_DARK = "#1f54d6"
TEXT = "#1d2433"
TEXT_MUTED = "#7a8499"
BORDER = "#e3e7ef"
BG = "#f5f7fb"

IS_MAC = sys.platform == "darwin"
FONT_FAMILY = "PingFang SC" if IS_MAC else "Microsoft YaHei UI"
FONT_STACK = (
    '"PingFang SC", "Helvetica Neue", "Heiti SC"'
    if IS_MAC
    else '"Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI"'
)


def _ensure_chevrons() -> tuple[str, str]:
    """生成下拉/上下调节箭头的图片资源，避免各平台原生箭头样式不一致。"""
    directory = os.path.join(paths.app_data_dir(), "assets")
    os.makedirs(directory, exist_ok=True)
    down = os.path.join(directory, "chevron_down.png")
    up = os.path.join(directory, "chevron_up.png")
    for path, upward in ((down, False), (up, True)):
        if os.path.exists(path):
            continue
        pixmap = QPixmap(32, 32)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing, True)
        pen = QPen(QColor(TEXT_MUTED))
        pen.setWidthF(3.0)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        painter.setPen(pen)
        if upward:
            points = [QPointF(9, 20), QPointF(16, 12), QPointF(23, 20)]
        else:
            points = [QPointF(9, 12), QPointF(16, 20), QPointF(23, 12)]
        painter.drawPolyline(QPolygonF(points))
        painter.end()
        pixmap.save(path)
    return down.replace("\\", "/"), up.replace("\\", "/")


CHEVRON_DOWN = "@CHEV_DOWN@"
CHEVRON_UP = "@CHEV_UP@"

QSS = f"""
QWidget {{
    color: {TEXT};
    font-family: {FONT_STACK};
    font-size: 13px;
}}
QMainWindow, #Root {{
    background: {BG};
}}
#Sidebar {{
    background: #ffffff;
    border-right: 1px solid {BORDER};
}}
#Brand {{
    font-size: 17px;
    font-weight: 600;
    color: {TEXT};
}}
#BrandSub {{
    color: {TEXT_MUTED};
    font-size: 12px;
}}
#SectionTitle {{
    color: {TEXT_MUTED};
    font-size: 12px;
    font-weight: 600;
    padding-left: 2px;
}}
#Card {{
    background: #ffffff;
    border: 1px solid {BORDER};
    border-radius: 10px;
}}
QListWidget#ServerList {{
    background: transparent;
    border: none;
    outline: none;
}}
QListWidget#ServerList::item {{
    border-radius: 8px;
    padding: 8px 10px;
    margin: 2px 0;
    color: {TEXT};
}}
QListWidget#ServerList::item:selected {{
    background: #e8f0ff;
    color: {ACCENT_DARK};
}}
QListWidget#ServerList::item:hover:!selected {{
    background: #f2f5fb;
}}
QPushButton {{
    background: #ffffff;
    border: 1px solid {BORDER};
    border-radius: 8px;
    padding: 6px 14px;
    min-height: 20px;
}}
QPushButton:hover {{
    border-color: #c3cddd;
    background: #f8faff;
}}
QPushButton:pressed {{
    background: #eef2fa;
}}
QPushButton:disabled {{
    color: #b6bfd0;
    background: #f7f8fb;
}}
QPushButton#Primary {{
    background: {ACCENT};
    border: 1px solid {ACCENT};
    color: #ffffff;
    font-weight: 600;
}}
QPushButton#Primary:hover {{
    background: {ACCENT_DARK};
    border-color: {ACCENT_DARK};
}}
QPushButton#Primary:disabled {{
    background: #a9bdf0;
    border-color: #a9bdf0;
    color: #ffffff;
}}
QPushButton#Link {{
    background: transparent;
    border: none;
    color: {ACCENT};
    padding: 2px 6px;
}}
QPushButton#Link:hover {{
    color: {ACCENT_DARK};
    text-decoration: underline;
}}
QPushButton#Filter {{
    background: transparent;
    border: none;
    color: {TEXT_MUTED};
    padding: 5px 12px;
    border-radius: 6px;
}}
QPushButton#Filter:hover {{
    background: #f2f5fb;
}}
QPushButton#Filter:checked, QPushButton#FilterActive {{
    background: #e8f0ff;
    color: {ACCENT_DARK};
    font-weight: 600;
}}
QLineEdit, QSpinBox, QComboBox {{
    background: #ffffff;
    border: 1px solid {BORDER};
    border-radius: 8px;
    padding: 6px 10px;
    min-height: 20px;
    selection-background-color: {ACCENT};
}}
QLineEdit:focus, QSpinBox:focus, QComboBox:focus {{
    border-color: {ACCENT};
}}
QCheckBox {{
    spacing: 6px;
}}
QComboBox {{
    padding-right: 28px;
}}
QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 26px;
    border: none;
    background: transparent;
}}
QComboBox::down-arrow {{
    image: url({CHEVRON_DOWN});
    width: 11px;
    height: 11px;
}}
QSpinBox {{
    padding-right: 24px;
}}
QSpinBox::up-button, QSpinBox::down-button {{
    subcontrol-origin: padding;
    width: 20px;
    border: none;
    background: transparent;
}}
QSpinBox::up-button {{
    subcontrol-position: top right;
    margin-top: 3px;
    margin-right: 2px;
}}
QSpinBox::down-button {{
    subcontrol-position: bottom right;
    margin-bottom: 3px;
    margin-right: 2px;
}}
QSpinBox::up-arrow {{
    image: url({CHEVRON_UP});
    width: 9px;
    height: 9px;
}}
QSpinBox::down-arrow {{
    image: url({CHEVRON_DOWN});
    width: 9px;
    height: 9px;
}}
QTableView {{
    background: #ffffff;
    border: 1px solid {BORDER};
    border-radius: 10px;
    gridline-color: transparent;
    selection-background-color: #e8f0ff;
    selection-color: {TEXT};
    outline: none;
}}
QTableView::item {{
    padding: 4px 6px;
    border-bottom: 1px solid #f2f4f9;
}}
QTableView::item:selected {{
    background: #e8f0ff;
}}
QHeaderView::section {{
    background: #fafbfe;
    color: {TEXT_MUTED};
    border: none;
    border-bottom: 1px solid {BORDER};
    padding: 8px 6px;
    font-weight: 600;
}}
QTabWidget::pane {{
    border: 1px solid {BORDER};
    border-radius: 10px;
    background: #ffffff;
    top: -1px;
}}
QTabBar::tab {{
    background: transparent;
    color: {TEXT_MUTED};
    padding: 7px 16px;
    border: 1px solid transparent;
    border-bottom: none;
    margin-right: 2px;
}}
QTabBar::tab:selected {{
    color: {ACCENT};
    font-weight: 600;
    background: #ffffff;
    border: 1px solid {BORDER};
    border-bottom: 1px solid #ffffff;
    border-top-left-radius: 8px;
    border-top-right-radius: 8px;
}}
QProgressBar {{
    border: none;
    border-radius: 4px;
    background: #eef1f7;
    height: 8px;
    text-align: center;
    color: transparent;
}}
QProgressBar::chunk {{
    border-radius: 4px;
    background: {ACCENT};
}}
QScrollBar:vertical {{
    background: transparent;
    width: 10px;
    margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: #d3dae8;
    border-radius: 5px;
    min-height: 30px;
}}
QScrollBar::handle:vertical:hover {{
    background: #b9c4d8;
}}
QScrollBar::add-line, QScrollBar::sub-line {{
    height: 0;
}}
QStatusBar {{
    background: #ffffff;
    border-top: 1px solid {BORDER};
    color: {TEXT_MUTED};
}}
QMenu {{
    background: #ffffff;
    border: 1px solid {BORDER};
    border-radius: 8px;
    padding: 4px;
}}
QMenu::item {{
    padding: 6px 22px;
    border-radius: 6px;
}}
QMenu::item:selected {{
    background: #eef3ff;
}}
QLabel#Hint {{
    color: {TEXT_MUTED};
    font-size: 12px;
}}
QLabel#Empty {{
    color: #9aa4b8;
    font-size: 13px;
}}
"""


def apply_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    font = QFont(FONT_FAMILY, 9)
    app.setFont(font)
    palette = QPalette()
    palette.setColor(QPalette.Window, QColor(BG))
    palette.setColor(QPalette.Base, QColor("#ffffff"))
    palette.setColor(QPalette.Text, QColor(TEXT))
    palette.setColor(QPalette.WindowText, QColor(TEXT))
    palette.setColor(QPalette.Highlight, QColor("#cfe0ff"))
    palette.setColor(QPalette.HighlightedText, QColor(TEXT))
    app.setPalette(palette)
    down, up = _ensure_chevrons()
    app.setStyleSheet(QSS.replace(CHEVRON_DOWN, down).replace(CHEVRON_UP, up))

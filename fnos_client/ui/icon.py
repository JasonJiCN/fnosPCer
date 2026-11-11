"""应用图标：统一绘制，供窗口、托盘与打包使用。"""

from __future__ import annotations

import os
import sys

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPixmap,
)


def render_pixmap(size: int) -> QPixmap:
    """绘制「云 + 下箭头」图标。"""
    s = float(size)
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing, True)

    gradient = QLinearGradient(0, 0, s, s)
    gradient.setColorAt(0.0, QColor("#5b9bff"))
    gradient.setColorAt(0.55, QColor("#2f6bff"))
    gradient.setColorAt(1.0, QColor("#1f4fd0"))
    painter.setPen(Qt.NoPen)
    painter.setBrush(gradient)
    painter.drawRoundedRect(QRectF(0, 0, s, s), s * 0.23, s * 0.23)

    # 云朵
    cloud = QColor("#ffffff")
    painter.setBrush(cloud)
    painter.drawRoundedRect(QRectF(s * 0.19, s * 0.50, s * 0.62, s * 0.235), s * 0.117, s * 0.117)
    painter.drawEllipse(QPointF(s * 0.35, s * 0.505), s * 0.125, s * 0.125)
    painter.drawEllipse(QPointF(s * 0.515, s * 0.445), s * 0.165, s * 0.165)
    painter.drawEllipse(QPointF(s * 0.665, s * 0.515), s * 0.115, s * 0.115)

    # 云中的下载箭头
    painter.setBrush(QColor("#2456d8"))
    shaft_w = s * 0.085
    top = s * 0.34
    painter.drawRoundedRect(
        QRectF(s * 0.5 - shaft_w / 2, top, shaft_w, s * 0.115), shaft_w * 0.3, shaft_w * 0.3
    )
    head = QPainterPath()
    head.moveTo(s * 0.5 - s * 0.115, top + s * 0.105)
    head.lineTo(s * 0.5 + s * 0.115, top + s * 0.105)
    head.lineTo(s * 0.5, top + s * 0.205)
    head.closeSubpath()
    painter.drawPath(head)

    painter.end()
    return pixmap


def _asset_path(name: str) -> str | None:
    candidates = []
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        candidates.append(os.path.join(bundle, "assets", name))
    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(os.path.dirname(here))
    candidates.append(os.path.join(root, "assets", name))
    for path in candidates:
        if os.path.exists(path):
            return path
    return None


def app_icon() -> QIcon:
    for name in ("app.icns", "app.ico"):
        path = _asset_path(name)
        if not path:
            continue
        icon = QIcon(path)
        if not icon.isNull():
            return icon
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(render_pixmap(size))
    return icon

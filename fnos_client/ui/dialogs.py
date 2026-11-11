"""通用确认对话框。"""

from __future__ import annotations

from PySide6.QtWidgets import QMessageBox, QWidget


def describe(names: list[str], limit: int = 8) -> str:
    """把名称列表压缩成多行文本，避免弹窗过长。"""
    shown = names[:limit]
    text = "\n".join(f"· {name}" for name in shown)
    if len(names) > limit:
        text += f"\n… 共 {len(names)} 项"
    return text


def confirm(parent: QWidget | None, title: str, message: str) -> bool:
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setIcon(QMessageBox.Question)
    box.setText(message)
    box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
    box.setDefaultButton(QMessageBox.Yes)
    yes = box.button(QMessageBox.Yes)
    no = box.button(QMessageBox.No)
    if yes is not None:
        yes.setText("确定")
    if no is not None:
        no.setText("取消")
    return box.exec() == QMessageBox.Yes

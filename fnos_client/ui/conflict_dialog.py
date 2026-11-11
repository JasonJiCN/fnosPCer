"""上传同名文件时的处理方式选择。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QListWidget,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

OVERWRITE = "overwrite"
SKIP = "skip"
RENAME = "rename"


class ConflictDialog(QDialog):
    """返回 overwrite / skip / rename，取消时 reject。"""

    def __init__(self, names: list[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("文件已存在")
        self.setMinimumWidth(420)
        self.mode = OVERWRITE

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(12)

        title = QLabel(f"有 {len(names)} 个文件在远程目录中已存在")
        title.setStyleSheet("font-size: 15px; font-weight: 600;")
        layout.addWidget(title)

        hint = QLabel("请选择处理方式，本次拖入的所有文件都会按相同方式处理：")
        hint.setObjectName("Hint")
        layout.addWidget(hint)

        listing = QListWidget()
        listing.setSelectionMode(QListWidget.NoSelection)
        listing.setFocusPolicy(Qt.NoFocus)
        listing.addItems(names)
        listing.setMaximumHeight(160 if len(names) > 4 else 30 + 22 * len(names))
        listing.setStyleSheet(
            "QListWidget { border: 1px solid #e3e7ef; border-radius: 8px; padding: 6px; }"
            "QListWidget::item { padding: 2px 4px; color: #1d2433; }"
        )
        layout.addWidget(listing)

        buttons = QDialogButtonBox()
        overwrite = QPushButton("覆盖")
        skip = QPushButton("跳过")
        rename = QPushButton("保留两者")
        rename.setObjectName("Primary")
        rename.setToolTip("把新文件重命名为 名称(1).扩展名 后再上传")
        cancel = QPushButton("取消")

        overwrite.clicked.connect(lambda: self._choose(OVERWRITE))
        skip.clicked.connect(lambda: self._choose(SKIP))
        rename.clicked.connect(lambda: self._choose(RENAME))
        cancel.clicked.connect(self.reject)

        buttons.addButton(overwrite, QDialogButtonBox.ActionRole)
        buttons.addButton(skip, QDialogButtonBox.ActionRole)
        buttons.addButton(rename, QDialogButtonBox.ActionRole)
        buttons.addButton(cancel, QDialogButtonBox.RejectRole)
        layout.addWidget(buttons)

    def _choose(self, mode: str) -> None:
        self.mode = mode
        self.accept()

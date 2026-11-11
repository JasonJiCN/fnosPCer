"""设置对话框。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..config import AppConfig
from .. import autostart


class SettingsDialog(QDialog):
    def __init__(self, config: AppConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.config = config
        self.setWindowTitle("设置")
        self.setMinimumWidth(460)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(14)

        title = QLabel("传输设置")
        title.setStyleSheet("font-size: 16px; font-weight: 600;")
        layout.addWidget(title)

        form = QFormLayout()
        form.setSpacing(10)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)

        self.concurrent_spin = QSpinBox()
        self.concurrent_spin.setRange(1, 100)
        self.concurrent_spin.setValue(max(1, min(100, config.max_concurrent)))
        self.concurrent_spin.setFixedWidth(110)
        form.addRow("同时传输任务数", self.concurrent_spin)

        self.segments_spin = QSpinBox()
        self.segments_spin.setRange(1, 8)
        self.segments_spin.setValue(config.segments_per_task)
        self.segments_spin.setFixedWidth(110)
        form.addRow("单个文件分段数", self.segments_spin)

        self.dir_edit = QLineEdit(config.effective_download_dir())
        browse = QPushButton("浏览…")
        browse.clicked.connect(self._browse)
        dir_row = QHBoxLayout()
        dir_row.setContentsMargins(0, 0, 0, 0)
        dir_row.addWidget(self.dir_edit, 1)
        dir_row.addWidget(browse)
        dir_wrap = QWidget()
        dir_wrap.setLayout(dir_row)
        form.addRow("默认下载目录", dir_wrap)

        self.auto_resume_box = QCheckBox("启动时自动继续未完成的任务")
        self.auto_resume_box.setChecked(config.auto_resume)
        form.addRow("", self.auto_resume_box)

        layout.addLayout(form)

        startup_title = QLabel("启动与关闭")
        startup_title.setStyleSheet("font-size: 16px; font-weight: 600; padding-top: 4px;")
        layout.addWidget(startup_title)

        startup_form = QFormLayout()
        startup_form.setSpacing(10)
        startup_form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)

        self.autostart_box = QCheckBox("登录 Windows 后自动启动飞牛云盘")
        self.autostart_box.setChecked(autostart.is_enabled() if autostart.is_supported() else False)
        self.autostart_box.setEnabled(autostart.is_supported())
        startup_form.addRow("开机自启", self.autostart_box)

        self.tray_box = QCheckBox("关闭主窗口时最小化到系统托盘（推荐）")
        self.tray_box.setChecked(config.close_to_tray)
        startup_form.addRow("关闭行为", self.tray_box)

        layout.addLayout(startup_form)

        hint = QLabel(
            "同时传输任务数可设为 1-100。并发任务越多，单个大文件的并发分段会自动减少"
            "（总分段数不超过 128），避免连接数过多拖慢服务器。\n"
            "分段下载需要服务器支持 Range；不支持时会自动退化为单线程并关闭续传。"
        )
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        buttons = QDialogButtonBox()
        save = QPushButton("保存")
        save.setObjectName("Primary")
        save.clicked.connect(self._save)
        buttons.addButton(save, QDialogButtonBox.AcceptRole)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        buttons.addButton(cancel, QDialogButtonBox.RejectRole)
        layout.addWidget(buttons)

    def _browse(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择下载目录", self.dir_edit.text())
        if path:
            self.dir_edit.setText(path)

    def _save(self) -> None:
        self.config.max_concurrent = max(1, min(100, int(self.concurrent_spin.value())))
        self.config.segments_per_task = int(self.segments_spin.value())
        self.config.download_dir = self.dir_edit.text().strip()
        self.config.auto_resume = self.auto_resume_box.isChecked()
        self.config.close_to_tray = self.tray_box.isChecked()

        wanted = self.autostart_box.isChecked()
        if autostart.is_supported() and autostart.is_enabled() != wanted:
            if not autostart.set_enabled(wanted):
                from PySide6.QtWidgets import QMessageBox

                QMessageBox.warning(
                    self, "设置开机自启失败", "无法写入注册表自启动项，请检查系统权限。"
                )
        self.config.autostart = self.autostart_box.isChecked()
        self.accept()

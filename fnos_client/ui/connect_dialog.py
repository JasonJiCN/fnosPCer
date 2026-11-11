"""添加 / 编辑服务器连接对话框。"""

from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..backends import create_backend
from ..models import Connection, Protocol


class _Tester(QObject):
    done = Signal(bool, str)

    def __init__(self, connection: Connection) -> None:
        super().__init__()
        self.connection = connection

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        backend = None
        try:
            backend = create_backend(self.connection)
            backend.connect()
            entries = backend.list_dir(backend.initial_path)
            self.done.emit(True, f"连接成功，根目录下有 {len(entries)} 个条目")
        except Exception as exc:  # noqa: BLE001
            self.done.emit(False, str(exc) or exc.__class__.__name__)
        finally:
            if backend is not None:
                backend.close()


class ConnectDialog(QDialog):
    def __init__(self, connection: Connection | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._editing = connection is not None
        self._connection = connection or Connection()
        self._tester: _Tester | None = None

        self.setWindowTitle("编辑服务器" if self._editing else "添加服务器")
        self.setMinimumWidth(460)

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 18)
        root.setSpacing(14)

        title = QLabel("编辑飞牛OS 服务器" if self._editing else "添加飞牛OS 服务器")
        title.setStyleSheet("font-size: 16px; font-weight: 600;")
        root.addWidget(title)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        form.setSpacing(10)

        self.name_edit = QLineEdit(self._connection.name)
        self.name_edit.setPlaceholderText("例如：家里的 NAS")
        form.addRow("名称", self.name_edit)

        self.protocol_box = QComboBox()
        for protocol in Protocol:
            self.protocol_box.addItem(
                f"{protocol.label}（{'SMB 替代 · HTTP' if protocol is Protocol.WEBDAV else 'SSH 加密'}）",
                protocol.value,
            )
        index = 0 if self._connection.protocol is Protocol.WEBDAV else 1
        self.protocol_box.setCurrentIndex(index)
        form.addRow("协议", self.protocol_box)

        host_row = QHBoxLayout()
        self.host_edit = QLineEdit(self._connection.host)
        self.host_edit.setPlaceholderText("192.168.1.10 或域名")
        self.port_spin = QSpinBox()
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(self._connection.port or Protocol.WEBDAV.default_port)
        self.port_spin.setFixedWidth(96)
        host_row.addWidget(self.host_edit, 1)
        host_row.addWidget(self.port_spin)
        host_wrap = QWidget()
        host_wrap.setLayout(host_row)
        host_row.setContentsMargins(0, 0, 0, 0)
        form.addRow("地址", host_wrap)

        self.user_edit = QLineEdit(self._connection.username)
        self.user_edit.setPlaceholderText("飞牛OS 登录账号")
        form.addRow("用户名", self.user_edit)

        self.password_edit = QLineEdit(self._connection.password)
        self.password_edit.setEchoMode(QLineEdit.Password)
        self.password_edit.setPlaceholderText("飞牛OS 登录密码")
        show_password = QCheckBox("显示")
        show_password.toggled.connect(
            lambda checked: self.password_edit.setEchoMode(
                QLineEdit.Normal if checked else QLineEdit.Password
            )
        )
        password_row = QHBoxLayout()
        password_row.addWidget(self.password_edit, 1)
        password_row.addWidget(show_password)
        password_wrap = QWidget()
        password_wrap.setLayout(password_row)
        password_row.setContentsMargins(0, 0, 0, 0)
        form.addRow("密码", password_wrap)

        self.root_edit = QLineEdit(self._connection.root or "/")
        self.root_edit.setPlaceholderText("WebDAV 路径前缀，默认 /")
        form.addRow("根路径", self.root_edit)

        self.secure_box = QCheckBox("使用 HTTPS（WebDAV）")
        self.secure_box.setChecked(self._connection.secure)
        form.addRow("", self.secure_box)

        root.addLayout(form)

        hint = QLabel(
            "提示：飞牛OS 需在「设置 → 远程访问」中开启 WebDAV（默认端口 5005）"
            "或 SSH/SFTP（默认端口 22）。大文件续传建议使用 SFTP。"
        )
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        root.addWidget(hint)

        self.status_label = QLabel("")
        self.status_label.setObjectName("Hint")
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        buttons = QDialogButtonBox()
        self.test_button = QPushButton("测试连接")
        self.test_button.clicked.connect(self._test)
        buttons.addButton(self.test_button, QDialogButtonBox.ActionRole)
        save_button = QPushButton("保存")
        save_button.setObjectName("Primary")
        save_button.clicked.connect(self._save)
        buttons.addButton(save_button, QDialogButtonBox.AcceptRole)
        cancel_button = QPushButton("取消")
        cancel_button.clicked.connect(self.reject)
        buttons.addButton(cancel_button, QDialogButtonBox.RejectRole)
        root.addWidget(buttons)

        self.protocol_box.currentIndexChanged.connect(self._on_protocol_changed)
        self._on_protocol_changed()

    # ------------------------------------------------------------------
    def _on_protocol_changed(self) -> None:
        protocol = self._protocol()
        current = self.port_spin.value()
        defaults = {Protocol.WEBDAV.default_port, Protocol.SFTP.default_port}
        if current in defaults:
            self.port_spin.setValue(protocol.default_port)
        self.secure_box.setVisible(protocol is Protocol.WEBDAV)

    def _protocol(self) -> Protocol:
        return Protocol(self.protocol_box.currentData())

    def _collect(self) -> Connection | None:
        host = self.host_edit.text().strip()
        host = host.replace("http://", "").replace("https://", "").strip("/")
        if ":" in host:
            host, _, port_text = host.partition(":")
            if port_text.strip().isdigit():
                self.port_spin.setValue(int(port_text))
            host = host.strip()
        if not host:
            QMessageBox.warning(self, "提示", "请填写服务器地址")
            return None
        root = self.root_edit.text().strip() or "/"
        if not root.startswith("/"):
            root = "/" + root
        connection = Connection(
            id=self._connection.id,
            name=self.name_edit.text().strip() or host,
            protocol=self._protocol(),
            host=host,
            port=int(self.port_spin.value()),
            username=self.user_edit.text().strip(),
            password=self.password_edit.text(),
            root=root,
            secure=self.secure_box.isChecked(),
            extra=dict(self._connection.extra),
        )
        return connection

    def _test(self) -> None:
        connection = self._collect()
        if connection is None:
            return
        self.test_button.setEnabled(False)
        self.status_label.setStyleSheet("color: #7a8499;")
        self.status_label.setText("正在连接…")
        self._tester = _Tester(connection)
        self._tester.done.connect(self._on_test_done)
        self._tester.start()

    def _on_test_done(self, ok: bool, message: str) -> None:
        self.test_button.setEnabled(True)
        self.status_label.setStyleSheet("color: #1a9c62;" if ok else "color: #d14343;")
        self.status_label.setText(("✓ " if ok else "✕ ") + message)

    def _save(self) -> None:
        connection = self._collect()
        if connection is None:
            return
        self._connection = connection
        self.accept()

    def connection(self) -> Connection:
        return self._connection

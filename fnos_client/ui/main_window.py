"""主窗口。"""

from __future__ import annotations

import os
import posixpath
import threading

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from ..backends import create_backend
from ..config import AppConfig, ConnectionStore, SettingsStore
from ..db import TaskStore
from ..models import Connection, RemoteEntry
from ..paths import ensure_dir, unique_local_path
from ..transfer.engine import TransferManager
from ..transfer.utils import human_speed, safe_local_name
from .browser import FileBrowser
from .conflict_dialog import OVERWRITE, RENAME, SKIP, ConflictDialog
from .connect_dialog import ConnectDialog
from .dialogs import confirm, describe
from .icon import app_icon
from .settings_dialog import SettingsDialog
from .transfers import TransferPanel

MAX_SCAN_ITEMS = 5000


class _DropPage(QWidget):
    """内容区任意位置都可接收本地文件拖入（上传到当前远程目录）。"""

    filesDropped = Signal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            self.filesDropped.emit(paths)
            event.acceptProposedAction()
        else:
            super().dropEvent(event)


class _ServerRow(QWidget):
    def __init__(self, connection: Connection, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 6, 4, 6)
        layout.setSpacing(2)
        name = QLabel(connection.name or connection.host)
        name.setStyleSheet("font-weight: 600; font-size: 13px;")
        detail = QLabel(f"{connection.protocol.label} · {connection.host}:{connection.port}")
        detail.setObjectName("Hint")
        layout.addWidget(name)
        layout.addWidget(detail)


class MainWindow(QMainWindow):
    uploadsChecked = Signal(object)
    downloadsPrepared = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("飞牛云盘")
        self.resize(1200, 780)
        self.setMinimumSize(980, 640)

        self.connections = ConnectionStore()
        self._settings_store = SettingsStore()
        self.config: AppConfig = self._settings_store.load()
        self.task_store = TaskStore()
        self.manager = TransferManager(self.connections, self.task_store, self.config, self)

        self._active: Connection | None = None
        self._force_quit = False
        self._tray: QSystemTrayIcon | None = None
        self.setWindowIcon(app_icon())
        self._build_ui()
        self._setup_tray()

        self.manager.stats_changed.connect(self._on_stats)
        self.manager.notice.connect(self._on_notice)
        self.manager.task_changed.connect(self._maybe_refresh_browser)
        self.uploadsChecked.connect(self._on_uploads_checked)
        self.downloadsPrepared.connect(self._on_downloads_prepared)
        self._refreshed_uploads: set[str] = set()

        self._refresh_servers()
        self.manager.load_existing()
        self._restore_geometry()

    # ------------------------------------------------------------------
    # 托盘
    # ------------------------------------------------------------------
    def _setup_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        tray = QSystemTrayIcon(app_icon(), self)
        tray.setToolTip("飞牛云盘")

        menu = QMenu()
        show_action = menu.addAction("显示主窗口")
        show_action.triggered.connect(self._show_window)
        pause_action = menu.addAction("全部暂停")
        pause_action.triggered.connect(self.manager.pause_all)
        resume_action = menu.addAction("全部开始")
        resume_action.triggered.connect(self.manager.resume_all)
        menu.addSeparator()
        quit_action = menu.addAction("退出飞牛云盘")
        quit_action.triggered.connect(self._quit_app)
        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        tray.show()
        self._tray = tray

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        # 单击 / 双击托盘图标都直接把主窗口显示到最前
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self._show_window()

    def _show_window(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _quit_app(self) -> None:
        self._force_quit = True
        self.close()

    # ------------------------------------------------------------------
    # 布局
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("Root")
        self.setCentralWidget(root)
        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        outer.addWidget(self._build_sidebar())

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_empty_page())
        self.stack.addWidget(self._build_content_page())
        right_layout.addWidget(self.stack, 1)
        outer.addWidget(right, 1)

        self.speed_label = QLabel("总速度 0 B/s")
        self.task_label = QLabel("进行中 0")
        self.statusBar().addPermanentWidget(self.task_label)
        self.statusBar().addPermanentWidget(self.speed_label)
        self.statusBar().showMessage("就绪")

    def _build_sidebar(self) -> QWidget:
        sidebar = QWidget()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(252)
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(14, 18, 14, 14)
        layout.setSpacing(10)

        brand = QLabel("飞牛云盘")
        brand.setObjectName("Brand")
        brand.setContentsMargins(6, 0, 0, 0)
        sub = QLabel("fnOS 远程文件管理")
        sub.setObjectName("BrandSub")
        sub.setContentsMargins(6, 0, 0, 0)
        layout.addWidget(brand)
        layout.addWidget(sub)
        layout.addSpacing(10)

        header = QHBoxLayout()
        section = QLabel("服务器")
        section.setObjectName("SectionTitle")
        header.addWidget(section)
        header.addStretch(1)
        add_button = QPushButton("+ 添加")
        add_button.setObjectName("Link")
        add_button.clicked.connect(self._add_connection)
        header.addWidget(add_button)
        layout.addLayout(header)

        self.server_list = QListWidget()
        self.server_list.setObjectName("ServerList")
        self.server_list.setSpacing(1)
        self.server_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.server_list.customContextMenuRequested.connect(self._server_context_menu)
        self.server_list.currentRowChanged.connect(self._on_server_selected)
        layout.addWidget(self.server_list, 1)

        layout.addSpacing(6)
        section2 = QLabel("传输任务")
        section2.setObjectName("SectionTitle")
        layout.addWidget(section2)
        self.summary_label = QLabel("暂无任务")
        self.summary_label.setObjectName("Hint")
        self.summary_label.setContentsMargins(2, 0, 2, 0)
        layout.addWidget(self.summary_label)

        settings_button = QPushButton("设置")
        settings_button.clicked.connect(self._open_settings)
        layout.addWidget(settings_button)
        return sidebar

    def _build_empty_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setAlignment(Qt.AlignCenter)
        layout.setSpacing(10)
        title = QLabel("还没有添加服务器")
        title.setStyleSheet("font-size: 18px; font-weight: 600; color: #1d2433;")
        title.setAlignment(Qt.AlignCenter)
        hint = QLabel("添加一台飞牛OS 设备，即可远程浏览、下载和上传文件")
        hint.setObjectName("Hint")
        hint.setAlignment(Qt.AlignCenter)
        button = QPushButton("添加飞牛OS 服务器")
        button.setObjectName("Primary")
        button.setFixedWidth(200)
        button.clicked.connect(self._add_connection)
        layout.addWidget(title)
        layout.addWidget(hint)
        layout.addSpacing(6)
        layout.addWidget(button, alignment=Qt.AlignHCenter)
        return page

    def _build_content_page(self) -> QWidget:
        page = _DropPage()
        page.filesDropped.connect(self._on_page_files_dropped)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        header = QWidget()
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(16, 14, 16, 6)
        header_layout.setSpacing(10)
        self.title_label = QLabel("")
        self.title_label.setStyleSheet("font-size: 17px; font-weight: 600;")
        self.subtitle_label = QLabel("")
        self.subtitle_label.setObjectName("Hint")
        header_layout.addWidget(self.title_label)
        header_layout.addWidget(self.subtitle_label)
        header_layout.addStretch(1)
        self.reconnect_button = QPushButton("重新连接")
        self.reconnect_button.clicked.connect(self._reconnect)
        header_layout.addWidget(self.reconnect_button)
        layout.addWidget(header)

        self.browser = FileBrowser()
        self.browser.downloadRequested.connect(self._on_download)
        self.browser.uploadRequested.connect(self._on_upload)
        self.browser.toast.connect(self._on_notice)

        self.transfers = TransferPanel(self.manager)
        self.transfers.toast.connect(self._on_notice)

        splitter = QSplitter(Qt.Vertical)
        splitter.setHandleWidth(6)
        splitter.setChildrenCollapsible(False)

        browser_wrap = QWidget()
        browser_layout = QVBoxLayout(browser_wrap)
        browser_layout.setContentsMargins(10, 0, 10, 6)
        browser_layout.addWidget(self.browser)
        splitter.addWidget(browser_wrap)

        transfer_wrap = QWidget()
        transfer_layout = QVBoxLayout(transfer_wrap)
        transfer_layout.setContentsMargins(16, 4, 16, 12)
        transfer_layout.addWidget(self.transfers)
        splitter.addWidget(transfer_wrap)
        splitter.setSizes([460, 300])
        layout.addWidget(splitter, 1)
        return page

    # ------------------------------------------------------------------
    # 服务器列表
    # ------------------------------------------------------------------
    def _refresh_servers(self, select_id: str | None = None) -> None:
        self.server_list.blockSignals(True)
        self.server_list.clear()
        for connection in self.connections.all():
            item = QListWidgetItem()
            item.setSizeHint(QSize(0, 54))
            item.setData(Qt.UserRole, connection.id)
            self.server_list.addItem(item)
            self.server_list.setItemWidget(item, _ServerRow(connection))
        self.server_list.blockSignals(False)

        if not self.connections.all():
            self.stack.setCurrentIndex(0)
            self._active = None
            return

        target_row = 0
        if select_id:
            for row in range(self.server_list.count()):
                if self.server_list.item(row).data(Qt.UserRole) == select_id:
                    target_row = row
                    break
        self.server_list.blockSignals(True)
        self.server_list.setCurrentRow(target_row)
        self.server_list.blockSignals(False)
        self._activate(self.connections.all()[target_row])

    def _on_server_selected(self, row: int) -> None:
        if row < 0:
            return
        item = self.server_list.item(row)
        if item is None:
            return
        connection = self.connections.get(item.data(Qt.UserRole))
        if connection is None or (self._active and self._active.id == connection.id):
            return
        self._activate(connection)

    def _activate(self, connection: Connection) -> None:
        self._active = connection
        self.stack.setCurrentIndex(1)
        self.title_label.setText(connection.name or connection.host)
        self.subtitle_label.setText(
            f"{connection.protocol.label} · {connection.host}:{connection.port}"
        )
        self.browser.open_connection(connection)

    def _reconnect(self) -> None:
        if self._active is not None:
            self.browser.open_connection(self._active)

    def _server_context_menu(self, position) -> None:
        item = self.server_list.itemAt(position)
        if item is None:
            return
        connection = self.connections.get(item.data(Qt.UserRole))
        if connection is None:
            return
        menu = QMenu(self)
        connect_action = menu.addAction("连接")
        edit_action = menu.addAction("编辑")
        test_action = menu.addAction("测试连接")
        menu.addSeparator()
        delete_action = menu.addAction("删除")
        chosen = menu.exec(self.server_list.mapToGlobal(position))
        if chosen is connect_action:
            self._activate(connection)
        elif chosen is edit_action:
            self._edit_connection(connection)
        elif chosen is test_action:
            self._test_connection(connection)
        elif chosen is delete_action:
            self._delete_connection(connection)

    def _add_connection(self) -> None:
        dialog = ConnectDialog(parent=self)
        if dialog.exec() != ConnectDialog.Accepted:
            return
        connection = dialog.connection()
        self.connections.upsert(connection)
        self._refresh_servers(select_id=connection.id)

    def _edit_connection(self, connection: Connection) -> None:
        dialog = ConnectDialog(connection, parent=self)
        if dialog.exec() != ConnectDialog.Accepted:
            return
        updated = dialog.connection()
        self.connections.upsert(updated)
        self._refresh_servers(select_id=updated.id)

    def _test_connection(self, connection: Connection) -> None:
        from .connect_dialog import _Tester

        self.statusBar().showMessage(f"正在测试 {connection.name or connection.host} …")

        def done(ok: bool, message: str) -> None:
            self.statusBar().showMessage(("连接成功：" if ok else "连接失败：") + message, 8000)
            if not ok:
                QMessageBox.warning(self, "连接失败", message)

        tester = _Tester(connection)
        tester.done.connect(done)
        tester.start()
        self._tester_ref = tester

    def _delete_connection(self, connection: Connection) -> None:
        answer = QMessageBox.question(
            self,
            "删除服务器",
            f"确定要删除「{connection.name or connection.host}」吗？\n已完成的传输记录会保留。",
        )
        if answer != QMessageBox.Yes:
            return
        self.connections.remove(connection.id)
        if self._active is not None and self._active.id == connection.id:
            self.browser.clear()
            self._active = None
        self._refresh_servers()

    # ------------------------------------------------------------------
    # 传输
    # ------------------------------------------------------------------
    def _on_download(self, entries: list[RemoteEntry], remote_path: str) -> None:
        if self._active is None or not entries:
            return
        target = ensure_dir(self.config.effective_download_dir())
        names = [f"{entry.name}（文件夹）" if entry.is_dir else entry.name for entry in entries]
        message = f"将下载以下内容到：\n{target}\n\n{describe(names)}\n\n是否继续？"
        if not confirm(self, "确认下载", message):
            return
        files = [entry for entry in entries if not entry.is_dir]
        folders = [entry for entry in entries if entry.is_dir]
        if files:
            items = [
                {
                    "remote": entry.path,
                    "local": unique_local_path(target, safe_local_name(entry.name)),
                    "size": entry.size,
                }
                for entry in files
            ]
            self.manager.add_downloads(self._active, items)
            self._on_notice("info", f"已添加 {len(items)} 个下载任务，保存到 {target}")
        if folders:
            self.statusBar().showMessage("正在扫描文件夹…")
            threading.Thread(
                target=self._prepare_download,
                args=(self._active, folders, target),
                daemon=True,
            ).start()

    def _prepare_download(self, connection: Connection, folders: list[RemoteEntry], target_dir: str) -> None:
        items: list[dict] = []
        empty_dirs: list[str] = []
        error = ""
        try:
            backend = create_backend(connection)
            backend.connect()
            try:
                for folder in folders:
                    base = unique_local_path(target_dir, safe_local_name(folder.name))
                    self._walk_remote(backend, folder.path, base, items, empty_dirs)
            finally:
                backend.close()
        except Exception as exc:  # noqa: BLE001
            error = str(exc) or exc.__class__.__name__
        self.downloadsPrepared.emit(
            {
                "connection_id": connection.id,
                "items": items,
                "dirs": empty_dirs,
                "error": error,
            }
        )

    def _walk_remote(
        self,
        backend,
        remote_root: str,
        local_root: str,
        items: list[dict],
        empty_dirs: list[str],
    ) -> None:
        stack = [(remote_root, local_root)]
        while stack:
            remote_dir, local_dir = stack.pop()
            children = backend.list_dir(remote_dir)
            if not children:
                empty_dirs.append(local_dir)
                continue
            for child in children:
                if child.is_dir:
                    stack.append(
                        (child.path, os.path.join(local_dir, safe_local_name(child.name)))
                    )
                else:
                    items.append(
                        {
                            "remote": child.path,
                            "local": os.path.join(local_dir, safe_local_name(child.name)),
                            "size": child.size,
                        }
                    )
                    if len(items) >= MAX_SCAN_ITEMS:
                        return

    def _on_downloads_prepared(self, payload: dict) -> None:
        connection = self.connections.get(payload.get("connection_id", ""))
        if connection is None:
            return
        error = payload.get("error") or ""
        if error:
            self._on_notice("error", f"扫描文件夹失败：{error}")
        for directory in payload.get("dirs", []):
            try:
                os.makedirs(directory, exist_ok=True)
            except OSError:
                pass
        items = payload.get("items", [])
        if items:
            self.manager.add_downloads(connection, items)
            self._on_notice("info", f"已添加 {len(items)} 个下载任务（文件夹已展开）")
        elif not error:
            self._on_notice("warning", "所选文件夹中没有文件")
        self.statusBar().showMessage("就绪", 3000)

    def _on_page_files_dropped(self, paths: list[str]) -> None:
        if self._active is None:
            self._on_notice("warning", "请先选择一个服务器")
            return
        remote_dir = self.browser.current_path
        names = [os.path.basename(path.rstrip("\\/")) or path for path in paths]
        message = f"将上传到远程目录：\n{remote_dir}\n\n{describe(names)}\n\n是否继续？"
        if not confirm(self, "确认上传", message):
            return
        self._on_upload(paths, remote_dir)

    def _on_upload(self, paths: list[str], remote_dir: str) -> None:
        if self._active is None:
            return
        files = [path for path in paths if os.path.isfile(path)]
        folders = [path for path in paths if os.path.isdir(path)]
        if not files and not folders:
            return
        threading.Thread(
            target=self._prepare_upload,
            args=(self._active, files, folders, remote_dir),
            daemon=True,
        ).start()

    def _prepare_upload(
        self,
        connection: Connection,
        files: list[str],
        folders: list[str],
        remote_dir: str,
    ) -> None:
        """后台展开文件夹并检查重名，结果发回主线程。"""
        items: list[dict] = []
        conflicts: list[str] = []
        renames: dict[int, str] = {}
        error = ""
        try:
            backend = create_backend(connection)
            backend.connect()
            try:
                for path in files:
                    items.append(
                        {
                            "local": path,
                            "remote_dir": remote_dir,
                            "name": os.path.basename(path),
                        }
                    )
                for folder in folders:
                    remote_root = posixpath.join(
                        "/" + remote_dir.strip("/"), os.path.basename(folder)
                    )
                    for local_file, remote_sub, name in self._walk_local(folder, remote_root):
                        items.append(
                            {"local": local_file, "remote_dir": remote_sub, "name": name}
                        )
                # 按目录批量列一次，避免每个文件都发一次 PROPFIND/stat
                cache: dict[str, set[str]] = {}
                used: dict[str, set[str]] = {}
                for index, item in enumerate(items):
                    directory = item["remote_dir"]
                    if directory not in cache:
                        try:
                            cache[directory] = {child.name for child in backend.list_dir(directory)}
                        except Exception:  # noqa: BLE001 - 目录不存在视为无同名
                            cache[directory] = set()
                    existing = cache[directory]
                    if item["name"] not in existing:
                        continue
                    conflicts.append(item["name"])
                    reserved = used.setdefault(directory, set())
                    stem, ext = posixpath.splitext(item["name"])
                    for number in range(1, 1000):
                        candidate = f"{stem}({number}){ext}"
                        if candidate not in existing and candidate not in reserved:
                            reserved.add(candidate)
                            renames[index] = candidate
                            break
            finally:
                backend.close()
        except Exception as exc:  # noqa: BLE001 - 检查失败时退化为直接上传
            error = str(exc) or exc.__class__.__name__
        self.uploadsChecked.emit(
            {
                "connection_id": connection.id,
                "items": items,
                "conflicts": conflicts,
                "renames": renames,
                "error": error,
            }
        )

    def _walk_local(self, root_local: str, remote_root: str) -> list[tuple[str, str, str]]:
        result: list[tuple[str, str, str]] = []
        for current, _dirs, names in os.walk(root_local):
            relative = os.path.relpath(current, root_local)
            remote_sub = (
                remote_root
                if relative == "."
                else posixpath.join(remote_root, relative.replace(os.sep, "/"))
            )
            for name in names:
                result.append((os.path.join(current, name), remote_sub, name))
                if len(result) >= MAX_SCAN_ITEMS:
                    return result
        return result

    def _on_uploads_checked(self, payload: dict) -> None:
        connection = self.connections.get(payload.get("connection_id", ""))
        if connection is None:
            return
        items: list[dict] = payload.get("items", [])
        conflicts: list[str] = payload.get("conflicts", [])
        renames: dict[int, str] = payload.get("renames", {})
        error = payload.get("error") or ""
        if error:
            self._on_notice("warning", f"部分检查未完成：{error}")
        if not items:
            self._on_notice("warning", "没有可上传的文件")
            return

        mode = OVERWRITE
        if conflicts:
            dialog = ConflictDialog(conflicts, self)
            if dialog.exec() != QDialog.Accepted:
                self._on_notice("info", "已取消上传")
                return
            mode = dialog.mode

        batch: list[dict] = []
        skipped = 0
        for index, item in enumerate(items):
            name = item["name"]
            if index in renames:
                if mode == SKIP:
                    skipped += 1
                    continue
                if mode == RENAME:
                    name = renames[index]
            batch.append(
                {"local": item["local"], "remote_dir": item["remote_dir"], "name": name}
            )

        if not batch:
            self._on_notice("info", "所有同名文件已跳过")
            return
        self.manager.add_uploads(connection, batch)
        message = f"已添加 {len(batch)} 个上传任务"
        if skipped:
            message += f"，跳过 {skipped} 个同名文件"
        self._on_notice("info", message)
        QTimer.singleShot(1500, self._refresh_after_upload)

    def _refresh_after_upload(self) -> None:
        if self._active is not None:
            self.browser.refresh()

    def _maybe_refresh_browser(self, task_id: str) -> None:
        from ..models import TaskKind, TaskState

        task = self.manager.task(task_id)
        if task is None or task.kind is not TaskKind.UPLOAD or task.state is not TaskState.COMPLETED:
            return
        if task_id in self._refreshed_uploads:
            return
        self._refreshed_uploads.add(task_id)
        if os.path.dirname(task.remote_path) == self.browser.current_path:
            from PySide6.QtCore import QTimer

            QTimer.singleShot(300, self._refresh_after_upload)

    def _on_notice(self, level: str, message: str) -> None:
        prefix = {"error": "失败：", "warning": "提示：", "info": ""}.get(level, "")
        self.statusBar().showMessage(prefix + message, 8000)
        if self._tray is not None and not self.isVisible() and level in ("error", "warning"):
            self._tray.showMessage("飞牛云盘", message, QSystemTrayIcon.Warning, 6000)

    def _on_stats(self, stats: dict) -> None:
        self.speed_label.setText(f"总速度 {human_speed(stats.get('speed', 0))}")
        self.task_label.setText(f"进行中 {stats.get('running', 0)}")
        running = stats.get("running", 0)
        queued = stats.get("queued", 0)
        paused = stats.get("paused", 0)
        if running or queued or paused:
            self.summary_label.setText(
                f"进行中 {running} · 等待 {queued} · 已暂停 {paused}"
            )
        else:
            self.summary_label.setText("暂无进行中的任务")

    def _open_settings(self) -> None:
        dialog = SettingsDialog(self.config, self)
        if dialog.exec() == SettingsDialog.Accepted:
            self._settings_store.save(self.config)
            self.statusBar().showMessage("设置已保存", 4000)

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    def _restore_geometry(self) -> None:
        from PySide6.QtCore import QSettings

        settings = QSettings("fnosPCer", "fnosPCer")
        geometry = settings.value("window/geometry")
        if geometry is not None:
            self.restoreGeometry(geometry)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        if not self._force_quit and self.config.close_to_tray and self._tray is not None:
            event.ignore()
            self.hide()
            self._tray.showMessage(
                "飞牛云盘",
                "已最小化到右下角托盘，传输任务会在后台继续。\n双击托盘图标可重新打开。",
                QSystemTrayIcon.Information,
                4000,
            )
            return
        self._shutdown()
        event.accept()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _shutdown(self) -> None:
        from PySide6.QtCore import QSettings

        settings = QSettings("fnosPCer", "fnosPCer")
        settings.setValue("window/geometry", self.saveGeometry())
        try:
            self.manager.shutdown()
        finally:
            self.browser.clear()
            self._settings_store.save(self.config)
        if self._tray is not None:
            self._tray.hide()

"""远程文件浏览视图。"""

from __future__ import annotations

import os
import posixpath
import threading

from PySide6.QtCore import QMimeData, QModelIndex, QSortFilterProxyModel, Qt, Signal
from PySide6.QtGui import QDrag, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from ..backends import StorageError, create_backend
from ..models import Connection, RemoteEntry
from ..transfer.utils import human_size, human_time
from .dialogs import confirm, describe

MIME_REMOTE = "application/x-fnos-remote-paths"


class _DropTable(QTableView):
    """支持两类拖拽：从资源管理器拖入上传、列表内拖到文件夹移动。"""

    filesDropped = Signal(list)
    remoteDropRequested = Signal(list, QModelIndex)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDrop)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setDropIndicatorShown(False)
        self.paths_provider = None

    # -- 拖入 -----------------------------------------------------
    def dragEnterEvent(self, event) -> None:  # noqa: N802
        mime = event.mimeData()
        if mime.hasUrls() or mime.hasFormat(MIME_REMOTE):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        mime = event.mimeData()
        if mime.hasUrls():
            event.acceptProposedAction()
            return
        if mime.hasFormat(MIME_REMOTE) and self.indexAt(event.position().toPoint()).isValid():
            event.acceptProposedAction()
            return
        event.ignore()

    def dropEvent(self, event) -> None:  # noqa: N802
        mime = event.mimeData()
        if mime.hasUrls():
            paths = [url.toLocalFile() for url in mime.urls() if url.isLocalFile()]
            if paths:
                self.filesDropped.emit(paths)
                event.acceptProposedAction()
            return
        if mime.hasFormat(MIME_REMOTE):
            paths = [p for p in bytes(mime.data(MIME_REMOTE)).decode("utf-8").split("\n") if p]
            index = self.indexAt(event.position().toPoint())
            if paths and index.isValid():
                self.remoteDropRequested.emit(paths, index)
                event.acceptProposedAction()
            return
        event.ignore()

    # -- 拖出 -----------------------------------------------------
    def startDrag(self, supported_actions) -> None:  # noqa: N802
        paths = self.paths_provider() if self.paths_provider else []
        if not paths:
            return
        mime = QMimeData()
        mime.setData(MIME_REMOTE, "\n".join(paths).encode("utf-8"))
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.MoveAction)


class FileBrowser(QWidget):
    downloadRequested = Signal(list, str)
    uploadRequested = Signal(list, str)
    toast = Signal(str, str)

    _loaded = Signal(object, object)
    _failed = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._connection: Connection | None = None
        self._backend = None
        self._path: str = "/"
        self._busy = False
        self._lock = threading.Lock()
        self._last_paths: dict[str, str] = {}
        self._entries: dict[int, RemoteEntry] = {}
        self._pending_status = ""

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 10)
        layout.setSpacing(10)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)

        self.up_button = QPushButton("↑ 上级")
        self.up_button.setFixedWidth(76)
        self.up_button.clicked.connect(self.go_up)
        toolbar.addWidget(self.up_button)

        self.path_edit = QLineEdit("/")
        self.path_edit.setPlaceholderText("远程路径")
        self.path_edit.returnPressed.connect(self._on_path_entered)
        toolbar.addWidget(self.path_edit, 1)

        self.refresh_button = QPushButton("刷新")
        self.refresh_button.clicked.connect(self.refresh)
        toolbar.addWidget(self.refresh_button)

        self.new_folder_button = QPushButton("新建文件夹")
        self.new_folder_button.clicked.connect(self._create_folder)
        toolbar.addWidget(self.new_folder_button)

        self.upload_button = QPushButton("上传")
        self.upload_button.clicked.connect(self._pick_upload)
        toolbar.addWidget(self.upload_button)

        self.download_button = QPushButton("下载")
        self.download_button.setObjectName("Primary")
        self.download_button.clicked.connect(self._emit_download)
        toolbar.addWidget(self.download_button)

        layout.addLayout(toolbar)

        self.model = QStandardItemModel(0, 4, self)
        self.model.setHorizontalHeaderLabels(["名称", "大小", "类型", "修改时间"])
        self.proxy = QSortFilterProxyModel(self)
        self.proxy.setSourceModel(self.model)
        self.proxy.setSortRole(Qt.UserRole)
        self.proxy.setSortCaseSensitivity(Qt.CaseInsensitive)

        self.table = _DropTable()
        self.table.setModel(self.proxy)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(0, Qt.AscendingOrder)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.horizontalHeader().setHighlightSections(False)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Fixed)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Fixed)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Fixed)
        self.table.setColumnWidth(1, 110)
        self.table.setColumnWidth(2, 120)
        self.table.setColumnWidth(3, 150)
        self.table.doubleClicked.connect(self._on_double_click)
        self.table.filesDropped.connect(self._on_files_dropped)
        self.table.remoteDropRequested.connect(self._on_remote_drop)
        self.table.customContextMenuRequested.connect(self._on_context_menu)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.paths_provider = self._drag_paths
        layout.addWidget(self.table, 1)

        self.status_label = QLabel("请选择一个服务器")
        self.status_label.setObjectName("Hint")
        layout.addWidget(self.status_label)

        self._loaded.connect(self._on_loaded)
        self._failed.connect(self._on_failed)

    # ------------------------------------------------------------------
    # 连接与导航
    # ------------------------------------------------------------------
    @property
    def connection(self) -> Connection | None:
        return self._connection

    @property
    def current_path(self) -> str:
        return self._path

    def open_connection(self, connection: Connection) -> None:
        self._connection = connection
        self._entries.clear()
        self.model.setRowCount(0)
        self._set_busy(True, "正在连接服务器…")
        self._spawn(self._connect_worker, connection)

    def _connect_worker(self, connection: Connection):
        with self._lock:
            self._close_backend()
            backend = create_backend(connection)
            backend.connect()
            self._backend = backend
            path = self._last_paths.get(connection.id) or backend.initial_path
            try:
                entries = backend.list_dir(path)
            except StorageError:
                path = backend.initial_path
                entries = backend.list_dir(path)
            return path, entries

    def refresh(self) -> None:
        if self._connection is None or self._busy:
            return
        path = self._path
        self._set_busy(True, "正在读取目录…")
        self._spawn(lambda: self._list_worker(path))

    def navigate(self, path: str) -> None:
        if self._connection is None or self._busy:
            return
        target = posixpath.normpath(path if path.startswith("/") else "/" + path)
        if self._busy:
            return
        self._set_busy(True, "正在读取目录…")
        self._spawn(lambda: self._list_worker(target))

    def go_up(self) -> None:
        if self._path in ("/", ""):
            return
        self.navigate(posixpath.dirname(self._path) or "/")

    def _list_worker(self, path: str):
        with self._lock:
            if self._backend is None:
                raise StorageError("尚未连接服务器")
            return path, self._backend.list_dir(path)

    def _on_path_entered(self) -> None:
        self.navigate(self.path_edit.text().strip() or "/")

    def _spawn(self, fn, *args) -> None:
        def worker() -> None:
            try:
                result = fn(*args)
            except Exception as exc:  # noqa: BLE001
                self._failed.emit(str(exc) or exc.__class__.__name__)
                return
            self._loaded.emit(result[0], result[1])

        threading.Thread(target=worker, daemon=True).start()

    def _on_loaded(self, path, entries) -> None:
        self._path = path
        if self._connection is not None:
            self._last_paths[self._connection.id] = path
        self.path_edit.setText(path)
        self._populate(entries)
        self._set_busy(False, self._pending_status or f"共 {len(entries)} 项")
        self._pending_status = ""

    def _on_failed(self, message: str) -> None:
        self._pending_status = ""
        self._set_busy(False, "")
        self.status_label.setText(f"加载失败：{message}")
        self.toast.emit("error", f"加载失败：{message}")

    def _populate(self, entries) -> None:
        self.model.setRowCount(0)
        self._entries.clear()
        style = self.style()
        dir_icon = style.standardIcon(style.StandardPixmap.SP_DirIcon)
        file_icon = style.standardIcon(style.StandardPixmap.SP_FileIcon)
        for row, entry in enumerate(entries):
            name_item = QStandardItem(dir_icon if entry.is_dir else file_icon, entry.name)
            name_item.setData(("0" if entry.is_dir else "1") + entry.name.lower(), Qt.UserRole)
            name_item.setData(row, Qt.UserRole + 1)

            size_item = QStandardItem("--" if entry.is_dir else human_size(entry.size))
            size_item.setData(-1 if entry.is_dir else entry.size, Qt.UserRole)
            size_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)

            type_item = QStandardItem(entry.kind_label)
            type_item.setData(entry.kind_label, Qt.UserRole)

            time_item = QStandardItem(human_time(entry.mtime))
            time_item.setData(entry.mtime, Qt.UserRole)

            for item in (name_item, size_item, type_item, time_item):
                item.setEditable(False)
            self.model.appendRow([name_item, size_item, type_item, time_item])
            self._entries[row] = entry

    # ------------------------------------------------------------------
    # 选择与动作
    # ------------------------------------------------------------------
    def selected_entries(self) -> list[RemoteEntry]:
        result = []
        for index in self.table.selectionModel().selectedRows():
            source = self.proxy.mapToSource(index)
            item = self.model.item(source.row(), 0)
            if item is None:
                continue
            row = item.data(Qt.UserRole + 1)
            entry = self._entries.get(row)
            if entry is not None:
                result.append(entry)
        return result

    def _on_double_click(self, index: QModelIndex) -> None:
        source = self.proxy.mapToSource(index)
        item = self.model.item(source.row(), 0)
        if item is None:
            return
        entry = self._entries.get(item.data(Qt.UserRole + 1))
        if entry is None:
            return
        if entry.is_dir:
            self.navigate(entry.path)
        else:
            self.downloadRequested.emit([entry], self._path)

    def _emit_download(self) -> None:
        entries = self.selected_entries()
        if not entries:
            self.toast.emit("warning", "请先选择要下载的文件或文件夹")
            return
        self.downloadRequested.emit(entries, self._path)

    def _pick_upload(self) -> None:
        if self._connection is None:
            return
        menu = QMenu(self.upload_button)
        file_action = menu.addAction("上传文件…")
        folder_action = menu.addAction("上传文件夹…")
        anchor = self.upload_button.mapToGlobal(self.upload_button.rect().bottomLeft())
        chosen = menu.exec(anchor)
        if chosen is file_action:
            paths, _ = QFileDialog.getOpenFileNames(self, "选择要上传的文件")
            if paths:
                self.uploadRequested.emit(paths, self._path)
        elif chosen is folder_action:
            directory = QFileDialog.getExistingDirectory(self, "选择要上传的文件夹")
            if directory:
                self.uploadRequested.emit([directory], self._path)

    def _on_files_dropped(self, paths: list) -> None:
        if self._connection is None:
            return
        if not paths:
            return
        names = [os.path.basename(path.rstrip("\\/")) or path for path in paths]
        message = f"将上传到远程目录：\n{self._path}\n\n{describe(names)}\n\n是否继续？"
        if not confirm(self, "确认上传", message):
            return
        self.uploadRequested.emit(paths, self._path)

    # -- 远程管理：新建 / 重命名 / 删除 -----------------------------
    def _entry_at(self, index: QModelIndex) -> RemoteEntry | None:
        if not index.isValid():
            return None
        source = self.proxy.mapToSource(index)
        item = self.model.item(source.row(), 0)
        if item is None:
            return None
        return self._entries.get(item.data(Qt.UserRole + 1))

    def _run_action(self, status: str, fn, done_message: str = "") -> None:
        if self._connection is None or self._busy:
            return
        self._set_busy(True, status)
        self._pending_status = done_message
        self._spawn(fn)

    def _create_folder(self) -> None:
        if self._connection is None or self._busy:
            return
        name, ok = QInputDialog.getText(self, "新建文件夹", "文件夹名称：")
        name = (name or "").strip()
        if not ok or not name:
            return
        if "/" in name or "\\" in name:
            self.toast.emit("warning", "名称不能包含斜杠")
            return
        target = posixpath.join(self._path, name)
        self._run_action(
            "正在创建文件夹…", lambda: self._mkdir_worker(target), f"已创建「{name}」"
        )

    def _mkdir_worker(self, target: str):
        with self._lock:
            if self._backend is None:
                raise StorageError("尚未连接服务器")
            self._backend.mkdirs(target)
            return self._path, self._backend.list_dir(self._path)

    def _rename_selected(self) -> None:
        entries = self.selected_entries()
        if len(entries) != 1:
            self.toast.emit("warning", "请选择一个文件或文件夹后重命名")
            return
        entry = entries[0]
        name, ok = QInputDialog.getText(self, "重命名", "新名称：", text=entry.name)
        name = (name or "").strip()
        if not ok or not name or name == entry.name:
            return
        if "/" in name or "\\" in name:
            self.toast.emit("warning", "名称不能包含斜杠")
            return
        target = posixpath.join(posixpath.dirname(entry.path), name)
        self._run_action(
            "正在重命名…",
            lambda: self._rename_worker(entry.path, target),
            f"已重命名为「{name}」",
        )

    def _rename_worker(self, source: str, target: str):
        with self._lock:
            if self._backend is None:
                raise StorageError("尚未连接服务器")
            if target != source and self._backend.exists(target):
                raise StorageError("同名文件已存在")
            self._backend.move(source, target)
            return self._path, self._backend.list_dir(self._path)

    def _delete_selected(self) -> None:
        entries = self.selected_entries()
        if not entries:
            self.toast.emit("warning", "请先选择要删除的内容")
            return
        has_folder = any(entry.is_dir for entry in entries)
        message = f"确定要删除选中的 {len(entries)} 项吗？"
        message += (
            "\n文件夹内的所有内容会一并删除，且无法恢复。"
            if has_folder
            else "\n删除后无法恢复。"
        )
        answer = QMessageBox.question(
            self, "删除远程文件", message, QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        )
        if answer != QMessageBox.Yes:
            return
        targets = [(entry.path, entry.is_dir) for entry in entries]
        self._run_action(
            f"正在删除 {len(entries)} 项…",
            lambda: self._delete_worker(targets),
            f"已删除 {len(entries)} 项",
        )

    def _delete_worker(self, targets: list[tuple[str, bool]]):
        with self._lock:
            if self._backend is None:
                raise StorageError("尚未连接服务器")
            for path, is_dir in targets:
                self._backend.delete(path, recursive=is_dir)
            return self._path, self._backend.list_dir(self._path)

    def _on_context_menu(self, position) -> None:
        if self._connection is None:
            return
        index = self.table.indexAt(position)
        entry = self._entry_at(index) if index.isValid() else None
        if entry is not None and not self.table.selectionModel().isRowSelected(
            index.row(), QModelIndex()
        ):
            self.table.selectRow(index.row())

        menu = QMenu(self)
        open_action = menu.addAction("打开") if entry is not None and entry.is_dir else None
        download_action = menu.addAction("下载") if entry is not None else None
        menu.addSeparator()
        new_folder_action = menu.addAction("新建文件夹")
        rename_action = menu.addAction("重命名") if entry is not None else None
        delete_action = menu.addAction("删除") if entry is not None else None
        menu.addSeparator()
        refresh_action = menu.addAction("刷新")

        chosen = menu.exec(self.table.viewport().mapToGlobal(position))
        if chosen is None:
            return
        if chosen is open_action:
            self.navigate(entry.path)
        elif chosen is download_action:
            self.downloadRequested.emit(self.selected_entries(), self._path)
        elif chosen is new_folder_action:
            self._create_folder()
        elif chosen is rename_action:
            self._rename_selected()
        elif chosen is delete_action:
            self._delete_selected()
        elif chosen is refresh_action:
            self.refresh()

    # -- 列表内拖动移动 ---------------------------------------------
    def _drag_paths(self) -> list[str]:
        return [entry.path for entry in self.selected_entries()]

    def _on_remote_drop(self, paths: list, index) -> None:
        if self._connection is None or self._busy:
            return
        source = self.proxy.mapToSource(index)
        item = self.model.item(source.row(), 0)
        if item is None:
            return
        entry = self._entries.get(item.data(Qt.UserRole + 1))
        if entry is None or not entry.is_dir:
            self.toast.emit("warning", "请拖到文件夹上")
            return
        target = entry.path
        safe = [
            path
            for path in paths
            if target != path and not target.startswith(path.rstrip("/") + "/")
        ]
        if len(safe) != len(paths):
            self.toast.emit("warning", "不能把文件夹移动到它自己里面")
        if safe:
            names = [posixpath.basename(item) for item in safe]
            message = f"将把以下内容移动到：\n{target}\n\n{describe(names)}\n\n是否继续？"
            if confirm(self, "确认移动", message):
                self.move_items(safe, target)

    def move_items(self, paths: list[str], destination: str) -> None:
        self._set_busy(True, "正在移动…")
        self._pending_status = f"已移动 {len(paths)} 项"
        self._spawn(lambda: self._move_worker(paths, destination))

    def _move_worker(self, paths: list[str], destination: str):
        with self._lock:
            if self._backend is None:
                raise StorageError("尚未连接服务器")
            for source in paths:
                name = posixpath.basename(source)
                target = self._unique_remote(destination, name)
                if target == source:
                    continue
                self._backend.move(source, target)
            return self._path, self._backend.list_dir(self._path)

    def _unique_remote(self, directory: str, name: str) -> str:
        assert self._backend is not None
        candidate = posixpath.join(directory, name)
        if not self._backend.exists(candidate):
            return candidate
        stem, ext = posixpath.splitext(name)
        for index in range(1, 1000):
            candidate = posixpath.join(directory, f"{stem}({index}){ext}")
            if not self._backend.exists(candidate):
                return candidate
        return candidate

    # ------------------------------------------------------------------
    def _set_busy(self, busy: bool, message: str = "") -> None:
        self._busy = busy
        for widget in (
            self.up_button,
            self.refresh_button,
            self.new_folder_button,
            self.upload_button,
            self.download_button,
        ):
            widget.setEnabled(not busy and self._connection is not None)
        self.table.setEnabled(not busy)
        if message:
            self.status_label.setText(message)
        self.up_button.setEnabled(not busy and self._connection is not None and self._path not in ("/", ""))

    def clear(self) -> None:
        self._connection = None
        self._path = "/"
        self.model.setRowCount(0)
        self._entries.clear()
        self.path_edit.setText("/")
        self.status_label.setText("请选择一个服务器")
        self._set_busy(False)
        with self._lock:
            self._close_backend()

    def _close_backend(self) -> None:
        if self._backend is not None:
            try:
                self._backend.close()
            except Exception:
                pass
            self._backend = None

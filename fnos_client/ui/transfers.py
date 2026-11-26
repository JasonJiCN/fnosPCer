"""传输任务面板。

为支撑成百上千个任务，这里使用 QAbstractTableModel + 委托自绘进度条，
不再为每一行创建 QProgressBar / 按钮控件，也不会在新增任务时重建整张表。
"""

from __future__ import annotations

import os

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QStyle,
    QStyledItemDelegate,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from ..models import TaskKind, TaskState, TransferTask
from ..transfer.engine import TransferManager
from ..transfer.utils import human_size, human_speed, open_in_explorer

ACCENT = "#2f6bff"
ACTION_COLUMN = 5
ACTION_LABELS = {"pause": "暂停", "resume": "继续", "open": "打开"}


def _action_for(task: TransferTask) -> str | None:
    if task.state in (TaskState.RUNNING, TaskState.QUEUED):
        return "pause"
    if task.state in (TaskState.PAUSED, TaskState.FAILED, TaskState.CANCELED):
        return "resume"
    if task.state is TaskState.COMPLETED and task.kind is TaskKind.DOWNLOAD:
        return "open"
    return None


class TaskModel(QAbstractTableModel):
    HEADERS = ["名称", "大小", "进度", "速度", "状态", "操作"]
    ACTION_ROLE = Qt.UserRole + 1
    TASK_ROLE = Qt.UserRole + 2

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tasks: list[TransferTask] = []
        self._row_of: dict[str, int] = {}

    # -- Qt 接口 --------------------------------------------------
    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._tasks)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.DisplayRole):  # noqa: N802
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.HEADERS[section]
        return None

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self._tasks)):
            return None
        task = self._tasks[index.row()]
        column = index.column()
        if role == self.TASK_ROLE:
            return task
        if role == self.ACTION_ROLE:
            return _action_for(task) if column == ACTION_COLUMN else None
        if role == Qt.DisplayRole:
            if column == 0:
                return task.name
            if column == 1:
                return human_size(task.size)
            if column == 2:
                return task.progress
            if column == 3:
                if task.state is not TaskState.RUNNING:
                    return "-"
                text = human_speed(task.speed)
                if task.size > task.transferred and task.speed > 0:
                    remain = (task.size - task.transferred) / task.speed
                    text += f"  {int(remain // 60)}:{int(remain % 60):02d}"
                return text
            if column == 4:
                return task.state.label
            if column == ACTION_COLUMN:
                return ACTION_LABELS.get(_action_for(task) or "", "")
        if role == Qt.TextAlignmentRole and column in (1, 3, ACTION_COLUMN):
            return int(Qt.AlignRight | Qt.AlignVCenter) if column in (1, 3) else int(
                Qt.AlignCenter
            )
        if role == Qt.ForegroundRole:
            if column == 4:
                return {
                    TaskState.FAILED: QColor("#d14343"),
                    TaskState.COMPLETED: QColor("#1a9c62"),
                    TaskState.PAUSED: QColor("#b07d1a"),
                    TaskState.CANCELED: QColor("#8a93a6"),
                }.get(task.state, QColor("#1d2433"))
            if column == ACTION_COLUMN:
                return QColor(ACCENT)
            if column == 3:
                return QColor("#7a8499")
        if role == Qt.ToolTipRole:
            if column == 0:
                return (
                    f"远程：{task.remote_path}\n本地：{task.local_path}\n来源：{task.connection_name}"
                )
            if column == 4:
                if task.error:
                    return task.error
                if task.state is TaskState.PAUSED:
                    return "已暂停，继续时从断点处恢复"
        return None

    # -- 数据操作 --------------------------------------------------
    def set_tasks(self, tasks: list[TransferTask]) -> None:
        self.beginResetModel()
        self._tasks = list(tasks)
        self._row_of = {task.id: row for row, task in enumerate(self._tasks)}
        self.endResetModel()

    def task_at(self, row: int) -> TransferTask | None:
        if 0 <= row < len(self._tasks):
            return self._tasks[row]
        return None

    def row_of(self, task_id: str) -> int | None:
        return self._row_of.get(task_id)

    def update_task(self, task_id: str) -> None:
        row = self._row_of.get(task_id)
        if row is None:
            return
        self.dataChanged.emit(self.index(row, 0), self.index(row, len(self.HEADERS) - 1))


class ProgressDelegate(QStyledItemDelegate):
    """自绘进度条，避免为每一行创建控件。"""

    def paint(self, painter: QPainter, option, index: QModelIndex) -> None:
        if index.column() != 2:
            super().paint(painter, option, index)
            return
        task = index.data(TaskModel.TASK_ROLE)
        fraction = 0.0
        raw = index.data(Qt.DisplayRole)
        try:
            fraction = float(raw)
        except (TypeError, ValueError):
            fraction = 0.0
        fraction = max(0.0, min(1.0, fraction))

        painter.save()
        if option.state & QStyle.State_Selected:
            painter.fillRect(option.rect, QColor("#e8f0ff"))
        rect = option.rect.adjusted(8, 0, -8, 0)
        text_width = 52
        bar_width = max(12, rect.width() - text_width - 8)
        bar = QRect(rect.left(), rect.center().y() - 4, bar_width, 8)

        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#eef1f7"))
        painter.drawRoundedRect(bar, 4, 4)

        if task is not None and task.state is TaskState.FAILED:
            color = QColor("#d14343")
        elif task is not None and task.state is TaskState.COMPLETED:
            color = QColor("#1a9c62")
        else:
            color = QColor(ACCENT)
        filled = int(bar.width() * fraction)
        if filled > 0:
            painter.setBrush(color)
            painter.drawRoundedRect(QRect(bar.left(), bar.top(), filled, bar.height()), 4, 4)

        text_rect = QRect(bar.right() + 8, option.rect.top(), text_width, option.rect.height())
        painter.setPen(QColor("#1a9c62" if filled >= bar.width() else "#7a8499"))
        font = painter.font()
        font.setPointSizeF(max(7.5, font.pointSizeF() - 1))
        painter.setFont(font)
        painter.drawText(text_rect, Qt.AlignRight | Qt.AlignVCenter, f"{fraction * 100:.1f}%")
        painter.restore()


class _TaskTable(QTableView):
    actionTriggered = Signal(str, str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(34)
        self.horizontalHeader().setHighlightSections(False)
        self.clicked.connect(self._on_clicked)
        self.customContextMenuRequested.connect(self._on_menu)

    def _on_clicked(self, index: QModelIndex) -> None:
        if index.column() != ACTION_COLUMN:
            return
        action = index.data(TaskModel.ACTION_ROLE)
        task = index.data(TaskModel.TASK_ROLE)
        if action and task is not None:
            self.actionTriggered.emit(task.id, action)

    def _on_menu(self, position) -> None:
        index = self.indexAt(position)
        if not index.isValid():
            return
        task = index.data(TaskModel.TASK_ROLE)
        if task is None:
            return
        menu = QMenu(self)
        if task.state in (TaskState.RUNNING, TaskState.QUEUED):
            pause_action = menu.addAction("暂停")
        else:
            pause_action = menu.addAction("继续")
        cancel_action = menu.addAction("取消任务")
        menu.addSeparator()
        open_action = menu.addAction("打开所在文件夹")
        chosen = menu.exec(self.viewport().mapToGlobal(position))
        if chosen is pause_action:
            self.actionTriggered.emit(task.id, "toggle")
        elif chosen is cancel_action:
            self.actionTriggered.emit(task.id, "cancel")
        elif chosen is open_action:
            target = (
                task.local_path
                if task.kind is TaskKind.DOWNLOAD
                else os.path.dirname(task.local_path)
            )
            open_in_explorer(target, select=task.kind is TaskKind.DOWNLOAD)


class TransferPanel(QWidget):
    toast = Signal(str, str)

    FILTERS = [("全部", None), ("下载", TaskKind.DOWNLOAD), ("上传", TaskKind.UPLOAD)]

    def __init__(self, manager: TransferManager, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.manager = manager
        self._filter: TaskKind | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(8)

        header = QHBoxLayout()
        header.setSpacing(6)
        self._filter_buttons: dict[str, QPushButton] = {}
        for label, kind in self.FILTERS:
            button = QPushButton(label)
            button.setCheckable(True)
            button.setObjectName("Filter")
            button.clicked.connect(lambda _checked=False, k=kind: self._set_filter(k))
            self._filter_buttons[label] = button
            header.addWidget(button)
        self._filter_buttons["全部"].setChecked(True)
        self._style_filters()

        header.addStretch(1)
        start_all = QPushButton("全部开始")
        start_all.clicked.connect(self.manager.resume_all)
        header.addWidget(start_all)
        pause_all = QPushButton("全部暂停")
        pause_all.clicked.connect(self.manager.pause_all)
        header.addWidget(pause_all)
        stop_all = QPushButton("全部停止")
        stop_all.clicked.connect(self._stop_all)
        header.addWidget(stop_all)
        self._clear_button = QPushButton("清除")
        self._clear_button.clicked.connect(self._show_clear_menu)
        header.addWidget(self._clear_button)
        layout.addLayout(header)

        self.model = TaskModel(self)
        self.table = _TaskTable()
        self.table.setModel(self.model)
        self.table.setItemDelegateForColumn(2, ProgressDelegate(self.table))
        self.table.actionTriggered.connect(self._on_action)
        self.table.doubleClicked.connect(self._on_double_click)
        column_widths = {1: 110, 2: 210, 3: 130, 4: 84, 5: 72}
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        for column, width in column_widths.items():
            self.table.horizontalHeader().setSectionResizeMode(column, QHeaderView.Fixed)
            self.table.setColumnWidth(column, width)
        layout.addWidget(self.table, 1)

        self.empty_label = QLabel("暂无传输任务，拖拽本地文件或文件夹即可上传")
        self.empty_label.setObjectName("Empty")
        self.empty_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.empty_label)

        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(150)
        self._refresh_timer.timeout.connect(self._refresh)

        manager.bulk_added.connect(self._schedule_refresh)
        manager.task_added.connect(self._schedule_refresh)
        manager.task_removed.connect(self._schedule_refresh)
        manager.task_changed.connect(self._on_task_changed)

        self._refresh()

    # ------------------------------------------------------------------
    def _style_filters(self) -> None:
        for button in self._filter_buttons.values():
            button.setObjectName("FilterActive" if button.isChecked() else "Filter")
            button.style().unpolish(button)
            button.style().polish(button)

    def _set_filter(self, kind: TaskKind | None) -> None:
        self._filter = kind
        for label, target in self.FILTERS:
            self._filter_buttons[label].setChecked(target is kind)
        self._style_filters()
        self._refresh()

    def _match(self, task: TransferTask) -> bool:
        return self._filter is None or task.kind is self._filter

    def _schedule_refresh(self, *_args) -> None:
        if not self._refresh_timer.isActive():
            self._refresh_timer.start()

    def _stop_all(self) -> None:
        active = [task for task in self.manager.tasks() if not task.state.finished]
        if not active:
            self.toast.emit("info", "没有正在进行的任务")
            return
        answer = QMessageBox.question(
            self,
            "全部停止",
            f"将停止 {len(active)} 个任务，未完成的临时进度会被清除。\n"
            "如果只是想暂时中断，请使用「全部暂停」。\n\n确定要停止吗？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer == QMessageBox.Yes:
            self.manager.cancel_all()

    def _show_clear_menu(self) -> None:
        completed = self.manager.count_tasks({TaskState.COMPLETED})
        failed = self.manager.count_tasks({TaskState.FAILED})
        canceled = self.manager.count_tasks({TaskState.CANCELED})

        # 用 triggered 信号执行清除，而不是依赖 QMenu.exec() 的返回值：
        # macOS 下 exec() 可能直接返回 None，导致点了菜单却什么都没发生。
        menu = QMenu(self)
        entries = [
            ("清除已完成的任务", {TaskState.COMPLETED}, completed),
            ("清除失败的任务", {TaskState.FAILED}, failed),
            ("清除已取消的任务", {TaskState.CANCELED}, canceled),
        ]
        for label, states, count in entries:
            action = menu.addAction(f"{label}（{count}）")
            action.setEnabled(count > 0)
            action.triggered.connect(
                lambda _checked=False, target=states: self._clear_states(target)
            )
        menu.addSeparator()
        all_action = menu.addAction("清除全部任务")
        # 弹确认框放到菜单关闭之后，避免在弹出菜单的嵌套事件循环里再开模态窗口
        all_action.triggered.connect(lambda: QTimer.singleShot(0, self._clear_all_tasks))

        anchor = self._clear_button.mapToGlobal(self._clear_button.rect().bottomLeft())
        menu.exec(anchor)

    def _clear_states(self, states: set[TaskState]) -> None:
        self.manager.clear_tasks(states)
        self._refresh()

    def _clear_all_tasks(self) -> None:
        total = len(self.manager.tasks())
        if total == 0:
            return
        answer = QMessageBox.question(
            self,
            "清除全部任务",
            f"将从列表中移除 {total} 个任务（已下载的文件不受影响）。\n确定吗？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer == QMessageBox.Yes:
            self.manager.clear_all()
            self._refresh()

    def _refresh(self) -> None:
        tasks = [task for task in self.manager.tasks() if self._match(task)]
        tasks.sort(key=lambda task: task.created_at, reverse=True)
        self.model.set_tasks(tasks)
        self.empty_label.setVisible(not tasks)

    def _on_task_changed(self, task_id: str) -> None:
        task = self.manager.task(task_id)
        if task is None:
            self._schedule_refresh()
            return
        if not self._match(task):
            return
        if self.model.row_of(task_id) is None:
            self._schedule_refresh()
            return
        self.model.update_task(task_id)

    # ------------------------------------------------------------------
    def _on_action(self, task_id: str, action: str) -> None:
        task = self.manager.task(task_id)
        if task is None:
            return
        if action == "pause":
            self.manager.pause(task_id)
        elif action == "resume":
            self.manager.resume(task_id)
        elif action == "cancel":
            self.manager.cancel(task_id)
        elif action == "toggle":
            if task.state in (TaskState.RUNNING, TaskState.QUEUED):
                self.manager.pause(task_id)
            else:
                self.manager.resume(task_id)
        elif action == "open":
            open_in_explorer(task.local_path, select=True)
        self.model.update_task(task_id)

    def _on_double_click(self, index: QModelIndex) -> None:
        task = self.model.task_at(index.row())
        if task is None:
            return
        if task.state is TaskState.COMPLETED and task.kind is TaskKind.DOWNLOAD:
            open_in_explorer(task.local_path, select=True)

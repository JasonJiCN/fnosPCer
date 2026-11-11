"""界面冒烟测试：离屏渲染主窗口并截图，验证布局与交互不报错。

运行： $env:QT_QPA_PLATFORM="offscreen"; .venv\\Scripts\\python.exe tests\\ui_smoke.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# 重定向应用数据目录，避免污染真实配置
import fnos_client.paths as app_paths

_TMP = tempfile.mkdtemp(prefix="fnos-ui-")
app_paths.app_data_dir = lambda: _TMP  # type: ignore[assignment]
app_paths.default_download_dir = lambda: os.path.join(_TMP, "downloads")  # type: ignore[assignment]

from PySide6.QtCore import QPointF, QMimeData, Qt, QUrl  # noqa: E402
from PySide6.QtGui import QDragEnterEvent, QDropEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from fnos_client.config import ConnectionStore  # noqa: E402
from fnos_client.models import Connection, Protocol, RemoteEntry, TaskState  # noqa: E402
from fnos_client.ui.browser import MIME_REMOTE  # noqa: E402
from fnos_client.ui.main_window import MainWindow  # noqa: E402
from fnos_client.ui.theme import apply_theme  # noqa: E402

# 拖放/下载会弹确认框，自测中自动确认并记录调用，避免阻塞
import fnos_client.ui.browser as _browser_mod  # noqa: E402
import fnos_client.ui.main_window as _mw_mod  # noqa: E402

CONFIRMS: list[tuple[str, str]] = []


def _auto_confirm(parent, title, message) -> bool:
    CONFIRMS.append((title, message))
    return True


_browser_mod.confirm = _auto_confirm
_mw_mod.confirm = _auto_confirm

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from selftest import make_file, start_webdav  # noqa: E402

PORT = 18081


def pump(app: QApplication, seconds: float) -> None:
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)


def main() -> int:
    root = os.path.join(_TMP, "remote")
    os.makedirs(os.path.join(root, "照片", "子相册"), exist_ok=True)
    os.makedirs(os.path.join(root, "备份"), exist_ok=True)
    make_file(os.path.join(root, "电影.mkv"), 26 * 1024 * 1024)
    make_file(os.path.join(root, "报告.pdf"), 2 * 1024 * 1024)
    make_file(os.path.join(root, "照片", "IMG_0001.jpg"), 800 * 1024)
    make_file(os.path.join(root, "照片", "子相册", "IMG_0002.jpg"), 600 * 1024)
    server = start_webdav(root, PORT)
    time.sleep(0.6)

    app = QApplication(sys.argv)
    apply_theme(app)

    store = ConnectionStore()
    store.upsert(
        Connection(
            id="demo",
            name="家里的 NAS",
            protocol=Protocol.WEBDAV,
            host="127.0.0.1",
            port=PORT,
            username="fnos",
            password="test123",
            root="/",
        )
    )

    window = MainWindow()
    window.resize(1200, 780)
    window.show()
    pump(app, 2.0)

    from fnos_client.ui.icon import app_icon

    print("应用图标已加载:", not app_icon().isNull(), "窗口图标:", not window.windowIcon().isNull())
    assert not app_icon().isNull(), "图标加载失败"

    # 跨平台自启动配置（仅在 macOS 上实际写入 LaunchAgent，这里校验生成的 plist 文本）
    from fnos_client import autostart

    plist = autostart.plist_content(["/Applications/飞牛云盘.app/Contents/MacOS/fnosPCer"])
    assert "<key>RunAtLoad</key>" in plist and "fnosPCer" in plist and plist.startswith("<?xml")
    print("LaunchAgent 配置生成:", autostart.launch_agent_path().endswith(".plist"))

    rows = window.browser.model.rowCount()
    print(f"远程目录行数: {rows}")
    assert rows >= 4, "远程目录未正确加载"

    window.grab().save(os.path.join(os.path.dirname(__file__), "shot_browser.png"))

    # --- 拖拽 1：列表内把文件拖到文件夹 → 移动 ---
    browser = window.browser
    rows = [r for r in range(browser.proxy.rowCount()) if browser.proxy.index(r, 0).data() == "备份"]
    assert rows, "未找到目标文件夹"
    rect = browser.table.visualRect(browser.proxy.index(rows[0], 0))
    mime = QMimeData()
    mime.setData(MIME_REMOTE, b"/\xe6\x8a\xa5\xe5\x91\x8a.pdf")
    # Qt 的拖放事件经由 QDragManager 投递，测试中直接调用处理函数验证逻辑
    enter = QDragEnterEvent(rect.center(), Qt.MoveAction, mime, Qt.LeftButton, Qt.NoModifier)
    browser.table.dragEnterEvent(enter)
    print("拖拽进入被接受:", enter.isAccepted())
    drop = QDropEvent(QPointF(rect.center()), Qt.MoveAction, mime, Qt.LeftButton, Qt.NoModifier)
    browser.table.dropEvent(drop)
    pump(app, 2.0)
    moved = os.path.exists(os.path.join(root, "备份", "报告.pdf"))
    print("拖拽移动成功:", moved)
    assert moved, "拖拽移动失败"
    move_confirm = [c for c in CONFIRMS if c[0] == "确认移动"]
    print("移动确认弹窗:", bool(move_confirm), (move_confirm[0][1].splitlines()[1] if move_confirm else ""))
    assert move_confirm, "拖拽移动前未弹出确认"

    # --- 拖拽 2：拖本地文件到内容区 → 上传 ---
    local_file = os.path.join(_TMP, "拖拽上传.txt")
    with open(local_file, "w", encoding="utf-8") as handle:
        handle.write("drag and drop upload")
    mime2 = QMimeData()
    mime2.setUrls([QUrl.fromLocalFile(local_file)])
    event2 = QDropEvent(QPointF(30, 30), Qt.CopyAction, mime2, Qt.LeftButton, Qt.NoModifier)
    page = window.stack.currentWidget()
    page.dropEvent(event2)
    pump(app, 2.5)
    uploaded = os.path.exists(os.path.join(root, "拖拽上传.txt"))
    print("拖拽上传成功:", uploaded)
    assert uploaded, "拖拽上传失败"
    upload_confirm = [c for c in CONFIRMS if c[0] == "确认上传"]
    print("上传确认弹窗:", bool(upload_confirm), (upload_confirm[0][1].splitlines()[1] if upload_confirm else ""))
    assert upload_confirm, "拖拽上传前未弹出确认"

    manager = window.manager

    # --- 同名文件：选择跳过 / 保留两者 ---
    import fnos_client.ui.main_window as mw_mod
    from PySide6.QtWidgets import QDialog

    from fnos_client.ui import conflict_dialog as conflict_mod

    preview = conflict_mod.ConflictDialog(["电影.mkv", "报告.pdf"], window)
    preview.show()
    pump(app, 0.3)
    preview.grab().save(os.path.join(os.path.dirname(__file__), "shot_conflict.png"))
    preview.close()

    local_dup = os.path.join(_TMP, "电影.mkv")
    with open(local_dup, "wb") as handle:
        handle.write(b"x" * 4096)

    class _SkipDialog(conflict_mod.ConflictDialog):
        def exec(self):
            self.mode = conflict_mod.SKIP
            return QDialog.Accepted

    class _RenameDialog(conflict_mod.ConflictDialog):
        def exec(self):
            self.mode = conflict_mod.RENAME
            return QDialog.Accepted

    original_dialog = mw_mod.ConflictDialog
    try:
        mw_mod.ConflictDialog = _SkipDialog
        before = len(manager.tasks())
        window._on_upload([local_dup], "/")
        pump(app, 1.5)
        print("选择跳过 → 任务数不变:", len(manager.tasks()) == before)
        assert len(manager.tasks()) == before, "跳过逻辑错误"

        mw_mod.ConflictDialog = _RenameDialog
        window._on_upload([local_dup], "/")
        pump(app, 3.0)
        renamed = os.path.exists(os.path.join(root, "电影(1).mkv"))
        print("选择保留两者 → 生成 电影(1).mkv:", renamed)
        assert renamed, "重命名上传失败"
    finally:
        mw_mod.ConflictDialog = original_dialog

    entry = RemoteEntry("电影.mkv", "/电影.mkv", False, 26 * 1024 * 1024)
    window._on_download([entry], "/")
    pump(app, 1.2)
    print("传输任务数:", len(manager.tasks()))
    expected_dir = window.config.effective_download_dir()
    download_confirms = [c for c in CONFIRMS if c[0] == "确认下载"]
    print(
        "下载确认弹窗:",
        len(download_confirms),
        "含保存路径:",
        bool(download_confirms) and expected_dir in download_confirms[0][1],
    )
    assert download_confirms, "下载前未弹出确认"
    assert expected_dir in download_confirms[0][1], "下载确认未显示保存位置"

    # --- 整个文件夹下载 ---
    window._on_download([RemoteEntry("照片", "/照片", True)], "/")
    pump(app, 4.0)
    download_dir = window.config.effective_download_dir()
    got_root = os.path.exists(os.path.join(download_dir, "照片", "IMG_0001.jpg"))
    got_nested = os.path.exists(os.path.join(download_dir, "照片", "子相册", "IMG_0002.jpg"))
    print("文件夹下载（含子目录）:", got_root, got_nested)
    assert got_root and got_nested, "文件夹下载失败"

    # --- 整个文件夹上传 ---
    local_folder = os.path.join(_TMP, "本地相册")
    os.makedirs(os.path.join(local_folder, "子目录"), exist_ok=True)
    with open(os.path.join(local_folder, "a.txt"), "w", encoding="utf-8") as handle:
        handle.write("a")
    with open(os.path.join(local_folder, "子目录", "b.txt"), "w", encoding="utf-8") as handle:
        handle.write("b")
    window._on_upload([local_folder], "/")
    pump(app, 4.0)
    up_root = os.path.exists(os.path.join(root, "本地相册", "a.txt"))
    up_nested = os.path.exists(os.path.join(root, "本地相册", "子目录", "b.txt"))
    print("文件夹上传（含子目录）:", up_root, up_nested)
    if not (up_root and up_nested):
        from fnos_client.models import TaskKind

        for task in manager.tasks():
            if task.kind is TaskKind.UPLOAD:
                print("  UPLOAD", task.remote_path, task.state.value, task.error)
        print("  远程根:", sorted(os.listdir(root)))
        album_dir = os.path.join(root, "本地相册")
        if os.path.isdir(album_dir):
            print("  本地相册内容:", sorted(os.listdir(album_dir)))
    assert up_root and up_nested, "文件夹上传失败"

    # --- 大批量：100 个文件一次性入队，界面需保持响应 ---
    window.config.max_concurrent = 100
    window.config.segments_per_task = 4
    print("并发 100 时单文件分段数:", manager.effective_segments())
    assert manager.effective_segments() == 1, "高并发时分段数未收敛"

    bulk_dir = os.path.join(root, "批量")
    os.makedirs(bulk_dir, exist_ok=True)
    for index in range(100):
        with open(os.path.join(bulk_dir, f"f{index:03d}.txt"), "w", encoding="utf-8") as handle:
            handle.write("x" * 512)
    before = len(manager.tasks())
    started = time.time()
    window._on_download([RemoteEntry("批量", "/批量", True)], "/")
    deadline = time.time() + 20
    while time.time() < deadline and len(manager.tasks()) < before + 100:
        app.processEvents()
        time.sleep(0.01)
    enqueue_ms = (time.time() - started) * 1000
    print(f"批量入队 100 个任务耗时 {enqueue_ms:.0f} ms，任务数 {len(manager.tasks())}")
    assert len(manager.tasks()) >= before + 100, "批量入队失败"
    assert enqueue_ms < 5000, "批量入队过慢，界面会卡顿"

    peak = 0
    deadline = time.time() + 90
    while time.time() < deadline:
        app.processEvents()
        peak = max(peak, manager.active_count())
        pending = [t for t in manager.tasks() if not t.state.finished]
        if not pending:
            break
        time.sleep(0.05)
    print(f"峰值并发任务数: {peak}")
    assert peak > 10, "高并发调度未生效"
    downloaded = sum(
        1 for i in range(100) if os.path.exists(os.path.join(download_dir, "批量", f"f{i:03d}.txt"))
    )
    print(f"批量下载完成 {downloaded}/100")
    assert downloaded == 100, "批量下载未全部完成"
    window.grab().save(os.path.join(os.path.dirname(__file__), "shot_transfers.png"))

    for task in manager.tasks():
        manager.pause(task.id)
    pump(app, 0.8)

    from fnos_client.ui.connect_dialog import ConnectDialog
    from fnos_client.ui.settings_dialog import SettingsDialog

    connect_dialog = ConnectDialog(parent=window)
    connect_dialog.show()
    pump(app, 0.4)
    connect_dialog.grab().save(os.path.join(os.path.dirname(__file__), "shot_connect.png"))
    connect_dialog.close()

    dialog = SettingsDialog(window.config, window)
    dialog.show()
    pump(app, 0.4)
    dialog.grab().save(os.path.join(os.path.dirname(__file__), "shot_settings.png"))
    dialog.close()

    # --- 远程文件管理：新建 / 重命名 / 删除 ---
    window.browser._mkdir_worker("/新建测试")
    created = os.path.isdir(os.path.join(root, "新建测试"))
    window.browser._rename_worker("/新建测试", "/改名测试")
    renamed = os.path.isdir(os.path.join(root, "改名测试")) and not os.path.isdir(
        os.path.join(root, "新建测试")
    )
    window.browser._delete_worker([("/改名测试", True)])
    removed = not os.path.exists(os.path.join(root, "改名测试"))
    print("远程管理（新建/重命名/删除）:", created, renamed, removed)
    assert created and renamed and removed, "远程文件管理失败"

    # --- 按状态分别清除任务 ---
    completed_before = manager.count_tasks({TaskState.COMPLETED})
    manager.clear_tasks({TaskState.COMPLETED})
    pump(app, 0.4)
    print(
        f"仅清除已完成任务: {completed_before} -> {manager.count_tasks({TaskState.COMPLETED})}，"
        f"剩余任务 {len(manager.tasks())}"
    )
    assert completed_before > 0 and manager.count_tasks({TaskState.COMPLETED}) == 0

    manager.add_download_at(window._active, "/不存在.bin", os.path.join(_TMP, "bad.bin"), 16)
    pump(app, 2.0)
    failed_before = manager.count_tasks({TaskState.FAILED})
    others = len(manager.tasks()) - failed_before
    manager.clear_tasks({TaskState.FAILED})
    pump(app, 0.4)
    print(
        f"仅清除失败任务: {failed_before} -> {manager.count_tasks({TaskState.FAILED})}，"
        f"其余任务保留 {len(manager.tasks()) == others}"
    )
    assert failed_before >= 1, "未构造出失败任务"
    assert manager.count_tasks({TaskState.FAILED}) == 0
    assert len(manager.tasks()) == others, "清除失败任务时误删了其他任务"

    manager.cancel_all()
    pump(app, 0.6)
    active = [task for task in manager.tasks() if not task.state.finished]
    print("全部停止后剩余未完成任务:", len(active))
    assert not active, "全部停止未生效"

    manager.clear_all()
    pump(app, 0.6)
    print("清除全部后任务数:", len(manager.tasks()))
    assert len(manager.tasks()) == 0, "清除全部未生效"

    window.connections.remove("demo")
    window.browser.clear()
    window._active = None
    window._refresh_servers()
    pump(app, 0.4)
    print("无服务器时页面索引:", window.stack.currentIndex())
    assert window.stack.currentIndex() == 0, "空状态页面未生效"
    window.grab().save(os.path.join(os.path.dirname(__file__), "shot_empty.png"))

    # --- 关闭到托盘 ---
    tray_ready = window._tray is not None and window.config.close_to_tray
    window.close()
    pump(app, 0.4)
    print("关闭后窗口隐藏:", (not window.isVisible()) if tray_ready else "-", "托盘可用:", window._tray is not None)
    if tray_ready:
        assert not window.isVisible(), "关闭窗口后未最小化到托盘"
        window._show_window()
        pump(app, 0.3)
        assert window.isVisible(), "托盘恢复窗口失败"

    window._force_quit = True
    window.close()
    server.stop()
    print("UI 冒烟测试通过，已生成 shot_browser.png / shot_transfers.png")
    return 0


if __name__ == "__main__":
    sys.exit(main())

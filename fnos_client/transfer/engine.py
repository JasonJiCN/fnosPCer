"""传输引擎。

设计要点：
* 下载：按区间切分为多个分段并发下载，每个分段独立记录已写入偏移，
  数据写入 ``<文件名>.fnpart``，完成后原子重命名为目标文件。
* 上传：先写入远程临时文件 ``<文件名>.fnpart``，按偏移续写，完成后重命名。
  WebDAV 采用 Content-Range 分片 PUT，若服务器不支持则自动降级为整文件上传；
  SFTP 天然支持随机写入，可完全续传。
* 任务状态全部持久化到 SQLite，进程重启后可继续。
"""

from __future__ import annotations

import os
import posixpath
import threading
import time
import uuid

from PySide6.QtCore import QObject, QTimer, Signal

from ..backends import ResumeUnsupported, StorageError, TransferAborted, create_backend
from ..config import AppConfig, ConnectionStore
from ..db import TaskStore
from ..models import Connection, RemoteEntry, TaskKind, TaskState, TransferTask
from ..paths import ensure_dir, unique_local_path
from .utils import safe_local_name

MIN_SEGMENT = 4 * 1024 * 1024       # 每段最小 4MB，避免小文件过度分片
DOWNLOAD_STEP = 2 * 1024 * 1024     # 单次 Range 请求长度（同时决定暂停响应速度）
UPLOAD_CHUNK = 4 * 1024 * 1024      # 上传分片大小
UPLOAD_SYNC_EVERY = 8 * 1024 * 1024 # 每写入 8MB 校验一次服务器状态
MAX_RETRIES = 4
MAX_CONCURRENT = 100                # 同时传输任务数上限
MAX_TOTAL_SEGMENTS = 128            # 全局分段线程上限，避免高并发时线程爆炸


class TransferManager(QObject):
    task_added = Signal(str)
    bulk_added = Signal(object)
    task_changed = Signal(str)
    task_removed = Signal(str)
    stats_changed = Signal(dict)
    notice = Signal(str, str)  # (level, message)

    def __init__(
        self,
        connections: ConnectionStore,
        store: TaskStore,
        config: AppConfig,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.connections = connections
        self.store = store
        self.config = config
        self._tasks: dict[str, TransferTask] = {}
        self._runners: dict[str, _Runner] = {}
        self._dirty: set[str] = set()
        self._pending_remove: set[str] = set()
        self._last_bytes: dict[str, int] = {}
        self._lock = threading.RLock()
        self._shutting_down = False

        self._ui_timer = QTimer(self)
        self._ui_timer.setInterval(400)
        self._ui_timer.timeout.connect(self._tick)
        self._ui_timer.start()

        self._persist_timer = QTimer(self)
        self._persist_timer.setInterval(2000)
        self._persist_timer.timeout.connect(self._persist)
        self._persist_timer.start()

    # ------------------------------------------------------------------
    # 对外查询
    # ------------------------------------------------------------------
    def tasks(self) -> list[TransferTask]:
        with self._lock:
            return sorted(self._tasks.values(), key=lambda t: t.created_at)

    def task(self, task_id: str) -> TransferTask | None:
        with self._lock:
            return self._tasks.get(task_id)

    def active_count(self) -> int:
        with self._lock:
            return sum(1 for t in self._tasks.values() if t.state is TaskState.RUNNING)

    # ------------------------------------------------------------------
    # 恢复历史任务
    # ------------------------------------------------------------------
    def load_existing(self) -> None:
        for task in self.store.load_all():
            if task.state in (TaskState.RUNNING, TaskState.PAUSED):
                task.state = TaskState.QUEUED if self.config.auto_resume else TaskState.PAUSED
            self._tasks[task.id] = task
        self._last_bytes = {t.id: t.transferred for t in self._tasks.values()}
        if self._tasks:
            # 通知界面刷新，否则重启后历史任务要等到下一次任务变化才显示
            self.bulk_added.emit(list(self._tasks))
        self._schedule()

    # ------------------------------------------------------------------
    # 新建任务
    # ------------------------------------------------------------------
    def add_download(self, connection: Connection, entry: RemoteEntry, local_dir: str) -> TransferTask:
        ensure_dir(local_dir)
        target = unique_local_path(local_dir, safe_local_name(entry.name))
        return self.add_download_at(connection, entry.path, target, entry.size)

    def add_download_at(
        self, connection: Connection, remote_path: str, local_path: str, size: int
    ) -> TransferTask:
        ensure_dir(os.path.dirname(local_path))
        task = TransferTask(
            id=uuid.uuid4().hex,
            kind=TaskKind.DOWNLOAD,
            connection_id=connection.id,
            connection_name=connection.name or connection.host,
            remote_path=remote_path,
            local_path=local_path,
            size=size,
        )
        self._register_many([task])
        return task

    def add_downloads(self, connection: Connection, items: list[dict]) -> list[TransferTask]:
        """批量创建下载任务：只触发一次入库与一次界面刷新。"""
        tasks: list[TransferTask] = []
        for item in items:
            local_path = item["local"]
            ensure_dir(os.path.dirname(local_path))
            tasks.append(
                TransferTask(
                    id=uuid.uuid4().hex,
                    kind=TaskKind.DOWNLOAD,
                    connection_id=connection.id,
                    connection_name=connection.name or connection.host,
                    remote_path=item["remote"],
                    local_path=local_path,
                    size=int(item.get("size") or 0),
                )
            )
        self._register_many(tasks)
        return tasks

    def add_upload(
        self,
        connection: Connection,
        local_path: str,
        remote_dir: str,
        remote_name: str | None = None,
    ) -> TransferTask:
        size = os.path.getsize(local_path)
        name = remote_name or os.path.basename(local_path)
        remote_path = posixpath.join("/" + remote_dir.strip("/"), name)
        task = TransferTask(
            id=uuid.uuid4().hex,
            kind=TaskKind.UPLOAD,
            connection_id=connection.id,
            connection_name=connection.name or connection.host,
            remote_path=remote_path,
            local_path=local_path,
            size=size,
        )
        self._register_many([task])
        return task

    def add_uploads(self, connection: Connection, items: list[dict]) -> list[TransferTask]:
        """批量创建上传任务（items: local / remote_dir / name）。"""
        tasks: list[TransferTask] = []
        for item in items:
            local_path = item["local"]
            try:
                size = os.path.getsize(local_path)
            except OSError:
                continue
            remote_path = posixpath.join("/" + item["remote_dir"].strip("/"), item["name"])
            tasks.append(
                TransferTask(
                    id=uuid.uuid4().hex,
                    kind=TaskKind.UPLOAD,
                    connection_id=connection.id,
                    connection_name=connection.name or connection.host,
                    remote_path=remote_path,
                    local_path=local_path,
                    size=size,
                )
            )
        self._register_many(tasks)
        return tasks

    def _register_many(self, tasks: list[TransferTask]) -> None:
        if not tasks:
            return
        with self._lock:
            for task in tasks:
                self._tasks[task.id] = task
                self._dirty.add(task.id)
        self.store.upsert_many(tasks)
        self.bulk_added.emit([task.id for task in tasks])
        self._tick()
        self._schedule()

    # ------------------------------------------------------------------
    # 控制
    # ------------------------------------------------------------------
    def pause(self, task_id: str) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None or task.state not in (TaskState.QUEUED, TaskState.RUNNING):
                return
            task.state = TaskState.PAUSED
            task.speed = 0
            runner = self._runners.get(task_id)
            self._dirty.add(task_id)
        if runner is not None:
            runner.pause_evt.set()
        self.task_changed.emit(task_id)

    def resume(self, task_id: str) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None or task.state not in (TaskState.PAUSED, TaskState.FAILED, TaskState.CANCELED):
                return
            task.state = TaskState.QUEUED
            task.error = ""
            self._dirty.add(task_id)
        self.task_changed.emit(task_id)
        self._schedule()

    def cancel(self, task_id: str) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return
            task.state = TaskState.CANCELED
            task.speed = 0
            runner = self._runners.get(task_id)
            self._dirty.add(task_id)
        if runner is not None:
            runner.cancel_evt.set()
        else:
            self._finish(task_id, TaskState.CANCELED)
        self.task_changed.emit(task_id)

    def retry(self, task_id: str) -> None:
        self.resume(task_id)

    def remove(self, task_id: str) -> None:
        self.remove_many([task_id])

    def remove_many(self, task_ids: list[str]) -> None:
        """批量移除任务：一次性写库，避免逐条提交拖慢界面。"""
        if not task_ids:
            return
        removed: list[str] = []
        deferred: list[str] = []
        with self._lock:
            for task_id in task_ids:
                task = self._tasks.get(task_id)
                if task is None:
                    continue
                runner = self._runners.get(task_id)
                if runner is not None and not task.state.finished:
                    # 先取消，等 runner 完成清理后由 _finish 真正移除
                    task.state = TaskState.CANCELED
                    task.speed = 0
                    self._pending_remove.add(task_id)
                    runner.cancel_evt.set()
                    self._dirty.add(task_id)
                    deferred.append(task_id)
                    continue
                self._tasks.pop(task_id, None)
                self._last_bytes.pop(task_id, None)
                self._dirty.discard(task_id)
                self._pending_remove.discard(task_id)
                removed.append(task_id)
        if removed:
            try:
                self.store.delete_many(removed)
            except Exception:  # noqa: BLE001 - 写库失败也要保证界面同步移除
                pass
            for task_id in removed:
                self.task_removed.emit(task_id)
        for task_id in deferred:
            self.task_changed.emit(task_id)

    def pause_all(self) -> None:
        for task in self.tasks():
            if task.state in (TaskState.RUNNING, TaskState.QUEUED):
                self.pause(task.id)

    def resume_all(self) -> None:
        for task in self.tasks():
            if task.state in (TaskState.PAUSED, TaskState.FAILED):
                self.resume(task.id)

    def clear_tasks(self, states: set[TaskState]) -> int:
        """按状态清除任务，返回被清除的数量。"""
        with self._lock:
            ids = [t.id for t in self._tasks.values() if t.state in states]
        self.remove_many(ids)
        return len(ids)

    def count_tasks(self, states: set[TaskState]) -> int:
        with self._lock:
            return sum(1 for t in self._tasks.values() if t.state in states)

    def clear_finished(self) -> None:
        self.clear_tasks({TaskState.COMPLETED, TaskState.FAILED, TaskState.CANCELED})

    def cancel_all(self) -> None:
        """停止所有未完成的任务（会清除临时进度）。"""
        for task in self.tasks():
            if not task.state.finished:
                self.cancel(task.id)

    def clear_all(self) -> None:
        """清空任务列表（不影响已完成的本地文件）。"""
        self.remove_many([task.id for task in self.tasks()])

    def shutdown(self) -> None:
        with self._lock:
            self._shutting_down = True
            runners = list(self._runners.values())
        for runner in runners:
            runner.cancel_evt.set()
        for runner in runners:
            runner.thread.join(timeout=3) if runner.thread else None
        self._ui_timer.stop()
        self._persist_timer.stop()
        self._persist()

    # ------------------------------------------------------------------
    # 调度
    # ------------------------------------------------------------------
    def _schedule(self) -> None:
        with self._lock:
            if self._shutting_down:
                return
            limit = max(1, min(MAX_CONCURRENT, int(self.config.max_concurrent or 1)))
            running = sum(1 for t in self._tasks.values() if t.state is TaskState.RUNNING)
            slots = max(0, limit - running)
            if slots <= 0:
                return
            pending = sorted(
                (t for t in self._tasks.values() if t.state is TaskState.QUEUED),
                key=lambda t: t.created_at,
            )
            for task in pending[:slots]:
                self._start_locked(task)

    def _start_locked(self, task: TransferTask) -> None:
        task.state = TaskState.RUNNING
        task.error = ""
        task.speed = 0
        runner = _Runner(self, task)
        self._runners[task.id] = runner
        thread = threading.Thread(target=self._run_runner, args=(runner,), daemon=True, name=f"transfer-{task.id[:6]}")
        runner.thread = thread
        thread.start()
        self._dirty.add(task.id)

    def _run_runner(self, runner: "_Runner") -> None:
        try:
            runner.run()
        except TransferAborted:
            self._finish(runner.task.id, TaskState.CANCELED)
        except StorageError as exc:
            self._finish(runner.task.id, TaskState.FAILED, str(exc))
        except Exception as exc:  # noqa: BLE001 - 兜底，避免线程静默退出
            self._finish(runner.task.id, TaskState.FAILED, f"未知错误：{exc}")

    def _finish(self, task_id: str, state: TaskState, error: str = "") -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                self._runners.pop(task_id, None)
                return
            if state is TaskState.CANCELED and self._shutting_down:
                # 退出程序时保留断点，下次启动可继续
                state = TaskState.PAUSED
            task.state = state
            task.error = error
            task.speed = 0
            if state is TaskState.COMPLETED:
                task.transferred = task.size
                task.segments = []
            self._runners.pop(task_id, None)
            self._dirty.add(task_id)
            remove_after = task_id in self._pending_remove
        self._persist_task(task_id)
        if state is TaskState.CANCELED:
            if task.kind is TaskKind.DOWNLOAD:
                self._cleanup_paths([task.local_path + ".fnpart"])
            else:
                threading.Thread(
                    target=self._remove_remote_partial, args=(task,), daemon=True
                ).start()
        if state is TaskState.COMPLETED:
            self.notice.emit("info", f"{task.kind.label}完成：{task.name}")
        elif state is TaskState.FAILED:
            self.notice.emit("error", f"{task.kind.label}失败：{task.name} — {error}")
        self.task_changed.emit(task_id)
        if remove_after:
            with self._lock:
                self._tasks.pop(task_id, None)
                self._last_bytes.pop(task_id, None)
                self._dirty.discard(task_id)
                self._pending_remove.discard(task_id)
            self.store.delete(task_id)
            self.task_removed.emit(task_id)
            return
        if not self._shutting_down:
            self._schedule()

    def _cleanup_paths(self, paths: list[str]) -> None:
        for path in paths:
            try:
                if os.path.exists(path):
                    os.remove(path)
            except OSError:
                pass

    def _remove_remote_partial(self, task: TransferTask) -> None:
        try:
            backend = self._create_backend(task.connection_id)
            try:
                backend.delete(task.remote_path + ".fnpart")
            finally:
                backend.close()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # 内部工具（供 Runner 调用）
    # ------------------------------------------------------------------
    def _create_backend(self, connection_id: str):
        connection = self.connections.get(connection_id)
        if connection is None:
            raise StorageError("对应的服务器配置已被删除")
        return create_backend(connection)

    def effective_segments(self) -> int:
        """并发任务越多，单个文件的并发分段越少，避免线程/连接数爆炸。"""
        configured = max(1, int(self.config.segments_per_task or 1))
        concurrent = max(1, min(MAX_CONCURRENT, int(self.config.max_concurrent or 1)))
        return max(1, min(configured, MAX_TOTAL_SEGMENTS // concurrent))

    def _mark_dirty(self, task_id: str) -> None:
        self._dirty.add(task_id)

    def _flag_partial_put_unsupported(self, connection_id: str) -> None:
        connection = self.connections.get(connection_id)
        if connection is None or connection.extra.get("partial_put") is False:
            return
        connection.extra["partial_put"] = False
        try:
            self.connections.save()
        except OSError:
            pass

    # ------------------------------------------------------------------
    # 定时器
    # ------------------------------------------------------------------
    def _tick(self) -> None:
        now = time.monotonic()
        previous = getattr(self, "_last_tick", now)
        elapsed = max(0.15, now - previous)
        self._last_tick = now

        with self._lock:
            items = list(self._tasks.values())
            total_speed = 0.0
            for task in items:
                prev_bytes = self._last_bytes.get(task.id, task.transferred)
                if task.state is TaskState.RUNNING:
                    task.speed = max(0.0, (task.transferred - prev_bytes) / elapsed)
                else:
                    task.speed = 0.0
                self._last_bytes[task.id] = task.transferred
                total_speed += task.speed
            stats = {
                "speed": total_speed,
                "running": sum(1 for t in items if t.state is TaskState.RUNNING),
                "queued": sum(1 for t in items if t.state is TaskState.QUEUED),
                "paused": sum(1 for t in items if t.state is TaskState.PAUSED),
            }
            # 只推送真正在跑的任务，避免大量排队任务每 400ms 全量刷新界面
            changed = [t.id for t in items if t.state is TaskState.RUNNING]
        self.stats_changed.emit(stats)
        for task_id in changed:
            self.task_changed.emit(task_id)

    def _persist(self) -> None:
        with self._lock:
            ids = list(self._dirty)
            self._dirty.clear()
            updates: dict[str, dict] = {}
            for task_id in ids:
                task = self._tasks.get(task_id)
                if task is None:
                    continue
                updates[task_id] = {
                    "transferred": task.transferred,
                    "size": task.size,
                    "state": task.state.value,
                    "error": task.error,
                    "resumable": 1 if task.resumable else 0,
                    "segments": _safe_segments(task.segments),
                }
        try:
            self.store.update_many(updates)
        except Exception:
            pass

    def _persist_task(self, task_id: str) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return
            payload = {
                "transferred": task.transferred,
                "size": task.size,
                "state": task.state.value,
                "error": task.error,
                "resumable": 1 if task.resumable else 0,
                "segments": _safe_segments(task.segments),
            }
        try:
            self.store.update(task_id, **payload)
        except Exception:
            pass


def _safe_segments(segments: list) -> str:
    import json

    snapshot = [
        {"start": int(s.get("start", 0)), "end": int(s.get("end", 0)), "pos": int(s.get("pos", 0))}
        for s in segments or []
        if isinstance(s, dict)
    ]
    return json.dumps(snapshot, separators=(",", ":"))


class _Runner:
    """单个任务的工作线程主体。"""

    def __init__(self, manager: TransferManager, task: TransferTask) -> None:
        self.manager = manager
        self.task = task
        self.pause_evt = threading.Event()
        self.cancel_evt = threading.Event()
        self.thread: threading.Thread | None = None
        self.segments: list = []
        self.base_done = 0
        self.local_done = 0
        self._errors: list[str] = []
        self._err_lock = threading.Lock()

    # -- 入口 -----------------------------------------------------
    def run(self) -> None:
        backend = None
        try:
            backend = self.manager._create_backend(self.task.connection_id)
            backend.connect()
            if self.task.kind is TaskKind.DOWNLOAD:
                self._download(backend)
            else:
                self._upload(backend)
        finally:
            if backend is not None:
                backend.close()

    # -- 进度 -----------------------------------------------------
    def _advance(self, delta: int) -> None:
        with self.manager._lock:
            self.local_done += delta
            self.task.transferred = self.base_done + self.local_done
            self.manager._mark_dirty(self.task.id)

    def _set_progress(self, value: int) -> None:
        with self.manager._lock:
            self.task.transferred = max(0, min(value, self.task.size))
            self.manager._mark_dirty(self.task.id)

    def _paused(self) -> bool:
        return self.pause_evt.is_set() or self.cancel_evt.is_set()

    def _check_cancel(self) -> None:
        if self.cancel_evt.is_set():
            raise TransferAborted("任务已取消")

    def _record_error(self, exc: Exception) -> None:
        with self._err_lock:
            self._errors.append(str(exc) or exc.__class__.__name__)

    # -- 下载 -----------------------------------------------------
    def _download(self, backend) -> None:
        task = self.task
        remote = task.remote_path
        total = backend.size(remote)
        task.size = total
        part = task.local_path + ".fnpart"
        ensure_dir(os.path.dirname(task.local_path))

        if total == 0:
            with open(task.local_path, "wb"):
                pass
            self.manager._finish(task.id, TaskState.COMPLETED)
            return

        task.resumable = backend.probe_range(remote)

        reuse = (
            task.resumable
            and os.path.exists(part)
            and os.path.getsize(part) == total
            and _segments_valid(task.segments, total)
        )
        if reuse:
            self.segments = [dict(s) for s in task.segments]
        else:
            self.segments = _plan_segments(
                total, self.manager.effective_segments() if task.resumable else 1
            )
            with open(part, "wb") as handle:
                handle.truncate(total)

        task.segments = self.segments
        self.base_done = sum(s["pos"] - s["start"] for s in self.segments)
        self.local_done = 0
        task.transferred = self.base_done

        if all(s["pos"] >= s["end"] for s in self.segments):
            self._finalize_download(part)
            return

        threads = []
        for segment in self.segments:
            if segment["pos"] >= segment["end"]:
                continue
            thread = threading.Thread(
                target=self._segment_worker, args=(segment, part), daemon=True
            )
            threads.append(thread)
            thread.start()
        for thread in threads:
            thread.join()

        self._check_cancel()
        if self._errors:
            raise StorageError(self._errors[0])
        if self._paused():
            self.manager._finish(task.id, TaskState.PAUSED)
            return
        self._finalize_download(part)

    def _segment_worker(self, segment: dict, part: str) -> None:
        attempt = 0
        while True:
            if self._paused():
                return
            backend = None
            try:
                backend = self.manager._create_backend(self.task.connection_id)
                backend.connect()
                self._pump_segment(backend, segment, part)
                return
            except TransferAborted:
                return
            except (StorageError, OSError) as exc:
                attempt += 1
                if attempt > MAX_RETRIES or self._paused():
                    self._record_error(exc)
                    return
                time.sleep(min(2 ** attempt, 10))
            finally:
                if backend is not None:
                    backend.close()

    def _pump_segment(self, backend, segment: dict, part: str) -> None:
        remote = self.task.remote_path
        with open(part, "r+b") as handle:
            while segment["pos"] < segment["end"]:
                self._check_cancel()
                if self.pause_evt.is_set():
                    return
                chunk_end = min(segment["pos"] + DOWNLOAD_STEP, segment["end"])
                received = 0
                generator = backend.iter_range(remote, segment["pos"], chunk_end)
                try:
                    for piece in generator:
                        self._check_cancel()
                        handle.seek(segment["pos"])
                        handle.write(piece)
                        segment["pos"] += len(piece)
                        received += len(piece)
                        self._advance(len(piece))
                        if self.pause_evt.is_set():
                            break
                finally:
                    generator.close()
                handle.flush()
                if received == 0:
                    raise StorageError("服务器返回空数据，下载已中断")

    def _finalize_download(self, part: str) -> None:
        task = self.task
        if os.path.exists(task.local_path):
            try:
                os.remove(task.local_path)
            except OSError:
                pass
        os.replace(part, task.local_path)
        self.manager._finish(task.id, TaskState.COMPLETED)

    # -- 上传 -----------------------------------------------------
    def _upload(self, backend) -> None:
        task = self.task
        local = task.local_path
        if not os.path.isfile(local):
            raise StorageError("本地文件不存在")
        total = os.path.getsize(local)
        task.size = total
        tmp = task.remote_path + ".fnpart"
        backend.mkdirs(posixpath.dirname(task.remote_path))

        connection = self.manager.connections.get(task.connection_id)
        known_unsupported = bool(connection and connection.extra.get("partial_put") is False)

        if known_unsupported or total == 0:
            if total == 0:
                backend.upload_stream(local, tmp, 0, lambda _v: None, self.cancel_evt.is_set)
                backend.move(tmp, task.remote_path)
                self.manager._finish(task.id, TaskState.COMPLETED)
                return
            self._stream_upload(backend, local, tmp, total)
            self.manager._finish(task.id, TaskState.COMPLETED)
            return

        attempt = 0
        while True:
            try:
                status = self._upload_once(backend, local, tmp, total)
                if status == "paused":
                    self.manager._finish(task.id, TaskState.PAUSED)
                else:
                    self.manager._finish(task.id, TaskState.COMPLETED)
                return
            except ResumeUnsupported:
                task.resumable = False
                self.manager._flag_partial_put_unsupported(task.connection_id)
                self.manager.notice.emit(
                    "warning", "服务器不支持分片续传，已切换为完整上传（大文件请优先使用 SFTP）"
                )
                try:
                    backend.delete(tmp)
                except StorageError:
                    pass
                self._stream_upload(backend, local, tmp, total)
                self.manager._finish(task.id, TaskState.COMPLETED)
                return
            except TransferAborted:
                raise
            except (StorageError, OSError) as exc:
                attempt += 1
                if attempt > MAX_RETRIES or self._paused():
                    raise StorageError(str(exc))
                time.sleep(min(2 ** attempt, 10))

    def _upload_once(self, backend, local: str, tmp: str, total: int) -> str:
        task = self.task
        handle = backend.open_upload(tmp, task.remote_path, total)
        try:
            offset = int(handle.offset)
            if offset > total:
                handle.close()
                backend.delete(tmp)
                handle = backend.open_upload(tmp, task.remote_path, total)
                offset = int(handle.offset)

            self.base_done = offset
            self.local_done = 0
            task.transferred = offset
            if offset >= total:
                handle.sync()
                handle.commit()
                return "done"

            with open(local, "rb") as source:
                source.seek(offset)
                since_sync = 0
                while True:
                    self._check_cancel()
                    if self.pause_evt.is_set():
                        handle.sync()
                        return "paused"
                    data = source.read(UPLOAD_CHUNK)
                    if not data:
                        break
                    handle.write(data)
                    since_sync += len(data)
                    self._advance(len(data))
                    if since_sync >= UPLOAD_SYNC_EVERY:
                        handle.sync()
                        since_sync = 0
            handle.sync()
            handle.commit()
            return "done"
        finally:
            handle.close()

    def _stream_upload(self, backend, local: str, tmp: str, total: int) -> None:
        task = self.task
        self.base_done = 0
        self.local_done = 0
        task.transferred = 0

        def progress(sent: int) -> None:
            self._set_progress(sent)

        backend.upload_stream(local, tmp, total, progress, self.cancel_evt.is_set)
        self._check_cancel()
        backend.move(tmp, task.remote_path)


def _plan_segments(total: int, wanted: int) -> list[dict]:
    wanted = max(1, min(int(wanted or 1), 16))
    if total <= MIN_SEGMENT:
        return [{"start": 0, "end": total, "pos": 0}]
    count = max(1, min(wanted, total // MIN_SEGMENT))
    base = total // count
    remainder = total % count
    segments = []
    cursor = 0
    for index in range(count):
        length = base + (1 if index < remainder else 0)
        segments.append({"start": cursor, "end": cursor + length, "pos": cursor})
        cursor += length
    return segments


def _segments_valid(segments: list, total: int) -> bool:
    if not segments:
        return False
    try:
        if int(segments[0]["start"]) != 0 or int(segments[-1]["end"]) != total:
            return False
        for segment in segments:
            start, end, pos = int(segment["start"]), int(segment["end"]), int(segment["pos"])
            if not (0 <= start <= pos <= end <= total):
                return False
    except (KeyError, TypeError, ValueError):
        return False
    return True

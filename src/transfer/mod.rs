//! 传输引擎：全部 I/O 在后台线程完成，界面线程零阻塞。
//!
//! * 下载：按区间切分为多段并发下载，写入 `<文件名>.fnpart`，完成后原子重命名；
//! * 上传：先写远程临时文件，按偏移续写，完成后重命名；WebDAV 不支持分片时自动降级；
//! * 任务状态持久化到 SQLite，进程重启后可继续。

use std::collections::{HashMap, HashSet, VecDeque};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::Sender;
use std::sync::{Arc, Mutex, Weak};
use std::thread;
use std::time::{Duration, Instant};

use crate::backends::{create_backend, BackendError, StorageBackend};
use crate::config::{AppConfig, ConnectionStore};
use crate::db::TaskStore;
use crate::models::{now_secs, Connection, Protocol, Segment, TaskKind, TaskState, TransferTask};
use crate::paths::{ensure_dir, safe_local_name};

pub const MIN_SEGMENT: u64 = 4 * 1024 * 1024;
pub const DOWNLOAD_STEP: u64 = 2 * 1024 * 1024;
pub const UPLOAD_CHUNK: usize = 4 * 1024 * 1024;
pub const UPLOAD_SYNC_EVERY: u64 = 8 * 1024 * 1024;
pub const MAX_RETRIES: u32 = 4;
pub const MAX_CONCURRENT: usize = 100;
pub const MAX_TOTAL_SEGMENTS: usize = 128;

#[derive(Clone, Debug)]
pub enum ManagerEvent {
    TaskListChanged,
    TaskChanged(String),
    TaskRemoved(String),
    Notice(String, String),
    Repaint,
}

#[derive(Clone, Copy, Debug, Default)]
pub struct Stats {
    pub speed: f64,
    pub running: usize,
    pub queued: usize,
    pub paused: usize,
    pub total: usize,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ConflictMode {
    Skip,
    Overwrite,
    Rename,
}

impl Default for ConflictMode {
    fn default() -> Self {
        ConflictMode::Rename
    }
}

/// 待展开的文件夹：只有轮到它时才去列一次目录，避免开始就遍历整棵树。
#[derive(Clone)]
enum PendingJob {
    Download {
        connection_id: String,
        remote: String,
        local: PathBuf,
    },
    Upload {
        connection_id: String,
        local: PathBuf,
        remote_dir: String,
        mode: ConflictMode,
    },
}

struct RunnerHandle {
    pause: Arc<AtomicBool>,
    cancel: Arc<AtomicBool>,
}

#[derive(Default)]
struct Inner {
    tasks: HashMap<String, TransferTask>,
    runners: HashMap<String, RunnerHandle>,
    dirty: HashSet<String>,
    pending_remove: HashSet<String>,
    last_bytes: HashMap<String, u64>,
    shutting_down: bool,
    last_tick: Option<Instant>,
}

pub struct TransferManager {
    pub connections: Arc<Mutex<ConnectionStore>>,
    pub store: Arc<TaskStore>,
    pub config: Arc<Mutex<AppConfig>>,
    inner: Arc<Mutex<Inner>>,
    events: Sender<ManagerEvent>,
    self_ref: Mutex<Weak<Self>>,
    pending: Mutex<VecDeque<PendingJob>>,
    expanding: AtomicBool,
}

impl TransferManager {
    pub fn new(
        connections: Arc<Mutex<ConnectionStore>>,
        store: Arc<TaskStore>,
        config: Arc<Mutex<AppConfig>>,
        events: Sender<ManagerEvent>,
    ) -> Arc<Self> {
        let manager = Arc::new(Self {
            connections,
            store,
            config,
            inner: Arc::new(Mutex::new(Inner::default())),
            events,
            self_ref: Mutex::new(Weak::new()),
            pending: Mutex::new(VecDeque::new()),
            expanding: AtomicBool::new(false),
        });
        *manager.self_ref.lock().unwrap() = Arc::downgrade(&manager);
        manager
    }

    // ------------------------------------------------------------------
    // 查询
    // ------------------------------------------------------------------
    pub fn load_existing(&self) {
        let auto_resume = self.config.lock().unwrap().auto_resume;
        let mut tasks = self.store.load_all();
        for task in tasks.iter_mut() {
            if matches!(task.state, TaskState::Running | TaskState::Paused) {
                task.state = if auto_resume {
                    TaskState::Queued
                } else {
                    TaskState::Paused
                };
            }
        }
        {
            let mut inner = self.inner.lock().unwrap();
            for task in tasks {
                inner.last_bytes.insert(task.id.clone(), task.transferred);
                inner.tasks.insert(task.id.clone(), task);
            }
        }
        self.notify_list();
        self.schedule();
    }

    pub fn tasks(&self) -> Vec<TransferTask> {
        let inner = self.inner.lock().unwrap();
        let mut tasks: Vec<TransferTask> = inner.tasks.values().cloned().collect();
        tasks.sort_by(|a, b| {
            a.created_at
                .partial_cmp(&b.created_at)
                .unwrap_or(std::cmp::Ordering::Equal)
        });
        tasks
    }

    pub fn task(&self, id: &str) -> Option<TransferTask> {
        self.inner.lock().unwrap().tasks.get(id).cloned()
    }

    pub fn count_tasks(&self, states: &[TaskState]) -> usize {
        let inner = self.inner.lock().unwrap();
        inner
            .tasks
            .values()
            .filter(|task| states.contains(&task.state))
            .count()
    }

    /// 任务总数（含历史记录），用于判断是否需要抑制逐条完成提示。
    pub fn task_count(&self) -> usize {
        self.inner.lock().unwrap().tasks.len()
    }

    pub fn stats(&self) -> Stats {
        self.progress_snapshot().1
    }

    /// 传输进度快照：只返回运行中的任务，供界面高频刷新使用。
    /// 上万条历史任务不再全量推送，避免界面卡死。
    pub fn progress_snapshot(&self) -> (Vec<TransferTask>, Stats) {
        let mut inner = self.inner.lock().unwrap();
        let now = Instant::now();
        let elapsed = inner
            .last_tick
            .map(|last| now.duration_since(last).as_secs_f64())
            .unwrap_or(0.4)
            .max(0.15);
        inner.last_tick = Some(now);
        let mut stats = Stats::default();
        let mut running_ids: Vec<String> = Vec::new();
        let ids: Vec<String> = inner.tasks.keys().cloned().collect();
        for id in ids {
            let Some((state, transferred)) = inner
                .tasks
                .get(&id)
                .map(|task| (task.state, task.transferred))
            else {
                continue;
            };
            let previous = inner.last_bytes.get(&id).copied().unwrap_or(transferred);
            let speed = if state == TaskState::Running {
                (transferred.saturating_sub(previous) as f64 / elapsed).max(0.0)
            } else {
                0.0
            };
            if let Some(task) = inner.tasks.get_mut(&id) {
                task.speed = speed;
            }
            inner.last_bytes.insert(id.clone(), transferred);
            stats.speed += speed;
            match state {
                TaskState::Running => {
                    stats.running += 1;
                    running_ids.push(id);
                }
                TaskState::Queued => stats.queued += 1,
                TaskState::Paused => stats.paused += 1,
                _ => {}
            }
            stats.total += 1;
        }
        let running = running_ids
            .iter()
            .filter_map(|id| inner.tasks.get(id).cloned())
            .collect();
        (running, stats)
    }

    // ------------------------------------------------------------------
    // 新建任务
    // ------------------------------------------------------------------
    pub fn add_downloads(&self, connection: &Connection, items: Vec<(String, PathBuf, u64)>) {
        let mut tasks = Vec::new();
        for (remote, local, size) in items {
            if let Some(parent) = local.parent() {
                let _ = ensure_dir(parent);
            }
            tasks.push(TransferTask::new(
                TaskKind::Download,
                connection,
                remote,
                local.to_string_lossy().to_string(),
                size,
            ));
        }
        self.register_many(tasks);
    }

    pub fn add_uploads(&self, connection: &Connection, items: Vec<(PathBuf, String, String)>) {
        let mut tasks = Vec::new();
        for (local, remote_dir, name) in items {
            let Ok(meta) = std::fs::metadata(&local) else {
                continue;
            };
            let remote = format!("/{}/{}", remote_dir.trim_matches('/'), name);
            let remote = remote.replace("//", "/");
            tasks.push(TransferTask::new(
                TaskKind::Upload,
                connection,
                remote,
                local.to_string_lossy().to_string(),
                meta.len(),
            ));
        }
        self.register_many(tasks);
    }

    fn register_many(&self, tasks: Vec<TransferTask>) {
        if tasks.is_empty() {
            return;
        }
        {
            let mut inner = self.inner.lock().unwrap();
            for task in &tasks {
                inner.tasks.insert(task.id.clone(), task.clone());
                inner.dirty.insert(task.id.clone());
            }
        }
        self.store.upsert_many(&tasks);
        self.notify_list();
        self.schedule();
    }

    // ------------------------------------------------------------------
    // 文件夹按需展开（不预先遍历整棵树）
    // ------------------------------------------------------------------
    pub fn add_folder_downloads(&self, connection: &Connection, folders: Vec<(String, PathBuf)>) {
        if folders.is_empty() {
            return;
        }
        {
            let mut pending = self.pending.lock().unwrap();
            for (remote, local) in folders {
                pending.push_back(PendingJob::Download {
                    connection_id: connection.id.clone(),
                    remote,
                    local,
                });
            }
        }
        self.kick_expansion();
    }

    pub fn add_folder_uploads(
        &self,
        connection: &Connection,
        folders: Vec<(PathBuf, String)>,
        mode: ConflictMode,
    ) {
        if folders.is_empty() {
            return;
        }
        {
            let mut pending = self.pending.lock().unwrap();
            for (local, parent_dir) in folders {
                let name = local
                    .file_name()
                    .map(|name| name.to_string_lossy().to_string())
                    .unwrap_or_default();
                let remote_dir = crate::backends::normalize_path(&format!(
                    "{}/{}",
                    parent_dir.trim_end_matches('/'),
                    name
                ));
                pending.push_back(PendingJob::Upload {
                    connection_id: connection.id.clone(),
                    local,
                    remote_dir,
                    mode,
                });
            }
        }
        self.kick_expansion();
    }

    fn kick_expansion(&self) {
        if self.expanding.swap(true, Ordering::SeqCst) {
            return;
        }
        let Some(owner) = self.self_ref.lock().unwrap().upgrade() else {
            self.expanding.store(false, Ordering::SeqCst);
            return;
        };
        let _ = thread::Builder::new()
            .name("fnos-expand".into())
            .spawn(move || {
                loop {
                    let job = owner.pending.lock().unwrap().pop_front();
                    let Some(job) = job else {
                        break;
                    };
                    owner.expand_job(job);
                }
                owner.expanding.store(false, Ordering::SeqCst);
                if !owner.pending.lock().unwrap().is_empty() {
                    owner.kick_expansion();
                }
            });
    }

    fn expand_job(&self, job: PendingJob) {
        match job {
            PendingJob::Download {
                connection_id,
                remote,
                local,
            } => {
                let Ok(connection) = self.connection_for(&connection_id) else {
                    return;
                };
                let mut backend = create_backend(&connection);
                if backend.connect().is_err() {
                    return;
                }
                let children = backend.list_dir(&remote).unwrap_or_default();
                backend.close();
                let _ = ensure_dir(&local);
                let mut files = Vec::new();
                let mut subfolders = Vec::new();
                for child in children {
                    if child.is_dir {
                        subfolders.push((
                            child.path.clone(),
                            local.join(safe_local_name(&child.name)),
                        ));
                    } else {
                        files.push((
                            child.path.clone(),
                            local.join(safe_local_name(&child.name)),
                            child.size,
                        ));
                    }
                }
                if !files.is_empty() {
                    self.add_downloads(&connection, files);
                }
                if !subfolders.is_empty() {
                    let mut pending = self.pending.lock().unwrap();
                    for (remote_path, local_path) in subfolders {
                        pending.push_back(PendingJob::Download {
                            connection_id: connection.id.clone(),
                            remote: remote_path,
                            local: local_path,
                        });
                    }
                }
            }
            PendingJob::Upload {
                connection_id,
                local,
                remote_dir,
                mode,
            } => {
                let Ok(connection) = self.connection_for(&connection_id) else {
                    return;
                };
                let Ok(entries) = std::fs::read_dir(&local) else {
                    return;
                };
                let mut backend = create_backend(&connection);
                if backend.connect().is_err() {
                    return;
                }
                let existing: HashSet<String> = backend
                    .list_dir(&remote_dir)
                    .map(|list| list.into_iter().map(|item| item.name).collect())
                    .unwrap_or_default();
                backend.close();
                let mut files: Vec<(PathBuf, String, String)> = Vec::new();
                let mut subfolders: Vec<(PathBuf, String)> = Vec::new();
                let mut reserved: HashSet<String> = HashSet::new();
                for entry in entries.flatten() {
                    let path = entry.path();
                    let Some(name) = path
                        .file_name()
                        .map(|value| value.to_string_lossy().to_string())
                    else {
                        continue;
                    };
                    if path.is_dir() {
                        subfolders.push((
                            path,
                            format!("{}/{}", remote_dir.trim_end_matches('/'), name),
                        ));
                        continue;
                    }
                    let exists = existing.contains(&name) || reserved.contains(&name);
                    let final_name = match mode {
                        ConflictMode::Skip if exists => continue,
                        ConflictMode::Rename if exists => {
                            let candidate = unique_conflict_name(&name, &existing, &reserved);
                            reserved.insert(candidate.clone());
                            candidate
                        }
                        _ => name.clone(),
                    };
                    files.push((path, remote_dir.clone(), final_name));
                }
                if !files.is_empty() {
                    self.add_uploads(&connection, files);
                }
                if !subfolders.is_empty() {
                    let mut pending = self.pending.lock().unwrap();
                    for (local_path, remote_path) in subfolders {
                        pending.push_back(PendingJob::Upload {
                            connection_id: connection.id.clone(),
                            local: local_path,
                            remote_dir: remote_path,
                            mode,
                        });
                    }
                }
            }
        }
        self.schedule();
    }

    // ------------------------------------------------------------------
    // 控制
    // ------------------------------------------------------------------
    pub fn pause(&self, id: &str) {
        let mut inner = self.inner.lock().unwrap();
        let Some(task) = inner.tasks.get_mut(id) else {
            return;
        };
        if !matches!(task.state, TaskState::Queued | TaskState::Running) {
            return;
        }
        task.state = TaskState::Paused;
        task.speed = 0.0;
        inner.dirty.insert(id.to_string());
        if let Some(runner) = inner.runners.get(id) {
            runner.pause.store(true, Ordering::SeqCst);
        }
        drop(inner);
        self.notify_task(id);
    }

    pub fn resume(&self, id: &str) {
        {
            let mut inner = self.inner.lock().unwrap();
            let Some(task) = inner.tasks.get_mut(id) else {
                return;
            };
            if !matches!(
                task.state,
                TaskState::Paused | TaskState::Failed | TaskState::Canceled
            ) {
                return;
            }
            task.state = TaskState::Queued;
            task.error.clear();
            inner.dirty.insert(id.to_string());
        }
        self.notify_task(id);
        self.schedule();
    }

    pub fn cancel(&self, id: &str) {
        let mut finish_now = false;
        {
            let mut inner = self.inner.lock().unwrap();
            let Some(task) = inner.tasks.get_mut(id) else {
                return;
            };
            task.state = TaskState::Canceled;
            task.speed = 0.0;
            inner.dirty.insert(id.to_string());
            match inner.runners.get(id) {
                Some(runner) => runner.cancel.store(true, Ordering::SeqCst),
                None => finish_now = true,
            }
        }
        if finish_now {
            self.finish(id, TaskState::Canceled, "");
        }
        self.notify_task(id);
    }

    pub fn remove_many(&self, ids: Vec<String>) {
        let mut removed = Vec::new();
        let mut deferred = Vec::new();
        {
            let mut inner = self.inner.lock().unwrap();
            for id in ids {
                let Some(task) = inner.tasks.get(&id) else {
                    continue;
                };
                if inner.runners.contains_key(&id) && !task.state.finished() {
                    if let Some(task) = inner.tasks.get_mut(&id) {
                        task.state = TaskState::Canceled;
                        task.speed = 0.0;
                    }
                    if let Some(runner) = inner.runners.get(&id) {
                        runner.cancel.store(true, Ordering::SeqCst);
                    }
                    inner.pending_remove.insert(id.clone());
                    inner.dirty.insert(id.clone());
                    deferred.push(id);
                    continue;
                }
                inner.tasks.remove(&id);
                inner.last_bytes.remove(&id);
                inner.dirty.remove(&id);
                inner.pending_remove.remove(&id);
                removed.push(id);
            }
        }
        if !removed.is_empty() {
            self.store.delete_many(&removed);
            for id in &removed {
                let _ = self.events.send(ManagerEvent::TaskRemoved(id.clone()));
            }
        }
        for id in deferred {
            self.notify_task(&id);
        }
    }

    pub fn pause_all(&self) {
        for task in self.tasks() {
            if matches!(task.state, TaskState::Running | TaskState::Queued) {
                self.pause(&task.id);
            }
        }
    }

    pub fn resume_all(&self) {
        for task in self.tasks() {
            if matches!(task.state, TaskState::Paused | TaskState::Failed) {
                self.resume(&task.id);
            }
        }
    }

    pub fn clear_tasks(&self, states: &[TaskState]) -> usize {
        let ids: Vec<String> = {
            let inner = self.inner.lock().unwrap();
            inner
                .tasks
                .values()
                .filter(|task| states.contains(&task.state))
                .map(|task| task.id.clone())
                .collect()
        };
        let count = ids.len();
        self.remove_many(ids);
        count
    }

    pub fn clear_all(&self) {
        let ids: Vec<String> = self.tasks().into_iter().map(|task| task.id).collect();
        self.remove_many(ids);
    }

    pub fn cancel_all(&self) {
        for task in self.tasks() {
            if !task.state.finished() {
                self.cancel(&task.id);
            }
        }
    }

    /// 启动后台持久化线程（每 2 秒写一次脏任务）。
    pub fn start_persistence(self: &Arc<Self>) {
        let manager = self.clone();
        let _ = thread::Builder::new()
            .name("fnos-persist".into())
            .spawn(move || loop {
                thread::sleep(Duration::from_secs(2));
                let snapshot: Vec<TransferTask> = {
                    let mut inner = manager.inner.lock().unwrap();
                    if inner.shutting_down {
                        break;
                    }
                    let ids: Vec<String> = inner.dirty.drain().collect();
                    ids.iter()
                        .filter_map(|id| inner.tasks.get(id).cloned())
                        .collect()
                };
                for task in snapshot {
                    manager.store.update_task(&task);
                }
            });
    }

    pub fn shutdown(&self) {
        {
            let mut inner = self.inner.lock().unwrap();
            inner.shutting_down = true;
            for runner in inner.runners.values() {
                runner.cancel.store(true, Ordering::SeqCst);
            }
        }
        // 给后台线程一个总的收尾时间，绝不长时间卡住界面线程
        let deadline = Instant::now() + Duration::from_millis(700);
        while Instant::now() < deadline {
            if self.inner.lock().unwrap().runners.is_empty() {
                break;
            }
            thread::sleep(Duration::from_millis(20));
        }
        for task in self.tasks() {
            self.store.update_task(&task);
        }
    }

    // ------------------------------------------------------------------
    // 调度
    // ------------------------------------------------------------------
    fn settings(&self) -> (usize, usize) {
        let config = self.config.lock().unwrap();
        (config.max_concurrent.max(1), config.segments_per_task.max(1))
    }

    pub fn effective_segments(&self) -> usize {
        let (max_concurrent, configured) = self.settings();
        let limit = max_concurrent.min(MAX_CONCURRENT).max(1);
        configured.min(MAX_TOTAL_SEGMENTS / limit).max(1)
    }

    fn schedule(&self) {
        let Some(owner) = self.self_ref.lock().unwrap().upgrade() else {
            return;
        };
        let (limit, _) = self.settings();
        let limit = limit.min(MAX_CONCURRENT).max(1);
        let mut to_start = Vec::new();
        {
            let mut inner = self.inner.lock().unwrap();
            if inner.shutting_down {
                return;
            }
            let running = inner
                .tasks
                .values()
                .filter(|task| task.state == TaskState::Running)
                .count();
            let slots = limit.saturating_sub(running);
            if slots == 0 {
                return;
            }
            let mut queued: Vec<(f64, String)> = inner
                .tasks
                .values()
                .filter(|task| task.state == TaskState::Queued)
                .map(|task| (task.created_at, task.id.clone()))
                .collect();
            queued.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal));
            for (_, id) in queued.into_iter().take(slots) {
                if let Some(task) = inner.tasks.get_mut(&id) {
                    task.state = TaskState::Running;
                    task.error.clear();
                    task.speed = 0.0;
                }
                inner.runners.insert(
                    id.clone(),
                    RunnerHandle {
                        pause: Arc::new(AtomicBool::new(false)),
                        cancel: Arc::new(AtomicBool::new(false)),
                    },
                );
                inner.dirty.insert(id.clone());
                to_start.push(id);
            }
        }
        for id in to_start {
            let manager = owner.clone();
            let name = format!("transfer-{}", &id[..6.min(id.len())]);
            let _ = thread::Builder::new()
                .name(name)
                .spawn(move || manager.run_task(id));
        }
    }

    fn run_task(self: Arc<Self>, id: String) {
        let (pause, cancel) = {
            let inner = self.inner.lock().unwrap();
            match inner.runners.get(&id) {
                Some(runner) => (runner.pause.clone(), runner.cancel.clone()),
                None => return,
            }
        };
        let Some(task) = self.task(&id) else {
            return;
        };
        let result = match task.kind {
            TaskKind::Download => self.run_download(&task, &pause, &cancel),
            TaskKind::Upload => self.run_upload(&task, &pause, &cancel),
        };
        match result {
            Ok(Outcome::Completed) => self.finish(&id, TaskState::Completed, ""),
            Ok(Outcome::Paused) => self.finish(&id, TaskState::Paused, ""),
            Ok(Outcome::Canceled) | Err(BackendError::Aborted) => {
                self.finish(&id, TaskState::Canceled, "")
            }
            Err(exc) => self.finish(&id, TaskState::Failed, &exc.to_string()),
        }
    }

    fn finish(&self, id: &str, state: TaskState, error: &str) {
        let remove_after;
        let mut final_state = state;
        let task_snapshot;
        {
            let mut inner = self.inner.lock().unwrap();
            if !inner.tasks.contains_key(id) {
                inner.runners.remove(id);
                return;
            }
            if state == TaskState::Canceled && inner.shutting_down {
                final_state = TaskState::Paused;
            }
            task_snapshot = {
                let task = inner.tasks.get_mut(id).expect("task exists");
                task.state = final_state;
                task.error = error.to_string();
                task.speed = 0.0;
                if final_state == TaskState::Completed {
                    task.transferred = task.size;
                    task.segments.clear();
                }
                task.clone()
            };
            inner.runners.remove(id);
            inner.dirty.insert(id.to_string());
            remove_after = inner.pending_remove.remove(id);
        }
        self.store.update_task(&task_snapshot);

        if final_state == TaskState::Canceled {
            if task_snapshot.kind == TaskKind::Download {
                let _ = std::fs::remove_file(format!("{}.fnpart", task_snapshot.local_path));
            } else {
                let connections = self.connections.clone();
                let task = task_snapshot.clone();
                let _ = thread::spawn(move || {
                    let connection = connections.lock().unwrap().get(&task.connection_id);
                    if let Some(connection) = connection {
                        let mut backend = create_backend(&connection);
                        if backend.connect().is_ok() {
                            let _ = backend.delete(&format!("{}.fnpart", task.remote_path), false);
                            backend.close();
                        }
                    }
                });
            }
        }

        match final_state {
            TaskState::Completed => {
                let _ = self.events.send(ManagerEvent::Notice(
                    "info".into(),
                    format!("{}完成：{}", task_snapshot.kind.label(), task_snapshot.name()),
                ));
            }
            TaskState::Failed => {
                let _ = self.events.send(ManagerEvent::Notice(
                    "error".into(),
                    format!(
                        "{}失败：{} — {}",
                        task_snapshot.kind.label(),
                        task_snapshot.name(),
                        error
                    ),
                ));
            }
            _ => {}
        }
        self.notify_task(id);

        if remove_after {
            {
                let mut inner = self.inner.lock().unwrap();
                inner.tasks.remove(id);
                inner.last_bytes.remove(id);
                inner.dirty.remove(id);
            }
            self.store.delete_many(&[id.to_string()]);
            let _ = self.events.send(ManagerEvent::TaskRemoved(id.to_string()));
            return;
        }
        if !self.inner.lock().unwrap().shutting_down {
            self.schedule();
        }
    }

    fn notify_list(&self) {
        let _ = self.events.send(ManagerEvent::TaskListChanged);
    }

    fn notify_task(&self, id: &str) {
        let _ = self.events.send(ManagerEvent::TaskChanged(id.to_string()));
    }

    fn connection_for(&self, id: &str) -> Result<Connection, BackendError> {
        self.connections
            .lock()
            .unwrap()
            .get(id)
            .ok_or_else(|| BackendError::Storage("对应的服务器配置已被删除".into()))
    }

    fn backend_for(&self, connection: &Connection) -> Result<Box<dyn StorageBackend>, BackendError> {
        let mut backend = create_backend(connection);
        backend.connect()?;
        Ok(backend)
    }

    // ------------------------------------------------------------------
    // 下载实现
    // ------------------------------------------------------------------
    fn run_download(
        &self,
        task: &TransferTask,
        pause: &Arc<AtomicBool>,
        cancel: &Arc<AtomicBool>,
    ) -> Result<Outcome, BackendError> {
        let connection = self.connection_for(&task.connection_id)?;
        let mut backend = self.backend_for(&connection)?;
        let result = (|| -> Result<Outcome, BackendError> {
            let total = backend.size(&task.remote_path)?;
            self.update_task(&task.id, |item| item.size = total);
            let part = format!("{}.fnpart", task.local_path);
            if let Some(parent) = Path::new(&task.local_path).parent() {
                let _ = ensure_dir(parent);
            }
            if total == 0 {
                let _ = std::fs::write(&task.local_path, b"");
                return Ok(Outcome::Completed);
            }
            let resumable = backend.probe_range(&task.remote_path);
            let segments = self.plan_segments(task, &part, total, resumable);
            self.update_task(&task.id, |item| {
                item.resumable = resumable;
                item.segments = segments.clone();
            });
            if segments.iter().all(|segment| segment.pos >= segment.end) {
                finalize_download(task);
                return Ok(Outcome::Completed);
            }
            let base: u64 = segments.iter().map(|segment| segment.pos - segment.start).sum();
            self.update_task(&task.id, |item| item.transferred = base);

            let mut handles = Vec::new();
            for segment in segments {
                if segment.pos >= segment.end {
                    continue;
                }
                let connection = connection.clone();
                let remote = task.remote_path.clone();
                let part = part.clone();
                let task_id = task.id.clone();
                let pause = pause.clone();
                let cancel = cancel.clone();
                let inner = self.inner.clone();
                let store = self.store.clone();
                let events = self.events.clone();
                handles.push(thread::spawn(move || {
                    download_segment(
                        &connection, &remote, &part, segment, &task_id, &pause, &cancel, &inner,
                        &store, &events,
                    )
                }));
            }
            let mut first_error: Option<BackendError> = None;
            for handle in handles {
                if let Ok(Err(exc)) = handle.join() {
                    if first_error.is_none() {
                        first_error = Some(exc);
                    }
                }
            }
            if cancel.load(Ordering::SeqCst) {
                return Ok(Outcome::Canceled);
            }
            if let Some(exc) = first_error {
                return Err(exc);
            }
            if pause.load(Ordering::SeqCst) {
                return Ok(Outcome::Paused);
            }
            finalize_download(task);
            Ok(Outcome::Completed)
        })();
        backend.close();
        result
    }

    fn plan_segments(
        &self,
        task: &TransferTask,
        part: &str,
        total: u64,
        resumable: bool,
    ) -> Vec<Segment> {
        let reusable = resumable
            && Path::new(part).exists()
            && std::fs::metadata(part).map(|meta| meta.len()).unwrap_or(0) == total
            && segments_valid(&task.segments, total);
        if reusable {
            return task.segments.clone();
        }
        let wanted = if resumable {
            self.effective_segments()
        } else {
            1
        };
        let segments = make_segments(total, wanted);
        if let Ok(file) = std::fs::OpenOptions::new()
            .write(true)
            .create(true)
            .truncate(true)
            .open(part)
        {
            let _ = file.set_len(total);
        }
        segments
    }

    // ------------------------------------------------------------------
    // 上传实现
    // ------------------------------------------------------------------
    fn run_upload(
        &self,
        task: &TransferTask,
        pause: &Arc<AtomicBool>,
        cancel: &Arc<AtomicBool>,
    ) -> Result<Outcome, BackendError> {
        let connection = self.connection_for(&task.connection_id)?;
        let local = PathBuf::from(&task.local_path);
        if !local.is_file() {
            return Err(BackendError::Storage("本地文件不存在".into()));
        }
        let total = std::fs::metadata(&local).map(|meta| meta.len()).unwrap_or(0);
        self.update_task(&task.id, |item| item.size = total);
        let mut backend = self.backend_for(&connection)?;
        let tmp = format!("{}.fnpart", task.remote_path);
        let parent = task
            .remote_path
            .rsplit_once('/')
            .map(|(parent, _)| if parent.is_empty() { "/" } else { parent })
            .unwrap_or("/");
        backend.mkdirs(parent)?;

        // 首次上传时实测服务器是否真能续写：WebDAV 协议本身没有断点续传标准，
        // 有些服务器会忽略 Content-Range 直接覆盖，必须先探测再决定策略。
        let mut known_unsupported = connection
            .extra
            .get("partial_put")
            .and_then(|value| value.as_bool())
            == Some(false);
        if !known_unsupported
            && connection.protocol == Protocol::Webdav
            && connection.extra.get("partial_put").is_none()
        {
            let supported = backend.probe_partial_upload(parent);
            self.set_connection_partial(&connection.id, supported);
            known_unsupported = !supported;
        }
        if known_unsupported {
            self.update_task(&task.id, |item| item.resumable = false);
        }

        let result = (|| -> Result<Outcome, BackendError> {
            if known_unsupported || total == 0 {
                backend.upload_stream(
                    &local,
                    &tmp,
                    total,
                    self.progress_callback(&task.id),
                    cancel,
                )?;
                backend.move_path(&tmp, &task.remote_path)?;
                return Ok(Outcome::Completed);
            }
            let mut attempt = 0u32;
            loop {
                match self.upload_once(&mut *backend, task, &local, &tmp, total, pause, cancel) {
                    Ok(outcome) => return Ok(outcome),
                    Err(BackendError::ResumeUnsupported(message)) => {
                        return Err(BackendError::ResumeUnsupported(message))
                    }
                    Err(BackendError::Aborted) => return Err(BackendError::Aborted),
                    Err(exc) => {
                        attempt += 1;
                        if attempt > MAX_RETRIES || pause.load(Ordering::SeqCst) {
                            return Err(exc);
                        }
                        thread::sleep(Duration::from_secs(
                            (1u64 << attempt.min(3)).min(10),
                        ));
                    }
                }
            }
        })();

        // 服务器不支持分片时降级为整文件上传
        let result = match result {
            Err(BackendError::ResumeUnsupported(message)) => {
                let _ = backend.delete(&tmp, false);
                self.set_connection_unsupported(&connection.id);
                self.update_task(&task.id, |item| item.resumable = false);
                let _ = self.events.send(ManagerEvent::Notice("warning".into(), message));
                match backend.upload_stream(
                    &local,
                    &tmp,
                    total,
                    self.progress_callback(&task.id),
                    cancel,
                ) {
                    Ok(()) => backend
                        .move_path(&tmp, &task.remote_path)
                        .map(|_| Outcome::Completed),
                    Err(exc) => Err(exc),
                }
            }
            other => other,
        };
        backend.close();
        result
    }

    fn upload_once(
        &self,
        backend: &mut dyn StorageBackend,
        task: &TransferTask,
        local: &Path,
        tmp: &str,
        total: u64,
        pause: &Arc<AtomicBool>,
        cancel: &Arc<AtomicBool>,
    ) -> Result<Outcome, BackendError> {
        let mut handle = backend.open_upload(tmp, &task.remote_path, total)?;
        let mut offset = handle.offset();
        if offset > total {
            handle.close();
            let _ = backend.delete(tmp, false);
            handle = backend.open_upload(tmp, &task.remote_path, total)?;
            offset = handle.offset();
        }
        self.update_task(&task.id, |item| item.transferred = offset);
        if offset >= total {
            handle.sync()?;
            handle.commit()?;
            handle.close();
            return Ok(Outcome::Completed);
        }
        use std::io::{Read, Seek, SeekFrom};
        let mut source = std::fs::File::open(local)
            .map_err(|exc| BackendError::Storage(format!("打开本地文件失败：{}", exc)))?;
        source
            .seek(SeekFrom::Start(offset))
            .map_err(|exc| BackendError::Storage(format!("定位本地文件失败：{}", exc)))?;
        let mut buffer = vec![0u8; UPLOAD_CHUNK];
        let mut since_sync = 0u64;
        loop {
            if cancel.load(Ordering::SeqCst) {
                handle.sync().ok();
                handle.close();
                return Ok(Outcome::Canceled);
            }
            if pause.load(Ordering::SeqCst) {
                handle.sync()?;
                handle.close();
                return Ok(Outcome::Paused);
            }
            let read = source
                .read(&mut buffer)
                .map_err(|exc| BackendError::Storage(format!("读取本地文件失败：{}", exc)))?;
            if read == 0 {
                break;
            }
            handle.write(&buffer[..read])?;
            since_sync += read as u64;
            self.advance(&task.id, read as u64);
            if since_sync >= UPLOAD_SYNC_EVERY {
                handle.sync()?;
                since_sync = 0;
            }
        }
        handle.sync()?;
        handle.commit()?;
        handle.close();
        Ok(Outcome::Completed)
    }

    fn set_connection_unsupported(&self, connection_id: &str) {
        self.set_connection_partial(connection_id, false);
    }

    fn set_connection_partial(&self, connection_id: &str, supported: bool) {
        let mut store = self.connections.lock().unwrap();
        if let Some(mut connection) = store.get(connection_id) {
            connection
                .extra
                .insert("partial_put".to_string(), serde_json::Value::Bool(supported));
            store.upsert(connection);
        }
    }

    fn update_task(&self, id: &str, apply: impl FnOnce(&mut TransferTask)) {
        let mut inner = self.inner.lock().unwrap();
        if let Some(task) = inner.tasks.get_mut(id) {
            apply(task);
            inner.dirty.insert(id.to_string());
        }
    }

    fn advance(&self, id: &str, delta: u64) {
        let mut inner = self.inner.lock().unwrap();
        if let Some(task) = inner.tasks.get_mut(id) {
            task.transferred = task.transferred.saturating_add(delta);
            inner.dirty.insert(id.to_string());
        }
    }

    /// 供上传数据流回调进度：直接写入任务状态，界面 ~300ms 内即可看到。
    fn progress_callback(&self, id: &str) -> Arc<dyn Fn(u64) + Send + Sync> {
        let inner = self.inner.clone();
        let task_id = id.to_string();
        Arc::new(move |sent: u64| {
            let Ok(mut locked) = inner.lock() else {
                return;
            };
            if let Some(task) = locked.tasks.get_mut(&task_id) {
                task.transferred = if task.size == 0 {
                    sent
                } else {
                    sent.min(task.size)
                };
                locked.dirty.insert(task_id.clone());
            }
        })
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Outcome {
    Completed,
    Paused,
    Canceled,
}

fn finalize_download(task: &TransferTask) {
    let part = format!("{}.fnpart", task.local_path);
    let local = PathBuf::from(&task.local_path);
    let _ = std::fs::remove_file(&local);
    let _ = std::fs::rename(&part, &local);
}

#[allow(clippy::too_many_arguments)]
fn download_segment(
    connection: &Connection,
    remote: &str,
    part: &str,
    segment: Segment,
    task_id: &str,
    pause: &Arc<AtomicBool>,
    cancel: &Arc<AtomicBool>,
    inner: &Arc<Mutex<Inner>>,
    store: &Arc<TaskStore>,
    events: &Sender<ManagerEvent>,
) -> Result<(), BackendError> {
    let mut attempt = 0u32;
    loop {
        if cancel.load(Ordering::SeqCst) {
            return Err(BackendError::Aborted);
        }
        if pause.load(Ordering::SeqCst) {
            return Ok(());
        }
        let mut backend = create_backend(connection);
        if let Err(exc) = backend.connect() {
            attempt += 1;
            if attempt > MAX_RETRIES {
                return Err(exc);
            }
            thread::sleep(Duration::from_secs((1u64 << attempt.min(3)).min(10)));
            continue;
        }
        let mut position = {
            let locked = inner.lock().unwrap();
            locked
                .tasks
                .get(task_id)
                .and_then(|task| {
                    task.segments
                        .iter()
                        .find(|item| item.start == segment.start && item.end == segment.end)
                        .map(|item| item.pos)
                })
                .unwrap_or(segment.pos)
        };
        let mut file = match std::fs::OpenOptions::new().read(true).write(true).open(part) {
            Ok(file) => file,
            Err(exc) => {
                backend.close();
                return Err(BackendError::Storage(format!("打开本地文件失败：{}", exc)));
            }
        };
        use std::io::{Seek, SeekFrom, Write};
        let outcome = (|| -> Result<(), BackendError> {
            while position < segment.end {
                if cancel.load(Ordering::SeqCst) {
                    return Err(BackendError::Aborted);
                }
                if pause.load(Ordering::SeqCst) {
                    return Ok(());
                }
                let chunk_end = (position + DOWNLOAD_STEP).min(segment.end);
                backend.read_range(remote, position, chunk_end, &mut |data| {
                    file.seek(SeekFrom::Start(position))
                        .map_err(|exc| BackendError::Storage(format!("写入本地文件失败：{}", exc)))?;
                    file.write_all(data)
                        .map_err(|exc| BackendError::Storage(format!("写入本地文件失败：{}", exc)))?;
                    position += data.len() as u64;
                    let mut locked = inner.lock().unwrap();
                    if let Some(task) = locked.tasks.get_mut(task_id) {
                        task.transferred = task.transferred.saturating_add(data.len() as u64);
                        if let Some(item) = task
                            .segments
                            .iter_mut()
                            .find(|item| item.start == segment.start && item.end == segment.end)
                        {
                            item.pos = position;
                        }
                        locked.dirty.insert(task_id.to_string());
                    }
                    Ok(())
                })?;
                let _ = file.flush();
            }
            Ok(())
        })();
        backend.close();
        match outcome {
            Ok(()) => {
                let snapshot = inner.lock().unwrap().tasks.get(task_id).cloned();
                if let Some(task) = snapshot {
                    store.update_task(&task);
                }
                let _ = events.send(ManagerEvent::Repaint);
                return Ok(());
            }
            Err(BackendError::Aborted) => return Err(BackendError::Aborted),
            Err(exc) => {
                attempt += 1;
                if attempt > MAX_RETRIES {
                    return Err(exc);
                }
                thread::sleep(Duration::from_secs((1u64 << attempt.min(3)).min(10)));
            }
        }
    }
}

fn make_segments(total: u64, wanted: usize) -> Vec<Segment> {
    let wanted = wanted.clamp(1, 16);
    if total <= MIN_SEGMENT {
        return vec![Segment {
            start: 0,
            end: total,
            pos: 0,
        }];
    }
    let count = wanted.min((total / MIN_SEGMENT) as usize).max(1);
    let base = total / count as u64;
    let remainder = total % count as u64;
    let mut segments = Vec::with_capacity(count);
    let mut cursor = 0u64;
    for index in 0..count {
        let length = base + if (index as u64) < remainder { 1 } else { 0 };
        segments.push(Segment {
            start: cursor,
            end: cursor + length,
            pos: cursor,
        });
        cursor += length;
    }
    segments
}

fn segments_valid(segments: &[Segment], total: u64) -> bool {
    if segments.is_empty() {
        return false;
    }
    if segments[0].start != 0 || segments[segments.len() - 1].end != total {
        return false;
    }
    segments.iter().all(|segment| {
        segment.start <= segment.pos && segment.pos <= segment.end && segment.end <= total
    })
}

/// 由 UI 使用的辅助：当前时间戳。
pub fn now() -> f64 {
    now_secs()
}

fn unique_conflict_name(
    name: &str,
    existing: &HashSet<String>,
    reserved: &HashSet<String>,
) -> String {
    let (stem, ext) = match name.rsplit_once('.') {
        Some((stem, ext)) if !stem.is_empty() => (stem.to_string(), format!(".{}", ext)),
        _ => (name.to_string(), String::new()),
    };
    for number in 1..1000 {
        let candidate = format!("{}({}){}", stem, number, ext);
        if !existing.contains(&candidate) && !reserved.contains(&candidate) {
            return candidate;
        }
    }
    name.to_string()
}

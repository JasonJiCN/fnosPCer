//! Tauri 2 后端：复用 fnos-pcer 的核心能力，向 React 前端暴露命令与事件。

#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::path::PathBuf;
use std::sync::mpsc::{channel, Receiver, RecvTimeoutError};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use fnos_pcer_lib::backends::base::join_path;
use fnos_pcer_lib::backends::{create_backend, parent_path, StorageBackend};
use fnos_pcer_lib::config::{AppConfig, ConnectionStore, SettingsStore};
use fnos_pcer_lib::db::TaskStore;
use fnos_pcer_lib::models::{Connection, Protocol, RemoteEntry, TaskState, TransferTask};
use fnos_pcer_lib::paths;
use fnos_pcer_lib::transfer::{ConflictMode, ManagerEvent, Stats, TransferManager};
use serde::{Deserialize, Serialize};
use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Emitter, Manager, State, WindowEvent};

struct AppState {
    connections: Arc<Mutex<ConnectionStore>>,
    config: Arc<Mutex<AppConfig>>,
    manager: Arc<TransferManager>,
}

fn err<E: std::fmt::Display>(error: E) -> String {
    error.to_string()
}

fn connection_of(state: &AppState, id: &str) -> Result<Connection, String> {
    state
        .connections
        .lock()
        .unwrap()
        .get(id)
        .ok_or_else(|| "连接不存在或已被删除".to_string())
}

// ---------------------------------------------------------------------------
// DTO
// ---------------------------------------------------------------------------

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct ConnectionDto {
    id: String,
    name: String,
    protocol: String,
    host: String,
    port: u16,
    username: String,
    password: String,
    root: String,
    secure: bool,
    insecure: bool,
    /// 上传是否支持文件内断点续传（WebDAV 服务器不支持分片 PUT 时为 false）
    upload_resumable: bool,
    describe: String,
    base_url: String,
}

impl From<&Connection> for ConnectionDto {
    fn from(item: &Connection) -> Self {
        let insecure = item
            .extra
            .get("insecure")
            .and_then(|value| value.as_bool())
            .unwrap_or(false);
        let upload_resumable = item.protocol != Protocol::Webdav
            || item
                .extra
                .get("partial_put")
                .and_then(|value| value.as_bool())
                != Some(false);
        Self {
            id: item.id.clone(),
            name: item.name.clone(),
            protocol: item.protocol.as_str().to_string(),
            host: item.host.clone(),
            port: item.port,
            username: item.username.clone(),
            password: item.password.clone(),
            root: item.root.clone(),
            secure: item.secure,
            insecure,
            upload_resumable,
            describe: item.describe(),
            base_url: item.base_url(),
        }
    }
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct ConnectionInput {
    id: Option<String>,
    name: String,
    protocol: String,
    host: String,
    port: u16,
    username: String,
    password: String,
    root: String,
    secure: bool,
    insecure: bool,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct EntryDto {
    name: String,
    path: String,
    is_dir: bool,
    size: u64,
    mtime: f64,
    kind: String,
}

impl From<RemoteEntry> for EntryDto {
    fn from(entry: RemoteEntry) -> Self {
        Self {
            kind: entry.kind_label(),
            name: entry.name,
            path: entry.path,
            is_dir: entry.is_dir,
            size: entry.size,
            mtime: entry.mtime,
        }
    }
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct BrowseDto {
    path: String,
    entries: Vec<EntryDto>,
}

#[derive(Serialize, Clone)]
#[serde(rename_all = "camelCase")]
struct TaskDto {
    id: String,
    kind: String,
    connection_id: String,
    connection_name: String,
    remote_path: String,
    local_path: String,
    name: String,
    size: u64,
    transferred: u64,
    progress: f64,
    state: String,
    state_label: String,
    error: String,
    speed: f64,
    resumable: bool,
    created_at: f64,
}

impl From<&TransferTask> for TaskDto {
    fn from(task: &TransferTask) -> Self {
        Self {
            id: task.id.clone(),
            kind: task.kind.as_str().to_string(),
            connection_id: task.connection_id.clone(),
            connection_name: task.connection_name.clone(),
            remote_path: task.remote_path.clone(),
            local_path: task.local_path.clone(),
            name: task.name(),
            size: task.size,
            transferred: task.transferred,
            progress: task.progress(),
            state: task.state.as_str().to_string(),
            state_label: task.state.label().to_string(),
            error: task.error.clone(),
            speed: task.speed,
            resumable: task.resumable,
            created_at: task.created_at,
        }
    }
}

#[derive(Serialize, Clone)]
#[serde(rename_all = "camelCase")]
struct ProgressDto {
    id: String,
    transferred: u64,
    progress: f64,
    speed: f64,
    state: String,
}

#[derive(Serialize, Clone)]
#[serde(rename_all = "camelCase")]
struct StatsDto {
    speed: f64,
    running: usize,
    queued: usize,
    paused: usize,
    total: usize,
}

impl From<Stats> for StatsDto {
    fn from(stats: Stats) -> Self {
        Self {
            speed: stats.speed,
            running: stats.running,
            queued: stats.queued,
            paused: stats.paused,
            total: stats.total,
        }
    }
}

#[derive(Serialize, Clone)]
#[serde(rename_all = "camelCase")]
struct TasksDto {
    tasks: Vec<TaskDto>,
    stats: StatsDto,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct ClassifiedPaths {
    files: Vec<String>,
    folders: Vec<String>,
}

#[tauri::command]
fn classify_paths(paths: Vec<String>) -> ClassifiedPaths {
    let mut files = Vec::new();
    let mut folders = Vec::new();
    for path in paths {
        match std::fs::metadata(&path) {
            Ok(meta) if meta.is_dir() => folders.push(path),
            Ok(_) => files.push(path),
            Err(_) => {}
        }
    }
    ClassifiedPaths { files, folders }
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct SettingsDto {
    max_concurrent: usize,
    segments_per_task: usize,
    auto_resume: bool,
    download_dir: String,
    download_dir_effective: String,
    close_to_tray: bool,
    autostart: bool,
    upload_conflict: String,
}

fn settings_dto(config: &AppConfig) -> SettingsDto {
    SettingsDto {
        max_concurrent: config.max_concurrent,
        segments_per_task: config.segments_per_task,
        auto_resume: config.auto_resume,
        download_dir: config.download_dir.clone(),
        download_dir_effective: config.effective_download_dir().to_string_lossy().to_string(),
        close_to_tray: config.close_to_tray,
        autostart: config.autostart,
        upload_conflict: config.upload_conflict.clone(),
    }
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct BootstrapDto {
    connections: Vec<ConnectionDto>,
    settings: SettingsDto,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct ConflictDto {
    name: String,
    suggestion: String,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct DownloadItem {
    path: String,
    name: String,
    size: u64,
    is_dir: bool,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct UploadFile {
    local: String,
    name: String,
}

// ---------------------------------------------------------------------------
// 连接
// ---------------------------------------------------------------------------

#[tauri::command]
fn connections_list(state: State<'_, AppState>) -> Vec<ConnectionDto> {
    state
        .connections
        .lock()
        .unwrap()
        .all()
        .iter()
        .map(ConnectionDto::from)
        .collect()
}

#[tauri::command]
fn connection_save(
    state: State<'_, AppState>,
    input: ConnectionInput,
) -> Result<ConnectionDto, String> {
    let protocol = match input.protocol.as_str() {
        "sftp" => Protocol::Sftp,
        _ => Protocol::Webdav,
    };
    let mut store = state.connections.lock().unwrap();
    let existing = input
        .id
        .as_ref()
        .and_then(|id| store.get(id))
        .unwrap_or_default();
    let id = input
        .id
        .clone()
        .filter(|id| !id.trim().is_empty())
        .unwrap_or_else(|| existing.id.clone());
    let password = if input.password.is_empty() && !existing.id.is_empty() {
        existing.password.clone()
    } else {
        input.password.clone()
    };
    let mut extra = existing.extra.clone();
    extra.insert("insecure".to_string(), serde_json::Value::Bool(input.insecure));
    let connection = Connection {
        id,
        name: input.name.trim().to_string(),
        protocol,
        host: input.host.trim().to_string(),
        port: input.port,
        username: input.username.trim().to_string(),
        password,
        root: if input.root.trim().is_empty() {
            "/".to_string()
        } else {
            input.root.trim().to_string()
        },
        secure: input.secure,
        extra,
    };
    if connection.host.is_empty() {
        return Err("请填写服务器地址".to_string());
    }
    store.upsert(connection.clone());
    Ok(ConnectionDto::from(&connection))
}

#[tauri::command]
fn connection_delete(state: State<'_, AppState>, id: String) {
    state.connections.lock().unwrap().remove(&id);
}

#[tauri::command]
async fn connection_test(state: State<'_, AppState>, id: String) -> Result<String, String> {
    let connection = connection_of(&state, &id)?;
    tauri::async_runtime::spawn_blocking(move || -> Result<String, String> {
        let mut backend = create_backend(&connection);
        backend.connect().map_err(err)?;
        let path = backend.initial_path();
        let entries = backend.list_dir(&path).map_err(err)?;
        backend.close();
        Ok(format!(
            "连接成功：{}（{} 项）",
            connection.describe(),
            entries.len()
        ))
    })
    .await
    .map_err(err)?
}

// ---------------------------------------------------------------------------
// 浏览与文件操作
// ---------------------------------------------------------------------------

#[tauri::command]
async fn browse(state: State<'_, AppState>, id: String, path: String) -> Result<BrowseDto, String> {
    let connection = connection_of(&state, &id)?;
    tauri::async_runtime::spawn_blocking(move || -> Result<BrowseDto, String> {
        let mut backend = create_backend(&connection);
        backend.connect().map_err(err)?;
        let target = if path.trim().is_empty() {
            backend.initial_path()
        } else {
            path
        };
        let mut entries = backend.list_dir(&target).map_err(err)?;
        entries.sort_by(|a, b| {
            b.is_dir
                .cmp(&a.is_dir)
                .then_with(|| a.name.to_lowercase().cmp(&b.name.to_lowercase()))
        });
        backend.close();
        Ok(BrowseDto {
            path: target,
            entries: entries.into_iter().map(EntryDto::from).collect(),
        })
    })
    .await
    .map_err(err)?
}

#[tauri::command]
async fn mkdir(state: State<'_, AppState>, id: String, parent: String, name: String) -> Result<(), String> {
    let connection = connection_of(&state, &id)?;
    tauri::async_runtime::spawn_blocking(move || -> Result<(), String> {
        let name = name.trim();
        if name.is_empty() {
            return Err("请输入文件夹名称".to_string());
        }
        let mut backend = create_backend(&connection);
        backend.connect().map_err(err)?;
        let target = join_path(&parent, name);
        backend.mkdirs(&target).map_err(err)?;
        backend.close();
        Ok(())
    })
    .await
    .map_err(err)?
}

#[tauri::command]
async fn rename(state: State<'_, AppState>, id: String, path: String, new_name: String) -> Result<(), String> {
    let connection = connection_of(&state, &id)?;
    tauri::async_runtime::spawn_blocking(move || -> Result<(), String> {
        let new_name = new_name.trim();
        if new_name.is_empty() {
            return Err("请输入新的名称".to_string());
        }
        let mut backend = create_backend(&connection);
        backend.connect().map_err(err)?;
        let target = join_path(&parent_path(&path), new_name);
        if target != path {
            backend.move_path(&path, &target).map_err(err)?;
        }
        backend.close();
        Ok(())
    })
    .await
    .map_err(err)?
}

#[tauri::command]
async fn delete_entries(state: State<'_, AppState>, id: String, paths: Vec<String>) -> Result<(), String> {
    let connection = connection_of(&state, &id)?;
    tauri::async_runtime::spawn_blocking(move || -> Result<(), String> {
        let mut backend = create_backend(&connection);
        backend.connect().map_err(err)?;
        let mut errors = Vec::new();
        for path in paths {
            if let Err(error) = backend.delete(&path, true) {
                errors.push(format!("{}：{}", path, error));
            }
        }
        backend.close();
        if errors.is_empty() {
            Ok(())
        } else {
            Err(errors.join("\n"))
        }
    })
    .await
    .map_err(err)?
}

#[tauri::command]
async fn move_entries(state: State<'_, AppState>, id: String, paths: Vec<String>, dest: String) -> Result<(), String> {
    let connection = connection_of(&state, &id)?;
    tauri::async_runtime::spawn_blocking(move || -> Result<(), String> {
        let mut backend = create_backend(&connection);
        backend.connect().map_err(err)?;
        let mut errors = Vec::new();
        for path in paths {
            let name = path.trim_end_matches('/').rsplit('/').next().unwrap_or("");
            let target = join_path(&dest, name);
            if target == path {
                continue;
            }
            if let Err(error) = backend.move_path(&path, &target) {
                errors.push(format!("{}：{}", name, error));
            }
        }
        backend.close();
        if errors.is_empty() {
            Ok(())
        } else {
            Err(errors.join("\n"))
        }
    })
    .await
    .map_err(err)?
}

// ---------------------------------------------------------------------------
// 传输
// ---------------------------------------------------------------------------

#[tauri::command]
fn download(
    state: State<'_, AppState>,
    id: String,
    items: Vec<DownloadItem>,
    target_dir: Option<String>,
) -> Result<usize, String> {
    let connection = connection_of(&state, &id)?;
    let config = state.config.lock().unwrap().clone();
    let dir = target_dir
        .filter(|dir| !dir.trim().is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| config.effective_download_dir());
    paths::ensure_dir(&dir).map_err(err)?;

    let mut files = Vec::new();
    let mut folders = Vec::new();
    let mut count = 0;
    for item in items {
        let safe_name = paths::safe_local_name(&item.name);
        let local = paths::unique_local_path(&dir, &safe_name);
        if item.is_dir {
            folders.push((item.path, local));
        } else {
            files.push((item.path, local, item.size));
        }
        count += 1;
    }
    if !files.is_empty() {
        state.manager.add_downloads(&connection, files);
    }
    if !folders.is_empty() {
        state.manager.add_folder_downloads(&connection, folders);
    }
    Ok(count)
}

#[tauri::command]
async fn upload_check(
    state: State<'_, AppState>,
    id: String,
    remote_dir: String,
    files: Vec<String>,
) -> Result<Vec<ConflictDto>, String> {
    let connection = connection_of(&state, &id)?;
    tauri::async_runtime::spawn_blocking(move || -> Result<Vec<ConflictDto>, String> {
        let mut backend = create_backend(&connection);
        backend.connect().map_err(err)?;
        let dir = if remote_dir.trim().is_empty() {
            backend.initial_path()
        } else {
            remote_dir
        };
        let mut conflicts = Vec::new();
        for local in files {
            let name = PathBuf::from(&local)
                .file_name()
                .map(|name| name.to_string_lossy().to_string())
                .unwrap_or_default();
            if name.is_empty() {
                continue;
            }
            if backend.stat(&join_path(&dir, &name)).map_err(err)?.is_some() {
                conflicts.push(ConflictDto {
                    suggestion: unique_remote_name(&mut backend, &dir, &name)?,
                    name,
                });
            }
        }
        backend.close();
        Ok(conflicts)
    })
    .await
    .map_err(err)?
}

fn unique_remote_name(
    backend: &mut Box<dyn StorageBackend>,
    dir: &str,
    name: &str,
) -> Result<String, String> {
    let path = PathBuf::from(name);
    let stem = path
        .file_stem()
        .map(|value| value.to_string_lossy().to_string())
        .unwrap_or_else(|| name.to_string());
    let ext = path
        .extension()
        .map(|value| format!(".{}", value.to_string_lossy()))
        .unwrap_or_default();
    for index in 1..1000 {
        let candidate = format!("{}({}){}", stem, index, ext);
        if backend
            .stat(&join_path(dir, &candidate))
            .map_err(err)?
            .is_none()
        {
            return Ok(candidate);
        }
    }
    Ok(name.to_string())
}

#[tauri::command]
fn upload_start(
    state: State<'_, AppState>,
    id: String,
    remote_dir: String,
    files: Vec<UploadFile>,
    folders: Vec<String>,
    mode: String,
) -> Result<usize, String> {
    let connection = connection_of(&state, &id)?;
    let mode = match mode.as_str() {
        "skip" => ConflictMode::Skip,
        "overwrite" => ConflictMode::Overwrite,
        _ => ConflictMode::Rename,
    };
    let mut count = 0;
    if !files.is_empty() {
        let items: Vec<(PathBuf, String, String)> = files
            .into_iter()
            .map(|file| (PathBuf::from(&file.local), remote_dir.clone(), file.name))
            .collect();
        count += items.len();
        state.manager.add_uploads(&connection, items);
    }
    if !folders.is_empty() {
        let items: Vec<(PathBuf, String)> = folders
            .into_iter()
            .map(|folder| (PathBuf::from(folder), remote_dir.clone()))
            .collect();
        count += items.len();
        state.manager.add_folder_uploads(&connection, items, mode);
    }
    Ok(count)
}

fn tasks_payload(manager: &TransferManager) -> TasksDto {
    // stats() 会刷新每个任务的实时速度，需在取任务列表之前调用
    let stats = manager.stats();
    TasksDto {
        tasks: manager.tasks().iter().map(TaskDto::from).collect(),
        stats: stats.into(),
    }
}

#[tauri::command]
fn tasks_list(state: State<'_, AppState>) -> TasksDto {
    tasks_payload(&state.manager)
}

#[tauri::command]
fn task_action(state: State<'_, AppState>, id: String, action: String) -> Result<(), String> {
    match action.as_str() {
        "pause" => state.manager.pause(&id),
        "resume" => state.manager.resume(&id),
        "cancel" => state.manager.cancel(&id),
        "retry" => {
            state.manager.resume(&id);
        }
        "remove" => state.manager.remove_many(vec![id]),
        "open" => {
            let task = state.manager.task(&id).ok_or("任务不存在")?;
            let path = if task.kind == fnos_pcer_lib::models::TaskKind::Upload {
                PathBuf::from(&task.local_path)
                    .parent()
                    .map(|parent| parent.to_path_buf())
                    .unwrap_or_default()
            } else {
                PathBuf::from(&task.local_path)
            };
            open_path(path.to_string_lossy().to_string())?;
        }
        other => return Err(format!("未知操作：{}", other)),
    }
    Ok(())
}

#[tauri::command]
fn tasks_global(state: State<'_, AppState>, action: String) -> Result<(), String> {
    match action.as_str() {
        "pause_all" => state.manager.pause_all(),
        "resume_all" => state.manager.resume_all(),
        "cancel_all" => state.manager.cancel_all(),
        "clear_finished" => {
            state.manager.clear_tasks(&[
                TaskState::Completed,
                TaskState::Failed,
                TaskState::Canceled,
            ]);
        }
        "clear_failed" => {
            state.manager.clear_tasks(&[TaskState::Failed]);
        }
        "clear_all" => state.manager.clear_all(),
        other => return Err(format!("未知操作：{}", other)),
    }
    Ok(())
}

// ---------------------------------------------------------------------------
// 设置
// ---------------------------------------------------------------------------

#[tauri::command]
fn settings_get(state: State<'_, AppState>) -> SettingsDto {
    settings_dto(&state.config.lock().unwrap())
}

#[tauri::command]
fn settings_set(state: State<'_, AppState>, config: AppConfig) -> Result<SettingsDto, String> {
    let sanitized = AppConfig {
        max_concurrent: config.max_concurrent.clamp(1, 16),
        segments_per_task: config.segments_per_task.clamp(1, 16),
        auto_resume: config.auto_resume,
        download_dir: config.download_dir.trim().to_string(),
        close_to_tray: config.close_to_tray,
        autostart: config.autostart,
        upload_conflict: match config.upload_conflict.as_str() {
            "skip" | "overwrite" | "rename" => config.upload_conflict,
            _ => "rename".to_string(),
        },
    };
    SettingsStore::new().save(&sanitized).map_err(err)?;
    *state.config.lock().unwrap() = sanitized.clone();
    apply_autostart(sanitized.autostart);
    Ok(settings_dto(&sanitized))
}

#[tauri::command]
fn pick_files() -> Vec<String> {
    rfd::FileDialog::new()
        .pick_files()
        .unwrap_or_default()
        .into_iter()
        .map(|path| path.to_string_lossy().to_string())
        .collect()
}

#[tauri::command]
fn pick_folder() -> Vec<String> {
    rfd::FileDialog::new()
        .pick_folders()
        .unwrap_or_default()
        .into_iter()
        .map(|path| path.to_string_lossy().to_string())
        .collect()
}

#[tauri::command]
fn pick_directory() -> Option<String> {
    rfd::FileDialog::new()
        .pick_folder()
        .map(|path| path.to_string_lossy().to_string())
}

#[tauri::command]
fn open_path(path: String) -> Result<(), String> {
    let target = PathBuf::from(&path);
    if !target.exists() {
        return Err("文件或目录不存在".to_string());
    }
    #[cfg(target_os = "macos")]
    let mut command = std::process::Command::new("open");
    #[cfg(target_os = "windows")]
    let mut command = std::process::Command::new("explorer");
    #[cfg(all(not(target_os = "macos"), not(target_os = "windows")))]
    let mut command = std::process::Command::new("xdg-open");
    command.arg(&path);
    command.spawn().map_err(err)?;
    Ok(())
}

#[tauri::command]
fn bootstrap(state: State<'_, AppState>) -> BootstrapDto {
    BootstrapDto {
        connections: state
            .connections
            .lock()
            .unwrap()
            .all()
            .iter()
            .map(ConnectionDto::from)
            .collect(),
        settings: settings_dto(&state.config.lock().unwrap()),
    }
}

// ---------------------------------------------------------------------------
// 自启
// ---------------------------------------------------------------------------

fn apply_autostart(enabled: bool) {
    #[cfg(target_os = "macos")]
    {
        let dir = dirs::home_dir()
            .unwrap_or_default()
            .join("Library/LaunchAgents");
        let plist = dir.join("com.fnospcer.app.plist");
        if !enabled {
            let _ = std::fs::remove_file(&plist);
            return;
        }
        let Ok(exe) = std::env::current_exe() else {
            return;
        };
        let _ = std::fs::create_dir_all(&dir);
        let content = format!(
            "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">\n<plist version=\"1.0\"><dict>\n<key>Label</key><string>com.fnospcer.app</string>\n<key>ProgramArguments</key><array><string>{}</string></array>\n<key>RunAtLoad</key><true/>\n</dict></plist>\n",
            exe.display()
        );
        let _ = std::fs::write(plist, content);
    }
    #[cfg(not(target_os = "macos"))]
    {
        let _ = enabled;
    }
}

// ---------------------------------------------------------------------------
// 事件桥
// ---------------------------------------------------------------------------

fn spawn_event_bridge(app: AppHandle, manager: Arc<TransferManager>, events: Receiver<ManagerEvent>) {
    std::thread::Builder::new()
        .name("fnos-events".into())
        .spawn(move || {
            let mut last_progress = Instant::now();
            let mut last_list: Option<Instant> = None;
            let mut list_dirty = false;
            let mut changed_ids: Vec<String> = Vec::new();
            let mut last_changed = Instant::now();
            loop {
                match events.recv_timeout(Duration::from_millis(100)) {
                    Ok(ManagerEvent::TaskListChanged) | Ok(ManagerEvent::TaskRemoved(_)) => {
                        list_dirty = true;
                    }
                    Ok(ManagerEvent::TaskChanged(id)) => {
                        if !changed_ids.contains(&id) {
                            changed_ids.push(id);
                        }
                    }
                    Ok(ManagerEvent::Notice(title, message)) => {
                        // 批量传输时逐条完成提示会刷屏，只保留错误/警告和少量任务时的提示
                        let important =
                            title != "info" || manager.task_count() < 100;
                        if important {
                            let _ = app.emit(
                                "toast",
                                serde_json::json!({ "title": title, "message": message }),
                            );
                        }
                    }
                    Ok(ManagerEvent::Repaint) => {}
                    Err(RecvTimeoutError::Timeout) => {}
                    Err(RecvTimeoutError::Disconnected) => break,
                }

                // 单个任务状态变化合并推送，避免小文件批量传输时事件洪峰
                if !changed_ids.is_empty()
                    && last_changed.elapsed() >= Duration::from_millis(200)
                {
                    let ids = std::mem::take(&mut changed_ids);
                    let updates: Vec<TaskDto> = ids
                        .iter()
                        .filter_map(|id| manager.task(id))
                        .map(|task| TaskDto::from(&task))
                        .collect();
                    if !updates.is_empty() {
                        let _ = app.emit("task-batch", updates);
                    }
                    last_changed = Instant::now();
                }

                // 全量任务列表很重（可能上万条），合并到最多 ~1.5 次/秒
                if list_dirty
                    && last_list.map(|at| at.elapsed() >= Duration::from_millis(600)).unwrap_or(true)
                {
                    let _ = app.emit("tasks", tasks_payload(&manager));
                    list_dirty = false;
                    last_list = Some(Instant::now());
                }

                // 传输中每 ~300ms 只推送运行中的任务进度，空闲时不产生事件
                if last_progress.elapsed() >= Duration::from_millis(300) {
                    let (running, _) = manager.progress_snapshot();
                    if !running.is_empty() {
                        let items: Vec<ProgressDto> = running
                            .iter()
                            .map(|task| ProgressDto {
                                id: task.id.clone(),
                                transferred: task.transferred,
                                progress: task.progress(),
                                speed: task.speed,
                                state: task.state.as_str().to_string(),
                            })
                            .collect();
                        let _ = app.emit("progress", items);
                    }
                    last_progress = Instant::now();
                }
            }
        })
        .ok();
}

fn show_main_window(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.unminimize();
        let _ = window.set_focus();
    }
}

fn setup_tray(app: &AppHandle) -> tauri::Result<()> {
    let show = MenuItem::with_id(app, "show", "显示主窗口", true, None::<&str>)?;
    let pause = MenuItem::with_id(app, "pause_all", "全部暂停", true, None::<&str>)?;
    let resume = MenuItem::with_id(app, "resume_all", "全部开始", true, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit", "退出飞牛云盘", true, None::<&str>)?;
    let menu = Menu::with_items(
        app,
        &[
            &show,
            &pause,
            &resume,
            &PredefinedMenuItem::separator(app)?,
            &quit,
        ],
    )?;
    let icon = tauri::image::Image::from_bytes(include_bytes!("../icons/128x128.png"))?;
    TrayIconBuilder::with_id("main")
        .icon(icon)
        .tooltip("飞牛云盘")
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(|app, event| match event.id.as_ref() {
            "show" => show_main_window(app),
            "pause_all" => {
                if let Some(state) = app.try_state::<AppState>() {
                    state.manager.pause_all();
                }
            }
            "resume_all" => {
                if let Some(state) = app.try_state::<AppState>() {
                    state.manager.resume_all();
                }
            }
            "quit" => {
                if let Some(state) = app.try_state::<AppState>() {
                    state.manager.shutdown();
                }
                app.exit(0);
            }
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                show_main_window(tray.app_handle());
            }
        })
        .build(app)?;
    Ok(())
}

fn main() {
    tauri::Builder::default()
        .setup(|app| {
            let config = Arc::new(Mutex::new(SettingsStore::new().load()));
            let connections = Arc::new(Mutex::new(ConnectionStore::new()));
            let store = Arc::new(TaskStore::open(None).expect("无法打开任务数据库"));
            let (tx, rx) = channel();
            let manager = TransferManager::new(
                connections.clone(),
                store,
                config.clone(),
                tx,
            );
            manager.start_persistence();
            manager.load_existing();

            app.manage(AppState {
                connections: connections.clone(),
                config,
                manager: manager.clone(),
            });

            spawn_event_bridge(app.handle().clone(), manager.clone(), rx);
            setup_tray(app.handle())?;

            Ok(())
        })
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                let close_to_tray = window
                    .app_handle()
                    .try_state::<AppState>()
                    .map(|state| state.config.lock().unwrap().close_to_tray)
                    .unwrap_or(false);
                if close_to_tray {
                    api.prevent_close();
                    let _ = window.hide();
                }
            }
        })
        .invoke_handler(tauri::generate_handler![
            bootstrap,
            connections_list,
            connection_save,
            connection_delete,
            connection_test,
            browse,
            mkdir,
            rename,
            delete_entries,
            move_entries,
            download,
            upload_check,
            upload_start,
            tasks_list,
            task_action,
            tasks_global,
            settings_get,
            settings_set,
            pick_files,
            pick_folder,
            pick_directory,
            open_path,
            classify_paths,
        ])
        .build(tauri::generate_context!())
        .expect("启动飞牛云盘失败")
        .run(|app, event| {
            if let tauri::RunEvent::ExitRequested { .. } = event {
                if let Some(state) = app.try_state::<AppState>() {
                    state.manager.shutdown();
                }
            }
        });
}

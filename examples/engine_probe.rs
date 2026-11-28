//! 传输引擎端到端探针：下载 / 上传 / 任务状态与持久化。

use std::path::PathBuf;
use std::sync::mpsc::channel;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use fnos_pcer_lib::backends::create_backend;
use fnos_pcer_lib::config::{AppConfig, ConnectionStore};
use fnos_pcer_lib::db::TaskStore;
use fnos_pcer_lib::models::{Connection, Protocol, TaskState};
use fnos_pcer_lib::transfer::TransferManager;

fn main() {
    std::env::set_var("FNOS_DATA_DIR", "/tmp/fnos_engine_probe_data");
    let data_dir = PathBuf::from("/tmp/fnos_engine_probe_data");
    let download_dir = PathBuf::from("/tmp/fnos_engine_download");
    let _ = std::fs::create_dir_all(&data_dir);
    let _ = std::fs::create_dir_all(&download_dir);

    let port: u16 = std::env::var("PROBE_PORT")
        .ok()
        .and_then(|value| value.parse().ok())
        .unwrap_or(18084);
    let connection = Connection {
        id: "probe".into(),
        name: "probe".into(),
        protocol: Protocol::Webdav,
        host: "127.0.0.1".into(),
        port,
        username: "fnos".into(),
        password: "test123".into(),
        root: "/".into(),
        secure: false,
        extra: Default::default(),
    };

    let mut store = ConnectionStore::new();
    store.upsert(connection.clone());
    let connections = Arc::new(Mutex::new(store));
    let config = Arc::new(Mutex::new(AppConfig {
        max_concurrent: 4,
        segments_per_task: 4,
        auto_resume: true,
        download_dir: download_dir.display().to_string(),
        close_to_tray: true,
        autostart: false,
        upload_conflict: "rename".to_string(),
    }));
    let store = Arc::new(TaskStore::open(Some(data_dir.join("tasks.db"))).expect("open db"));
    let (tx, _rx) = channel();
    let manager = TransferManager::new(connections, store, config, tx);
    manager.load_existing();
    manager.start_persistence();

    // --- 下载 ---
    let local = download_dir.join("电影.mkv");
    manager.add_downloads(
        &connection,
        vec![("/电影.mkv".to_string(), local.clone(), 8 * 1024 * 1024)],
    );
    wait_until(&manager, 60, |tasks| {
        tasks
            .iter()
            .all(|task| task.state == TaskState::Completed)
            && tasks.len() == 1
    });
    let size = std::fs::metadata(&local).map(|meta| meta.len()).unwrap_or(0);
    assert_eq!(size, 8 * 1024 * 1024, "下载文件大小不一致");
    println!("download ok: {} bytes", size);

    // --- 上传 ---
    let local_upload = data_dir.join("probe_upload.bin");
    std::fs::write(&local_upload, vec![9u8; 2 * 1024 * 1024]).expect("write");
    manager.add_uploads(
        &connection,
        vec![(local_upload.clone(), "/".to_string(), "probe_upload.bin".to_string())],
    );
    wait_until(&manager, 60, |tasks| {
        tasks.len() == 2 && tasks.iter().all(|task| task.state == TaskState::Completed)
    });
    let mut backend = create_backend(&connection);
    backend.connect().expect("connect");
    let remote = backend.stat("/probe_upload.bin").expect("stat").expect("exists");
    assert_eq!(remote.size, 2 * 1024 * 1024, "上传大小不一致");
    backend.delete("/probe_upload.bin", false).expect("cleanup");
    backend.close();
    println!("upload ok: {} bytes", remote.size);

    // --- 文件夹按需展开：下载 ---
    let folder_local = download_dir.join("照片");
    manager.add_folder_downloads(
        &connection,
        vec![("/照片".to_string(), folder_local.clone())],
    );
    wait_until(&manager, 60, |tasks| {
        tasks.len() == 4 && tasks.iter().all(|task| task.state == TaskState::Completed)
    });
    assert!(folder_local.join("IMG_0001.jpg").is_file(), "顶层文件未下载");
    assert!(
        folder_local.join("子相册").join("IMG_0002.jpg").is_file(),
        "子目录文件未下载"
    );
    println!("folder download (lazy expand) ok");

    // --- 文件夹按需展开：上传 ---
    let upload_root = data_dir.join("上传相册");
    std::fs::create_dir_all(upload_root.join("子目录")).expect("mkdir");
    std::fs::write(upload_root.join("a.txt"), b"a").expect("write");
    std::fs::write(upload_root.join("子目录").join("b.txt"), b"b").expect("write");
    manager.add_folder_uploads(
        &connection,
        vec![(upload_root.clone(), "/".to_string())],
        fnos_pcer_lib::transfer::ConflictMode::Rename,
    );
    wait_until(&manager, 60, |tasks| {
        tasks.len() >= 6 && tasks.iter().all(|task| task.state == TaskState::Completed)
    });
    let mut backend = create_backend(&connection);
    backend.connect().expect("connect");
    assert!(
        backend.exists("/上传相册/a.txt"),
        "顶层文件未上传"
    );
    assert!(
        backend.exists("/上传相册/子目录/b.txt"),
        "子目录文件未上传"
    );
    backend.delete("/上传相册", true).expect("cleanup");
    backend.close();
    println!("folder upload (lazy expand) ok");

    // --- 重启后任务仍可读 ---
    manager.shutdown();
    let store = Arc::new(TaskStore::open(Some(data_dir.join("tasks.db"))).expect("reopen"));
    let reloaded = store.load_all();
    println!("reload tasks: {}", reloaded.len());
    assert!(reloaded.len() >= 2, "任务未持久化");

    println!("ALL ENGINE CHECKS PASSED");
}

fn wait_until(
    manager: &Arc<TransferManager>,
    timeout_secs: u64,
    predicate: impl Fn(&[fnos_pcer_lib::models::TransferTask]) -> bool,
) {
    let deadline = Instant::now() + Duration::from_secs(timeout_secs);
    loop {
        let tasks = manager.tasks();
        if predicate(&tasks) {
            return;
        }
        if Instant::now() > deadline {
            for task in &tasks {
                println!(
                    "  未完成: {} {:?} {}",
                    task.name(),
                    task.state,
                    task.error
                );
            }
            panic!("任务超时未完成");
        }
        std::thread::sleep(Duration::from_millis(200));
    }
}

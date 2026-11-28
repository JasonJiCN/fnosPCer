//! 后端端到端探针：对本地 wsgidav 服务器验证浏览 / 下载 / 上传 / 重命名 / 删除。

use fnos_pcer_lib::backends::{create_backend, BackendError};
use fnos_pcer_lib::models::{Connection, Protocol};

fn main() {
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
    let mut backend = create_backend(&connection);
    backend.connect().expect("connect");
    println!("initial path: {}", backend.initial_path());

    let entries = backend.list_dir("/").expect("list");
    for entry in &entries {
        println!(
            "  {} dir={} size={}",
            entry.name, entry.is_dir, entry.size
        );
    }
    assert!(
        entries.iter().any(|entry| entry.is_dir && entry.name == "照片"),
        "目录未被识别"
    );
    assert!(
        entries.iter().any(|entry| !entry.is_dir && entry.name == "报告.pdf"),
        "文件缺失"
    );

    // 下载
    let size = backend.size("/报告.pdf").expect("size");
    let mut buffer = Vec::new();
    backend
        .read_range("/报告.pdf", 0, size, &mut |data| {
            buffer.extend_from_slice(data);
            Ok(())
        })
        .expect("read_range");
    assert_eq!(buffer.len() as u64, size, "下载长度不一致");
    println!("download ok: {} bytes", buffer.len());

    // 上传（分片）
    let local = std::env::temp_dir().join("fnos_probe_upload.bin");
    std::fs::write(&local, vec![7u8; 3 * 1024 * 1024]).expect("write local");
    backend.mkdirs("/probe_dir").expect("mkdirs");
    let mut handle = backend
        .open_upload("/probe_dir/upload.bin.fnpart", "/probe_dir/upload.bin", 3 * 1024 * 1024)
        .expect("open_upload");
    let data = std::fs::read(&local).expect("read");
    match handle.write(&data) {
        Ok(()) => {
            handle.sync().expect("sync");
            handle.commit().expect("commit");
        }
        Err(BackendError::ResumeUnsupported(_)) => {
            // 与引擎一致：服务器不支持分片时降级为整文件流式上传
            handle.close();
            let _ = backend.delete("/probe_dir/upload.bin.fnpart", false);
            let cancel = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
            backend
                .upload_stream(&local, "/probe_dir/upload.bin.fnpart", data.len() as u64, &mut |_| {}, &cancel)
                .expect("stream upload");
            backend
                .move_path("/probe_dir/upload.bin.fnpart", "/probe_dir/upload.bin")
                .expect("move");
        }
        Err(exc) => panic!("write failed: {}", exc),
    }
    let uploaded = backend.stat("/probe_dir/upload.bin").expect("stat");
    assert_eq!(uploaded.map(|entry| entry.size), Some(3 * 1024 * 1024));
    println!("upload ok");

    backend
        .move_path("/probe_dir/upload.bin", "/probe_dir/renamed.bin")
        .expect("rename");
    assert!(backend.exists("/probe_dir/renamed.bin"));
    println!("rename ok");

    backend.delete("/probe_dir", true).expect("delete");
    assert!(!backend.exists("/probe_dir"));
    println!("delete ok");

    // 流式上传 + 空目录
    backend.mkdirs("/probe_empty").expect("mkdirs2");
    assert!(backend.list_dir("/probe_empty").expect("list2").is_empty());
    backend.delete("/probe_empty", true).expect("delete2");

    backend.close();
    println!("ALL BACKEND CHECKS PASSED");
}

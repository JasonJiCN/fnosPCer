//! 应用目录与默认路径。

use std::path::{Path, PathBuf};

pub const APP_DIR_NAME: &str = "fnosPCer";

pub fn app_data_dir() -> PathBuf {
    // 便于测试与多实例：FNOS_DATA_DIR 可覆盖默认数据目录
    if let Ok(custom) = std::env::var("FNOS_DATA_DIR") {
        if !custom.trim().is_empty() {
            let path = PathBuf::from(custom);
            let _ = std::fs::create_dir_all(&path);
            return path;
        }
    }
    let base = dirs::data_dir().unwrap_or_else(|| {
        dirs::home_dir().unwrap_or_else(|| PathBuf::from("."))
    });
    let path = base.join(APP_DIR_NAME);
    let _ = std::fs::create_dir_all(&path);
    path
}

pub fn config_path() -> PathBuf {
    app_data_dir().join("connections.json")
}

pub fn settings_path() -> PathBuf {
    app_data_dir().join("settings.json")
}

pub fn db_path() -> PathBuf {
    app_data_dir().join("tasks.db")
}

pub fn secret_key_path() -> PathBuf {
    app_data_dir().join("secret.key")
}

pub fn default_download_dir() -> PathBuf {
    let downloads = dirs::download_dir()
        .or_else(|| dirs::home_dir().map(|home| home.join("Downloads")))
        .unwrap_or_else(|| PathBuf::from("."));
    downloads.join("飞牛云盘")
}

pub fn ensure_dir(path: &Path) -> std::io::Result<()> {
    std::fs::create_dir_all(path)
}

/// 避免同名文件相互覆盖，生成 name(1).ext 形式的路径。
pub fn unique_local_path(directory: &Path, name: &str) -> PathBuf {
    let target = directory.join(name);
    if !target.exists() {
        return target;
    }
    let path = Path::new(name);
    let stem = path
        .file_stem()
        .map(|s| s.to_string_lossy().to_string())
        .unwrap_or_else(|| "未命名".to_string());
    let ext = path
        .extension()
        .map(|s| format!(".{}", s.to_string_lossy()))
        .unwrap_or_default();
    for index in 1..10000 {
        let candidate = directory.join(format!("{}({}){}", stem, index, ext));
        if !candidate.exists() {
            return candidate;
        }
    }
    target
}

const ILLEGAL: [char; 10] = ['\\', '/', ':', '*', '?', '"', '<', '>', '|', '\n'];

/// 去掉本地文件系统不允许的字符。
pub fn safe_local_name(name: &str) -> String {
    let mut cleaned: String = name
        .chars()
        .map(|c| {
            if ILLEGAL.contains(&c) || c == '\r' || c == '\t' {
                '_'
            } else {
                c
            }
        })
        .collect();
    cleaned = cleaned.trim().trim_matches('.').to_string();
    if cleaned.is_empty() {
        "未命名".to_string()
    } else {
        cleaned
    }
}

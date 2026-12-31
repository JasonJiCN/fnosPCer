//! 存储后端抽象层：WebDAV 与 SFTP 共用同一套接口。
//!
//! 所有后端都是阻塞式实现，调用方（传输引擎/浏览加载）必须放在后台线程里，
//! 界面线程永远不做网络 I/O——这是新架构不再「假死」的根本保证。

use std::path::Path;
use std::sync::atomic::AtomicBool;
use std::sync::Arc;

use crate::models::{Connection, RemoteEntry};

#[derive(Debug, Clone)]
pub enum BackendError {
    Storage(String),
    Auth(String),
    ResumeUnsupported(String),
    Aborted,
}

impl std::fmt::Display for BackendError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            BackendError::Storage(message) => write!(f, "{}", message),
            BackendError::Auth(message) => write!(f, "{}", message),
            BackendError::ResumeUnsupported(message) => write!(f, "{}", message),
            BackendError::Aborted => write!(f, "任务已取消"),
        }
    }
}

impl std::error::Error for BackendError {}

pub type Result<T> = std::result::Result<T, BackendError>;

pub trait UploadHandle {
    fn offset(&self) -> u64;
    fn write(&mut self, data: &[u8]) -> Result<()>;
    fn sync(&mut self) -> Result<()>;
    fn commit(&mut self) -> Result<()>;
    fn close(&mut self);
}

pub trait StorageBackend: Send {
    fn initial_path(&self) -> String;
    fn connect(&mut self) -> Result<()>;
    fn close(&mut self);

    fn list_dir(&mut self, path: &str) -> Result<Vec<RemoteEntry>>;
    fn stat(&mut self, path: &str) -> Result<Option<RemoteEntry>>;

    fn size(&mut self, path: &str) -> Result<u64> {
        match self.stat(path)? {
            Some(entry) if !entry.is_dir => Ok(entry.size),
            Some(_) => Err(BackendError::Storage("目标是文件夹，无法作为文件传输".into())),
            None => Err(BackendError::Storage("远程文件不存在".into())),
        }
    }

    fn probe_range(&mut self, _path: &str) -> bool {
        true
    }

    /// 读取 [start, end) 区间并交给回调写入本地文件。
    fn read_range(
        &mut self,
        path: &str,
        start: u64,
        end: u64,
        sink: &mut dyn FnMut(&[u8]) -> Result<()>,
    ) -> Result<()>;

    fn open_upload(&mut self, tmp_path: &str, final_path: &str, total: u64) -> Result<Box<dyn UploadHandle>>;

    /// 探测服务器是否支持文件内断点续传（按 Content-Range 逐段追加写入）。
    /// 默认不支持；SFTP 天然支持，无需探测。
    fn probe_partial_upload(&mut self, _dir: &str) -> bool {
        false
    }

    fn upload_stream(
        &mut self,
        local: &Path,
        tmp_path: &str,
        total: u64,
        progress: Arc<dyn Fn(u64) + Send + Sync>,
        cancelled: &Arc<AtomicBool>,
    ) -> Result<()>;

    fn mkdirs(&mut self, path: &str) -> Result<()>;
    fn move_path(&mut self, src: &str, dst: &str) -> Result<()>;
    fn delete(&mut self, path: &str, recursive: bool) -> Result<()>;

    fn exists(&mut self, path: &str) -> bool {
        matches!(self.stat(path), Ok(Some(_)))
    }
}

pub fn normalize_path(path: &str) -> String {
    let trimmed = path.replace('\\', "/");
    let mut parts: Vec<&str> = Vec::new();
    for part in trimmed.split('/') {
        match part {
            "" | "." => {}
            ".." => {
                parts.pop();
            }
            other => parts.push(other),
        }
    }
    format!("/{}", parts.join("/"))
}

pub fn join_path(parent: &str, name: &str) -> String {
    normalize_path(&format!("{}/{}", parent.trim_end_matches('/'), name))
}

pub fn parent_path(path: &str) -> String {
    let normalized = normalize_path(path);
    match normalized.rsplit_once('/') {
        Some(("", _)) | None => "/".to_string(),
        Some((parent, _)) => {
            if parent.is_empty() {
                "/".to_string()
            } else {
                parent.to_string()
            }
        }
    }
}

pub fn create_backend(connection: &Connection) -> Box<dyn StorageBackend> {
    match connection.protocol {
        crate::models::Protocol::Webdav => Box::new(super::webdav::WebDavBackend::new(connection.clone())),
        crate::models::Protocol::Sftp => Box::new(super::sftp::SftpBackend::new(connection.clone())),
        crate::models::Protocol::Ftp | crate::models::Protocol::Ftps => {
            Box::new(super::ftp::FtpBackend::new(connection.clone()))
        }
    }
}

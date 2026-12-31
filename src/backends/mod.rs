//! 存储后端。

pub mod base;
pub mod ftp;
pub mod sftp;
pub mod webdav;

pub use base::{create_backend, normalize_path, parent_path, BackendError, StorageBackend};

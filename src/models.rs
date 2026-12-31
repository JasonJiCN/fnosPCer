//! 数据模型（与 Python 版保持一致，便于复用已有的配置文件与任务库）。

use serde::{Deserialize, Serialize};
use std::time::{SystemTime, UNIX_EPOCH};
use uuid::Uuid;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Protocol {
    Webdav,
    Sftp,
    Ftp,
    Ftps,
}

impl Default for Protocol {
    fn default() -> Self {
        Protocol::Webdav
    }
}

impl Protocol {
    pub fn label(&self) -> &'static str {
        match self {
            Protocol::Webdav => "WebDAV",
            Protocol::Sftp => "SFTP",
            Protocol::Ftp => "FTP",
            Protocol::Ftps => "FTPS",
        }
    }

    pub fn default_port(&self) -> u16 {
        match self {
            Protocol::Webdav => 5005,
            Protocol::Sftp => 22,
            Protocol::Ftp | Protocol::Ftps => 21,
        }
    }

    pub fn as_str(&self) -> &'static str {
        match self {
            Protocol::Webdav => "webdav",
            Protocol::Sftp => "sftp",
            Protocol::Ftp => "ftp",
            Protocol::Ftps => "ftps",
        }
    }
}

fn default_root() -> String {
    "/".to_string()
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Connection {
    #[serde(default = "new_id")]
    pub id: String,
    #[serde(default)]
    pub name: String,
    #[serde(default = "default_protocol")]
    pub protocol: Protocol,
    #[serde(default)]
    pub host: String,
    #[serde(default = "default_port")]
    pub port: u16,
    #[serde(default)]
    pub username: String,
    #[serde(default)]
    pub password: String,
    #[serde(default = "default_root")]
    pub root: String,
    #[serde(default)]
    pub secure: bool,
    #[serde(default)]
    pub extra: serde_json::Map<String, serde_json::Value>,
}

fn new_id() -> String {
    Uuid::new_v4().simple().to_string()[..12].to_string()
}

fn default_protocol() -> Protocol {
    Protocol::Webdav
}

fn default_port() -> u16 {
    5005
}

impl Default for Connection {
    fn default() -> Self {
        Self {
            id: new_id(),
            name: String::new(),
            protocol: Protocol::Webdav,
            host: String::new(),
            port: Protocol::Webdav.default_port(),
            username: String::new(),
            password: String::new(),
            root: "/".to_string(),
            secure: false,
            extra: Default::default(),
        }
    }
}

impl Connection {
    pub fn base_url(&self) -> String {
        match self.protocol {
            Protocol::Ftp | Protocol::Ftps => format!("ftp://{}:{}", self.host, self.port),
            _ => {
                let scheme = if self.secure { "https" } else { "http" };
                format!("{}://{}:{}", scheme, self.host, self.port)
            }
        }
    }

    pub fn describe(&self) -> String {
        format!("{} · {}:{}", self.protocol.label(), self.host, self.port)
    }

    pub fn display_name(&self) -> &str {
        if self.name.is_empty() {
            &self.host
        } else {
            &self.name
        }
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct RemoteEntry {
    pub name: String,
    pub path: String,
    pub is_dir: bool,
    pub size: u64,
    pub mtime: f64,
}

impl RemoteEntry {
    pub fn kind_label(&self) -> String {
        if self.is_dir {
            return "文件夹".to_string();
        }
        match self.name.rsplit_once('.') {
            Some((_, ext)) if !ext.is_empty() => format!("{} 文件", ext.to_uppercase()),
            _ => "文件".to_string(),
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum TaskKind {
    Download,
    Upload,
}

impl TaskKind {
    pub fn label(&self) -> &'static str {
        match self {
            TaskKind::Download => "下载",
            TaskKind::Upload => "上传",
        }
    }

    pub fn as_str(&self) -> &'static str {
        match self {
            TaskKind::Download => "download",
            TaskKind::Upload => "upload",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum TaskState {
    Queued,
    Running,
    Paused,
    Completed,
    Failed,
    Canceled,
}

impl TaskState {
    pub fn label(&self) -> &'static str {
        match self {
            TaskState::Queued => "等待中",
            TaskState::Running => "传输中",
            TaskState::Paused => "已暂停",
            TaskState::Completed => "已完成",
            TaskState::Failed => "失败",
            TaskState::Canceled => "已取消",
        }
    }

    pub fn as_str(&self) -> &'static str {
        match self {
            TaskState::Queued => "queued",
            TaskState::Running => "running",
            TaskState::Paused => "paused",
            TaskState::Completed => "completed",
            TaskState::Failed => "failed",
            TaskState::Canceled => "canceled",
        }
    }

    pub fn finished(&self) -> bool {
        matches!(
            self,
            TaskState::Completed | TaskState::Failed | TaskState::Canceled
        )
    }

    pub fn active(&self) -> bool {
        matches!(
            self,
            TaskState::Running | TaskState::Queued | TaskState::Paused
        )
    }
}

pub fn now_secs() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

#[derive(Clone, Debug)]
pub struct TransferTask {
    pub id: String,
    pub kind: TaskKind,
    pub connection_id: String,
    pub connection_name: String,
    pub remote_path: String,
    pub local_path: String,
    pub size: u64,
    pub transferred: u64,
    pub state: TaskState,
    pub error: String,
    pub resumable: bool,
    pub segments: Vec<Segment>,
    pub created_at: f64,
    pub updated_at: f64,
    /// 运行期字段，不持久化
    pub speed: f64,
}

#[derive(Clone, Copy, Debug, Default, Serialize, Deserialize)]
pub struct Segment {
    pub start: u64,
    pub end: u64,
    pub pos: u64,
}

impl TransferTask {
    pub fn new(
        kind: TaskKind,
        connection: &Connection,
        remote_path: String,
        local_path: String,
        size: u64,
    ) -> Self {
        let now = now_secs();
        Self {
            id: Uuid::new_v4().simple().to_string(),
            kind,
            connection_id: connection.id.clone(),
            connection_name: connection.display_name().to_string(),
            remote_path,
            local_path,
            size,
            transferred: 0,
            state: TaskState::Queued,
            error: String::new(),
            resumable: true,
            segments: Vec::new(),
            created_at: now,
            updated_at: now,
            speed: 0.0,
        }
    }

    pub fn name(&self) -> String {
        self.remote_path
            .trim_end_matches('/')
            .rsplit('/')
            .next()
            .unwrap_or(&self.remote_path)
            .to_string()
    }

    pub fn progress(&self) -> f64 {
        if self.size == 0 {
            if self.state == TaskState::Completed {
                1.0
            } else {
                0.0
            }
        } else {
            (self.transferred as f64 / self.size as f64).min(1.0)
        }
    }
}

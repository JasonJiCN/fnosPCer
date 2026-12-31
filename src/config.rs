//! 连接配置与应用设置的持久化（JSON 格式与 Python 版一致）。

use serde::{Deserialize, Serialize};
use std::path::PathBuf;

use crate::crypto;
use crate::models::Connection;
use crate::paths;

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct AppConfig {
    #[serde(default = "default_max_concurrent")]
    pub max_concurrent: usize,
    #[serde(default = "default_segments")]
    pub segments_per_task: usize,
    #[serde(default = "default_true")]
    pub auto_resume: bool,
    #[serde(default)]
    pub download_dir: String,
    #[serde(default = "default_true")]
    pub close_to_tray: bool,
    #[serde(default)]
    pub autostart: bool,
    /// 文件夹上传时的同名文件处理：skip / overwrite / rename
    #[serde(default = "default_conflict")]
    pub upload_conflict: String,
}

fn default_conflict() -> String {
    "rename".to_string()
}

fn default_max_concurrent() -> usize {
    3
}
fn default_segments() -> usize {
    4
}
fn default_true() -> bool {
    true
}

impl Default for AppConfig {
    fn default() -> Self {
        Self {
            max_concurrent: default_max_concurrent(),
            segments_per_task: default_segments(),
            auto_resume: true,
            download_dir: String::new(),
            close_to_tray: true,
            autostart: false,
            upload_conflict: default_conflict(),
        }
    }
}

impl AppConfig {
    pub fn effective_download_dir(&self) -> PathBuf {
        if self.download_dir.is_empty() {
            paths::default_download_dir()
        } else {
            PathBuf::from(&self.download_dir)
        }
    }
}

pub struct SettingsStore {
    pub path: PathBuf,
}

impl SettingsStore {
    pub fn new() -> Self {
        Self {
            path: paths::settings_path(),
        }
    }

    pub fn load(&self) -> AppConfig {
        std::fs::read_to_string(&self.path)
            .ok()
            .and_then(|text| serde_json::from_str(&text).ok())
            .unwrap_or_default()
    }

    pub fn save(&self, config: &AppConfig) -> std::io::Result<()> {
        if let Some(parent) = self.path.parent() {
            let _ = std::fs::create_dir_all(parent);
        }
        let text = serde_json::to_string_pretty(config).unwrap_or_else(|_| "{}".to_string());
        std::fs::write(&self.path, text)
    }
}

pub struct ConnectionStore {
    pub path: PathBuf,
    items: Vec<Connection>,
}

#[derive(Deserialize)]
struct ConnectionsFile {
    #[serde(default)]
    connections: Vec<Connection>,
}

#[derive(Serialize)]
struct ConnectionsOut {
    connections: Vec<serde_json::Value>,
}

impl ConnectionStore {
    pub fn new() -> Self {
        let mut store = Self {
            path: paths::config_path(),
            items: Vec::new(),
        };
        store.load();
        store
    }

    /// 仅测试使用：不读取用户目录，避免测试之间互相干扰。
    #[cfg(test)]
    pub fn for_test(path: PathBuf) -> Self {
        Self {
            path,
            items: Vec::new(),
        }
    }

    pub fn load(&mut self) {
        self.items.clear();
        let Ok(text) = std::fs::read_to_string(&self.path) else {
            return;
        };
        let Ok(mut data) = serde_json::from_str::<ConnectionsFile>(&text) else {
            return;
        };
        for connection in data.connections.iter_mut() {
            connection.password = crypto::decrypt(&connection.password);
        }
        self.items = data.connections;
    }

    pub fn save(&self) -> std::io::Result<()> {
        if let Some(parent) = self.path.parent() {
            let _ = std::fs::create_dir_all(parent);
        }
        let connections: Vec<serde_json::Value> = self
            .items
            .iter()
            .map(|item| {
                let mut value = serde_json::to_value(item).unwrap_or(serde_json::Value::Null);
                if let serde_json::Value::Object(map) = &mut value {
                    map.insert(
                        "password".to_string(),
                        serde_json::Value::String(crypto::encrypt(&item.password)),
                    );
                }
                value
            })
            .collect();
        let text = serde_json::to_string_pretty(&ConnectionsOut { connections })
            .unwrap_or_else(|_| "{\"connections\":[]}".to_string());
        let tmp = self.path.with_extension("json.tmp");
        std::fs::write(&tmp, text)?;
        std::fs::rename(&tmp, &self.path)
    }

    pub fn all(&self) -> Vec<Connection> {
        self.items.clone()
    }

    pub fn get(&self, id: &str) -> Option<Connection> {
        self.items.iter().find(|item| item.id == id).cloned()
    }

    pub fn upsert(&mut self, connection: Connection) {
        match self.items.iter_mut().find(|item| item.id == connection.id) {
            Some(slot) => *slot = connection,
            None => self.items.push(connection),
        }
        let _ = self.save();
    }

    pub fn remove(&mut self, id: &str) {
        self.items.retain(|item| item.id != id);
        let _ = self.save();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::models::Protocol;

    #[test]
    fn connection_password_roundtrip() {
        let dir = std::env::temp_dir().join(format!("fnos-cfg-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        std::env::set_var("FNOS_DATA_DIR", &dir);

        let mut store = ConnectionStore::new();
        let connection = Connection {
            id: "test".into(),
            name: "测试".into(),
            protocol: Protocol::Webdav,
            host: "127.0.0.1".into(),
            port: 5005,
            username: "fnos".into(),
            password: "p@ss中文-123".into(),
            root: "/".into(),
            secure: true,
            extra: Default::default(),
        };
        store.upsert(connection.clone());

        let text = std::fs::read_to_string(dir.join("connections.json")).unwrap();
        assert!(!text.contains("p@ss"), "密码不应以明文保存：{}", text);

        let mut reloaded = ConnectionStore::new();
        reloaded.load();
        let loaded = reloaded.get("test").expect("重新加载连接失败");
        assert_eq!(loaded.password, "p@ss中文-123");
        assert_eq!(loaded.host, "127.0.0.1");

        std::env::remove_var("FNOS_DATA_DIR");
        let _ = std::fs::remove_dir_all(&dir);
    }
}

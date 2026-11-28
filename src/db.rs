//! 传输任务的 SQLite 持久化（表结构与 Python 版完全一致）。

use rusqlite::{params, Connection as SqlConnection};
use std::path::PathBuf;
use std::sync::Mutex;

use crate::models::{now_secs, Segment, TaskKind, TaskState, TransferTask};
use crate::paths;

const SCHEMA: &str = r#"
CREATE TABLE IF NOT EXISTS tasks (
    id              TEXT PRIMARY KEY,
    kind            TEXT NOT NULL,
    connection_id   TEXT NOT NULL,
    connection_name TEXT NOT NULL,
    remote_path     TEXT NOT NULL,
    local_path      TEXT NOT NULL,
    size            INTEGER NOT NULL DEFAULT 0,
    transferred     INTEGER NOT NULL DEFAULT 0,
    state           TEXT NOT NULL,
    error           TEXT NOT NULL DEFAULT '',
    resumable       INTEGER NOT NULL DEFAULT 1,
    segments        TEXT NOT NULL DEFAULT '[]',
    created_at      REAL NOT NULL DEFAULT 0,
    updated_at      REAL NOT NULL DEFAULT 0
);
"#;

pub struct TaskStore {
    conn: Mutex<SqlConnection>,
}

impl TaskStore {
    pub fn open(path: Option<PathBuf>) -> anyhow::Result<Self> {
        let path = path.unwrap_or_else(paths::db_path);
        if let Some(parent) = path.parent() {
            let _ = std::fs::create_dir_all(parent);
        }
        let conn = SqlConnection::open(path)?;
        conn.pragma_update(None, "journal_mode", "WAL")?;
        conn.execute_batch(SCHEMA)?;
        Ok(Self {
            conn: Mutex::new(conn),
        })
    }

    pub fn load_all(&self) -> Vec<TransferTask> {
        let conn = self.conn.lock().unwrap();
        let mut statement = match conn.prepare("SELECT * FROM tasks ORDER BY created_at ASC") {
            Ok(statement) => statement,
            Err(_) => return Vec::new(),
        };
        let rows = statement.query_map([], |row| {
            let segments: String = row.get("segments")?;
            let kind: String = row.get("kind")?;
            let state: String = row.get("state")?;
            Ok(TransferTask {
                id: row.get("id")?,
                kind: if kind == "upload" {
                    TaskKind::Upload
                } else {
                    TaskKind::Download
                },
                connection_id: row.get("connection_id")?,
                connection_name: row.get("connection_name")?,
                remote_path: row.get("remote_path")?,
                local_path: row.get("local_path")?,
                size: row.get::<_, i64>("size")? as u64,
                transferred: row.get::<_, i64>("transferred")? as u64,
                state: parse_state(&state),
                error: row.get("error")?,
                resumable: row.get::<_, i64>("resumable")? != 0,
                segments: parse_segments(&segments),
                created_at: row.get("created_at")?,
                updated_at: row.get("updated_at")?,
                speed: 0.0,
            })
        });
        match rows {
            Ok(rows) => rows.filter_map(|row| row.ok()).collect(),
            Err(_) => Vec::new(),
        }
    }

    pub fn upsert_many(&self, tasks: &[TransferTask]) {
        if tasks.is_empty() {
            return;
        }
        let mut conn = self.conn.lock().unwrap();
        let Ok(tx) = conn.transaction() else {
            return;
        };
        for task in tasks {
            let segments = serialize_segments(&task.segments);
            let _ = tx.execute(
                "INSERT INTO tasks (id, kind, connection_id, connection_name, remote_path, local_path,
                    size, transferred, state, error, resumable, segments, created_at, updated_at)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13, ?14)
                 ON CONFLICT(id) DO UPDATE SET
                    kind=excluded.kind, connection_id=excluded.connection_id,
                    connection_name=excluded.connection_name, remote_path=excluded.remote_path,
                    local_path=excluded.local_path, size=excluded.size,
                    transferred=excluded.transferred, state=excluded.state,
                    error=excluded.error, resumable=excluded.resumable,
                    segments=excluded.segments, updated_at=excluded.updated_at",
                params![
                    task.id,
                    task.kind.as_str(),
                    task.connection_id,
                    task.connection_name,
                    task.remote_path,
                    task.local_path,
                    task.size as i64,
                    task.transferred as i64,
                    task.state.as_str(),
                    task.error,
                    if task.resumable { 1 } else { 0 },
                    segments,
                    task.created_at,
                    now_secs(),
                ],
            );
        }
        let _ = tx.commit();
    }

    pub fn update_task(&self, task: &TransferTask) {
        let conn = self.conn.lock().unwrap();
        let _ = conn.execute(
            "UPDATE tasks SET transferred=?1, size=?2, state=?3, error=?4,
                resumable=?5, segments=?6, updated_at=?7 WHERE id=?8",
            params![
                task.transferred as i64,
                task.size as i64,
                task.state.as_str(),
                task.error,
                if task.resumable { 1 } else { 0 },
                serialize_segments(&task.segments),
                now_secs(),
                task.id,
            ],
        );
    }

    pub fn delete_many(&self, ids: &[String]) {
        if ids.is_empty() {
            return;
        }
        let mut conn = self.conn.lock().unwrap();
        let Ok(tx) = conn.transaction() else {
            return;
        };
        for id in ids {
            let _ = tx.execute("DELETE FROM tasks WHERE id=?1", params![id]);
        }
        let _ = tx.commit();
    }
}

fn parse_state(raw: &str) -> TaskState {
    match raw {
        "queued" => TaskState::Queued,
        "running" => TaskState::Running,
        "paused" => TaskState::Paused,
        "completed" => TaskState::Completed,
        "failed" => TaskState::Failed,
        _ => TaskState::Canceled,
    }
}

fn parse_segments(raw: &str) -> Vec<Segment> {
    serde_json::from_str(raw).unwrap_or_default()
}

fn serialize_segments(segments: &[Segment]) -> String {
    serde_json::to_string(segments).unwrap_or_else(|_| "[]".to_string())
}

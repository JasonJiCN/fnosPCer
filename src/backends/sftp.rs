//! SFTP 后端：基于 SSH，支持随机写入续传（上传/下载均可断点续传）。

use std::collections::HashSet;
use std::io::{Read, Seek, SeekFrom, Write};
use std::net::{TcpStream, ToSocketAddrs};
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use super::base::{
    normalize_path, parent_path, BackendError, Result, StorageBackend, UploadHandle,
};
use crate::models::{Connection, RemoteEntry};

const CHUNK: usize = 256 * 1024;

pub struct SftpBackend {
    connection: Connection,
    session: Option<ssh2::Session>,
    sftp: Option<Arc<Mutex<ssh2::Sftp>>>,
    known_dirs: HashSet<String>,
}

impl SftpBackend {
    pub fn new(connection: Connection) -> Self {
        Self {
            connection,
            session: None,
            sftp: None,
            known_dirs: HashSet::from(["/".to_string()]),
        }
    }

    fn handle(&mut self) -> Result<Arc<Mutex<ssh2::Sftp>>> {
        if let Some(existing) = &self.sftp {
            return Ok(existing.clone());
        }
        self.connect()?;
        self.sftp
            .clone()
            .ok_or_else(|| BackendError::Storage("尚未连接服务器".into()))
    }

    fn remote_entry(path: &Path, attr: &ssh2::FileStat) -> RemoteEntry {
        let path_text = path.to_string_lossy().to_string();
        let name = path
            .file_name()
            .map(|name| name.to_string_lossy().to_string())
            .unwrap_or_else(|| path_text.clone());
        let is_dir = attr.is_dir();
        RemoteEntry {
            name,
            path: normalize_path(&path_text),
            is_dir,
            size: if is_dir { 0 } else { attr.size.unwrap_or(0) },
            mtime: attr.mtime.unwrap_or(0) as f64,
        }
    }
}

impl StorageBackend for SftpBackend {
    fn initial_path(&self) -> String {
        normalize_path(&self.connection.root)
    }

    fn connect(&mut self) -> Result<()> {
        if self.sftp.is_some() {
            return Ok(());
        }
        let address = format!("{}:{}", self.connection.host, self.connection.port);
        let socket = address
            .to_socket_addrs()
            .ok()
            .and_then(|mut iter| iter.next())
            .ok_or_else(|| BackendError::Storage(format!("无法解析地址：{}", address)))?;
        let stream = TcpStream::connect_timeout(&socket, Duration::from_secs(15))
            .map_err(|exc| BackendError::Storage(format!("无法连接 SFTP 服务器：{}", exc)))?;
        let mut session = ssh2::Session::new()
            .map_err(|exc| BackendError::Storage(format!("初始化 SSH 失败：{}", exc)))?;
        session.set_tcp_stream(stream);
        session.set_timeout(30_000);
        session
            .handshake()
            .map_err(|exc| BackendError::Storage(format!("SSH 握手失败：{}", exc)))?;
        session
            .userauth_password(&self.connection.username, &self.connection.password)
            .map_err(|_| BackendError::Auth("用户名或密码错误".into()))?;
        let sftp = session
            .sftp()
            .map_err(|exc| BackendError::Storage(format!("无法建立 SFTP 通道：{}", exc)))?;
        self.session = Some(session);
        self.sftp = Some(Arc::new(Mutex::new(sftp)));
        Ok(())
    }

    fn close(&mut self) {
        self.sftp = None;
        self.session = None;
    }

    fn list_dir(&mut self, path: &str) -> Result<Vec<RemoteEntry>> {
        let target = normalize_path(path);
        let sftp = self.handle()?;
        let sftp = sftp.lock().unwrap();
        let attrs = sftp.readdir(Path::new(&target)).map_err(|exc| {
            let message = exc.to_string();
            if message.contains("No such file") || message.contains("not exist") {
                BackendError::Storage("路径不存在".into())
            } else {
                BackendError::Storage(format!("读取目录失败：{}", exc))
            }
        })?;
        let mut entries = Vec::new();
        for (item_path, attr) in attrs {
            let name = item_path
                .file_name()
                .map(|name| name.to_string_lossy().to_string())
                .unwrap_or_default();
            if name.is_empty() || name == "." || name == ".." {
                continue;
            }
            let mut entry = Self::remote_entry(&item_path, &attr);
            if attr.file_type().is_symlink() {
                if let Ok(resolved) = sftp.stat(&item_path) {
                    entry.is_dir = resolved.is_dir();
                    entry.size = if entry.is_dir { 0 } else { resolved.size.unwrap_or(0) };
                }
            }
            entries.push(entry);
        }
        entries.sort_by(|a, b| {
            (!a.is_dir, a.name.to_lowercase()).cmp(&(!b.is_dir, b.name.to_lowercase()))
        });
        Ok(entries)
    }

    fn stat(&mut self, path: &str) -> Result<Option<RemoteEntry>> {
        let target = normalize_path(path);
        let sftp = self.handle()?;
        let sftp = sftp.lock().unwrap();
        match sftp.stat(Path::new(&target)) {
            Ok(attr) => Ok(Some(Self::remote_entry(Path::new(&target), &attr))),
            Err(_) => Ok(None),
        }
    }

    fn read_range(
        &mut self,
        path: &str,
        start: u64,
        end: u64,
        sink: &mut dyn FnMut(&[u8]) -> Result<()>,
    ) -> Result<()> {
        if end <= start {
            return Ok(());
        }
        let target = normalize_path(path);
        let sftp = self.handle()?;
        let sftp = sftp.lock().unwrap();
        let mut file = sftp
            .open(Path::new(&target))
            .map_err(|exc| BackendError::Storage(format!("打开远程文件失败：{}", exc)))?;
        file.seek(SeekFrom::Start(start))
            .map_err(|exc| BackendError::Storage(format!("定位远程文件失败：{}", exc)))?;
        let mut remaining = end - start;
        let mut buffer = vec![0u8; CHUNK];
        while remaining > 0 {
            let want = remaining.min(CHUNK as u64) as usize;
            let read = file
                .read(&mut buffer[..want])
                .map_err(|exc| BackendError::Storage(format!("读取远程文件失败：{}", exc)))?;
            if read == 0 {
                break;
            }
            remaining -= read as u64;
            sink(&buffer[..read])?;
        }
        Ok(())
    }

    fn open_upload(
        &mut self,
        tmp_path: &str,
        final_path: &str,
        total: u64,
    ) -> Result<Box<dyn UploadHandle>> {
        let tmp = normalize_path(tmp_path);
        let parent = parent_path(&tmp);
        self.mkdirs(&parent)?;
        let sftp = self.handle()?;
        let (file, offset) = {
            let locked = sftp.lock().unwrap();
            match locked.stat(Path::new(&tmp)) {
                Ok(attr) if !attr.is_dir() && attr.size.unwrap_or(0) > 0 => {
                    let offset = attr.size.unwrap_or(0);
                    let mut file = locked
                        .open_mode(
                            Path::new(&tmp),
                            ssh2::OpenFlags::READ | ssh2::OpenFlags::WRITE,
                            0o644,
                            ssh2::OpenType::File,
                        )
                        .map_err(|exc| BackendError::Storage(format!("打开临时文件失败：{}", exc)))?;
                    file.seek(SeekFrom::Start(offset))
                        .map_err(|exc| BackendError::Storage(format!("定位临时文件失败：{}", exc)))?;
                    (file, offset)
                }
                _ => {
                    let file = locked
                        .create(Path::new(&tmp))
                        .map_err(|exc| BackendError::Storage(format!("创建临时文件失败：{}", exc)))?;
                    (file, 0)
                }
            }
        };
        Ok(Box::new(SftpUpload {
            sftp,
            file,
            offset,
            total,
            tmp,
            final_path: normalize_path(final_path),
            closed: false,
        }))
    }

    fn upload_stream(
        &mut self,
        local: &Path,
        tmp_path: &str,
        _total: u64,
        progress: Arc<dyn Fn(u64) + Send + Sync>,
        cancelled: &Arc<AtomicBool>,
    ) -> Result<()> {
        let tmp = normalize_path(tmp_path);
        let parent = parent_path(&tmp);
        self.mkdirs(&parent)?;
        let mut source = std::fs::File::open(local)
            .map_err(|exc| BackendError::Storage(format!("打开本地文件失败：{}", exc)))?;
        let sftp = self.handle()?;
        let sftp = sftp.lock().unwrap();
        let mut target = sftp
            .create(Path::new(&tmp))
            .map_err(|exc| BackendError::Storage(format!("创建临时文件失败：{}", exc)))?;
        let mut sent = 0u64;
        let mut buffer = vec![0u8; 1024 * 1024];
        loop {
            if cancelled.load(Ordering::SeqCst) {
                return Err(BackendError::Aborted);
            }
            let read = source
                .read(&mut buffer)
                .map_err(|exc| BackendError::Storage(format!("读取本地文件失败：{}", exc)))?;
            if read == 0 {
                break;
            }
            target
                .write_all(&buffer[..read])
                .map_err(|exc| BackendError::Storage(format!("上传失败：{}", exc)))?;
            sent += read as u64;
            progress(sent);
        }
        target
            .flush()
            .map_err(|exc| BackendError::Storage(format!("上传失败：{}", exc)))?;
        Ok(())
    }

    fn mkdirs(&mut self, path: &str) -> Result<()> {
        let target = normalize_path(path);
        if target == "/" {
            return Ok(());
        }
        let sftp = self.handle()?;
        let mut current = String::new();
        for part in target.split('/').filter(|part| !part.is_empty()) {
            current.push('/');
            current.push_str(part);
            if self.known_dirs.contains(&current) {
                continue;
            }
            let locked = sftp.lock().unwrap();
            match locked.stat(Path::new(&current)) {
                Ok(_) => {
                    self.known_dirs.insert(current.clone());
                }
                Err(_) => {
                    if locked.mkdir(Path::new(&current), 0o755).is_ok()
                        || locked.stat(Path::new(&current)).is_ok()
                    {
                        self.known_dirs.insert(current.clone());
                    } else {
                        return Err(BackendError::Storage(format!(
                            "创建远程目录失败：{}",
                            current
                        )));
                    }
                }
            }
        }
        Ok(())
    }

    fn move_path(&mut self, src: &str, dst: &str) -> Result<()> {
        let src = normalize_path(src);
        let dst = normalize_path(dst);
        let sftp = self.handle()?;
        let sftp = sftp.lock().unwrap();
        sftp.rename(Path::new(&src), Path::new(&dst), None)
            .map_err(|exc| BackendError::Storage(format!("重命名失败：{}", exc)))
    }

    fn delete(&mut self, path: &str, recursive: bool) -> Result<()> {
        let target = normalize_path(path);
        let sftp = self.handle()?;
        let is_dir = {
            let locked = sftp.lock().unwrap();
            match locked.stat(Path::new(&target)) {
                Ok(attr) => attr.is_dir(),
                Err(_) => return Ok(()),
            }
        };
        if is_dir {
            if !recursive {
                return Err(BackendError::Storage("目标是文件夹，请确认后删除".into()));
            }
            remove_tree(&sftp, &target)
        } else {
            let locked = sftp.lock().unwrap();
            locked
                .unlink(Path::new(&target))
                .map_err(|exc| BackendError::Storage(format!("删除失败：{}", exc)))
        }
    }
}

fn remove_tree(sftp: &Arc<Mutex<ssh2::Sftp>>, path: &str) -> Result<()> {
    let entries = {
        let locked = sftp.lock().unwrap();
        locked
            .readdir(Path::new(path))
            .map_err(|exc| BackendError::Storage(format!("删除失败：{}", exc)))?
    };
    for (item_path, attr) in entries {
        let name = item_path
            .file_name()
            .map(|name| name.to_string_lossy().to_string())
            .unwrap_or_default();
        if name.is_empty() || name == "." || name == ".." {
            continue;
        }
        if attr.is_dir() {
            remove_tree(sftp, &item_path.to_string_lossy())?;
        } else {
            let locked = sftp.lock().unwrap();
            locked
                .unlink(&item_path)
                .map_err(|exc| BackendError::Storage(format!("删除失败：{}", exc)))?;
        }
    }
    let locked = sftp.lock().unwrap();
    locked
        .rmdir(Path::new(path))
        .map_err(|exc| BackendError::Storage(format!("删除失败：{}", exc)))
}

struct SftpUpload {
    sftp: Arc<Mutex<ssh2::Sftp>>,
    file: ssh2::File,
    offset: u64,
    total: u64,
    tmp: String,
    final_path: String,
    closed: bool,
}

impl UploadHandle for SftpUpload {
    fn offset(&self) -> u64 {
        self.offset
    }

    fn write(&mut self, data: &[u8]) -> Result<()> {
        if data.is_empty() {
            return Ok(());
        }
        self.file
            .seek(SeekFrom::Start(self.offset))
            .map_err(|exc| BackendError::Storage(format!("定位临时文件失败：{}", exc)))?;
        self.file
            .write_all(data)
            .map_err(|exc| BackendError::Storage(format!("上传数据失败：{}", exc)))?;
        self.offset += data.len() as u64;
        Ok(())
    }

    fn sync(&mut self) -> Result<()> {
        self.file
            .flush()
            .map_err(|exc| BackendError::Storage(format!("上传数据失败：{}", exc)))
    }

    fn commit(&mut self) -> Result<()> {
        self.close();
        let sftp = self.sftp.lock().unwrap();
        let size = sftp
            .stat(Path::new(&self.tmp))
            .map(|attr| attr.size.unwrap_or(0))
            .map_err(|_| BackendError::Storage("上传的临时文件丢失".into()))?;
        if size != self.total {
            return Err(BackendError::Storage(format!(
                "上传数据不完整（服务器 {} 字节，本地 {} 字节）",
                size, self.total
            )));
        }
        sftp.rename(
            Path::new(&self.tmp),
            Path::new(&self.final_path),
            Some(ssh2::RenameFlags::OVERWRITE),
        )
        .map_err(|exc| BackendError::Storage(format!("重命名失败：{}", exc)))
    }

    fn close(&mut self) {
        if self.closed {
            return;
        }
        self.closed = true;
        let _ = self.file.flush();
    }
}

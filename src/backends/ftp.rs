//! FTP / FTPS 后端：基于 suppaftp，下载与上传都可用 REST 断点续传。

use std::collections::HashSet;
use std::io::Read;
use std::net::{TcpStream, ToSocketAddrs};
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, UNIX_EPOCH};

use suppaftp::list::{File, ListParser};
use suppaftp::types::FileType;
use suppaftp::{FtpStream, ImplFtpStream, NativeTlsConnector, NativeTlsFtpStream, TlsStream};

use super::base::{
    join_path, normalize_path, parent_path, BackendError, Result, StorageBackend, UploadHandle,
};
use crate::models::{Connection, Protocol, RemoteEntry};

const READ_CHUNK: usize = 256 * 1024;

pub struct FtpBackend {
    connection: Connection,
    stream: Option<Arc<Mutex<Stream>>>,
    known_dirs: HashSet<String>,
}

enum Stream {
    Plain(FtpStream),
    Secure(NativeTlsFtpStream),
}

impl Stream {
    fn read_range(
        &mut self,
        path: &str,
        start: u64,
        end: u64,
        sink: &mut dyn FnMut(&[u8]) -> Result<()>,
    ) -> Result<()> {
        match self {
            Stream::Plain(ftp) => read_range_impl(ftp, path, start, end, sink),
            Stream::Secure(ftp) => read_range_impl(ftp, path, start, end, sink),
        }
    }

    fn put_file<R: Read>(&mut self, path: &str, reader: &mut R) -> Result<u64> {
        match self {
            Stream::Plain(ftp) => ftp
                .put_file(path, reader)
                .map_err(|exc| BackendError::Storage(format!("上传失败：{}", exc))),
            Stream::Secure(ftp) => ftp
                .put_file(path, reader)
                .map_err(|exc| BackendError::Storage(format!("上传失败：{}", exc))),
        }
    }
}

fn read_range_impl<T: TlsStream>(
    ftp: &mut ImplFtpStream<T>,
    path: &str,
    start: u64,
    end: u64,
    sink: &mut dyn FnMut(&[u8]) -> Result<()>,
) -> Result<()> {
    if start > 0 {
        ftp.resume_transfer(start as usize)
            .map_err(|exc| BackendError::ResumeUnsupported(format!("服务器不支持断点续传：{}", exc)))?;
    }
    let mut stream = ftp
        .retr_as_stream(path)
        .map_err(|exc| BackendError::Storage(format!("下载失败：{}", exc)))?;
    let mut remaining = end - start;
    let mut buffer = vec![0u8; READ_CHUNK];
    while remaining > 0 {
        let want = remaining.min(READ_CHUNK as u64) as usize;
        let read = stream
            .read(&mut buffer[..want])
            .map_err(|exc| BackendError::Storage(format!("读取远程文件失败：{}", exc)))?;
        if read == 0 {
            break;
        }
        remaining -= read as u64;
        sink(&buffer[..read])?;
    }
    // 判断是否已经读到文件末尾：读到 EOF 就正常收尾，否则主动 ABOR，
    // 避免服务器把剩余内容也传完（分段下载时尤其重要）。
    let mut probe = [0u8; 1];
    match stream.read(&mut probe) {
        Ok(0) => {
            stream
                .finish()
                .map_err(|exc| BackendError::Storage(format!("下载未完成：{}", exc)))?;
        }
        _ => {
            let _ = ftp.abort(stream);
        }
    }
    Ok(())
}

fn file_entry(file: &File, parent: &str) -> RemoteEntry {
    let name = file.name().to_string();
    let mtime = file
        .modified()
        .duration_since(UNIX_EPOCH)
        .map(|value| value.as_secs_f64())
        .unwrap_or(0.0);
    let is_dir = file.is_directory();
    RemoteEntry {
        name: name.clone(),
        path: join_path(parent, &name),
        is_dir,
        size: if is_dir { 0 } else { file.size() as u64 },
        mtime,
    }
}

fn list_impl<T: TlsStream>(ftp: &mut ImplFtpStream<T>, target: &str) -> Result<Vec<RemoteEntry>> {
    let mut entries = Vec::new();
    match ftp.mlsd(Some(target)) {
        Ok(lines) => {
            for line in lines {
                let Ok(file) = ListParser::parse_mlsd(&line) else {
                    continue;
                };
                let name = file.name();
                if name.is_empty() || name == "." || name == ".." {
                    continue;
                }
                entries.push(file_entry(&file, target));
            }
        }
        Err(_) => {
            let lines = ftp
                .list(Some(target))
                .map_err(|exc| BackendError::Storage(format!("读取目录失败：{}", exc)))?;
            for line in lines {
                let parsed = ListParser::parse_posix(&line)
                    .or_else(|_| ListParser::parse_dos(&line));
                let Ok(file) = parsed else {
                    continue;
                };
                let name = file.name();
                if name.is_empty() || name == "." || name == ".." {
                    continue;
                }
                entries.push(file_entry(&file, target));
            }
        }
    }
    entries.sort_by(|a, b| {
        (!a.is_dir, a.name.to_lowercase()).cmp(&(!b.is_dir, b.name.to_lowercase()))
    });
    Ok(entries)
}

fn stat_impl<T: TlsStream>(
    ftp: &mut ImplFtpStream<T>,
    target: &str,
) -> Result<Option<RemoteEntry>> {
    if target == "/" {
        return Ok(Some(RemoteEntry {
            name: "/".into(),
            path: "/".into(),
            is_dir: true,
            size: 0,
            mtime: 0.0,
        }));
    }
    if let Ok(line) = ftp.mlst(Some(target)) {
        if let Ok(file) = ListParser::parse_mlst(&line) {
            if !file.name().is_empty() {
                return Ok(Some(file_entry(&file, &parent_path(target))));
            }
        }
    }
    let parent = parent_path(target);
    let name = target.rsplit('/').next().unwrap_or_default();
    Ok(list_impl(ftp, &parent)?
        .into_iter()
        .find(|entry| entry.name == name))
}

impl FtpBackend {
    pub fn new(connection: Connection) -> Self {
        Self {
            connection,
            stream: None,
            known_dirs: HashSet::from(["/".to_string()]),
        }
    }

    fn handle(&mut self) -> Result<Arc<Mutex<Stream>>> {
        if let Some(existing) = &self.stream {
            return Ok(existing.clone());
        }
        self.connect()?;
        self.stream
            .clone()
            .ok_or_else(|| BackendError::Storage("尚未连接服务器".into()))
    }

    fn is_secure(&self) -> bool {
        self.connection.protocol == Protocol::Ftps
            || self.connection.secure
    }
}

impl StorageBackend for FtpBackend {
    fn initial_path(&self) -> String {
        normalize_path(&self.connection.root)
    }

    fn connect(&mut self) -> Result<()> {
        if self.stream.is_some() {
            return Ok(());
        }
        let host = self.connection.host.trim().to_string();
        let address = format!("{}:{}", host, self.connection.port);
        let socket = address
            .to_socket_addrs()
            .ok()
            .and_then(|mut iter| iter.next())
            .ok_or_else(|| BackendError::Storage(format!("无法解析地址：{}", address)))?;
        let tcp = TcpStream::connect_timeout(&socket, Duration::from_secs(15))
            .map_err(|exc| BackendError::Storage(format!("无法连接 FTP 服务器：{}", exc)))?;
        let _ = tcp.set_read_timeout(Some(Duration::from_secs(60)));
        let _ = tcp.set_write_timeout(Some(Duration::from_secs(60)));

        let mut stream = if self.is_secure() {
            let insecure = self
                .connection
                .extra
                .get("insecure")
                .and_then(|value| value.as_bool())
                .unwrap_or(false);
            let mut builder = suppaftp::native_tls::TlsConnector::builder();
            if insecure {
                builder.danger_accept_invalid_certs(true);
            }
            let connector = builder
                .build()
                .map_err(|exc| BackendError::Storage(format!("初始化 TLS 失败：{}", exc)))?;
            let connector = NativeTlsConnector::from(connector);
            let secure = if self.connection.port == 990 {
                NativeTlsFtpStream::connect_secure_implicit_with_stream(tcp, connector, &host)
                    .map_err(|exc| BackendError::Storage(format!("FTPS 握手失败：{}", exc)))?
            } else {
                let plain = NativeTlsFtpStream::connect_with_stream(tcp)
                    .map_err(|exc| BackendError::Storage(format!("连接 FTP 失败：{}", exc)))?;
                plain
                    .into_secure(connector, &host)
                    .map_err(|exc| BackendError::Storage(format!("FTPS 握手失败：{}", exc)))?
            };
            Stream::Secure(secure)
        } else {
            Stream::Plain(
                FtpStream::connect_with_stream(tcp)
                    .map_err(|exc| BackendError::Storage(format!("连接 FTP 失败：{}", exc)))?,
            )
        };

        match &mut stream {
            Stream::Plain(ftp) => {
                ftp.login(&self.connection.username, &self.connection.password)
                    .map_err(|exc| BackendError::Auth(format!("登录失败：{}", exc)))?;
                ftp.transfer_type(FileType::Binary)
                    .map_err(|exc| BackendError::Storage(format!("切换二进制模式失败：{}", exc)))?;
            }
            Stream::Secure(ftp) => {
                ftp.login(&self.connection.username, &self.connection.password)
                    .map_err(|exc| BackendError::Auth(format!("登录失败：{}", exc)))?;
                ftp.transfer_type(FileType::Binary)
                    .map_err(|exc| BackendError::Storage(format!("切换二进制模式失败：{}", exc)))?;
            }
        }

        self.stream = Some(Arc::new(Mutex::new(stream)));
        Ok(())
    }

    fn close(&mut self) {
        if let Some(stream) = self.stream.take() {
            if let Ok(mut locked) = stream.lock() {
                let _ = match &mut *locked {
                    Stream::Plain(ftp) => ftp.quit(),
                    Stream::Secure(ftp) => ftp.quit(),
                };
            }
        }
    }

    fn list_dir(&mut self, path: &str) -> Result<Vec<RemoteEntry>> {
        let target = normalize_path(path);
        let stream = self.handle()?;
        let mut locked = stream.lock().unwrap();
        match &mut *locked {
            Stream::Plain(ftp) => list_impl(ftp, &target),
            Stream::Secure(ftp) => list_impl(ftp, &target),
        }
    }

    fn stat(&mut self, path: &str) -> Result<Option<RemoteEntry>> {
        let target = normalize_path(path);
        let stream = self.handle()?;
        let mut locked = stream.lock().unwrap();
        match &mut *locked {
            Stream::Plain(ftp) => stat_impl(ftp, &target),
            Stream::Secure(ftp) => stat_impl(ftp, &target),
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
        let stream = self.handle()?;
        let mut locked = stream.lock().unwrap();
        locked.read_range(&target, start, end, sink)
    }

    fn open_upload(
        &mut self,
        tmp_path: &str,
        final_path: &str,
        total: u64,
    ) -> Result<Box<dyn UploadHandle>> {
        let tmp = normalize_path(tmp_path);
        self.mkdirs(&parent_path(&tmp))?;
        let stream = self.handle()?;
        let offset = {
            let mut locked = stream.lock().unwrap();
            let existing = match &mut *locked {
                Stream::Plain(ftp) => stat_impl(ftp, &tmp)?,
                Stream::Secure(ftp) => stat_impl(ftp, &tmp)?,
            };
            existing
                .filter(|entry| !entry.is_dir)
                .map(|entry| entry.size)
                .unwrap_or(0)
        };
        Ok(Box::new(FtpUpload {
            stream,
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
        self.mkdirs(&parent_path(&tmp))?;
        let file = std::fs::File::open(local)
            .map_err(|exc| BackendError::Storage(format!("打开本地文件失败：{}", exc)))?;
        let mut reader = ProgressReader {
            file,
            sent: 0,
            last_mb: u64::MAX,
            cancelled: cancelled.clone(),
            progress,
        };
        let stream = self.handle()?;
        let mut locked = stream.lock().unwrap();
        locked.put_file(&tmp, &mut reader)?;
        Ok(())
    }

    fn mkdirs(&mut self, path: &str) -> Result<()> {
        let target = normalize_path(path);
        if target == "/" {
            return Ok(());
        }
        let stream = self.handle()?;
        let mut current = String::new();
        for part in target.split('/').filter(|part| !part.is_empty()) {
            current.push('/');
            current.push_str(part);
            if self.known_dirs.contains(&current) {
                continue;
            }
            let mut locked = stream.lock().unwrap();
            let created = match &mut *locked {
                Stream::Plain(ftp) => ftp.mkdir(&current).is_ok(),
                Stream::Secure(ftp) => ftp.mkdir(&current).is_ok(),
            };
            if created {
                self.known_dirs.insert(current.clone());
                continue;
            }
            let exists = match &mut *locked {
                Stream::Plain(ftp) => stat_impl(ftp, &current)?.is_some(),
                Stream::Secure(ftp) => stat_impl(ftp, &current)?.is_some(),
            };
            if exists {
                self.known_dirs.insert(current.clone());
            } else {
                return Err(BackendError::Storage(format!(
                    "创建远程目录失败：{}",
                    current
                )));
            }
        }
        Ok(())
    }

    fn move_path(&mut self, src: &str, dst: &str) -> Result<()> {
        let src = normalize_path(src);
        let dst = normalize_path(dst);
        let stream = self.handle()?;
        let mut locked = stream.lock().unwrap();
        match &mut *locked {
            Stream::Plain(ftp) => ftp
                .rename(&src, &dst)
                .map_err(|exc| BackendError::Storage(format!("重命名失败：{}", exc))),
            Stream::Secure(ftp) => ftp
                .rename(&src, &dst)
                .map_err(|exc| BackendError::Storage(format!("重命名失败：{}", exc))),
        }
    }

    fn delete(&mut self, path: &str, recursive: bool) -> Result<()> {
        let target = normalize_path(path);
        let entry = self.stat(&target)?;
        let Some(entry) = entry else {
            return Ok(());
        };
        if entry.is_dir {
            if !recursive {
                return Err(BackendError::Storage("目标是文件夹，请确认后删除".into()));
            }
            let children = self.list_dir(&target)?;
            for child in children {
                self.delete(&child.path, true)?;
            }
            let stream = self.handle()?;
            let mut locked = stream.lock().unwrap();
            match &mut *locked {
                Stream::Plain(ftp) => ftp
                    .rmdir(&target)
                    .map_err(|exc| BackendError::Storage(format!("删除失败：{}", exc))),
                Stream::Secure(ftp) => ftp
                    .rmdir(&target)
                    .map_err(|exc| BackendError::Storage(format!("删除失败：{}", exc))),
            }
        } else {
            let stream = self.handle()?;
            let mut locked = stream.lock().unwrap();
            match &mut *locked {
                Stream::Plain(ftp) => ftp
                    .rm(&target)
                    .map_err(|exc| BackendError::Storage(format!("删除失败：{}", exc))),
                Stream::Secure(ftp) => ftp
                    .rm(&target)
                    .map_err(|exc| BackendError::Storage(format!("删除失败：{}", exc))),
            }
        }
    }
}

struct FtpUpload {
    stream: Arc<Mutex<Stream>>,
    offset: u64,
    total: u64,
    tmp: String,
    final_path: String,
    closed: bool,
}

impl UploadHandle for FtpUpload {
    fn offset(&self) -> u64 {
        self.offset
    }

    fn write(&mut self, data: &[u8]) -> Result<()> {
        if data.is_empty() {
            return Ok(());
        }
        let mut locked = self.stream.lock().unwrap();
        if self.offset > 0 {
            let resumed = match &mut *locked {
                Stream::Plain(ftp) => ftp.resume_transfer(self.offset as usize),
                Stream::Secure(ftp) => ftp.resume_transfer(self.offset as usize),
            };
            if resumed.is_err() {
                return Err(BackendError::ResumeUnsupported(
                    "服务器不支持断点续传".into(),
                ));
            }
        }
        let mut cursor = std::io::Cursor::new(data);
        locked.put_file(&self.tmp, &mut cursor)?;
        self.offset += data.len() as u64;
        Ok(())
    }

    fn sync(&mut self) -> Result<()> {
        let mut stream = self.stream.lock().unwrap();
        let size = match &mut *stream {
            Stream::Plain(ftp) => ftp_size(ftp, &self.tmp),
            Stream::Secure(ftp) => ftp_size(ftp, &self.tmp),
        };
        if let Some(size) = size {
            if size != self.offset {
                return Err(BackendError::ResumeUnsupported(
                    "服务器不支持分片续传（已改为完整上传）".into(),
                ));
            }
        }
        Ok(())
    }

    fn commit(&mut self) -> Result<()> {
        self.close();
        let mut locked = self.stream.lock().unwrap();
        let size = match &mut *locked {
            Stream::Plain(ftp) => ftp_size(ftp, &self.tmp),
            Stream::Secure(ftp) => ftp_size(ftp, &self.tmp),
        }
        .ok_or_else(|| BackendError::Storage("上传的临时文件丢失".into()))?;
        if size != self.total {
            return Err(BackendError::Storage(format!(
                "上传数据不完整（服务器 {} 字节，本地 {} 字节）",
                size, self.total
            )));
        }
        match &mut *locked {
            Stream::Plain(ftp) => ftp
                .rename(&self.tmp, &self.final_path)
                .map_err(|exc| BackendError::Storage(format!("重命名失败：{}", exc))),
            Stream::Secure(ftp) => ftp
                .rename(&self.tmp, &self.final_path)
                .map_err(|exc| BackendError::Storage(format!("重命名失败：{}", exc))),
        }
    }

    fn close(&mut self) {
        self.closed = true;
    }
}

fn ftp_size<T: TlsStream>(ftp: &mut ImplFtpStream<T>, path: &str) -> Option<u64> {
    ftp.size(path).ok().map(|size| size as u64)
}

struct ProgressReader {
    file: std::fs::File,
    sent: u64,
    last_mb: u64,
    cancelled: Arc<AtomicBool>,
    progress: Arc<dyn Fn(u64) + Send + Sync>,
}

impl Read for ProgressReader {
    fn read(&mut self, buf: &mut [u8]) -> std::io::Result<usize> {
        if self.cancelled.load(Ordering::SeqCst) {
            return Err(std::io::Error::new(
                std::io::ErrorKind::Interrupted,
                "传输已取消",
            ));
        }
        let read = self.file.read(buf)?;
        if read > 0 {
            self.sent += read as u64;
            let mb = self.sent / (1024 * 1024);
            if mb != self.last_mb {
                self.last_mb = mb;
                (self.progress)(self.sent);
            }
        } else {
            (self.progress)(self.sent);
        }
        Ok(read)
    }
}

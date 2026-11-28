//! WebDAV 后端：基于 HTTP，天然支持 Range 断点续传与分段并发下载。

use std::io::Read;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;

use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use percent_encoding::{utf8_percent_encode, AsciiSet, CONTROLS};
use quick_xml::events::Event;
use quick_xml::Reader;
use reqwest::blocking::{Body, Client};
use reqwest::StatusCode;

use super::base::{
    normalize_path, BackendError, Result, StorageBackend, UploadHandle,
};
use crate::models::{Connection, RemoteEntry};

const PROPFIND_BODY: &str = r#"<?xml version="1.0" encoding="utf-8"?>
<d:propfind xmlns:d="DAV:"><d:prop>
<d:displayname/><d:getcontentlength/><d:getlastmodified/>
<d:resourcetype/><d:getcontenttype/>
</d:prop></d:propfind>"#;

const PATH_ENCODE_SET: &AsciiSet = &CONTROLS
    .add(b' ')
    .add(b'"')
    .add(b'#')
    .add(b'%')
    .add(b'<')
    .add(b'>')
    .add(b'?')
    .add(b'`')
    .add(b'{')
    .add(b'}')
    .add(b'|')
    .add(b'\\')
    .add(b'^')
    .add(b'[')
    .add(b']');

fn encode_path(path: &str) -> String {
    utf8_percent_encode(&normalize_path(path), PATH_ENCODE_SET).to_string()
}

struct DavItem {
    href: String,
    is_dir: bool,
    size: u64,
    mtime: f64,
}

pub struct WebDavBackend {
    prefix: String,
    base: String,
    auth: String,
    client: Client,
}

impl WebDavBackend {
    pub fn new(connection: Connection) -> Self {
        let root = connection.root.trim().to_string();
        let prefix = if root.trim_matches('/').is_empty() {
            String::new()
        } else {
            format!("/{}", root.trim_matches('/'))
        };
        let token = STANDARD.encode(format!("{}:{}", connection.username, connection.password));
        let insecure = connection
            .extra
            .get("insecure")
            .and_then(|value| value.as_bool())
            == Some(true);
        let mut builder = Client::builder()
            .connect_timeout(Duration::from_secs(10))
            .timeout(Duration::from_secs(120))
            .user_agent("fnosPCer/0.2")
            // 自己处理跳转：服务器常把目录 PROPFIND 重定向到带斜杠的地址，
            // 若交给 reqwest 自动跟随，它会把 PROPFIND 改成 GET，导致读取失败。
            .redirect(reqwest::redirect::Policy::none());
        if insecure {
            builder = builder.danger_accept_invalid_certs(true);
        }
        let client = builder.build().unwrap_or_else(|_| Client::new());
        Self {
            prefix,
            base: connection.base_url(),
            auth: format!("Basic {}", token),
            client,
        }
    }

    fn url(&self, path: &str) -> String {
        format!("{}{}{}", self.base, self.prefix, encode_path(path))
    }

    fn href_to_path(&self, href: &str) -> String {
        let raw = match url::Url::parse(href) {
            Ok(url) => url.path().to_string(),
            Err(_) => href.to_string(),
        };
        let raw = percent_encoding::percent_decode_str(&raw)
            .decode_utf8_lossy()
            .to_string();
        let stripped = if self.prefix.is_empty() {
            raw.as_str()
        } else if raw == self.prefix {
            "/"
        } else if let Some(rest) = raw.strip_prefix(&format!("{}/", self.prefix)) {
            &raw[raw.len() - rest.len() - 1..]
        } else {
            raw.as_str()
        };
        normalize_path(stripped)
    }

    /// 发送请求并手动跟随重定向，始终保留原始 HTTP 方法（PROPFIND/MOVE/DELETE 等）。
    fn send(
        &self,
        method: &str,
        url: String,
        headers: &[(&str, String)],
        body: Option<&[u8]>,
    ) -> Result<reqwest::blocking::Response> {
        let method = reqwest::Method::from_bytes(method.as_bytes())
            .map_err(|exc| BackendError::Storage(format!("请求方法无效：{}", exc)))?;
        let mut current = url;
        for _ in 0..5 {
            let mut request = self
                .client
                .request(method.clone(), &current)
                .header("Authorization", &self.auth);
            for (name, value) in headers {
                request = request.header(*name, value);
            }
            if let Some(data) = body {
                request = request.body(data.to_vec());
            }
            let response = request
                .send()
                .map_err(|exc| BackendError::Storage(format!("连接服务器失败：{}", exc)))?;
            let status = response.status();
            if status.is_redirection() {
                let next = response
                    .headers()
                    .get(reqwest::header::LOCATION)
                    .and_then(|value| value.to_str().ok())
                    .and_then(|text| url::Url::parse(&current).ok()?.join(text).ok());
                if let Some(next) = next {
                    current = next.to_string();
                    continue;
                }
            }
            return Ok(response);
        }
        Err(BackendError::Storage("重定向次数过多".into()))
    }

    /// 直接 PUT 一段数据；`range` 存在时带上 Content-Range（用于分片写入）。
    fn put_bytes(&self, path: &str, data: &[u8], range: Option<&str>) -> Result<StatusCode> {
        let mut request = self
            .client
            .put(self.url(path))
            .header("Authorization", &self.auth)
            .header("Content-Type", "application/octet-stream")
            .body(data.to_vec());
        if let Some(value) = range {
            request = request.header("Content-Range", value.to_string());
        }
        let response = request
            .send()
            .map_err(|exc| BackendError::Storage(format!("网络错误：{}", exc)))?;
        Ok(response.status())
    }

    fn propfind(&self, path: &str, depth: u8) -> Result<Vec<DavItem>> {
        let response = self.send(
            "PROPFIND",
            self.url(path),
            &[
                ("Depth", depth.to_string()),
                ("Content-Type", "application/xml; charset=utf-8".to_string()),
            ],
            Some(PROPFIND_BODY.as_bytes()),
        )?;
        let status = response.status();
        if matches!(status, StatusCode::UNAUTHORIZED | StatusCode::FORBIDDEN) {
            return Err(BackendError::Auth("认证失败，请检查用户名和密码".into()));
        }
        if status == StatusCode::NOT_FOUND {
            return Err(BackendError::Storage("路径不存在".into()));
        }
        if !status.is_success() {
            let snippet: String = response
                .text()
                .unwrap_or_default()
                .chars()
                .take(120)
                .collect();
            let snippet = snippet.trim();
            return Err(BackendError::Storage(if snippet.is_empty() {
                format!("读取目录失败（HTTP {}）", status.as_u16())
            } else {
                format!("读取目录失败（HTTP {}）：{}", status.as_u16(), snippet)
            }));
        }
        let body = response
            .bytes()
            .map_err(|exc| BackendError::Storage(format!("读取响应失败：{}", exc)))?;
        Ok(parse_multistatus(&body, self))
    }
}

impl StorageBackend for WebDavBackend {
    fn initial_path(&self) -> String {
        "/".to_string()
    }

    fn connect(&mut self) -> Result<()> {
        self.list_dir("/").map(|_| ())
    }

    fn close(&mut self) {}

    fn list_dir(&mut self, path: &str) -> Result<Vec<RemoteEntry>> {
        let target = normalize_path(path);
        let mut entries = Vec::new();
        for item in self.propfind(&target, 1)? {
            let item_path = self.href_to_path(&item.href);
            if item_path == target {
                continue;
            }
            let name = item_path
                .rsplit('/')
                .next()
                .filter(|name| !name.is_empty())
                .unwrap_or("/")
                .to_string();
            entries.push(RemoteEntry {
                name,
                path: item_path,
                is_dir: item.is_dir,
                size: item.size,
                mtime: item.mtime,
            });
        }
        entries.sort_by(|a, b| {
            (!a.is_dir, a.name.to_lowercase()).cmp(&(!b.is_dir, b.name.to_lowercase()))
        });
        Ok(entries)
    }

    fn stat(&mut self, path: &str) -> Result<Option<RemoteEntry>> {
        let target = normalize_path(path);
        let items = match self.propfind(&target, 0) {
            Ok(items) => items,
            Err(BackendError::Storage(message)) if message.contains("不存在") => return Ok(None),
            Err(exc) => return Err(exc),
        };
        for item in items {
            let item_path = self.href_to_path(&item.href);
            if item_path == target {
                let name = item_path
                    .rsplit('/')
                    .next()
                    .filter(|name| !name.is_empty())
                    .unwrap_or("/")
                    .to_string();
                return Ok(Some(RemoteEntry {
                    name,
                    path: item_path,
                    is_dir: item.is_dir,
                    size: item.size,
                    mtime: item.mtime,
                }));
            }
        }
        Ok(None)
    }

    fn probe_range(&mut self, path: &str) -> bool {
        match self.send(
            "GET",
            self.url(path),
            &[("Range", "bytes=0-0".to_string())],
            None,
        ) {
            Ok(response) => response.status() == StatusCode::PARTIAL_CONTENT,
            Err(_) => false,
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
        let response = self.send(
            "GET",
            self.url(path),
            &[("Range", format!("bytes={}-{}", start, end - 1))],
            None,
        )?;
        let status = response.status();
        if matches!(status, StatusCode::UNAUTHORIZED | StatusCode::FORBIDDEN) {
            return Err(BackendError::Auth("认证失败，请检查用户名和密码".into()));
        }
        if status.as_u16() == 416 {
            return Err(BackendError::Storage("文件大小已变化，请重试".into()));
        }
        if status == StatusCode::OK && start > 0 {
            return Err(BackendError::ResumeUnsupported("服务器不支持断点续传".into()));
        }
        if !(status.is_success()) {
            return Err(BackendError::Storage(format!(
                "下载失败（HTTP {}）",
                status.as_u16()
            )));
        }
        let mut reader = response;
        let mut buffer = vec![0u8; 256 * 1024];
        loop {
            let read = reader
                .read(&mut buffer)
                .map_err(|exc| BackendError::Storage(format!("网络错误：{}", exc)))?;
            if read == 0 {
                break;
            }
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
        let offset = self.size(&tmp).unwrap_or(0);
        Ok(Box::new(WebDavUpload {
            client: self.client.clone(),
            auth: self.auth.clone(),
            url: self.url(&tmp),
            tmp,
            final_url: self.url(final_path),
            offset,
            total,
        }))
    }

    /// 实测能否「接着已有文件继续写」：先写 16 字节，再用 Content-Range 追加 2 字节，
    /// 最后检查文件是否为 18 字节。部分服务器（如 fnOS 的 WebDAV）会忽略 Content-Range
    /// 直接整文件覆盖，此时必须判定为不支持，否则续传会破坏文件。
    fn probe_partial_upload(&mut self, dir: &str) -> bool {
        let stamp = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|value| value.as_millis())
            .unwrap_or(0);
        let target = format!(
            "{}/.fnos_resume_probe_{}",
            normalize_path(dir).trim_end_matches('/'),
            stamp
        );
        let created = self
            .put_bytes(&target, b"0123456789abcdef", None)
            .map(|status| status.is_success())
            .unwrap_or(false);
        if !created {
            let _ = self.delete(&target, false);
            return false;
        }
        let appended = self
            .put_bytes(&target, b"XY", Some("bytes 16-17/18"))
            .map(|status| status.is_success())
            .unwrap_or(false);
        let supported = appended
            && self
                .size(&target)
                .map(|size| size == 18)
                .unwrap_or(false);
        let _ = self.delete(&target, false);
        supported
    }

    fn upload_stream(
        &mut self,
        local: &std::path::Path,
        tmp_path: &str,
        total: u64,
        progress: Arc<dyn Fn(u64) + Send + Sync>,
        cancelled: &Arc<AtomicBool>,
    ) -> Result<()> {
        let file = std::fs::File::open(local)
            .map_err(|exc| BackendError::Storage(format!("打开本地文件失败：{}", exc)))?;
        let reader = ProgressReader {
            file,
            sent: 0,
            last_mb: u64::MAX,
            cancelled: cancelled.clone(),
            progress,
        };
        let response = self
            .client
            .put(self.url(tmp_path))
            .header("Authorization", &self.auth)
            .header("Content-Type", "application/octet-stream")
            .body(Body::sized(reader, total))
            .send()
            .map_err(|exc| BackendError::Storage(format!("网络错误：{}", exc)))?;
        let status = response.status();
        if !status.is_success() {
            return Err(BackendError::Storage(format!(
                "上传失败（HTTP {}）",
                status.as_u16()
            )));
        }
        Ok(())
    }

    fn mkdirs(&mut self, path: &str) -> Result<()> {
        let target = normalize_path(path);
        if target == "/" {
            return Ok(());
        }
        let mut current = String::new();
        for part in target.split('/').filter(|part| !part.is_empty()) {
            current.push('/');
            current.push_str(part);
            let response = self.send("MKCOL", self.url(&current), &[], None)?;
            let status = response.status();
            if status.is_success() || matches!(status.as_u16(), 301 | 405) {
                continue;
            }
            if self.exists(&current) {
                continue;
            }
            return Err(BackendError::Storage(format!(
                "创建目录失败（HTTP {}）",
                status.as_u16()
            )));
        }
        Ok(())
    }

    fn move_path(&mut self, src: &str, dst: &str) -> Result<()> {
        let response = self.send(
            "MOVE",
            self.url(src),
            &[
                ("Destination", self.url(dst)),
                ("Overwrite", "T".to_string()),
            ],
            None,
        )?;
        let status = response.status();
        if !status.is_success() {
            return Err(BackendError::Storage(format!(
                "重命名失败（HTTP {}）",
                status.as_u16()
            )));
        }
        Ok(())
    }

    fn delete(&mut self, path: &str, _recursive: bool) -> Result<()> {
        let response = self.send("DELETE", self.url(path), &[], None)?;
        let status = response.status();
        if !status.is_success() && status != StatusCode::NOT_FOUND {
            return Err(BackendError::Storage(format!(
                "删除失败（HTTP {}）",
                status.as_u16()
            )));
        }
        Ok(())
    }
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
            // 每跨过 1MB 回报一次，避免回调过于频繁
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

struct WebDavUpload {
    client: Client,
    auth: String,
    url: String,
    tmp: String,
    final_url: String,
    offset: u64,
    total: u64,
}

impl UploadHandle for WebDavUpload {
    fn offset(&self) -> u64 {
        self.offset
    }

    fn write(&mut self, data: &[u8]) -> Result<()> {
        if data.is_empty() {
            return Ok(());
        }
        let start = self.offset;
        let end = start + data.len() as u64 - 1;
        let response = self
            .client
            .put(&self.url)
            .header("Authorization", &self.auth)
            .header("Content-Range", format!("bytes {}-{}/{}", start, end, self.total))
            .header("Content-Type", "application/octet-stream")
            .body(data.to_vec())
            .send()
            .map_err(|exc| BackendError::Storage(format!("网络错误：{}", exc)))?;
        let status = response.status();
        if !status.is_success() {
            if matches!(status.as_u16(), 400 | 405 | 411 | 416 | 501) {
                return Err(BackendError::ResumeUnsupported(format!(
                    "服务器不支持分片上传（HTTP {}）",
                    status.as_u16()
                )));
            }
            return Err(BackendError::Storage(format!(
                "上传失败（HTTP {}）",
                status.as_u16()
            )));
        }
        self.offset = start + data.len() as u64;
        Ok(())
    }

    fn sync(&mut self) -> Result<()> {
        let actual = self
            .client
            .head(&self.url)
            .header("Authorization", &self.auth)
            .send()
            .ok()
            .and_then(|response| {
                response
                    .headers()
                    .get(reqwest::header::CONTENT_LENGTH)
                    .and_then(|value| value.to_str().ok())
                    .and_then(|value| value.parse::<u64>().ok())
            });
        if let Some(size) = actual {
            if size != self.offset {
                return Err(BackendError::ResumeUnsupported(
                    "服务器不支持分片续传（已改为完整上传）".into(),
                ));
            }
        }
        let _ = &self.tmp;
        Ok(())
    }

    fn commit(&mut self) -> Result<()> {
        let response = self
            .client
            .request(reqwest::Method::from_bytes(b"MOVE").unwrap(), &self.url)
            .header("Authorization", &self.auth)
            .header("Destination", &self.final_url)
            .header("Overwrite", "T")
            .send()
            .map_err(|exc| BackendError::Storage(format!("网络错误：{}", exc)))?;
        let status = response.status();
        if !status.is_success() {
            return Err(BackendError::Storage(format!(
                "重命名失败（HTTP {}）",
                status.as_u16()
            )));
        }
        Ok(())
    }

    fn close(&mut self) {}
}

fn local_name(raw: &[u8]) -> String {
    let text = String::from_utf8_lossy(raw);
    text.rsplit(':').next().unwrap_or("").to_string()
}

fn parse_multistatus(body: &[u8], _backend: &WebDavBackend) -> Vec<DavItem> {
    let mut reader = Reader::from_reader(body);
    reader.config_mut().trim_text(true);
    let mut buffer = Vec::new();
    let mut items: Vec<DavItem> = Vec::new();
    let mut current: Option<DavItem> = None;
    let mut prop_ok = true;
    let mut capture: Option<String> = None;
    let mut text_buffer = String::new();

    loop {
        let event = match reader.read_event_into(&mut buffer) {
            Ok(event) => event,
            Err(_) => break,
        };
        match event {
            Event::Start(tag) => {
                let name = local_name(tag.name().as_ref());
                match name.as_str() {
                    "response" => {
                        current = Some(DavItem {
                            href: String::new(),
                            is_dir: false,
                            size: 0,
                            mtime: 0.0,
                        });
                        prop_ok = true;
                    }
                    "prop" => prop_ok = true,
                    "status" => {
                        capture = Some("status".to_string());
                        text_buffer.clear();
                    }
                    "href" => {
                        capture = Some("href".to_string());
                        text_buffer.clear();
                    }
                    "collection" => {
                        if let Some(item) = current.as_mut() {
                            item.is_dir = true;
                        }
                    }
                    "getcontentlength" => {
                        capture = Some("size".to_string());
                        text_buffer.clear();
                    }
                    "getlastmodified" => {
                        capture = Some("mtime".to_string());
                        text_buffer.clear();
                    }
                    _ => {}
                }
            }
            Event::Text(text) => {
                if capture.is_some() {
                    if let Ok(value) = text.unescape() {
                        text_buffer.push_str(&value);
                    }
                }
            }
            Event::End(tag) => {
                let name = local_name(tag.name().as_ref());
                if let Some(kind) = capture.take() {
                    if let Some(item) = current.as_mut() {
                        match kind.as_str() {
                            "href" => item.href = text_buffer.trim().to_string(),
                            "size" => item.size = text_buffer.trim().parse().unwrap_or(0),
                            "mtime" => {
                                item.mtime = chrono::DateTime::parse_from_rfc2822(text_buffer.trim())
                                    .map(|value| value.timestamp() as f64)
                                    .unwrap_or(0.0)
                            }
                            "status" => {
                                if !text_buffer.contains("200") {
                                    prop_ok = false;
                                }
                            }
                            _ => {}
                        }
                    }
                    text_buffer.clear();
                }
                if name == "response" {
                    if let Some(item) = current.take() {
                        if prop_ok || item.is_dir || item.size > 0 || !item.href.is_empty() {
                            items.push(item);
                        }
                    }
                }
            }
            Event::Empty(tag) => {
                // 服务器常把目录写成自闭合的 <d:collection/>，这里也要识别
                if local_name(tag.name().as_ref()) == "collection" {
                    if let Some(item) = current.as_mut() {
                        item.is_dir = true;
                    }
                }
            }
            Event::Eof => break,
            _ => {}
        }
        buffer.clear();
    }
    items
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::models::Protocol;
    use std::io::{Read, Write};
    use std::net::TcpListener;

    fn connection(port: u16) -> Connection {
        Connection {
            id: "test".into(),
            name: "test".into(),
            protocol: Protocol::Webdav,
            host: "127.0.0.1".into(),
            port,
            username: "fnos".into(),
            password: "test123".into(),
            root: "/".into(),
            secure: false,
            extra: Default::default(),
        }
    }

    /// 目录 PROPFIND 被 301 到带斜杠地址时，必须保留 PROPFIND 方法继续请求。
    #[test]
    fn propfind_follows_redirect_keeping_method() {
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind");
        let port = listener.local_addr().unwrap().port();
        let server = std::thread::spawn(move || {
            for round in 0..2 {
                let (mut stream, _) = listener.accept().expect("accept");
                let mut buffer = [0u8; 8192];
                let read = stream.read(&mut buffer).unwrap_or(0);
                let request = String::from_utf8_lossy(&buffer[..read]).to_string();
                let first_line = request.lines().next().unwrap_or("").to_string();
                if round == 0 {
                    assert!(first_line.contains("/dir "), "unexpected: {}", first_line);
                    let _ = stream.write_all(
                        b"HTTP/1.1 301 Moved Permanently\r\nLocation: /dir/\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
                    );
                } else {
                    assert!(
                        first_line.starts_with("PROPFIND /dir/"),
                        "重定向后方法/路径丢失：{}",
                        first_line
                    );
                    let xml = br#"<?xml version="1.0" encoding="utf-8"?>
<D:multistatus xmlns:D="DAV:">
 <D:response><D:href>/dir/</D:href><D:propstat><D:prop><D:resourcetype><D:collection/></D:resourcetype></D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>
 <D:response><D:href>/dir/a.txt</D:href><D:propstat><D:prop><D:getcontentlength>12</D:getcontentlength><D:resourcetype/></D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>
</D:multistatus>"#;
                    let head = format!(
                        "HTTP/1.1 207 Multi-Status\r\nContent-Type: application/xml\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                        xml.len()
                    );
                    let _ = stream.write_all(head.as_bytes());
                    let _ = stream.write_all(xml);
                }
            }
        });

        let mut backend = WebDavBackend::new(connection(port));
        let entries = backend.list_dir("/dir").expect("list_dir");
        server.join().expect("server");
        assert_eq!(entries.len(), 1, "条目数量不对: {:?}", entries);
        assert_eq!(entries[0].name, "a.txt");
        assert!(!entries[0].is_dir);
        assert_eq!(entries[0].size, 12);
    }
}

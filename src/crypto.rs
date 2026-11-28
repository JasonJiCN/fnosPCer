//! 本地凭据加密：与 Python 版（cryptography.Fernet）完全兼容，
//! 这样已有的 secret.key 与 connections.json 可以直接继续使用。

use aes::cipher::block_padding::Pkcs7;
use aes::cipher::{BlockDecryptMut, BlockEncryptMut, KeyIvInit};
use aes::Aes128;
use base64::engine::general_purpose::{STANDARD, URL_SAFE, URL_SAFE_NO_PAD};
use base64::Engine;
use hmac::{Hmac, Mac};
use rand::RngCore;
use sha2::Sha256;
use std::sync::OnceLock;
use std::time::{SystemTime, UNIX_EPOCH};

use crate::paths;

type Aes128CbcEnc = cbc::Encryptor<Aes128>;
type Aes128CbcDec = cbc::Decryptor<Aes128>;
type HmacSha256 = Hmac<Sha256>;

struct Keys {
    signing: [u8; 16],
    enc: [u8; 16],
}

fn keys() -> &'static Keys {
    static CACHE: OnceLock<Keys> = OnceLock::new();
    CACHE.get_or_init(|| {
        let path = paths::secret_key_path();
        let raw = std::fs::read(&path).ok().filter(|d| !d.is_empty());
        let raw = match raw {
            Some(data) => data,
            None => {
                // 与 Python 的 Fernet.generate_key() 相同：32 字节随机数的 urlsafe base64
                let mut buf = [0u8; 32];
                rand::thread_rng().fill_bytes(&mut buf);
                let encoded = URL_SAFE.encode(buf);
                let _ = std::fs::write(&path, encoded.as_bytes());
                #[cfg(unix)]
                {
                    use std::os::unix::fs::PermissionsExt;
                    let _ = std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600));
                }
                encoded.into_bytes()
            }
        };
        let decoded = URL_SAFE
            .decode(String::from_utf8_lossy(&raw).trim())
            .or_else(|_| URL_SAFE_NO_PAD.decode(String::from_utf8_lossy(&raw).trim()))
            .or_else(|_| STANDARD.decode(String::from_utf8_lossy(&raw).trim()))
            .unwrap_or_default();
        let mut signing = [0u8; 16];
        let mut enc = [0u8; 16];
        if decoded.len() >= 32 {
            signing.copy_from_slice(&decoded[..16]);
            enc.copy_from_slice(&decoded[16..32]);
        }
        Keys { signing, enc }
    })
}

fn mac(signing: &[u8; 16], data: &[u8]) -> [u8; 32] {
    let mut mac = <HmacSha256 as Mac>::new_from_slice(signing).expect("hmac key");
    mac.update(data);
    mac.finalize().into_bytes().into()
}

pub fn encrypt(text: &str) -> String {
    if text.is_empty() {
        return String::new();
    }
    let keys = keys();
    let timestamp = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    let mut iv = [0u8; 16];
    rand::thread_rng().fill_bytes(&mut iv);
    let ciphertext = Aes128CbcEnc::new(keys.enc.as_ref().into(), iv.as_ref().into())
        .encrypt_padded_vec_mut::<Pkcs7>(text.as_bytes());

    let mut payload = Vec::with_capacity(1 + 8 + 16 + ciphertext.len());
    payload.push(0x80);
    payload.extend_from_slice(&timestamp.to_be_bytes());
    payload.extend_from_slice(&iv);
    payload.extend_from_slice(&ciphertext);
    let tag = mac(&keys.signing, &payload);
    let mut token = payload;
    token.extend_from_slice(&tag);
    URL_SAFE.encode(token)
}

pub fn decrypt(token: &str) -> String {
    if token.is_empty() {
        return String::new();
    }
    if let Some(text) = decrypt_fernet(token) {
        return text;
    }
    // 与 Python 版相同的兜底：按普通 base64 处理旧数据
    STANDARD
        .decode(token.as_bytes())
        .ok()
        .and_then(|data| String::from_utf8(data).ok())
        .unwrap_or_default()
}

fn decrypt_fernet(token: &str) -> Option<String> {
    let keys = keys();
    let raw = URL_SAFE
        .decode(token.as_bytes())
        .or_else(|_| URL_SAFE_NO_PAD.decode(token.as_bytes()))
        .ok()?;
    if raw.len() < 1 + 8 + 16 + 32 {
        return None;
    }
    let (payload, tag) = raw.split_at(raw.len() - 32);
    if payload[0] != 0x80 {
        return None;
    }
    if mac(&keys.signing, payload) != tag {
        return None;
    }
    let iv: [u8; 16] = payload[9..25].try_into().ok()?;
    let plaintext = Aes128CbcDec::new(keys.enc.as_ref().into(), iv.as_ref().into())
        .decrypt_padded_vec_mut::<Pkcs7>(&payload[25..])
        .ok()?;
    String::from_utf8(plaintext).ok()
}

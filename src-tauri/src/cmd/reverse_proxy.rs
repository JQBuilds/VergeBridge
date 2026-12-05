use reqwest::Method;
use serde_json::Value;

use super::{CmdResult, StringifyErr as _};
use crate::{config::MixedPort, constants::network::ports::DEFAULT_MIXED, core::reverse_proxy::ReverseProxyManager};

#[tauri::command]
pub async fn spb_get_state() -> CmdResult<Value> {
    ReverseProxyManager::global()
        .request(Method::GET, "/state", None)
        .await
        .stringify_err()
}

#[tauri::command]
pub async fn spb_request(method: String, path: String, body: Option<Value>) -> CmdResult<Value> {
    if !path.starts_with('/')
        || path.starts_with("//")
        || !path
            .bytes()
            .all(|byte| byte.is_ascii_lowercase() || matches!(byte, b'/' | b'-'))
    {
        return Err("Invalid reverse proxy endpoint path".into());
    }
    let method = match method.as_str() {
        "GET" => Method::GET,
        "POST" => Method::POST,
        _ => return Err("Unsupported reverse proxy request method".into()),
    };
    ReverseProxyManager::global()
        .request(method, &path, body)
        .await
        .stringify_err()
}

#[tauri::command]
pub async fn spb_get_mixed_port() -> CmdResult<u16> {
    let port = MixedPort::effective().await;
    Ok(if port == 0 { DEFAULT_MIXED } else { port })
}

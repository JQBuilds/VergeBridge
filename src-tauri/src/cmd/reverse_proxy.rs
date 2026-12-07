use std::path::PathBuf;

use reqwest::Method;
use serde_json::Value;

use super::{CmdResult, CommandFailure};
use crate::{
    config::MixedPort,
    constants::network::ports::DEFAULT_MIXED,
    core::reverse_proxy::{EngineError, EngineStatusSnapshot, ReverseProxyManager},
};

fn to_cmd_failure(err: EngineError) -> CommandFailure {
    CommandFailure::coded(&err.code, err.detail)
}

#[tauri::command]
pub async fn spb_get_state() -> CmdResult<Value> {
    ReverseProxyManager::global()
        .request(Method::GET, "/state", None)
        .await
        .map_err(to_cmd_failure)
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
        .map_err(to_cmd_failure)
}

#[tauri::command]
pub async fn spb_get_mixed_port() -> CmdResult<u16> {
    let port = MixedPort::effective().await;
    Ok(if port == 0 { DEFAULT_MIXED } else { port })
}

#[tauri::command]
pub async fn spb_engine_status() -> CmdResult<EngineStatusSnapshot> {
    Ok(ReverseProxyManager::global().engine_status().await)
}

#[tauri::command]
pub async fn spb_retry_engine() -> CmdResult<EngineStatusSnapshot> {
    ReverseProxyManager::global().retry().await.map_err(to_cmd_failure)
}

#[tauri::command]
pub async fn spb_restart_engine() -> CmdResult<EngineStatusSnapshot> {
    ReverseProxyManager::global().restart().await.map_err(to_cmd_failure)
}

#[tauri::command]
pub async fn spb_get_diagnostics(include_live_checks: Option<bool>) -> CmdResult<Value> {
    Ok(ReverseProxyManager::global()
        .build_diagnostics_report(include_live_checks.unwrap_or(true))
        .await)
}

#[tauri::command]
pub async fn spb_export_diagnostics(path: String) -> CmdResult<Value> {
    let trimmed = path.trim();
    if trimmed.is_empty() {
        return Err("Diagnostics export path is required".into());
    }
    ReverseProxyManager::global()
        .export_diagnostics(&PathBuf::from(trimmed))
        .await
        .map_err(to_cmd_failure)
}

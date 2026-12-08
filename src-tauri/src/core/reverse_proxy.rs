use std::{
    collections::VecDeque,
    env,
    fs::{self, OpenOptions},
    io::{BufRead as _, BufReader, Write as _},
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::{Arc, Mutex as StdMutex, OnceLock},
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

use clash_verge_logging::{Type, logging};
use regex::Regex;
use reqwest::{Client, Method, redirect::Policy};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use tokio::{sync::Mutex, time};

use crate::utils::dirs;

const DEFAULT_HANDSHAKE_TIMEOUT: Duration = Duration::from_secs(25);
const DEFAULT_HEALTH_TIMEOUT: Duration = Duration::from_secs(4);
const HEALTH_POLL_INTERVAL: Duration = Duration::from_millis(100);
const SHUTDOWN_HTTP_TIMEOUT: Duration = Duration::from_secs(2);
const SHUTDOWN_WAIT_TIMEOUT: Duration = Duration::from_secs(4);
#[cfg(unix)]
const SHUTDOWN_TERM_TIMEOUT: Duration = Duration::from_millis(1500);
const MAX_LOG_FILE_BYTES: u64 = 512 * 1024;
const MAX_LOG_ROTATIONS: usize = 3;
const MAX_RING_LOG_LINES: usize = 200;
const MAX_STDERR_LINES: usize = 40;
const BACKOFF_SECS: [u64; 5] = [1, 2, 4, 8, 15];

pub const CODE_BINARY_MISSING: &str = "SPB_ENGINE_BINARY_MISSING";
pub const CODE_START_FAILED: &str = "SPB_ENGINE_START_FAILED";
pub const CODE_HANDSHAKE_TIMEOUT: &str = "SPB_ENGINE_HANDSHAKE_TIMEOUT";
pub const CODE_HANDSHAKE_INVALID: &str = "SPB_ENGINE_HANDSHAKE_INVALID";
pub const CODE_EARLY_EOF: &str = "SPB_ENGINE_EARLY_EOF";
pub const CODE_HEALTH_FAILED: &str = "SPB_ENGINE_HEALTH_FAILED";
pub const CODE_CONNECTION_REFUSED: &str = "SPB_ENGINE_CONNECTION_REFUSED";
pub const CODE_STOPPED_UNEXPECTEDLY: &str = "SPB_ENGINE_STOPPED_UNEXPECTEDLY";
pub const CODE_REQUEST_FAILED: &str = "SPB_ENGINE_REQUEST_FAILED";
pub const CODE_SHUTTING_DOWN: &str = "SPB_ENGINE_SHUTTING_DOWN";
pub const CODE_BACKOFF: &str = "SPB_ENGINE_BACKOFF";
pub const CODE_REMOTE_ERROR: &str = "SPB_ENGINE_REMOTE_ERROR";

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum EngineLifecycleState {
    Stopped,
    Starting,
    Ready,
    Recovering,
    Stopping,
    Failed,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct EngineError {
    pub code: String,
    pub detail: String,
}

impl EngineError {
    pub fn new(code: &str, detail: impl Into<String>) -> Self {
        Self {
            code: code.to_owned(),
            detail: detail.into(),
        }
    }
}

impl std::fmt::Display for EngineError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.detail)
    }
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct EngineErrorRecord {
    pub code: String,
    pub detail: String,
    pub timestamp_ms: u64,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct EngineStatusSnapshot {
    pub state: EngineLifecycleState,
    pub app_version: String,
    pub engine_version: Option<String>,
    pub os: String,
    pub arch: String,
    pub pid: Option<u32>,
    pub port: Option<u16>,
    pub last_startup_ms: Option<u64>,
    pub started_at_ms: Option<u64>,
    pub recovery_attempts: u32,
    pub consecutive_failures: u32,
    pub next_retry_in_ms: Option<u64>,
    pub session_interrupted_by_restart: bool,
    pub last_error: Option<EngineErrorRecord>,
    pub log_path: Option<String>,
    pub recent_logs: Vec<String>,
}

#[derive(Clone)]
struct ManagerConfig {
    binary_override: Option<PathBuf>,
    extra_args: Vec<String>,
    handshake_timeout: Duration,
    health_timeout: Duration,
    log_path: Option<PathBuf>,
    backoff_ms: Vec<u64>,
}

impl Default for ManagerConfig {
    fn default() -> Self {
        let log_path = dirs::app_logs_dir()
            .ok()
            .map(|dir| dir.join("reverse-proxy-engine.log"));
        Self {
            binary_override: None,
            extra_args: Vec::new(),
            handshake_timeout: DEFAULT_HANDSHAKE_TIMEOUT,
            health_timeout: DEFAULT_HEALTH_TIMEOUT,
            log_path,
            backoff_ms: BACKOFF_SECS.iter().map(|s| s * 1000).collect(),
        }
    }
}

struct DiagnosticLogStore {
    path: Option<PathBuf>,
    ring: StdMutex<VecDeque<String>>,
    stderr_tail: StdMutex<VecDeque<String>>,
    active_token: StdMutex<Option<String>>,
}

impl DiagnosticLogStore {
    fn new(path: Option<PathBuf>) -> Self {
        Self {
            path,
            ring: StdMutex::new(VecDeque::with_capacity(MAX_RING_LOG_LINES)),
            stderr_tail: StdMutex::new(VecDeque::with_capacity(MAX_STDERR_LINES)),
            active_token: StdMutex::new(None),
        }
    }

    fn set_active_token(&self, token: Option<String>) {
        if let Ok(mut guard) = self.active_token.lock() {
            *guard = token;
        }
    }

    fn current_token(&self) -> Option<String> {
        self.active_token.lock().ok().and_then(|g| g.clone())
    }

    fn record(&self, level: &str, message: &str) {
        let token = self.current_token();
        let sanitized = sanitize_diagnostic_text(message, token.as_deref(), false);
        let line = format!("{} [{}] {}", now_iso8601(), level, sanitized);
        if let Ok(mut ring) = self.ring.lock() {
            if ring.len() >= MAX_RING_LOG_LINES {
                ring.pop_front();
            }
            ring.push_back(line.clone());
        }
        if let Some(path) = &self.path {
            let _ = append_rotating_log(path, &line);
        }
        match level {
            "ERROR" => logging!(error, Type::System, "[spb-engine] {}", sanitized),
            "WARN" => logging!(warn, Type::System, "[spb-engine] {}", sanitized),
            _ => logging!(info, Type::System, "[spb-engine] {}", sanitized),
        }
    }

    fn record_stderr(&self, raw_line: &str) {
        let trimmed = raw_line.trim();
        if trimmed.is_empty() {
            return;
        }
        let token = self.current_token();
        let sanitized = sanitize_diagnostic_text(trimmed, token.as_deref(), false);
        if let Ok(mut tail) = self.stderr_tail.lock() {
            if tail.len() >= MAX_STDERR_LINES {
                tail.pop_front();
            }
            tail.push_back(sanitized.clone());
        }
        self.record("STDERR", &sanitized);
    }

    fn recent_stderr_summary(&self) -> String {
        self.stderr_tail
            .lock()
            .ok()
            .map(|tail| {
                tail.iter()
                    .rev()
                    .take(5)
                    .cloned()
                    .collect::<Vec<_>>()
                    .into_iter()
                    .rev()
                    .collect::<Vec<_>>()
                    .join(" | ")
            })
            .unwrap_or_default()
    }

    fn clear_stderr_tail(&self) {
        if let Ok(mut tail) = self.stderr_tail.lock() {
            tail.clear();
        }
    }

    fn snapshot_logs(&self, redact_home: bool) -> Vec<String> {
        let token = self.current_token();
        self.ring
            .lock()
            .ok()
            .map(|ring| {
                ring.iter()
                    .map(|line| sanitize_diagnostic_text(line, token.as_deref(), redact_home))
                    .collect()
            })
            .unwrap_or_default()
    }
}

struct Lifecycle {
    process: Option<EngineProcess>,
    state: EngineLifecycleState,
    closing: bool,
    generation: u64,
    last_startup_ms: Option<u64>,
    started_at_ms: Option<u64>,
    engine_version: Option<String>,
    recovery_attempts: u32,
    consecutive_failures: u32,
    next_retry_at: Option<Instant>,
    last_error: Option<EngineErrorRecord>,
    last_known_session_active: bool,
    session_interrupted_by_restart: bool,
}

impl Default for Lifecycle {
    fn default() -> Self {
        Self {
            process: None,
            state: EngineLifecycleState::Stopped,
            closing: false,
            generation: 0,
            last_startup_ms: None,
            started_at_ms: None,
            engine_version: None,
            recovery_attempts: 0,
            consecutive_failures: 0,
            next_retry_at: None,
            last_error: None,
            last_known_session_active: false,
            session_interrupted_by_restart: false,
        }
    }
}

pub struct ReverseProxyManager {
    lifecycle: Mutex<Lifecycle>,
    config: ManagerConfig,
    logs: Arc<DiagnosticLogStore>,
}

impl Default for ReverseProxyManager {
    fn default() -> Self {
        let config = ManagerConfig::default();
        let logs = Arc::new(DiagnosticLogStore::new(config.log_path.clone()));
        Self {
            lifecycle: Mutex::new(Lifecycle::default()),
            config,
            logs,
        }
    }
}

#[derive(Clone)]
struct Endpoint {
    client: Client,
    port: u16,
    token: String,
    generation: u64,
}

struct EngineProcess {
    child: Child,
    pid: u32,
    endpoint: Endpoint,
    engine_version: Option<String>,
}

#[derive(Deserialize)]
struct Handshake {
    port: u16,
    #[serde(default)]
    version: Option<String>,
}

#[derive(Deserialize)]
struct HealthResponse {
    ok: bool,
    #[serde(default)]
    version: Option<String>,
}

impl ReverseProxyManager {
    pub fn global() -> &'static Self {
        static MANAGER: OnceLock<ReverseProxyManager> = OnceLock::new();
        MANAGER.get_or_init(Self::default)
    }

    #[cfg(test)]
    fn with_config(config: ManagerConfig) -> Self {
        let logs = Arc::new(DiagnosticLogStore::new(config.log_path.clone()));
        Self {
            lifecycle: Mutex::new(Lifecycle::default()),
            config,
            logs,
        }
    }

    pub async fn engine_status(&self) -> EngineStatusSnapshot {
        let mut lifecycle = self.lifecycle.lock().await;
        if let Some(process) = lifecycle.process.as_mut()
            && let Ok(Some(exit)) = process.child.try_wait()
        {
            let pid = process.pid;
            lifecycle.process = None;
            lifecycle.state = if lifecycle.closing {
                EngineLifecycleState::Stopped
            } else {
                EngineLifecycleState::Failed
            };
            self.logs.record(
                "WARN",
                &format!("Reverse proxy engine (pid={pid}) exited unexpectedly: {exit}"),
            );
            if !lifecycle.closing {
                lifecycle.last_error = Some(EngineErrorRecord {
                    code: CODE_STOPPED_UNEXPECTEDLY.to_owned(),
                    detail: format!("Reverse Proxy Engine stopped unexpectedly ({exit})."),
                    timestamp_ms: now_ms(),
                });
            }
        }
        self.build_status_snapshot(&lifecycle, false)
    }

    fn build_status_snapshot(&self, lifecycle: &Lifecycle, redact_home: bool) -> EngineStatusSnapshot {
        let now = Instant::now();
        let next_retry_in_ms = lifecycle
            .next_retry_at
            .and_then(|t| t.checked_duration_since(now))
            .map(|d| d.as_millis() as u64);
        let log_path = self.config.log_path.as_ref().map(|p| {
            let s = p.display().to_string();
            if redact_home {
                sanitize_diagnostic_text(&s, None, true)
            } else {
                s
            }
        });
        EngineStatusSnapshot {
            state: lifecycle.state,
            app_version: env!("CARGO_PKG_VERSION").to_owned(),
            engine_version: lifecycle.engine_version.clone(),
            os: env::consts::OS.to_owned(),
            arch: env::consts::ARCH.to_owned(),
            pid: lifecycle.process.as_ref().map(|p| p.pid),
            port: lifecycle.process.as_ref().map(|p| p.endpoint.port),
            last_startup_ms: lifecycle.last_startup_ms,
            started_at_ms: lifecycle.started_at_ms,
            recovery_attempts: lifecycle.recovery_attempts,
            consecutive_failures: lifecycle.consecutive_failures,
            next_retry_in_ms,
            session_interrupted_by_restart: lifecycle.session_interrupted_by_restart,
            last_error: lifecycle.last_error.clone(),
            log_path,
            recent_logs: self.logs.snapshot_logs(redact_home),
        }
    }

    pub async fn request(&self, method: Method, path: &str, body: Option<Value>) -> Result<Value, EngineError> {
        let safe_read_only = method == Method::GET && matches!(path, "/state" | "/health");
        let endpoint = self.ensure_endpoint(false).await?;

        match endpoint.request(method.clone(), path, body.clone()).await {
            Ok(value) => {
                if path == "/state" {
                    self.observe_state_snapshot(&value).await;
                }
                Ok(value)
            }
            Err(err) => {
                // HTTP 4xx/5xx from the engine (SSH errors, validation, busy) are NOT engine crashes.
                if !err.is_transport_failure {
                    return Err(err.error);
                }

                self.logs.record(
                    "WARN",
                    &format!("Transport error on {} {}: {}", method, path, err.error.detail),
                );

                // Never blindly replay side-effecting write requests.
                if !safe_read_only {
                    self.mark_unhealthy_if_dead(endpoint.generation, &err.error).await;
                    return Err(err.error);
                }

                // Single-flight bounded recovery for safe read-only GET /state or /health.
                let recovered = self
                    .recover_from_transport_error(endpoint.generation, &err.error)
                    .await?;
                match recovered.request(method, path, body).await {
                    Ok(value) => {
                        if path == "/state" {
                            self.observe_state_snapshot(&value).await;
                        }
                        Ok(value)
                    }
                    Err(second_err) => Err(second_err.error),
                }
            }
        }
    }

    async fn observe_state_snapshot(&self, value: &Value) {
        let state = value.get("state").and_then(Value::as_str).unwrap_or("disconnected");
        let active = matches!(state, "connected" | "enabled" | "reconnecting");
        let mut lifecycle = self.lifecycle.lock().await;
        lifecycle.last_known_session_active = active;
        if active {
            lifecycle.session_interrupted_by_restart = false;
        }
    }

    async fn mark_unhealthy_if_dead(&self, failed_gen: u64, err: &EngineError) {
        let mut exited_pid = None;
        {
            let mut lifecycle = self.lifecycle.lock().await;
            if let Some(process) = lifecycle.process.as_mut()
                && process.endpoint.generation == failed_gen
                && matches!(process.child.try_wait(), Ok(Some(_)))
            {
                exited_pid = Some(process.pid);
                lifecycle.process = None;
                lifecycle.state = EngineLifecycleState::Failed;
                lifecycle.last_error = Some(EngineErrorRecord {
                    code: CODE_STOPPED_UNEXPECTEDLY.to_owned(),
                    detail: err.detail.clone(),
                    timestamp_ms: now_ms(),
                });
            }
        }
        if let Some(pid) = exited_pid {
            self.logs.record(
                "ERROR",
                &format!("Engine (pid={pid}) died during write request; not replaying write."),
            );
        }
    }

    async fn ensure_endpoint(&self, bypass_backoff: bool) -> Result<Endpoint, EngineError> {
        let mut lifecycle = self.lifecycle.lock().await;
        if lifecycle.closing {
            return Err(EngineError::new(
                CODE_SHUTTING_DOWN,
                "Reverse Proxy Engine is shutting down.",
            ));
        }

        if let Some(process) = lifecycle.process.as_mut() {
            match process.child.try_wait() {
                Ok(Some(status)) => {
                    let pid = process.pid;
                    self.logs.record(
                        "WARN",
                        &format!("Detected exited spb-engine (pid={pid}, status={status}); cleaning up."),
                    );
                    if lifecycle.last_known_session_active {
                        lifecycle.session_interrupted_by_restart = true;
                        lifecycle.last_known_session_active = false;
                    }
                    lifecycle.process = None;
                    lifecycle.state = EngineLifecycleState::Recovering;
                }
                Ok(None) => {
                    return Ok(process.endpoint.clone());
                }
                Err(e) => {
                    self.logs.record("WARN", &format!("Failed checking child status: {e}"));
                    lifecycle.process = None;
                }
            }
        }

        if !bypass_backoff
            && let Some(retry_at) = lifecycle.next_retry_at
            && let Some(remaining) = retry_at.checked_duration_since(Instant::now())
        {
            let last_detail = lifecycle
                .last_error
                .as_ref()
                .map_or("Previous startup attempt failed.", |e| e.detail.as_str())
                .to_owned();
            drop(lifecycle);
            return Err(EngineError::new(
                CODE_BACKOFF,
                format!("{last_detail} (retrying in {:.1}s)", remaining.as_secs_f32().max(0.1)),
            ));
        }

        self.spawn_locked(&mut lifecycle, false).await
    }

    #[allow(clippy::significant_drop_tightening)]
    async fn recover_from_transport_error(
        &self,
        failed_gen: u64,
        trigger_err: &EngineError,
    ) -> Result<Endpoint, EngineError> {
        let mut lifecycle = self.lifecycle.lock().await;
        if lifecycle.closing {
            return Err(EngineError::new(
                CODE_SHUTTING_DOWN,
                "Reverse Proxy Engine is shutting down.",
            ));
        }

        // Single-flight deduplication: if another caller already recovered, reuse the new endpoint.
        if let Some(process) = lifecycle.process.as_ref()
            && process.endpoint.generation != failed_gen
        {
            return Ok(process.endpoint.clone());
        }

        // If the current process is still alive and passes /health, no restart needed.
        if let Some(process) = lifecycle.process.as_mut()
            && matches!(process.child.try_wait(), Ok(None))
            && process.endpoint.probe_health(Duration::from_millis(800)).await.is_ok()
        {
            return Ok(process.endpoint.clone());
        }

        if let Some(retry_at) = lifecycle.next_retry_at
            && let Some(remaining) = retry_at.checked_duration_since(Instant::now())
        {
            drop(lifecycle);
            return Err(EngineError::new(
                CODE_BACKOFF,
                format!(
                    "{} (recovery backoff {:.1}s)",
                    trigger_err.detail,
                    remaining.as_secs_f32().max(0.1)
                ),
            ));
        }

        if lifecycle.last_known_session_active {
            lifecycle.session_interrupted_by_restart = true;
            lifecycle.last_known_session_active = false;
        }

        lifecycle.state = EngineLifecycleState::Recovering;
        lifecycle.recovery_attempts = lifecycle.recovery_attempts.saturating_add(1);
        self.logs.record(
            "WARN",
            &format!(
                "Recovering Reverse Proxy Engine (attempt #{}): {}",
                lifecycle.recovery_attempts, trigger_err.detail
            ),
        );

        if let Some(old_process) = lifecycle.process.take() {
            shutdown_process(old_process, &self.logs).await;
        }

        self.spawn_locked(&mut lifecycle, true).await
    }

    async fn spawn_locked(&self, lifecycle: &mut Lifecycle, is_recovery: bool) -> Result<Endpoint, EngineError> {
        lifecycle.state = if is_recovery {
            EngineLifecycleState::Recovering
        } else {
            EngineLifecycleState::Starting
        };
        let next_gen = lifecycle.generation.saturating_add(1);
        let started = Instant::now();
        self.logs.clear_stderr_tail();
        self.logs.record(
            "INFO",
            &format!(
                "Starting spb-engine (gen={next_gen}, recovery={is_recovery}, app=v{}, os={}/{})",
                env!("CARGO_PKG_VERSION"),
                env::consts::OS,
                env::consts::ARCH
            ),
        );

        match EngineProcess::spawn_with_config(&self.config, next_gen, Arc::clone(&self.logs)).await {
            Ok(process) => {
                let elapsed_ms = started.elapsed().as_millis() as u64;
                let endpoint = process.endpoint.clone();
                lifecycle.generation = next_gen;
                lifecycle.last_startup_ms = Some(elapsed_ms);
                lifecycle.started_at_ms = Some(now_ms());
                lifecycle.engine_version = process.engine_version.clone();
                lifecycle.consecutive_failures = 0;
                lifecycle.next_retry_at = None;
                lifecycle.last_error = None;
                lifecycle.state = EngineLifecycleState::Ready;
                self.logs.record(
                    "INFO",
                    &format!(
                        "spb-engine ready (pid={}, port={}, version={}, startup={}ms)",
                        process.pid,
                        endpoint.port,
                        process.engine_version.as_deref().unwrap_or("unknown"),
                        elapsed_ms
                    ),
                );
                lifecycle.process = Some(process);
                Ok(endpoint)
            }
            Err(err) => {
                lifecycle.consecutive_failures = lifecycle.consecutive_failures.saturating_add(1);
                let idx = (lifecycle.consecutive_failures as usize)
                    .saturating_sub(1)
                    .min(self.config.backoff_ms.len().saturating_sub(1));
                let backoff = self.config.backoff_ms.get(idx).copied().unwrap_or(1000);
                lifecycle.next_retry_at = Some(Instant::now() + Duration::from_millis(backoff));
                lifecycle.state = EngineLifecycleState::Failed;
                lifecycle.last_error = Some(EngineErrorRecord {
                    code: err.code.clone(),
                    detail: err.detail.clone(),
                    timestamp_ms: now_ms(),
                });
                self.logs.record(
                    "ERROR",
                    &format!(
                        "spb-engine startup failed (failures={}, backoff={}ms, code={}): {}",
                        lifecycle.consecutive_failures, backoff, err.code, err.detail
                    ),
                );
                Err(err)
            }
        }
    }

    pub async fn retry(&self) -> Result<EngineStatusSnapshot, EngineError> {
        {
            let mut lifecycle = self.lifecycle.lock().await;
            if lifecycle.closing {
                return Err(EngineError::new(
                    CODE_SHUTTING_DOWN,
                    "Reverse Proxy Engine is shutting down.",
                ));
            }
            lifecycle.next_retry_at = None;
        }
        let endpoint = self.ensure_endpoint(true).await?;
        endpoint
            .probe_health(self.config.health_timeout)
            .await
            .map_err(|e| e.error)?;
        Ok(self.engine_status().await)
    }

    pub async fn restart(&self) -> Result<EngineStatusSnapshot, EngineError> {
        let mut lifecycle = self.lifecycle.lock().await;
        if lifecycle.closing {
            return Err(EngineError::new(
                CODE_SHUTTING_DOWN,
                "Reverse Proxy Engine is shutting down.",
            ));
        }
        self.logs.record("INFO", "User requested Reverse Proxy Engine restart.");
        lifecycle.state = EngineLifecycleState::Stopping;
        lifecycle.next_retry_at = None;
        lifecycle.consecutive_failures = 0;
        lifecycle.session_interrupted_by_restart = false;
        lifecycle.last_known_session_active = false;
        if let Some(old_process) = lifecycle.process.take() {
            shutdown_process(old_process, &self.logs).await;
        }
        self.spawn_locked(&mut lifecycle, false).await?;
        let snapshot = self.build_status_snapshot(&lifecycle, false);
        drop(lifecycle);
        Ok(snapshot)
    }

    pub async fn shutdown(&self) {
        let process = {
            let mut lifecycle = self.lifecycle.lock().await;
            lifecycle.closing = true;
            lifecycle.state = EngineLifecycleState::Stopping;
            lifecycle.process.take()
        };
        if let Some(process) = process {
            shutdown_process(process, &self.logs).await;
        }
        {
            let mut lifecycle = self.lifecycle.lock().await;
            lifecycle.state = EngineLifecycleState::Stopped;
        }
        self.logs.set_active_token(None);
        self.logs.record("INFO", "Reverse Proxy Engine shutdown completed.");
    }

    pub async fn build_diagnostics_report(&self, include_live_checks: bool) -> Value {
        let status = {
            let lifecycle = self.lifecycle.lock().await;
            self.build_status_snapshot(&lifecycle, true)
        };
        let live_diagnostics = if include_live_checks && status.state == EngineLifecycleState::Ready {
            self.request(
                Method::POST,
                "/diagnostics/run",
                Some(json!({ "includeOauthCheck": false })),
            )
            .await
            .ok()
        } else {
            None
        };
        json!({
            "exportedAt": now_iso8601(),
            "appVersion": env!("CARGO_PKG_VERSION"),
            "os": env::consts::OS,
            "arch": env::consts::ARCH,
            "engine": status,
            "liveDiagnostics": live_diagnostics,
        })
    }

    pub async fn export_diagnostics(&self, path: &Path) -> Result<Value, EngineError> {
        let report = self.build_diagnostics_report(true).await;
        let rendered = serde_json::to_string_pretty(&report)
            .map_err(|e| EngineError::new(CODE_REQUEST_FAILED, format!("Failed serializing diagnostics: {e}")))?;
        let token = self.logs.current_token();
        let sanitized = sanitize_diagnostic_text(&rendered, token.as_deref(), true);
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent).map_err(|e| {
                EngineError::new(
                    CODE_REQUEST_FAILED,
                    format!("Failed creating diagnostics directory: {e}"),
                )
            })?;
        }
        fs::write(path, sanitized.as_bytes())
            .map_err(|e| EngineError::new(CODE_REQUEST_FAILED, format!("Failed writing diagnostics file: {e}")))?;
        Ok(json!({
            "path": path.display().to_string(),
            "bytes": sanitized.len(),
        }))
    }
}

struct RequestFailure {
    error: EngineError,
    is_transport_failure: bool,
}

impl Endpoint {
    async fn request(&self, method: Method, path: &str, body: Option<Value>) -> Result<Value, RequestFailure> {
        let mut request = self
            .client
            .request(method, format!("http://127.0.0.1:{}{path}", self.port))
            .header("X-SPB-Token", &self.token);
        if let Some(body) = body {
            request = request.json(&body);
        }
        let response = request.send().await.map_err(|e| {
            let code = if e.is_connect() {
                CODE_CONNECTION_REFUSED
            } else {
                CODE_REQUEST_FAILED
            };
            RequestFailure {
                error: EngineError::new(code, format!("Reverse proxy engine request failed: {e}")),
                is_transport_failure: true,
            }
        })?;
        let status = response.status();
        let result: Value = response.json().await.map_err(|e| RequestFailure {
            error: EngineError::new(
                CODE_REQUEST_FAILED,
                format!("Invalid reverse proxy response ({status}): {e}"),
            ),
            is_transport_failure: status.is_server_error(),
        })?;
        if status.is_success() {
            Ok(result)
        } else {
            let detail = result["error"]
                .as_str()
                .map_or_else(|| format!("Reverse proxy engine returned {status}"), str::to_owned);
            Err(RequestFailure {
                error: EngineError::new(CODE_REMOTE_ERROR, detail),
                is_transport_failure: false,
            })
        }
    }

    async fn probe_health(&self, timeout: Duration) -> Result<HealthResponse, RequestFailure> {
        let deadline = Instant::now() + timeout;
        let mut last_err = None;
        while Instant::now() < deadline {
            match self.request(Method::GET, "/health", None).await {
                Ok(value) => {
                    if let Ok(parsed) = serde_json::from_value::<HealthResponse>(value)
                        && parsed.ok
                    {
                        return Ok(parsed);
                    }
                    last_err = Some(RequestFailure {
                        error: EngineError::new(
                            CODE_HEALTH_FAILED,
                            "Reverse Proxy Engine health check returned not-ready.",
                        ),
                        is_transport_failure: true,
                    });
                }
                Err(err) => {
                    last_err = Some(err);
                }
            }
            time::sleep(HEALTH_POLL_INTERVAL).await;
        }
        Err(last_err.unwrap_or_else(|| RequestFailure {
            error: EngineError::new(
                CODE_HEALTH_FAILED,
                "Timed out waiting for Reverse Proxy Engine /health readiness.",
            ),
            is_transport_failure: true,
        }))
    }
}

#[cfg(target_os = "macos")]
fn resolve_macos_ssh_auth_sock() -> Option<String> {
    use std::os::unix::fs::{FileTypeExt as _, MetadataExt as _};

    if let Ok(existing) = env::var("SSH_AUTH_SOCK")
        && !existing.trim().is_empty()
    {
        return None;
    }
    let output = Command::new("/bin/launchctl")
        .args(["getenv", "SSH_AUTH_SOCK"])
        .output()
        .ok()?;
    if !output.status.success() {
        return None;
    }
    let candidate = String::from_utf8(output.stdout).ok()?.trim().to_owned();
    if candidate.is_empty() {
        return None;
    }
    let metadata = fs::metadata(&candidate).ok()?;
    if !metadata.file_type().is_socket() {
        return None;
    }
    // Never connect to another user's SSH Agent socket.
    let current_uid = unsafe { libc::geteuid() };
    if metadata.uid() != current_uid {
        return None;
    }
    Some(candidate)
}

impl EngineProcess {
    async fn spawn_with_config(
        config: &ManagerConfig,
        generation: u64,
        logs: Arc<DiagnosticLogStore>,
    ) -> Result<Self, EngineError> {
        let binary = match &config.binary_override {
            Some(path) => path.clone(),
            None => Self::resolve_binary()?,
        };
        let mut bytes = [0_u8; 16];
        getrandom::fill(&mut bytes)
            .map_err(|e| EngineError::new(CODE_START_FAILED, format!("Could not generate sidecar token: {e}")))?;
        let token: String = bytes.iter().map(|byte| format!("{byte:02x}")).collect();
        logs.set_active_token(Some(token.clone()));

        let client = Client::builder()
            .no_proxy()
            .redirect(Policy::none())
            .connect_timeout(Duration::from_secs(2))
            .timeout(Duration::from_secs(120))
            .build()
            .map_err(|e| EngineError::new(CODE_START_FAILED, e.to_string()))?;

        let mut command = Command::new(&binary);
        if !config.extra_args.is_empty() {
            command.args(&config.extra_args);
        }
        command
            .env("SPB_TOKEN", &token)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        #[cfg(target_os = "macos")]
        if let Some(sock) = resolve_macos_ssh_auth_sock() {
            command.env("SSH_AUTH_SOCK", sock);
        }
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt as _;
            command.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
        }
        #[cfg(unix)]
        {
            use std::os::unix::process::CommandExt as _;
            command.process_group(0);
        }

        let child = command
            .spawn()
            .map_err(|e| EngineError::new(CODE_START_FAILED, format!("Could not start {}: {e}", binary.display())))?;
        let pid = child.id();
        let mut startup = StartupChild(Some(child));

        // Continuously drain stderr into sanitized ring buffer & rotating log so pipe never fills.
        if let Some(stderr) = startup.0.as_mut().and_then(|c| c.stderr.take()) {
            let stderr_logs = Arc::clone(&logs);
            std::thread::Builder::new()
                .name(format!("spb-stderr-{pid}"))
                .spawn(move || {
                    let reader = BufReader::new(stderr);
                    for line in reader.lines().map_while(Result::ok) {
                        stderr_logs.record_stderr(&line);
                    }
                })
                .ok();
        }

        let stdout = startup
            .0
            .as_mut()
            .and_then(|child| child.stdout.take())
            .ok_or_else(|| EngineError::new(CODE_START_FAILED, "The sidecar stdout pipe is unavailable."))?;

        let stdout_logs = Arc::clone(&logs);
        let read = tokio::task::spawn_blocking(move || -> Result<Handshake, EngineError> {
            let mut reader = BufReader::new(stdout);
            let mut line = String::new();
            let mut handshake: Option<Handshake> = None;
            for _ in 0..8 {
                line.clear();
                let n = reader
                    .read_line(&mut line)
                    .map_err(|e| EngineError::new(CODE_EARLY_EOF, format!("Failed reading sidecar handshake: {e}")))?;
                if n == 0 {
                    return Err(EngineError::new(
                        CODE_EARLY_EOF,
                        "Reverse Proxy Engine closed stdout before completing startup handshake.",
                    ));
                }
                let trimmed = line.trim();
                if trimmed.is_empty() {
                    continue;
                }
                match serde_json::from_str::<Handshake>(trimmed) {
                    Ok(parsed) => {
                        if parsed.port == 0 {
                            return Err(EngineError::new(
                                CODE_HANDSHAKE_INVALID,
                                "Reverse Proxy Engine reported an invalid port (0).",
                            ));
                        }
                        handshake = Some(parsed);
                        break;
                    }
                    Err(e) => {
                        stdout_logs.record(
                            "WARN",
                            &format!("Unexpected non-JSON stdout line before handshake: {trimmed}"),
                        );
                        if !trimmed.starts_with('{') {
                            continue;
                        }
                        return Err(EngineError::new(
                            CODE_HANDSHAKE_INVALID,
                            format!("Invalid sidecar handshake: {e}"),
                        ));
                    }
                }
            }
            let parsed = handshake.ok_or_else(|| {
                EngineError::new(
                    CODE_HANDSHAKE_INVALID,
                    "Reverse Proxy Engine did not emit a valid JSON handshake.",
                )
            })?;
            // Keep draining stdout in the background until EOF so the child never hits SIGPIPE.
            std::thread::Builder::new()
                .name(format!("spb-stdout-{pid}"))
                .spawn(move || {
                    let mut sink = String::new();
                    while let Ok(n) = reader.read_line(&mut sink) {
                        if n == 0 {
                            break;
                        }
                        sink.clear();
                    }
                })
                .ok();
            Ok(parsed)
        });

        let handshake = match time::timeout(config.handshake_timeout, read).await {
            Ok(Ok(Ok(hs))) => hs,
            Ok(Ok(Err(mut err))) => {
                let tail = logs.recent_stderr_summary();
                if !tail.is_empty() {
                    err.detail = format!("{} (stderr: {})", err.detail, tail);
                }
                return Err(err);
            }
            Ok(Err(join_err)) => {
                return Err(EngineError::new(
                    CODE_START_FAILED,
                    format!("Handshake reader task failed: {join_err}"),
                ));
            }
            Err(_) => {
                let tail = logs.recent_stderr_summary();
                let mut msg = format!(
                    "Engine startup handshake timed out after {}s.",
                    config.handshake_timeout.as_secs()
                );
                if !tail.is_empty() {
                    msg = format!("{msg} (stderr: {tail})");
                }
                return Err(EngineError::new(CODE_HANDSHAKE_TIMEOUT, msg));
            }
        };

        let endpoint = Endpoint {
            client,
            port: handshake.port,
            token,
            generation,
        };

        // Actively verify /health before marking the engine Ready.
        let health = endpoint.probe_health(config.health_timeout).await.map_err(|mut err| {
            let tail = logs.recent_stderr_summary();
            if !tail.is_empty() {
                err.error.detail = format!("{} (stderr: {})", err.error.detail, tail);
            }
            EngineError::new(CODE_HEALTH_FAILED, err.error.detail)
        })?;

        Ok(Self {
            child: startup.into_child()?,
            pid,
            endpoint,
            engine_version: health.version.or(handshake.version),
        })
    }

    fn resolve_binary() -> Result<PathBuf, EngineError> {
        let exe = env::current_exe().map_err(|e| EngineError::new(CODE_BINARY_MISSING, e.to_string()))?;
        let name = format!("spb-engine{}", env::consts::EXE_SUFFIX);
        let sibling = exe.with_file_name(&name);
        if sibling.is_file() {
            return Ok(sibling);
        }
        if cfg!(debug_assertions)
            && let Some(triple) = option_env!("TAURI_ENV_TARGET_TRIPLE")
        {
            let dev_binary = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
                .join("sidecar")
                .join(format!("spb-engine-{triple}{}", env::consts::EXE_SUFFIX));
            if dev_binary.is_file() {
                return Ok(dev_binary);
            }
        }
        Err(EngineError::new(
            CODE_BINARY_MISSING,
            format!("Could not find {name}. Build the spb-engine sidecar first."),
        ))
    }
}

async fn shutdown_process(process: EngineProcess, logs: &DiagnosticLogStore) {
    let EngineProcess {
        mut child,
        pid,
        endpoint,
        ..
    } = process;
    let started = Instant::now();

    match time::timeout(SHUTDOWN_HTTP_TIMEOUT, endpoint.request(Method::POST, "/shutdown", None)).await {
        Ok(Ok(_)) => logs.record("INFO", &format!("Sent graceful /shutdown to spb-engine (pid={pid}).")),
        Ok(Err(err)) => logs.record(
            "WARN",
            &format!("HTTP /shutdown to spb-engine (pid={pid}) failed: {}", err.error.detail),
        ),
        Err(_) => logs.record("WARN", &format!("HTTP /shutdown to spb-engine (pid={pid}) timed out.")),
    }

    // Closing stdin also triggers watch_parent EOF cleanup inside spb-engine.
    drop(child.stdin.take());

    if let Some(status) = wait_child_bounded(&mut child, SHUTDOWN_WAIT_TIMEOUT).await {
        logs.record(
            "INFO",
            &format!(
                "spb-engine (pid={pid}) exited cleanly ({status}) in {}ms.",
                started.elapsed().as_millis()
            ),
        );
        return;
    }

    // Bounded escalation: signal ONLY our own process group on Unix (handles PyInstaller parent+child).
    #[cfg(unix)]
    {
        logs.record(
            "WARN",
            &format!("spb-engine (pid={pid}) did not exit in time; sending SIGTERM to process group -{pid}."),
        );
        let _ = Command::new("kill")
            .args(["-TERM", &format!("-{pid}")])
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
        if let Some(status) = wait_child_bounded(&mut child, SHUTDOWN_TERM_TIMEOUT).await {
            logs.record(
                "INFO",
                &format!(
                    "spb-engine (pid={pid}) exited after SIGTERM ({status}) in {}ms.",
                    started.elapsed().as_millis()
                ),
            );
            return;
        }
        logs.record(
            "WARN",
            &format!("spb-engine (pid={pid}) still running; sending SIGKILL to process group -{pid}."),
        );
        let _ = Command::new("kill")
            .args(["-KILL", &format!("-{pid}")])
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
    }

    let _ = child.kill();
    let final_status = wait_child_bounded(&mut child, Duration::from_millis(500)).await;
    logs.record(
        "WARN",
        &format!(
            "spb-engine (pid={pid}) terminated forcefully ({final_status:?}) in {}ms.",
            started.elapsed().as_millis()
        ),
    );
}

async fn wait_child_bounded(child: &mut Child, timeout: Duration) -> Option<std::process::ExitStatus> {
    let deadline = Instant::now() + timeout;
    while Instant::now() < deadline {
        match child.try_wait() {
            Ok(Some(status)) => return Some(status),
            Ok(None) => time::sleep(Duration::from_millis(50)).await,
            Err(_) => return None,
        }
    }
    child.try_wait().ok().flatten()
}

// Failed or cancelled startup must release the pipe and reap the child.
struct StartupChild(Option<Child>);

impl StartupChild {
    fn into_child(mut self) -> Result<Child, EngineError> {
        self.0
            .take()
            .ok_or_else(|| EngineError::new(CODE_START_FAILED, "The startup sidecar is unavailable."))
    }
}

impl Drop for StartupChild {
    fn drop(&mut self) {
        if let Some(mut child) = self.0.take() {
            let pid = child.id();
            drop(child.stdin.take());
            #[cfg(unix)]
            {
                let _ = Command::new("kill")
                    .args(["-KILL", &format!("-{pid}")])
                    .stdout(Stdio::null())
                    .stderr(Stdio::null())
                    .status();
            }
            let _ = child.kill();
            let _ = child.wait();
            let _ = pid;
        }
    }
}

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_millis() as u64)
}

fn now_iso8601() -> String {
    chrono::Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Millis, true)
}

fn append_rotating_log(path: &Path, line: &str) -> std::io::Result<()> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
    }
    if let Ok(meta) = fs::metadata(path)
        && meta.len() >= MAX_LOG_FILE_BYTES
    {
        for idx in (1..MAX_LOG_ROTATIONS).rev() {
            let src = path.with_extension(format!("log.{idx}"));
            let dst = path.with_extension(format!("log.{}", idx + 1));
            if src.exists() {
                let _ = fs::rename(&src, &dst);
            }
        }
        let rotated = path.with_extension("log.1");
        let _ = fs::rename(path, rotated);
    }
    let mut file = OpenOptions::new().create(true).append(true).open(path)?;
    writeln!(file, "{line}")?;
    Ok(())
}

pub fn sanitize_diagnostic_text(input: &str, active_token: Option<&str>, redact_home: bool) -> String {
    static SECRET_RE: OnceLock<Option<Regex>> = OnceLock::new();
    let mut out = input.to_owned();
    if let Some(token) = active_token
        && !token.is_empty()
    {
        out = out.replace(token, "[REDACTED_TOKEN]");
    }
    if let Some(re) = SECRET_RE.get_or_init(|| {
        Regex::new(r#"(?i)(X-SPB-Token|SPB_TOKEN|Authorization|password|passphrase|access_token|refresh_token|client_secret)\s*([:=])\s*([^\s,;"']+)"#).ok()
    }) {
        out = re.replace_all(&out, "$1$2[REDACTED]").into_owned();
    }
    if redact_home && let Some(home) = ::dirs::home_dir() {
        let home_str = home.display().to_string();
        if !home_str.is_empty() {
            out = out.replace(&home_str, "~");
            let slash_home = home_str.replace('\\', "/");
            out = out.replace(&slash_home, "~");
        }
    }
    out
}

#[cfg(test)]
#[allow(clippy::unwrap_used, clippy::expect_used)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};

    fn python_bin() -> PathBuf {
        let venv = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap_or_else(|| Path::new("."))
            .join("target")
            .join("spb-venv")
            .join(if cfg!(windows) {
                "Scripts/python.exe"
            } else {
                "bin/python"
            });
        if venv.is_file() {
            return venv;
        }
        PathBuf::from(if cfg!(windows) { "python" } else { "python3" })
    }

    fn write_mock_script(dir: &Path, name: &str, body: &str) -> PathBuf {
        let path = dir.join(name);
        fs::write(&path, body).expect("write mock script");
        path
    }

    fn mock_healthy_script() -> &'static str {
        r#"
import http.server, json, os, sys, threading, time

token = os.environ.get("SPB_TOKEN", "")
delay = float(os.environ.get("MOCK_START_DELAY", "0"))
crash_on_state = os.environ.get("MOCK_CRASH_ONCE_FILE", "")
if delay > 0:
    time.sleep(delay)

state_calls = 0

class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def do_GET(self):
        global state_calls
        if self.headers.get("X-SPB-Token") != token:
            return self._send(401, {"error": "unauthorized"})
        if self.path == "/health":
            return self._send(200, {"ok": True, "version": "1.1.0-mock", "pid": os.getpid()})
        if self.path == "/state":
            state_calls += 1
            if crash_on_state and not os.path.exists(crash_on_state):
                open(crash_on_state, "w").write("1")
                os._exit(1)
            return self._send(200, {"state": "disconnected", "calls": state_calls, "pid": os.getpid()})
        self._send(404, {"error": "not found"})
    def do_POST(self):
        if self.headers.get("X-SPB-Token") != token:
            return self._send(401, {"error": "unauthorized"})
        if self.path == "/shutdown":
            self._send(200, {"ok": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        if self.path == "/write-op":
            return self._send(200, {"ok": True, "written": True})
        if self.path == "/bad-input":
            return self._send(400, {"error": "invalid profile"})
        self._send(404, {"error": "not found"})

class S(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

srv = S(("127.0.0.1", 0), H)
t = threading.Thread(target=srv.serve_forever, daemon=True)
t.start()
def watch():
    try:
        while os.read(sys.stdin.fileno(), 1024): pass
    except OSError:
        pass
    finally:
        srv.shutdown()
threading.Thread(target=watch, daemon=True).start()
sys.stdout.write(json.dumps({"port": srv.server_port, "version": "1.1.0-mock"}) + "\n")
sys.stdout.flush()
t.join()
"#
    }

    fn temp_test_dir(tag: &str) -> PathBuf {
        static COUNTER: AtomicUsize = AtomicUsize::new(0);
        let id = COUNTER.fetch_add(1, Ordering::Relaxed);
        let dir = env::temp_dir().join(format!("vb-rp-test-{}-{}-{id}", std::process::id(), tag));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).expect("create temp dir");
        dir
    }

    #[test]
    fn sanitizer_redacts_tokens_passwords_and_home_dir() {
        let token = "0123456789abcdef0123456789abcdef";
        let raw = format!("X-SPB-Token: {token} SPB_TOKEN={token} password=mysecret access_token=tok123");
        let clean = sanitize_diagnostic_text(&raw, Some(token), true);
        assert!(!clean.contains(token));
        assert!(!clean.contains("mysecret"));
        assert!(!clean.contains("tok123"));
        assert!(clean.contains("[REDACTED"));
    }

    #[tokio::test]
    async fn single_flight_concurrent_state_requests_spawn_once() {
        let dir = temp_test_dir("single-flight");
        let script = write_mock_script(&dir, "mock.py", mock_healthy_script());
        let mgr = Arc::new(ReverseProxyManager::with_config(ManagerConfig {
            binary_override: Some(python_bin()),
            extra_args: vec![script.display().to_string()],
            handshake_timeout: Duration::from_secs(10),
            health_timeout: Duration::from_secs(4),
            log_path: Some(dir.join("engine.log")),
            backoff_ms: vec![100, 200],
        }));

        let mut handles = Vec::new();
        for _ in 0..8 {
            let m = Arc::clone(&mgr);
            handles.push(tokio::spawn(
                async move { m.request(Method::GET, "/state", None).await },
            ));
        }
        let mut pids = std::collections::HashSet::new();
        for h in handles {
            let res = h.await.expect("join").expect("state ok");
            pids.insert(res["pid"].as_u64().expect("pid"));
        }
        assert_eq!(pids.len(), 1, "all concurrent requests must share one spawned engine");
        mgr.shutdown().await;
        let _ = fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn twenty_consecutive_restart_cycles_succeed_cleanly() {
        let dir = temp_test_dir("restarts-20");
        let script = write_mock_script(&dir, "mock.py", mock_healthy_script());
        let mgr = ReverseProxyManager::with_config(ManagerConfig {
            binary_override: Some(python_bin()),
            extra_args: vec![script.display().to_string()],
            handshake_timeout: Duration::from_secs(10),
            health_timeout: Duration::from_secs(4),
            log_path: Some(dir.join("engine.log")),
            backoff_ms: vec![100, 200],
        });

        for i in 0..20 {
            let status = mgr.restart().await.expect("restart ok");
            assert_eq!(status.state, EngineLifecycleState::Ready, "cycle {i}");
            let state = mgr.request(Method::GET, "/state", None).await.expect("state ok");
            assert_eq!(state["state"], "disconnected");
        }
        mgr.shutdown().await;
        let final_status = mgr.engine_status().await;
        assert_eq!(final_status.state, EngineLifecycleState::Stopped);
        let _ = fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn startup_failures_early_eof_invalid_json_and_timeout_with_backoff() {
        let dir = temp_test_dir("failures");

        // 1. Early EOF
        let eof_script = write_mock_script(&dir, "eof.py", "import sys; sys.stderr.write('boom\\n'); sys.exit(2)\n");
        let mgr = ReverseProxyManager::with_config(ManagerConfig {
            binary_override: Some(python_bin()),
            extra_args: vec![eof_script.display().to_string()],
            handshake_timeout: Duration::from_secs(5),
            health_timeout: Duration::from_secs(2),
            log_path: Some(dir.join("eof.log")),
            backoff_ms: vec![500, 1000],
        });
        let err = mgr.request(Method::GET, "/state", None).await.unwrap_err();
        assert_eq!(err.code, CODE_EARLY_EOF);
        // Immediate second poll hits backoff without spawning again.
        let backoff_err = mgr.request(Method::GET, "/state", None).await.unwrap_err();
        assert_eq!(backoff_err.code, CODE_BACKOFF);

        // 2. Invalid handshake JSON
        let bad_script = write_mock_script(&dir, "bad.py", "print('{not-json', flush=True)\n");
        let mgr2 = ReverseProxyManager::with_config(ManagerConfig {
            binary_override: Some(python_bin()),
            extra_args: vec![bad_script.display().to_string()],
            handshake_timeout: Duration::from_secs(5),
            health_timeout: Duration::from_secs(2),
            log_path: Some(dir.join("bad.log")),
            backoff_ms: vec![50],
        });
        let err2 = mgr2.request(Method::GET, "/state", None).await.unwrap_err();
        assert_eq!(err2.code, CODE_HANDSHAKE_INVALID);

        // 3. Handshake timeout
        let hang_script = write_mock_script(&dir, "hang.py", "import time; time.sleep(10)\n");
        let mgr3 = ReverseProxyManager::with_config(ManagerConfig {
            binary_override: Some(python_bin()),
            extra_args: vec![hang_script.display().to_string()],
            handshake_timeout: Duration::from_millis(400),
            health_timeout: Duration::from_secs(1),
            log_path: Some(dir.join("hang.log")),
            backoff_ms: vec![50],
        });
        let err3 = mgr3.request(Method::GET, "/state", None).await.unwrap_err();
        assert_eq!(err3.code, CODE_HANDSHAKE_TIMEOUT);

        let _ = fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn http_400_does_not_restart_and_shutdown_blocks_respawn() {
        let dir = temp_test_dir("no-restart-400");
        let script = write_mock_script(&dir, "mock.py", mock_healthy_script());
        let mgr = ReverseProxyManager::with_config(ManagerConfig {
            binary_override: Some(python_bin()),
            extra_args: vec![script.display().to_string()],
            handshake_timeout: Duration::from_secs(10),
            health_timeout: Duration::from_secs(4),
            log_path: Some(dir.join("engine.log")),
            backoff_ms: vec![50],
        });

        let s1 = mgr.request(Method::GET, "/state", None).await.expect("state 1");
        let pid1 = s1["pid"].as_u64().expect("pid1");

        let err = mgr
            .request(Method::POST, "/bad-input", Some(json!({})))
            .await
            .unwrap_err();
        assert_eq!(err.code, CODE_REMOTE_ERROR);
        assert_eq!(err.detail, "invalid profile");

        let s2 = mgr.request(Method::GET, "/state", None).await.expect("state 2");
        assert_eq!(
            s2["pid"].as_u64().expect("pid2"),
            pid1,
            "400 error must not restart engine"
        );

        mgr.shutdown().await;
        let after = mgr.request(Method::GET, "/state", None).await.unwrap_err();
        assert_eq!(after.code, CODE_SHUTTING_DOWN);

        let _ = fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn write_request_is_not_replayed_when_engine_crashes() {
        let dir = temp_test_dir("no-write-replay");
        let counter_file = dir.join("writes.txt");
        let script_body = format!(
            r#"
import http.server, json, os, sys, threading
token = os.environ.get("SPB_TOKEN", "")
counter_file = r"{}"
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def do_GET(self):
        if self.headers.get("X-SPB-Token") != token: return self._send(401, {{}})
        if self.path == "/health": return self._send(200, {{"ok": True}})
        self._send(200, {{"state": "disconnected"}})
    def do_POST(self):
        if self.headers.get("X-SPB-Token") != token: return self._send(401, {{}})
        if self.path == "/shutdown":
            self._send(200, {{"ok": True}})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        with open(counter_file, "a") as fh:
            fh.write("1\n")
        os._exit(1)
class S(http.server.ThreadingHTTPServer):
    daemon_threads = True
srv = S(("127.0.0.1", 0), H)
t = threading.Thread(target=srv.serve_forever, daemon=True)
t.start()
sys.stdout.write(json.dumps({{"port": srv.server_port}}) + "\n")
sys.stdout.flush()
t.join()
"#,
            counter_file.display()
        );
        let script = write_mock_script(&dir, "crash_write.py", &script_body);
        let mgr = ReverseProxyManager::with_config(ManagerConfig {
            binary_override: Some(python_bin()),
            extra_args: vec![script.display().to_string()],
            handshake_timeout: Duration::from_secs(10),
            health_timeout: Duration::from_secs(4),
            log_path: Some(dir.join("engine.log")),
            backoff_ms: vec![50],
        });

        let err = mgr
            .request(Method::POST, "/connect", Some(json!({})))
            .await
            .unwrap_err();
        assert!(matches!(
            err.code.as_str(),
            CODE_REQUEST_FAILED | CODE_CONNECTION_REFUSED
        ));
        let lines = fs::read_to_string(&counter_file).unwrap_or_default();
        assert_eq!(lines.lines().count(), 1, "write request must execute at most once");

        mgr.shutdown().await;
        let _ = fs::remove_dir_all(&dir);
    }
}

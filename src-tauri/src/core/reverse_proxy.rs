use std::{
    env,
    io::{BufRead as _, BufReader, Read as _},
    path::PathBuf,
    process::{Child, Command, Stdio},
    sync::OnceLock,
    time::Duration,
};

use reqwest::{Client, Method, redirect::Policy};
use serde::Deserialize;
use serde_json::Value;
use tokio::{sync::Mutex, time};

#[derive(Default)]
struct Lifecycle {
    process: Option<EngineProcess>,
    closing: bool,
}

#[derive(Default)]
pub struct ReverseProxyManager {
    lifecycle: Mutex<Lifecycle>,
}

#[derive(Clone)]
struct Endpoint {
    client: Client,
    port: u16,
    token: String,
}

struct EngineProcess {
    child: Child,
    endpoint: Endpoint,
}

#[derive(Deserialize)]
struct Handshake {
    port: u16,
}

impl ReverseProxyManager {
    pub fn global() -> &'static Self {
        static MANAGER: OnceLock<ReverseProxyManager> = OnceLock::new();
        MANAGER.get_or_init(Self::default)
    }

    pub async fn request(&self, method: Method, path: &str, body: Option<Value>) -> Result<Value, String> {
        let endpoint = {
            let mut lifecycle = self.lifecycle.lock().await;
            if lifecycle.closing {
                return Err("The reverse proxy engine is shutting down".into());
            }
            if let Some(process) = lifecycle.process.as_mut()
                && process.child.try_wait().map_err(|e| e.to_string())?.is_some()
            {
                lifecycle.process = None;
            }
            match &lifecycle.process {
                Some(process) => process.endpoint.clone(),
                None => {
                    let process = EngineProcess::spawn().await?;
                    let endpoint = process.endpoint.clone();
                    lifecycle.process = Some(process);
                    endpoint
                }
            }
        };
        endpoint.request(method, path, body).await
    }

    pub async fn shutdown(&self) {
        let process = {
            let mut lifecycle = self.lifecycle.lock().await;
            lifecycle.closing = true;
            lifecycle.process.take()
        };
        if let Some(EngineProcess { mut child, endpoint }) = process {
            let _ = time::timeout(
                Duration::from_secs(2),
                endpoint.request(Method::POST, "/shutdown", None),
            )
            .await;
            // EOF also initiates cleanup if the HTTP request did not reach the sidecar.
            drop(child.stdin.take());
            let wait = tokio::task::spawn_blocking(move || child.wait());
            let _ = time::timeout(Duration::from_secs(5), wait).await;
        }
    }
}

impl Endpoint {
    async fn request(&self, method: Method, path: &str, body: Option<Value>) -> Result<Value, String> {
        let mut request = self
            .client
            .request(method, format!("http://127.0.0.1:{}{path}", self.port))
            .header("X-SPB-Token", &self.token);
        if let Some(body) = body {
            request = request.json(&body);
        }
        let response = request
            .send()
            .await
            .map_err(|e| format!("Reverse proxy engine request failed: {e}"))?;
        let status = response.status();
        let result: Value = response
            .json()
            .await
            .map_err(|e| format!("Invalid reverse proxy response ({status}): {e}"))?;
        if status.is_success() {
            Ok(result)
        } else {
            Err(result["error"]
                .as_str()
                .map_or_else(|| format!("Reverse proxy engine returned {status}"), str::to_owned))
        }
    }
}

impl EngineProcess {
    async fn spawn() -> Result<Self, String> {
        let binary = Self::resolve_binary()?;
        let mut bytes = [0_u8; 16];
        getrandom::fill(&mut bytes).map_err(|e| format!("Could not generate sidecar token: {e}"))?;
        let token: String = bytes.iter().map(|byte| format!("{byte:02x}")).collect();
        let client = Client::builder()
            .no_proxy()
            .redirect(Policy::none())
            .connect_timeout(Duration::from_secs(2))
            .timeout(Duration::from_secs(120))
            .build()
            .map_err(|e| e.to_string())?;
        let mut command = Command::new(&binary);
        command
            .env("SPB_TOKEN", &token)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt as _;
            command.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
        }
        let child = command
            .spawn()
            .map_err(|e| format!("Could not start {}: {e}", binary.display()))?;
        let mut startup = StartupChild(Some(child));
        let stdout = startup
            .0
            .as_mut()
            .and_then(|child| child.stdout.take())
            .ok_or_else(|| "The sidecar stdout pipe is unavailable".to_owned())?;
        let read = tokio::task::spawn_blocking(move || -> Result<u16, String> {
            let mut line = String::new();
            BufReader::new(stdout.take(4096))
                .read_line(&mut line)
                .map_err(|e| e.to_string())?;
            let handshake: Handshake =
                serde_json::from_str(&line).map_err(|e| format!("Invalid sidecar handshake: {e}"))?;
            if handshake.port == 0 {
                return Err("The sidecar reported an invalid port".into());
            }
            Ok(handshake.port)
        });
        let port = time::timeout(Duration::from_secs(15), read)
            .await
            .map_err(|_| "Timed out waiting for the reverse proxy engine".to_owned())?
            .map_err(|e| e.to_string())??;
        Ok(Self {
            child: startup.into_child()?,
            endpoint: Endpoint { client, port, token },
        })
    }

    fn resolve_binary() -> Result<PathBuf, String> {
        let exe = env::current_exe().map_err(|e| e.to_string())?;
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
        Err(format!("Could not find {name}. Build the spb-engine sidecar first."))
    }
}

// Failed or cancelled startup must release the pipe and reap the child.
struct StartupChild(Option<Child>);

impl StartupChild {
    fn into_child(mut self) -> Result<Child, String> {
        self.0
            .take()
            .ok_or_else(|| "The startup sidecar is unavailable".to_owned())
    }
}

impl Drop for StartupChild {
    fn drop(&mut self) {
        if let Some(mut child) = self.0.take() {
            drop(child.stdin.take());
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}

//! LAN access: lets a phone/tablet on the same WiFi open gptme.
//!
//! # Security note
//! Enabling LAN access rebinds the gptme-server sidecar to `0.0.0.0` with
//! bearer-token auth (the token is shared only with the sidecar and the
//! Tauri webview). The QR code embeds the base URL plus a one-use pairing
//! code (valid five minutes, five wrong tries void it) that the phone trades
//! for a key of its own; the server token itself is never in the QR. Anyone
//! who scans or reads the QR in time pairs a device — only use on trusted
//! networks (home WiFi, not a shared hotspot) — and a paired device is
//! ended from the server's device list.

use serde::{Deserialize, Serialize};
use std::sync::Mutex;

/// Persistent LAN access state (held in Tauri managed state).
#[derive(Debug, Default)]
pub struct LanAccessInner {
    pub enabled: bool,
    pub lan_ip: Option<String>,
    pub port: u16,
    /// Connect URL with a one-use pairing code in the hash fragment (None when disabled).
    pub url: Option<String>,
    /// Cached QR SVG so status polling can return it without regenerating.
    pub qr_svg: Option<String>,
    /// When the pairing code in `url` stops working (unix seconds).
    pub expires_at: Option<u64>,
}

/// Thread-safe wrapper registered with `app.manage()`.
pub struct LanAccess(pub Mutex<LanAccessInner>);

impl LanAccess {
    pub fn new(port: u16) -> Self {
        LanAccess(Mutex::new(LanAccessInner {
            enabled: false,
            lan_ip: None,
            port,
            url: None,
            qr_svg: None,
            expires_at: None,
        }))
    }
}

/// Serializable snapshot returned to the frontend.
#[derive(Debug, Serialize, Deserialize, Clone)]
pub struct LanStatus {
    pub enabled: bool,
    pub lan_ip: Option<String>,
    pub port: u16,
    /// Connect URL: `http://<lan_ip>:<port>#baseUrl=...&pair=CODE` (None when disabled).
    pub url: Option<String>,
    /// SVG QR code for the URL (None when disabled or when no code could be made).
    pub qr_svg: Option<String>,
    /// When the code in `url` stops working, in unix seconds (None without a code).
    pub expires_at: Option<u64>,
}

impl LanAccessInner {
    fn build_status(&self) -> LanStatus {
        LanStatus {
            enabled: self.enabled,
            lan_ip: self.lan_ip.clone(),
            port: self.port,
            url: if self.enabled { self.url.clone() } else { None },
            qr_svg: self.qr_svg.clone(),
            expires_at: self.expires_at,
        }
    }
}

/// Build the QR/connect URL: base URL plus the webui's hash-based connection
/// config (`#baseUrl=<url>&pair=<code>`). The phone trades the one-use code for
/// a key of its own, so the server's own token never leaves this machine.
fn build_connect_url(base_url: &str, code: &str) -> String {
    // Both values are percent-escaped so they cannot inject additional
    // fragment parameters (the webui parses the hash as a query string).
    let escape = |v: &str| {
        v.replace('%', "%25")
            .replace('#', "%23")
            .replace('&', "%26")
    };
    format!(
        "{base_url}#baseUrl={}&pair={}",
        escape(base_url),
        escape(code)
    )
}

/// Read `{"code": ..., "expires_in": ...}` out of a raw HTTP response.
fn parse_pairing_response(response: &str) -> Result<(String, u64), String> {
    // Headers come first; a chunked body may wrap the JSON in length lines.
    let body = response.split_once("\r\n\r\n").map_or("", |(_, b)| b);
    let json = match (body.find('{'), body.rfind('}')) {
        (Some(start), Some(end)) if start < end => &body[start..=end],
        _ => return Err("gptme-server sent no pairing code".to_string()),
    };
    let value: serde_json::Value =
        serde_json::from_str(json).map_err(|e| format!("Unreadable pairing code answer: {e}"))?;
    let code = value["code"]
        .as_str()
        .filter(|c| !c.is_empty())
        .ok_or("gptme-server sent no pairing code")?;
    Ok((
        code.to_string(),
        value["expires_in"].as_u64().unwrap_or(300),
    ))
}

// ── platform-specific helpers ──────────────────────────────────────────────

/// Detect the primary LAN IP address of this machine.
#[cfg(desktop)]
fn detect_lan_ip() -> Option<String> {
    local_ip_address::local_ip().ok().map(|ip| match ip {
        // IPv6 literals must be bracketed in URLs: `http://fe80::1:5700`
        // is ambiguous/malformed, `http://[fe80::1]:5700` is not.
        std::net::IpAddr::V6(v6) => format!("[{v6}]"),
        std::net::IpAddr::V4(v4) => v4.to_string(),
    })
}

/// Render an SVG QR code for `url`.
#[cfg(desktop)]
fn generate_qr_svg(url: &str) -> Result<String, String> {
    use qrcode::render::svg;
    use qrcode::{EcLevel, QrCode};

    let code = QrCode::with_error_correction_level(url.as_bytes(), EcLevel::M)
        .map_err(|e| format!("QR generation failed: {e}"))?;

    Ok(code
        .render::<svg::Color>()
        .min_dimensions(200, 200)
        .max_dimensions(300, 300)
        .build())
}

/// Ask the running sidecar for a pairing code and build the link and QR for it.
/// Returns `(url, qr_svg, expires_at)`.
#[cfg(desktop)]
async fn pairing_link(
    port: u16,
    token: &str,
    base_url: &str,
) -> Result<(String, String, u64), String> {
    let headers = format!("Authorization: Bearer {token}\r\nContent-Length: 0\r\n");
    let (status, response) = crate::http_local(port, "POST", "/api/v2/auth/pairing-code", &headers)
        .await
        .ok_or("gptme-server did not answer")?;
    if status != 200 {
        return Err(format!(
            "gptme-server would not make a pairing code (HTTP {status})"
        ));
    }
    let (code, expires_in) = parse_pairing_response(&response)?;
    let url = build_connect_url(base_url, &code);
    let qr_svg = generate_qr_svg(&url)?;
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |d| d.as_secs());
    Ok((url, qr_svg, now + expires_in))
}

// ── Sidecar rebinding (desktop) ────────────────────────────────────────────

/// Outcome of `restart_sidecar_with_lan`, used by callers to decide whether
/// LAN state should be cleared (safe when loopback is already running) vs kept
/// (unsafe to clear when exposure status is unknown).
#[cfg(desktop)]
enum SidecarRebindResult {
    /// Requested binding succeeded.
    Ok,
    /// Primary operation failed, but a loopback-only fallback server started
    /// successfully — the old LAN server is gone, the app has a backend.
    FailedRecovered(String),
    /// Primary operation failed and recovery also failed — the app may have no
    /// backend; old-server exposure status is unknown.
    FailedNoBackend(String),
}

/// Restart the managed gptme-server sidecar, optionally bound to the LAN.
/// `lan_ip = None` rebinds to the default loopback-only configuration.
///
/// Failure safety: once the old sidecar has been killed we never leave the
/// app without a backend — if the LAN rebind fails we respawn a loopback-only
/// server before returning the error.
#[cfg(desktop)]
async fn restart_sidecar_with_lan(
    server: &crate::ServerProcess,
    lan_ip: Option<&str>,
) -> SidecarRebindResult {
    use std::sync::atomic::Ordering;
    use std::time::Duration;

    // Only rebind a server we manage — killing a foreign server we merely
    // found on the port would be wrong. "Managed" means either we hold a
    // child handle, or we adopted a usable server on the port (owns_port).
    let child = match server.child.lock() {
        Ok(mut g) => g.take(),
        Err(e) => {
            return SidecarRebindResult::FailedNoBackend(format!("Lock error: {e}"));
        }
    };
    let child = match child {
        Some(child) => Some(child),
        None => {
            if !server.owns_port.load(Ordering::Relaxed) {
                return SidecarRebindResult::FailedNoBackend(
                    "gptme-server is not managed by this app (external server on the port); \
                     restart gptme-tauri to enable LAN access"
                        .to_string(),
                );
            }
            // Adoption path (crash recovery): we own the port but hold no
            // child handle. Stop whatever serves the port, then rebind — but
            // only if the process still listening is actually a gptme-server.
            // The adopted process may have died since adoption and an
            // unrelated process taken the port; never kill one of those.
            match crate::server_pid_on_port(crate::server_port()) {
                Some(pid) if crate::pid_is_gptme_server(pid, Some(&server.token)) => {
                    log::info!(
                        "No child handle for adopted server; killing gptme-server PID {pid} for LAN rebind"
                    );
                    crate::kill_server_on_port(crate::server_port(), Some(&server.token));
                }
                Some(pid) => {
                    return SidecarRebindResult::FailedNoBackend(format!(
                        "Port {} is held by PID {pid}, which is not a gptme-server; \
                         refusing to kill it for LAN rebind",
                        crate::server_port()
                    ));
                }
                None => {
                    // Port is already free — nothing to kill, proceed to respawn.
                    log::info!("Adopted server no longer listening on port; respawning");
                }
            }
            None
        }
    };
    if let Some(child) = child {
        let old_pid = child.pid();
        log::info!("Stopping gptme-server for LAN rebind (lan_ip: {lan_ip:?})");
        // A stale child handle (process already exited) is not fatal: the
        // port-free wait and loopback fallback below still run.
        if let Err(e) = crate::stop_sidecar(child, crate::SIDECAR_STOP_GRACE) {
            log::warn!("Failed to stop old sidecar (PID {old_pid}, may have already exited): {e}");
        }
    }
    server.owns_port.store(false, Ordering::Relaxed);

    let app = match server.app_handle.lock() {
        Ok(g) => match g.clone() {
            Some(h) => h,
            None => {
                // The child handle was already taken (and the old sidecar
                // killed, best-effort) — do not return with a possibly-live
                // untracked server on the port. Best-effort clear it so the
                // slot/owns_port loss cannot leak a running process.
                log::warn!("App handle not initialized during LAN rebind; force-clearing port");
                crate::kill_server_on_port(crate::server_port(), Some(&server.token));
                return SidecarRebindResult::FailedNoBackend(
                    "App handle not initialized".to_string(),
                );
            }
        },
        Err(e) => {
            log::warn!("App handle lock poisoned during LAN rebind; force-clearing port");
            crate::kill_server_on_port(crate::server_port(), Some(&server.token));
            return SidecarRebindResult::FailedNoBackend(format!("Lock error: {e}"));
        }
    };

    // Wait for the port to actually free up (uvicorn workers + TIME_WAIT).
    let mut port_free = false;
    for _ in 0..25 {
        if crate::is_port_available(crate::server_port()) {
            port_free = true;
            break;
        }
        std::thread::sleep(Duration::from_millis(200));
    }
    if !port_free {
        // A PyInstaller onefile orphan may survive the launcher kill and keep
        // holding the port — possibly LAN-bound with the old token (#2260).
        // Force-clear it before giving up, so the restore spawn below cannot
        // adopt (or fail against) an orphan that still serves the LAN.
        log::warn!(
            "Port {} did not free up; force-clearing possible orphan",
            crate::server_port()
        );
        crate::kill_server_on_port(crate::server_port(), Some(&server.token));
        for _ in 0..10 {
            if crate::is_port_available(crate::server_port()) {
                port_free = true;
                break;
            }
            std::thread::sleep(Duration::from_millis(200));
        }
    }
    if !port_free {
        // The port still never freed: restore a usable (loopback-only) server
        // before surfacing the error, so the app is not left without a backend.
        let restore = crate::spawn_server_sidecar(
            &app,
            server.child.clone(),
            server.owns_port.clone(),
            &server.token,
            None,
        )
        .await;
        let bind_err = format!(
            "Port {} did not free up after stopping gptme-server; try again",
            crate::server_port()
        );
        return match restore {
            Ok(()) => {
                // spawn_server_sidecar returned Ok with the port still occupied:
                // it adopted the existing holder rather than starting a fresh
                // loopback server. If that holder is our own orphan — missed by
                // the cmdline identity check — the token passed into the kill
                // gives a decisive /proc environ match (Linux), so one more
                // identity-verified kill can still clear the exposure and let
                // the loopback restore succeed.
                crate::kill_server_on_port(crate::server_port(), Some(&server.token));
                let mut cleared = false;
                for _ in 0..10 {
                    if crate::is_port_available(crate::server_port()) {
                        cleared = true;
                        break;
                    }
                    std::thread::sleep(Duration::from_millis(200));
                }
                if !cleared {
                    // The holder is genuinely foreign (no cmdline or token
                    // match) — we must not kill it, and we cannot clear the
                    // LAN exposure from here. Return FailedNoBackend so
                    // disable_lan_access keeps enabled=true and the user sees
                    // the LAN is still active; owns_port was set to true by
                    // the adoption, so exit cleanup will attempt the kill
                    // again on exit.
                    return SidecarRebindResult::FailedNoBackend(format!(
                        "{bind_err}; could not stop the LAN-exposed server — \
                         restart the app to rebind to loopback"
                    ));
                }
                // Exposure cleared: respawn a loopback server so the app is
                // not left without a backend, then report the recovery.
                match crate::spawn_server_sidecar(
                    &app,
                    server.child.clone(),
                    server.owns_port.clone(),
                    &server.token,
                    None,
                )
                .await
                {
                    Ok(()) => SidecarRebindResult::FailedRecovered(bind_err),
                    Err(e) => SidecarRebindResult::FailedNoBackend(format!(
                        "{bind_err}; loopback restore after clearing the orphan failed: {e}"
                    )),
                }
            }
            Err(e) => {
                // Port still occupied and recovery also failed — an orphan may
                // hold the port LAN-exposed with the old token.  Mark owns_port
                // so cleanup_server_process will call kill_server_on_port on
                // exit rather than skipping the orphan.
                server.owns_port.store(true, Ordering::Relaxed);
                SidecarRebindResult::FailedNoBackend(format!(
                    "{bind_err}; automatic recovery also failed: {e}"
                ))
            }
        };
    }

    if let Err(e) = crate::spawn_server_sidecar(
        &app,
        server.child.clone(),
        server.owns_port.clone(),
        &server.token,
        lan_ip,
    )
    .await
    {
        // Rebind failed after we killed the old server — fall back to a
        // loopback-only server so the app keeps working.
        log::warn!("LAN rebind failed ({e}); falling back to loopback-only server");
        let restore = crate::spawn_server_sidecar(
            &app,
            server.child.clone(),
            server.owns_port.clone(),
            &server.token,
            None,
        )
        .await;
        return match restore {
            // Recovery started a loopback server — the old LAN server is gone.
            Ok(()) => SidecarRebindResult::FailedRecovered(e),
            Err(e2) => SidecarRebindResult::FailedNoBackend(format!(
                "{e}; automatic recovery also failed: {e2}"
            )),
        };
    }
    SidecarRebindResult::Ok
}

// ── Tauri commands ─────────────────────────────────────────────────────────

/// Enable LAN access: detect LAN IP, generate QR code, rebind the sidecar to
/// the LAN, then update state.
#[cfg(desktop)]
#[tauri::command]
pub async fn enable_lan_access(
    state: tauri::State<'_, LanAccess>,
    server: tauri::State<'_, crate::ServerProcess>,
) -> Result<LanStatus, String> {
    let lan_ip = detect_lan_ip()
        .ok_or_else(|| "Could not detect a LAN IP address on this machine".to_string())?;

    let (port, token) = {
        let inner = state.0.lock().unwrap_or_else(|e| e.into_inner());
        (inner.port, server.token.clone())
    };
    let base_url = format!("http://{lan_ip}:{port}");

    // Rebind the sidecar to 0.0.0.0 before reporting success.
    match restart_sidecar_with_lan(&server, Some(&lan_ip)).await {
        SidecarRebindResult::Ok => {}
        SidecarRebindResult::FailedRecovered(e) | SidecarRebindResult::FailedNoBackend(e) => {
            return Err(e);
        }
    }

    // The code is made by the sidecar that now listens on the LAN. If that
    // fails the server is still exposed, so LAN access stays "enabled" and
    // the panel offers a new code, instead of hiding the exposure.
    let pairing = pairing_link(port, &token, &base_url).await;
    let mut inner = state.0.lock().unwrap_or_else(|e| e.into_inner());
    inner.enabled = true;
    inner.lan_ip = Some(lan_ip);
    match pairing {
        Ok((url, qr_svg, expires_at)) => {
            inner.url = Some(url);
            inner.qr_svg = Some(qr_svg);
            inner.expires_at = Some(expires_at);
        }
        Err(e) => {
            log::warn!("LAN access enabled without a pairing code: {e}");
            inner.url = Some(base_url.clone());
            inner.qr_svg = None;
            inner.expires_at = None;
        }
    }

    // Never log the connect URL: it embeds a pairing code
    // and tauri_plugin_log persists Info logs to disk.
    log::info!("LAN access enabled at {base_url}");
    Ok(inner.build_status())
}

#[cfg(not(desktop))]
#[tauri::command]
pub async fn enable_lan_access(
    _state: tauri::State<'_, LanAccess>,
    _server: tauri::State<'_, crate::ServerProcess>,
) -> Result<LanStatus, String> {
    Err("LAN access is only available on desktop builds".to_string())
}

/// Disable LAN access: rebind the sidecar to loopback-only and clear state.
#[cfg(desktop)]
#[tauri::command]
pub async fn disable_lan_access(
    state: tauri::State<'_, LanAccess>,
    server: tauri::State<'_, crate::ServerProcess>,
) -> Result<(), String> {
    // If the server is not managed we cannot rebind it: clear the LAN state
    // (so the toggle stops showing "enabled") and tell the user the external
    // server may still be exposed and must be reconfigured manually.
    // A server we adopted via the crash-recovery reuse path counts as
    // managed: we own the port even without a child handle.
    let managed = server.child.lock().map(|g| g.is_some()).unwrap_or(false)
        || server.owns_port.load(std::sync::atomic::Ordering::Relaxed);
    if !managed {
        {
            let mut inner = state.0.lock().unwrap_or_else(|e| e.into_inner());
            inner.enabled = false;
            inner.lan_ip = None;
            inner.url = None;
            inner.qr_svg = None;
            inner.expires_at = None;
        }
        log::warn!("LAN disable requested but gptme-server is externally managed");
        return Err(
            "gptme-server is not managed by this app; LAN access state cleared, \
             but an external server may still be exposed on the network — \
             restart it manually to rebind it to loopback"
                .to_string(),
        );
    }
    let restart_result = restart_sidecar_with_lan(&server, None).await;
    {
        let mut inner = state.0.lock().unwrap_or_else(|e| e.into_inner());
        match &restart_result {
            SidecarRebindResult::Ok | SidecarRebindResult::FailedRecovered(_) => {
                // Either succeeded, or failed but a loopback-only fallback is
                // running — either way the old LAN server is gone. Clear state
                // so the panel doesn't display a stale URL and QR code for an
                // unreachable address.
                inner.enabled = false;
                inner.lan_ip = None;
                inner.url = None;
                inner.qr_svg = None;
                inner.expires_at = None;
                log::info!("LAN access disabled");
            }
            SidecarRebindResult::FailedNoBackend(_) => {
                // Recovery also failed — the old server may still be running
                // and LAN-exposed. Keep enabled=true so the panel does not
                // hide a potential exposure; the user must retry or restart.
                log::warn!("LAN disable failed; keeping enabled=true to avoid hiding exposure");
            }
        }
    }
    match restart_result {
        // Both outcomes mean the LAN server is gone and loopback is running;
        // the disable goal was achieved even if the path was rocky.
        SidecarRebindResult::Ok | SidecarRebindResult::FailedRecovered(_) => Ok(()),
        SidecarRebindResult::FailedNoBackend(e) => Err(e),
    }
}

#[cfg(not(desktop))]
#[tauri::command]
pub async fn disable_lan_access(
    _state: tauri::State<'_, LanAccess>,
    _server: tauri::State<'_, crate::ServerProcess>,
) -> Result<(), String> {
    Err("LAN access is only available on desktop builds".to_string())
}

/// Make a fresh pairing code for the QR (the old one lasts five minutes and
/// works once). Only while LAN access is on.
#[cfg(desktop)]
#[tauri::command]
pub async fn refresh_lan_pairing(
    state: tauri::State<'_, LanAccess>,
    server: tauri::State<'_, crate::ServerProcess>,
) -> Result<LanStatus, String> {
    let (port, base_url) = {
        let inner = state.0.lock().unwrap_or_else(|e| e.into_inner());
        match (&inner.lan_ip, inner.enabled) {
            (Some(ip), true) => (inner.port, format!("http://{ip}:{}", inner.port)),
            _ => return Err("LAN access is off".to_string()),
        }
    };
    let (url, qr_svg, expires_at) = pairing_link(port, &server.token, &base_url).await?;
    let mut inner = state.0.lock().unwrap_or_else(|e| e.into_inner());
    if !inner.enabled {
        return Err("LAN access was turned off".to_string());
    }
    inner.url = Some(url);
    inner.qr_svg = Some(qr_svg);
    inner.expires_at = Some(expires_at);
    Ok(inner.build_status())
}

#[cfg(not(desktop))]
#[tauri::command]
pub async fn refresh_lan_pairing(
    _state: tauri::State<'_, LanAccess>,
    _server: tauri::State<'_, crate::ServerProcess>,
) -> Result<LanStatus, String> {
    Err("LAN access is only available on desktop builds".to_string())
}

/// Return the current LAN access status (safe to call at any time).
#[tauri::command]
pub fn get_lan_access_status(state: tauri::State<'_, LanAccess>) -> LanStatus {
    let inner = state.0.lock().unwrap_or_else(|e| e.into_inner());
    inner.build_status()
}

// ── tests ──────────────────────────────────────────────────────────────────

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn disabled_status_has_no_url() {
        let s = LanAccessInner {
            enabled: false,
            lan_ip: None,
            port: 5700,
            url: None,
            qr_svg: None,
            expires_at: None,
        };
        let status = s.build_status();
        assert!(!status.enabled);
        assert!(status.url.is_none());
        assert!(status.qr_svg.is_none());
    }

    #[test]
    fn enabled_status_builds_url() {
        let s = LanAccessInner {
            enabled: true,
            lan_ip: Some("192.168.1.42".to_string()),
            port: 5700,
            url: Some("http://192.168.1.42:5700#baseUrl=x&pair=T".to_string()),
            qr_svg: None,
            expires_at: None,
        };
        let status = s.build_status();
        assert!(status.enabled);
        assert_eq!(
            status.url,
            Some("http://192.168.1.42:5700#baseUrl=x&pair=T".to_string())
        );
    }

    #[test]
    fn disabled_with_stale_ip_produces_no_url() {
        let s = LanAccessInner {
            enabled: false,
            lan_ip: Some("192.168.1.42".to_string()),
            port: 5700,
            url: Some("http://192.168.1.42:5700".to_string()),
            qr_svg: None,
            expires_at: None,
        };
        let status = s.build_status();
        assert!(status.url.is_none());
    }

    #[test]
    fn status_returns_stored_qr_svg() {
        let s = LanAccessInner {
            enabled: true,
            lan_ip: Some("192.168.1.42".to_string()),
            port: 5700,
            url: Some("http://192.168.1.42:5700".to_string()),
            qr_svg: Some("<svg>test</svg>".to_string()),
            expires_at: None,
        };
        let status = s.build_status();
        assert_eq!(status.qr_svg, Some("<svg>test</svg>".to_string()));
    }

    #[test]
    fn connect_url_carries_a_pairing_code_not_a_token() {
        let url = build_connect_url("http://192.168.1.42:5700", "ABCD-EFGH");
        assert!(url.starts_with("http://192.168.1.42:5700#"));
        assert!(url.contains("baseUrl=http://"));
        assert!(url.contains("pair=ABCD-EFGH"));
        assert!(!url.contains("userToken"));
    }

    #[test]
    fn connect_url_escapes_special_characters() {
        let url = build_connect_url("http://1.2.3.4:5700", "a&b#c%d");
        assert!(url.contains("pair=a%26b%23c%25d"));
        assert!(url.contains("baseUrl=http://1.2.3.4:5700"));
    }

    #[test]
    #[cfg(desktop)]
    fn qr_svg_roundtrip() {
        let url = build_connect_url("http://192.168.1.42:5700", "TEST-CODE");
        let svg = generate_qr_svg(&url).expect("QR generation should succeed");
        assert!(svg.contains("<svg"), "output should be an SVG");
    }

    #[test]
    fn pairing_answer_is_read_from_a_plain_or_chunked_body() {
        let plain = "HTTP/1.1 200 OK\r\nContent-Length: 40\r\n\r\n{\"code\": \"ABCD-EFGH\", \"expires_in\": 300}\n";
        assert_eq!(
            parse_pairing_response(plain),
            Ok(("ABCD-EFGH".to_string(), 300))
        );
        let chunked = "HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n28\r\n{\"code\": \"ABCD-EFGH\", \"expires_in\": 60}\r\n0\r\n\r\n";
        assert_eq!(
            parse_pairing_response(chunked),
            Ok(("ABCD-EFGH".to_string(), 60))
        );
        assert!(parse_pairing_response("HTTP/1.1 200 OK\r\n\r\n{}").is_err());
        assert!(parse_pairing_response("HTTP/1.1 500 Oops\r\n\r\nboom").is_err());
    }

    #[cfg(desktop)]
    #[tokio::test]
    async fn pairing_link_asks_the_server_with_the_bearer_token() {
        use tokio::io::{AsyncReadExt, AsyncWriteExt};
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let server = tokio::spawn(async move {
            let (mut sock, _) = listener.accept().await.unwrap();
            let mut buf = vec![0u8; 2048];
            let n = sock.read(&mut buf).await.unwrap();
            let body = r#"{"code": "ABCD-EFGH", "expires_in": 300}"#;
            let reply = format!(
                "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                body.len()
            );
            sock.write_all(reply.as_bytes()).await.unwrap();
            String::from_utf8_lossy(&buf[..n]).into_owned()
        });
        let (url, qr, expires_at) = pairing_link(port, "secret", "http://192.168.1.42:5700")
            .await
            .unwrap();
        let request = server.await.unwrap();
        assert!(request.starts_with("POST /api/v2/auth/pairing-code HTTP/1.1"));
        assert!(request.contains("Authorization: Bearer secret"));
        assert!(url.ends_with("&pair=ABCD-EFGH"));
        assert!(qr.contains("<svg"));
        assert!(expires_at > 0);
    }
}

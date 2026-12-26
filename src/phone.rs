//! Private phone access. The trusted local Tailscale client owns TLS and identity.
//! WebAuthn is still required. Never modify or reset an existing Serve policy.
use super::*;
use std::process::Stdio;
use tokio::{
    process::{Child, Command},
    time::timeout,
};

#[derive(Debug, PartialEq)]
pub struct Account {
    pub origin: String,
    pub login: String,
}

fn account(status: &Value) -> io::Result<Account> {
    let local = &status["Self"];
    if status["BackendState"] != "Running" || local["Online"] != true {
        return Err(io::Error::other(
            "Connect Tailscale on this computer first.",
        ));
    }
    let host = local["DNSName"]
        .as_str()
        .unwrap_or_default()
        .trim_end_matches('.');
    if !host.ends_with(".ts.net")
        || host.len() > 253
        || host.split('.').count() < 4
        || !host.split('.').all(|part| {
            !part.is_empty()
                && part.len() <= 63
                && !part.starts_with('-')
                && !part.ends_with('-')
                && part
                    .bytes()
                    .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'-')
        })
        || !status["CertDomains"]
            .as_array()
            .is_some_and(|names| names.iter().any(|name| name == host))
    {
        return Err(io::Error::other(
            "Enable MagicDNS and HTTPS certificates in Tailscale, then retry.",
        ));
    }
    let login = local["UserID"]
        .as_u64()
        .and_then(|id| status["User"][id.to_string()].get("LoginName"))
        .and_then(Value::as_str)
        .filter(|s| {
            !s.is_empty()
                && s.bytes().all(|c| c.is_ascii_graphic())
                && !local["Tags"].as_array().is_some_and(|t| !t.is_empty())
        })
        .ok_or_else(|| {
            io::Error::other("Use a personal, untagged Tailscale account on both devices.")
        })?;
    Ok(Account {
        origin: format!("https://{host}"),
        login: login.into(),
    })
}

fn cli() -> Command {
    let mut cmd = Command::new("tailscale");
    cmd.kill_on_drop(true)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .env_clear();
    for key in [
        "PATH",
        "HOME",
        "USERPROFILE",
        "SystemRoot",
        "LOCALAPPDATA",
        "ProgramData",
        "XDG_RUNTIME_DIR",
        "TEMP",
        "TMP",
    ] {
        if let Some(value) = env::var_os(key) {
            cmd.env(key, value);
        }
    }
    cmd
}

async fn read(args: &[&str]) -> io::Result<Value> {
    let out = timeout(
        Duration::from_secs(5),
        cli().args(args).stdout(Stdio::piped()).output(),
    )
    .await
    .map_err(|_| io::Error::other("Tailscale status timed out."))?
    .map_err(|_| io::Error::other("Install the official Tailscale CLI on PATH and sign in."))?;
    if !out.status.success() {
        return Err(io::Error::other(
            "Cannot read Tailscale status. Check sign-in and Serve permissions.",
        ));
    }
    serde_json::from_slice(&out.stdout)
        .map_err(|_| io::Error::other("Unrecognized Tailscale status."))
}

async fn routes() -> io::Result<Value> {
    read(&["serve", "status", "--json"]).await
}
fn empty(v: &Value) -> bool {
    v.is_null() || v.as_object().is_some_and(|m| m.is_empty())
}

pub async fn check() -> io::Result<Account> {
    let a = account(&read(&["status", "--json"]).await?)?;
    if env::var_os("RELAY_ORIGIN").is_some_and(|x| x != a.origin.as_str()) {
        return Err(io::Error::other(
            "RELAY_ORIGIN does not match this Tailscale device. Check the account before changing it.",
        ));
    }
    if !empty(&routes().await?) {
        return Err(io::Error::other(
            "Existing Serve or Funnel settings. Review 'tailscale serve status' and use a dedicated device. Nothing was changed.",
        ));
    }
    Ok(a)
}

// Only accept one foreground handler. Unknown shapes, extra mounts, TCP
// forwarding, background routes and Funnel all fail this exact comparison.
fn private(v: &Value, origin: &str, target: &str) -> bool {
    let Some(fg) = v["Foreground"].as_object() else {
        return false;
    };
    if v.as_object().map(|m| m.len()) != Some(1) || fg.len() != 1 {
        return false;
    }
    let host = format!("{}:443", &origin[8..]);
    fg.values().next()
        == Some(&json!({
            "TCP":{"443":{"HTTPS":true}},
            "Web":{(host):{"Handlers":{"/":{"Proxy":target}}}}
        }))
}

pub struct Route {
    child: Child,
    initial: Value,
}

impl Route {
    pub async fn start(a: &Account, port: u16) -> io::Result<Self> {
        // A passphrase prompt may have been open for a long time.
        if &check().await? != a {
            return Err(io::Error::other(
                "Tailscale identity changed. Restart Relay.",
            ));
        }
        let target = format!("http://127.0.0.1:{port}");
        let mut child = cli().args(["serve", "--https=443", &target]).spawn()?;
        for _ in 0..30 {
            sleep(Duration::from_millis(250)).await;
            if child.try_wait()?.is_some() {
                break;
            }
            let initial = routes().await?;
            if private(&initial, &a.origin, &target) {
                return Ok(Self { child, initial });
            }
            if !empty(&initial) {
                break;
            }
        }
        Err(io::Error::other(
            "Could not verify private HTTPS Serve. Check Tailscale HTTPS, permissions and 'tailscale serve status'.",
        ))
    }

    pub async fn supervise(mut self) -> io::Result<()> {
        let result = tokio::select! {
            r=tokio::signal::ctrl_c()=>r,
            _=terminate()=>Ok(()),
            _=self.child.wait()=>Err(io::Error::other("Tailscale Serve stopped.")),
            r=monitor(&self.initial)=>r,
        };
        let _ = self.child.kill().await;
        result
    }
}

async fn monitor(initial: &Value) -> io::Result<()> {
    loop {
        sleep(Duration::from_secs(5)).await;
        if &routes().await? != initial {
            return Err(io::Error::other(
                "Serve settings changed. Relay stopped. Review 'tailscale serve status'.",
            ));
        }
    }
}

#[cfg(unix)]
async fn terminate() {
    use tokio::signal::unix::{SignalKind, signal};
    if let Ok(mut sig) = signal(SignalKind::terminate()) {
        sig.recv().await;
    }
}

pub fn permits(h: &HeaderMap, login: Option<&str>, tls: bool) -> bool {
    // Plain localhost mode is for same-machine use. Decline identifiable
    // reverse proxies even if they rewrite the request host to localhost.
    if !tls
        && [
            "forwarded",
            "x-forwarded-for",
            "x-forwarded-host",
            "x-forwarded-proto",
            "tailscale-user-login",
        ]
        .iter()
        .any(|name| h.contains_key(*name))
    {
        return false;
    }
    !h.contains_key("tailscale-funnel-request")
        && login.is_none_or(|name| {
            header(h, "x-forwarded-proto") == "https"
                && h.get_all("tailscale-user-login").iter().count() == 1
                && header(h, "tailscale-user-login") == name
        })
}

#[cfg(not(unix))]
async fn terminate() {
    std::future::pending::<()>().await;
}

// Private control pipe used by vm/run.py. The host needs neither a vault
// passphrase nor provider keys in this process. Do not start Serve until the
// guest has acknowledged the managed request policy and bound its listener.
pub async fn vm_serve() -> io::Result<()> {
    use std::io::IsTerminal;
    use std::io::Write;
    if io::stdin().is_terminal() {
        return Err(io::Error::other(
            "Use python3 vm/run.py --phone to launch the VM.",
        ));
    }
    let a = check().await?;
    // QEMU acquires its own listener. A port collision aborts the guest
    // before it can acknowledge startup on its private serial pipe.
    let port = std::net::TcpListener::bind((std::net::Ipv4Addr::LOCALHOST, 0))?
        .local_addr()?
        .port();
    println!(
        "{}",
        json!({"origin":a.origin, "login":a.login,"port":port})
    );
    io::stdout().flush()?;
    let mut line = String::new();
    io::stdin().read_line(&mut line)?;
    if line.trim() != "RELAY_PHONE_READY" {
        return Err(io::Error::other("Managed VM startup cancelled."));
    }
    // A blocking stdin task on Tokio's pool could hold runtime shutdown open.
    let (tx, rx) = tokio::sync::oneshot::channel();
    std::thread::spawn(move || {
        let _ = io::stdin().read_line(&mut String::new());
        let _ = tx.send(());
    });
    let run = async {
        let route = Route::start(&a, port).await?;
        println!("RELAY_SERVE_READY");
        io::stdout().flush()?;
        route.supervise().await
    };
    tokio::select! {
        result=run=>result,
        _=rx=>Ok(()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    const HOST: &str = "relay.demo.ts.net";
    const OWNER: &str = "owner@example.test";

    #[test]
    fn personal_https_device_required() {
        let mut s = json!({"Self":{"DNSName":"relay.demo.ts.net.","UserID":22,"Online":true},
            "BackendState":"Running","CertDomains":[HOST],"User":{"22":{"LoginName":OWNER}}});
        let a = account(&s).unwrap();
        assert_eq!(a.origin, format!("https://{HOST}"));
        assert_eq!(a.login, OWNER);
        s["Self"]["Tags"] = json!(["tag:server"]);
        assert!(account(&s).is_err());
        s["Self"]["Tags"] = Value::Null;
        s["Self"]["Online"] = json!(false);
        assert!(account(&s).is_err());
        s["Self"]["Online"] = json!(true);
        s["CertDomains"] = json!([]);
        assert!(account(&s).is_err());
    }
    #[test]
    fn one_temporary_route_only() {
        let target = "http://127.0.0.1:12345";
        let origin = "https://relay.demo.ts.net";
        let mut config = json!({"Foreground":{"session":{
            "TCP":{"443":{"HTTPS":true}},
            "Web":{"relay.demo.ts.net:443":{"Handlers":{"/":{"Proxy":target}}}}
        }}});
        assert!(private(&config, origin, target));
        assert!(!private(&config, origin, "http://127.0.0.1:9999"));
        assert!(!private(&config["Foreground"]["session"], origin, target));
        config["Foreground"]["session"]["AllowFunnel"] = json!({"relay.demo.ts.net:443":true});
        assert!(!private(&config, origin, target));
        assert!(!empty(&config));
        assert!(!private(&Value::Null, origin, target));
    }
    #[test]
    fn proxy_policy_is_additional_to_browser_auth() {
        let mut h = HeaderMap::new();
        assert!(permits(&h, None, true));
        assert!(!permits(&h, Some(OWNER), true));
        h.insert("x-forwarded-proto", "https".parse().unwrap());
        assert!(!permits(&h, None, false));
        h.insert("tailscale-user-login", OWNER.parse().unwrap());
        assert!(permits(&h, Some(OWNER), true));
        assert!(!permits(&h, Some("another@example.test"), true));
        h.insert("tailscale-funnel-request", "?1".parse().unwrap());
        assert!(!permits(&h, None, true));
        assert!(!permits(&h, Some(OWNER), true));
    }
}

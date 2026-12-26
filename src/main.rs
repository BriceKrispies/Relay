use axum::{
    Json, Router,
    body::Bytes,
    extract::{DefaultBodyLimit, Multipart, Path, Request, State},
    http::{HeaderMap, StatusCode as Code},
    middleware::{self, Next},
    response::{IntoResponse, Response, Sse, sse::Event},
    routing::{get, post},
};
use serde_json::{Value, json};
use std::{
    collections::HashSet,
    convert::Infallible,
    env, io,
    path::PathBuf,
    sync::{Arc, Mutex},
    time::{Duration, Instant},
};
use subtle::ConstantTimeEq;
use tokio::{
    fs,
    io::{AsyncBufReadExt, AsyncWriteExt, BufReader},
    time::sleep,
};
use uuid::Uuid;
mod agent;
mod auth;
mod gateway;
mod history;
mod phone;
mod vault;
mod worker;
type App = Arc<Server>;
struct Server {
    phone_login: Option<String>,
    root: PathBuf,
    origin: String,
    auth: Mutex<Auth>,
    device: Mutex<auth::Device>,
    busy: Mutex<HashSet<String>>,
    listing: Listing,
}
struct Auth {
    pair: String,
    cookie: String,
    expires: Instant,
    active: Instant,
}
const LIMIT: usize = 16 * 1024 * 1024;
fn key() -> String {
    format!("{}{}", Uuid::new_v4().simple(), Uuid::new_v4().simple())
}
fn header<'a>(h: &'a HeaderMap, k: &str) -> &'a str {
    h.get(k).and_then(|v| v.to_str().ok()).unwrap_or("")
}
fn authorized(s: &Server, h: &HeaderMap) -> bool {
    let a = s.auth.lock().unwrap();
    a.pair.is_empty()
        && a.active.elapsed() < Duration::from_secs(1800)
        && Instant::now() < a.expires
        && header(h, "cookie")
            .split("; ")
            .any(|c| bool::from(c.as_bytes().ct_eq(a.cookie.as_bytes())))
}
async fn guard(State(s): State<App>, r: Request, next: Next) -> Response {
    let h = r.headers();
    let path = r.uri().path();
    if !phone::permits(h, s.phone_login.as_deref(), s.origin.starts_with("https:"))
        || header(h, "host") != s.origin.split_once("://").unwrap().1
        || (r.method() == "POST" && header(h, "origin") != s.origin)
        || !matches!(header(h, "sec-fetch-site"), "" | "same-origin" | "none")
    {
        return Code::FORBIDDEN.into_response();
    }
    if !matches!(
        path,
        "/" | "/style.css" | "/app.js" | "/favicon.ico" | "/pair" | "/finish" | "/mode"
    ) && !authorized(&s, h)
    {
        return Code::UNAUTHORIZED.into_response();
    }
    if path.starts_with("/sessions") {
        s.auth.lock().unwrap().active = Instant::now();
    }
    let mut out = next.run(r).await;
    if s.origin.starts_with("https:") {
        out.headers_mut().insert(
            "strict-transport-security",
            "max-age=31536000".parse().unwrap(),
        );
    }
    for (k, v) in [
        (
            "content-security-policy",
            "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; object-src 'none'; form-action 'none'",
        ),
        ("cache-control", "no-store"),
        ("x-content-type-options", "nosniff"),
        ("referrer-policy", "no-referrer"),
    ] {
        out.headers_mut().insert(k, v.parse().unwrap());
    }
    out
}
fn valid(id: &str) -> bool {
    Uuid::parse_str(id).is_ok_and(|u| u.to_string() == id)
}
fn dir(s: &Server, id: &str) -> Result<PathBuf, Code> {
    if !valid(id) {
        return Err(Code::BAD_REQUEST);
    }
    Ok(s.root.join(id))
}
fn err(e: io::Error) -> Code {
    eprintln!("{e}");
    Code::INTERNAL_SERVER_ERROR
}
async fn create(State(s): State<App>, provider: String) -> Result<String, Code> {
    if !matches!(provider.as_str(), "codex" | "claude") {
        return Err(Code::BAD_REQUEST);
    }
    let id = Uuid::new_v4().to_string();
    let p = dir(&s, &id)?;
    fs::create_dir(&p).await.map_err(err)?;
    for name in ["files"] {
        fs::create_dir(p.join(name)).await.map_err(err)?;
    }
    fs::write(p.join("events"), "").await.map_err(err)?;
    vault::save(&p.join("provider"), provider.as_bytes()).map_err(err)?;
    s.listing.invalidate();
    Ok(id)
}
// The vault has one writer. Share one encoded response across idle reads.
// Replacing the cell keeps an older in-flight scan from publishing into a
// newer generation. A live turn changes event times, so always rescan then.
#[derive(Default)]
struct Listing(Mutex<Arc<tokio::sync::OnceCell<Bytes>>>);
impl Listing {
    fn invalidate(&self) {
        *self.0.lock().unwrap() = Default::default();
    }
    fn expire(&self, generation: &Arc<tokio::sync::OnceCell<Bytes>>) {
        let mut current = self.0.lock().unwrap();
        if Arc::ptr_eq(&current, generation) {
            *current = Default::default();
        }
    }
    fn snapshot(&self) -> Arc<tokio::sync::OnceCell<Bytes>> {
        self.0.lock().unwrap().clone()
    }
}

async fn list(State(s): State<App>) -> Result<Response, Code> {
    let snapshot = s.listing.snapshot();
    let idle = s.busy.lock().unwrap().is_empty();
    let bytes = if idle {
        snapshot
            .get_or_try_init(|| async {
                let bytes = scan(s.clone()).await?;
                // Expire decrypted titles even if the user simply closes the tab.
                let server = Arc::downgrade(&s);
                let generation = Arc::downgrade(&snapshot);
                tokio::spawn(async move {
                    sleep(Duration::from_secs(30)).await;
                    if let (Some(server), Some(generation)) =
                        (server.upgrade(), generation.upgrade())
                    {
                        server.listing.expire(&generation);
                    }
                });
                Ok::<_, Code>(bytes)
            })
            .await?
            .clone()
    } else {
        scan(s).await?
    };
    Ok((
        [(axum::http::header::CONTENT_TYPE, "application/json")],
        bytes,
    )
        .into_response())
}

async fn scan(s: App) -> Result<Bytes, Code> {
    static SCANS: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(2);
    let permit = SCANS
        .acquire()
        .await
        .map_err(|_| Code::SERVICE_UNAVAILABLE)?;
    tokio::task::spawn_blocking(move || {
        let _permit = permit;
        list_sessions(&s)
    })
    .await
    .map_err(|_| Code::INTERNAL_SERVER_ERROR)?
}
fn list_sessions(s: &Server) -> Result<Bytes, Code> {
    let mut rows = vec![];
    let d = std::fs::read_dir(&s.root).map_err(err)?;
    for e in d {
        let e = e.map_err(err)?;
        let id = e.file_name().to_string_lossy().into_owned();
        if !valid(&id) {
            continue;
        }
        let p = e.path();
        if !p.join("provider").exists() {
            continue;
        }
        let provider = vault::string(&p.join("provider")).map_err(err)?;
        let title = if p.join("title").exists() {
            vault::string(&p.join("title")).map_err(err)?
        } else {
            String::new()
        };
        let time = std::fs::metadata(p.join("events"))
            .map_err(err)?
            .modified()
            .map_err(err)?
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap_or_default()
            .as_millis() as u64;
        rows.push(json!({"id":id,"provider":provider,"title":title,"time":time,"archive":p.join("archive").exists(),"busy":s.busy.lock().unwrap().contains(&id)}));
    }
    rows.sort_by_key(|v| std::cmp::Reverse(v["time"].as_u64()));
    let data = serde_json::to_vec(&rows).map_err(|_| Code::INTERNAL_SERVER_ERROR)?;
    Ok(Bytes::from_owner(zeroize::Zeroizing::new(data)))
}
async fn append(p: &std::path::Path, event: Value) -> io::Result<()> {
    let mut f = fs::OpenOptions::new()
        .append(true)
        .open(p.join("events"))
        .await?;
    let path = p.join("events");
    let offset = f.metadata().await?.len();
    let line = vault::record(&path, offset, &event.to_string())?;
    f.write_all(line.as_bytes()).await?;
    f.flush().await?;
    if event["role"] != "delta" {
        f.sync_data().await?;
    }
    Ok(())
}
struct Turn(App, String);
impl Drop for Turn {
    fn drop(&mut self) {
        let mut busy = self.0.busy.lock().unwrap();
        busy.remove(&self.1);
        self.0.listing.invalidate();
    }
}
fn safe(name: &str) -> bool {
    !name.is_empty()
        && name.len() <= 120
        && !name.starts_with('.')
        && !name.ends_with(['.', ' '])
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_.- ".contains(&b))
        && !matches!(
            name.split('.')
                .next()
                .unwrap()
                .trim()
                .to_ascii_uppercase()
                .as_str(),
            "CON" | "PRN" | "AUX" | "NUL" | "CLOCK$"
        )
        && !["COM", "LPT"].iter().any(|x| {
            name.to_ascii_uppercase().starts_with(x)
                && name.as_bytes().get(3).is_some_and(u8::is_ascii_digit)
        })
}
async fn send(
    State(s): State<App>,
    Path(id): Path<String>,
    mut data: Multipart,
) -> Result<Code, Code> {
    let p = dir(&s, &id)?;
    {
        let mut running = s.busy.lock().unwrap();
        if running.len() >= 4 {
            return Err(Code::TOO_MANY_REQUESTS);
        }
        if !running.insert(id.clone()) {
            return Err(Code::CONFLICT);
        }
    }
    s.listing.invalidate();
    let turn = Turn(s, id);
    if p.join("archive").exists() {
        return Err(Code::CONFLICT);
    }
    let mut text = None;
    let mut uploads = vec![];
    while let Some(field) = data.next_field().await.map_err(|_| Code::BAD_REQUEST)? {
        if field.name() == Some("prompt") {
            if text.is_some() || field.file_name().is_some() {
                return Err(Code::BAD_REQUEST);
            }
            let bytes = field.bytes().await.map_err(|_| Code::BAD_REQUEST)?;
            text = Some(String::from_utf8(bytes.to_vec()).map_err(|_| Code::BAD_REQUEST)?);
        } else if field.name() == Some("file") {
            let name = field.file_name().ok_or(Code::BAD_REQUEST)?;
            if uploads.len() >= 8 || name.len() > 87 || !safe(name) {
                return Err(Code::BAD_REQUEST);
            }
            uploads.push((
                format!("{}-{}", Uuid::new_v4().simple(), name),
                field.bytes().await.map_err(|_| Code::PAYLOAD_TOO_LARGE)?,
            ));
        } else {
            return Err(Code::BAD_REQUEST);
        }
    }
    let text = text.ok_or(Code::BAD_REQUEST)?;
    if text.len() > 64000 || text.trim().is_empty() {
        return Err(Code::BAD_REQUEST);
    }
    let mut files = vec![];
    for (name, bytes) in uploads {
        vault::save_file(&p, &name, &bytes).map_err(err)?;
        files.push(name);
    }
    if !p.join("title").exists() {
        vault::save(
            &p.join("title"),
            text.chars().take(52).collect::<String>().as_bytes(),
        )
        .map_err(err)?;
    }
    append(&p, json!({"role":"user","text":text,"files":files}))
        .await
        .map_err(err)?;
    tokio::spawn(async move {
        let result =
            tokio::time::timeout(Duration::from_secs(900), agent::run(&p, text, files)).await;
        let message = match result {
            Ok(Ok(())) => "",
            Ok(Err(e)) => {
                eprintln!("Agent: {e}");
                "Turn failed. Check Docker, the worker image, provider credentials and workspace limits."
            }
            Err(_) => "Turn timed out.",
        };
        if let Err(e) = append(&p, json!({"role":"end","text":message})).await {
            err(e);
        }
        drop(turn);
    });
    Ok(Code::ACCEPTED)
}
async fn events(
    State(s): State<App>,
    Path(id): Path<String>,
    h: HeaderMap,
) -> Result<Response, Code> {
    let p = dir(&s, &id)?;
    let mut f = BufReader::new(
        fs::File::open(p.join("events"))
            .await
            .map_err(|_| Code::NOT_FOUND)?,
    );
    let skip = header(&h, "last-event-id").parse::<usize>().unwrap_or(0);
    let stream = async_stream::stream! {
        let mut offset=0u64;
        let mut n = 0;
        let mut line = String::new();
        let mut state = None;
        while authorized(&s, &h) {
            match f.read_line(&mut line).await {
                Ok(0) => {
                    let now = s.busy.lock().unwrap().contains(&id);
                    // A short turn can start and finish between two polls.
                    if state != Some((now, n)) {
                        state = Some((now, n));
                        yield Ok::<_, Infallible>(Event::default().event("state").data(now.to_string()));
                    }
                    sleep(Duration::from_millis(160)).await;
                }
                Ok(_) if line.ends_with('\n') => {
                    n += 1;
                    if n > skip {
                        let Ok(message)=vault::decode(&p.join("events"),offset,&line) else {
                        yield Ok(Event::default().event("corrupt").data("1"));return
                        };
                        yield Ok(Event::default().id(n.to_string()).data(message));
                    }
                    offset+=line.len() as u64;
                    line.clear();
                }
                Ok(_) => (),
                Err(_) => break,
            }
        }
        yield Ok(Event::default().event("expired").data("1"));
    };
    Ok(Sse::new(stream)
        .keep_alive(Default::default())
        .into_response())
}
async fn download(
    State(s): State<App>,
    Path((id, name)): Path<(String, String)>,
) -> Result<Response, Code> {
    let path = dir(&s, &id)?;
    let (filename, bytes) = tokio::task::spawn_blocking(move || vault::read_file(&path, &name))
        .await
        .map_err(|_| Code::INTERNAL_SERVER_ERROR)?
        .map_err(|_| Code::NOT_FOUND)?;
    Ok((
        [
            ("content-type", "application/octet-stream".to_string()),
            (
                "content-disposition",
                format!("attachment; filename=\"{}\"", filename),
            ),
        ],
        bytes,
    )
        .into_response())
}
// Internal entry points are only for the immutable guest system image.
// A native invocation must never select a non-loopback interface by mistake.
fn check_guest(exe: &std::path::Path) -> io::Result<()> {
    if cfg!(target_os = "linux")
        && exe == std::path::Path::new("/system/bin/relay")
        && std::path::Path::new("/guest-init").is_file()
        && std::fs::read_to_string("/sys/block/vda/ro").is_ok_and(|v| v.trim() == "1")
    {
        Ok(())
    } else {
        Err(io::Error::other(
            "VM mode requires the dedicated guest image",
        ))
    }
}

#[tokio::main]
async fn main() -> io::Result<()> {
    let args: Vec<_> = env::args()
        .skip(1)
        .filter(|v| v != "--password-stdin")
        .collect();
    if args == ["vm-serve"] {
        return phone::vm_serve().await;
    }
    let guest = args == ["vm-guest"];
    let in_vm = guest || args == ["vm-local"];
    if in_vm {
        check_guest(env::current_exe()?.as_path())?;
    }
    let passkey = args == ["phone", "--passkey"];
    let managed = passkey || args == ["phone"];
    if args == ["phone-check"] {
        let a = phone::check().await?;
        println!(
            "Tailscale ready for {}. No existing Serve routes. No listener started.",
            a.origin
        );
        println!("Check your tailnet policy separately. Allow only your phone on TCP 443.");
        return Ok(());
    }
    if args.first().is_some_and(|a| a == "phone") && !managed {
        return Err(io::Error::other("Usage: relay phone [--passkey]"));
    }
    if passkey && env::var_os("RELAY_AUTH").is_some_and(|v| v != "passkey") {
        return Err(io::Error::other(
            "Explicit RELAY_AUTH conflicts with --passkey.",
        ));
    }
    let account = if managed {
        Some(phone::check().await?)
    } else {
        None
    };
    let origin = account
        .as_ref()
        .map(|a| a.origin.clone())
        .unwrap_or_else(|| env::var("RELAY_ORIGIN").unwrap_or("http://localhost:8787".into()));
    let tls = origin.starts_with("https://");
    if !(origin == "http://localhost:8787"
        || tls
            && origin.ends_with(".ts.net")
            && origin[8..]
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b".-".contains(&b)))
    {
        return Err(io::Error::other(
            "RELAY_ORIGIN must be http://localhost:8787 or the HTTPS .ts.net origin without trailing slash",
        ));
    }
    let guest_login = if guest {
        Some(
            env::var("RELAY_VM_LOGIN")
                .ok()
                .filter(|s| tls && !s.is_empty() && s.bytes().all(|b| b.is_ascii_graphic()))
                .ok_or_else(|| io::Error::other("Managed guest requires HTTPS and an account"))?,
        )
    } else {
        None
    };
    let root = PathBuf::from(env::var_os("RELAY_DATA").unwrap_or_else(|| "relay-vault".into()));
    #[cfg(unix)]
    {
        let mut builder = fs::DirBuilder::new();
        builder.recursive(true).mode(0o700).create(&root).await?;
    }
    #[cfg(not(unix))]
    fs::create_dir_all(&root).await?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        if fs::metadata(&root).await?.permissions().mode() & 0o077 != 0 {
            return Err(io::Error::other(
                "Use a private Relay data folder with mode 0700",
            ));
        }
    }
    let root = root.canonicalize()?;
    let lock = std::fs::OpenOptions::new()
        .create(true)
        .truncate(false)
        .write(true)
        .open(root.with_extension("relay-lock"))?;
    lock.try_lock()
        .map_err(|_| io::Error::other("Vault is already in use"))?;
    vault::unlock(&root)?;
    if !managed && !in_vm && !args.is_empty() {
        return history::command(&root, &args).await;
    }
    let device = auth::Device::load(&root, &origin, passkey)?;
    // QEMU already forwards only host loopback to this private guest NIC.
    // Avoid starting nc and a shell for every request under CPU emulation.
    let addr = if in_vm {
        (std::net::Ipv4Addr::new(10, 0, 2, 15), 8788)
    } else {
        (
            std::net::Ipv4Addr::LOCALHOST,
            if managed { 0 } else { 8787 },
        )
    };
    let listener = tokio::net::TcpListener::bind(addr).await?;
    let route = if let Some(a) = &account {
        let route = phone::Route::start(a, listener.local_addr()?.port()).await?;
        eprintln!(
            "Private Tailscale Serve verified. Use the same personal account on your phone. Press Ctrl+C to stop."
        );
        Some(route)
    } else {
        None
    };
    let pair = if device.enrolled() {
        String::new()
    } else {
        key()
    };
    if guest {
        println!("RELAY_PHONE_READY");
    }
    println!("Open {origin}");
    if pair.is_empty() {
        println!("Unlock with registered key")
    } else {
        println!("Enroll within 5 minutes: {pair}")
    }
    let s = Arc::new(Server {
        phone_login: account.map(|a| a.login).or(guest_login),
        origin,
        root,
        device: Mutex::new(device),
        busy: Default::default(),
        listing: Listing::default(),
        auth: Mutex::new(Auth {
            pair,
            cookie: format!("{}relay={}", if tls { "__Host-" } else { "" }, key()),
            expires: Instant::now() + Duration::from_secs(300),
            active: Instant::now(),
        }),
    });
    let app = Router::new()
        .route(
            "/",
            get(|| async { axum::response::Html(include_str!("../web/index.html")) }),
        )
        .route(
            "/style.css",
            get(|| async {
                (
                    [("content-type", "text/css")],
                    include_str!("../web/style.css"),
                )
            }),
        )
        .route(
            "/app.js",
            get(|| async {
                (
                    [("content-type", "text/javascript")],
                    include_str!("../web/app.js"),
                )
            }),
        )
        .route("/favicon.ico", get(|| async { Code::NO_CONTENT }))
        .route("/mode", get(auth::mode))
        .route("/pair", post(auth::begin).layer(DefaultBodyLimit::max(256)))
        .route(
            "/finish",
            post(auth::finish).layer(DefaultBodyLimit::max(65536)),
        )
        .route(
            "/logout",
            post(|State(s): State<App>| async move {
                s.auth.lock().unwrap().expires = Instant::now();
                s.listing.invalidate();
                Code::NO_CONTENT
            }),
        )
        .route("/sessions", get(list).post(create))
        .route("/sessions/{id}/fork", post(history::fork))
        .route("/sessions/{id}", get(events).post(send))
        .route("/sessions/{id}/{name}", get(download))
        .layer(DefaultBodyLimit::max(LIMIT))
        .layer(middleware::from_fn_with_state(s.clone(), guard))
        .with_state(s);
    let server = axum::serve(listener, app);
    if let Some(route) = route {
        tokio::select! {
            result=route.supervise()=>result,
            result=server=>result,
        }
    } else {
        server.await
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn reject_native_guest_mode() {
        assert!(check_guest(std::path::Path::new("/usr/bin/relay")).is_err());
    }

    #[tokio::test]
    async fn listing_generations() {
        let listing = Listing::default();
        let old = listing.snapshot();
        listing.invalidate();
        let current = listing.snapshot();
        old.set(Bytes::from_static(b"old")).unwrap();
        assert!(current.get().is_none());
        let load = || async { Ok::<_, Code>(Bytes::from_static(b"new")) };
        let (a, b) = tokio::join!(biased; current.get_or_try_init(load), current.get_or_try_init(|| async { Err(Code::CONFLICT) }));
        assert_eq!(a.unwrap(), b.unwrap());
        listing.expire(&old);
        assert!(listing.snapshot().initialized());
        listing.expire(&current);
        assert!(!listing.snapshot().initialized());
    }

    #[test]
    fn portable_names() {
        for name in ["report 12.csv", "image-3.png", "notes_v2.md"] {
            assert!(safe(name));
        }
        for name in [
            "",
            "dir/file",
            "dir\\file",
            "con.txt",
            ".hidden",
            "a:stream",
            "NUL",
            "trailing.",
            "COM1.log",
        ] {
            assert!(!safe(name));
        }
    }
    #[test]
    fn id_roundtrip() {
        assert!(valid(&Uuid::new_v4().to_string()));
        assert!(!valid("workspace"));
        assert!(!valid(&Uuid::new_v4().simple().to_string()));
    }
}

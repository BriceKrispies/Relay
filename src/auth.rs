use super::*;
use std::collections::HashMap;
use webauthn_rs::prelude::*;

enum Ceremony {
    Enroll(PasskeyRegistration),
    Hardware(AttestedPasskeyRegistration),
    Login(PasskeyAuthentication),
}
pub struct Device {
    wa: Webauthn,
    ca: Option<AttestationCaList>,
    policy: String,
    credential: Option<Passkey>,
    counter: u32,
    pending: HashMap<String, (Instant, Ceremony)>,
    window: Instant,
    attempts: u32,
}
fn invalid() -> io::Error {
    io::Error::other(
        "Invalid WebAuthn configuration or credential. Verify the origin and hardware policy.",
    )
}
impl Device {
    pub fn load(root: &std::path::Path, origin: &str, passkey: bool) -> io::Result<Self> {
        let url = Url::parse(origin).map_err(|_| invalid())?;
        let wa = WebauthnBuilder::new(url.domain().ok_or_else(invalid)?, &url)
            .map_err(|_| invalid())?
            .rp_name("Relay")
            .build()
            .map_err(|_| invalid())?;
        let configured = env::var("RELAY_AUTH");
        let mode = if passkey {
            Ok("passkey")
        } else {
            configured.as_deref()
        };
        let (ca, policy) = match mode {
            Ok("passkey") => (None, format!("{origin}:passkey")),
            Ok("hardware") | Err(_) => {
                let pem=std::fs::read(env::var_os("RELAY_ATTESTATION_CA").ok_or_else(||io::Error::other("Set RELAY_ATTESTATION_CA and RELAY_AAGUID for hardware mode, or explicitly select RELAY_AUTH=passkey"))?)?;
                let guid = Uuid::parse_str(&env::var("RELAY_AAGUID").unwrap_or_default())
                    .map_err(|_| invalid())?;
                let mut ca = AttestationCaListBuilder::new();
                ca.insert_device_pem(&pem, guid, "Relay key".into(), Default::default())
                    .map_err(|_| invalid())?;
                (
                    Some(ca.build()),
                    format!(
                        "{origin}:{guid}:{}",
                        String::from_utf8(pem).map_err(|_| invalid())?
                    ),
                )
            }
            _ => return Err(invalid()),
        };
        let path = root.join("device");
        let (credential, counter) = if path.exists() {
            let (old, cred, count): (String, Passkey, u32) =
                serde_json::from_slice(&vault::read(&path)?)?;
            if old != policy {
                return Err(invalid());
            }
            (Some(cred), count)
        } else {
            (None, 0)
        };
        Ok(Self {
            wa,
            ca,
            policy,
            credential,
            counter,
            pending: HashMap::new(),
            window: Instant::now(),
            attempts: 0,
        })
    }
    pub fn enrolled(&self) -> bool {
        self.credential.is_some()
    }
    fn store(&mut self, s: &Server, cred: Passkey, counter: u32) -> Result<(), Code> {
        vault::save(
            &s.root.join("device"),
            &serde_json::to_vec(&(&self.policy, &cred, counter))
                .map_err(|_| Code::INTERNAL_SERVER_ERROR)?,
        )
        .map_err(err)?;
        self.credential = Some(cred);
        self.counter = counter;
        self.pending.clear();
        Ok(())
    }
}
pub async fn mode(State(s): State<App>) -> Json<Value> {
    let d = s.device.lock().unwrap();
    Json(json!({"enroll":!d.enrolled(),"hardware":d.ca.is_some()}))
}
pub async fn begin(State(s): State<App>, input: String) -> Result<Json<Value>, Code> {
    let mut d = s.device.lock().unwrap();
    if d.window.elapsed() > Duration::from_secs(60) {
        d.attempts = 0;
        d.window = Instant::now()
    }
    if d.attempts >= 15 {
        return Err(Code::TOO_MANY_REQUESTS);
    }
    d.attempts += 1;
    let (options, state) = if let Some(cred) = &d.credential {
        let (o, c) =
            d.wa.start_passkey_authentication(std::slice::from_ref(cred))
                .map_err(|_| Code::UNAUTHORIZED)?;
        (json!(o), Ceremony::Login(c))
    } else {
        let a = s.auth.lock().unwrap();
        if a.pair.is_empty()
            || Instant::now() >= a.expires
            || !bool::from(a.pair.as_bytes().ct_eq(input.trim().as_bytes()))
        {
            return Err(Code::UNAUTHORIZED);
        }
        if let Some(ca) = &d.ca {
            let (o, c) =
                d.wa.start_attested_passkey_registration(
                    Uuid::new_v4(),
                    "owner",
                    "Relay owner",
                    None,
                    ca.clone(),
                    None,
                )
                .map_err(|_| Code::UNAUTHORIZED)?;
            (json!(o), Ceremony::Hardware(c))
        } else {
            let (o, c) =
                d.wa.start_passkey_registration(Uuid::new_v4(), "owner", "Relay owner", None)
                    .map_err(|_| Code::UNAUTHORIZED)?;
            (json!(o), Ceremony::Enroll(c))
        }
    };
    let token = key();
    d.pending.retain(|_, (expiry, _)| *expiry > Instant::now());
    d.pending.insert(
        token.clone(),
        (Instant::now() + Duration::from_secs(120), state),
    );
    Ok(Json(
        json!({"token":token,"options":options,"enroll":!d.enrolled()}),
    ))
}
pub async fn finish(State(s): State<App>, Json(mut v): Json<Value>) -> Result<Response, Code> {
    let mut d = s.device.lock().unwrap();
    let denied = Code::UNAUTHORIZED;
    let (expiry, state) = d
        .pending
        .remove(v["token"].as_str().ok_or(denied)?)
        .ok_or(denied)?;
    if expiry <= Instant::now() {
        return Err(denied);
    }
    let data = v["credential"].take();
    let cred = match state {
        Ceremony::Login(state) => {
            let response = serde_json::from_value(data).map_err(|_| denied)?;
            let verified =
                d.wa.finish_passkey_authentication(&response, &state)
                    .map_err(|_| denied)?;
            if !verified.user_verified()
                || (d.ca.is_some() && verified.backup_eligible())
                || (d.counter > 0 && verified.counter() <= d.counter)
            {
                return Err(denied);
            }
            let mut cred = d.credential.clone().ok_or(denied)?;
            cred.update_credential(&verified);
            d.store(&s, cred, verified.counter())?;
            let mut a = s.auth.lock().unwrap();
            let tls = s.origin.starts_with("https:");
            a.cookie = format!("{}relay={}", if tls { "__Host-" } else { "" }, key());
            a.active = Instant::now();
            a.expires = Instant::now() + Duration::from_secs(8 * 3600);
            let secure = if tls { "; Secure" } else { "" };
            return Ok((
                [(
                    "set-cookie",
                    format!(
                        "{}; HttpOnly; SameSite=Strict; Path=/; Max-Age=28800{}",
                        a.cookie, secure
                    ),
                )],
                "ok",
            )
                .into_response());
        }
        Ceremony::Enroll(c) => {
            d.wa.finish_passkey_registration(&serde_json::from_value(data).map_err(|_| denied)?, &c)
                .map_err(|_| denied)?
        }
        Ceremony::Hardware(c) => {
            d.wa.finish_attested_passkey_registration(
                &serde_json::from_value(data).map_err(|_| denied)?,
                &c,
            )
            .map_err(|_| denied)?
            .into()
        }
    };
    let mut a = s.auth.lock().unwrap();
    if a.expires <= Instant::now() || a.pair.is_empty() || d.enrolled() {
        return Err(denied);
    }
    d.store(&s, cred, 0)?;
    a.pair.clear();
    a.expires = Instant::now();
    Ok("enrolled".into_response())
}

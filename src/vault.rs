//! Versioned authenticated storage. Record identity includes its vault-relative path.
use argon2::{Algorithm, Argon2, Params, Version};
use base64::{Engine, engine::general_purpose::STANDARD};
use chacha20poly1305::{
    KeyInit, XChaCha20Poly1305, XNonce,
    aead::{Aead, OsRng, Payload, rand_core::RngCore},
};
use std::{
    fs,
    io::{self, Write},
    path::{Path, PathBuf},
    sync::OnceLock,
};
use zeroize::Zeroizing;

struct Vault {
    root: PathBuf,
    cipher: XChaCha20Poly1305,
}
static VAULT: OnceLock<Vault> = OnceLock::new();
fn failed() -> io::Error {
    io::Error::other("Vault authentication failed. Check passphrase and data integrity.")
}
fn atomic(path: &Path, bytes: &[u8]) -> io::Result<()> {
    let mut tmp = tempfile::NamedTempFile::new_in(path.parent().unwrap())?;
    tmp.write_all(bytes)?;
    tmp.as_file().sync_all()?;
    tmp.persist(path)?;
    Ok(())
}
pub fn unlock(root: &Path) -> io::Result<()> {
    let header = root.join("vault-v2");
    let new = !header.exists();
    if new && fs::read_dir(root)?.next().is_some() {
        return Err(io::Error::other(
            "Choose an empty data directory or an existing v2 vault. Use import for legacy data.",
        ));
    }
    let password = Zeroizing::new(if std::env::args().any(|v| v == "--password-stdin") {
        let mut s = String::new();
        io::stdin().read_line(&mut s)?;
        s.truncate(s.trim_end_matches(['\r', '\n']).len());
        s
    } else {
        let pass = rpassword::prompt_password(if new {
            "New vault passphrase: "
        } else {
            "Vault passphrase: "
        })?;
        if new && pass != *Zeroizing::new(rpassword::prompt_password("Confirm passphrase: ")?) {
            return Err(io::Error::other("Passphrases differ"));
        }
        pass
    });
    if password.len() < 16 {
        return Err(io::Error::other(
            "Use a unique passphrase of at least 16 bytes",
        ));
    }
    let mut salt = [0u8; 16];
    let stored = if new {
        OsRng.fill_bytes(&mut salt);
        vec![]
    } else {
        let bytes = fs::read(&header)?;
        salt.copy_from_slice(bytes.get(..16).ok_or_else(failed)?);
        bytes
    };
    let mut key = Zeroizing::new([0u8; 32]);
    Argon2::new(
        Algorithm::Argon2id,
        Version::V0x13,
        Params::new(65536, 3, 1, None).map_err(|_| failed())?,
    )
    .hash_password_into(password.as_bytes(), &salt, key.as_mut())
    .map_err(|_| failed())?;
    let v = Vault {
        root: root.to_owned(),
        cipher: XChaCha20Poly1305::new((&*key).into()),
    };
    if new {
        let mut bytes = salt.to_vec();
        bytes.extend(v.seal(b"relay-v2", b"vault")?);
        atomic(&header, &bytes)?
    } else if v.open(b"relay-v2", &stored[16..])? != b"vault" {
        return Err(failed());
    }
    VAULT.set(v).map_err(|_| failed())
}
impl Vault {
    fn seal(&self, aad: &[u8], msg: &[u8]) -> io::Result<Vec<u8>> {
        let mut nonce = [0; 24];
        OsRng.fill_bytes(&mut nonce);
        let mut data = nonce.to_vec();
        data.extend(
            self.cipher
                .encrypt(XNonce::from_slice(&nonce), Payload { msg, aad })
                .map_err(|_| failed())?,
        );
        Ok(data)
    }
    fn open(&self, aad: &[u8], data: &[u8]) -> io::Result<Vec<u8>> {
        let nonce = data.get(..24).ok_or_else(failed)?;
        self.cipher
            .decrypt(
                XNonce::from_slice(nonce),
                Payload {
                    msg: &data[24..],
                    aad,
                },
            )
            .map_err(|_| failed())
    }
    fn label(&self, path: &Path) -> String {
        path.strip_prefix(&self.root)
            .expect("vault path")
            .to_str()
            .expect("utf8")
            .replace('\\', "/")
    }
}
fn vault() -> &'static Vault {
    VAULT.get().expect("vault unlocked")
}
pub fn save(path: &Path, msg: &[u8]) -> io::Result<()> {
    let v = vault();
    atomic(path, &v.seal(v.label(path).as_bytes(), msg)?)
}
pub fn read(path: &Path) -> io::Result<Vec<u8>> {
    let v = vault();
    v.open(v.label(path).as_bytes(), &fs::read(path)?)
}
pub fn string(path: &Path) -> io::Result<String> {
    String::from_utf8(read(path)?).map_err(|_| failed())
}
pub fn record(path: &Path, offset: u64, message: &str) -> io::Result<String> {
    let v = vault();
    let label = format!("{}:{offset}", v.label(path));
    Ok(STANDARD.encode(v.seal(label.as_bytes(), message.as_bytes())?) + "\n")
}
pub fn decode(path: &Path, offset: u64, line: &str) -> io::Result<String> {
    let v = vault();
    let label = format!("{}:{offset}", v.label(path));
    String::from_utf8(v.open(
        label.as_bytes(),
        &STANDARD.decode(line.trim_end()).map_err(|_| failed())?,
    )?)
    .map_err(|_| failed())
}
pub fn attachment(p: &Path, name: &str) -> io::Result<PathBuf> {
    let (id, base) = name.split_once('-').ok_or_else(failed)?;
    if id.len() != 32 || !id.bytes().all(|v| v.is_ascii_hexdigit()) || !super::safe(base) {
        return Err(failed());
    }
    Ok(p.join("files").join(id))
}
pub fn save_file(p: &Path, name: &str, msg: &[u8]) -> io::Result<()> {
    let path = attachment(p, name)?;
    let mut data = name.as_bytes()[33..].to_vec();
    data.push(0);
    data.extend_from_slice(msg);
    save(&path, &data)
}
pub fn read_file(p: &Path, id: &str) -> io::Result<(String, Vec<u8>)> {
    if id.len() != 32 || !id.bytes().all(|x| x.is_ascii_hexdigit()) {
        return Err(failed());
    }
    let bytes = read(&p.join("files").join(id))?;
    let split = bytes.iter().position(|x| *x == 0).ok_or_else(failed)?;
    let name = std::str::from_utf8(&bytes[..split]).map_err(|_| failed())?;
    if !super::safe(name) {
        return Err(failed());
    }
    Ok((name.to_owned(), bytes[split + 1..].to_vec()))
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn roundtrip() {
        let v = Vault {
            root: ".".into(),
            cipher: XChaCha20Poly1305::new(&XChaCha20Poly1305::generate_key(&mut OsRng)),
        };
        let data = v.seal(b"title", b"example").unwrap();
        assert_eq!(v.open(b"title", &data).unwrap(), b"example");
    }
}

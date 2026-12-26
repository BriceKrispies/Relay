//! A worker can request inference for its own provider. No worker URL, HTTP
//! headers, authorization data, proxy configuration or redirects are followed.
use base64::{Engine, engine::general_purpose::STANDARD};
use reqwest::{Client, header::HeaderValue, redirect::Policy};
use serde_json::{Value, json};
use std::{env, io, time::Duration};
use tokio::{io::AsyncWriteExt, process::ChildStdin};
use zeroize::Zeroizing;
const MAX_BODY: usize = 24 * 1024 * 1024;
const MAX_OUTPUT: usize = 64 * 1024 * 1024;
pub struct Gateway {
    client: Client,
    codex: bool,
    id: u32,
    remaining: usize,
}
fn invalid() -> io::Error {
    io::Error::other("Invalid inference request")
}
impl Gateway {
    pub fn new(codex: bool) -> io::Result<Self> {
        let client = Client::builder()
            .redirect(Policy::none())
            .no_proxy()
            .https_only(!cfg!(feature = "test-provider"))
            .connect_timeout(Duration::from_secs(20))
            .timeout(Duration::from_secs(600))
            .build()
            .map_err(|_| io::Error::other("Provider TLS setup failed"))?;
        Ok(Self {
            client,
            codex,
            id: 0,
            remaining: MAX_OUTPUT,
        })
    }
    fn endpoint(&self) -> io::Result<(String, HeaderValue)> {
        let (path, host, variable) = if self.codex {
            ("/v1/responses", "api.openai.com", "CODEX_API_KEY")
        } else {
            ("/v1/messages", "api.anthropic.com", "ANTHROPIC_API_KEY")
        };
        #[cfg(not(feature = "test-provider"))]
        let (url, key) = (
            format!("https://{host}{path}"),
            Zeroizing::new(
                env::var(variable)
                    .map_err(|_| io::Error::other("Provider credential unavailable"))?,
            ),
        );
        #[cfg(feature = "test-provider")]
        let (url, key) = {
            let _ = (variable, host);
            let port = env::var("RELAY_TEST_PORT")
                .ok()
                .and_then(|v| v.parse::<u16>().ok())
                .ok_or_else(invalid)?;
            (
                format!("http://127.0.0.1:{port}{path}"),
                Zeroizing::new(format!("fixture-only-{variable}")),
            )
        };
        let mut header = if self.codex {
            let bearer = Zeroizing::new(format!("Bearer {}", key.as_str()));
            HeaderValue::from_str(&bearer)
        } else {
            HeaderValue::from_str(&key)
        }
        .map_err(|_| invalid())?;
        header.set_sensitive(true);
        Ok((url, header))
    }
    async fn send(&self, stdin: &mut ChildStdin, data: Value) -> io::Result<()> {
        let msg = json!({"id":self.id,"response":data});
        stdin.write_all(format!("{msg}\n").as_bytes()).await
    }
    pub async fn call(&mut self, stdin: &mut ChildStdin, call: &Value) -> io::Result<()> {
        self.id += 1;
        if self.id > 64 || call["id"] != self.id {
            return Err(invalid());
        }
        let body = call["body"].as_str().ok_or_else(invalid)?;
        if body.len() > MAX_BODY * 4 / 3 {
            return Err(invalid());
        }
        let payload = STANDARD.decode(body).map_err(|_| invalid())?;
        let parsed: Value = serde_json::from_slice(&payload).map_err(|_| invalid())?;
        if parsed["stream"] != true || !parsed["model"].is_string() {
            return Err(invalid());
        }
        let (url, secret) = self.endpoint()?;
        let mut request = self
            .client
            .post(url)
            .header("content-type", "application/json")
            .header("accept", "text/event-stream")
            .body(payload);
        if self.codex {
            request = request.header("authorization", secret)
        } else {
            request = request
                .header("x-api-key", secret)
                .header("anthropic-version", "2023-06-01");
            if let Some(beta) = call["beta"].as_str().filter(|s| {
                !s.is_empty()
                    && s.len() <= 1024
                    && s.bytes()
                        .all(|b| b.is_ascii_alphanumeric() || b",-_.".contains(&b))
            }) {
                request = request.header("anthropic-beta", beta);
            }
        }
        let mut response = request
            .send()
            .await
            .map_err(|_| io::Error::other("Provider connection failed"))?;
        if !response.status().is_success() {
            // Keep provider diagnostics and headers out of the worker.
            let status = response.status().as_u16();
            eprintln!("Provider returned HTTP {status}");
            return self
                .send(
                    stdin,
                    json!({"error":if (400..600).contains(&status){status}else{502}}),
                )
                .await;
        }
        while let Some(bytes) = response
            .chunk()
            .await
            .map_err(|_| io::Error::other("Provider stream interrupted"))?
        {
            self.remaining = self
                .remaining
                .checked_sub(bytes.len())
                .ok_or_else(invalid)?;
            for chunk in bytes.chunks(48 * 1024) {
                self.send(stdin, json!({"data":STANDARD.encode(chunk)}))
                    .await?
            }
        }
        self.send(stdin, json!({"end":true})).await
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[tokio::test]
    async fn two_distinct_provider_clients() {
        for codex in [true, false] {
            let gateway = Gateway::new(codex).unwrap();
            assert_eq!(gateway.codex, codex);
            assert_eq!(gateway.remaining, MAX_OUTPUT);
            assert_eq!(gateway.id, 0);
        }
    }
}

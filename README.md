# Relay 3.4.1

Relay is a Rust server with an embedded mobile web app. On your phone, switch between Codex and Claude Code, create sessions, browse old chats, send prompts and files, and download results. The host only listens on 127.0.0.1:8787. Remote access uses Tailscale Serve, HTTPS and WebAuthn. No phone SDK or app store is required.

**Use a new, private data directory.** The first Relay version used plaintext. This version uses an encrypted vault, a passkey or security key, and one disposable Linux container per turn. It can import the old data. Keep a backup and test recovery before using real projects. See [security boundaries](SECURITY.md) and [test results](VERIFICATION.md).

**Recommended deployment for sensitive work** — Build the worker below, then follow the [dedicated disposable VM guide](vm/README.md) on x86-64 Linux. Running the platform executable directly skips the VM boundary. The VM launcher uses the same origin and WebAuthn settings as the native server. Windows includes a native server for Docker Desktop. Only the Linux VM deployment has been exercised.

Relay 3 keeps the encrypted Relay 2 vault format. Back up the closed vault first. Review previously imported data and saved workspaces for secrets before resuming. Rotate keys that previous workers could access.

### Appearance and streaming in 3.4

Relay defaults to **Dark**. Choose **System** on the connection screen or in the session sidebar to follow your device’s theme, or choose **Light** for a fixed light theme. An explicit choice is saved locally in this browser when storage is available. On a small screen, open the session menu to switch agents, filter conversations or change appearance. Escape closes the menu.

This update uses semantic HTML, vanilla JavaScript and CSS cascade layers with shared color, spacing and typography tokens. It requires a modern browser with support for CSS `light-dark()`. The conversation pane has its own layout boundary. Relay batches history and combines rapid text updates once a reply grows long. See [performance and test results](VERIFICATION.md#relay-34-rendering-and-33-rerun) for the remaining limits.

### Conversation previews

Assistant replies now show fenced code with a Copy button, colored diffs, tables, quotes, lists and checkboxes. Partial replies stay readable during streaming. Formatting runs when a reply finishes. Very large replies fall back to plain text. Model output cannot embed active HTML or fetch remote images through the formatter.

These Chromium screenshots use synthetic conversations. The Rust code and benchmark discussion in the screenshots are sample chat content. See [verification](VERIFICATION.md) for measured results.

![Dark desktop conversation with code and an attachment](screenshots/dark-codex-desktop.png)

[Light desktop](screenshots/codex-desktop.png) · [Dark session picker](screenshots/dark-sessions.png)

| Codex on mobile | Claude Code on mobile |
| --- | --- |
| ![Rust snippet](screenshots/codex-412.png) | ![Claude Code table in dark mode](screenshots/dark-claude-412.png) |

[Session picker](screenshots/sessions.png) · [Diff](screenshots/diff-412.png) · [Live reply](screenshots/streaming-412.png) · [Error recovery](screenshots/recovery-412.png) · [Imported history](screenshots/archive-412.png)

### Changes in 3.2.1

The phone UI groups incoming history offscreen and skips intermediate scroll updates while it catches up. For measured replay times, frame gaps, input delays and the 3.2 VM rerun, see [verification results](VERIFICATION.md#relay-321-replay-profiling). The server configuration and vault format are unchanged.

## 1. Prepare the worker and server

Use a dedicated unprivileged account, an encrypted disk and a local Docker engine. Prefer rootless Docker on Linux. On Windows use Docker Desktop in Linux-container mode. Protect access to Docker as carefully as administrator access. Make sure the Docker CLI uses the intended local engine. The server never needs to mount a host directory in a worker.

If you downloaded a platform ZIP, the unsigned executable is already in target/release. Build the Docker worker and skip the Cargo build step. The Linux x86-64 release requires glibc 2.39 or newer and OpenSSL 3. The Windows x86-64 executable was cross-compiled. Use a modern Windows release and verify it in a disposable environment first.

For a source build, install current stable Rust. Linux builds need a C compiler, pkg-config and OpenSSL development headers. Windows builds use vendored OpenSSL and require the Rust target's C toolchain, Perl and Make. For MSVC install Visual Studio C++ Build Tools and Strawberry Perl, and use a Developer PowerShell. Build from the extracted relay folder.

```sh
docker build --pull -t relay-worker:1 worker
cargo build --release --locked
```

Both CLIs are pinned in worker/package-lock.json. The Dockerfile uses a pinned Node image. It prints each CLI version as the non-root runtime user. Use BuildKit. Rebuild periodically after reviewing updates. For a Linux build host whose Docker builder cannot reach npm, stage the packages with a trusted npm installation on Linux matching the worker architecture. This alternative reads worker/node_modules, so use only a fresh install from the included lockfile.

```sh
npm ci --prefix worker --no-audit --no-fund
docker build --build-arg PACKAGES=staged -t relay-worker:1 worker
```

Only the trusted server needs provider API credentials. Provide **CODEX_API_KEY** and **ANTHROPIC_API_KEY** to the server process through your local secret manager. You only need the one for each provider you plan to use. Use separate low-budget keys and set provider spending limits. No host CLI profile, subscription login, source checkout or local configuration is mounted. Provider API calls may incur separate fees. Browsing archives works without Docker or provider access.

Each worker gets loopback only. The Rust gateway adds credentials to streaming HTTPS requests for the selected provider. Codex uses gpt-5.4. Confirm model access before deployment. Direct network operations such as package downloads and git fetch are unavailable inside workers. The former RELAY_NETWORK option has no effect. See [gateway limits](SECURITY.md) for billing and data disclosure risks.

## 2. Choose an access mode

For a quick local check, use a disposable vault and passkey mode. Open **http://localhost:8787** in the same machine's browser. The exact hostname matters for WebAuthn. Local development uses an HTTP cookie that can also be sent to other localhost ports. Use the remote setup for daily access.

Linux:

```sh
RELAY_DATA="$HOME/.local/share/relay-check" RELAY_AUTH=passkey ./target/release/relay
```

PowerShell:

```powershell
$env:RELAY_DATA = Join-Path $env:LOCALAPPDATA 'RelayCheck'
$env:RELAY_AUTH = 'passkey'
.\target\release\relay.exe
```

For phone access:

1. Install Tailscale on both devices. Require MFA and device approval. Allow only the intended phone to reach TCP 443 on this computer. Check for other grants, including an existing allow-all policy. A separate tailnet helps keep the scope small.
2. Enable tailnet HTTPS. Run `tailscale serve --bg http://127.0.0.1:8787` and check `tailscale serve status`. Keep the hostname dedicated to Relay. Avoid Funnel, port forwarding, shared reverse proxies and public internet exposure. Certificate transparency can reveal the machine hostname.
3. Set RELAY_ORIGIN to that exact HTTPS origin without any trailing slash, path or port. Use a new vault if you previously tested on localhost. Each registration is tied to its origin and authentication policy.
4. Choose the authentication policy below. Start the server. Capture the one-time code directly from its private terminal. Open the HTTPS address on the phone, register within five minutes, then tap **Sign in** and verify again. A password manager, security key PIN, fingerprint or device unlock may appear depending on policy and device.
5. Confirm a second unpaired browser sees no sessions. Confirm a device excluded by your tailnet policy cannot reach the host. Bookmark the address or add it to your home screen.

### Authentication policy

**hardware** is the default. Obtain the trusted attestation root CA in PEM format and exact AAGUID for your FIDO2 authenticator through the manufacturer's verified documentation. Configure a PIN or biometric verification on that key. The key, phone and browser must support direct attestation and credential protection (credProtect). The server rejects untrusted registrations. Some mobile browsers withhold attestation, and many platform passkeys are synced. A physical NFC or USB security key may be needed.

**passkey** is an explicit compatibility option. It still requires WebAuthn user verification. Synced passkeys are accepted and there is no hardware provenance check. Set RELAY_AUTH to passkey and omit the two attestation variables. No password-only browser login is available in either mode.

Linux example for hardware mode, replacing all example values:

```sh
export RELAY_DATA="$HOME/.local/share/relay-vault"
export RELAY_ORIGIN="https://workstation.example-tailnet.ts.net"
export RELAY_AUTH=hardware
export RELAY_ATTESTATION_CA="$HOME/relay-key-root.pem"
export RELAY_AAGUID="<manufacturer AAGUID>"
./target/release/relay
```

Windows PowerShell example:

```powershell
$env:RELAY_DATA = Join-Path $env:LOCALAPPDATA 'RelayVault'
$env:RELAY_ORIGIN = 'https://workstation.example-tailnet.ts.net'
$env:RELAY_AUTH = 'hardware'
$env:RELAY_ATTESTATION_CA = Join-Path $HOME 'relay-key-root.pem'
$env:RELAY_AAGUID = '<manufacturer AAGUID>'
.\target\release\relay.exe
```

At the computer, enter a unique high-entropy vault passphrase of at least 16 bytes. Keep a recovery copy separately. Linux enforces private directory permissions. On Windows create the folder under a private user profile and check the NTFS ACL. The default location is ./relay-vault. Relay also needs write access to the parent directory for a lock file.

## 3. Bring in existing histories

Stop Relay, keep the same RELAY_DATA setting and use the same passphrase. Each command runs locally and reads only the specified file or directory tree. Import after the original CLI finishes its turn. You can supply a single JSONL transcript. Use the sessions folder rather than the global command history file.

```sh
./target/release/relay import codex "$HOME/.codex/sessions"
./target/release/relay import codex "$HOME/.codex/archived_sessions"
./target/release/relay import claude "$HOME/.claude/projects"
./target/release/relay import legacy /path/to/old/relay-data
```

```powershell
.\target\release\relay.exe import codex "$HOME\.codex\sessions"
.\target\release\relay.exe import claude "$HOME\.claude\projects"
.\target\release\relay.exe import legacy 'C:\path\to\old\relay-data'
```

Only run commands for folders you have. For customized CLI homes, substitute their paths. The importer deduplicates by provider and session ID. Rerunning extends an archive when the original messages are an exact prefix. Conflicting, malformed or unsupported native logs are skipped and counted. Native imports cover visible user and assistant text in supported JSONL schemas. They exclude hidden reasoning, tool payloads, sidechains and original host attachments. Legacy Relay imports can include archived uploads and downloads. The source files remain unchanged and may still be plaintext.

Restart the server, choose a provider and use **Filter sessions** to find the archive by title. Reading an archive does not call a provider. **Continue in a new session** creates a separate workspace. Sending its first prompt includes up to 48,000 bytes of recent whole messages as context. Review the source conversation before sending. This operation never reopens the original project or authorizes changes to its files.

## 4. Use and maintain Relay

- Choose **New session** or send a prompt to start. Codex streams activity and completed messages. Claude Code streams text deltas. Switching chats or reconnecting replays the saved conversation. Phone backgrounding can pause the connection while the turn continues.
- Attach up to eight files in a request under 16 MiB total. Use simple ASCII filenames up to 87 characters, with letters, digits, spaces, underscores, dots and hyphens. The provider sees local paths inside the worker. File understanding depends on the provider's tools.
- Ask explicitly for a downloadable file. Relay supplies a per-turn export prefix and captures up to eight matching regular files, each at most 16 MiB. A link in a message cannot read an arbitrary host path. Only download files you trust.
- Each successful turn saves regular workspace and CLI home files, up to 64 MiB and 8,192 files combined. Symlinks, empty directories and special files are omitted. The worker times out before 15 minutes. A failed turn keeps the last successful snapshot. Unsaved work can be lost. Up to four sessions can run concurrently.
- Disconnect revokes the browser session. Sign in again with the registered credential. One credential and one active browser session are supported. Login rotates the cookie. Restarting invalidates all cookies. Server-side session expiry is eight hours maximum and 30 minutes without a session API request. Active streams alone do not refresh the timer.
- To replace a lost key or change origin or policy, stop Relay, run `relay reset-device` using the executable path above, unlock the vault and restart with the new settings. Revoke access for the lost phone in Tailscale too. The reset only removes the WebAuthn enrollment.
- To back up, wait for turns to finish, stop Relay and copy the entire vault to protected storage. Test restoration into a separate private folder. Never run two copies of the same vault concurrently. There is no passphrase recovery service. To stop serving, stop Relay and on a dedicated setup run `tailscale serve --https=443 off`.

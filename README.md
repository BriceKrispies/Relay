# Relay 3.6.1

Relay is a Rust server with an embedded mobile web app. On your phone, switch between Codex and Claude Code, create sessions, browse old chats, send prompts and files, and download results. On the host, both the native server and the QEMU port forward bind only to IPv4 loopback. Phone mode uses a temporary local port and private Tailscale Serve with HTTPS and WebAuthn. No phone SDK or app store is required.

**Recommended on x86-64 Linux** — [Prepare the worker](#1-prepare-the-worker-and-server), complete the [one-time phone checks](#private-phone-setup) and [build the disposable VM](vm/README.md#build). Then run the following from the Relay folder with your provider credentials supplied by your secret manager.

```sh
python3 vm/run.py "$HOME/relay-vm" --phone --passkey
```

Open the printed private HTTPS URL on the phone. Register once and bookmark it. Wait for `RELAY_IMAGE_READY` before the first prompt. Ctrl+C stops the route and then the guest. Omit `--passkey` to use the default attested hardware policy with a configured security key. No router port forwarding, public DNS or inbound firewall exception is needed.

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

### Private phone setup

Both options are for one person with a dedicated Tailscale computer. Managed VM mode keeps the agent Docker daemon inside the disposable guest. Native mode uses the host Docker engine.

**One time**

1. Install Tailscale on the computer and phone. Sign in to the same personal account on both. Use untagged devices. Turn on MFA, device approval, MagicDNS and HTTPS certificates. Use a nonsensitive machine name, since certificate transparency can reveal it.
2. In the tailnet policy, allow only the intended phone to reach this computer on TCP 443. Check all grants and ACLs, including default allow-all rules. Another device signed in as you has the same login. Relay cannot verify your policy. Keep Funnel off, leave router ports closed and do not publish Relay through another proxy.
3. Run from a trusted, private folder with the official `tailscale` executable on PATH. Keep the VM vault disk (or native RELAY_DATA folder) private across launches and upgrades. Keep provider credentials in your local secret manager. Use a separate vault for localhost experiments.
4. Optional readiness check — run `./target/release/relay phone-check` or `.\target\release\relay.exe phone-check`. This checks local Tailscale identity, advertised HTTPS name and absence of existing Serve settings. It does not open a listener or vault, test permissions, or change network settings.

**Each time with the disposable VM**

Connect Tailscale on both devices. Run `python3 vm/run.py "$HOME/relay-vm" --phone --passkey` from the Relay folder. Use the matching host executable and VM bundle. [Upgrade and startup instructions](vm/README.md#automatic-phone-access) explain the one-time rebuild for older guests. No separate Serve command or RELAY_ORIGIN setting is required.

**Native alternative**

Connect Tailscale, then run one of these commands from the Relay folder. The explicit `--passkey` choice allows a phone passkey, including synced passkeys. For the stricter hardware policy, configure the attestation settings below and run `phone` without the flag.

Linux

```sh
RELAY_DATA="$HOME/.local/share/relay-vault" ./target/release/relay phone --passkey
```

Windows PowerShell

```powershell
$env:RELAY_DATA = Join-Path $env:LOCALAPPDATA 'RelayVault'
.\target\release\relay.exe phone --passkey
```

Unlock the vault locally. Open only the exact HTTPS address printed on your computer. Stop if the browser reports a certificate error. On first use, enter the one-time code from that terminal within five minutes, register and sign in. Save the address to your phone home screen. Subsequent launches use the same URL while the machine name stays unchanged. You do not need to set RELAY_ORIGIN or run a separate Serve command.

Press Ctrl+C in the launcher or native server after active turns finish. This stops its foreground Serve process. After a crash or forced shutdown check `tailscale serve status` and stop any leftover Relay route before restarting. Never reset unrelated routes. If you used the previous background setup, first verify the 443 mapping belongs exclusively to Relay and remove only that mapping using the Tailscale CLI. Phone mode refuses to replace any existing routes.

**Know what the checks cover.** Relay verifies a single private HTTPS route and checks its configuration every five seconds. This is a local configuration check. A signed-in physical phone and real tailnet were unavailable in the test environment. See [security boundaries](SECURITY.md#private-phone-mode) before relying on this setup.

**First-use check with disposable data**

- On your phone, use mobile data with Tailscale connected. Open the printed HTTPS address and sign in. Use a harmless test prompt.
- Disconnect Tailscale on the phone, then try a fresh private browser window. The address should be unreachable. An already loaded page can still display old text.
- On a second device outside the allowed grant, the site should also be unreachable. A sign-in page means that device can reach the server. Stop Relay and review all grants before continuing.
- Reconnect the phone, stop Relay with Ctrl+C, then check `tailscale serve status` on the computer. The temporary route should be gone. If any of these checks fail, keep Relay stopped until the setup matches your intent.

### Local browser test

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

### Manual HTTPS for the VM or an operator-managed proxy

1. Install Tailscale on both devices. Require MFA and device approval. Allow only the intended phone to reach TCP 443 on this computer. Check for other grants, including an existing allow-all policy. A separate tailnet helps keep the scope small.
2. Enable tailnet HTTPS. Run `tailscale serve --https=443 http://127.0.0.1:8787` in a separate terminal and check `tailscale serve status`. Stop this foreground command when Relay stops. Manual mode relies on your own route and access checks. Keep the hostname dedicated to Relay. Avoid Funnel, port forwarding, shared reverse proxies and public internet exposure. Certificate transparency can reveal the machine hostname.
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

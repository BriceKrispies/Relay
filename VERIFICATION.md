# Verification record

## Scope

These are integration and functional checks in a Linux cloud environment. Neither provider received a real inference request. The worker containers had only loopback networking and used generated test data. A successful test demonstrates the exercised behavior, with no assurance of independent security certification.

| Layer | Evidence |
| --- | --- |
| Rust | Optimized x86-64 Linux build, rustfmt, Clippy with warnings denied, twelve unit tests |
| Worker | Docker rootless engine, Linux containers running as UID 1000, private tmpfs and no bind mounts. The staged build used npm ci with the included lockfile, Codex CLI 0.180.0 and Claude Code 2.1.358. |
| Phone interface | Chromium emulating a 390 × 844 touch phone, using a virtual CTAP2 authenticator |
| HTTPS | Local TLS forwarding proxy, generated test hostname, temporary private CA and a separate Chromium trust database. Certificate validation was enabled. Browser verified a secure context, HSTS, WebAuthn login and the Secure, HttpOnly, SameSite=Strict, __Host- cookie. |
| Strict hardware policy | The virtual authenticator could not complete registration. The device remained unenrolled and the sessions endpoint stayed protected. This did not prove a successful manufacturer attestation or exercise every server-side certificate check. |
| Credentials | Tests used an isolated vault and simulated provider endpoints. Passkey enrollment alone did not open the session. Reauthentication after restart succeeded. Logout invalidated access. |
| Provider integration | Browser → Rust → non-root container → real CLI → loopback adapter → Rust gateway → local model fixture → CLI → live event stream → browser. The second fixture reply required the current and prior prompts in the request, confirming real CLI resume in a new container. |
| Files | The test harness inside the isolated worker read the uploaded file, wrote a deterministic result, then exported the transcript actually produced by each CLI. Chromium checked downloaded bytes. A live model's decision to read or generate a file remains untested. |
| Imported sessions | Imported actual JSONL from both test CLIs. Used additional fixtures to check deduplication, extending existing archives and starting a new isolated conversation with imported context. Verified migration of a legacy Relay attachment. |
| Storage | Tested correct and incorrect passphrases and inspected persisted files for known plaintext prompt, output and attachment samples. Tested encryption round trip in Rust. |
| Credential isolation | The test CLI wrappers checked loopback-only interfaces, UID, absence of server canaries and fixture keys, and Claude's dummy credential. The provider fixture asserted the selected path, POST method and synthetic authorization headers. The Rust tests check container launch and cleanup, both credential removals, resource limits and the tmpfs mount list. Each provider uses a distinct synthetic key and a separate server environment marker. |
| VM (Relay 3.2 rerun) | QEMU software emulation, Linux guest, private Docker daemon and unwrapped worker image. A mobile Chromium profile enrolled and signed in, ran both real CLIs and signed in again after a full guest replacement. The second boot checked two session records and opened both providers to verify the saved prompts and replies. The test-only guest forwarded fixture traffic to the local test service. The default production build separately served /mode through QEMU host forwarding. |
| Windows | Optimized x86_64-pc-windows-gnu executables cross-compiled using MinGW with the vendored OpenSSL libraries. No native Windows runtime test. |

The model fixture intentionally has no Codex model catalog, so a fallback metadata warning can appear. Network-dependent telemetry and update checks may fail inside the offline test. Browser 401 responses are expected before verification and after restart or logout. Terminating Relay during the restart test interrupts its open event stream.

## Reproduce on Linux

Use the source archive. Install Docker, stable Rust, the Linux dependencies listed in README.md, Node 22.15 or newer, Python 3, psutil 6 or newer, debugfs from e2fsprogs, Playwright for Python, Chromium, OpenSSL and certutil from libnss3-tools. Use a local Docker context. Leave 8787 free. Use a disposable account and no live provider keys. Commands are run from the relay folder.

```sh
cargo build --locked --release
cargo test --locked --release
cargo fmt --check
cargo clippy --locked --release --all-targets -- -D warnings
docker build -t relay-worker:1 worker
docker build -t relay-test:gateway tests/worker
TEST_BINARY=target/release/relay python3 tests/https.py
cargo build --release --locked --features test-provider --target-dir target/fixtures
export TEST_BINARY="$PWD/target/fixtures/release/relay"
for run in 1 2 3
do
  python3 tests/browser.py || exit 1
done
RELAY_RECOVERY_TEST=1 python3 tests/browser.py
RELAY_LOAD_TEST=1 python3 tests/browser.py
# Offline replay with the source UI alone
python3 tests/load.py
# Install the VM prerequisites and set KERNEL_VERSION per vm/README.md first.
python3 tests/launcher.py
python3 tests/vm.py
python3 tests/vm.py --phone
unset TEST_BINARY
python3 tests/early_shutdown.py
python3 tests/vm.py --phone --stress
```

For an offline worker build, substitute the staged commands in README.md for the first Docker build. The test image installs a fixture wrapper in front of each CLI. Never use that image for real work. The HTTPS test only configures a temporary test profile. It makes no change to system trust. The tests create temporary profiles, use the local port sequentially and stop the server at the end.

## Remaining acceptance checks

1. Use the intended Windows or Linux machine, exact Tailscale Serve hostname and real phone. Confirm TLS validation and the intended phone-only ACL. Confirm a device outside the allowed group cannot reach the host.
2. Test enrollment and subsequent login with the specific physical authenticator, trusted manufacturer root and AAGUID. Confirm rejection of an unregistered key. Test losing access and resetting enrollment.
3. With tightly limited provider accounts, submit a benign prompt and a small text attachment to each provider. Request a downloadable transformation. Verify the file and follow up after restarting Relay. Confirm billing and that the live model can use the permitted tools.
4. Exercise long conversations, phone sleep and network changes, quota exhaustion, failed turns and restoration from encrypted backups. Verify firewall and egress controls. Production load and disaster recovery were not certified.
5. Have a qualified reviewer assess the deployed system, including host, tailnet policy, credential handling, dependency versions and worker isolation.

## Relay 3.1 control review

A separate AI reviewer compared the documented controls against source and test coverage. This was a defensive conformance check. It does not establish independent security certification or replace a professional audit.

| Review item | Change and verification |
| --- | --- |
| Worker lifecycle | Both Docker commands now use one credential removal function. Unit checks cover launch and cleanup. The browser test checks the worker environment and provider-specific fixture headers. |
| Guest lifecycle | The two-boot test checks shutdown markers and process status and fails on reported disk errors or a busy vault. A separate production test requires an explicit cancellation while the image is still loading. A completed load cannot count as cancellation. |
| Guest configuration | The launcher unit test checks the QEMU arguments and configuration pipe. The production guest verifies actual disk modes at boot. The smoke test checks the QEMU process's only TCP listener and verifies /data/vault-v2 on the stopped vault disk. |
| Test data | Both guest tests explicitly clear SEED_VAULT when building. This keeps migrations separate from temporary test vaults. |

The two-boot run started before the guest disk check and explicit seed override were added. No seed was configured. The separate production smoke test ran with those changes. For the VM tests this environment reused a local relay-worker:1 archive via WORKER_TAR. Use a trusted archive or omit this setting to export from Docker. Both VM tests need an unused loopback port 8787. Run Python tests with assertions enabled. On a machine that finishes loading Docker before the cancellation check, the early shutdown test needs a slower guest to exercise that condition.

## Relay 3.2 reliability investigation

### Attachment loss during session creation

Ten ordinary first-turn Claude attempts passed on the previous diagnostic build. Holding the new-session response until the browser selected in.txt reproduced the failure. In the old UI, select() reset the form when the delayed request completed. The file count went from one to zero. The worker fixture looked for in.txt, called readFileSync without a path and exited before Claude started. Relay logged “CLI did not complete”. This explains the reproduced failure and matches the original symptoms. The original run did not record enough detail to identify its cause with certainty.

The new draft opens synchronously. A completed create request preserves pending input. A response for an abandoned selection cannot move the user back. The browser test holds the response until the attachment is selected and verifies that it survives for both providers. It downloads and checks the exported bytes. The server now distinguishes worker exit, completion, result and session status in its diagnostic without logging prompt contents.

### Load and recovery

The real local server test creates 120 sessions with four concurrent requests, rejects eight invalid multipart submissions and lists those sessions 80 times at concurrency four. It checks that rejected submissions never create a title or leave a turn busy. Directory scans and attachment downloads use blocking workers and at most two session scans run simultaneously.

The separate browser workload supplies 5,000 synthetic session rows and replays 1,800 messages plus 12,000 text fragments while typing. It checks the draft, final text length, scroll position and geometry at 320×568, 390×844, 844×390 and 1280×800. Fault cases include invalid event data, delayed selection, disconnection, reconnection and a failed send. This uses synthetic browser events and local responses. It does not measure model throughput. Frame gaps come from requestAnimationFrame and long tasks from Chromium’s PerformanceObserver. These measurements do not represent input latency on physical phones.

A long filename originally put the landscape Send button eight pixels below the viewport. A compact landscape composer, filename truncation and collapsible navigation corrected the layout. A pre-grouping run while compiling and running Docker reached a 133 ms p95 frame interval and missed the 100 ms test threshold. The final UI batches updates, groups offscreen messages, and limits initial session list rendering to 80 rows. An overlapping build and load test still showed a 217 ms maximum frame interval. Host scheduling, browser work and device performance can cause stalls. The suite also checks a 500 ms maximum frame interval. Passing these limits does not guarantee uninterrupted rendering.

### Repeated runs

The first two full runs exercised the attachment fix during UI tuning. The last two ran on the final fixture build. The fourth run also interrupts the local Claude fixture mid-message and retries manually in the same conversation. Each run uses a new test vault. The production HTTPS test uses the default Linux binary. The VM rerun is recorded below. Physical hardware testing remains outstanding.

- Run 1 passed for both providers.
- Run 2 passed for both providers.
- Run 3 passed for both providers.
- Run 4 passed for both providers.

| Run | List reads p95 | Frame interval p95 | Longest frame interval | Browser long tasks |
| --- | ---: | ---: | ---: | ---: |
| 1 | 42 ms | 33 ms | 67 ms | 1 |
| 2 | 25 ms | 17 ms | 33 ms | 0 |
| 3 | 36 ms | 33 ms | 33 ms | 0 |

### Rust

```text
running 11 tests
test agent::tests::provider_failure_is_not_a_completed_turn ... ok
test agent::tests::claude_partial_text_is_not_repeated ... ok
test agent::tests::malformed_delta_does_not_suppress_full_reply ... ok
test history::tests::claude_import_includes_only_visible_text ... ok
test history::tests::old_codex_response_items_and_contemporary_duplicates ... ok
test tests::portable_names ... ok
test vault::tests::roundtrip ... ok
test worker::tests::cleanup_is_keyless ... ok
test tests::id_roundtrip ... ok
test worker::tests::worker_launch_is_offline_and_keyless ... ok
test gateway::tests::two_distinct_provider_clients ... ok

test result: ok. 11 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.07s
```

### Final browser run including interruption

```text
WebAuthn registration, verification and origin checks passed
codex real CLI inside offline Docker, files, resume, replay passed
claude real CLI inside offline Docker, files, resume, replay passed
Vault persistence and wrong-passphrase rejection passed
codex import of CLI-generated JSONL passed
claude import of CLI-generated JSONL passed
Legacy migration with attachment passed
codex import, deduplication and isolated continuation passed
claude import, deduplication and isolated continuation passed
Agent: Provider stream interrupted
Partial provider message, dropped stream and same-session recovery passed
Restart, passkey persistence and logout passed
```

### Production TLS

```text
HTTPS, certificate validation, HSTS, passkey login and secure cookie passed
Strict mode remained unenrolled with the virtual key. The operation either timed out or was not allowed. See: https://www.w3.org/TR/webauthn-2/#sctn-privacy-considerations-client.
```

### Final load run

```text
WebAuthn registration, verification and origin checks passed
Local server {'created': 120, 'rejected': 8, 'reads': 80, 'elapsed_ms': 394, 'p95_ms': 36}
Replay {'messages': 1801, 'characters': 12000, 'frames': 95, 'p95_ms': 33, 'worst_ms': 33, 'longTasks': []}
Four layouts, malformed event recovery and reconnect passed
```


## Relay 3.2 virtual machine rerun

The 3.2 Linux ZIP passed the published SHA-256 check. The guest tests ran against a fresh unpack of that ZIP. The full test paired the 3.2 fixture build with the unwrapped worker archive and synthetic inference endpoints. The separate shutdown test used the packaged production executable. This set of guest tests covers the released 3.2 UI. The 3.2.1 UI changes below were tested in host Chromium.

### Launcher

```text
.
----------------------------------------------------------------------
Ran 1 test in 0.006s

OK
```

### Fresh boot and persistence

```text
5735 blocks
guest RELAY_DISKS_VERIFIED
guest RELAY_DOCKER_READY
guest Open http://localhost:8787
Guest WebAuthn login passed
guest Loaded image: relay-worker:1
guest v22.24.0
guest RELAY_IMAGE_READY
Guest codex turn passed
Guest claude turn passed
guest RELAY_SHUTDOWN
guest [  278.531101] reboot: Power down
Verified clean guest shutdown
guest RELAY_DISKS_VERIFIED
guest RELAY_DOCKER_READY
guest Open http://localhost:8787
Guest WebAuthn login passed
Fresh guest restored both encrypted conversations
guest RELAY_IMAGE_LOAD_CANCELLED
guest RELAY_SHUTDOWN
guest [   50.001200] reboot: Power down
Verified clean guest shutdown
```

### Production early shutdown

```text
5734 blocks
RELAY_DISKS_VERIFIED
RELAY_DOCKER_READY
RELAY_INPUT
QEMU loopback listener verified
Production guest served /mode
RELAY_IMAGE_LOAD_CANCELLED
RELAY_SHUTDOWN
Vault header verified on persistent disk after cancellation
```

## Relay 3.2.1 replay profiling

The 217 ms gap from the earlier work lacked a trace. A similar 250 ms gap occurred in the 3.2 comparison under CPU slowdown. A long frame includes time waiting for CPU or rendering. It cannot establish which function caused the original gap. Some long frames also occurred when the browser reported little script work. This is consistent with competing host work, although host contention was variable across runs.

The UI now batches message groups in a detached document fragment, yields after a 3 ms work budget or 96 records, and avoids scrolling through each intermediate group. During backlog processing it aims to show progress at least every 160 ms. Normal live updates still render on the next available animation frame. Adjacent text chunks extend the existing text node. A work budget does not bound the browser's subsequent layout and paint time.

Each pair replays the same generated messages and typing sequence against both source trees. The script alternates the order. A separate Chromium page is used for each run. The first comparison used fourfold Chromium CPU slowdown while QEMU was active. The second ran without emulated slowdown during the actual Rust build and VM workload. These are small samples on a shared host. The concurrent tasks were at different stages during the runs.

| Workload | UI | Runs | Median replay | Median layout | Median peak key delay | Largest frame gap |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 4× slowdown | 3.2 | 4 | 6381.5 ms | 2210.5 ms | 85.0 ms | 250 ms |
| 4× slowdown | 3.2.1 | 4 | 4185.0 ms | 886.5 ms | 41.5 ms | 167 ms |
| Concurrent build | 3.2 | 6 | 2926.0 ms | 839.5 ms | 39.0 ms | 133 ms |
| Concurrent build | 3.2.1 | 6 | 1442.5 ms | 173.0 ms | 29.0 ms | 83 ms |

Key delay measures the largest event timestamp to keydown handler delay during synthetic typing in each run. It does not measure time to display a character on physical hardware. Layout is cumulative Chromium layout duration. All 20 measured replays checked the draft, message count and text length.

<details>
<summary>Per-run measurements in milliseconds and long task counts</summary>

| Workload | UI | Run | Replay | Layout | Peak key delay | Frame p95 | Worst frame | Long tasks |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 4× slowdown | 3.2 | 1 | 6920 | 2433 | 85 | 67 | 150 | 38 |
| 4× slowdown | 3.2 | 2 | 5988 | 1990 | 82 | 50 | 150 | 15 |
| 4× slowdown | 3.2 | 3 | 5210 | 1735 | 93 | 50 | 133 | 6 |
| 4× slowdown | 3.2 | 4 | 6775 | 2431 | 85 | 83 | 250 | 43 |
| 4× slowdown | 3.2.1 | 1 | 4692 | 1025 | 46 | 67 | 150 | 24 |
| 4× slowdown | 3.2.1 | 2 | 3678 | 719 | 42 | 50 | 67 | 3 |
| 4× slowdown | 3.2.1 | 3 | 3646 | 748 | 41 | 50 | 100 | 5 |
| 4× slowdown | 3.2.1 | 4 | 4834 | 1040 | 41 | 67 | 167 | 18 |
| Concurrent build | 3.2 | 1 | 3714 | 1101 | 47 | 50 | 133 | 3 |
| Concurrent build | 3.2 | 2 | 1727 | 483 | 29 | 33 | 117 | 1 |
| Concurrent build | 3.2 | 3 | 2553 | 799 | 22 | 33 | 67 | 2 |
| Concurrent build | 3.2 | 4 | 3439 | 1065 | 50 | 67 | 100 | 9 |
| Concurrent build | 3.2 | 5 | 3299 | 880 | 54 | 50 | 67 | 5 |
| Concurrent build | 3.2 | 6 | 1789 | 516 | 31 | 33 | 33 | 0 |
| Concurrent build | 3.2.1 | 1 | 2002 | 238 | 45 | 50 | 83 | 2 |
| Concurrent build | 3.2.1 | 2 | 1081 | 76 | 30 | 33 | 50 | 0 |
| Concurrent build | 3.2.1 | 3 | 1750 | 237 | 28 | 33 | 50 | 0 |
| Concurrent build | 3.2.1 | 4 | 2197 | 341 | 41 | 33 | 67 | 1 |
| Concurrent build | 3.2.1 | 5 | 1135 | 109 | 26 | 33 | 67 | 1 |
| Concurrent build | 3.2.1 | 6 | 973 | 104 | 16 | 17 | 33 | 0 |

</details>

### Reproduce from the Git repository

Use the Chromium and Python dependencies listed above. For a contention comparison, run the second command during a local build and VM test. The browser routes all page requests to local assets. The performance script has no dependency on a running Relay server.

```sh
git worktree add --detach ../relay-baseline v3.2
python3 tests/replay_profile.py ../relay-baseline/web web --runs 6
python3 tests/replay_profile.py ../relay-baseline/web web --slow 4 --runs 4
```

### Updated build verification

```text
test result: ok. 11 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.10s
```

```text
WebAuthn registration, verification and origin checks passed
Local server {'created': 120, 'rejected': 8, 'reads': 80, 'elapsed_ms': 594, 'p95_ms': 46}
Replay {'messages': 1801, 'characters': 12000, 'frames': 53, 'p95_ms': 33, 'worst_ms': 117, 'longTasks': [55]}
Four layouts, malformed event recovery and reconnect passed
```

```text
WebAuthn registration, verification and origin checks passed
Local server {'created': 120, 'rejected': 8, 'reads': 80, 'elapsed_ms': 348, 'p95_ms': 22}
Replay {'messages': 1801, 'characters': 12000, 'frames': 51, 'p95_ms': 17, 'worst_ms': 17, 'longTasks': []}
Four layouts, malformed event recovery and reconnect passed
```

```text
WebAuthn registration, verification and origin checks passed
Local server {'created': 120, 'rejected': 8, 'reads': 80, 'elapsed_ms': 407, 'p95_ms': 29}
Replay {'messages': 1801, 'characters': 12000, 'frames': 41, 'p95_ms': 17, 'worst_ms': 17, 'longTasks': []}
Four layouts, malformed event recovery and reconnect passed
```

```text
HTTPS, certificate validation, HSTS, passkey login and secure cookie passed
Strict mode remained unenrolled with the virtual key. The operation either timed out or was not allowed. See: https://www.w3.org/TR/webauthn-2/#sctn-privacy-considerations-client.
```

```text
WebAuthn registration, verification and origin checks passed
codex real CLI inside offline Docker, files, resume, replay passed
claude real CLI inside offline Docker, files, resume, replay passed
Vault persistence and wrong-passphrase rejection passed
codex import of CLI-generated JSONL passed
claude import of CLI-generated JSONL passed
Legacy migration with attachment passed
codex import, deduplication and isolated continuation passed
claude import, deduplication and isolated continuation passed
Restart, passkey persistence and logout passed
```

## Relay 3.3 conversation rendering

The shared [sample conversations](tests/conversations.json) pair selected raw events from the two CLI protocols with the events the UI consumes. The Rust test runs each raw event through a new parser per conversation and compares the result with the expected event, including suppressed duplicates. The browser test feeds those expected events through a simulated event stream. User input, files and archived records enter at the Relay event layer. The mock does not exercise the network or create downloadable files.

Run these commands from the repository root with Chromium and Python Playwright installed.

```sh
cargo test --locked --release
python tests/conversations.py /tmp/relay-screens
python tests/load.py
python tests/replay_profile.py web --slow 4 --runs 3
```

Twelve Rust tests passed. Chromium checked seven cases at 320×568, 412×915, 844×390 and 1360×960, then captured a phone session picker. Checks cover code and exact copy text using a mock clipboard, task lists, a table, a quotation, attachments, diffs, tool updates, an unfinished stream, a failed turn, imported timestamps, an unbroken string and literal HTML. No page errors or horizontal page or conversation overflow were observed. Code and tables can scroll independently. These are viewport checks in Chromium. Physical phones, mobile keyboards, Safari and every possible CLI output variant remain unverified.

Before the scroll timing change, the standalone synthetic replay preserved the draft and consumed 1,801 messages and 12,000 streamed characters. The 95th percentile frame gap was 17 ms and the maximum was 33 ms. The malformed update, reconnect and layout checks passed.

### Scroll timing and remaining stalls

With a concurrent build and other browser tests active, Chromium at 4× slowdown reproduced a 217 ms gap on 3.2. An early 3.3 run reached 883 ms in a separate throttled experiment. The profiler now includes callback names, duration and forced layout time in the slowest observed long animation frame. In one trace, 344 ms of a 348 ms history update was forced layout. In another, a 451 ms update spent 393 ms there. These observations identify a repeatable source of delay. They cannot establish what happened in the original untraced stall.

The shipped UI moves the scroll height read to the next animation frame, allowing the browser to lay out newly appended groups first. A second pass at the end follows the last message as previously offscreen groups become visible. Both passes check the active stream and respect manual scrolling. Two other experiments with smaller groups and less frequent scrolling still saw 717 ms and 483 ms gaps respectively under throttling.

| Chromium speed | Scroll measurement | Runs | Median replay | Median p95 frame gap | Worst gap | Worst key delay |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Normal | Immediate | 4 | 926.5 ms | 17 ms | 150 ms | 141 ms |
| Normal | Next frame | 4 | 941 ms | 17 ms | 50 ms | 31 ms |
| 4× slower | Immediate | 2 | 4903.5 ms | 58.5 ms | 583 ms | 107 ms |
| 4× slower | Next frame | 2 | 7516 ms | 116.5 ms | 533 ms | 79 ms |

The normal-speed runs favored the next frame for worst-case typing and frame gaps. At 4× slowdown the next-frame runs took longer and had higher p95 gaps. The host also recorded more CPU throttling in those runs. In a 331 ms long animation frame Chromium reported no script time and only 2 ms after the start of layout. The measurements include browser scheduling and host contention. Sample sizes are small and the order alternated. The throttled test still exceeded 500 ms, so reliable responsiveness under severe load remains open.

### Final build checks

The Linux and Windows x64 builds compiled. Rust formatting, Clippy with warnings denied, Python linting and web formatting passed. The Windows binary was cross-compiled only. The final UI passed two standalone replay runs with p95 / maximum frame gaps of 17 / 33 ms and 50 / 83 ms. The second ran alongside builds and integration tests. It also verified that after scrolling to the first messages, a new chunk appeared at the end without taking the reader back to the bottom.

The Docker integration exercised both real CLI programs against local inference fixtures. It passed uploads, byte-checked downloads, resume, replay, vault persistence, wrong-passphrase rejection, imports from both generated transcripts and migration of a legacy attachment. The QEMU checks above apply to 3.2. The 3.3 UI ran in host Chromium.

Deduplication and isolated continuation passed for both imported providers. Restart, passkey persistence, logout, HTTPS certificate verification, HSTS and secure cookies passed. The virtual key remained unenrolled under the strict policy. The production server workload created 120 sessions, rejected eight invalid requests and served 80 list reads. The accompanying browser replay used synthetic events and reached an 83 ms p95 and 133 ms maximum frame gap. It passed the four layout checks, scroll-back check, malformed update handling and reconnect check.

## Relay 3.4 rendering and 3.3 rerun

### Investigating the 533 ms gap

The saved 3.3 sample contains a 525 ms main-thread task. It also reports a 331 ms long animation frame with no attributed script work. Neither record had a start timestamp, so we cannot determine which overlapped the 533 ms gap. A frame gap includes scheduling time. It cannot be equated with time in the JavaScript callback.

Two fresh 4× Chromium timeline traces of 3.3 during the VM run reached 167 and 300 ms. In the latter, one 230 ms renderer task included a 36 ms history callback, layout and painting. Other expensive tasks included layout and paint with short callbacks. The sustained workload repeatedly wrapped a growing 12,000-character line while history insertion and automatic scrolling changed visible groups. Rendering intermediate states was measurable even with a 3 ms JavaScript budget.

Relay now keeps a backlog separate from the live, partially filled group. It commits queued history when caught up, after 24 groups or after 640 ms, whichever comes first at a batch boundary. Live text still starts on the next available frame. After 512 characters, rapid chunks share an 80 ms update interval measured from the previous flush. Incoming chunks cannot postpone the update indefinitely. CSS size, layout and paint containment isolate the conversation within its grid cell. The full history remains in the DOM.

### Comparison method

The baseline was exported from tag v3.3 at commit 66f338f. The redesigned UI and baseline used the same updated Chromium profiler, alternating order each round. Both received 5,000 session entries, 1,800 messages, 12,000 text chunks and a typed draft. The profiler checks the tail without copying the full transcript every frame and includes three frames after the last chunk for scrolling. It records the start and end of the worst gap, its overlap with observed long tasks, and overlapping long animation frames including script attribution. This changes the measurement window from earlier reports.

```sh
mkdir -p ../baseline33
git archive v3.3 web | tar -x -C ../baseline33
python tests/replay_profile.py ../baseline33/web web --runs 4 --slow 4
python tests/replay_profile.py ../baseline33/web web --runs 4
python tests/load.py
python tests/conversations.py ../screens
```

Timing results below use milliseconds. Replay, cumulative layout and p95 are medians across runs. Gap and key delay are the maxima across runs. Key delay ends at the browser keydown handler. These are shared-host measurements with variable CPU availability and no hardware phone measurements.

| Conditions | UI | Runs | Replay | Layout | p95 | Max gap | Max key delay |
|---|---|---:|---:|---:|---:|---:|---:|
| VM and build activity, 4× slowdown | 3.3 | 4 | 7064 | 1982.5 | 191.5 | 433 | 380 |
| VM and build activity, 4× slowdown | 3.4 | 4 | 2664.5 | 548.5 | 83.5 | 317 | 230 |
| VM and build activity, normal | 3.3 | 4 | 1413.5 | 185 | 25 | 83 | 83 |
| VM and build activity, normal | 3.4 | 4 | 1549.5 | 188.5 | 50 | 167 | 102 |
| VM, no build, normal | 3.3 | 6 | 969 | 119 | 17 | 67 | 28 |
| VM, no build, normal | 3.4 | 6 | 936.5 | 70.5 | 33 | 100 | 96 |

The worst throttled gap fell from 433 to 317 ms in this comparison. The latter overlapped long tasks for 291 ms. An overlapping 250 ms animation frame attributed 248 ms to the interval after style and layout started and no time to reported scripts. Heavy rendering and scheduling delays remain possible. The 3.3 runs also experienced more CPU throttling in the 4× comparison. The improvement cannot all be assigned to the patch.

On normal-speed runs the change reduced median peak key delay in both sets but increased the largest frame gap. A follow-up four-run experiment compared smaller commits of eight groups, applying content visibility to the last group as well, and the current 24-group cap. The smaller version reached a 67 ms worst gap with 161 ms median layout work. Changing last-group visibility reached 133 ms and 80.5 ms respectively. The selected version reached 50 ms and 75.5 ms. Results vary enough that these small samples do not establish a universal upper bound.

### UI and packaging checks

Both themes rendered seven synthetic conversations at four sizes with two additional session picker captures. The tests checked keyboard access, reload persistence, following the system theme and manual overrides. The standalone replay checked every message and streamed character in order, draft preservation, manual scroll-back during streaming, malformed updates, reconnect and switching away during a delayed session creation. The final standalone run reported a 17 ms p95 and 83 ms maximum gap. The Linux release and Windows cross-build compiled, 12 Rust tests passed, and Rust formatting, Clippy and Python lint passed.

### Released 3.3 guest tests

All three ZIP checksums matched. The launcher test passed. The VM suite ran from the released Linux ZIP with the matching test-provider executable and the unwrapped worker image. It verified disk roles, passkey sign-in, both CLI turns, shutdown and encrypted conversation recovery with a replacement guest. During startup two loopback connection attempts arrived before Relay listened. Authentication proceeded successfully on both boots. Both guests shut down cleanly. The production executable passed the separate early shutdown test, including loopback-only forwarding, the mode endpoint, image load cancellation and a vault header on persistent storage.

The guest results cover 3.3. The 3.4 changes are in the web client and tests. The redesigned client was exercised in host Chromium. Neither build was tested on physical phone hardware or with live provider inference.

### Server stress and recovery

The released 3.3 and redesigned 3.4 production executables each passed registration and origin checks, 120 session creations, eight expected invalid-form rejections and 80 session list reads with concurrency four. Read p95 was 32 ms on 3.3 and 31 ms on 3.4. Each accompanying browser replay had a 17 ms p95 and a 17 ms maximum gap, with four viewport sizes, malformed event handling and reconnection passing. These replays used synthetic events after the server workload. They measure a different workload from the concurrent VM profiles.

The 3.3 recovery suite passed with both actual CLI programs, test-provider responses, transfers, resume, replay, vault checks, transcript import and continuation, and legacy migration. Claude recovered from an intentional partial stream interruption with a retry in the same session. Restart, passkey persistence and logout passed.

The same recovery suite passed on 3.4. Its HTTPS suite passed certificate validation, HSTS, passkey login and secure-cookie checks. Strict mode remained unenrolled with the virtual key. This does not establish successful hardware attestation.

## Relay 3.5 private phone setup

These checks cover the native CLI and supported configuration. No Tailscale account, live tailnet, physical phone, router or external interface was used. The Windows x64 executable was cross-compiled. The QEMU suite above covers the separate manual setup on 3.3.

- All 15 Rust tests passed, including the personal account and HTTPS prerequisites, the single private foreground route and the proxy header policy. Clippy passed with warnings denied.
- The Linux HTTPS test used a disposable vault, a local test CA, a validating Chromium profile and a virtual authenticator. The production binary verified the simulated CLI configuration, bound only to a temporary IPv4 loopback port and accepted enrollment and sign-in over the local test TLS proxy. The test verified the secure cookie, HSTS and authenticated session listing.
- The offline fixture checked that the CLI received neither provider key. The readiness check left the data directory and route absent. An existing simulated Funnel configuration stopped preflight. Changing the simulated configuration during operation stopped the server. The expected process error in this part of the test indicates successful shutdown.
- The 3.5 native production server workload created 120 sessions, rejected all eight invalid requests and completed 80 list reads with a 25 ms p95. The associated synthetic replay reached a 33 ms p95 and 67 ms maximum frame gap. Message order, scroll-back, four layouts, malformed input and reconnect passed. The UI fixtures passed light and dark layouts and theme persistence.
- In the separate Docker integration run, both actual CLIs passed uploads, byte-checked downloads, resume, replay, transcript import, deduplication and continuation using simulated provider responses. Claude recovered in the same session after a partial stream interruption. Restart and logout passed. These checks do not measure model resistance to prompt injection.
- The checks use the published Tailscale CLI contract, including [foreground Serve](https://tailscale.com/kb/1242/tailscale-serve) and the [Serve configuration types](https://github.com/tailscale/tailscale/blob/v1.82.5/ipn/serve.go). The local proxy and CLI fixture simulate the integration. They cannot validate actual Serve behavior, client-version compatibility, phone access grants or certificate provisioning. The command rejects unknown route shapes. A real-device acceptance check is still required before sensitive use.

To reproduce the phone checks on Linux, install the dependencies above and run the following from the repository root. The script generates its own local test configuration. Do not supply live provider keys.

```sh
cargo test --locked --release
cargo build --locked --release
python tests/https.py
```

## Relay 3.6 managed VM

These tests used x86-64 Linux, QEMU software emulation, Chromium with mobile dimensions, virtual CTAP2 and a local TLS proxy with a temporary trusted CA. The CLI fixture simulated Tailscale status and foreground Serve. Model responses were local. None of these tests establishes that a particular Tailscale version, device policy, physical phone or attested key will work. Follow the [device checks](SECURITY.md#independent-architecture-review) before using sensitive data.

- All 15 release Rust tests and five launcher checks passed. Rust formatting, Clippy with warnings denied and Python lint passed. Windows x64 cross-compiled for native deployment only.
- Both the manual and managed VM runs enrolled, signed in, ran the real Codex and Claude Code CLIs in the guest, shut down, then signed in again on a fresh boot and checked both saved prompts and replies. In managed mode the real launcher, Rust helper and guest used one QEMU TCP listener on IPv4 loopback. The browser verified HTTPS and HSTS. The first stop used SIGINT. Changing simulated Serve settings on the second boot triggered the expected error exit and clean guest shutdown.
- The production early shutdown test served /mode, cancelled worker loading and confirmed the vault header on the stopped disk. The native HTTPS rerun checked enrollment, secure cookies, route changes and refusal to enroll the virtual authenticator under the strict policy.
- Native production load at concurrency four created 120 sessions, rejected eight invalid forms and completed 80 list reads with a 41 ms p95. The accompanying synthetic replay had a 50 ms p95 frame gap and 100 ms maximum. The standalone replay had a 33 ms maximum. Four layouts, malformed event recovery, reconnect and the light and dark conversation fixtures passed.
- During concurrent VM work, four separate normal-speed Chromium profiles had a median p95 frame gap of 17 ms, a largest gap of 50 ms and a maximum measured key delay of 30 ms. Four runs at 4× CPU slowdown gave 100 ms, 283 ms and 154 ms respectively. These are synthetic measurements. Visible pauses remain possible under load.
- The production managed VM test used the release build on both sides, without the model fixture. Over the local HTTPS proxy it created 120 empty sessions, rejected eight invalid forms and completed 80 reads at concurrency four in 24.872 seconds with a 1.842 s p95. List reads were slow under software emulation. This measurement includes TLS, the test proxy and guest startup contention. It does not predict hardware-accelerated VM latency. After a clean shutdown, the test copied the stopped vault disk into another directory, booted that copy, reauthenticated with the original virtual key and matched all 120 session records by ID and contents. The simulated route change again stopped the guest.
- The separate Docker recovery run passed uploads, download checks, resume, replay, both CLI imports, legacy attachment migration, deduplication, isolated continuation, wrong-passphrase rejection, interrupted Claude stream recovery in the same session, restart and logout.

## Relay 3.6.1 performance investigation

### Conversation replay

The original 283 ms frame gap overlapped a 267 ms long animation frame. Chromium attributed 146 ms to the flush callback and about 91 ms to style and layout. The old three-millisecond loop budget covered constructing messages but excluded insertion and rendering. A detached fragment could accumulate around 576 messages. Repeatedly scrolling to intermediate positions also forced layout of soon-to-be offscreen text.

The updated UI stages at most 64 events per insertion, groups eight messages at a time, applies automatic content visibility to the tail too and follows the end when the backlog drains. The load test counts inserted sections and checks message order, draft text, scroll-back, final position, layouts and reconnect. The profile includes the delayed scroll.

Four alternating pairs per CPU setting ran during software-emulated VM work on a shared host. The table gives medians across runs except for the last column. Key delay measures event dispatch to the handler. Frame gaps include scheduling delays.

| Chromium | Build | Replay | Layout | Peak key delay | p95 frame gap | Peak gap | Largest gap across runs |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Normal | 3.6 | 1,357 ms | 167 ms | 43 ms | 33 ms | 67 ms | 100 ms |
| Normal | 3.6.1 | 1,410 ms | 135 ms | 32 ms | 33 ms | 50 ms | 67 ms |
| 4× slowdown | 3.6 | 6,189 ms | 1,354 ms | 253 ms | 159 ms | 292 ms | 433 ms |
| 4× slowdown | 3.6.1 | 4,229 ms | 649 ms | 105 ms | 100 ms | 192 ms | 367 ms |

Normal replay took about 4% longer overall. The updated worst slowed frame still included about 245 ms of rendering work with just 7 ms attributed to flush. Host CPU contention also varied. The original number is not a guaranteed upper bound. One separate normal replay during compilation and VM work missed the unchanged p95 gate at 183 ms with a 383 ms peak. The repeat after compilation passed at 33 ms and 50 ms. Severe contention can still produce visible delays.

To repeat the comparison from the repository root, use the dependencies above and a clean directory for the baseline.

```sh
git worktree add --detach ../relay-36 v3.6
python3 tests/replay_profile.py ../relay-36/web web --runs 4
python3 tests/replay_profile.py ../relay-36/web web --slow 4 --runs 4
python3 tests/load.py
```

### VM list reads

Each list request previously traversed the session directories and decrypted the same provider and title files. The new idle snapshot shares one scan across concurrent requests. A fresh scan still runs after invalidation, on expiry and during active work. See [cache lifetime and guest network](SECURITY.md#guest-network-and-list-caching).

Every test proxy request opens a new connection. The old guest ran BusyBox nc with a shell script and another nc invocation for each connection. The direct guest listener removes that per-connection process creation and extra TCP hop. Host binding and the TLS proxy workload remain unchanged. Timing is browser fetch through JSON decoding for 80 reads at concurrency four after 120 creations and eight invalid forms. The guest is also loading Docker. The workload reports first completed read separately and applies a 45-second fetch deadline to identify a stalled phase.

| Linux software emulation | First completion | p95 | Total read phase |
| --- | ---: | ---: | ---: |
| 3.6 original run | unrecorded | 1,842 ms | 24.872 s |
| 3.6 archived binary rerun | 413 ms | 1,517 ms | 21.864 s |
| Idle cache with old forwarding | 989 ms | 2,143 ms | 19.820 s |
| Cache and direct guest, run 1 | 762 ms | 420 ms | 5.174 s |
| Cache and direct guest, run 2 | 376 ms | 322 ms | 3.085 s |

The initial attempt to rerun the archived version stopped progressing during creation under heavy concurrent load. I stopped that attempt after six minutes, before any read result. The repeat used the archived Linux executable (byte-matched to the 3.6 ZIP), the original guest scripts and the updated test with deadlines. No builds or other VM jobs ran during that repeat. The new guest results were 72% and 79% lower than the repeated baseline. Compared with the original run, the two final p95s were 77% and 83% lower. Machine load varied between runs. The cache alone did not reliably improve p95. It avoids repeated scans, while the network change removed the per-request subprocess overhead. These figures do not measure physical phones, live Tailscale, KVM, large populated vaults or list reads while agents are generating responses.

### Functional reruns

- 17 optimized Rust tests and five launcher tests passed. Formatting, Python lint and Clippy with warnings denied passed. Windows x64 cross-compiled. Runtime tests used x86-64 Linux.
- The first manual VM attempt stopped before Relay launched when Docker timed out starting containerd during concurrent build and VM work. A separate run of the final guest passed. Manual and phone-mode tests each executed both real CLIs with local responses, restarted, signed in again and verified both saved conversations. The managed test stopped on a simulated route change. Early shutdown preserved the production vault header. Startup under CPU starvation remains a limitation.
- The final native test created all 120 sessions, rejected all eight invalid forms and completed the 80 reads at 19 ms p95. It checked immediate visibility after another create. Browser replay reached 33 ms p95 and a 50 ms peak. Message order, scroll-back, draft retention, the insertion bound, four layouts, reconnect and malformed event recovery passed. The conversation and theme suite generated 58 captures. The native TLS and simulated Serve checks passed.
- Both final production VM stress runs confirmed one host loopback listener, restored the enrolled credential and all 120 session records from an independent stopped disk copy and shut down on a simulated Serve change. Separate Docker tests passed immediate title and busy-state checks after the first turn, uploads, downloads, real CLI history imports, deduplication, isolated continuation, interrupted Claude stream recovery, restart and logout. The test proxy supplied Tailscale headers and Chromium used virtual WebAuthn. Provider replies were local. No physical phone, live tailnet, native Windows runtime or paid inference was tested.

### Additional UI comparison

With the VM, Docker test and compilation jobs finished, another four alternating pairs per setting gave these results. Other loads on the shared host can vary.

| Chromium | Build | Median replay | Median layout | Median peak key delay | Median p95 gap | Median peak gap | Largest observed gap |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Normal | 3.6 | 873 ms | 50 ms | 13 ms | 17 ms | 25 ms | 183 ms |
| Normal | 3.6.1 | 883 ms | 49 ms | 9 ms | 17 ms | 33 ms | 33 ms |
| 4× slowdown | 3.6 | 2,916 ms | 634 ms | 66 ms | 83 ms | 292 ms | 400 ms |
| 4× slowdown | 3.6.1 | 3,367 ms | 466 ms | 135 ms | 67 ms | 217 ms | 250 ms |

The largest gap fell in both comparisons. Keyboard latency and throughput did not improve consistently. In the second slowed comparison the median peak key delay more than doubled and the replay took about 15% longer. The largest updated gap in that comparison included 214 ms of style and layout. Synthetic CPU slowdown and four pairs cannot establish a device latency guarantee.

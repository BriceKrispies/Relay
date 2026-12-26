"""Build and boot a disposable, test-only guest with a local provider fixture.

Run from the repository root. No real provider credentials are needed.
"""

import os
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import uuid
from pathlib import Path

import load
import local_tls
import psutil
from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path("vm").resolve()))
import run

managed = "--phone" in sys.argv
stress = "--stress" in sys.argv
if stress and not managed:
    raise SystemExit("Use --phone --stress for the production VM load test.")
domain = "vm-" + uuid.uuid4().hex + ".test.ts.net"
origin = "https://" + domain if managed else "http://localhost:8787"


def start_managed(guest):
    (root / "route").unlink(missing_ok=True)
    proc = subprocess.Popen(
        [
            sys.executable,
            "vm/run.py",
            str(guest),
            "--phone",
            "--passkey",
            "--password-stdin",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env={
            **os.environ,
            "PATH": str(root) + os.pathsep + os.environ["PATH"],
            "RELAY_ORIGIN": origin,
            "RELAY_AUTH": "passkey",
            "CODEX_API_KEY": "" if stress else "vm-test-only",
            "ANTHROPIC_API_KEY": "" if stress else "vm-test-only",
        },
    )
    proc.stdin.write(b"test-vm-passphrase-01\n")
    proc.stdin.close()
    return proc


def boot(guest, first, expected=None):
    proc = start_managed(guest) if managed else run.start(guest)
    result = queue.Queue()
    events = set()
    errors = []

    def read():
        for line in proc.stdout:
            text = line.decode(errors="replace").strip()
            if text == "RELAY_INPUT":
                run.configure(proc, {"RELAY_AUTH": "passkey"}, "test-vm-passphrase-01")
            elif text.startswith("Enroll within"):
                result.put(("enroll", text.split()[-1]))
            elif text.startswith("Unlock with"):
                result.put(("unlock", None))
            elif text:
                print("guest", text, flush=True)
                if text.startswith("RELAY_"):
                    events.add(text)
                if any(
                    marker in text.lower()
                    for marker in (
                        "i/o error",
                        "relay_vault_busy",
                        "relay_image_failed",
                        "ext4-fs error",
                        "kernel panic",
                    )
                ):
                    errors.append(text)
                if text in ("RELAY_IMAGE_READY", "RELAY_IMAGE_FAILED"):
                    result.put((text, None))
        result.put(("exited", None))

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    ready = False
    try:
        while True:
            kind, code = result.get(timeout=360)
            if kind == "RELAY_IMAGE_READY":
                ready = True
                continue
            assert kind == ("enroll" if first else "unlock"), kind
            break
        if managed:
            local_port = int((root / "route").read_text().rsplit(":", 1)[1])
            children = psutil.Process(proc.pid).children(recursive=True)
            listeners = [
                c.laddr
                for child in children
                if child.name().startswith("qemu")
                for c in child.net_connections(kind="tcp")
                if c.status == psutil.CONN_LISTEN
            ]
            assert listeners == [("127.0.0.1", local_port)], listeners
            print("Private route targets the sole QEMU loopback listener")
        response = page.goto(origin, timeout=60000)
        if managed:
            assert page.evaluate("window.isSecureContext")
            assert response.headers["strict-transport-security"] == "max-age=31536000"
        if first:
            page.fill("#code", code)
            page.click("#unlock")
            expect(page.locator("#code")).to_be_hidden(timeout=30000)
        page.click("#unlock")
        expect(page.locator("main")).to_be_visible(timeout=30000)
        print("Guest WebAuthn login passed", flush=True)
        if stress:
            if first:
                load.server_workload(page)
            rows = page.evaluate("async()=>await (await fetch('/sessions')).json()")
            assert len(rows) == 120
            if expected is not None:
                assert sorted(rows, key=lambda x: x["id"]) == sorted(
                    expected, key=lambda x: x["id"]
                )
                print(
                    "Production backup restored all 120 session records and enrollment"
                )
            page.goto("about:blank")
            return rows
        elif first:
            if not ready:
                assert result.get(timeout=600)[0] == "RELAY_IMAGE_READY"
            for agent in ("codex", "claude"):
                page.click("#menu")
                page.click("#" + agent)
                page.fill("textarea", "FIRST_TURN " + agent)
                page.click("#submit")
                page.wait_for_function(
                    "()=>document.querySelector('article').innerText.includes('Local reply')||document.querySelector('.error')",
                    timeout=720000,
                )
                assert "Local reply" in page.inner_text("article"), page.inner_text(
                    "article"
                )
                expect(page.locator("#submit")).to_be_enabled(timeout=120000)
                assert "Turn failed" not in page.inner_text("article")
                print("Guest", agent, "turn passed", flush=True)
        else:
            expect(page.locator("article")).to_contain_text(
                "Local reply", timeout=30000
            )
            assert (
                len(page.evaluate("async()=>await (await fetch('/sessions')).json()"))
                == 2
            )
            for agent in ("codex", "claude"):
                page.click("#menu")
                page.click("#" + agent)
                expect(page.locator("article")).to_contain_text(
                    "FIRST_TURN " + agent, timeout=30000
                )
                expect(page.locator("article")).to_contain_text(
                    "Local reply", timeout=30000
                )
            print("Fresh guest restored both encrypted conversations", flush=True)
        page.goto("about:blank")
    finally:
        if managed:
            if first:
                proc.send_signal(signal.SIGINT)
            else:
                (root / "changed").touch()
            proc.wait(timeout=120)
        else:
            run.stop(proc)
        reader.join(timeout=10)
        assert not reader.is_alive()
        assert proc.returncode == (1 if managed and not first else 0), proc.returncode
        assert not errors, errors
        assert "RELAY_SHUTDOWN" in events, events
        if not first and "RELAY_IMAGE_READY" not in events:
            assert "RELAY_IMAGE_LOAD_CANCELLED" in events, events
        print("Verified clean guest shutdown", flush=True)


with tempfile.TemporaryDirectory() as temp, sync_playwright() as pw:
    root = Path(temp)
    guest = root / "disks"
    guest.mkdir()
    if os.getenv("WORKER_TAR"):
        (guest / "worker.tar").symlink_to(Path(os.environ["WORKER_TAR"]).resolve())
    fixture = (
        None
        if stress
        else subprocess.Popen(
            ["node", "tests/provider.cjs"], stdout=subprocess.PIPE, text=True
        )
    )
    port = int(fixture.stdout.readline()) if fixture else None
    try:
        # Only the temporary test guest has this additional loopback service.
        (root / "vm").mkdir()
        init = Path("vm/init").read_text()
        prefix = f"""printf '#!/bin/sh\\nexec nc 10.0.2.2 {port}\\n' >/bin/model-test
chmod 755 /bin/model-test
su -p relay -c 'exec nc -ll -p 8899 -e /bin/model-test' &
export RELAY_TEST_PORT=8899
"""
        (root / "vm/init").write_text(
            init
            if stress
            else init.replace(
                "export CODEX_API_KEY ANTHROPIC_API_KEY",
                prefix + "export CODEX_API_KEY ANTHROPIC_API_KEY",
            )
        )
        shutil.copy("vm/build.sh", root / "vm/build.sh")
        shutil.copy("vm/stage0", root / "vm/stage0")
        env = {
            **os.environ,
            "SEED_VAULT": "",
            "RELAY_BINARY": str(
                Path(
                    "target/release/relay" if stress else os.environ["TEST_BINARY"]
                ).resolve()
            ),
        }
        subprocess.run(["bash", root / "vm/build.sh", guest], env=env, check=True)
        if managed:
            cli = root / "tailscale"
            shutil.copyfile(Path(__file__).with_name("phone_fixture.py"), cli)
            cli.chmod(0o700)
            (root / "host").write_text(domain)
            browser, loop = local_tls.start(pw, root, domain)
        else:
            browser = pw.chromium.launch(executable_path=shutil.which("chromium"))
        page = browser.new_page(
            viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True
        )
        page.set_default_timeout(45000)
        key = page.context.new_cdp_session(page)
        key.send("WebAuthn.enable")
        key.send(
            "WebAuthn.addVirtualAuthenticator",
            {
                "options": {
                    "protocol": "ctap2",
                    "transport": "internal",
                    "hasResidentKey": True,
                    "hasUserVerification": True,
                    "isUserVerified": True,
                    "automaticPresenceSimulation": True,
                }
            },
        )
        records = boot(guest, True)
        if stress:
            # Exercise a real restore into a different disk after clean shutdown.
            restored = root / "restore"
            restored.mkdir(mode=0o700)
            for name in ("system.raw", "worker.tar", "vmlinuz", "initrd"):
                (restored / name).symlink_to(guest / name)
            subprocess.run(
                ["cp", "--sparse=always", guest / "vault.raw", restored / "vault.raw"],
                check=True,
            )
            assert not (guest / "vault.raw").samefile(restored / "vault.raw")
            boot(restored, False, records)
        else:
            boot(guest, False)
        browser.close()
        if managed:
            loop.call_soon_threadsafe(loop.stop)
    finally:
        if fixture:
            fixture.terminate()
            fixture.wait()

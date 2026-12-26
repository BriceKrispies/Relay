"""Build and boot a disposable, test-only guest with a local provider fixture.

Run from the repository root. No real provider credentials are needed.
"""

import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path("vm").resolve()))
import run


def boot(guest, first):
    proc = run.start(guest)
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
        page.goto("http://localhost:8787", timeout=60000)
        if first:
            page.fill("#code", code)
            page.click("#unlock")
            expect(page.locator("#code")).to_be_hidden(timeout=30000)
        page.click("#unlock")
        expect(page.locator("main")).to_be_visible(timeout=30000)
        print("Guest WebAuthn login passed", flush=True)
        if first:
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
            assert len(page.request.get("http://localhost:8787/sessions").json()) == 2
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
        run.stop(proc)
        reader.join(timeout=10)
        assert not reader.is_alive()
        assert proc.returncode == 0, proc.returncode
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
    fixture = subprocess.Popen(
        ["node", "tests/provider.cjs"], stdout=subprocess.PIPE, text=True
    )
    port = int(fixture.stdout.readline())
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
            init.replace(
                "export CODEX_API_KEY ANTHROPIC_API_KEY",
                prefix + "export CODEX_API_KEY ANTHROPIC_API_KEY",
            )
        )
        shutil.copy("vm/build.sh", root / "vm/build.sh")
        shutil.copy("vm/stage0", root / "vm/stage0")
        env = {
            **os.environ,
            "SEED_VAULT": "",
            "RELAY_BINARY": str(Path(os.environ["TEST_BINARY"]).resolve()),
        }
        subprocess.run(["bash", root / "vm/build.sh", guest], env=env, check=True)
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
        boot(guest, True)
        boot(guest, False)
        browser.close()
    finally:
        fixture.terminate()
        fixture.wait()

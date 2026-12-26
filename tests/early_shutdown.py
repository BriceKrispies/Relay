"""Linux production smoke test for the disposable guest, using a fresh vault."""

import os
import queue
import secrets
import subprocess
import sys
import tempfile
import threading
import urllib.request
from pathlib import Path

import psutil

sys.path.insert(0, str(Path("vm").resolve()))
import run


def early_stop(guest):
    proc = run.start(guest)
    messages = queue.Queue()
    observed = set()
    errors = []

    def read():
        for line in proc.stdout:
            msg = line.decode(errors="replace").strip()
            if msg.startswith("RELAY_"):
                observed.add(msg)
                print(msg, flush=True)
            if any(
                e in msg.lower()
                for e in (
                    "i/o error",
                    "ext4-fs error",
                    "kernel panic",
                    "relay_vault_busy",
                    "relay_image_failed",
                )
            ):
                errors.append(msg)
            if msg == "RELAY_INPUT" or msg.startswith("Open http"):
                messages.put(msg)
        messages.put("exited")

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    try:
        assert messages.get(timeout=180) == "RELAY_INPUT"
        listeners = [
            c.laddr
            for c in psutil.Process(proc.pid).net_connections(kind="tcp")
            if c.status == psutil.CONN_LISTEN
        ]
        assert listeners == [("127.0.0.1", 8787)], listeners
        print("QEMU loopback listener verified")
        run.configure(proc, {"RELAY_AUTH": "passkey"}, secrets.token_urlsafe(32))
        assert messages.get(timeout=180) == "Open http://localhost:8787"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open("http://localhost:8787/mode", timeout=20) as response:
            assert response.status == 200
        print("Production guest served /mode")
    finally:
        run.stop(proc)
        reader.join(timeout=10)
    assert not reader.is_alive() and proc.returncode == 0
    assert not errors, errors
    assert {
        "RELAY_DISKS_VERIFIED",
        "RELAY_IMAGE_LOAD_CANCELLED",
        "RELAY_SHUTDOWN",
    } <= observed, observed
    check = subprocess.run(
        ["debugfs", "-R", "stat /data/vault-v2", guest / "vault.raw"],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "Type: regular" in check.stdout, check.stderr
    print("Vault header verified on persistent disk after cancellation")


with tempfile.TemporaryDirectory() as temp:
    folder = Path(temp)
    if os.getenv("WORKER_TAR"):
        (folder / "worker.tar").symlink_to(Path(os.environ["WORKER_TAR"]).resolve())
    subprocess.run(
        ["bash", "vm/build.sh", folder],
        env={**os.environ, "SEED_VAULT": "", "RELAY_BINARY": "target/release/relay"},
        check=True,
    )
    early_stop(folder)

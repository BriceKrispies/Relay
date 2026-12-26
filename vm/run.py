"""Boot the disposable guest. Only the dedicated encrypted vault volume is persistent."""

import argparse
import getpass
import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path


def start(folder, port=8787):
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError("Invalid loopback port")
    accel = "kvm" if os.access("/dev/kvm", os.R_OK | os.W_OK) else "tcg"
    args = [
        shutil.which("qemu-system-x86_64"),
        "-nodefaults",
        "-no-reboot",
        "-display",
        "none",
        "-serial",
        "stdio",
        "-monitor",
        "none",
        "-m",
        "6144",
        "-smp",
        "2",
        "-accel",
        accel,
        "-cpu",
        "host" if accel == "kvm" else "max",
        "-kernel",
        "vmlinuz",
        "-initrd",
        "initrd",
        "-append",
        "console=ttyS0 quiet panic=1 random.trust_cpu=on",
        "-device",
        "virtio-rng-pci",
        "-netdev",
        f"user,id=nic,hostfwd=tcp:127.0.0.1:{port}-10.0.2.15:8788",
        "-device",
        "virtio-net-pci,netdev=nic,romfile=",
    ]
    if os.getenv("SYSTEM_ROOT"):
        share = Path(os.environ["SYSTEM_ROOT"]) / "share"
        args += [
            "-L",
            str(share / "qemu"),
            "-bios",
            str(share / "seabios/bios-256k.bin"),
        ]
    for file in ("system.raw", "vault.raw", "worker.tar"):
        args += [
            "-drive",
            f"file={file},if=virtio,format=raw,readonly={'off' if file == 'vault.raw' else 'on'}",
        ]
    return subprocess.Popen(
        args,
        cwd=folder,
        start_new_session=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env={
            k: os.environ[k]
            for k in (
                "PATH",
                "LD_LIBRARY_PATH",
                "QEMU_MODULE_DIR",
                "SystemRoot",
                "SYSTEMROOT",
                "TEMP",
                "TMP",
            )
            if k in os.environ
        },
    )


def configure(proc, settings, password, account=None):
    ca = (
        Path(settings["RELAY_ATTESTATION_CA"]).read_text().splitlines()
        if settings.get("RELAY_ATTESTATION_CA")
        else []
    )
    values = [
        *(
            ["PHONE", account["origin"], account["login"]]
            if account
            else [settings.get("RELAY_ORIGIN", "http://localhost:8787")]
        ),
        settings.get("RELAY_AUTH", "hardware"),
        settings.get("RELAY_AAGUID", ""),
        str(len(ca)),
        *ca,
        settings.get("CODEX_API_KEY", ""),
        settings.get("ANTHROPIC_API_KEY", ""),
        password,
    ]
    if any(len(s.encode()) > 2048 or not s.isprintable() and s for s in values):
        raise ValueError("Use single-line printable settings up to 2048 bytes")
    proc.stdin.write(("\n".join(values) + "\n").encode())
    proc.stdin.flush()


def stop(proc):
    if proc.poll() is None:
        try:
            proc.stdin.write(b"STOP\n")
            proc.stdin.flush()
        except BrokenPipeError:
            pass
        proc.wait(timeout=60)


def route_helper():
    binary = Path(__file__).resolve().parents[1] / "target/release/relay"
    if not binary.is_file():
        raise SystemExit(
            "Build or install the matching host release in target/release first."
        )
    return subprocess.Popen(
        [binary, "vm-serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        start_new_session=True,
        env={
            k: os.environ[k]
            for k in ("PATH", "HOME", "XDG_RUNTIME_DIR", "RELAY_ORIGIN")
            if k in os.environ
        },
    )


def shutdown_route(helper):
    # Closing the private pipe also stops the route if the launcher exits.
    helper.stdin.close()
    try:
        helper.wait(timeout=15)
    except subprocess.TimeoutExpired:
        helper.terminate()
        helper.wait(timeout=10)


def read_guest(proc, messages):
    try:
        for line in proc.stdout:
            messages.put(line.decode(errors="replace").strip())
    finally:
        messages.put(None)


def launch(args):
    if args.passkey and (
        not args.phone or os.getenv("RELAY_AUTH", "passkey") != "passkey"
    ):
        raise SystemExit("--passkey requires --phone and must agree with RELAY_AUTH.")
    settings = dict(os.environ)
    if args.passkey:
        settings["RELAY_AUTH"] = "passkey"
    proc = helper = account = None
    configured = capable = active = False
    try:
        if args.phone:
            helper = route_helper()
            reply = helper.stdout.readline()
            if not reply:
                raise SystemExit("Private phone preflight failed. VM not started.")
            account = json.loads(reply)
            if settings.get("RELAY_AUTH", "hardware") == "hardware" and not (
                settings.get("RELAY_ATTESTATION_CA") and settings.get("RELAY_AAGUID")
            ):
                raise SystemExit(
                    "Configure your hardware key or explicitly choose --phone --passkey."
                )
        password = (
            sys.stdin.readline().rstrip("\r\n")
            if args.password_stdin
            else getpass.getpass("Vault passphrase: ")
        )
        if len(password.encode()) < 16 or (
            not args.password_stdin
            and getpass.getpass("Confirm passphrase: ") != password
        ):
            raise SystemExit("Use matching passphrases of at least 16 bytes")
        proc = start(args.folder, account["port"] if account else 8787)
        messages = queue.Queue()
        reader = threading.Thread(target=read_guest, args=(proc, messages), daemon=True)
        reader.start()
        while True:
            if helper and helper.poll() is not None:
                raise SystemExit("Private Serve stopped. Shutting down the VM.")
            try:
                msg = messages.get(timeout=0.25)
            except queue.Empty:
                continue
            if msg is None:
                if proc.wait() != 0 or helper and not active:
                    raise SystemExit(
                        "VM stopped before completing startup. Check the VM bundle and authentication settings."
                    )
                break
            if msg == "RELAY_PHONE_V1":
                capable = True
            elif msg == "RELAY_INPUT" and not configured:
                if helper and not capable:
                    raise SystemExit(
                        "Rebuild the VM with the matching phone-enabled release."
                    )
                configure(proc, settings, password, account)
                configured = True
                del password
            elif msg == "RELAY_PHONE_READY" and helper and configured and not active:
                helper.stdin.write(b"RELAY_PHONE_READY\n")
                helper.stdin.flush()
                if helper.stdout.readline() != b"RELAY_SERVE_READY\n":
                    raise SystemExit("Unable to verify private Serve. Stopping the VM.")
                active = True
                print(
                    "Private Serve verified. Press Ctrl+C to disconnect and stop the VM.",
                    flush=True,
                )
            elif msg == "RELAY_IMAGE_FAILED":
                raise SystemExit(
                    "Worker image could not start. Check the guest Docker log above."
                )
            elif (
                helper
                and not active
                and msg.startswith(("Open ", "Enroll within", "Unlock with"))
            ):
                raise SystemExit(
                    "Managed access was not confirmed. Update the VM bundle."
                )
            else:
                print(msg, flush=True)
    finally:
        try:
            if helper:
                shutdown_route(helper)
        finally:
            if proc:
                if not configured and proc.poll() is None:
                    # No credentials sent. Complete the init read with an empty
                    # password so it can unmount the disk safely.
                    proc.stdin.write(b"\n\n\n0\n\n\n\n")
                    proc.stdin.flush()
                stop(proc)
                reader.join(timeout=5)
                while not messages.empty():
                    event = messages.get_nowait()
                    if event in (
                        "RELAY_SHUTDOWN",
                        "RELAY_VAULT_BUSY",
                        "RELAY_IMAGE_LOAD_CANCELLED",
                    ):
                        print(event, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", nargs="?", type=Path, default=Path("vm-out"))
    parser.add_argument(
        "--phone",
        action="store_true",
        help="Manage private Tailscale Serve from the host",
    )
    parser.add_argument(
        "--passkey",
        action="store_true",
        help="Allow a verified phone passkey instead of requiring hardware attestation",
    )
    parser.add_argument(
        "--password-stdin",
        action="store_true",
        help="Read one line from a trusted secret manager",
    )
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        launch(parser.parse_args())
    except KeyboardInterrupt:
        pass

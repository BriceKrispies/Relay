"""Boot the disposable guest. Only the dedicated encrypted vault volume is persistent."""

import getpass
import os
import shutil
import subprocess
import sys
from pathlib import Path


def start(folder):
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
        "user,id=nic,hostfwd=tcp:127.0.0.1:8787-10.0.2.15:8788",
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


def configure(proc, settings, password):
    ca = (
        Path(settings["RELAY_ATTESTATION_CA"]).read_text().splitlines()
        if settings.get("RELAY_ATTESTATION_CA")
        else []
    )
    values = [
        settings.get("RELAY_ORIGIN", "http://localhost:8787"),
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


if __name__ == "__main__":
    folder = Path(sys.argv[1] if len(sys.argv) > 1 else "vm-out")
    password = getpass.getpass("Vault passphrase: ")
    if (
        len(password.encode()) < 16
        or getpass.getpass("Confirm passphrase: ") != password
    ):
        sys.exit("Use matching passphrases of at least 16 bytes")
    proc = start(folder)
    try:
        pending = True
        for line in proc.stdout:
            msg = line.decode(errors="replace").strip()
            if msg == "RELAY_INPUT" and pending:
                configure(proc, os.environ, password)
                pending = False
                del password
            elif msg == "RELAY_IMAGE_FAILED":
                raise SystemExit(
                    "Worker image could not start. Check the guest Docker log above."
                )
            else:
                print(msg, flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        stop(proc)

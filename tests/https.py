"""Linux HTTPS test. Isolated browser profile, temporary trust database and loopback TLS reverse proxy."""

import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

import local_tls
import psutil
from playwright.sync_api import expect, sync_playwright

binary = os.environ.get("TEST_BINARY", "target/release/relay")
domain = "relay-" + uuid.uuid4().hex + ".test.ts.net"
origin = "https://" + domain


def launch(mode):
    env = {
        "HOME": str(root),
        "PATH": os.environ["PATH"],
        "RELAY_ORIGIN": origin,
        "RELAY_AUTH": mode,
        "RELAY_DATA": str(root / mode),
        "RELAY_ATTESTATION_CA": str(root / "ca.pem"),
        "RELAY_AAGUID": str(uuid.uuid4()),
    }
    args = [binary, "--password-stdin"]
    if mode == "phone":
        cli = root / "tailscale"
        shutil.copyfile(Path(__file__).with_name("phone_fixture.py"), cli)
        cli.chmod(0o700)
        (root / "host").write_text(domain)
        env = {
            "PATH": str(root) + os.pathsep + os.environ["PATH"],
            "HOME": str(root),
            "RELAY_DATA": str(root / mode),
            "CODEX_API_KEY": "test-only",
            "ANTHROPIC_API_KEY": "test-only",
        }
        subprocess.run([binary, "phone-check"], env=env, timeout=15, check=True)
        assert not (root / mode).exists() and not (root / "route").exists()
        (root / "changed").touch()
        assert (
            subprocess.run(
                [binary, "phone-check"],
                env=env,
                timeout=15,
                capture_output=True,
                check=False,
            ).returncode
            != 0
        )
        (root / "changed").unlink()
        args.extend(["phone", "--passkey"])
    p = subprocess.Popen(
        args,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    p.stdin.write(b"disposable HTTPS vault passphrase\n")
    p.stdin.close()
    assert origin.encode() in p.stdout.readline()
    return p, p.stdout.readline().decode().strip().split()[-1]


with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
    root = Path(tmp)
    browser, loop = local_tls.start(pw, root, domain)
    for mode in ("passkey", "hardware", "phone"):
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.set_default_timeout(12000)
        key = page.context.new_cdp_session(page)
        key.send("WebAuthn.enable")
        key.send(
            "WebAuthn.addVirtualAuthenticator",
            {
                "options": {
                    "protocol": "ctap2",
                    "transport": "internal",
                    "ctap2Version": "ctap2_1",
                    "hasResidentKey": True,
                    "hasUserVerification": True,
                    "isUserVerified": True,
                    "automaticPresenceSimulation": True,
                }
            },
        )
        p, code = launch(mode)
        try:
            if mode == "phone":
                port = int((root / "route").read_text().rsplit(":", 1)[1])
                listeners = [
                    x.laddr
                    for x in psutil.Process(p.pid).net_connections(kind="tcp")
                    if x.status == psutil.CONN_LISTEN
                ]
                assert listeners == [("127.0.0.1", port)]
            response = page.goto(origin)
            assert response.headers["strict-transport-security"] == "max-age=31536000"
            assert page.evaluate("window.isSecureContext")
            page.fill("#code", code)
            page.click("#unlock")
            if mode == "hardware":
                expect(page.locator("#reason")).not_to_be_empty(timeout=12000)
                assert (
                    page.evaluate("async()=> (await fetch('/sessions')).status") == 401
                )
                assert page.evaluate(
                    "async()=> (await (await fetch('/mode')).json()).enroll"
                )
                print(
                    "Strict mode remained unenrolled with the virtual key.",
                    page.inner_text("#reason"),
                )
            else:
                expect(page.locator("#code")).to_be_hidden()
                page.click("#unlock")
                expect(page.locator("main")).to_be_visible()
                cookies = page.context.cookies()
                assert len(cookies) == 1
                cookie = cookies[0]
                assert (
                    cookie["name"] == "__Host-relay"
                    and cookie["secure"]
                    and cookie["httpOnly"]
                    and cookie["sameSite"] == "Strict"
                )
                assert (
                    page.evaluate("async()=> (await fetch('/sessions')).status") == 200
                )
                print(
                    "HTTPS, certificate validation, HSTS, passkey login and secure cookie passed"
                )
            if mode == "phone":
                (root / "changed").touch()
                assert p.wait(timeout=15) != 0
                print(
                    "Phone preflight, loopback, enrollment and stop on route change passed"
                )
        finally:
            page.close()
            p.terminate()
            p.wait()
    browser.close()
    loop.call_soon_threadsafe(loop.stop)

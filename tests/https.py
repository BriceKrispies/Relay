"""Linux HTTPS test. Isolated browser profile, temporary trust database and loopback TLS reverse proxy."""

import asyncio
import os
import shutil
import ssl
import subprocess
import tempfile
import threading
import uuid
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

binary = os.environ.get("TEST_BINARY", "target/release/relay")
domain = "relay-" + uuid.uuid4().hex + ".test.ts.net"
origin = "https://" + domain


async def pipe(reader, writer):
    try:
        while data := await reader.read(16384):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, ssl.SSLError):
        pass
    finally:
        writer.close()


async def proxy(reader, writer):
    backend_r, backend_w = await asyncio.open_connection("127.0.0.1", 8787)
    await asyncio.gather(pipe(reader, backend_w), pipe(backend_r, writer))


def command(*args):
    subprocess.run(args, cwd=root, check=True, capture_output=True)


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
    p = subprocess.Popen(
        [binary, "--password-stdin"],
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
    command(
        "openssl",
        "req",
        "-x509",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-subj",
        "/CN=Relay test CA",
        "-days",
        "1",
        "-keyout",
        "ca.key",
        "-out",
        "ca.pem",
        "-addext",
        "basicConstraints=critical,CA:TRUE",
    )
    command(
        "openssl",
        "req",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-subj",
        "/CN=" + domain,
        "-keyout",
        "server.key",
        "-out",
        "server.csr",
    )
    (root / "san").write_text(
        "subjectAltName=DNS:" + domain + "\nextendedKeyUsage=serverAuth\n"
    )
    command(
        "openssl",
        "x509",
        "-req",
        "-in",
        "server.csr",
        "-CA",
        "ca.pem",
        "-CAkey",
        "ca.key",
        "-CAcreateserial",
        "-days",
        "1",
        "-out",
        "server.pem",
        "-extfile",
        "san",
    )
    for rel in (".pki/nssdb", ".local/share/pki/nssdb"):
        db = root / rel
        db.mkdir(parents=True)
        command("certutil", "-N", "-d", "sql:" + str(db), "--empty-password")
        command(
            "certutil",
            "-A",
            "-d",
            "sql:" + str(db),
            "-n",
            "Relay test CA",
            "-t",
            "C,,",
            "-i",
            "ca.pem",
        )
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(root / "server.pem", root / "server.key")
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    server = asyncio.run_coroutine_threadsafe(
        asyncio.start_server(proxy, "127.0.0.1", 0, ssl=ctx), loop
    ).result(10)
    port = server.sockets[0].getsockname()[1]
    browser = pw.chromium.launch(
        executable_path=shutil.which("chromium"),
        env={
            "HOME": tmp,
            "PATH": os.environ["PATH"],
            "XDG_DATA_HOME": tmp + "/.local/share",
        },
        args=[
            "--no-proxy-server",
            f"--host-resolver-rules=MAP {domain} 127.0.0.1:{port}, EXCLUDE localhost",
        ],
    )
    for mode in ("passkey", "hardware"):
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
        finally:
            page.close()
            p.terminate()
            p.wait()
    browser.close()
    loop.call_soon_threadsafe(loop.stop)

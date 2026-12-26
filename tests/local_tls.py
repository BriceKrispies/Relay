"""Private HTTPS proxy and throwaway browser CA shared by integration tests."""

import asyncio
import os
import shutil
import ssl
import subprocess
import threading
from functools import partial


async def pipe(reader, writer):
    try:
        while data := await reader.read(16384):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, ssl.SSLError):
        pass
    finally:
        writer.close()


async def proxy(root, reader, writer):
    # The managed test uses a real temporary loopback socket and a simulated
    # Serve hop. Each new TLS connection forwards one browser request.
    route = root / "route"
    managed = route.exists()
    port = int(route.read_text().rsplit(":", 1)[1]) if managed else 8787
    if managed:
        try:
            headers = await reader.readuntil(b"\r\n\r\n")
        except asyncio.IncompleteReadError:
            writer.close()
            return
    backend_r, backend_w = await asyncio.open_connection("127.0.0.1", port)
    if managed:
        lines = [
            line
            for line in headers.split(b"\r\n")
            if line and not line.lower().startswith(b"connection:")
        ]
        backend_w.write(
            b"\r\n".join(lines)
            + b"\r\nX-Forwarded-Proto: https\r\nTailscale-User-Login: owner@example.test\r\nConnection: close\r\n\r\n"
        )
    await asyncio.gather(pipe(reader, backend_w), pipe(backend_r, writer))


def run_command(root, *args):
    subprocess.run(args, cwd=root, check=True, capture_output=True)


def start(pw, root, domain):
    tmp = str(root)
    command = partial(run_command, root)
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
        asyncio.start_server(partial(proxy, root), "127.0.0.1", 0, ssl=ctx), loop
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
    return browser, loop

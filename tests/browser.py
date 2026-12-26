"""Run against the purpose-built relay-test:gateway image with networking disabled."""

import json
import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

origin = "http://localhost:8787"
binary = os.environ.get("TEST_BINARY", "target/debug/relay")
password = b"only for this disposable test vault\n"


def run(*args, secret=password):
    return subprocess.run(
        [binary, "--password-stdin", *args],
        check=False,
        env=env,
        input=secret,
        capture_output=True,
        timeout=60,
    )


def launch():
    proc = subprocess.Popen(
        [binary, "--password-stdin"],
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    proc.stdin.write(password)
    proc.stdin.close()
    assert origin.encode() in proc.stdout.readline()
    return proc, proc.stdout.readline().decode().strip().split()[-1]


def virtual_key(page):
    session = page.context.new_cdp_session(page)
    session.send("WebAuthn.enable")
    session.send(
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
    return session


def sign_in():
    page.goto(origin)
    page.click("#unlock")
    expect(page.locator("main")).to_be_visible(timeout=8000)


def send(prompt, expected):
    page.fill("textarea", prompt)
    page.click("#submit")
    if prompt.startswith("FIRST_TURN") and page.inner_text("strong") == "Claude Code":
        expect(page.locator(".delta")).to_contain_text("Local", timeout=90000)
        expect(page.locator("#submit")).to_be_disabled()
    page.wait_for_function(
        "(text)=>document.querySelector('article').innerText.includes(text)||document.querySelector('.error')",
        arg=expected,
        timeout=90000,
    )
    assert expected in page.inner_text("article"), page.inner_text("article")
    expect(page.locator("#submit")).to_be_enabled(timeout=30000)
    assert "Turn failed" not in page.inner_text("article")


def choose(provider):
    page.click("#menu")
    page.click("#" + provider)


with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
    root = Path(tmp)
    env = {
        k: v
        for k, v in os.environ.items()
        if k in ("HOME", "PATH", "DOCKER_HOST", "DOCKER_CONFIG", "XDG_RUNTIME_DIR")
    }
    fixture = subprocess.Popen(
        ["node", "tests/provider.cjs"], stdout=subprocess.PIPE, text=True
    )
    port = fixture.stdout.readline().strip()
    assert port.isdigit()
    env.update(
        RELAY_TEST_PORT=port,
        CODEX_API_KEY="test-canary-codex",
        ANTHROPIC_API_KEY="test-canary-claude",
        RELAY_DATA=str(root / "data"),
        RELAY_ORIGIN=origin,
        RELAY_AUTH="passkey",
        RELAY_IMAGE="relay-test:gateway",
    )
    browser = pw.chromium.launch(executable_path=shutil.which("chromium"))
    page = browser.new_page(
        viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True
    )
    page.set_default_timeout(10000)
    page.on("pageerror", lambda e: print("JS error", e, flush=True))

    key = virtual_key(page)
    api = page.request
    proc, code = launch()
    try:
        assert api.get(origin + "/sessions").status == 401
        assert (
            api.post(
                origin + "/pair", headers={"Origin": origin}, data="invalid"
            ).status
            == 401
        )
        page.goto(origin)
        page.fill("#code", code)
        page.click("#unlock")
        expect(page.locator("#code")).to_be_hidden(timeout=8000)
        assert api.get(origin + "/sessions").status == 401
        page.click("#unlock")
        expect(page.locator("main")).to_be_visible(timeout=8000)
        assert (
            api.post(
                origin + "/sessions",
                headers={"Origin": "https://example.org"},
                data="codex",
            ).status
            == 403
        )
        print(
            "WebAuthn registration, verification and origin checks passed", flush=True
        )
        if os.getenv("RELAY_LOAD_TEST") == "1":
            from load import exercise

            exercise(page, origin)
            raise SystemExit(0)
        for provider in ("codex", "claude"):
            choose(provider)
            page.click("#menu")
            # Hold the create response until a file has been selected.
            page.evaluate("""()=>{
              const request=window.fetch;
              window.fetch=async (url,options)=>{
                if(url==='/sessions'&&options?.method==='POST'){
                  window.fetch=request;
                  const reply=await request(url,options);
                  await new Promise(done=>window.releaseCreate=done);
                  return reply;
                }
                return request(url,options);
              }
            }""")
            page.click("#create")
            page.wait_for_function("()=>window.releaseCreate")
            page.set_input_files(
                "#file",
                {"name": "in.txt", "mimeType": "text/plain", "buffer": b"hello"},
            )
            page.evaluate("()=>{window.releaseCreate();delete window.releaseCreate}")
            expect(page.locator("aside")).to_be_hidden()
            expect(page.locator("#submit")).to_be_enabled()
            expect(page.locator("#files")).to_contain_text("in.txt")
            before = api.get(origin + "/sessions").json()
            empty = next(
                r for r in before if r["provider"] == provider and not r["title"]
            )
            send("FIRST_TURN upload <b>example</b>", "Local reply")
            after = api.get(origin + "/sessions").json()
            updated = next(r for r in after if r["id"] == empty["id"])
            assert updated["title"].startswith("FIRST_TURN") and not updated["busy"]
            assert updated["time"] >= empty["time"]
            assert "<b>example</b>" in page.inner_text("article")
            expect(page.locator("article a")).to_have_count(3)
            with page.expect_download() as d:
                page.get_by_text("↓ answer.txt").click()
            assert (
                d.value.suggested_filename == "answer.txt"
                and d.value.path().read_bytes() == b"hello world"
            )
            with page.expect_download() as transcript:
                page.get_by_text("↓ transcript.jsonl").click()
            folder = root / (provider + "-logs")
            folder.mkdir()
            transcript.value.save_as(folder / "transcript.jsonl")
            send("NEXT_TURN", "Resumed reply")
            page.reload()
            expect(page.locator("article")).to_contain_text("Resumed reply")
            print(
                provider,
                "real CLI inside offline Docker, files, resume, replay passed",
                flush=True,
            )
        proc.terminate()
        proc.wait()
        vault = root / "data"
        for path in vault.rglob("*"):
            if path.is_file():
                data = path.read_bytes()
                assert (
                    b"FIRST_TURN" not in data
                    and b"Local reply" not in data
                    and b"hello world" not in data
                )
        assert (
            run(
                "import", "codex", str(root), secret=b"another incorrect password\n"
            ).returncode
            != 0
        )
        print("Vault persistence and wrong-passphrase rejection passed", flush=True)
        for provider in ("codex", "claude"):
            from_cli = run("import", provider, str(root / (provider + "-logs")))
            assert b"Imported 1" in from_cli.stdout, (from_cli.stdout, from_cli.stderr)
            print(provider, "import of CLI-generated JSONL passed", flush=True)
            folder = root / provider
            folder.mkdir()
            sid = str(uuid.uuid4())
            events = (
                [
                    {"type": "session_meta", "payload": {"id": sid}},
                    {
                        "type": "event_msg",
                        "payload": {"type": "user_message", "message": "ARCHIVED_TEXT"},
                    },
                    {
                        "type": "event_msg",
                        "payload": {
                            "type": "agent_message",
                            "message": "Previous reply",
                        },
                    },
                ]
                if provider == "codex"
                else [
                    {
                        "type": "user",
                        "sessionId": sid,
                        "message": {"content": "ARCHIVED_TEXT"},
                    },
                    {
                        "type": "assistant",
                        "sessionId": sid,
                        "message": {
                            "content": [{"type": "text", "text": "Previous reply"}]
                        },
                    },
                ]
            )
            (folder / "session.jsonl").write_text("\n".join(map(json.dumps, events)))
            for expected in [b"Imported 1", b"already present 1"]:
                r = run("import", provider, str(folder))
                assert expected in r.stdout, (r.stdout, r.stderr)
            with (folder / "session.jsonl").open("a") as log:
                record = (
                    {
                        "type": "event_msg",
                        "payload": {"type": "agent_message", "message": "Followup"},
                    }
                    if provider == "codex"
                    else {
                        "type": "assistant",
                        "sessionId": sid,
                        "message": {"content": "Followup"},
                    }
                )
                log.write("\n" + json.dumps(record))
            assert b"updated 1" in run("import", provider, str(folder)).stdout
        legacy = root / "old" / str(uuid.uuid4())
        legacy.mkdir(parents=True)
        (legacy / "provider").write_text("codex")
        old_name = uuid.uuid4().hex + "-legacy.txt"
        (legacy / "files").mkdir()
        (legacy / "files" / old_name).write_bytes(b"archived attachment")
        (legacy / "events").write_text(
            json.dumps({"role": "user", "text": "Legacy prompt", "files": [old_name]})
            + "\n"
        )
        assert b"Imported 1" in run("import", "legacy", str(legacy.parent)).stdout
        proc, _ = launch()
        assert api.get(origin + "/sessions").status == 401
        sign_in()
        for name in ("codex", "claude"):
            choose(name)
            page.click("#menu")
            choices = page.locator("#list button")
            titles = choices.all_text_contents()
            assert all("<environment_context>" not in title for title in titles)
            index = next(
                i
                for i, t in enumerate(titles)
                if t.startswith("Archive · ")
                and "ARCHIVED_TEXT" not in t
                and "Legacy prompt" not in t
            )
            choices.nth(index).click()
            expect(page.locator("article")).to_contain_text("FIRST_TURN")
            expect(page.locator("article")).to_contain_text("Local reply")
            page.click("#menu")
            if name == "codex":
                page.get_by_text("Archive · Legacy prompt").click()
                with page.expect_download() as download:
                    page.get_by_text("↓ legacy.txt").click()
                assert download.value.path().read_bytes() == b"archived attachment"
                print("Legacy migration with attachment passed", flush=True)
                page.click("#menu")
            page.get_by_text("Archive · ARCHIVED_TEXT").click()
            expect(page.locator("article")).to_contain_text("Followup")
            expect(page.locator("article")).to_contain_text("Previous reply")
            page.click("#fork")
            send("FORK_TEST", "Archive included")
            print(
                name,
                "import, deduplication and isolated continuation passed",
                flush=True,
            )
        if os.getenv("RELAY_RECOVERY_TEST") == "1":
            choose("claude")
            page.click("#menu")
            page.click("#create")
            expect(page.locator("#submit")).to_be_enabled()
            page.fill("textarea", "FIXTURE_INTERRUPT_STREAM")
            page.click("#submit")
            expect(page.locator("article .error")).to_have_count(1, timeout=90000)
            expect(page.locator("#submit")).to_be_enabled(timeout=30000)
            page.fill("textarea", "Retry after a provider outage")
            page.click("#submit")
            expect(page.locator("article")).to_contain_text(
                "Local reply", timeout=90000
            )
            expect(page.locator("#submit")).to_be_enabled(timeout=30000)
            expect(page.locator("article .error")).to_have_count(1)
            print(
                "Partial provider message, dropped stream and same-session recovery passed"
            )
        page.click("#menu")
        page.click("#logout")
        expect(page.locator("#gate")).to_be_visible()
        assert api.get(origin + "/sessions").status == 401
        proc.terminate()
        proc.wait()
        assert run("reset-device").returncode == 0
        print("Restart, passkey persistence and logout passed", flush=True)
    finally:
        proc.terminate()
        proc.wait()
        browser.close()
        fixture.terminate()
        fixture.wait()

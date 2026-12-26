"""Render the Rust parser's expected messages in an isolated browser with no provider traffic."""

import json
import shutil
import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

root = Path(__file__).resolve().parents[1]
items = json.loads((root / "tests/conversations.json").read_text())
out = Path(sys.argv[1]) if len(sys.argv) > 1 else None
if out:
    out.mkdir(parents=True, exist_ok=True)


def asset(route):
    name = route.request.url.split("?")[0].split("/")[-1] or "index.html"
    if name in {"index.html", "app.js", "style.css"}:
        route.fulfill(path=root / "web" / name)
    else:
        route.abort()


def capture(page, name):
    page.evaluate("()=>document.fonts.ready")
    assert page.evaluate("""()=>document.documentElement.scrollWidth<=innerWidth &&
      document.querySelector('article').scrollWidth<=document.querySelector('article').clientWidth+1"""), (
        name
    )
    if out:
        page.screenshot(path=out / (name + ".png"))


with sync_playwright() as engine:
    browser = engine.chromium.launch(executable_path=shutil.which("chromium"))
    page = browser.new_page(
        viewport={"width": 1360, "height": 960}, timezone_id="UTC", locale="en-US"
    )
    page.set_default_timeout(5000)
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.route("**/*", asset)
    page.add_init_script(
        "const sessions="
        + json.dumps(items)
        + """;
    window.fetch=async path=>{
      if(path!='/sessions')throw Error('Unexpected request');
      const start=location.hash.slice(1);
      const rows=sessions.map(({events,...row})=>row);
      return new Response(JSON.stringify(rows.sort((a,b)=>Number(b.id===start)-Number(a.id===start))))
    };
    window.EventSource=class extends EventTarget{
      constructor(url){
        super();
        const session=sessions.find(x=>x.id===url.split('/').at(-1));
        let index=0;
        const next=()=>{
          if(this.closed)return;
          if(index===session.events.length){
            window.fixtureSent=true;
            this.dispatchEvent(new MessageEvent("state",{data:String(!!session.busy)}));
            return;
          }
          const row=session.events[index++].out;
          if(row)this.onmessage({data:JSON.stringify(row)});
          this.timer=setTimeout(next,20)
        };
        this.timer=setTimeout(next,0);
      }
      close(){this.closed=true;clearTimeout(this.timer)}
    };
    """
    )
    names = ["codex", "claude", "diff", "streaming", "recovery", "archive", "literal"]
    for index, item in enumerate(items):
        page.set_viewport_size({"width": 1360, "height": 960})
        page.goto("http://localhost:8787/?case=" + item["id"] + "#" + item["id"])
        expect(page.locator("#topic")).to_have_text(item["title"])
        page.wait_for_function("()=>window.fixtureSent")
        page.mouse.move(0, 0)
        if index == 0:
            expect(page.locator("pre")).to_contain_text("events.chunks")
            expect(page.locator(".task")).to_have_count(2)
            expect(page.locator("article a")).to_have_count(1)
        if index == 1:
            expect(page.locator("tbody tr,table>tr")).to_have_count(4)
            expect(page.locator("blockquote")).to_have_count(1)
            expect(page.locator("article a")).to_have_count(2)
            assert page.inner_text("article").count("Layout work") == 1
        if index == 2:
            expect(page.locator(".add")).to_have_count(2)
        if index == 3:
            expect(page.locator("#state")).to_contain_text("Working")
            expect(page.locator("#submit")).to_be_disabled()
            expect(page.locator(".activity")).to_have_count(2)
        if index == 4:
            expect(page.locator(".error")).to_have_count(1)
            expect(page.locator("ol li")).to_have_count(3)
        if index == 5:
            expect(page.locator("#archive")).to_be_visible()
            expect(page.locator("article small")).to_have_count(2)
        if index == 6:
            expect(page.locator("pre")).to_contain_text("x" * 400)
            expect(page.locator("article")).to_contain_text("<b>plain</b>")
            expect(page.locator("article img")).to_have_count(0)
        page.evaluate("()=>document.activeElement.blur()")
        capture(page, names[index] + "-desktop")
        for width, height in [(320, 568), (844, 390), (412, 915)]:
            page.set_viewport_size({"width": width, "height": height})
            page.evaluate(
                "()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(()=>done(1))))"
            )
            capture(page, names[index] + "-" + str(width))
        if index == 0:
            page.evaluate("""() => Object.defineProperty(navigator, "clipboard", {
              value: {writeText: async text => window.copied = text}
            })""")
            page.click(".codebar button")
            expect(page.locator(".codebar button")).to_have_text("Copied")
            assert page.evaluate("window.copied") == page.text_content("pre")
            page.click("#menu")
            capture(page, "sessions")
        print(names[index], "passed")
    assert not errors, errors
    browser.close()

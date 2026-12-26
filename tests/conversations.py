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


def canvas(page):
    return page.evaluate("()=>getComputedStyle(document.body).backgroundColor")


def capture(page, name):
    page.evaluate("()=>document.fonts.ready")
    assert page.evaluate("""()=>document.documentElement.scrollWidth<=innerWidth &&
      document.querySelector('article').scrollWidth<=document.querySelector('article').clientWidth+1"""), (
        name
    )
    expect(page.locator("html")).to_have_attribute("data-mode", "system")
    colors = {}
    for scheme, prefix in [("light", ""), ("dark", "dark-")]:
        page.emulate_media(color_scheme=scheme)
        page.wait_for_function(
            "(mode)=>matchMedia('(prefers-color-scheme: '+mode+')').matches",
            arg=scheme,
        )
        colors[scheme] = canvas(page)
        if out:
            page.screenshot(path=out / (prefix + name + ".png"))
    assert colors["light"] != colors["dark"]
    return colors


def check_appearance(page, colors):
    # The OS is dark. Select a light override by keyboard, reload the page
    # and check both the visual state and the selected button's accessible state.
    menu = page.locator("#menu")
    appearance = page.get_by_role("group", name="Appearance")
    light = appearance.get_by_role("button", name="Light theme")
    dark = appearance.get_by_role("button", name="Dark theme")
    system = appearance.get_by_role("button", name="System theme")
    for width, height in [(320, 568), (844, 390)]:
        page.set_viewport_size({"width": width, "height": height})
        menu.click()
        expect(menu).to_have_attribute("aria-expanded", "true")
        expect(system).to_have_attribute("aria-pressed", "true")
        for button in (system, light, dark):
            expect(button).to_be_in_viewport(ratio=1)
        light.press("Enter")
        expect(light).to_have_attribute("aria-pressed", "true")
        assert canvas(page) == colors["light"]
        page.reload()
        menu.click()
        expect(light).to_have_attribute("aria-pressed", "true")
        assert canvas(page) == colors["light"]
        dark.click()
        page.emulate_media(color_scheme="light")
        assert canvas(page) == colors["dark"]
        system.click()
        assert canvas(page) == colors["light"]
        page.emulate_media(color_scheme="dark")
        assert canvas(page) == colors["dark"]
        system.press("Escape")
        expect(menu).to_be_focused()
        expect(page.locator("aside")).to_be_hidden()
    print("Theme override, persistence, system fallback and keyboard access passed")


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
    # A fresh browser starts dark even when the device is light.
    page.emulate_media(color_scheme="light")
    page.goto("http://localhost:8787/")
    appearance = page.get_by_role("group", name="Appearance")
    expect(appearance.get_by_role("button", name="Dark theme")).to_have_attribute(
        "aria-pressed", "true"
    )
    dark_canvas = canvas(page)
    appearance.get_by_role("button", name="System theme").click()
    light_canvas = canvas(page)
    assert light_canvas != dark_canvas
    page.reload()
    expect(appearance.get_by_role("button", name="System theme")).to_have_attribute(
        "aria-pressed", "true"
    )
    assert canvas(page) == light_canvas
    page.emulate_media(color_scheme="dark")
    assert canvas(page) == dark_canvas
    print("Dark default and saved System choice passed")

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
            colors = capture(page, "sessions")
        print(names[index], "passed")
    check_appearance(page, colors)
    assert not errors, errors
    browser.close()

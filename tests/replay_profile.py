"""Compare UI replay builds in Chromium with the same synthetic workload."""

import argparse
import json
import shutil
from pathlib import Path

from playwright.sync_api import sync_playwright


def cpu():
    p = Path("/sys/fs/cgroup/cpu.stat")
    return (
        int(
            dict(line.split() for line in p.read_text().splitlines()).get(
                "throttled_usec", 0
            )
        )
        if p.exists()
        else 0
    )


def measure(browser, root, slow):
    page = browser.new_page(
        viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True
    )

    def asset(route):
        name = route.request.url.split("/")[-1] or "index.html"
        if name in {"index.html", "app.js", "style.css"}:
            route.fulfill(path=root / name)
        else:
            route.abort()

    page.route("**/*", asset)
    page.add_init_script(path="tests/load.js")
    page.goto("http://localhost:8787/")
    page.wait_for_function("()=>window.feed")
    session = page.context.new_cdp_session(page)
    session.send("Emulation.setCPUThrottlingRate", {"rate": slow})
    session.send("Performance.enable")

    def metrics():
        return {
            x["name"]: x["value"]
            for x in session.send("Performance.getMetrics")["metrics"]
        }

    page.locator("textarea").focus()
    base = metrics()
    before = cpu()
    page.evaluate("""()=>{
      window.sample={keys:[],frames:[]};
      document.addEventListener("keydown",e=>sample.keys.push(performance.now()-e.timeStamp));
      if(PerformanceObserver.supportedEntryTypes.includes('long-animation-frame')){
        new PerformanceObserver(l=>{for(const f of l.getEntries()){
          sample.frames.push([Math.round(f.duration), Math.round(f.scripts.reduce((s,v)=>s+v.duration,0)),
          f.styleAndLayoutStart?Math.round(f.startTime+f.duration-f.styleAndLayoutStart):0,
          f.scripts.map(s=>[s.sourceFunctionName||s.invoker,Math.round(s.duration),
                            Math.round(s.forcedStyleAndLayoutDuration)]).sort((a,b)=>b[1]-a[1]).slice(0,3),Math.round(f.startTime)])
        }}).observe({type:'long-animation-frame'});
      }
      sample.t=performance.now();startReplay()
    }""")
    page.keyboard.type("typing while replaying", delay=12)
    page.wait_for_function(
        "()=>document.querySelector('article .delta')?.textContent.endsWith('LAST')",
        timeout=30000,
    )
    # Include the final deferred scroll and allow performance entries to arrive.
    data = page.evaluate("""async ()=>{
      const frame=()=>new Promise(resolve=>requestAnimationFrame(resolve));
      await frame(); await frame(); await frame();
      const result=finishReplay();
      const elapsed=Math.round(performance.now()-sample.t);
      await frame();
      const {start,end}=result.worstFrame;
      const sorted=sample.frames.sort((a,b)=>b[0]-a[0]);
      return {...result,elapsed,key_delay:Math.round(Math.max(...sample.keys)),
        slowest:sorted[0],overlapping:sorted.filter(f=>f[4]<end&&f[4]+f[0]>start)};
    }""")
    end = metrics()
    data.update(
        throttle_ms=round((cpu() - before) / 1000),
        layout_ms=round(1000 * (end["LayoutDuration"] - base["LayoutDuration"])),
        layouts=end["LayoutCount"] - base["LayoutCount"],
        script_ms=round(1000 * (end["ScriptDuration"] - base["ScriptDuration"])),
    )
    assert page.locator("textarea").input_value() == "typing while replaying"
    assert data["messages"] == 1801 and data["characters"] == 12000
    page.close()
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("roots", type=Path, nargs="+")
    parser.add_argument("--slow", type=int, default=1)
    parser.add_argument("--runs", type=int, default=3)
    args = parser.parse_args()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=shutil.which("chromium"))
        for i in range(args.runs):
            for root in args.roots[:: (-1 if i % 2 else 1)]:
                print(
                    json.dumps(
                        dict(
                            build=str(root),
                            run=i + 1,
                            **measure(browser, root, args.slow),
                        )
                    ),
                    flush=True,
                )
        browser.close()

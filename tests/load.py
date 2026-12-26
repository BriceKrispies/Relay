"""Finite local functional load checks against a fresh browser.py test vault."""

from playwright.sync_api import expect


def exercise(page, origin):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    assert origin == "http://localhost:8787"
    server_workload(page)
    # A warm snapshot must be invalidated before create returns.
    assert page.evaluate("""async () => {
      const before=await (await fetch('/sessions')).json();
      const id=await (await fetch('/sessions',{method:'POST',body:'claude'})).text();
      const after=await (await fetch('/sessions')).json();
      return after.length===before.length+1 &&
        after.some(row=>row.id===id && row.provider==='claude' && !row.busy);
    }""")
    replay(page, errors)


def server_workload(page):
    result = page.evaluate("""async () => {
      const ids=[], times=[];
      // page.evaluate has no default deadline. Report a stalled phase explicitly.
      async function request(phase,url,options={}){
        try {
          return await fetch(url,{...options,signal:AbortSignal.timeout(45000)});
        } catch (error) {
          throw Error(phase+' after '+ids.length+' creates and '+times.length+' reads: '+error);
        }
      }
      async function pool(count,fn){
        let index=0;
        await Promise.all(Array.from({length:4},async()=>{
          while(index<count) await fn(index++);
        }));
      }
      await pool(120,async i=>{
        const r=await request('create','/sessions',{method:'POST',body:i%2?'claude':'codex'});
        if(!r.ok)throw Error('create '+r.status);
        ids.push(await r.text());
      });
      const bad=[[],[['prompt',' ']], [['prompt','x'.repeat(64001)]],
         [['prompt','a'],['prompt','b']], [['other','x']], [['prompt','ok'],['file','no file']],
         [['prompt','ok'],['file',new File(['n'],'emoji😀.txt')]],
         [['prompt','ok'],...Array.from({length:9},()=>['file',new File(['n'],'demo.txt')])]];
      for(const fields of bad){
        const body=new FormData();
        for(const pair of fields)body.append(...pair);
        const r=await request('form','/sessions/'+ids[0],{method:'POST',body});
        if(r.status!==400)throw Error('form '+r.status);
      }
      const run=performance.now();
      await pool(80,async()=>{
        const before=performance.now();
        const r=await request('read','/sessions');
        const rows=await r.json();
        if(!r.ok||rows.length!==ids.length||rows.some(x=>x.busy||x.title))throw Error('state');
        times.push(performance.now()-before);
      });
      const first_ms=Math.round(times[0]);
      times.sort((a,b)=>a-b);
      return {created:ids.length,rejected:bad.length,reads:times.length,first_ms,elapsed_ms:Math.round(performance.now()-run),p95_ms:Math.round(times[75])};
    }""")
    print("Local server", result, flush=True)


def replay(page, errors):
    # Controlled UI fixture. No provider or external traffic.
    page.add_init_script(path="tests/load.js")
    if page.url == "about:blank":
        page.goto("http://localhost:8787/")
    else:
        page.reload()
    expect(page.locator("main")).to_be_visible()
    page.wait_for_function("()=>window.feed")
    page.evaluate("""()=>{
      const log=document.querySelector('article');
      window.peakInsert=0;
      const append=log.append.bind(log);
      log.append=(fragment)=>{
        peakInsert=Math.max(peakInsert,fragment.querySelectorAll('section').length);
        append(fragment);
      };
      startReplay();
    }""")
    page.locator("textarea").press_sequentially("typing while replaying", delay=12)
    page.wait_for_function(
        "()=>document.querySelector('article .delta')?.textContent.endsWith('LAST')",
        timeout=30000,
    )
    expect(page.locator("textarea")).to_have_value("typing while replaying")
    metrics = page.evaluate("finishReplay()")
    page.wait_for_function(
        "()=>{const a=document.querySelector('article');return a.scrollHeight-a.scrollTop-a.clientHeight<60}",
        timeout=3000,
    )
    print("Replay", metrics, flush=True)
    assert 0 < page.evaluate("peakInsert") <= 64
    assert metrics["messages"] == 1801 and metrics["characters"] == 12000
    assert metrics["p95_ms"] < 100 and metrics["worst_ms"] < 500
    # Confirm every record after timing so the assertion cannot affect frame gaps.
    assert page.evaluate("""()=>{
      const messages = [...document.querySelectorAll('article section')];
      return messages.slice(0,-1).every((m,i) =>
        m.classList.contains(i%2 ? 'assistant':'user') &&
        m.lastChild.data === 'Message '+i+' '+'word '.repeat(30)) &&
        messages.at(-1).lastChild.data === 'a'.repeat(12000)+'LAST';
    }""")
    # Reading an earlier message must survive a new chunk and its deferred scroll.
    page.evaluate("""async () => {
      const frame=()=>new Promise(resolve=>requestAnimationFrame(resolve));
      await frame(); await frame();
      const article=document.querySelector("article");
      article.scrollTop=0;
      await frame(); await frame();
      feed.onmessage({data:JSON.stringify({role:"delta",text:"MORE"})});
    }""")
    page.wait_for_function(
        "()=>document.querySelector('article .delta')?.textContent.endsWith('MORE')",
        timeout=3000,
    )
    page.evaluate(
        "()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(1))))"
    )
    assert page.evaluate("""()=>{
      const a=document.querySelector('article');
      return a.textContent.endsWith("MORE") && a.scrollTop < a.clientHeight
    }""")
    for w, h in [(320, 568), (390, 844), (844, 390), (1280, 800)]:
        page.set_viewport_size({"width": w, "height": h})
        page.set_input_files(
            "#file",
            {"name": "x" * 80 + ".txt", "mimeType": "text/plain", "buffer": b"text"},
        )
        assert page.evaluate("""()=>document.documentElement.scrollWidth<=innerWidth &&
        ['article','#submit','#attach','textarea','header'].every(s=>{
          const b=document.querySelector(s).getBoundingClientRect();
          return b.width>0 && b.left>=0 && b.right<=innerWidth+1 && b.bottom<=innerHeight+1 && b.height>0;
        })"""), (w, h)
    page.set_viewport_size({"width": 390, "height": 844})
    # A delayed create may finish after someone has already switched sessions.
    page.evaluate("""()=>{
      const request=window.fetch;
      window.fetch=(url,options)=>url==='/sessions'&&options?.method==='POST'?
        new Promise(resolve=>window.completeCreate=()=>resolve(new Response('delayed'))):request(url,options);
    }""")
    page.click("#menu")
    page.click("#create")
    page.click("#menu")
    page.click("#claude")
    page.fill("textarea", "keep this draft")
    page.evaluate("completeCreate()")
    expect(page.locator("strong")).to_have_text("Claude Code")
    expect(page.locator("textarea")).to_have_value("keep this draft")
    page.click("#menu")
    page.click("#codex")
    for invalid in [
        "{",
        "null",
        '{"role":"delta","text":42}',
        '{"role":"files","files":[null]}',
    ]:
        page.evaluate("(s)=>feed.onmessage({data:s})", invalid)
        expect(page.locator("#state")).to_have_text("Stream paused")
        page.click("#menu")
        page.fill("#search", "session 4999")
        page.locator("#list button").first.click()
        expect(page.locator("#submit")).to_be_enabled()
    page.evaluate("feed.onerror()")
    expect(page.locator("#state")).to_have_text("Reconnecting…")
    page.evaluate("feed.dispatchEvent(new MessageEvent('state',{data:'false'}))")
    expect(page.locator("#state")).to_have_text("● Ready")
    # A failed send must leave the operator's prompt available.
    page.evaluate("""()=>{
      const request=window.fetch;
      window.fetch=(url,options)=>url.startsWith('/sessions/')&&options?.method==='POST'?
        Promise.reject(new TypeError('Simulated offline')):request(url,options)
    }""")
    page.fill("textarea", "pending prompt")
    page.click("#submit")
    expect(page.locator("#notice")).to_contain_text("Simulated offline")
    expect(page.locator("textarea")).to_have_value("pending prompt")
    expect(page.locator("#submit")).to_be_enabled()
    assert not errors, errors
    print("Four layouts, malformed event recovery and reconnect passed")


if __name__ == "__main__":
    import shutil
    from pathlib import Path

    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=shutil.which("chromium"))
        page = browser.new_page(
            viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True
        )

        def asset(route):
            name = route.request.url.split("/")[-1] or "index.html"
            if name in {"index.html", "app.js", "style.css"}:
                route.fulfill(path=Path("web") / name)
            else:
                route.abort()

        page.route("**/*", asset)
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        replay(page, errors)
        browser.close()

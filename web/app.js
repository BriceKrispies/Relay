"use strict";
const $ = (s) => document.querySelector(s),
  node = (tag, text, cls) => {
    const el = document.createElement(tag);
    el.textContent = text || "";
    if (cls) el.className = cls;
    return el;
  };
const log = $("article"),
  form = $("#compose"),
  nav = $("aside"),
  names = { codex: "Codex", claude: "Claude Code" };
// Keep the preference local to this origin. Private browsing may disable storage.
const themeKey = "relay.appearance";
const scheme = matchMedia("(prefers-color-scheme: dark)");
function updateChrome() {
  const mode = document.documentElement.dataset.mode;
  const dark = mode === "dark" || (mode === "system" && scheme.matches);
  $('meta[name="theme-color"]').content = dark ? "#131518" : "#fcfbf8";
}
function applyTheme(value) {
  const mode = ["light", "system"].includes(value) ? value : "dark";
  document.documentElement.dataset.mode = mode;
  for (const b of document.querySelectorAll("button[data-mode]"))
    b.setAttribute("aria-pressed", String(mode === b.dataset.mode));
  updateChrome();
}
for (const target of [$("#gate"), $(".preferences")]) {
  const group = $("#appearance").content.cloneNode(true);
  for (const b of group.querySelectorAll("button"))
    b.onclick = () => {
      applyTheme(b.dataset.mode);
      try {
        localStorage.setItem(themeKey, b.dataset.mode);
      } catch {}
    };
  target.append(group);
}
let storedMode;
try {
  storedMode = localStorage.getItem(themeKey);
} catch {}
applyTheme(storedMode);
scheme.addEventListener("change", updateChrome);
window.addEventListener("storage", (e) => {
  if (!e.key || e.key === themeKey) applyTheme(e.newValue);
});

let provider = "codex",
  id = "",
  rows = [],
  stream,
  last,
  drafts = {},
  busy = false;
let selection = 0,
  submitting = false;
let revision = 0,
  listLimit = 80;
function disconnect() {
  selection++;
  submitting = false;
  stream?.close();
  stream = null;
  revision++;
}
async function gate() {
  disconnect();
  id = "";
  last = null;
  log.replaceChildren();
  form.reset();
  $("#files").replaceChildren();
  drafts = {};
  rows = [];
  $("#list").replaceChildren();
  $("main").hidden = true;
  $("#gate").hidden = false;
  $("#unlock").disabled = true;
  try {
    const response = await fetch("/mode");
    const mode = await response.json();
    $("#code").hidden = !mode.enroll;
    $("#code").required = mode.enroll;
    const device = mode.hardware ? "hardware security key" : "passkey";
    $("#instructions").textContent = mode.enroll
      ? "Check that this address matches your Relay terminal. Enter its one-time code to register your " +
        device +
        "."
      : "Verify your identity with the registered " + device + ".";
    $("#unlock").textContent = mode.enroll ? "Register " + device : "Sign in";
    $("#unlock").disabled = false;
  } catch {
    $("#reason").textContent = "Unable to reach Relay. Reload to retry.";
  }
}
async function api(url, body) {
  const r = await fetch(
    url,
    body === undefined ? {} : { method: "POST", body },
  );
  if (r.status === 401) {
    await gate();
    throw Error("Verification failed or expired. Try again.");
  }
  if (!r.ok)
    throw Error(
      {
        400: "Check prompt and file names. Use simple ASCII names.",
        409: "This session is still running.",
        413: "Attachments too large. Limit is 16 MiB per request.",
      }[r.status] || "Request failed (" + r.status + ")",
    );
  return r.text();
}
function notice(e) {
  $("#notice").textContent = e.message;
}
async function refresh() {
  const rev = ++revision;
  const data = JSON.parse(await api("/sessions"));
  if (rev !== revision) return;
  if (
    !Array.isArray(data) ||
    !data.every(
      (r) =>
        r &&
        typeof r.title === "string" &&
        typeof r.id === "string" &&
        Object.hasOwn(names, r.provider),
    )
  )
    throw Error("Invalid session list. Refresh to retry.");
  rows = data;
  render();
}
function render() {
  $("#room").dataset.provider = provider;
  $("#topic").textContent =
    rows.find((r) => r.id === id)?.title || "New conversation";

  $("#list").replaceChildren();
  $("textarea").placeholder = "Message " + names[provider] + "…";
  for (const p of Object.keys(names)) {
    $("#" + p).classList.toggle("active", p === provider);
    $("#" + p).setAttribute("aria-pressed", String(p === provider));
  }
  const filter = $("#search").value.toLowerCase();
  const matches = rows.filter(
    (x) => x.provider === provider && x.title.toLowerCase().includes(filter),
  );
  for (const r of matches.slice(0, listLimit)) {
    const b = node(
      "button",
      (r.archive ? "Archive · " : r.busy ? "● " : "") +
        (r.title || "New session"),
      r.id === id ? "active" : "",
    );
    if (r.id === id) b.setAttribute("aria-current", "page");
    b.title = b.textContent;
    b.onclick = () => select(r.id);
    $("#list").append(b);
  }
  if (matches.length > listLimit) {
    const more = node("button", "Show more sessions");
    more.onclick = () => {
      listLimit += 80;
      render();
    };
    $("#list").append(more);
  }
}
function status(running) {
  busy = running;
  $("#state").classList.toggle("working", busy);
  $("#state").textContent = busy ? "● Working" : "● Ready";
  $("#submit").disabled = busy || submitting;
}
// Keep following on reflow, but respect a user who scrolls back to read.
let follow = true,
  previousTop = 0;
function bottom() {
  if (follow && log.clientHeight) {
    log.scrollTop = log.scrollHeight;
    previousTop = log.scrollTop;
  }
}
log.onscroll = () => {
  const top = log.scrollTop;
  const nearEnd = log.scrollHeight - top - log.clientHeight < 60;
  if (nearEnd) follow = true;
  else if (top < previousTop) follow = false;
  previousTop = top;
};
new ResizeObserver(bottom).observe(log);
// Render a bounded Markdown subset using text nodes only. External content stays inert.
function inline(parent, text) {
  if (text.length > 8192) {
    parent.append(text);
    return;
  }
  let at = 0;
  for (const m of text.matchAll(
    /`([^`\n]+)`|\*\*([^*\n]+)\*\*|\*([^*\n]+)\*/g,
  )) {
    parent.append(
      text.slice(at, m.index),
      node(m[1] ? "code" : m[2] ? "b" : "em", m[1] || m[2] || m[3]),
    );
    at = m.index + m[0].length;
  }
  parent.append(text.slice(at));
}
function snippet(lang, src) {
  const card = node("div", "", "snippet"),
    bar = node("div", "", "codebar"),
    copy = node("button", "Copy"),
    pre = node("pre");
  copy.type = "button";
  copy.onclick = async () => {
    try {
      await navigator.clipboard.writeText(src);
      copy.textContent = "Copied";
    } catch {
      const range = document.createRange();
      range.selectNodeContents(pre);
      const sel = getSelection();
      sel.removeAllRanges();
      sel.addRange(range);
      copy.textContent = "Selected";
    }
    setTimeout(() => (copy.textContent = "Copy"), 1600);
  };
  bar.append(node("span", lang || "text"), copy);
  const tokens = src.match(
    /"[^"\n]*"|\/\/[^\n]*|\b(?:fn|let|mut|const|function|return|async|await|pub|use|def|if|else|true|false|import|from|class|impl|for|in|struct)\b|\b\d+\b/g,
  );
  if (lang === "diff") {
    for (const line of src.split("\n"))
      pre.append(
        node(
          "span",
          line + "\n",
          line.startsWith("+") ? "add" : line.startsWith("-") ? "del" : "",
        ),
      );
  } else if (
    tokens &&
    tokens.length < 500 &&
    /^(rs|rust|js|ts|typescript|javascript|py|python|json)$/.test(lang)
  ) {
    let at = 0;
    for (const token of tokens) {
      const pos = src.indexOf(token, at);
      pre.append(
        src.slice(at, pos),
        node(
          "span",
          token,
          token.startsWith('"')
            ? "literal"
            : token.startsWith("/")
              ? "comment"
              : "keyword",
        ),
      );
      at = pos + token.length;
    }
    pre.append(src.slice(at));
  } else pre.textContent = src;
  card.append(bar, pre);
  return card;
}
function rich(m, text) {
  if (!/[`*\n]/.test(text) || text.length > 32000) return;
  const lines = text.split(/\r?\n/);
  if (lines.length > 500 || (text.match(/[`*|]/g) || []).length > 1000) return;
  const body = node("div", "", "prose");
  const cells = (line) =>
    line
      .trim()
      .replace(/^\||\|$/g, "")
      .split("|")
      .map((x) => x.trim());
  let list = null;
  for (let i = 0; i < lines.length; i++) {
    const s = lines[i],
      fence = s.match(/^\s*```([\w#+.-]*)\s*$/),
      bullet = s.match(/^\s*([-+*]|\d+\.)\s+(.+)$/);
    if (!bullet) list = null;
    if (!s.trim()) continue;
    if (fence) {
      let end = i + 1;
      while (end < lines.length && !/^\s*```\s*$/.test(lines[end])) end++;
      body.append(snippet(fence[1], lines.slice(i + 1, end).join("\n")));
      i = end;
    } else if (
      s.includes("|") &&
      lines[i + 1]?.includes("|") &&
      cells(lines[i + 1]).every((c) => /^:?-{3,}:?$/.test(c))
    ) {
      const wrap = node("div", "", "tablewrap"),
        table = node("table");
      function row(line, tag) {
        const tr = node("tr");
        for (const part of cells(line)) {
          const c = node(tag);
          inline(c, part);
          tr.append(c);
        }
        table.append(tr);
      }
      row(s, "th");
      i++;
      while (lines[i + 1]?.includes("|")) row(lines[++i], "td");
      wrap.append(table);
      body.append(wrap);
    } else if (bullet) {
      const tag = bullet[1].endsWith(".") ? "ol" : "ul";
      if (!list || list.localName !== tag) {
        list = node(tag);
        if (tag === "ol") list.start = parseInt(bullet[1]);
        body.append(list);
      }
      const li = node("li"),
        task = bullet[2].match(/^\[([xX ])\] (.*)$/);
      if (task) {
        li.className = "task";
        li.append(node("span", task[1] === " " ? "○" : "✓"));
      }
      inline(li, task ? task[2] : bullet[2]);
      list.append(li);
    } else {
      const heading = /^#{1,6} /.test(s),
        quote = s.startsWith("> ");
      const el = node(heading ? "h4" : quote ? "blockquote" : "p");
      inline(el, s.replace(/^(#{1,6}|>) /, ""));
      body.append(el);
    }
  }
  if (body.childElementCount) m.replaceChild(body, m.lastChild);
}
function finishText() {
  if (!last) return;
  const current = last;
  last = null;
  if (current.lastChild.nodeType === Node.TEXT_NODE)
    rich(current, current.lastChild.data);
}

function show(e, block) {
  if (e.role === "delta" && last) {
    if (last.lastChild.nodeType === Node.TEXT_NODE)
      last.lastChild.appendData(e.text);
    else last.append(document.createTextNode(e.text));
  } else {
    finishText();
    if (e.role === "activity")
      block.append(node("div", e.text.replaceAll("_", " "), "activity"));
    else if (e.role === "end") {
      if (e.text) block.append(node("p", e.text, "error"));
    } else {
      const m = node("section", "", "message " + e.role);
      if (typeof e.time === "string" && !isNaN(Date.parse(e.time)))
        m.append(node("small", new Date(e.time).toLocaleString()));
      if (e.role !== "files")
        m.append(
          node("b", e.role === "user" ? "You" : names[provider], "author"),
          document.createTextNode(e.text),
        );
      if (e.role === "assistant") rich(m, e.text);
      for (const file of e.files || []) {
        const a = node("a", "↓ " + file.slice(33));
        a.href =
          "/sessions/" + id + "/" + encodeURIComponent(file.slice(0, 32));
        a.download = file.slice(33);
        m.append(a);
      }
      block.append(m);
      if (e.role === "delta") last = m;
    }
  }
}
function select(next, preserve = false) {
  if (!preserve) drafts[id || provider] = $("textarea").value;
  disconnect();
  id = next;
  last = null;
  if (!preserve) {
    form.reset();
    $("textarea").value = drafts[id || provider] || "";
    $("#files").replaceChildren();
  } else delete drafts[provider];
  $("#notice").textContent = "";
  $("strong").textContent = names[provider];
  nav.classList.remove("open");
  render();
  const archived = rows.find((r) => r.id === id)?.archive || false;
  $("#archive").hidden = !archived;
  form.hidden = archived;
  status(rows.find((r) => r.id === id)?.busy === true);
  const empty = node("div", "Start a conversation", "empty");
  empty.append(node("small", names[provider] + " · Private workspace"));
  follow = true;
  previousTop = 0;
  log.replaceChildren(empty);
  if (!id) return;
  const source = (stream = new EventSource("/sessions/" + id));
  // One layout read per frame. Keep state notifications ordered with text.
  const batch = document.createDocumentFragment();
  let lastScroll = performance.now(),
    pending = [],
    head = 0,
    scheduled = false;
  function enqueue(e) {
    if (source !== stream) return;
    const tail = pending.length > head && pending.at(-1);
    if (e.role === "delta" && tail?.role === "delta" && tail.text.length < 8192)
      tail.text += e.text;
    else pending.push(e);
    if (!scheduled) {
      scheduled = true;
      // Rewrapping a growing long line on every frame can dominate replay.
      // Coalesce bursts after the first visible chunk. No trailing debounce.
      const delay =
        last && e.role === "delta" && last.lastChild.length >= 512
          ? 80 - (performance.now() - lastScroll)
          : 0;
      if (delay > 0) setTimeout(() => requestAnimationFrame(flush), delay);
      else requestAnimationFrame(flush);
    }
  }
  function flush() {
    if (source !== stream) return;
    // During a backlog, skip layout for intermediate offscreen blocks.
    // Only scroll to the final tail, or after a short progress interval.
    const deadline = performance.now() + 3;
    // A backlog must not mutate a visible, partially filled history group.
    let block =
      batch.lastElementChild ||
      (pending.length - head < 24 ? log.lastElementChild : null);
    let count = 0;
    do {
      const e = pending[head++];
      if (e.role === "state") {
        if (!e.running) finishText();
        if (!e.running || !busy || $("#state").textContent !== "● Working") {
          status(e.running);
          refresh().catch(notice);
        }
      } else {
        if (
          !block?.classList.contains("history-block") ||
          block.childElementCount >= 24
        )
          block = node("div", "", "history-block");
        show(e, block);
        if (block.childElementCount && !block.parentNode) batch.append(block);
      }
    } while (
      head < pending.length &&
      ++count < 96 &&
      performance.now() < deadline
    );
    const queued = head < pending.length;
    // Keep the incomplete batch detached, including when frames are delayed.
    if (
      queued &&
      batch.childElementCount < 24 &&
      performance.now() - lastScroll < 640
    ) {
      requestAnimationFrame(flush);
      return;
    }
    if (batch.childElementCount) {
      if (log.firstElementChild?.classList.contains("empty"))
        log.firstElementChild.remove();
      log.append(batch);
    }
    // Measure after paint, before the next batch changes the document.
    lastScroll = performance.now();
    if (follow)
      requestAnimationFrame(() => {
        if (source !== stream) return;
        bottom();
        if (!queued && follow)
          requestAnimationFrame(() => {
            if (source === stream) bottom();
          });
      });
    if (head < pending.length) requestAnimationFrame(flush);
    else {
      scheduled = false;
      pending = [];
      head = 0;
    }
  }
  function invalid() {
    if (source !== stream) return;
    disconnect();
    notice(
      Error("Unreadable session update. Reopen the conversation to retry."),
    );
    $("#state").textContent = "Stream paused";
    $("#submit").disabled = true;
  }
  source.onmessage = (ev) => {
    try {
      const e = JSON.parse(ev.data);
      if (
        !e ||
        !["user", "assistant", "delta", "activity", "files", "end"].includes(
          e.role,
        ) ||
        (e.role !== "files" && typeof e.text !== "string") ||
        (e.files != null &&
          (!Array.isArray(e.files) ||
            !e.files.every((f) => typeof f === "string" && f.length > 33)))
      )
        return invalid();
      enqueue(e);
    } catch {
      invalid();
    }
  };
  source.addEventListener("state", (ev) => {
    if (!["true", "false"].includes(ev.data)) return invalid();
    enqueue({ role: "state", running: ev.data === "true" });
  });
  source.addEventListener("corrupt", () => {
    if (source !== stream) return;
    disconnect();
    $("#notice").textContent =
      "History failed verification. Restore a trusted backup.";
    $("#submit").disabled = true;
  });
  source.addEventListener("expired", () => {
    if (source === stream) gate();
  });
  source.onerror = () => {
    if (source !== stream) return;
    $("#state").textContent = "Reconnecting…";
    refresh().catch(notice);
  };
}
function switchTo(p) {
  listLimit = 80;
  $("#search").value = "";
  if (!id && p !== provider) {
    drafts[provider] = $("textarea").value;
    $("textarea").value = drafts[p] || "";
  }
  provider = p;
  select(rows.find((x) => x.provider === p)?.id || "");
}
async function start() {
  await refresh();
  $("#gate").hidden = true;
  $("main").hidden = false;
  switchTo(rows[0]?.provider || "codex");
}
$("#login").onsubmit = async (ev) => {
  ev.preventDefault();
  try {
    $("#unlock").disabled = true;
    $("#reason").textContent = "";
    const response = JSON.parse(await api("/pair", $("#code").value));
    const pk = response.options.publicKey;
    const decode = (s) =>
      Uint8Array.from(atob(s.replaceAll("-", "+").replaceAll("_", "/")), (c) =>
        c.charCodeAt(0),
      );
    const encode = (b) =>
      btoa(String.fromCharCode(...new Uint8Array(b)))
        .replaceAll("+", "-")
        .replaceAll("/", "_")
        .replace(/=+$/, "");
    pk.challenge = decode(pk.challenge);
    if (pk.user) pk.user.id = decode(pk.user.id);
    for (const key of [
      ...(pk.allowCredentials || []),
      ...(pk.excludeCredentials || []),
    ])
      key.id = decode(key.id);
    const cred = await navigator.credentials[
      response.enroll ? "create" : "get"
    ]({ publicKey: pk });
    const result = {};
    for (const k of [
      "clientDataJSON",
      "attestationObject",
      "authenticatorData",
      "signature",
      "userHandle",
    ])
      if (cred.response[k]) result[k] = encode(cred.response[k]);
    const credential = {
      id: cred.id,
      rawId: encode(cred.rawId),
      type: cred.type,
      response: result,
      extensions: cred.getClientExtensionResults(),
    };
    const verify = await fetch("/finish", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ token: response.token, credential }),
    });
    if (!verify.ok)
      throw Error(
        "Verification failed. Check key compatibility and try again.",
      );
    if (response.enroll) {
      $("#code").value = "";
      await gate();
      $("#reason").textContent = "Registered. Sign in to open the vault.";
      return;
    }
    $("#code").value = "";
    await start();
  } catch (e) {
    $("#reason").textContent = e.message;
  } finally {
    $("#unlock").disabled = false;
  }
};
$("#search").oninput = () => {
  listLimit = 80;
  render();
};
$("#fork").onclick = async () => {
  try {
    const next = await api("/sessions/" + id + "/fork", "");
    await refresh();
    select(next);
  } catch (e) {
    notice(e);
  }
};
for (const p of Object.keys(names)) $("#" + p).onclick = () => switchTo(p);
const compact = matchMedia("(max-width: 850px)");
function reflectMenu() {
  const expanded =
    compact.matches && nav.classList.contains("open") && !$("main").hidden;
  $("#menu").setAttribute("aria-expanded", String(expanded));
  $("#room").inert = expanded;
}
new MutationObserver(reflectMenu).observe(nav, {
  attributes: true,
  attributeFilter: ["class"],
});
compact.addEventListener("change", () => nav.classList.remove("open"));
$("#menu").onclick = () => {
  nav.classList.add("open");
  $("#close").focus();
};
$("#close").onclick = () => {
  nav.classList.remove("open");
  reflectMenu();
  $("#menu").focus();
};
nav.addEventListener("keydown", (ev) => {
  if (ev.key === "Escape" && nav.classList.contains("open"))
    $("#close").click();
});
$("#create").onclick = async () => {
  // Begin a new draft synchronously. A late POST must never reset it or
  // navigate away from a conversation the operator has since selected.
  select("");
  form.reset();
  const current = selection;
  status(true);
  $("#state").textContent = "Opening…";
  try {
    const next = await api("/sessions", provider);
    if (current === selection) select(next, true);
    await refresh();
  } catch (e) {
    if (current === selection) {
      status(false);
      notice(e);
    }
  }
};
$("#attach").onclick = () => $("#file").click();
$("#file").onchange = () => {
  $("#files").replaceChildren();
  if ($("#file").files.length) {
    const b = node(
      "button",
      Array.from($("#file").files, (x) => x.name).join(", ") + " ×",
    );
    b.type = "button";
    b.onclick = () => {
      $("#file").value = "";
      b.remove();
    };
    $("#files").append(
      b,
      node(
        "small",
        "The agent can read these files and send contents to the provider. Check for secrets and unwanted instructions.",
      ),
    );
  }
};
form.onsubmit = async (ev) => {
  ev.preventDefault();
  if (busy || submitting) return;
  const data = new FormData(form);
  const input = $("#file"),
    prompt = $("textarea");
  const attached = Array.from(input.files);
  if (!attached.length) data.delete("file");
  let current = selection;
  submitting = true;
  status(true);
  $("#notice").textContent = "";
  try {
    if (!id) {
      const next = await api("/sessions", provider);
      if (current !== selection) return;
      select(next, true);
      current = selection;
      submitting = true;
      status(true);
    }
    const sent = id;
    await api("/sessions/" + sent, data);
    if (current === selection) {
      if (prompt.value === data.get("prompt")) prompt.value = "";
      if (
        input.files.length === attached.length &&
        attached.every((f, i) => f === input.files[i])
      ) {
        input.value = "";
        $("#files").replaceChildren();
      }
    }
    await refresh();
  } catch (e) {
    if (current === selection) {
      status(false);
      notice(e);
    }
  } finally {
    if (current === selection) {
      submitting = false;
      status(busy);
    }
  }
};
start().catch((e) => {
  if ($("#gate").hidden) gate();
  if (!e.message.includes("expired")) $("#reason").textContent = e.message;
});
$("#logout").onclick = async () => {
  try {
    await api("/logout", "");
    location.reload();
  } catch (e) {
    notice(e);
  }
};

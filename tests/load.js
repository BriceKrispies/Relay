// Only installed by tests/load.py in an isolated Chromium context.
const realFetch = window.fetch;
const many = JSON.stringify(
  Array.from({ length: 5000 }, (_, i) => ({
    provider: "codex",
    id: String(i),
    title: "session " + i,
  })),
);
window.fetch = (url, opts) =>
  url === "/sessions" && !opts?.method
    ? Promise.resolve(new Response(many))
    : realFetch(url, opts);
window.EventSource = class extends EventTarget {
  constructor() {
    super();
    window.feed = this;
  }
  close() {}
};
window.startReplay = () => {
  const gaps = [],
    longTasks = [];
  let previous = performance.now(),
    worstStart = previous,
    worstDuration = 0,
    active = true,
    i = 0;
  const observer = new PerformanceObserver((list) =>
    longTasks.push(...list.getEntries()),
  );
  observer.observe({ type: "longtask" });
  function frame(now) {
    if (!active) return;
    if (now > previous) gaps.push(now - previous);
    if (now - previous > worstDuration) {
      worstStart = previous;
      worstDuration = now - previous;
    }
    previous = now;
    requestAnimationFrame(frame);
  }
  function emit(role, text) {
    feed.onmessage({ data: JSON.stringify({ role, text }) });
  }
  function batch() {
    for (let j = 0; j < 150 && i < 13800; j++, i++) {
      if (i < 1800)
        emit(
          i % 2 ? "assistant" : "user",
          "Message " + i + " " + "word ".repeat(30),
        );
      else emit("delta", "a");
    }
    if (i < 13800) setTimeout(batch, 4);
    else emit("delta", "LAST");
  }
  window.finishReplay = () => {
    active = false;
    longTasks.push(...observer.takeRecords());
    observer.disconnect();
    gaps.sort((a, b) => a - b);
    return {
      messages: document.querySelectorAll("article section").length,
      characters:
        Array.from(document.querySelector(".delta").childNodes)
          .filter((n) => n.nodeType === 3)
          .map((n) => n.textContent)
          .join("").length - 4,
      frames: gaps.length,
      p95_ms: Math.round(gaps[Math.floor(0.95 * gaps.length)]),
      worst_ms: Math.round(gaps.at(-1)),
      longTasks: longTasks.map((t) => t.duration),
      // Use the same performance time origin as requestAnimationFrame.
      // A long task elsewhere in the replay cannot explain this gap.
      worstFrame: {
        start: Math.round(worstStart),
        end: Math.round(worstStart + worstDuration),
        taskOverlap: Math.round(
          longTasks.reduce(
            (sum, t) =>
              sum +
              Math.max(
                0,
                Math.min(t.startTime + t.duration, worstStart + worstDuration) -
                  Math.max(t.startTime, worstStart),
              ),
            0,
          ),
        ),
      },
    };
  };
  requestAnimationFrame(frame);
  batch();
};

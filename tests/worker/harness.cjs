#!/usr/bin/env node
// Offline test image only. Exercise the installed CLIs inside their actual sandbox.
const fs = require("node:fs");
const { spawn } = require("node:child_process"),
  assert = require("node:assert");
const agent = require("node:path").basename(process.argv[1]);
const prompt = fs.readFileSync(0, "utf8");
assert.equal(process.cwd(), "/job/work");
assert(!fs.existsSync("/var/run/docker.sock"));
assert(!fs.existsSync("/job/vault-v2"));
assert(!process.env.RELAY_DATA);
assert.deepEqual(Object.keys(require("node:os").networkInterfaces()), ["lo"]);
if (prompt.includes("upload")) {
  const filename = fs.readdirSync(".").find((n) => n.endsWith("-in.txt"));
  assert.equal(fs.readFileSync(filename, "utf8"), "hello");
  const prefix = prompt.match(/export-[a-f0-9]{32}-/)[0];
  fs.writeFileSync(prefix + "answer.txt", "hello world");
}
assert(!process.env.CODEX_API_KEY);
for (const value of Object.values(process.env)) {
  assert(!value.includes("fixture-only-"));
  assert(!value.includes("test-canary-"));
}
if (agent === "claude")
  assert.equal(process.env.ANTHROPIC_API_KEY, "relay-local-placeholder");
assert.equal(process.getuid(), 1000);
const child = spawn(
  "/opt/worker/node_modules/.bin/" + agent,
  process.argv.slice(2),
  {
    stdio: ["pipe", "inherit", "inherit"],
  },
);
child.stdin.end(prompt);
child.on("exit", (code) => {
  if (!code && prompt.includes("upload")) {
    const base =
      agent === "codex"
        ? "/job/home/.codex/sessions"
        : "/job/home/.claude/projects";
    const log = fs
      .readdirSync(base, { recursive: true })
      .find((s) => s.endsWith(".jsonl") && !s.includes("subagents"));
    assert(log);
    fs.copyFileSync(
      base + "/" + log,
      prompt.match(/export-[a-f0-9]{32}-/)[0] + "transcript.jsonl",
    );
  }
  process.exit(code ?? 1);
});

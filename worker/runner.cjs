// Embedded by Relay. All project and provider state lives on this container's tmpfs.
const fs = require("node:fs"),
  path = require("node:path"),
  { spawn } = require("node:child_process"),
  { once } = require("node:events"),
  { createInterface } = require("node:readline");
async function emit(v) {
  if (!process.stdout.write(JSON.stringify(v) + "\n"))
    await once(process.stdout, "drain");
}
// The container only has loopback. Do not pass HTTP method, host, path,
// provider credentials or arbitrary headers through the stdio protocol.
async function adapter(program, lines) {
  const codex = program === "codex",
    route = codex ? "/v1/responses" : "/v1/messages";
  let counter = 0,
    busy = false;
  const http = require("node:http");
  const server = http.createServer(async (req, res) => {
    if (req.method !== "POST" || req.url.split("?")[0] !== route) {
      res.writeHead(404).end();
      return;
    }
    if (busy) {
      res.writeHead(429).end();
      return;
    }
    busy = true;
    try {
      let length = 0;
      const chunks = [];
      for await (const chunk of req) {
        length += chunk.length;
        if (length > 24 * 1024 * 1024) throw Error("large");
        chunks.push(chunk);
      }
      let body = Buffer.concat(chunks);
      if (req.headers["content-encoding"] === "zstd")
        body = require("node:zlib").zstdDecompressSync(body, {
          maxOutputLength: 24 * 1024 * 1024,
        });
      const id = ++counter;
      await emit({
        call: {
          id,
          body: body.toString("base64"),
          beta: req.headers["anthropic-beta"],
        },
      });
      for (;;) {
        const line = await lines.next();
        if (line.done) throw Error("stream");
        const message = JSON.parse(line.value);
        if (message.id !== id) throw Error("request");
        const response = message.response;
        if (response.error) {
          res
            .writeHead(response.error, { "content-type": "application/json" })
            .end(
              JSON.stringify({
                error: {
                  type: "api_error",
                  message: "Provider request failed",
                },
              }),
            );
          break;
        }
        if (!res.headersSent)
          res.writeHead(200, {
            "content-type": "text/event-stream",
            "cache-control": "no-store",
          });
        if (response.end) {
          res.end();
          break;
        }
        if (!res.destroyed) res.write(Buffer.from(response.data, "base64"));
      }
    } catch {
      res.destroy();
    } finally {
      busy = false;
    }
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const base = "http://127.0.0.1:" + server.address().port;
  if (codex) {
    fs.mkdirSync("/job/home/.codex", { recursive: true });
    fs.writeFileSync(
      "/job/home/.codex/config.toml",
      `model_provider = "relay"
model = "gpt-5.4"
[model_providers.relay]
name = "Relay"
base_url = "${base}/v1"
wire_api = "responses"
supports_websockets = false
`,
    );
  } else {
    process.env.ANTHROPIC_API_KEY = "relay-local-placeholder";
    process.env.ANTHROPIC_BASE_URL = base;
  }
  return server;
}

async function run() {
  const input = createInterface({ input: process.stdin, crlfDelay: Infinity });
  let prompt;
  fs.mkdirSync("/job/home", { mode: 0o700 });
  fs.mkdirSync("/job/work", { mode: 0o700 });
  const lines = input[Symbol.asyncIterator]();
  for (;;) {
    const line = await lines.next();
    if (line.done) throw Error("lost input");
    const data = JSON.parse(line.value);
    if (!Array.isArray(data) && !Object.keys(data).length) break;
    if (typeof data.prompt === "string") {
      prompt = data.prompt;
      continue;
    }
    const [name, b64, mode] = data;
    if (
      !/^(work|home)\//.test(name) ||
      name.split("/").some((p) => [".", "..", ""].includes(p))
    )
      throw Error("invalid file");
    const file = "/job/" + name;
    fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 });
    fs.writeFileSync(file, Buffer.from(b64, "base64"), {
      mode: mode ? 0o700 : 0o600,
    });
  }
  const [program, ...args] = process.argv.slice(1);
  const server = await adapter(program, lines);
  const child = spawn(program, args, {
    cwd: "/job/work",
    stdio: ["pipe", "pipe", "ignore"],
  });
  const done = once(child, "close");
  child.stdin.on("error", () => {});
  child.stdin.end(prompt);
  for await (const line of createInterface({
    input: child.stdout,
    crlfDelay: Infinity,
  })) {
    if (line.trim()) await emit({ cli: JSON.parse(line) });
  }
  const [status] = await done;
  server.close();
  server.closeAllConnections();
  input.close();
  process.stdin.destroy();
  if (status !== 0) throw Error("cli");
  let size = 0,
    count = 0;
  async function save(dir) {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const file = path.join(dir, entry.name);
      if (entry.isDirectory()) await save(file);
      else if (entry.isFile()) {
        const info = fs.lstatSync(file);
        size += info.size;
        if (size > 64 * 1024 * 1024 || ++count > 8192) throw Error("capacity");
        const fd = fs.openSync(
          file,
          fs.constants.O_RDONLY |
            fs.constants.O_NOFOLLOW |
            fs.constants.O_NONBLOCK,
        );
        try {
          if (!fs.fstatSync(fd).isFile()) throw Error("file");
          await emit({
            file: [
              path.relative("/job", file),
              fs.readFileSync(fd).toString("base64"),
              !!(info.mode & 0o111),
            ],
          });
        } finally {
          fs.closeSync(fd);
        }
      }
    }
  }
  await save("/job/work");
  await save("/job/home");
  await emit({ complete: true });
}
run().catch(() => {
  process.exit(1);
});

const assert = require("node:assert"),
  http = require("node:http"),
  zlib = require("node:zlib");
const server = http.createServer(async (req, res) => {
  assert.equal(req.method, "POST");
  assert.equal(req.url === "/v1/responses" || req.url === "/v1/messages", true);
  if (req.url === "/v1/responses") {
    assert.equal(
      req.headers.authorization,
      "Bearer fixture-only-CODEX_API_KEY",
    );
    assert(!req.headers["x-api-key"]);
  } else {
    assert.equal(req.headers["x-api-key"], "fixture-only-ANTHROPIC_API_KEY");
    assert.equal(req.headers["anthropic-version"], "2023-06-01");
    assert(!req.headers.authorization);
  }
  const buffers = [];
  for await (const chunk of req) buffers.push(chunk);
  let data = Buffer.concat(buffers);
  if (req.headers["content-encoding"] === "zstd")
    data = zlib.zstdDecompressSync(data);
  if (data.includes("FIXTURE_INTERRUPT_STREAM")) {
    res.writeHead(200, { "Content-Type": "text/event-stream" });
    res.write('event: message_start\ndata: {"type":');
    await new Promise((done) => setTimeout(done, 120));
    res.destroy();
    return;
  }
  let reply = "Local reply";
  if (data.includes("NEXT_TURN"))
    reply = data.includes("FIRST_TURN") ? "Resumed reply" : "Context lost";
  if (data.includes("FORK_TEST"))
    reply = data.includes("ARCHIVED_TEXT")
      ? "Archive included"
      : "Missing import";
  res.writeHead(200, { "Content-Type": "text/event-stream" });
  function emit(type, args) {
    res.write(
      "event: " +
        type +
        "\ndata: " +
        JSON.stringify({ type, ...args }) +
        "\n\n",
    );
  }
  if (req.url.includes("responses")) {
    const item = {
      type: "message",
      role: "assistant",
      id: "msg_1",
      content: [{ type: "output_text", text: reply }],
    };
    emit("response.created", {
      response: { id: "resp_1", status: "in_progress" },
    });
    emit("response.output_item.added", {
      output_index: 0,
      item: { ...item, content: [] },
    });
    emit("response.output_text.delta", {
      output_index: 0,
      content_index: 0,
      delta: reply,
    });
    emit("response.output_item.done", { output_index: 0, item });
    emit("response.completed", {
      response: { id: "resp_1", status: "completed", output: [item] },
    });
  } else {
    emit("message_start", {
      message: {
        id: "msg_test",
        type: "message",
        role: "assistant",
        model: "claude-sonnet-4-5",
        content: [],
        stop_reason: null,
        usage: { input_tokens: 1, output_tokens: 0 },
      },
    });
    emit("content_block_start", {
      index: 0,
      content_block: { type: "text", text: "" },
    });
    emit("content_block_delta", {
      index: 0,
      delta: { type: "text_delta", text: reply.split(" ")[0] + " " },
    });
    await new Promise((r) => setTimeout(r, 750));
    emit("content_block_delta", {
      index: 0,
      delta: { type: "text_delta", text: reply.split(" ")[1] },
    });
    emit("content_block_stop", { index: 0 });
    emit("message_delta", {
      delta: { stop_reason: "end_turn" },
      usage: { output_tokens: 3 },
    });
    emit("message_stop", {});
  }
  res.end();
});
server.listen(0, "127.0.0.1", () => console.log(server.address().port));

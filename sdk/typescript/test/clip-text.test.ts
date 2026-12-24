import assert from "node:assert/strict";
import { test } from "node:test";

import { Agent } from "../src/agent.ts";
import { Client, clipText } from "../src/client.ts";
import { FakeServer } from "./fake-fetch.ts";

// Half of a surrogate pair with its other half missing: the server refuses such a string (422).
const LONE_HALF = /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/;

test("clipText counts code points, as Python's text[:n] does", () => {
  assert.equal(clipText("a".repeat(119) + "😀 and the rest", 120), "a".repeat(119) + "😀");
  assert.equal(clipText("😀😀😀", 2), "😀😀");
  assert.equal(clipText("short", 120), "short");
  assert.equal(clipText("", 5), "");
  assert.equal(clipText("abc", 0), "");
  assert.equal(clipText("é漢字", 2), "é漢");
});

test("ask never cuts the subject between the halves of an emoji", async () => {
  const s = new FakeServer().on("POST /v1/messages", (c) => ({ seq: 1, thread_id: "t1", ...(c.body as object) }));
  const client = new Client({ baseUrl: "http://amsg.test", token: "tok", fetch: s.fetch });
  const text = "a".repeat(119) + "😀 and the rest";
  await client.ask(text);
  const body = s.calls[0]?.body as Record<string, unknown>;
  assert.equal(body["subject"], "a".repeat(119) + "😀");
  assert.ok(!LONE_HALF.test(String(body["subject"])));
  assert.equal(body["text"], text);
});

test("a failed task's reason is cut on a whole character", async () => {
  const s = new FakeServer()
    .on("GET /v1/me", () => ({ id: "a_coder", name: "coder", capabilities: ["code.task"] }))
    .on("POST /v1/threads/t1/claim", () => ({ id: "t1", state: "claimed" }))
    .on("POST /v1/threads/t1/state", (c) => ({ id: "t1", state: (c.body as { state: string }).state }))
    .on("POST /v1/messages", (c) => ({ seq: 9, ...(c.body as object) }));
  const agent = new Agent(new Client({ baseUrl: "http://amsg.test", token: "tok", fetch: s.fetch }));
  const message = "x".repeat(192) + "😀 tail"; // "Error: " + 192 x's puts the emoji across UTF-16 units 199-200
  await agent.handles("code.task", () => {
    throw new Error(message);
  }).dispatch({
    envelope: { seq: 7, thread_id: "t1", intent: "request", sender: "a_user", sender_kind: "agent",
      to: { agent: null, capability: "code.task" }, payload: {} },
    route: { kind: "work", capability: "code.task" },
    untrusted: true,
  });
  const failed = s.calls.at(-1)?.body as { state: string; reason: string };
  assert.equal(failed.state, "failed");
  assert.equal(failed.reason, "Error: " + "x".repeat(192) + "😀");
  assert.ok(!LONE_HALF.test(failed.reason));
});

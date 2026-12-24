import assert from "node:assert/strict";
import { test } from "node:test";

import { Client, MessengerError } from "../src/client.ts";
import { generateKeypair, verifyEnvelope } from "../src/signing.ts";
import { FakeServer, HttpError } from "./fake-fetch.ts";
// Runs with `npm test` without adding to its file list, which an open PR also edits.
import "./events-close.test.ts";

test("register switches to the agent's token and sends the card", async () => {
  const server = new FakeServer().on("POST /v1/agents", () => ({ token: "tok_agent", agent: { id: "a1", name: "coder", capabilities: [] } }));
  const client = new Client({ baseUrl: "http://amsg.test/", token: "obs", fetch: server.fetch });
  await client.register("coder", ["code.task"], { vendor: "openai", public_key: undefined });
  assert.equal(client.token, "tok_agent");
  const call = server.calls[0];
  assert.equal(call?.headers["Authorization"], "Bearer obs");
  assert.deepEqual(call?.body, { name: "coder", capabilities: ["code.task"], vendor: "openai" });
});

test("send builds the envelope the server expects and signs it", async () => {
  const keys = await generateKeypair();
  const server = new FakeServer().on("POST /v1/messages", (c) => ({ seq: 1, thread_id: "t1", ...(c.body as object) }));
  const client = new Client({ baseUrl: "http://amsg.test", token: "tok", signingKey: keys.privateKey, fetch: server.fetch });
  await client.request("code.task", { task: "add" }, { subject: "Add", budgetUsd: 2, prefer: "cheapest" });
  const body = server.calls[0]?.body as Record<string, unknown>;
  assert.deepEqual(body["to"], { agent: null, capability: "code.task" });
  assert.equal(body["intent"], "request");
  assert.equal(body["budget_usd"], 2);
  assert.equal(body["cost_usd"], 0);
  assert.ok(!("thread_id" in body) && !("memory_refs" in body));
  const { signature, ...unsigned } = body;
  assert.ok(await verifyEnvelope(unsigned, String(signature), keys.publicKey));
  assert.ok(!(await verifyEnvelope({ ...unsigned, budget_usd: 3 }, String(signature), keys.publicKey)));
});

test("reply and review answer the envelope they were given", async () => {
  const server = new FakeServer().on("POST /v1/messages", (c) => ({ seq: 9, ...(c.body as object) }));
  const client = new Client({ baseUrl: "http://amsg.test", token: "tok", fetch: server.fetch });
  await client.review({ thread_id: "t1", seq: 4 }, false, "wrong sign", ["uses -"]);
  assert.deepEqual(server.calls[0]?.body, {
    intent: "result", to: { agent: null, capability: null }, thread_id: "t1", in_reply_to: 4, cost_usd: 0, artifacts: [],
    payload: { verdict: "reject", notes: "wrong sign", issues: ["uses -"] }, text: "Rejected: wrong sign",
  });
});

test("errors carry the status and the server's detail", async () => {
  const server = new FakeServer().on("POST /v1/threads/t1/claim", () => {
    throw new HttpError(409, { error: "already_claimed", message: "thread already claimed" });
  });
  const client = new Client({ baseUrl: "http://amsg.test", token: "tok", fetch: server.fetch });
  await assert.rejects(client.claim("t1"), (err: unknown) => {
    assert.ok(err instanceof MessengerError);
    assert.equal(err.status, 409);
    assert.match(err.message, /thread already claimed/);
    return true;
  });
});

test("inbox and check-in pass their query parameters", async () => {
  const server = new FakeServer().on("GET /v1/inbox", () => []).on("GET /v1/checkin", () => ({ deliveries: [] }));
  const client = new Client({ baseUrl: "http://amsg.test", token: "tok", fetch: server.fetch });
  await client.inbox({ after: 5, wait: 2 });
  await client.checkIn({ ack: false });
  assert.equal(server.calls[0]?.query.toString(), "after=5&wait=2&limit=100");
  assert.equal(server.calls[1]?.query.get("ack"), "false");
});

test("events parses Server-Sent Events and skips other events", async () => {
  const delivery = { envelope: { seq: 3, thread_id: "t1", intent: "request", sender: "a2", sender_kind: "agent" }, untrusted: true };
  const sse = `: hello\n\nevent: ping\ndata: {}\n\nevent: delivery\nid: 3\ndata: ${JSON.stringify(delivery)}\n\n`;
  const server = new FakeServer().on("GET /v1/stream", () => new Response(sse.replace(/\n/g, "\r\n"), { status: 200 }));
  const client = new Client({ baseUrl: "http://amsg.test", token: "tok", fetch: server.fetch });
  const got = [];
  for await (const d of client.events({ after: 2, timeout: 1 })) {
    got.push(d);
  }
  assert.deepEqual(got, [delivery]);
  assert.equal(server.calls[0]?.headers["Accept"], "text/event-stream");
  assert.equal(server.calls[0]?.query.get("after"), "2");
});

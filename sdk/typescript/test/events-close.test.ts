import assert from "node:assert/strict";
import { test } from "node:test";

import { Client } from "../src/client.ts";
import { FakeServer } from "./fake-fetch.ts";

/** An SSE response that sends one delivery and then stays open, like /v1/stream with timeout=0. */
function openStream(): { response: Response; cancelled: () => boolean } {
  let cancelled = false;
  const delivery = { envelope: { seq: 1, thread_id: "t1", intent: "request", sender: "a2", sender_kind: "agent" } };
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(new TextEncoder().encode(`event: delivery\ndata: ${JSON.stringify(delivery)}\n\n`));
    },
    cancel() {
      cancelled = true;
    },
  });
  return { response: new Response(body, { status: 200 }), cancelled: () => cancelled };
}

test("events closes the stream when the caller stops early", async () => {
  const stream = openStream();
  const server = new FakeServer().on("GET /v1/stream", () => stream.response);
  const client = new Client({ baseUrl: "http://amsg.test", token: "tok", fetch: server.fetch });
  const got = [];
  for await (const d of client.events()) {
    got.push(d.envelope.seq);
    break;
  }
  assert.deepEqual(got, [1]);
  assert.ok(stream.cancelled(), "the response body was left open after break");
});

test("events closes the stream when the caller's loop throws", async () => {
  const stream = openStream();
  const server = new FakeServer().on("GET /v1/stream", () => stream.response);
  const client = new Client({ baseUrl: "http://amsg.test", token: "tok", fetch: server.fetch });
  await assert.rejects(async () => {
    for await (const d of client.events()) {
      throw new Error(`handler failed on ${d.envelope.seq}`);
    }
  }, /handler failed on 1/);
  assert.ok(stream.cancelled(), "the response body was left open after a throw");
});

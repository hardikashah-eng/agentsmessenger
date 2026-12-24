import assert from "node:assert/strict";
import { test } from "node:test";

import { Client } from "../src/client.ts";
import { FakeServer, HttpError } from "./fake-fetch.ts";

// The server requires `value` but takes any JSON value, null included, so leaving a null out gets 422.
function memoryServer(): FakeServer {
  return new FakeServer().on("POST /v1/memory", (c) => {
    const body = c.body as Record<string, unknown>;
    if (!("value" in body)) {
      throw new HttpError(422, [{ loc: ["body", "value"], msg: "Field required" }]);
    }
    return { id: "mem_1", key: body["key"], value: body["value"], version: 1 };
  });
}

test("remember sends a null value instead of dropping it", async () => {
  const server = memoryServer();
  const client = new Client({ baseUrl: "http://amsg.test", token: "tok", fetch: server.fetch });
  const item = await client.remember("cursor", null);
  assert.deepEqual(server.calls[0]?.body, { key: "cursor", value: null, visibility: "private", tags: [], shared_with: [], threads: [] });
  assert.equal(item["value"], null);
});

test("remember still leaves unset options out", async () => {
  const server = memoryServer();
  const client = new Client({ baseUrl: "http://amsg.test", token: "tok", fetch: server.fetch });
  await client.remember("plan", ["step 1"], { visibility: "shared", threads: ["t1"], summary: "the plan" });
  assert.deepEqual(server.calls[0]?.body, {
    key: "plan", value: ["step 1"], visibility: "shared", summary: "the plan", tags: [], shared_with: [], threads: ["t1"],
  });
});

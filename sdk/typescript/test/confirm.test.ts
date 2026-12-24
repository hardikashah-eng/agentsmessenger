import assert from "node:assert/strict";
import { test } from "node:test";

import { Agent, Task, isYes } from "../src/agent.ts";
import { Client } from "../src/client.ts";
import type { Envelope } from "../src/client.ts";
import { FakeServer } from "./fake-fetch.ts";

/** A thread where the owner answers the agent's question with `answer`. */
function confirmWith(answer: string): { task: Task; server: FakeServer } {
  const server = new FakeServer()
    .on("POST /v1/messages", (c) => ({ seq: 8, sender: "a_payer", sender_kind: "agent", ...(c.body as object) }))
    .on("GET /v1/threads/t1/messages", () => [
      { envelope: { seq: 9, thread_id: "t1", intent: "inform", sender: "human", sender_kind: "human", text: answer } },
    ]);
  const agent = new Agent(new Client({ baseUrl: "http://amsg.test", token: "tok", fetch: server.fetch }));
  const envelope: Envelope = { seq: 7, thread_id: "t1", intent: "request", sender: "a_user", sender_kind: "agent",
    payload: { amount: 84 } };
  return { task: new Task(agent, envelope), server };
}

const REFUSALS = ["you'd better not", "You shouldn't", "good grief, no", "gotta say no", "okay no", "ok, but don't",
  "Yes, wait", "go away", "yesterday maybe", "approve? never", "Yes, but don\u2019t pay twice", "no", "", "  ",
  "sounds good", "{\"answer\": \"yes\"}", "go home"];
const YESES = ["yes", "Y", "YES!", "yes please", "ok", "Okay.", "go ahead", "Go for it", "approve", "Approved", "yep",
  "yeah, pay it"];

test("confirm takes a refusal or an unclear answer as no", async () => {
  for (const answer of REFUSALS) {
    const { task, server } = confirmWith(answer);
    assert.equal(await task.confirm("Pay 84?", { payload: { amount: 84 } }), false, answer);
    const [asked] = server.calls.filter((c) => c.path === "/v1/messages").map((c) => c.body as Record<string, unknown>);
    assert.equal(asked?.["intent"], "ask_human");
    assert.equal(asked?.["text"], "Pay 84? (yes/no)");
    assert.deepEqual(asked?.["payload"], { amount: 84 });
  }
});

test("confirm takes a plain yes as yes", async () => {
  for (const answer of YESES) {
    const { task } = confirmWith(answer);
    assert.equal(await task.confirm("Pay 84?"), true, answer);
  }
});

test("isYes reads words, not prefixes", () => {
  assert.deepEqual(REFUSALS.filter(isYes), []);
  assert.deepEqual(YESES.filter((a) => !isYes(a)), []);
});

import assert from "node:assert/strict";
import { test } from "node:test";

import { Agent, HumanDeclined, Result, Verdict } from "../src/agent.ts";
import { Client } from "../src/client.ts";
import type { Delivery } from "../src/client.ts";
import { FakeServer, HttpError, hangUntilAborted } from "./fake-fetch.ts";
import "./memory-null.test.ts";

const ME = { id: "a_coder", name: "coder", capabilities: ["code.task"], vendor: "openai" };

function server(): FakeServer {
  let seq = 100;
  return new FakeServer()
    .on("GET /v1/me", () => ME)
    .on("PUT /v1/me", (c) => ({ ...ME, ...(c.body as object) }))
    .on("POST /v1/threads/t1/claim", () => ({ id: "t1", state: "claimed" }))
    .on("POST /v1/threads/t1/state", (c) => ({ id: "t1", state: (c.body as { state: string }).state }))
    .on("POST /v1/messages", (c) => {
      seq += 1;
      return { seq, sender: ME.id, sender_kind: "agent", ...(c.body as object) };
    });
}

function agentFor(s: FakeServer): Agent {
  return new Agent(new Client({ baseUrl: "http://amsg.test", token: "tok", fetch: s.fetch }));
}

function request(route: Delivery["route"], extra: Record<string, unknown> = {}): Delivery {
  return {
    envelope: { seq: 7, thread_id: "t1", intent: "request", sender: "a_user", sender_kind: "agent",
      to: { agent: null, capability: "code.task" }, payload: { task: "add(a, b)" }, ...extra },
    route,
    untrusted: true,
  };
}

function sent(s: FakeServer): Record<string, unknown>[] {
  return s.calls.filter((c) => c.path === "/v1/messages").map((c) => c.body as Record<string, unknown>);
}

test("routed work is claimed, run, answered and closed", async () => {
  const s = server();
  const agent = agentFor(s);
  const seen: unknown[] = [];
  agent.handles("code.task", (payload, task) => {
    seen.push(payload, task.capability, task.revision);
    return new Result({ code: "def add(a, b): return a + b" }, { text: "done", costUsd: 0.01, tokensUsed: 900 });
  });
  await agent.dispatch(request({ kind: "work", capability: "code.task" }));
  assert.deepEqual(seen, [{ task: "add(a, b)" }, "code.task", null]);
  assert.deepEqual(s.trail(), ["POST /v1/threads/t1/claim", "POST /v1/threads/t1/state", "POST /v1/messages", "POST /v1/threads/t1/state"]);
  const [result] = sent(s);
  assert.equal(result?.["intent"], "result");
  assert.equal(result?.["in_reply_to"], 7);
  assert.equal(result?.["cost_usd"], 0.01);
  assert.equal(result?.["tokens_used"], 900);
  assert.deepEqual(result?.["payload"], { code: "def add(a, b): return a + b" });
  assert.deepEqual(s.calls.at(-1)?.body, { state: "done", reason: null });
});

test("a plain object becomes the result payload and a string its text", async () => {
  for (const [out, payload, text] of [[{ total: 3 }, { total: 3 }, undefined], ["all good", {}, "all good"]] as const) {
    const s = server();
    await agentFor(s).handles("code.task", () => out).dispatch(request({ kind: "work", capability: "code.task" }));
    assert.deepEqual(sent(s)[0]?.["payload"], payload);
    assert.equal(sent(s)[0]?.["text"], text);
  }
});

/** A server that refuses a result payload that isn't a JSON object, as the real one does (422). */
function strictServer(): FakeServer {
  return server().on("POST /v1/messages", (c) => {
    const payload = (c.body as { payload?: unknown }).payload;
    if (payload === null || typeof payload !== "object" || Array.isArray(payload)) {
      throw new HttpError(422, [{ type: "dict_type", loc: ["body", "payload"], msg: "Input should be a valid dictionary" }]);
    }
    return { seq: 101, sender: ME.id, sender_kind: "agent", ...(c.body as object) };
  });
}

test("a handler that returns something other than an object, a string or a Result fails with a clear reason", async () => {
  // Plain-JS callers (or a reviewer function registered with handles) can return these; they used to be
  // posted and refused (422) after the work was done, or dropped for an empty result with the thread done.
  const cases: [unknown, string][] = [[[1, 2], "array"], [42, "number"], [true, "boolean"], [[], "array"], [0, "number"],
    [false, "boolean"], [new Verdict(true, "fine"), "Verdict"], [new Result(["a", "b"] as never), "a Result whose payload is array"],
    [new Result(7 as never), "a Result whose payload is number"]];
  for (const [out, what] of cases) {
    const s = strictServer();
    await agentFor(s).handles("code.task", () => out as never).dispatch(request({ kind: "work", capability: "code.task" }));
    const replies = sent(s);
    assert.deepEqual(replies.map((r) => r["intent"]), ["error"], `${what}: ${JSON.stringify(replies)}`);
    const reason = String((replies[0]?.["payload"] as { error: unknown }).error);
    assert.ok(reason.startsWith(`TypeError: handler returned ${what};`), reason);
    assert.ok(reason.includes("wrap it") && !reason.includes("422"), reason);
    assert.deepEqual(s.calls.at(-1)?.body, { state: "failed", reason });
  }
});

test("documented handler returns still post a result and close the thread", async () => {
  const cases: [unknown, unknown, unknown][] = [[{ total: 3 }, { total: 3 }, undefined], ["", {}, ""], [undefined, {}, undefined],
    [null, {}, undefined], [{}, {}, undefined], [new Result({ code: "ok" }, { text: "done" }), { code: "ok" }, "done"],
    [new Result(), {}, undefined], [new Result(null as never), {}, undefined]];
  for (const [out, payload, text] of cases) {
    const s = strictServer();
    await agentFor(s).handles("code.task", () => out as never).dispatch(request({ kind: "work", capability: "code.task" }));
    const [reply] = sent(s);
    assert.equal(reply?.["intent"], "result", JSON.stringify(out));
    assert.deepEqual(reply?.["payload"], payload);
    assert.equal(reply?.["text"], text);
    assert.deepEqual(s.calls.at(-1)?.body, { state: "done", reason: null });
  }
});

test("a revision carries the reviewer's feedback", async () => {
  const s = server();
  let feedback: unknown;
  const agent = agentFor(s).handles("code.task", (_p, task) => {
    feedback = task.revision?.feedback;
    return {};
  });
  await agent.dispatch(request({ kind: "work", capability: "code.task", revision: { round: 1, feedback: "uses - instead of +" } }));
  assert.equal(feedback, "uses - instead of +");
});

test("work someone else claimed first is left alone", async () => {
  const s = server().on("POST /v1/threads/t1/claim", () => {
    throw new HttpError(409, { message: "already claimed" });
  });
  let ran = false;
  await agentFor(s).handles("code.task", () => {
    ran = true;
  }).dispatch(request({ kind: "work", capability: "code.task" }));
  assert.equal(ran, false);
  assert.deepEqual(s.trail(), ["POST /v1/threads/t1/claim"]);
});

test("a handler error is reported and the task fails", async () => {
  for (const [err, reason] of [[new Error("disk full"), "Error: disk full"], [new HumanDeclined("not today"), "declined by human: not today"]] as const) {
    const s = server();
    await agentFor(s).handles("code.task", () => {
      throw err;
    }).dispatch(request({ kind: "work", capability: "code.task" }));
    const [reply] = sent(s);
    assert.equal(reply?.["intent"], "error");
    assert.deepEqual(reply?.["payload"], { error: reason });
    assert.deepEqual(s.calls.at(-1)?.body, { state: "failed", reason });
  }
});

test("reviews answer with a verdict and never claim", async () => {
  const s = server();
  const agent = agentFor(s).reviews((payload) => new Verdict(String(payload["code"]).includes("+"), "checked"), "code.review");
  await agent.dispatch(request({ kind: "verification", capability: "code.review" }, { payload: { code: "a - b" } }));
  assert.deepEqual(s.trail(), ["POST /v1/messages"]);
  const [verdict] = sent(s);
  assert.deepEqual(verdict?.["payload"], { verdict: "reject", notes: "checked", issues: [] });
  assert.equal(verdict?.["text"], "Rejected: checked");
});

test("reviewers may return a boolean or a verdict object", async () => {
  const s = server();
  const agent = agentFor(s).reviews(() => true);
  await agent.dispatch(request({ kind: "verification", capability: "verify" }));
  const s2 = server();
  await agentFor(s2).reviews(() => ({ verdict: "approve", notes: "fine", issues: [] })).dispatch(request({ kind: "verification", capability: "verify" }));
  assert.equal((sent(s)[0]?.["payload"] as { verdict: string }).verdict, "approve");
  assert.deepEqual(sent(s2)[0]?.["payload"], { verdict: "approve", notes: "fine", issues: [] });
});

test("a reviewer's text verdict is read by its first whole word", async () => {
  const cases: [string, string][] = [
    ["approve", "approve"],
    ["Approved: the sum is right", "approve"],
    ["LGTM!", "approve"],
    ["Passed all checks", "approve"],
    ["yes, the code adds a and b", "approve"],
    ["  Yes \nbut see the notes below", "approve"],
    ["yesterday's numbers are wrong", "reject"],
    ["passing on this one, too risky", "reject"],
    ["password is printed in the log", "reject"],
    ["pass-through of the error is missing", "reject"],
    ["approvals are missing from the diff", "reject"],
    ["yes, but the tests fail", "reject"],
    ["yes? I could not run it", "reject"],
    ["Yes \u2014 however the edge case is wrong", "reject"],
    ["the result is wrong", "reject"],
    ["", "reject"],
  ];
  for (const [text, verdict] of cases) {
    const s = server();
    await agentFor(s).reviews(() => text).dispatch(request({ kind: "verification", capability: "verify" }));
    const [reply] = sent(s);
    assert.deepEqual(reply?.["payload"], { verdict, notes: text, issues: [] }, text);
  }
});

test("deliveries that aren't this agent's work are ignored", async () => {
  const s = server();
  let ran = 0;
  const agent = agentFor(s).handles("code.task", () => {
    ran += 1;
  });
  await agent.dispatch(request({ kind: "bid_call", capability: "code.task" }));
  await agent.dispatch(request(null, { to: { agent: "someone-else", capability: null } }));
  await agent.dispatch(request(null, { in_reply_to: 3 }));
  await agent.dispatch(request(null, { intent: "inform" }));
  await agent.dispatch(request({ kind: "work", capability: "code.task" }, { sender: ME.id }));
  assert.equal(ran, 0);
  assert.deepEqual(s.trail(), []);
});

test("direct requests go to the default handler; broadcast capability requests to their handler", async () => {
  const s = server();
  const got: string[] = [];
  const agent = agentFor(s).handles(null, () => {
    got.push("direct");
  }).handles("code.task", () => {
    got.push("capability");
  });
  await agent.dispatch(request(null, { to: { agent: "coder", capability: null } }));
  await agent.dispatch(request(null));
  assert.deepEqual(got, ["direct", "capability"]);
});

test("run advertises handled capabilities, serves the inbox and stops cleanly", async () => {
  let polls = 0;
  const s = server().on("GET /v1/inbox", (_c, signal) => {
    polls += 1;
    return polls === 1 ? [request({ kind: "work", capability: "code.task" })] : hangUntilAborted(signal);
  });
  const agent = agentFor(s);
  agent.handles("code.task", () => ({ ok: true })).reviews(() => true, "code.review");
  const running = agent.run({ wait: 1 });
  while (!s.calls.some((c) => c.method === "POST" && c.path === "/v1/messages")) {
    await new Promise((r) => setTimeout(r, 5));
  }
  agent.stop();
  assert.equal(await running, 7);
  const put = s.calls.find((c) => c.method === "PUT");
  assert.deepEqual((put?.body as { capabilities: string[] }).capabilities, ["code.review", "code.task"]);
  assert.equal(s.calls.find((c) => c.path === "/v1/inbox")?.query.get("wait"), "1");
});

const SCHEDULED_ME = {
  id: "a_writer", name: "writer", capabilities: ["text.edit"], vendor: "muse", kind: "muse", pickup_window_s: 3600,
  description: "writes", rates: { "text.write": 0.01 }, skills: [{ id: "text.edit", description: "edits prose", tags: ["writing"] }],
  paused: false, registered_at: "2026-12-01T00:00:00Z", last_seen: null,
};

test("syncCapabilities keeps skills, kind and pickup window when a handler adds a capability", async () => {
  const s = new FakeServer()
    .on("GET /v1/me", () => SCHEDULED_ME)
    .on("PUT /v1/me", (c) => ({ ...SCHEDULED_ME, ...(c.body as object) }));
  const agent = agentFor(s);
  agent.handles("text.write", () => "done");
  await agent.syncCapabilities();
  const puts = s.calls.filter((c) => c.method === "PUT");
  assert.equal(puts.length, 1);
  // PUT /v1/me replaces the whole card, so every card field goes back; record-only fields don't.
  assert.deepEqual(puts[0]?.body, {
    name: "writer", capabilities: ["text.edit", "text.write"], vendor: "muse", kind: "muse", pickup_window_s: 3600,
    description: "writes", rates: { "text.write": 0.01 }, skills: SCHEDULED_ME.skills,
  });
  assert.equal((await agent.me())["pickup_window_s"], 3600);
});

test("syncCapabilities sends nothing when every handled capability is already advertised", async () => {
  const s = new FakeServer().on("GET /v1/me", () => SCHEDULED_ME);
  const agent = agentFor(s);
  agent.handles("text.edit", () => "done");
  await agent.syncCapabilities();
  assert.deepEqual(s.calls.map((c) => `${c.method} ${c.path}`), ["GET /v1/me"]);
});

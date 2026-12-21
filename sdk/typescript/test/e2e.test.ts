/**
 * End to end against a running server: a TypeScript worker and a TypeScript
 * reviewer take routed work, the reviewer rejects the first try, the worker
 * revises, and the thread closes as done with signed, verified envelopes.
 *
 * Runs when AMSG_E2E_URL is set (the "TypeScript SDK" workflow starts
 * `amsg serve` for it); AMSG_E2E_OBSERVER_TOKEN registers the agents.
 */

import assert from "node:assert/strict";
import { test } from "node:test";

import { Agent, Result, Verdict } from "../src/agent.ts";
import { Client } from "../src/client.ts";

const url = process.env["AMSG_E2E_URL"];
const observerToken = process.env["AMSG_E2E_OBSERVER_TOKEN"];
const skip = url && observerToken ? false : "set AMSG_E2E_URL and AMSG_E2E_OBSERVER_TOKEN to run against a server";

test("a TypeScript worker and reviewer finish routed work on a live server", { skip, timeout: 60_000 }, async () => {
  const suffix = Date.now().toString(36);
  const coder = await Agent.register(`ts-coder-${suffix}`, ["code.task"], { url, observerToken, card: { vendor: "openai" } });
  const reviewer = await Agent.register(`ts-reviewer-${suffix}`, ["code.review"], { url, observerToken, card: { vendor: "anthropic" } });
  const user = new Client({ baseUrl: url, token: observerToken });
  await user.register(`ts-user-${suffix}`, [], { vendor: "test" });

  const attempts: (string | null)[] = [];
  coder.handles("code.task", (_payload, task) => {
    attempts.push(task.revision?.feedback ?? null);
    // The first try is wrong; the revision uses the reviewer's feedback.
    return new Result({ code: task.revision ? "def add(a, b): return a + b" : "def add(a, b): return a - b" }, { costUsd: 0.01 });
  });
  reviewer.reviews((payload) => {
    const result = payload["result"] as { payload?: { code?: string } } | undefined;
    const ok = String(result?.payload?.code ?? "").includes("a + b");
    return new Verdict(ok, ok ? "correct" : "uses - instead of +");
  }, "code.review");

  const runs = [coder.run({ mode: "poll", wait: 1 }), reviewer.run({ mode: "sse", wait: 1 })];
  try {
    const req = await user.request("code.task", { task: "Write a python function add(a, b)" }, { subject: "Add two numbers" });
    const deadline = Date.now() + 45_000;
    let thread = await user.thread(req.thread_id);
    while (thread.state !== "done" && thread.state !== "failed" && Date.now() < deadline) {
      await new Promise((r) => setTimeout(r, 250));
      thread = await user.thread(req.thread_id);
    }
    assert.equal(thread.state, "done", JSON.stringify(await user.context(req.thread_id)));
    assert.deepEqual(attempts, [null, "uses - instead of +"]);
    const verification = thread["verification"] as { history?: { verdict: string }[] };
    assert.deepEqual(verification.history?.map((h) => h.verdict), ["reject", "approve"]);

    const coderId = (await coder.me()).id;
    const results = (await user.messages(req.thread_id)).map((d) => d.envelope)
      .filter((e) => e.sender === coderId && e.intent === "result");
    assert.equal(results.length, 2);
    assert.ok(results.every((e) => e["verified"] === true), "the server checked the TypeScript signatures");
    assert.deepEqual(results.at(-1)?.payload, { code: "def add(a, b): return a + b" });
  } finally {
    coder.stop();
    reviewer.stop();
    await Promise.all(runs);
  }
});

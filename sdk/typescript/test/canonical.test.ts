import assert from "node:assert/strict";
import { test } from "node:test";

import { canonicalEnvelope, compareCodePoints, pyFloat, pyNumber } from "../src/canonical.ts";
// Cutting text on whole code points sits next to the code-point rules here; package.json lists no more files.
import "./clip-text.test.ts";

test("floats print the way Python's repr prints them", () => {
  const cases: [number, string][] = [
    [0, "0.0"], [-0, "0.0"], [1, "1.0"], [0.02, "0.02"], [1.5, "1.5"], [-2.25, "-2.25"], [1e-4, "0.0001"],
    [1e-5, "1e-05"], [1.5e-7, "1.5e-07"], [123456789.125, "123456789.125"], [9999999999999998, "9999999999999998.0"],
    [1e16, "1e+16"], [1.25e17, "1.25e+17"], [1e21, "1e+21"], [1e100, "1e+100"], [5e-324, "5e-324"],
  ];
  for (const [x, want] of cases) {
    assert.equal(pyFloat(x), want, String(x));
  }
  assert.throws(() => pyFloat(Number.NaN));
});

test("numbers JavaScript sends read back as Python ints or floats", () => {
  assert.equal(pyNumber(3), "3");
  assert.equal(pyNumber(1.25e17), "125000000000000000"); // JSON.stringify writes the digits; Python reads an int
  assert.equal(pyNumber(1e21), "1e+21");
  assert.equal(pyNumber(0.5), "0.5");
});

test("keys sort by code point, not UTF-16 unit", () => {
  // U+FF5E sorts before U+1F600 by code point, after it by UTF-16 unit.
  assert.ok(compareCodePoints("\uff5e", "😀") < 0);
  assert.deepEqual(["b", "a", "😀", "\uff5e"].sort(compareCodePoints), ["a", "b", "\uff5e", "😀"]);
});

test("the canonical envelope matches Python's canonical_bytes", () => {
  // Expected strings were printed by agentsmessenger.signing.canonical_bytes for the same envelopes.
  const body = {
    intent: "request",
    to: { agent: null, capability: "code.task" },
    payload: { task: "add(a, b)", n: 3, x: 1.5, tiny: 1.5e-7, big: 1e21, nested: { cost_usd: 2 } },
    subject: "Add",
    cost_usd: 0,
    artifacts: [],
  };
  assert.equal(
    canonicalEnvelope(body),
    '{"artifacts":[],"budget_usd":null,"cost_usd":0.0,"deadline":null,"idempotency_key":null,"in_reply_to":null,' +
      '"intent":"request","on_behalf_of":null,"payload":{"big":1e+21,"n":3,"nested":{"cost_usd":2},"task":"add(a, b)",' +
      '"tiny":1.5e-07,"x":1.5},"subject":"Add","text":null,"thread_id":null,"to":{"agent":null,"capability":"code.task"}}',
  );
  assert.equal(
    canonicalEnvelope({ intent: "request", text: "hi", subject: "hi", payload: {}, budget_usd: 5, prefer: "quality",
      memory_refs: ["m_1"], idempotency_key: "k" }),
    '{"artifacts":[],"budget_usd":5.0,"cost_usd":0.0,"deadline":null,"idempotency_key":"k","in_reply_to":null,' +
      '"intent":"request","memory_refs":["m_1"],"on_behalf_of":null,"payload":{},"prefer":"quality","subject":"hi",' +
      '"text":"hi","thread_id":null,"to":{"agent":null,"capability":null}}',
  );
});

test("empty newer fields are left out; unknown fields and undefined are ignored", () => {
  const canon = canonicalEnvelope({ intent: "inform", thread_id: "t", tokens_used: 0, memory_refs: [], prefer: undefined, extra: 1 });
  for (const key of ["tokens_used", "memory_refs", "prefer", "bidding", "extra"]) {
    assert.ok(!canon.includes(`"${key}"`), key);
  }
});

test("a deadline is refused rather than signed wrongly", () => {
  assert.throws(() => canonicalEnvelope({ intent: "request", deadline: "2026-12-21T10:00:00Z" }), /deadline/);
});

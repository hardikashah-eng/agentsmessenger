/**
 * The canonical form of an envelope, byte for byte the same as `canonical_bytes`
 * in src/agentsmessenger/signing.py, so a signature made here verifies on the server.
 *
 * The server re-reads what it was sent and re-serialises it with Python's json
 * module, so this file answers one question: what does Python print for the
 * JSON that JavaScript sends? Three things differ from JSON.stringify:
 *   - every envelope field is present, with its default, except a few that are
 *     left out while empty (memory_refs, prefer, bidding, tokens_used);
 *   - float fields (cost_usd, budget_usd) print as Python floats ("0.0", not "0");
 *   - object keys are sorted by Unicode code point.
 */

export type Json = null | boolean | number | string | Json[] | { [key: string]: Json };
export type JsonObject = { [key: string]: Json };

/** Fields added after v0.2 are left out while empty, so older signatures keep verifying. */
const OMIT_WHEN_EMPTY: ReadonlySet<string> = new Set(["memory_refs", "prefer", "bidding", "tokens_used"]);

/** Envelope fields the server parses as Python floats. */
const FLOAT_FIELDS: ReadonlySet<string> = new Set(["cost_usd", "budget_usd"]);

/** Python's repr() of a float: shortest round-trip digits, exponent below 1e-4 and from 1e16. */
export function pyFloat(x: number): string {
  if (!Number.isFinite(x)) {
    throw new RangeError(`not a finite number: ${x}`);
  }
  const abs = Math.abs(x);
  if (abs !== 0 && (abs < 1e-4 || abs >= 1e16)) {
    // JavaScript writes 1e-5 and 1.5e+16; Python writes 1e-05 and 1.5e+16.
    return x.toExponential().replace(/e([+-])(\d)$/, "e$10$2");
  }
  const s = String(x === 0 ? 0 : x);
  return s.includes(".") ? s : `${s}.0`;
}

/**
 * How a number JavaScript sent reads back from Python: JSON.stringify writes
 * whole numbers below 1e21 as digits, which Python reads as an int; anything
 * else it reads as a float.
 */
export function pyNumber(x: number): string {
  if (Number.isInteger(x) && Math.abs(x) < 1e21) {
    return String(x === 0 ? 0 : x);
  }
  return pyFloat(x);
}

/** Python sorts str keys by code point; JavaScript's default sort uses UTF-16 units. */
export function compareCodePoints(a: string, b: string): number {
  const ca = Array.from(a, (ch) => ch.codePointAt(0) ?? 0);
  const cb = Array.from(b, (ch) => ch.codePointAt(0) ?? 0);
  const n = Math.min(ca.length, cb.length);
  for (let i = 0; i < n; i += 1) {
    if (ca[i] !== cb[i]) {
      return (ca[i] ?? 0) - (cb[i] ?? 0);
    }
  }
  return ca.length - cb.length;
}

/**
 * json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).
 * JSON.stringify escapes strings the same way Python does with ensure_ascii=False
 * (quote, backslash and control characters), so strings go through it.
 */
export function pyJson(value: Json, asFloat = false): string {
  if (value === null) {
    return "null";
  }
  if (typeof value === "boolean") {
    return value ? "true" : "false";
  }
  if (typeof value === "number") {
    return asFloat ? pyFloat(value) : pyNumber(value);
  }
  if (typeof value === "string") {
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map((v) => pyJson(v)).join(",")}]`;
  }
  return pyObject(value, new Set());
}

/** An object with sorted keys; keys in `floatKeys` print as Python floats (top level only). */
function pyObject(value: JsonObject, floatKeys: ReadonlySet<string>): string {
  const keys = Object.keys(value).sort(compareCodePoints);
  return `{${keys.map((k) => `${JSON.stringify(k)}:${pyJson(value[k] ?? null, floatKeys.has(k))}`).join(",")}}`;
}

function isEmpty(v: Json | undefined): boolean {
  // Python's `not v` for the values these fields can hold.
  return v === undefined || v === null || v === false || v === 0 || v === "" || (Array.isArray(v) && v.length === 0);
}

/**
 * The canonical envelope as a string. `body` is what the client sends, before
 * its signature is added. Fields the server doesn't know are ignored, as
 * pydantic ignores them.
 */
export function canonicalEnvelope(body: object): string {
  // Read it back the way the server will: undefined dropped, NaN as null, -0 as 0.
  const wire = JSON.parse(JSON.stringify(body)) as JsonObject;
  if (wire["deadline"] !== undefined && wire["deadline"] !== null) {
    throw new Error("this SDK doesn't sign envelopes with a deadline yet; leave deadline out");
  }
  const rawTo = wire["to"];
  const to: JsonObject = rawTo !== null && typeof rawTo === "object" && !Array.isArray(rawTo) ? rawTo : {};
  const full: JsonObject = {
    to: { agent: to["agent"] ?? null, capability: to["capability"] ?? null },
    thread_id: wire["thread_id"] ?? null,
    intent: wire["intent"] ?? null,
    subject: wire["subject"] ?? null,
    payload: wire["payload"] ?? {},
    text: wire["text"] ?? null,
    artifacts: wire["artifacts"] ?? [],
    memory_refs: wire["memory_refs"] ?? [],
    in_reply_to: wire["in_reply_to"] ?? null,
    on_behalf_of: wire["on_behalf_of"] ?? null,
    cost_usd: wire["cost_usd"] ?? 0,
    tokens_used: wire["tokens_used"] ?? null,
    budget_usd: wire["budget_usd"] ?? null,
    deadline: null,
    prefer: wire["prefer"] ?? null,
    bidding: wire["bidding"] ?? null,
    idempotency_key: wire["idempotency_key"] ?? null,
  };
  for (const key of OMIT_WHEN_EMPTY) {
    if (isEmpty(full[key])) {
      delete full[key];
    }
  }
  return pyObject(full, FLOAT_FIELDS);
}

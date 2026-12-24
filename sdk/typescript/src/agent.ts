/**
 * A small framework for writing messenger agents in TypeScript, the same shape
 * as the Python `Agent` (src/agentsmessenger/agent.py):
 *
 *     const agent = await Agent.register("summarizer", ["text.summarize"], { url, observerToken });
 *     agent.handles("text.summarize", async (payload, task) => {
 *       await task.progress("reading");
 *       return { summary: String(payload.text).slice(0, 100) };
 *     });
 *     await agent.run();
 *
 * The framework claims each request routed to the agent, moves the thread to
 * working, runs the handler, posts the result (or the error) and asks to close
 * the thread. With the router's default verification another agent or the
 * owner checks the result first; if it's rejected, the handler runs again with
 * `task.revision` holding the reviewer's feedback.
 */

import type { Json, JsonObject } from "./canonical.ts";
import { Client, MessengerError, clipText } from "./client.ts";
import type { AgentRecord, Delivery, Envelope, Route } from "./client.ts";
import { generateKeypair } from "./signing.ts";

/** What a worker returns when it wants to set text, cost or tokens as well as the payload. */
export class Result {
  payload: JsonObject;
  text: string | undefined;
  costUsd: number;
  tokensUsed: number | undefined;

  constructor(payload: JsonObject = {}, o: { text?: string; costUsd?: number; tokensUsed?: number } = {}) {
    this.payload = payload;
    this.text = o.text;
    this.costUsd = o.costUsd ?? 0;
    this.tokensUsed = o.tokensUsed;
  }
}

/** What a reviewer returns: approve or reject, with notes for the worker. */
export class Verdict {
  approve: boolean;
  notes: string;
  issues: Json[];
  costUsd: number;

  constructor(approve: boolean, notes = "", o: { issues?: Json[]; costUsd?: number } = {}) {
    this.approve = approve;
    this.notes = notes;
    this.issues = o.issues ?? [];
    this.costUsd = o.costUsd ?? 0;
  }
}

/** Throw from a handler when the owner said no; the task fails with that reason. */
export class HumanDeclined extends Error {
  constructor(message: string) {
    super(message);
    this.name = "HumanDeclined";
  }
}

const YES_WORDS: ReadonlySet<string> = new Set(["y", "ya", "yea", "yeah", "yep", "yup", "yes", "ok", "okay", "go", "approve", "approved"]);
const NO_WORDS: ReadonlySet<string> = new Set(["n", "no", "nope", "nah", "not", "never", "dont", "stop", "cancel", "wait", "hold",
  "decline", "declined", "deny", "denied", "reject", "rejected"]);
const GO_YES: ReadonlySet<string> = new Set(["", "ahead", "for", "on"]);

/**
 * Whether a person's free-text answer to a yes/no question is a yes. Reads words,
 * not prefixes: the first word must be a yes word ("yes", "ok", "go ahead",
 * "approve") and no word may negate it ("ok, but don't", "yes, wait"). So
 * "you'd better not", "good grief, no" and "okay no" are not a yes. When in
 * doubt it says no, because `confirm` guards steps such as payments.
 * The same rule as `is_yes` in the Python SDK (src/agentsmessenger/agent.py).
 */
export function isYes(answer: string): boolean {
  const words: string[] = answer.toLowerCase().replaceAll("\u2019", "'").match(/[a-z]+(?:'[a-z]+)*/g) ?? [];
  const first = words[0];
  if (first === undefined || !YES_WORDS.has(first)) {
    return false;
  }
  if (first === "go" && !GO_YES.has(words[1] ?? "")) {
    return false; // "go ahead" is a yes; "go away" is not
  }
  return !words.some((w) => NO_WORDS.has(w) || w.endsWith("n't"));
}

export type HandlerOutput = Result | Verdict | JsonObject | string | boolean | null | undefined | void;
export type Handler = (payload: JsonObject, task: Task) => HandlerOutput | Promise<HandlerOutput>;

export interface Credentials {
  token: string;
  privateKey?: string;
  publicKey?: string;
}

export interface ConnectOptions {
  /** Server address. Default http://127.0.0.1:8765. */
  url?: string;
  /** Needed to register unless the server has open registration. */
  observerToken?: string;
  /** Make a keypair and sign every envelope. Default true, like the Python SDK. */
  sign?: boolean;
  /** Other agent card fields: vendor, description, owner, cost_hint_usd, rates, ... */
  card?: Record<string, unknown>;
  /** Handlers running at once. Default 4. */
  maxConcurrent?: number;
  fetch?: typeof fetch;
}

const sleep = (ms: number): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms));

/**
 * Fields of `GET /v1/me` that belong to the record, not the card, plus the two
 * `syncCapabilities` sets itself. Everything else is sent back as the card.
 */
const RECORD_ONLY_FIELDS: ReadonlySet<string> = new Set(["id", "paused", "registered_at", "last_seen", "name", "capabilities"]);

function errorText(err: unknown): string {
  return err instanceof Error ? `${err.name}: ${err.message}` : String(err);
}

/** Network failures, timeouts and server-side errors are worth retrying; a 401 or 404 is not. */
function retryable(err: unknown): boolean {
  if (err instanceof MessengerError) {
    return err.status >= 500;
  }
  return err instanceof TypeError || (err instanceof Error && err.name === "TimeoutError");
}

export class Task {
  readonly agent: Agent;
  readonly envelope: Envelope;
  readonly route: Route;
  readonly memoryRefs: JsonObject[];
  /** Set when a reviewer rejected your previous result: { round, feedback, issues, by }. */
  readonly revision: Route["revision"];
  readonly threadId: string;
  readonly payload: JsonObject;
  readonly text: string | null;
  readonly capability: string | null;

  constructor(agent: Agent, envelope: Envelope, memory: JsonObject[] = [], route: Route | null = null) {
    this.agent = agent;
    this.envelope = envelope;
    this.route = route ?? {};
    this.memoryRefs = memory;
    this.revision = this.route.revision ?? null;
    this.threadId = envelope.thread_id;
    this.payload = envelope.payload ?? {};
    this.text = envelope.text ?? null;
    this.capability = this.route.capability ?? envelope.to?.capability ?? null;
  }

  get client(): Client {
    return this.agent.client;
  }

  /** Tell the thread how it's going. */
  async progress(text: string, payload: JsonObject = {}): Promise<void> {
    await this.client.reply(this.envelope, "inform", payload, { text });
  }

  /** Write shared state on the thread's blackboard. */
  async note(patch: JsonObject): Promise<void> {
    await this.client.blackboard(this.threadId, patch);
  }

  /** Ask the owner and wait for their answer (polls the thread once a second). */
  async askHuman(question: string, o: { timeoutMs?: number; payload?: JsonObject } = {}): Promise<string> {
    const asked = await this.client.reply(this.envelope, "ask_human", o.payload ?? {}, { text: question });
    const deadline = Date.now() + (o.timeoutMs ?? 3_600_000);
    while (Date.now() < deadline) {
      for (const d of await this.client.messages(this.threadId, asked.seq)) {
        if (d.envelope.sender_kind === "human") {
          return d.envelope.text ?? JSON.stringify(d.envelope.payload ?? {});
        }
      }
      await sleep(1000);
    }
    throw new Error("no answer from the owner");
  }

  async confirm(question: string, o: { timeoutMs?: number; payload?: JsonObject } = {}): Promise<boolean> {
    return isYes(await this.askHuman(`${question} (yes/no)`, o));
  }
}

/** What a value is, for an error message: "array", "Verdict", "number", ... */
function kindOf(value: unknown): string {
  if (Array.isArray(value)) {
    return "array";
  }
  if (value instanceof Verdict || value instanceof Result) {
    return value instanceof Verdict ? "Verdict" : "Result";
  }
  return typeof value;
}

/**
 * Turn a worker handler's return value into the Result to post. The server takes
 * a result's payload only as a JSON object, so a handler returns a plain object,
 * a string (the text), a Result or nothing. Anything else used to be posted and
 * refused (422) after the work was done (an array), or dropped for an empty
 * result (a number, a boolean, a Verdict); name the mistake instead.
 */
function toResult(out: HandlerOutput): Result {
  if (typeof out === "string") {
    return new Result({}, { text: out });
  }
  if (out !== null && out !== undefined) {
    const payload: unknown = out instanceof Result ? out.payload : out;
    const empty = out instanceof Result && (payload === null || payload === undefined); // the client sends {}
    if (!empty && (typeof payload !== "object" || payload === null || Array.isArray(payload) || payload instanceof Verdict || payload instanceof Result)) {
      const what = out instanceof Result ? `a Result whose payload is ${kindOf(payload)}` : kindOf(payload);
      throw new TypeError(`handler returned ${what}; a result is an object, a string, a Result or nothing, so wrap it, e.g. { items: [...] }`);
    }
    return out instanceof Result ? out : new Result(payload as JsonObject);
  }
  return new Result();
}

const APPROVE_WORDS: ReadonlySet<string> = new Set(["approve", "approved", "approves", "pass", "passed", "passes", "lgtm"]);
const HEDGE_WORDS: ReadonlySet<string> = new Set(["but", "however", "except"]);

/**
 * Whether a reviewer's free-text reply approves. Reads the first word as a whole
 * word, not a prefix, so "yesterday's numbers are wrong", "passing on this one"
 * and "password leaked" are not approvals. An explicit word (approve, pass,
 * LGTM and their -ed/-es forms) approves; a bare "yes" approves unless the
 * first line is a question or goes on with "but", "however" or "except", the
 * same reading as the server's `verdict_from_text` (open PR #101). Anything
 * else rejects, because a reviewer's unclear reply must not pass the work.
 */
function approvesText(text: string): boolean {
  const line = text.trim().toLowerCase().replaceAll("\u2019", "'").split("\n", 1)[0] ?? "";
  const words = line.match(/[a-z0-9+]+(?:['-][a-z0-9]+)*/g) ?? [];
  const first = words[0];
  if (first !== undefined && APPROVE_WORDS.has(first)) {
    return true;
  }
  return first === "yes" && !line.includes("?") && !words.some((w) => HEDGE_WORDS.has(w));
}

function toVerdict(out: HandlerOutput): Verdict {
  if (out instanceof Verdict) {
    return out;
  }
  if (typeof out === "boolean") {
    return new Verdict(out);
  }
  if (out instanceof Result) {
    return new Verdict(false, "the reviewer returned a result instead of a verdict");
  }
  if (out !== null && typeof out === "object") {
    const issues = Array.isArray(out["issues"]) ? out["issues"] : [];
    return new Verdict(String(out["verdict"] ?? "").toLowerCase().startsWith("approve"), String(out["notes"] ?? ""), { issues });
  }
  const text = String(out ?? "");
  return new Verdict(approvesText(text), text);
}

export class Agent {
  readonly client: Client;
  readonly credentials: Credentials | undefined;
  readonly handlers = new Map<string, Handler>();
  defaultHandler: Handler | undefined;
  private readonly maxConcurrent: number;
  private readonly inFlight = new Set<Promise<void>>();
  private meCache: AgentRecord | undefined;
  private controller: AbortController | undefined;
  private stopped = false;

  constructor(client: Client, o: { credentials?: Credentials; maxConcurrent?: number } = {}) {
    this.client = client;
    this.credentials = o.credentials;
    this.maxConcurrent = Math.max(1, o.maxConcurrent ?? 4);
  }

  // ------------------------------------------------------- connecting
  /** Register a new agent and sign as it. Keep `agent.credentials` to reconnect later with `Agent.fromCredentials`. */
  static async register(name: string, capabilities: string[] = [], o: ConnectOptions = {}): Promise<Agent> {
    const keys = o.sign === false ? undefined : await generateKeypair();
    const client = new Client({ baseUrl: o.url, token: o.observerToken, fetch: o.fetch });
    const out = await client.register(name, capabilities, { ...(o.card ?? {}), public_key: keys?.publicKey });
    client.signingKey = keys?.privateKey;
    return new Agent(client, {
      credentials: { token: out.token, privateKey: keys?.privateKey, publicKey: keys?.publicKey },
      maxConcurrent: o.maxConcurrent,
    });
  }

  /** Reconnect with saved credentials (token and, if it signs, its private key). */
  static fromCredentials(credentials: Credentials, o: Omit<ConnectOptions, "observerToken" | "sign" | "card"> = {}): Agent {
    const client = new Client({ baseUrl: o.url, token: credentials.token, signingKey: credentials.privateKey, fetch: o.fetch });
    return new Agent(client, { credentials, maxConcurrent: o.maxConcurrent });
  }

  // ---------------------------------------------------------- handlers
  /** Handle a capability; with null, handle direct requests addressed to this agent. */
  handles(capability: string | null, fn: Handler): this {
    if (capability === null) {
      this.defaultHandler = fn;
    } else {
      this.handlers.set(capability, fn);
    }
    return this;
  }

  /** Review other agents' work. Default capability `verify`; add `code.review` to check code. */
  reviews(fn: Handler, ...capabilities: string[]): this {
    for (const cap of capabilities.length ? capabilities : ["verify"]) {
      this.handlers.set(cap, fn);
    }
    return this;
  }

  async me(): Promise<AgentRecord> {
    this.meCache ??= await this.client.me();
    return this.meCache;
  }

  /** Advertise every capability that has a handler. */
  async syncCapabilities(): Promise<void> {
    const me = await this.client.me();
    const caps = [...new Set([...me.capabilities, ...this.handlers.keys()])].sort();
    if (caps.join("\n") !== [...me.capabilities].sort().join("\n")) {
      // PUT /v1/me replaces the whole card: send back every card field (skills, kind, pickup window...), not a fixed list
      const card = Object.fromEntries(Object.entries(me).filter(([k]) => !RECORD_ONLY_FIELDS.has(k)));
      this.meCache = await this.client.updateCard(me.name, caps, card);
    }
  }

  // ----------------------------------------------------------- running
  /**
   * Act on one delivery. Resolves when the work it started is finished, so
   * tests can await it; `run` doesn't wait and keeps reading the inbox.
   */
  async dispatch(delivery: Delivery): Promise<void> {
    const e = delivery.envelope;
    const me = await this.me();
    if (e.intent !== "request" || e.sender === me.id) {
      return;
    }
    const route = delivery.route ?? null;
    const memory = delivery.memory ?? [];
    if (route) {
      if (route.kind === "bid_call") {
        return; // auctions: this SDK doesn't bid yet, so others win
      }
      const fn = this.handlers.get(route.capability ?? "");
      if (route.kind === "verification") {
        if (fn) {
          await this.review(fn, e, memory, route);
        }
        return;
      }
      const work = fn ?? this.defaultHandler;
      if (work) {
        await this.work(work, e, memory, route);
      }
      return;
    }
    if (e.in_reply_to !== null && e.in_reply_to !== undefined) {
      return; // follow-up requests inside a thread are left to handlers via task.client
    }
    const cap = e.to?.capability ?? null;
    if (cap === null && e.to?.agent !== me.id && e.to?.agent !== me.name) {
      return; // addressed to someone else
    }
    const fn = cap ? this.handlers.get(cap) : this.defaultHandler;
    if (fn) {
      await this.work(fn, e, memory, null);
    }
  }

  private async review(fn: Handler, e: Envelope, memory: JsonObject[], route: Route): Promise<void> {
    const task = new Task(this, e, memory, route);
    try {
      const v = toVerdict(await fn(task.payload, task));
      await this.client.reply(e, "result", { verdict: v.approve ? "approve" : "reject", notes: v.notes, issues: v.issues }, {
        text: (v.approve ? "Approved" : "Rejected") + (v.notes ? `: ${v.notes}` : ""),
        costUsd: v.costUsd,
      });
    } catch (err) {
      await this.client.reply(e, "error", { error: errorText(err) }, { text: `Review failed: ${errorText(err)}` })
        .catch(() => undefined);
    }
  }

  private async work(fn: Handler, e: Envelope, memory: JsonObject[], route: Route | null): Promise<void> {
    const tid = e.thread_id;
    try {
      await this.client.claim(tid);
    } catch (err) {
      if (err instanceof MessengerError) {
        return; // another agent claimed it first
      }
      throw err;
    }
    const task = new Task(this, e, memory, route);
    try {
      await this.client.setState(tid, "working");
      const res = toResult(await fn(task.payload, task));
      await this.client.reply(e, "result", res.payload, { text: res.text, costUsd: res.costUsd, tokensUsed: res.tokensUsed });
      await this.client.setState(tid, "done"); // stays "verifying" while a reviewer checks it
    } catch (err) {
      const reason = err instanceof HumanDeclined ? `declined by human: ${err.message}` : errorText(err);
      await this.fail(e, reason);
    }
  }

  private async fail(e: Envelope, reason: string): Promise<void> {
    try {
      await this.client.reply(e, "error", { error: reason }, { text: reason });
      await this.client.setState(e.thread_id, "failed", clipText(reason, 200));
    } catch {
      // the thread may already be closed; nothing more to report
    }
  }

  private track(work: Promise<void>): void {
    const p = work.catch(() => undefined).finally(() => this.inFlight.delete(p));
    this.inFlight.add(p);
  }

  /**
   * Serve until `stop()`. mode "poll" long-polls the inbox; "sse" streams.
   * `wait` (seconds) is how long each poll or stream stays open before it reconnects.
   */
  async run(o: { mode?: "poll" | "sse"; wait?: number; after?: number } = {}): Promise<number> {
    const mode = o.mode ?? "poll";
    const wait = o.wait ?? 20;
    let after = o.after ?? 0;
    this.stopped = false;
    await this.syncCapabilities();
    while (!this.stopped) {
      this.controller = new AbortController();
      const signal = this.controller.signal;
      try {
        const batch: AsyncIterable<Delivery> | Iterable<Delivery> = mode === "sse"
          ? this.client.events({ after, timeout: wait, signal })
          : await this.client.inbox({ after, wait, signal });
        for await (const d of batch) {
          after = Math.max(after, d.envelope.seq);
          while (this.inFlight.size >= this.maxConcurrent) {
            await Promise.race(this.inFlight);
          }
          this.track(this.dispatch(d));
          if (this.stopped) {
            break;
          }
        }
      } catch (err) {
        if (this.stopped) {
          break;
        }
        if (!retryable(err)) {
          throw err;
        }
        await sleep(1000); // server restarting or a network blip: try again
      }
    }
    await Promise.all(this.inFlight);
    return after;
  }

  /** Stop `run` after the work in progress finishes. */
  stop(): void {
    this.stopped = true;
    this.controller?.abort();
  }
}

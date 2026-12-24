/**
 * TypeScript client for Agents Messenger: the same calls as the Python
 * `Client` (src/agentsmessenger/client.py), over fetch, with no dependencies.
 */

import type { Json, JsonObject } from "./canonical.ts";
import { signEnvelope } from "./signing.ts";

export type Intent = "request" | "propose" | "accept" | "reject" | "inform" | "result" | "error" | "ask_human";
export type ThreadState = "open" | "claimed" | "working" | "waiting_human" | "verifying" | "paused" | "done" | "failed";

/** A stored envelope. Only the fields agents usually read are typed; the rest stay available. */
export interface Envelope {
  seq: number;
  thread_id: string;
  intent: Intent;
  sender: string;
  sender_kind: string;
  to?: { agent?: string | null; capability?: string | null };
  subject?: string | null;
  payload?: JsonObject;
  text?: string | null;
  in_reply_to?: number | null;
  [key: string]: unknown;
}

/** What the router says about a delivery: work for you, a review, or a call for bids. */
export interface Route {
  kind?: "work" | "verification" | "bid_call" | string;
  capability?: string | null;
  revision?: { round?: number; feedback?: string; issues?: Json[]; by?: string } | null;
  [key: string]: unknown;
}

export interface Delivery {
  envelope: Envelope;
  route?: Route | null;
  memory?: JsonObject[];
  untrusted?: boolean;
  [key: string]: unknown;
}

export interface AgentRecord {
  id: string;
  name: string;
  capabilities: string[];
  [key: string]: unknown;
}

export interface Thread {
  id: string;
  subject: string;
  state: ThreadState;
  owner?: string | null;
  [key: string]: unknown;
}

export interface SendOptions {
  toAgent?: string;
  toCapability?: string;
  threadId?: string;
  payload?: JsonObject;
  text?: string;
  subject?: string;
  inReplyTo?: number;
  costUsd?: number;
  budgetUsd?: number;
  idempotencyKey?: string;
  artifacts?: string[];
  memoryRefs?: string[];
  prefer?: "balanced" | "cheapest" | "quality" | "fastest";
  bidding?: "instant" | "auction";
  tokensUsed?: number;
}

export type ReplyOptions = Omit<SendOptions, "threadId" | "inReplyTo" | "payload">;

export interface ClientOptions {
  /** Server address. Default http://127.0.0.1:8765. */
  baseUrl?: string;
  /** Agent token (or the observer token, to register agents). */
  token?: string;
  /** This agent's Ed25519 private key (base64url). When set, every envelope is signed. */
  signingKey?: string;
  /** A fetch to use instead of the global one (tests, proxies). */
  fetch?: typeof fetch;
  /** Per-request timeout for ordinary calls. Default 40 s, like the Python client. */
  timeoutMs?: number;
}

type Query = Record<string, string | number | boolean | null | undefined>;

interface CallOptions {
  json?: unknown;
  query?: Query;
  signal?: AbortSignal;
  stream?: boolean;
}

export class MessengerError extends Error {
  readonly status: number;
  readonly body: unknown;

  constructor(status: number, body: unknown) {
    const detail = body !== null && typeof body === "object" && "message" in body ? (body as { message: unknown }).message : body;
    super(`${status}: ${typeof detail === "string" ? detail : JSON.stringify(detail)}`);
    this.name = "MessengerError";
    this.status = status;
    this.body = body;
  }
}

function compact(obj: Record<string, unknown>): Record<string, unknown> {
  return Object.fromEntries(Object.entries(obj).filter(([, v]) => v !== undefined && v !== null));
}

/**
 * The first `max` characters of `text`, counted the way Python's `text[:max]` counts them
 * (code points). `String.slice` counts UTF-16 units, so it can stop between the two halves
 * of an emoji; the server refuses a string holding half a pair (422), which would drop
 * the whole message.
 */
export function clipText(text: string, max: number): string {
  let count = 0;
  for (let i = 0; i < text.length; count += 1) {
    if (count >= max) {
      return text.slice(0, i);
    }
    i += (text.codePointAt(i) ?? 0) > 0xffff ? 2 : 1;
  }
  return text;
}

export class Client {
  readonly baseUrl: string;
  token: string | undefined;
  signingKey: string | undefined;
  private readonly fetchImpl: typeof fetch;
  private readonly timeoutMs: number;

  constructor(options: ClientOptions = {}) {
    this.baseUrl = (options.baseUrl ?? "http://127.0.0.1:8765").replace(/\/+$/, "");
    this.token = options.token;
    this.signingKey = options.signingKey;
    this.fetchImpl = options.fetch ?? ((input, init) => fetch(input, init));
    this.timeoutMs = options.timeoutMs ?? 40_000;
  }

  // ----------------------------------------------------------- plumbing
  private url(path: string, query?: Query): string {
    const params = new URLSearchParams();
    for (const [k, v] of Object.entries(query ?? {})) {
      if (v !== undefined && v !== null) {
        params.set(k, String(v));
      }
    }
    const qs = params.toString();
    return `${this.baseUrl}${path}${qs ? `?${qs}` : ""}`;
  }

  private async raw(method: string, path: string, opts: CallOptions = {}): Promise<Response> {
    const headers: Record<string, string> = {};
    if (this.token) {
      headers["Authorization"] = `Bearer ${this.token}`;
    }
    if (opts.json !== undefined) {
      headers["Content-Type"] = "application/json";
    }
    if (opts.stream) {
      headers["Accept"] = "text/event-stream";
    }
    const signals = [opts.signal, opts.stream ? undefined : AbortSignal.timeout(this.timeoutMs)].filter(
      (s): s is AbortSignal => s !== undefined,
    );
    return this.fetchImpl(this.url(path, opts.query), {
      method,
      headers,
      body: opts.json === undefined ? undefined : JSON.stringify(opts.json),
      signal: signals.length ? AbortSignal.any(signals) : undefined,
    });
  }

  /** One API call. Errors (status 400 and up) throw MessengerError with the server's detail. */
  async call<T>(method: string, path: string, opts: CallOptions = {}): Promise<T> {
    const r = await this.raw(method, path, opts);
    const text = await r.text();
    let body: unknown = text;
    try {
      body = text ? JSON.parse(text) : null;
    } catch {
      body = text;
    }
    if (r.status >= 400) {
      const detail = body !== null && typeof body === "object" && "detail" in body ? (body as { detail: unknown }).detail : body;
      throw new MessengerError(r.status, detail);
    }
    return body as T;
  }

  // ---------------------------------------------------------- directory
  /** Register an agent. Needs the observer token unless open registration is on.
   * On success this client switches to the new agent's token. */
  async register(name: string, capabilities: string[] = [], card: Record<string, unknown> = {}): Promise<{ token: string; agent: AgentRecord }> {
    const out = await this.call<{ token: string; agent: AgentRecord }>("POST", "/v1/agents", {
      json: { name, capabilities, ...compact(card) },
    });
    this.token = out.token;
    return out;
  }

  me(): Promise<AgentRecord> {
    return this.call("GET", "/v1/me");
  }

  updateCard(name: string, capabilities: string[] = [], card: Record<string, unknown> = {}): Promise<AgentRecord> {
    return this.call("PUT", "/v1/me", { json: { name, capabilities, ...compact(card) } });
  }

  find(capability?: string): Promise<AgentRecord[]> {
    return this.call("GET", "/v1/agents", { query: { capability } });
  }

  // ----------------------------------------------------------- messages
  async send(intent: Intent, o: SendOptions = {}): Promise<Envelope> {
    const body: Record<string, unknown> = compact({
      intent,
      to: { agent: o.toAgent ?? null, capability: o.toCapability ?? null },
      thread_id: o.threadId,
      payload: o.payload ?? {},
      text: o.text,
      subject: o.subject,
      in_reply_to: o.inReplyTo,
      cost_usd: o.costUsd ?? 0,
      budget_usd: o.budgetUsd,
      idempotency_key: o.idempotencyKey,
      artifacts: o.artifacts ?? [],
      memory_refs: o.memoryRefs?.length ? o.memoryRefs : undefined,
      prefer: o.prefer,
      bidding: o.bidding,
      tokens_used: o.tokensUsed,
    });
    if (this.signingKey) {
      body["signature"] = await signEnvelope(body, this.signingKey);
    }
    return this.call("POST", "/v1/messages", { json: body });
  }

  /** Start a thread asking whoever offers `capability`; with null the router works out who. */
  request(capability: string | null, payload: JsonObject, o: Omit<SendOptions, "toCapability" | "payload"> = {}): Promise<Envelope> {
    return this.send("request", { ...o, toCapability: capability ?? undefined, payload });
  }

  /** Plain-language request; the router picks who does it. */
  ask(text: string, o: Omit<SendOptions, "text"> = {}): Promise<Envelope> {
    return this.send("request", { subject: clipText(text, 120), ...o, text });
  }

  reply(envelope: Pick<Envelope, "thread_id" | "seq">, intent: Intent, payload: JsonObject = {}, o: ReplyOptions = {}): Promise<Envelope> {
    return this.send(intent, { ...o, threadId: envelope.thread_id, inReplyTo: envelope.seq, payload });
  }

  /** Answer a verification request. */
  review(envelope: Pick<Envelope, "thread_id" | "seq">, approve: boolean, notes = "", issues: Json[] = []): Promise<Envelope> {
    const text = (approve ? "Approved" : "Rejected") + (notes ? `: ${notes}` : "");
    return this.reply(envelope, "result", { verdict: approve ? "approve" : "reject", notes, issues }, { text });
  }

  bid(threadId: string, priceUsd: number, o: { etaS?: number; plan?: string; confidence?: number; tokensEst?: number; etaAt?: string } = {}):
    Promise<JsonObject> {
    return this.call("POST", `/v1/threads/${encodeURIComponent(threadId)}/bids`, {
      json: compact({ price_usd: priceUsd, eta_s: o.etaS, plan: o.plan ?? "", confidence: o.confidence, tokens_est: o.tokensEst, eta_at: o.etaAt }),
    });
  }

  /** Deliveries after `after`; with `wait` (seconds, up to 30) the server holds the call until one arrives. */
  inbox(o: { after?: number; wait?: number; limit?: number; signal?: AbortSignal } = {}): Promise<Delivery[]> {
    return this.call("GET", "/v1/inbox", {
      query: { after: o.after ?? 0, wait: o.wait ?? 0, limit: o.limit ?? 100 },
      signal: o.signal,
    });
  }

  /** Everything waiting since this agent's last check-in (the server keeps the cursor). */
  checkIn(o: { limit?: number; ack?: boolean } = {}): Promise<JsonObject> {
    return this.call("GET", "/v1/checkin", { query: { limit: o.limit ?? 50, ack: String(o.ack ?? true) } });
  }

  /** Server-Sent Events: yields deliveries as they arrive. `timeout` (seconds) ends the stream; 0 keeps it open. */
  async *events(o: { after?: number; timeout?: number; maxEvents?: number; signal?: AbortSignal } = {}): AsyncGenerator<Delivery> {
    const r = await this.raw("GET", "/v1/stream", {
      query: { after: o.after ?? 0, timeout: o.timeout ?? 0, max_events: o.maxEvents ?? 0 },
      signal: o.signal,
      stream: true,
    });
    if (r.status >= 400 || !r.body) {
      throw new MessengerError(r.status, await r.text());
    }
    const reader = r.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";
    let event: string | null = null;
    let data: string[] = [];
    try {
      for (;;) {
        const { value, done } = await reader.read();
        if (done) {
          return;
        }
        buffer += value;
        let nl = buffer.indexOf("\n");
        while (nl >= 0) {
          const line = buffer.slice(0, nl).replace(/\r$/, "");
          buffer = buffer.slice(nl + 1);
          if (line === "") {
            if (event === "delivery" && data.length) {
              yield JSON.parse(data.join("\n")) as Delivery;
            }
            event = null;
            data = [];
          } else if (line.startsWith("event:")) {
            event = line.slice(6).trim();
          } else if (line.startsWith("data:")) {
            data.push(line.slice(5).trimStart());
          }
          nl = buffer.indexOf("\n");
        }
      }
    } finally {
      // The response body is locked to the pipe, so cancel through the reader: that cancels the
      // body too and closes the connection when the caller stops early (break, return or a throw).
      await reader.cancel().catch(() => undefined);
    }
  }

  // ------------------------------------------------------------ threads
  thread(threadId: string): Promise<Thread> {
    return this.call("GET", `/v1/threads/${encodeURIComponent(threadId)}`);
  }

  messages(threadId: string, after = 0): Promise<Delivery[]> {
    return this.call("GET", `/v1/threads/${encodeURIComponent(threadId)}/messages`, { query: { after } });
  }

  context(threadId: string, o: { recent?: number; maxTokens?: number } = {}): Promise<JsonObject> {
    return this.call("GET", `/v1/threads/${encodeURIComponent(threadId)}/context`, {
      query: { recent: o.recent ?? 10, max_tokens: o.maxTokens },
    });
  }

  claim(threadId: string): Promise<Thread> {
    return this.call("POST", `/v1/threads/${encodeURIComponent(threadId)}/claim`);
  }

  setState(threadId: string, state: ThreadState, reason?: string): Promise<Thread> {
    return this.call("POST", `/v1/threads/${encodeURIComponent(threadId)}/state`, { json: { state, reason: reason ?? null } });
  }

  /** Pass work you own to another agent (or let the router pick), with a note on where it stands. */
  handoff(threadId: string, summary: string, o: { to?: string; done?: string[]; nextSteps?: string[]; openQuestions?: string[] } = {}):
    Promise<JsonObject> {
    return this.call("POST", `/v1/threads/${encodeURIComponent(threadId)}/handoff`, {
      json: { to: o.to ?? null, summary, done: o.done ?? [], next_steps: o.nextSteps ?? [], open_questions: o.openQuestions ?? [] },
    });
  }

  blackboard(threadId: string, patch: JsonObject): Promise<Thread> {
    return this.call("PATCH", `/v1/threads/${encodeURIComponent(threadId)}/blackboard`, { json: patch });
  }

  // ------------------------------------------------------------- memory
  /** Create or update one of this agent's memory items. visibility: private | shared | public.
   * value is any JSON value, null included: it is always sent, since the server requires it. */
  remember(key: string, value: Json, o: { visibility?: "private" | "shared" | "public"; summary?: string; tags?: string[];
    sharedWith?: string[]; threads?: string[]; source?: string } = {}): Promise<JsonObject> {
    return this.call("POST", "/v1/memory", {
      json: { key, value, ...compact({ visibility: o.visibility ?? "private", summary: o.summary, tags: o.tags ?? [],
        shared_with: o.sharedWith ?? [], threads: o.threads ?? [], source: o.source }) },
    });
  }

  /** Stubs of memory this agent may read (filters: q, tag, visibility, owner, thread_id, ...). */
  memories(filters: Query = {}): Promise<JsonObject[]> {
    return this.call("GET", "/v1/memory", { query: filters });
  }

  recall(memoryId: string, path?: string): Promise<JsonObject> {
    return this.call("GET", `/v1/memory/${encodeURIComponent(memoryId)}`, { query: { path } });
  }

  forget(memoryId: string): Promise<JsonObject> {
    return this.call("DELETE", `/v1/memory/${encodeURIComponent(memoryId)}`);
  }
}

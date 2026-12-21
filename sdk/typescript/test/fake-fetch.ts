/** A fetch stand-in for unit tests: routes "METHOD /path" to a handler and records every call. */

export interface Call {
  method: string;
  path: string;
  query: URLSearchParams;
  headers: Record<string, string>;
  body: unknown;
}

export type Route = (call: Call, signal: AbortSignal | undefined) => unknown | Promise<unknown>;

export class HttpError {
  readonly status: number;
  readonly body: unknown;

  constructor(status: number, body: unknown) {
    this.status = status;
    this.body = body;
  }
}

export class FakeServer {
  readonly calls: Call[] = [];
  private readonly routes = new Map<string, Route>();

  on(key: string, route: Route): this {
    this.routes.set(key, route);
    return this;
  }

  /** Calls other than the agent looking itself up, as "METHOD /path". */
  trail(): string[] {
    return this.calls.filter((c) => c.path !== "/v1/me").map((c) => `${c.method} ${c.path}`);
  }

  readonly fetch = async (input: string | URL | Request, init: RequestInit = {}): Promise<Response> => {
    const url = new URL(String(input));
    const call: Call = {
      method: init.method ?? "GET",
      path: url.pathname,
      query: url.searchParams,
      headers: (init.headers ?? {}) as Record<string, string>,
      body: typeof init.body === "string" ? JSON.parse(init.body) : undefined,
    };
    this.calls.push(call);
    const route = this.routes.get(`${call.method} ${call.path}`);
    if (!route) {
      return new Response(JSON.stringify({ detail: `no route for ${call.method} ${call.path}` }), { status: 404 });
    }
    try {
      const out = await route(call, init.signal ?? undefined);
      return out instanceof Response ? out : new Response(JSON.stringify(out ?? null), { status: 200 });
    } catch (err) {
      if (err instanceof HttpError) {
        return new Response(JSON.stringify({ detail: err.body }), { status: err.status });
      }
      throw err;
    }
  };
}

/** A promise that never resolves until the signal aborts, like a long-poll with nothing new. */
export function hangUntilAborted(signal: AbortSignal | undefined): Promise<never> {
  return new Promise((_, reject) => {
    signal?.addEventListener("abort", () => reject(signal.reason), { once: true });
  });
}

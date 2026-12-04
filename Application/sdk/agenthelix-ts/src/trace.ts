/**
 * Spans for this app's traces (the app page's Traces tab, and Observability). Calls made inside `span(...)` become
 * child spans. Spans are buffered and sent every few seconds and before the process exits. Tracing never breaks the
 * app: without the platform, spans are dropped quietly.
 */
import { AsyncLocalStorage } from "node:async_hooks";
import { randomBytes } from "node:crypto";

import { configured, request } from "./gateway.js";

export type SpanKind = "agent" | "chain" | "tool" | "retrieval" | "llm" | "embedding" | "guardrail" | "span";

export class Span {
  readonly spanId = randomBytes(8).toString("hex");
  readonly traceId: string;
  readonly parentId: string | null;
  readonly start = Date.now() / 1000;
  status: "ok" | "error" = "ok";
  output: unknown = null;
  model: string | null = null;
  usage: Record<string, number> | null = null;

  constructor(readonly name: string, readonly kind: SpanKind, readonly input: unknown, readonly attributes: Record<string, unknown>, parent?: Span) {
    this.traceId = parent?.traceId ?? randomBytes(16).toString("hex");
    this.parentId = parent?.spanId ?? null;
  }

  record(): Record<string, unknown> {
    return {
      span_id: this.spanId, trace_id: this.traceId, parent_id: this.parentId, name: this.name, kind: this.kind,
      status: this.status, start: this.start, duration_ms: Math.round(Date.now() - this.start * 1000),
      input: this.input, output: this.output, model: this.model, usage: this.usage,
      attributes: Object.keys(this.attributes).length ? this.attributes : null,
    };
  }
}

const current = new AsyncLocalStorage<Span>();
const buffer: Record<string, unknown>[] = [];
let timer: ReturnType<typeof setInterval> | undefined;

export function currentSpan(): Span | undefined {
  return current.getStore();
}

/** Run `fn` inside a span nested under the current one. */
export async function span<T>(name: string, fn: (span: Span) => Promise<T> | T,
                              options: { kind?: SpanKind; input?: unknown; attributes?: Record<string, unknown> } = {}): Promise<T> {
  const s = new Span(name, options.kind ?? "span", options.input ?? null, options.attributes ?? {}, current.getStore());
  try {
    return await current.run(s, () => fn(s));
  } catch (exc) {
    s.status = "error";
    s.output = s.output ?? `${(exc as Error).name}: ${(exc as Error).message}`;
    throw exc;
  } finally {
    enqueue(s.record());
  }
}

function enqueue(record: Record<string, unknown>): void {
  if (["0", "off", "false"].includes((process.env.HELIX_TRACE ?? "on").toLowerCase()) || !configured()) return;
  buffer.push(record);
  if (!timer) {
    timer = setInterval(() => void flush(), 2000);
    timer.unref?.();
    process.once("beforeExit", () => void flush());
  }
}

/** Send what is buffered now (also runs every 2 s and before exit). */
export async function flush(): Promise<void> {
  const batch = buffer.splice(0, buffer.length);
  for (let i = 0; i < batch.length; i += 200) {
    try {
      await request("POST", "/traces", { spans: batch.slice(i, i + 200) }, { attempts: 3, timeoutMs: 30_000 });
    } catch (exc) {
      console.error(`agenthelix trace: ${batch.length - i} spans not sent: ${(exc as Error).message}`);
      return;
    }
  }
}

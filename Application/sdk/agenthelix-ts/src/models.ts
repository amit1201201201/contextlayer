/** Models, embeddings, guardrails and discovery: what every app may use without binding. */
import { HelixError, request } from "./gateway.js";
import { span } from "./trace.js";

export type Message = { role: string; content: unknown; [k: string]: unknown };
export interface Reply { text: string; usage: Record<string, number>; raw: any }

const messages = (prompt: string | Message[]): Message[] =>
  typeof prompt === "string" ? [{ role: "user", content: prompt }] : prompt;

function model(chosen: string | undefined, env: string, what: string): string {
  const m = chosen ?? process.env[env];
  if (!m) throw new HelixError(400, `say which ${what} to use: { model } or set ${env}`);
  return m;
}

/** The organisation's chat models, counted for this app and traced. Any OpenAI chat parameter passes through. */
export const llm = {
  async chat(prompt: string | Message[], options: { model?: string; [param: string]: unknown } = {}): Promise<Reply> {
    const { model: wanted, ...params } = options;
    const msgs = messages(prompt), name = model(wanted, "HELIX_MODEL", "model");
    return span(`llm ${name}`, async (s) => {
      const raw = await request("POST", "/chat/completions", { model: name, messages: msgs, ...params });
      const message = raw.choices?.[0]?.message ?? {};
      s.model = name; s.usage = raw.usage ?? {}; s.output = message.content ?? message;
      return { text: message.content ?? "", usage: raw.usage ?? {}, raw };
    }, { kind: "llm", input: msgs[msgs.length - 1]?.content });
  },

  /** The reply as it is written, piece by piece. */
  async *stream(prompt: string | Message[], options: { model?: string; [param: string]: unknown } = {}): AsyncGenerator<string> {
    const { model: wanted, ...params } = options;
    const name = model(wanted, "HELIX_MODEL", "model");
    const response: Response = await request("POST", "/chat/completions",
      { model: name, messages: messages(prompt), stream: true, ...params }, { stream: true });
    const decoder = new TextDecoder();
    let pending = "";
    for await (const chunk of response.body as unknown as AsyncIterable<Uint8Array>) {
      pending += decoder.decode(chunk, { stream: true });
      const lines = pending.split("\n");
      pending = lines.pop() ?? "";
      for (const line of lines.map((l) => l.trim())) {
        if (!line.startsWith("data: ") || line === "data: [DONE]") continue;
        const event = JSON.parse(line.slice(6));
        if (event.error) throw new HelixError(500, event.error.message ?? String(event.error));
        for (const choice of event.choices ?? []) if (choice.delta?.content) yield choice.delta.content;
      }
    }
  },

  /** The chat models this app may call here. */
  async models(): Promise<string[]> {
    const out = await request("GET", "/models");
    return out.data.filter((m: any) => m.type === "chat").map((m: any) => m.id);
  },
};

export const embeddings = {
  /** One text -> one vector; a list -> a list of vectors. */
  async embed(texts: string | string[], options: { model?: string; dimensions?: number } = {}): Promise<number[] | number[][]> {
    const name = model(options.model, "HELIX_EMBEDDING_MODEL", "embedding model");
    const batch = typeof texts === "string" ? [texts] : texts;
    return span(`embeddings ${name}`, async (s) => {
      const raw = await request("POST", "/embeddings",
        { model: name, input: batch, ...(options.dimensions ? { dimensions: options.dimensions } : {}) });
      const vectors = [...raw.data].sort((a: any, b: any) => (a.index ?? 0) - (b.index ?? 0)).map((d: any) => d.embedding);
      s.model = name; s.usage = raw.usage ?? {}; s.output = `${vectors.length} vector(s)`;
      return typeof texts === "string" ? vectors[0] : vectors;
    }, { kind: "embedding", input: `${batch.length} text(s)` });
  },
};

export interface Check { guardrail: string | null; action: string; blocked: boolean; text: string }

export const guardrails = {
  /** Check text with one of the organisation's guardrails. `failOpen` lets it through when the service is down. */
  async check(text: string, options: { guardrail?: string; failOpen?: boolean } = {}): Promise<Check> {
    return span(`guardrail ${options.guardrail ?? ""}`.trim(), async (s) => {
      try {
        const raw = await request("POST", "/guardrails/check", { text, guardrail: options.guardrail ?? null });
        s.output = raw.action;
        return { guardrail: raw.guardrail, action: raw.action ?? "passthrough", blocked: Boolean(raw.blocked),
                 text: raw.output_text ?? text };
      } catch (exc) {
        if (!(options.failOpen && exc instanceof HelixError && [0, 503].includes(exc.status))) throw exc;
        s.output = `unavailable, allowed through (failOpen): ${exc.message}`;
        return { guardrail: options.guardrail ?? null, action: "unavailable", blocked: false, text };
      }
    }, { kind: "guardrail", input: text });
  },
};

export const CATALOG_KINDS = ["models", "embeddings", "guardrails", "mcp", "context_products", "connectors",
  "knowledge_bases", "graphs", "agents"] as const;

export const catalog = {
  /** What this app may use in its stage, by the rules every call is checked with. */
  async list(kind: (typeof CATALOG_KINDS)[number] = "models"): Promise<any[]> {
    if (!CATALOG_KINDS.includes(kind)) throw new HelixError(400, `unknown catalog '${kind}'`);
    return (await request("GET", `/catalog/${kind}`)).data;
  },
};

/** Bound resources (`helix bind ...`) and platform services: MCP servers, Context Helix products, connectors, knowledge
 * bases and graphs, canvas agents, approvals and OCR. Apps name a resource; the platform holds every credential. */
import { config, enc, HelixError, request } from "./gateway.js";
import { span } from "./trace.js";

async function rpc(path: string, method: string, params: Record<string, unknown> = {}): Promise<any> {
  const out = await request("POST", path, { jsonrpc: "2.0", id: 1, method, params });
  if (out.error) throw new HelixError(400, out.error.message ?? `${method} refused`, "mcp_error");
  return out.result ?? {};
}

const text = (result: any) => (result.content ?? []).map((i: any) => i?.text ?? "").join("");

export const mcp = {
  /** Where any MCP client reaches this bound server: streamable HTTP with the app's key. */
  async connection(server: string) {
    const { base, key } = await config();
    return { url: `${base}/mcp/${enc(server)}`, transport: "streamable_http", headers: { Authorization: `Bearer ${key}` } };
  },
  async tools(server: string): Promise<any[]> {
    return (await rpc(`/mcp/${enc(server)}`, "tools/list")).tools ?? [];
  },
  async call(server: string, tool: string, args: Record<string, unknown> = {}): Promise<any> {
    return span(`${server}.${tool}`, async (s) => {
      const result = await rpc(`/mcp/${enc(server)}`, "tools/call", { name: tool, arguments: args });
      s.output = text(result) || result;
      if (result.isError) throw new HelixError(502, text(result) || `${tool} failed`, "tool_error");
      return result;
    }, { kind: "tool", input: args });
  },
};

async function contextTool(name: string, args: Record<string, unknown>, product?: string): Promise<any> {
  const chosen = product ?? process.env.HELIX_CONTEXT_PRODUCT;
  if (!chosen) throw new HelixError(0, "say which product: { product } or set HELIX_CONTEXT_PRODUCT");
  const result = await rpc(`/context/${enc(chosen)}`, "tools/call", { name, arguments: args });
  if (result.isError) throw new HelixError(403, text(result) || "Context Helix refused the call");
  return result.structuredContent ?? { text: text(result) };
}

export const context = {
  ask: (question: string, options: { product?: string } = {}) => contextTool("ask_question", { question }, options.product),
  search: (query: string, options: { product?: string; limit?: number } = {}) =>
    contextTool("search_concepts", { query, limit: options.limit ?? 10 }, options.product),
  concept: (path: string, options: { product?: string } = {}) => contextTool("get_concept", { path }, options.product),
  /** Rows of a table in the product (its concept path, from `search`). No SQL: the platform builds the query, so a
   * short result can be a policy outcome. The server caps `limit` at 500. */
  query: (table: string, options: { columns?: string[]; limit?: number; product?: string } = {}) =>
    contextTool("query_table", { concept_path: table, limit: options.limit ?? 100,
                                 ...(options.columns ? { columns: options.columns } : {}) }, options.product),
  /** A question answered from live data and the product's definitions; Helix writes and checks the SQL. */
  askLive: (question: string, options: { product?: string } = {}) =>
    contextTool("ask_with_live_data", { question }, options.product),
  async mcpClient(product?: string) {
    const chosen = product ?? process.env.HELIX_CONTEXT_PRODUCT;
    if (!chosen) throw new HelixError(0, "say which product");
    const { base, key } = await config();
    return { url: `${base}/context/${enc(chosen)}`, transport: "streamable_http", headers: { Authorization: `Bearer ${key}` } };
  },
};

const connector = (name: string, action: string, body: unknown, input?: unknown) =>
  span(`${name}.${action}`, () => request("POST", `/connectors/${enc(name)}/${action}`, body), { kind: "tool", input });

export const connectors = {
  schema: (name: string) => request("GET", `/connectors/${enc(name)}/schema`),
  query: (name: string, sql: string, options: { maxRows?: number } = {}) =>
    connector(name, "query", { sql, max_rows: options.maxRows ?? 100 }, sql),
  async listFiles(name: string, folder = "", options: { library?: string; top?: number } = {}): Promise<any[]> {
    return (await connector(name, "list", { folder, library: options.library ?? "Shared Documents", top: options.top ?? 50 })).items;
  },
  async readFile(name: string, itemId: string, options: { library?: string } = {}): Promise<Uint8Array> {
    const out = await connector(name, "read", { item_id: itemId, library: options.library ?? "Shared Documents" });
    return Uint8Array.from(Buffer.from(out.content_base64, "base64"));
  },
  sendMail: (name: string, mail: { to: string | string[]; subject: string; body?: string; cc?: string[]; sender?: string }) =>
    connector(name, "send", { to: Array.isArray(mail.to) ? mail.to : [mail.to], subject: mail.subject,
                              body: mail.body ?? "", cc: mail.cc, from: mail.sender }, mail.subject),
};

export const retrieval = {
  async search(knowledgeBase: string, query: string, options: { k?: number; filter?: Record<string, unknown>; textKey?: string } = {}): Promise<any[]> {
    return span(`retrieve ${knowledgeBase}`, async (s) => {
      const out = await request("POST", `/retrieval/${enc(knowledgeBase)}/search`,
        { query, k: options.k ?? 4, text_key: options.textKey ?? "text", ...(options.filter ? { filter: options.filter } : {}) });
      s.output = `${out.results.length} passage(s)`;
      return out.results;
    }, { kind: "retrieval", input: query });
  },
  async graphSearch(graph: string, query: string, options: { k?: number; searchType?: string; hops?: number } = {}): Promise<any[]> {
    return span(`graph ${graph}`, async () => (await request("POST", `/graph/${enc(graph)}/search`,
      { query, k: options.k ?? 10, hops: options.hops ?? 2, ...(options.searchType ? { search_type: options.searchType } : {}) })).results,
    { kind: "retrieval", input: query });
  },
};

export const agents = {
  /** A bound canvas agent's UAT or PROD release (never its draft): { output, session_id }. */
  invoke: (agent: string, input: string, options: { sessionId?: string } = {}) =>
    span(`agent ${agent}`, () => request("POST", `/agents/${enc(agent)}/invoke`,
      { input, ...(options.sessionId ? { session_id: options.sessionId } : {}) }, { timeoutMs: 300_000 }),
    { kind: "agent", input }),
  /** The agent's answer as it is written, piece by piece. A refusal or a failed run throws HelixError. */
  async *stream(agent: string, input: string, options: { sessionId?: string } = {}): AsyncGenerator<string> {
    const response: Response = await request("POST", `/agents/${enc(agent)}/stream`,
      { input, ...(options.sessionId ? { session_id: options.sessionId } : {}) }, { stream: true, timeoutMs: 300_000 });
    const decoder = new TextDecoder();
    let pending = "";
    let streamed = false;
    for await (const chunk of response.body as unknown as AsyncIterable<Uint8Array>) {
      pending += decoder.decode(chunk, { stream: true });
      const lines = pending.split("\n");
      pending = lines.pop() ?? "";
      for (const line of lines.map((l) => l.trim())) {
        if (!line.startsWith("data: ")) continue;
        const event = JSON.parse(line.slice(6));
        if (event.type === "token") { streamed = true; yield event.text ?? ""; }
        else if (event.type === "error") throw new HelixError(502, event.message ?? "the agent could not run");
        else if (event.type === "end") { if (!streamed && event.output) yield event.output; return; }
      }
    }
  },
};

export interface Decision { id: string; status: string; action?: string; feedback: string; editedValue: string; approved: boolean }

const decision = (body: any): Decision => ({
  id: body.id, status: body.status, action: body.decision?.action, feedback: body.decision?.feedback ?? "",
  editedValue: body.decision?.edited_value ?? "", approved: body.status === "approved",
});

export const approvals = {
  get: async (id: string) => decision(await request("GET", `/approvals/${enc(id)}`)),
  /** Ask a person to decide; with `wait` (default), poll until they do or `timeoutMs` passes. */
  async ask(question: string, options: { context?: string; actions?: string[]; sessionId?: string; wait?: boolean; timeoutMs?: number } = {}): Promise<Decision> {
    let d = decision(await request("POST", "/approvals", { question, context: options.context ?? null,
      actions: options.actions ?? ["Approve", "Reject"], session_id: options.sessionId ?? null }));
    const deadline = Date.now() + (options.timeoutMs ?? 24 * 3600_000);
    let pause = 2000;
    while ((options.wait ?? true) && d.status === "pending" && Date.now() < deadline) {
      await new Promise((r) => setTimeout(r, Math.min(pause, Math.max(0, deadline - Date.now()))));
      pause = Math.min(pause * 1.5, 30_000);
      d = await approvals.get(d.id);
    }
    return d;
  },
};

export const ocr = {
  /** The text of a document (PDF, image, Office), read by the platform. Nothing to bind; up to 20 MB. */
  async read(document: Uint8Array, options: { filename?: string } = {}): Promise<string> {
    return span(`ocr ${options.filename ?? "document"}`, async () => (await request("POST", "/ocr/read",
      { content_base64: Buffer.from(document).toString("base64"), filename: options.filename ?? null }, { timeoutMs: 300_000 })).text,
    { kind: "tool", input: `${document.length} bytes` });
  },
};

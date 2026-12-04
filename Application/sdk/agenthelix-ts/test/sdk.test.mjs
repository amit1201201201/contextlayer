// The TypeScript runtime SDK against a stand-in gateway: the same calls and shapes as the Python SDK.
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { after, before, test } from "node:test";

const seen = [];
let throttle = 0;

const server = createServer(async (req, res) => {
  let raw = "";
  for await (const chunk of req) raw += chunk;
  const body = raw ? JSON.parse(raw) : null;
  seen.push({ path: req.url, auth: req.headers.authorization, body });
  const json = (status, value, headers = {}) => {
    res.writeHead(status, { "Content-Type": "application/json", ...headers });
    res.end(JSON.stringify(value));
  };
  if (throttle > 0) { throttle--; return json(429, { error: { message: "slow down" } }, { "Retry-After": "0" }); }
  if (req.url === "/agents/hr-triage/stream") {
    res.writeHead(200, { "Content-Type": "text/event-stream" });
    for (const text of ["Report ", "it."]) res.write(`data: ${JSON.stringify({ type: "token", text })}\n\n`);
    return res.end(`data: ${JSON.stringify({ type: "end", output: "Report it." })}\n\n`);
  }
  if (req.url === "/chat/completions" && body.stream) {
    res.writeHead(200, { "Content-Type": "text/event-stream" });
    for (const piece of ["Hel", "lo"]) res.write(`data: ${JSON.stringify({ choices: [{ delta: { content: piece } }] })}\n\n`);
    return res.end("data: [DONE]\n\n");
  }
  const routes = {
    "/chat/completions": { choices: [{ message: { role: "assistant", content: "Hi!" } }], usage: { prompt_tokens: 5, completion_tokens: 1 } },
    "/embeddings": { data: (Array.isArray(body?.input) ? body.input : []).map((_, i) => ({ index: i, embedding: [i] })) },
    "/guardrails/check": { guardrail: "pii", action: body?.text?.includes("attack") ? "blocked" : "passthrough", blocked: body?.text?.includes("attack"), output_text: body?.text },
    "/models": { data: [{ id: "gpt-6.1-sol", type: "chat" }, { id: "te3", type: "embedding" }] },
    "/catalog/connectors": { data: [{ name: "hr-db" }] },
    "/traces": { accepted: body?.spans?.length },
    "/mcp/jira": body?.method === "tools/list" ? { result: { tools: [{ name: "search" }] } } : { result: { content: [{ type: "text", text: "3 issues" }], isError: false } },
    "/context/HR%20Policy": { result: { structuredContent: { answer: "90 days" } } },
    "/connectors/hr-db/query": { columns: ["n"], rows: [[1]], truncated: false },
    "/retrieval/hr%2Fhandbook/search": { results: [{ text: "90 days", score: 0.9 }] },
    "/agents/hr-triage/invoke": { output: "Report it to IT.", session_id: "s1" },
    "/context/HR%20Data": { result: { structuredContent: { rows: [[130]], question: body?.params?.arguments } } },
    "/approvals": { id: "a1", status: "pending" },
    "/approvals/a1": { id: "a1", status: "approved", decision: { action: "Approve" } },
    "/ocr/read": { text: "Claim 42", characters: 8 },
  };
  if (req.url in routes) return json(200, routes[req.url]);
  json(403, { error: { message: "not bound", code: "not_bound" } });
});

let sdk;
before(async () => {
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  process.env.HELIX_LLM_BASE_URL = `http://127.0.0.1:${server.address().port}`;
  process.env.HELIX_API_KEY = "hxa_test";
  sdk = await import("../dist/index.js");
});
after(() => server.close());

test("models, streaming, embeddings, guardrails and discovery", async () => {
  const { llm, embeddings, guardrails, catalog } = sdk;
  assert.equal((await llm.chat("hi", { model: "m" })).text, "Hi!");
  let streamed = "";
  for await (const piece of llm.stream("hi", { model: "m" })) streamed += piece;
  assert.equal(streamed, "Hello");
  assert.deepEqual(await embeddings.embed(["a", "b"], { model: "e" }), [[0], [1]]);
  assert.equal((await guardrails.check("an attack")).blocked, true);
  assert.deepEqual(await llm.models(), ["gpt-6.1-sol"]);
  assert.equal((await catalog.list("connectors"))[0].name, "hr-db");
  assert.ok(seen.every((s) => s.auth === "Bearer hxa_test"));
});

test("throttling is retried; a refusal is a HelixError with the platform's code", async () => {
  const { llm, connectors, HelixError } = sdk;
  throttle = 2;
  assert.equal((await llm.chat("hi", { model: "m" })).text, "Hi!");
  await assert.rejects(connectors.query("someone-elses", "select 1"), (e) => e instanceof HelixError && e.code === "not_bound" && e.status === 403);
});

test("bound resources, agents, approvals and OCR", async () => {
  const { mcp, context, connectors, retrieval, agents, approvals, ocr } = sdk;
  assert.equal((await mcp.tools("jira"))[0].name, "search");
  assert.equal((await mcp.call("jira", "search", { q: "bugs" })).content[0].text, "3 issues");
  assert.equal((await context.ask("Probation?", { product: "HR Policy" })).answer, "90 days");
  assert.deepEqual((await connectors.query("hr-db", "select 1")).rows, [[1]]);
  assert.equal((await retrieval.search("hr/handbook", "probation"))[0].text, "90 days");
  assert.equal((await agents.invoke("hr-triage", "laptop stolen")).output, "Report it to IT.");
  const pieces = [];
  for await (const piece of agents.stream("hr-triage", "laptop stolen")) pieces.push(piece);
  assert.deepEqual(pieces, ["Report ", "it."]);
  const rows = await context.query("hr_db/tables/public--employees", { product: "HR Data", columns: ["name"], limit: 5 });
  assert.deepEqual(rows.question, { concept_path: "hr_db/tables/public--employees", limit: 5, columns: ["name"] });
  assert.deepEqual((await context.askLive("How many employees?", { product: "HR Data" })).question, { question: "How many employees?" });
  assert.equal((await approvals.ask("Send it?", { timeoutMs: 10_000 })).approved, true);
  assert.equal(await ocr.read(new Uint8Array([37, 80, 68, 70]), { filename: "scan.pdf" }), "Claim 42");
});

test("calls inside a span become its children in one trace", async () => {
  const { trace, llm } = sdk;
  seen.length = 0;
  await trace.span("answer", async () => { await llm.chat("hi", { model: "m" }); }, { kind: "agent" });
  await trace.flush();
  const spans = seen.filter((s) => s.path === "/traces").flatMap((s) => s.body.spans);
  const root = spans.find((s) => s.kind === "agent"), child = spans.find((s) => s.kind === "llm");
  assert.equal(child.parent_id, root.span_id);
  assert.equal(child.trace_id, root.trace_id);
  assert.equal(root.parent_id, null);
});

test("the agent contract: only the platform's key, who is asking, and the /stream events", async () => {
  const { agent } = sdk;
  assert.equal(agent.authorized("Bearer hxa_test"), true);
  assert.equal(agent.authorized("Bearer hxa_other"), false);
  assert.equal(agent.authorized(undefined), false);
  const person = { id: "u1", email: "a@b.c", name: "A", person_id: "p1" };
  assert.deepEqual(agent.caller({ input: "hi", user: person }), person);
  assert.equal(agent.caller({ input: "hi", user: { id: null, email: "" } }), null);   // a trigger: nobody
  assert.equal(agent.caller(undefined), null);
  const read = async (pieces) => { const out = []; for await (const e of agent.events(pieces)) out.push(JSON.parse(e.slice(6))); return out; };
  assert.deepEqual(await read(["Hel", "lo"]), [{ type: "token", text: "Hel" }, { type: "token", text: "lo" }, { type: "end", output: "Hello" }]);
  async function* failing() { yield "Hi"; throw new Error("model down"); }
  assert.deepEqual((await read(failing())).at(-1), { type: "error", message: "model down" });
});

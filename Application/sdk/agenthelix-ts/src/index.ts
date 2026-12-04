/**
 * Agent Helix runtime SDK for TypeScript/Node: the same capabilities as the Python `agenthelix` runtime, through the
 * platform's Capability Gateway with the app's key (HELIX_LLM_BASE_URL, HELIX_API_KEY).
 *
 *   import { llm, trace, retrieval } from "@agenthelix/sdk";
 *   await trace.span("answer", async () => (await llm.chat("Hello", { model: "gpt-6.1-sol" })).text, { kind: "agent" });
 */
export { HelixError, configured } from "./gateway.js";
export * as agent from "./agent.js";
export type { Caller } from "./agent.js";
export * as trace from "./trace.js";
export { catalog, embeddings, guardrails, llm } from "./models.js";
export type { Check, Message, Reply } from "./models.js";
export { agents, approvals, connectors, context, mcp, ocr, retrieval } from "./resources.js";
export type { Decision } from "./resources.js";

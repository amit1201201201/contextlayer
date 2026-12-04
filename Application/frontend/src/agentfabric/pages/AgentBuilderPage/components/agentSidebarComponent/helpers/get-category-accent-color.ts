/**
 * One accent per category, and they have to be DISTINCT to be worth having.
 *
 * `context_product`, `GraphRAG` and `OCR` were absent, so all three fell
 * through to the `#2563eb` default and matched `input_output` — four rows, one
 * colour, in a list whose whole point is telling categories apart. `Guardrails`
 * and `HumanInTheLoop` were both `#6b7280`.
 *
 * These are inline hex rather than Tailwind classes on purpose: the
 * `[data-product='agentfabric']` rules in `design/agentfabric.css` repaint
 * decorative colour utilities onto the brand, and they match on the class
 * attribute. An inline style is not a class, so the sidebar keeps its
 * wayfinding colour while the rest of the product unifies.
 */
const SIDEBAR_CATEGORY_ACCENTS: Record<string, string> = {
  input_output: "#2563eb",
  agents: "#16a34a",
  mcp: "#0ea5e9",
  context_product: "#7c3aed",
  models: "#c026d3",
  vectorstores: "#ca8a04",
  processing: "#475569",
  logic: "#64748b",
  tools: "#06b6d4",
  Guardrails: "#0d9488",
  HumanInTheLoop: "#6b7280",
  GraphRAG: "#db2777",
  OCR: "#ea580c",
  outputs: "#dc2626",
  prompts: "#7c3aed",
  chains: "#f97316",
  helpers: "#0ea5e9",
};

export const getCategoryAccentColor = (
  categoryName: string,
  nodeColors: Record<string, string>,
) => {
  return SIDEBAR_CATEGORY_ACCENTS[categoryName] ?? nodeColors[categoryName] ?? "#2563eb";
};


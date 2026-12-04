/**
 * The shared Catalogue contract — one shape, two products.
 *
 * **Why an adapter and not a shared import.** `@/…` resolves to
 * `src/agentfabric`, and ContextLayer is deliberately self-contained: its own
 * auth context, its own alert store, its own axios client with its own base URL
 * and interceptors, its own component primitives. Importing Agent Fabric's page
 * into Helix's shell type-checks and then dies at runtime on a context that was
 * never mounted — the worst kind of reuse, because it looks like it worked.
 *
 * The two products also reach the registry through different doors. Agent Fabric
 * calls agentcore on :7860, Helix calls helix-core on :8100. Since the model
 * registry was unified they read the same table, but through different services
 * with different auth — so the data layer genuinely has to be injected. What is
 * common is the *shape* of a model and the *design* of the page, and those are
 * what live here.
 *
 * Nothing in this folder may import from `@/` or from `../../contextlayer`. That
 * is the rule that keeps it shared; a single such import silently makes the
 * module Agent-Fabric-only again.
 */

/** Which sub-product a registry entry is offered to. */
export type ProductTarget = "helix" | "agentfabric";

export const PRODUCT_LABELS: Record<ProductTarget, string> = {
  helix: "Context Helix",
  agentfabric: "Agent Fabric",
};

/**
 * One registered model, as both products need to render it.
 *
 * Deliberately the intersection plus the few fields only one product has, rather
 * than a union per product: a table that renders two shapes needs a branch per
 * cell, and the branch is where the two products' columns drift apart.
 *
 * `products` is NOT `show_in`. `show_in` means *where inside Agent Fabric* a
 * model appears (`orchestrator` / `agent`) and every Agent Fabric row carries
 * it; `products` means which sub-product. Collapsing them empties Agent Fabric's
 * own catalogue, which is a mistake this codebase has already made once.
 */
export interface CatalogueModel {
  id: string;
  /** Display name. Helix calls this `name`; the platform table `display_name`. */
  name: string;
  provider: string;
  /** The provider's own identifier — `gpt-4o`, `text-embedding-3-small`. */
  model_name: string;
  base_url?: string | null;
  /** `llm` | `embedding`. */
  model_type?: string | null;
  status?: string | null;
  /** True when a credential is stored. The key itself is never returned. */
  has_key?: boolean;
  /** Which sub-products this model is offered to. Empty/undefined means all. */
  products?: ProductTarget[] | null;
  /** Agent Fabric only: orchestrator / agent surface. */
  show_in?: string[] | null;
  /** Agent Fabric's single stored environment. */
  environment?: string | null;
  /**
   * The environments a model is promoted to, which is what BOTH products
   * actually store — `environment` is the first of them, kept because Agent
   * Fabric's own row carries it. A model live in both reads "UAT + PROD", and
   * rendering only the singular would report such a model as UAT-only.
   */
  environments?: string[] | null;
  /**
   * `private` · `department`/`workspace` · `organization`. One column on the
   * one shared row — Helix says "workspace" where Agent Fabric says
   * "department", and the stored value is `department`.
   */
  visibility_scope?: string | null;
  rate_limit_rpm?: number | null;
  rate_limit_tpm?: number | null;
  created_by?: string | null;
  last_test_ok?: boolean | null;
  last_test_detail?: string | null;
  last_tested_at?: string | null;
  /** When the registration was created. Optional: a host product that does not
   *  return it gets a dash rather than a broken column. */
  created_at?: string | null;
}

/** What the page may do, and what the host product must supply. */
export interface CatalogueAdapter {
  /** Which product this page is mounted in. Drives defaults and labels. */
  product: ProductTarget;
  list(): Promise<CatalogueModel[]>;
  remove(id: string): Promise<void>;
  /** Returns a human-readable outcome; the page renders it inline on the row. */
  test(id: string): Promise<{ ok: boolean; detail: string }>;
  /**
   * Capabilities the host does not have. A page that renders a Delete button the
   * host cannot honour teaches people the UI is decorative — so the host says
   * what it supports and the page renders only that.
   */
  can: {
    create: boolean;
    remove: boolean;
    test: boolean;
    /**
     * Environment, Visibility and the two rate-limit columns.
     *
     * These were Agent-Fabric-only while Helix had no environment or tenancy
     * model. Gate 5 gave it both — they are columns on the one shared row, so
     * a model scoped to a workspace in Helix IS the department-scoped model in
     * Agent Fabric — and the list endpoint returns them, so both products now
     * declare all four.
     */
    environments: boolean;
    visibility: boolean;
    rateLimits: boolean;
  };
}

/**
 * The environments a model is promoted to, in display order.
 *
 * `environments` is the truth and `environment` is its first element; a row
 * that carries only the singular is read as a one-element list rather than as
 * nothing, because those rows predate the array and are genuinely UAT-only.
 */
export function environmentsOf(model: CatalogueModel): string[] {
  const list = (model.environments ?? []).map((e) => String(e).toLowerCase());
  const chosen = list.length
    ? list
    : model.environment
      ? [String(model.environment).toLowerCase()]
      : [];
  // UAT before PROD always, so two rows with the same pair never read
  // differently because of the order they were written in.
  return ["uat", "prod"].filter((e) => chosen.includes(e)).concat(
    chosen.filter((e) => e !== "uat" && e !== "prod"),
  );
}

/** `llm` when nothing says otherwise — the commoner case by far. */
export function modelKind(model: CatalogueModel): "llm" | "embedding" {
  const declared = (model.model_type ?? "").toLowerCase();
  if (declared === "embedding" || declared === "llm") return declared;
  return /embed/i.test(model.model_name ?? "") ? "embedding" : "llm";
}

/**
 * The products a model is offered to.
 *
 * An absent or empty list means EVERY product, matching the database, where
 * `NULL` means the row predates the column and was registered when there was one
 * product to appear in. Rendering those as "none" would report every legacy row
 * as unavailable everywhere, which is the opposite of true.
 */
export function productsOf(model: CatalogueModel): ProductTarget[] {
  const list = model.products ?? [];
  return list.length ? list : (["helix", "agentfabric"] as ProductTarget[]);
}

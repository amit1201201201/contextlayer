/**
 * The Model Catalogue table — Agent Fabric's design, rendered in either product.
 *
 * **Primitive-free on purpose.** Agent Fabric builds on shadcn under
 * `@/components/ui`; ContextLayer has its own set under `components/ui.tsx`.
 * Neither resolves in the other, so a shared component that reached for either
 * would be shared in name only. Everything here is a plain element with Tailwind
 * classes, which both products compile from the same config — so the table looks
 * identical in both without either lending the other a button.
 *
 * **Columns are earned, not assumed.** A column rendered empty down the whole
 * page teaches people the data is missing rather than the feature, so the
 * adapter says what it supports and the header and body agree — a header
 * rendered from one condition and cells from another is how a table comes to be
 * one column out.
 *
 * Environment, Visibility and the rate limits were Agent-Fabric-only while
 * Helix had no environment or tenancy model. Gate 5 gave it both, and they are
 * columns on the one shared row rather than anything copied, so both products
 * now declare all four. What is still earned is Actions: a Creator may neither
 * edit nor delete, and that column is dropped for them rather than left blank.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import {
  type CatalogueAdapter,
  type CatalogueModel,
  PRODUCT_LABELS,
  environmentsOf,
  modelKind,
  productsOf,
} from "./types";
// FROM `shared/`, NOT from either product. This file's own note at the top
// says a shared component that reaches into one product's tree is shared in
// name only — so the created-date helper lives beside it rather than in
// `contextlayer/lib`, where Agent Fabric could not follow it.
import {
  CREATED_WINDOWS,
  createdDate,
  createdTime,
  withinCreated,
  type CreatedWindow,
} from "../created";

type TypeFilter = "llm" | "embedding";

const CHIP =
  "inline-flex whitespace-nowrap rounded-full px-2 py-0.5 text-xs font-medium";

/** Green for a model that answered, grey for one nobody has asked yet. */
function statusClass(model: CatalogueModel): string {
  const s = (model.status ?? "").toLowerCase();
  if (s === "active") return "bg-emerald-50 text-emerald-700 border border-emerald-200";
  if (s === "unreachable" || model.last_test_ok === false)
    return "bg-red-50 text-red-700 border border-red-200";
  return "bg-gray-100 text-gray-600 border border-gray-200";
}

export interface ModelTableProps {
  adapter: CatalogueAdapter;
  models: CatalogueModel[];
  loading?: boolean;
  /** Refetch, after a destructive or state-changing action. */
  onChanged?: () => void;
  onEdit?: (model: CatalogueModel) => void;
  /** Rendered above the table by the host — its own button, its own modal. */
  actionSlot?: React.ReactNode;
}

export function ModelTable({
  adapter,
  models,
  loading,
  onChanged,
  onEdit,
  actionSlot,
}: ModelTableProps) {
  const [kind, setKind] = useState<TypeFilter>("llm");
  const [provider, setProvider] = useState<string>("all");
  const [created, setCreated] = useState<CreatedWindow>("any");
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [outcome, setOutcome] = useState<Record<string, string>>({});

  const providers = useMemo(
    () => Array.from(new Set(models.map((m) => m.provider).filter(Boolean))).sort(),
    [models],
  );

  const rows = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return models
      .filter((m) => modelKind(m) === kind)
      .filter((m) => provider === "all" || m.provider === provider)
      .filter((m) => withinCreated(m.created_at, created))
      .filter(
        (m) =>
          !needle ||
          `${m.name} ${m.model_name} ${m.provider}`.toLowerCase().includes(needle),
      );
  }, [models, kind, provider, query, created]);

  // `runTest` IS GONE, with the row's Test button. Testing belongs beside the
  // fields it certifies — in the edit dialog and the register form, both of
  // which call `adapter.test`/`testModelConnection` directly. `adapter.test`
  // stays on the interface for them.

  async function remove(model: CatalogueModel) {
    // The name, not "this model". A confirm that does not say WHAT it is about
    // to delete is one people learn to click through.
    if (!window.confirm(`Delete “${model.name}”? This cannot be undone.`)) return;
    setBusy(model.id);
    try {
      await adapter.remove(model.id);
      onChanged?.();
    } catch (e: any) {
      setOutcome((o) => ({
        ...o,
        [model.id]: e?.message ?? "The model could not be deleted.",
      }));
    } finally {
      setBusy(null);
    }
  }

  // ACTIONS IS EARNED — a Creator may neither edit nor delete, so the column
  // and its header rendered empty down the whole page, and a heading promising
  // controls that are not there reads as something failing to load.
  const hasActions = Boolean(onEdit) || adapter.can.remove;

  // SEVEN, not six: the Created column is one of them, plus Actions when it is
  // earned.
  //
  // `columns` drives `colSpan` on the loading and empty rows; a count that
  // disagrees with the header leaves those rows short by a cell, which renders
  // as a torn table exactly when there is nothing else on screen to explain it.
  const columns =
    7 +
    (hasActions ? 1 : 0) +
    (adapter.can.environments ? 1 : 0) +
    (adapter.can.visibility ? 1 : 0) +
    // TWO columns behind one flag — RPM and TPM are never useful apart.
    (adapter.can.rateLimits ? 2 : 0);

  return (
    <div className="flex flex-col gap-4">
      {/* ---- filters ------------------------------------------------- */}
      <div className="flex flex-wrap items-end gap-4">
        <div className="flex flex-col gap-1.5">
          <label className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
            Model type
          </label>
          <div className="flex overflow-hidden rounded-md border">
            {(["llm", "embedding"] as TypeFilter[]).map((k) => (
              <button
                key={k}
                type="button"
                onClick={() => setKind(k)}
                className={`px-6 py-2 text-sm font-medium transition ${
                  kind === k
                    ? "bg-[#d04a02] text-white"
                    : "bg-white text-gray-700 hover:bg-gray-50"
                }`}
              >
                {k === "llm" ? "LLMs" : "Embeddings"}
              </button>
            ))}
          </div>
        </div>

        <div className="flex flex-col gap-1.5">
          <label className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
            Provider
          </label>
          <select
            value={provider}
            onChange={(e) => setProvider(e.target.value)}
            className="h-10 min-w-[180px] rounded-md border bg-white px-3 text-sm"
          >
            <option value="all">All</option>
            {providers.map((p) => (
              <option key={p} value={p}>
                {p}
              </option>
            ))}
          </select>
        </div>

        <div className="flex flex-col gap-1.5">
          <label className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
            Created
          </label>
          <select
            value={created}
            onChange={(e) => setCreated(e.target.value as CreatedWindow)}
            className="h-10 min-w-[170px] rounded-md border bg-white px-3 text-sm"
          >
            {CREATED_WINDOWS.map((w) => (
              <option key={w.value} value={w.value}>
                {w.label}
              </option>
            ))}
          </select>
        </div>

        <div className="flex flex-1 flex-col gap-1.5">
          <label className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
            Search
          </label>
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search models…"
            className="h-10 w-full rounded-md border bg-white px-3 text-sm"
          />
        </div>

        {actionSlot}
      </div>

      {/* ---- table --------------------------------------------------- */}
      <div className="overflow-x-auto rounded-lg border">
        <table className="w-full min-w-[900px] border-collapse">
          <thead className="border-b bg-gray-50/60">
            <tr className="text-left text-xs font-semibold uppercase tracking-wide text-muted-foreground">
              <th className="px-4 py-3">Model</th>
              <th className="px-4 py-3">Provider</th>
              <th className="px-4 py-3">Model ID</th>
              {adapter.can.environments && <th className="px-4 py-3">Environment</th>}
              {adapter.can.visibility && <th className="px-4 py-3">Visibility</th>}
              <th className="px-4 py-3">Type</th>
              {adapter.can.rateLimits && <th className="px-4 py-3">RPM</th>}
              {adapter.can.rateLimits && <th className="px-4 py-3">TPM</th>}
              <th className="px-4 py-3">Available in</th>
              <th className="px-4 py-3">Created</th>
              <th className="px-4 py-3">Status</th>
              {hasActions && <th className="px-4 py-3 text-right">Actions</th>}
            </tr>
          </thead>
          <tbody className="divide-y">
            {loading && (
              <tr>
                <td colSpan={columns} className="px-4 py-10 text-center text-sm text-muted-foreground">
                  Loading models…
                </td>
              </tr>
            )}

            {!loading && rows.length === 0 && (
              <tr>
                <td colSpan={columns} className="px-4 py-14 text-center text-sm text-muted-foreground">
                  {models.length === 0
                    ? "No models onboarded yet."
                    : `No ${kind === "llm" ? "LLM" : "embedding"} models match these filters.`}
                </td>
              </tr>
            )}

            {!loading &&
              rows.map((model) => (
                <tr key={model.id} className="align-middle hover:bg-gray-50/50">
                  {/* The name, and only the name. The base URL and the last
                      test's raw detail used to print beneath it — endpoint
                      plumbing on a catalogue row; the Status chip already
                      says whether it answers. The URL stays in the title
                      attribute for whoever genuinely needs it. */}
                  <td className="px-4 py-4">
                    <div
                      className="text-sm font-medium text-gray-900"
                      title={model.base_url ?? undefined}
                    >
                      {model.name}
                    </div>
                  </td>

                  <td className="px-4 py-4 text-sm">{model.provider}</td>

                  <td className="px-4 py-4">
                    <div
                      className="max-w-[240px] truncate font-mono text-sm text-muted-foreground"
                      title={model.model_name}
                    >
                      {model.model_name}
                    </div>
                  </td>

                  {adapter.can.environments && (
                    <td className="px-4 py-4">
                      {/* ONE CHIP FOR THE PAIR — "UAT + PROD", Agent Fabric's
                        * wording. Two chips read as two separate promotions. */}
                      <span className={`${CHIP} bg-blue-50 uppercase text-blue-700`}>
                        {environmentsOf(model).join(" + ") || "—"}
                      </span>
                    </td>
                  )}

                  {adapter.can.visibility && (
                    <td className="px-4 py-4">
                      <span className={`${CHIP} bg-gray-100 capitalize text-gray-700`}>
                        {/* Helix's word for the shared `department` scope. The
                          * row is the same row; only the vocabulary differs. */}
                        {adapter.product === "helix" && model.visibility_scope === "department"
                          ? "workspace"
                          : (model.visibility_scope ?? "private")}
                      </span>
                    </td>
                  )}

                  <td className="px-4 py-4">
                    <span className={`${CHIP} bg-violet-50 text-violet-700`}>
                      {modelKind(model) === "llm" ? "LLM" : "Embedding"}
                    </span>
                  </td>

                  {/* RPM / TPM. "Unlimited" in italics rather than an em dash:
                    * a blank cell reads as "not known", and the difference
                    * between an unknown limit and no limit is the difference
                    * between a model that throttles and one that does not. */}
                  {adapter.can.rateLimits && (
                    <td className="px-4 py-4 text-sm">
                      {model.rate_limit_rpm == null ? (
                        <span className="italic text-muted-foreground">Unlimited</span>
                      ) : (
                        model.rate_limit_rpm.toLocaleString()
                      )}
                    </td>
                  )}
                  {adapter.can.rateLimits && (
                    <td className="px-4 py-4 text-sm">
                      {model.rate_limit_tpm == null ? (
                        <span className="italic text-muted-foreground">Unlimited</span>
                      ) : (
                        model.rate_limit_tpm.toLocaleString()
                      )}
                    </td>
                  )}

                  {/* AVAILABLE IN — the product targeting, made visible.
                    * A registry shared by two products whose page cannot say
                    * which product a row serves is a registry people will
                    * mis-read every time they open it. */}
                  <td className="px-4 py-4">
                    <div className="flex flex-wrap gap-1">
                      {productsOf(model).map((p) => (
                        <span
                          key={p}
                          className={`${CHIP} ${
                            p === adapter.product
                              ? "bg-[#d04a02]/10 text-[#d04a02]"
                              : "bg-gray-100 text-gray-600"
                          }`}
                          title={
                            p === adapter.product
                              ? "Available in the product you are in"
                              : `Also offered to ${PRODUCT_LABELS[p]}`
                          }
                        >
                          {PRODUCT_LABELS[p]}
                        </span>
                      ))}
                    </div>
                  </td>

                  {/* When it was registered. The list arrives newest-first, so
                      this is what makes that order readable. */}
                  <td className="px-4 py-4 whitespace-nowrap">
                    <span className="block text-[12px] text-gray-700">
                      {createdDate(model.created_at)}
                    </span>
                    {model.created_at && (
                      <span className="block text-[10.5px] tabular-nums text-gray-400">
                        {createdTime(model.created_at)}
                      </span>
                    )}
                  </td>

                  {/* Status alone. The "key stored" chip said nothing a
                      reader acts on — a model that answers necessarily has a
                      working credential, and one that does not says so in the
                      status itself. */}
                  <td className="px-4 py-4">
                    <span className={`${CHIP} ${statusClass(model)}`}>
                      {model.status ?? "unknown"}
                    </span>
                  </td>

                  {/* ONE KEBAB, NOT A ROW OF BUTTONS — Agent Fabric's shape,
                      which is the point of a shared table. Three buttons per
                      row put nine controls on a nine-model screen and made
                      Delete as prominent as Edit.

                      TEST IS NOT HERE. It lives inside the edit dialog, beside
                      the fields it certifies, exactly as Agent Fabric has it.
                      In the row it was a button whose only visible effect was
                      to change the Status column — and while it wrote that
                      column, pressing it on a model that could not be reached
                      un-approved the model. */}
                  {hasActions && (
                    <td className="px-4 py-4">
                      <RowMenu
                        onEdit={onEdit ? () => onEdit(model) : undefined}
                        onRemove={adapter.can.remove ? () => remove(model) : undefined}
                        busy={busy === model.id}
                      />
                    </td>
                  )}
                </tr>
              ))}
          </tbody>
        </table>
      </div>

      <div className="text-center text-xs text-muted-foreground">
        Showing {rows.length} of {models.length} models
      </div>
    </div>
  );
}

/**
 * The row's actions, behind one kebab.
 *
 * **Renders nothing when there is nothing to offer.** A Creator may neither
 * edit nor delete, and a menu that opens onto an empty box is worse than no
 * menu — it reads as broken rather than as "not yours".
 *
 * Plain elements and one `useEffect`, for the reason the file header gives:
 * the two products' primitive sets do not resolve in each other, so a
 * `DropdownMenu` from either would make this shared in name only.
 */
function RowMenu({
  onEdit,
  onRemove,
  busy,
}: {
  onEdit?: () => void;
  onRemove?: () => void;
  busy: boolean;
}) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement | null>(null);

  // Close on an outside click or Escape. Without this the menu stays open
  // while you click the next row's kebab, and two menus sit open at once.
  useEffect(() => {
    if (!open) return;
    function onDown(e: MouseEvent) {
      if (box.current && !box.current.contains(e.target as Node)) setOpen(false);
    }
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") setOpen(false);
    }
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  if (!onEdit && !onRemove) return null;

  const item =
    "flex w-full items-center gap-2 px-3 py-2 text-left text-xs font-medium disabled:opacity-50";

  return (
    <div ref={box} className="relative flex justify-end">
      <button
        type="button"
        aria-label="Model actions"
        aria-haspopup="menu"
        aria-expanded={open}
        disabled={busy}
        onClick={() => setOpen((v) => !v)}
        className="rounded-md p-1.5 text-gray-500 hover:bg-gray-100 disabled:opacity-50"
      >
        {/* Three dots, drawn rather than imported: `lucide-react` resolves in
            both products but the icon sets they pin differ by version. */}
        <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
          <circle cx="8" cy="3" r="1.4" fill="currentColor" />
          <circle cx="8" cy="8" r="1.4" fill="currentColor" />
          <circle cx="8" cy="13" r="1.4" fill="currentColor" />
        </svg>
      </button>

      {open && (
        <div
          role="menu"
          className="absolute right-0 top-8 z-20 w-36 overflow-hidden rounded-lg border bg-white py-1 shadow-lg"
        >
          {onEdit && (
            <button
              type="button"
              role="menuitem"
              className={`${item} text-gray-700 hover:bg-gray-50`}
              onClick={() => {
                setOpen(false);
                onEdit();
              }}
            >
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none"
                   stroke="currentColor" strokeWidth="2" aria-hidden="true">
                <path d="M12 20h9" />
                <path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z" />
              </svg>
              Edit
            </button>
          )}
          {onRemove && (
            <button
              type="button"
              role="menuitem"
              disabled={busy}
              className={`${item} text-red-600 hover:bg-red-50`}
              onClick={() => {
                setOpen(false);
                onRemove();
              }}
            >
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none"
                   stroke="currentColor" strokeWidth="2" aria-hidden="true">
                <path d="M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6" />
              </svg>
              Delete
            </button>
          )}
        </div>
      )}
    </div>
  );
}

export default ModelTable;

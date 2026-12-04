import {
  ArrowRight,
  CheckCircle2,
  Layers3,
  Search,
  Store,
  UserRound,
  X,
} from "lucide-react";
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { Badge, Empty, ErrorNote, Loading, Toolbar } from "../../components/ui";
import { BrandMark } from "../../components/BrandMark";
import { api, useApi } from "../../lib/api";
import { ShelfHeader } from "./CatalogueHub";

type SortOrder = "recent" | "name";

interface MarketplaceProduct {
  id: string;
  key: string;
  name: string;
  description?: string | null;
  lake: string;
  live_version?: string | null;
  promoted_at?: string | null;
  trust?: {
    total_concepts?: number | null;
  };
  owner?: { name?: string | null; email?: string | null } | null;
  /** What the product actually reads, with the product's own binding winning
   *  over the lake's -- resolved server-side so this cannot disagree with the
   *  product's Sources tab. */
  sources?: Array<{ name: string; kind?: string | null }> | null;
}

interface ExchangeResponse {
  products: MarketplaceProduct[];
}

const formatDate = (value?: string | null) => {
  if (!value) return "Not published";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "Date unavailable";
  return new Intl.DateTimeFormat(undefined, {
    day: "numeric",
    month: "short",
    year: "numeric",
  }).format(date);
};

/** A production-first catalogue of context products shared across teams. */
export function Exchange() {
  const { data, error, loading } = useApi<ExchangeResponse>(
    () => api.catalogueExchange(),
    [],
  );
  const all = data?.products ?? [];

  const [query, setQuery] = useState("");
  const [sortOrder, setSortOrder] = useState<SortOrder>("recent");

  const products = useMemo(() => {
    const needle = query.trim().toLowerCase();
    const matches = all.filter((product) => {
      if (!needle) return true;

      return [
        product.name,
        product.lake,
        product.description,
        product.live_version,
      ].some((value) =>
        String(value ?? "")
          .toLowerCase()
          .includes(needle),
      );
    });

    return [...matches].sort((a, b) => {
      if (sortOrder === "name") return a.name.localeCompare(b.name);
      return (
        new Date(b.promoted_at ?? 0).getTime() -
        new Date(a.promoted_at ?? 0).getTime()
      );
    });
  }, [all, query, sortOrder]);

  const hasActiveFilters = query.trim().length > 0;
  const clearFilters = () => setQuery("");

  return (
    <div className="space-y-5 animate-fade-up">
      <ShelfHeader
        icon={<Store size={15} />}
        eyebrow="Internal Exchange"
        title="Marketplace"
        sub="Discover governed context products ready for reuse across teams."
      />

      <section
        className="panel overflow-hidden"
        aria-label="Marketplace catalogue"
      >
        <Toolbar
          className="bg-paper !px-5 !py-3"
          left={
            <div className="hx-market-search relative">
              <Search
                size={15}
                className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ink-400"
              />
              <label htmlFor="marketplace-search" className="sr-only">
                Search marketplace products
              </label>
              <input
                id="marketplace-search"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="Search products or lakes"
                className="field-input h-9 w-full pl-9 pr-9 text-[12.5px]"
              />
              {query && (
                <button
                  type="button"
                  onClick={() => setQuery("")}
                  aria-label="Clear search"
                  className="absolute right-2 top-1/2 flex h-6 w-6 -translate-y-1/2 items-center justify-center text-ink-400 transition-colors hover:text-ink-800"
                >
                  <X size={14} />
                </button>
              )}
            </div>
          }
          right={
            <div className="flex items-center gap-2.5">
              <label
                htmlFor="marketplace-sort"
                className="whitespace-nowrap text-[12px] font-medium text-ink-500"
              >
                Sort by
              </label>
              <select
                id="marketplace-sort"
                value={sortOrder}
                onChange={(event) =>
                  setSortOrder(event.target.value as SortOrder)
                }
                className="field-input h-9 min-w-[190px] px-3 text-[12.5px]"
              >
                <option value="recent">Recently published</option>
                <option value="name">Product name</option>
              </select>
            </div>
          }
        />

        {loading && <Loading rows={4} className="p-5" />}
        {error && (
          <div className="p-5">
            <ErrorNote error={error} />
          </div>
        )}

        {data && all.length === 0 && (
          <Empty
            icon={<Store size={19} />}
            title="No products are published yet."
            detail="Products appear in Marketplace only after a version is promoted to production."
          />
        )}

        {data && all.length > 0 && products.length === 0 && (
          <Empty
            icon={<Search size={19} />}
            title="No published products match your search."
            detail="Try another product or lake name."
            action={
              hasActiveFilters ? (
                <button
                  type="button"
                  onClick={clearFilters}
                  className="btn btn-light"
                >
                  Reset filters
                </button>
              ) : undefined
            }
          />
        )}

        {products.length > 0 && (
          <div className="p-5">
            <div className="mb-4 flex items-center justify-between gap-3 text-[12px] text-ink-500">
              <span>
                Showing{" "}
                <strong className="font-semibold text-ink-700">
                  {products.length}
                </strong>{" "}
                published {products.length === 1 ? "product" : "products"}
              </span>
              {hasActiveFilters && (
                <button
                  type="button"
                  onClick={clearFilters}
                  className="font-semibold text-brand-600 hover:underline"
                >
                  Reset filters
                </button>
              )}
            </div>

            <div className="hx-market-grid stagger">
              {products.map((product) => {
                const sources = product.sources ?? [];

                return (
                  <article key={product.id} className="hx-market-card">
                    <div className="hx-market-body">
                      <div className="flex items-start justify-between gap-4">
                        <p className="hx-market-lake">
                          <Layers3 size={13} aria-hidden />
                          <span>Lake</span>
                          <strong>{product.lake || "Unassigned"}</strong>
                        </p>
                        <Badge
                          tone="ok"
                          icon={<CheckCircle2 size={11} />}
                          className="shrink-0"
                        >
                          Published
                        </Badge>
                      </div>

                      <div className="hx-market-product">
                        <p className="hx-market-product-label">Product</p>
                        <Link
                          to={`/products/${product.id}`}
                          className="hx-market-title"
                        >
                          {product.name}
                        </Link>
                        <p className="hx-market-description">
                          {product.description?.trim() ||
                            "No product summary has been provided."}
                        </p>
                      </div>

                      <dl className="hx-market-meta">
                        <div>
                          <dt>Version</dt>
                          <dd>{product.live_version || "Not available"}</dd>
                        </div>
                        <div>
                          <dt>Published</dt>
                          <dd>{formatDate(product.promoted_at)}</dd>
                        </div>
                        {/* THE OWNER, NOT A CERTIFICATION SCORE.
                            "0 of 114 concepts certified" was on every card,
                            because certification is a workflow almost nothing
                            has been through -- a number that is zero for
                            everybody ranks nothing and reads as a fault in the
                            product being browsed.

                            Access here is a decision the OWNER makes about a
                            named consumer, so the fact a browsing team needs
                            is who to ask. */}
                        <div className="hx-market-governance">
                          <dt>
                            <UserRound size={12} /> Owner
                          </dt>
                          <dd title={product.owner?.email || undefined}>
                            {product.owner?.name ||
                              product.owner?.email ||
                              "Unassigned"}
                          </dd>
                        </div>
                      </dl>

                      {/* WHAT IT IS BUILT ON. Shown only when there is
                          something to show: an empty row of pills is a
                          heading with a hole under it. */}
                      {sources.length > 0 && (
                        <div className="hx-market-sources">
                          {sources.map((src, i) => (
                            <span
                              key={`${src.kind}-${src.name}-${i}`}
                              className="hx-market-source"
                              title={`${src.name} · ${src.kind}`}
                            >
                              <BrandMark kind={src.kind} size={18} label="" />
                              <span>{src.name}</span>
                            </span>
                          ))}
                        </div>
                      )}

                      <div className="hx-market-footer">
                        <span className="hx-market-key" title={product.key}>
                          {product.key}
                        </span>
                        <Link
                          to={`/products/${product.id}`}
                          className="btn btn-primary inline-flex shrink-0 items-center gap-1.5 !px-3.5 !py-2 !text-[12px]"
                        >
                          View product <ArrowRight size={13} />
                        </Link>
                      </div>
                    </div>
                  </article>
                );
              })}
            </div>
          </div>
        )}
      </section>
    </div>
  );
}

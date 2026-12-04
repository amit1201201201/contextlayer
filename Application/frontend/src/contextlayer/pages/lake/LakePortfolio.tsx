import { useEffect, useMemo, useState } from 'react'
import { createPortal } from 'react-dom'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import {
  ArrowRight,
  Boxes,
  Database,
  LayoutGrid,
  Layers,
  Loader2,
  Plus,
  Rows3,
  Share2,
  Trash2,
  TriangleAlert,
  X,
} from 'lucide-react'
import { BrandMark, ObjectMark } from '../../components/BrandMark'
import { DeleteLakeDialog, useMayDeleteLake } from '../../components/DeleteLakeDialog'
import { Toast } from '../../components/Toast'
import { api, useApi, type HelixError } from '../../lib/api'
import {
  CREATED_WINDOWS, withinCreated, type CreatedWindow,
} from '../../../shared/created'
import { Badge, Empty, ErrorNote, Loading, Segmented, cx } from '../../components/ui'
import {
  CellFigure,
  FilterBar,
  MetricStrip,
  MiniTable,
  PageHero,
  RankMark,
  SectionHead,
  SelectFilter,
  StatTile,
  Ramp,
  BlockRow,
  Block,
  type MiniColumn,
} from '../../components/patterns'

/**
 * The Lake Portfolio — where a Creator lands.
 *
 * A Context Lake is a **project container, not an environment**. It holds
 * sources and curated concepts, it is always current, and it does not compile:
 * the *products* built inside it are what compile, version and promote.
 *
 * The screen is built as **five featured cards over a table**, not as a wall of
 * identical cards. Eleven equally-weighted cards is a list pretending to be a
 * dashboard — it makes the reader scan every one to find the one they want. A
 * ranked few with their shape drawn, and the rest in a sortable table, matches
 * how the estate is actually used: two or three lakes are live work and the
 * remainder are inventory.
 */

type SortKey = 'weight' | 'name' | 'concepts' | 'edges' | 'products' | 'open' | 'created'
type StatusKey = 'all' | 'active' | 'other'

/** Ranking weight. Meaning first, then structure, then what has been built. */
function weightOf(l: any) {
  return (l.concepts ?? 0) * 3 + (l.edges ?? 0) * 2 + (l.products ?? 0) * 25
}

export function LakePortfolio() {
  const { data, error, loading, reload } = useApi<any>(() => api.lakes(), [])
  const { data: prods } = useApi<any>(() => api.products(), [])
  const [creating, setCreating] = useState(false)
  const navigate = useNavigate()
  const location = useLocation()
  // Deletion plan D4. A lake deleted from its own page lands here with the message riding the navigation.
  const mayDelete = useMayDeleteLake()
  const [deleting, setDeleting] = useState<any>(null)
  const [toast, setToast] = useState<string | null>(() => (location.state as { toast?: string } | null)?.toast ?? null)

  const [q, setQ] = useState('')
  const [status, setStatus] = useState<StatusKey>('all')
  /* NEWEST FIRST BY DEFAULT. 'Most developed' is a good ranking and a bad
     landing state: a lake somebody created a minute ago has the least in
     it, so the sort that ranked by depth buried the one row they came
     back to look at. Every other sort is still one click away. */
  const [sort, setSort] = useState<SortKey>('created')
  const [view, setView] = useState<'featured' | 'table'>('table')
  const [onlyOpen, setOnlyOpen] = useState(false)
  const [onlyEmpty, setOnlyEmpty] = useState(false)
  const [created, setCreated] = useState<CreatedWindow>('any')
  // Empty key on purpose: until a header is clicked the table stays in the
  // order the toolbar's sort produced, so the two controls do not disagree.
  const [tableSort, setTableSort] = useState<{ key: string; dir: 'asc' | 'desc' }>({
    key: '',
    dir: 'desc',
  })

  const lakes: any[] = data?.lakes ?? []
  const products: any[] = prods?.products ?? []

  const productsByLake = useMemo(() => {
    const m = new Map<string, any[]>()
    for (const p of products) {
      const arr = m.get(p.lake_id) ?? []
      arr.push(p)
      m.set(p.lake_id, arr)
    }
    return m
  }, [products])

  const filtered = useMemo(() => {
    const needle = q.trim().toLowerCase()
    let out = lakes.filter((l) => {
      if (status === 'active' && l.status !== 'active') return false
      if (status === 'other' && l.status === 'active') return false
      if (onlyOpen && (l.open_items ?? 0) === 0) return false
      if (onlyEmpty && (l.concepts ?? 0) > 0) return false
      if (!needle) return true
      return (
        l.name?.toLowerCase().includes(needle) ||
        l.key?.toLowerCase().includes(needle) ||
        l.description?.toLowerCase().includes(needle) ||
        l.scope_path?.toLowerCase().includes(needle)
      )
    })
    out = out.filter((l: any) => withinCreated(l.created_at, created))
    const by: Record<SortKey, (a: any, b: any) => number> = {
      weight: (a, b) => weightOf(b) - weightOf(a),
      name: (a, b) => String(a.name).localeCompare(String(b.name)),
      concepts: (a, b) => (b.concepts ?? 0) - (a.concepts ?? 0),
      edges: (a, b) => (b.edges ?? 0) - (a.edges ?? 0),
      products: (a, b) => (b.products ?? 0) - (a.products ?? 0),
      open: (a, b) => (b.open_items ?? 0) - (a.open_items ?? 0),
      created: (a, b) => String(b.created_at ?? '').localeCompare(String(a.created_at ?? '')),
    }
    out = [...out].sort(by[sort])
    return out
  }, [lakes, q, status, sort, onlyOpen, onlyEmpty, created])

  const featured = view === 'featured' ? filtered.slice(0, 4) : []
  const rest = view === 'featured' ? filtered.slice(4) : filtered

  const totals = useMemo(
    () =>
      lakes.reduce(
        (acc, l) => ({
          concepts: acc.concepts + (l.concepts ?? 0),
          edges: acc.edges + (l.edges ?? 0),
          products: acc.products + (l.products ?? 0),
          open: acc.open + (l.open_items ?? 0),
          empty: acc.empty + ((l.concepts ?? 0) === 0 ? 1 : 0),
          openLakes: acc.openLakes + ((l.open_items ?? 0) > 0 ? 1 : 0),
        }),
        { concepts: 0, edges: 0, products: 0, open: 0, empty: 0, openLakes: 0 },
      ),
    [lakes],
  )

  const columns: MiniColumn<any>[] = [
    {
      key: 'name',
      header: 'Lake',
      width: '32%',
      sortValue: (l) => l.name,
      cell: (l) => (
        <div className="flex min-w-0 items-center gap-2.5">
          <ObjectMark kind="lake" size={22} label="" />
          <div className="min-w-0">
            <div className="truncate font-semibold text-ink-900">{l.name}</div>
          </div>
        </div>
      ),
    },
    {
      key: 'status',
      header: 'Status',
      width: '10%',
      sortValue: (l) => l.status ?? '',
      cell: (l) => <Badge tone={l.status === 'active' ? 'ok' : 'muted'}>{l.status}</Badge>,
    },
    {
      key: 'concepts',
      header: 'Concepts',
      align: 'right',
      width: '10%',
      sortValue: (l) => l.concepts ?? 0,
      cell: (l) => <span className="figure font-semibold">{(l.concepts ?? 0).toLocaleString()}</span>,
    },
    {
      key: 'edges',
      header: 'Edges',
      align: 'right',
      width: '9%',
      sortValue: (l) => l.edges ?? 0,
      cell: (l) => <span className="figure">{(l.edges ?? 0).toLocaleString()}</span>,
    },
    {
      key: 'created',
      header: 'Created',
      width: '12%',
      sortValue: (l) => l.created_at ?? '',
      cell: (l) =>
        l.created_at ? (
          <span title={new Date(l.created_at).toLocaleString('en-IN')}>
            {new Date(l.created_at).toLocaleDateString('en-IN', {
              day: 'numeric',
              month: 'short',
              year: 'numeric',
            })}
          </span>
        ) : (
          <span className="text-ink-300">—</span>
        ),
    },
    {
      key: 'products',
      header: 'Products',
      align: 'right',
      width: '9%',
      sortValue: (l) => l.products ?? 0,
      cell: (l) => <span className="figure">{l.products ?? 0}</span>,
    },
    {
      key: 'connections',
      header: 'Active connections',
      width: '22%',
      /* SORTED BY HOW MANY, not by the first name. A column of logos sorts
         usefully by count — "which lakes read the most" — whereas alphabetical
         on whichever source happened to sort first is a ranking of nothing. */
      sortValue: (l) => (l.connections ?? []).length,
      cell: (l) => {
        const conns: any[] = l.connections ?? []
        if (conns.length === 0) return <span className="text-ink-300">—</span>
        /* TWO, THEN A COUNT. Some lakes bind a dozen sources and the row would
           wrap into a paragraph of logos. Two names is enough to recognise what
           a lake reads; the rest are a number, and the full list is one click
           away inside the lake. */
        const shown = conns.slice(0, 2)
        const extra = conns.length - shown.length
        return (
          <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
            {shown.map((c, i) => (
              <span key={`${c.name}-${i}`} className="flex min-w-0 items-center gap-1.5">
                <BrandMark kind={c.kind} size={15} label="" />
                <span className="truncate text-[12px] text-ink-700">{c.name}</span>
              </span>
            ))}
            {extra > 0 && <span className="text-[11.5px] text-ink-400">+{extra}</span>}
          </div>
        )
      },
    },
    {
      key: 'go',
      header: '',
      align: 'right',
      width: '5%',
      cell: (l: any) => (
        <span className="flex items-center justify-end gap-2">
          {mayDelete(l.owner_user_id) && (
            <button
              type="button"
              title="Delete lake"
              aria-label={`Delete ${l.name}`}
              onClick={(e) => {
                e.stopPropagation()   // the row itself opens the lake
                setDeleting(l)
              }}
              className="btn btn-light !px-1.5 !py-1 hover:!border-danger hover:!text-danger"
            >
              <Trash2 size={13} />
            </button>
          )}
          <ArrowRight size={15} className="text-ink-300" />
        </span>
      ),
    },
  ]

  /* The four most recently created lakes, for the block row. `created_at` is
     the only time field the API returns — there is no `updated_at` and no
     owner, so neither is shown. Inventing an "Updated 2 days ago" column that
     is really a creation date is exactly the kind of number that destroys
     trust in every other number on the page. */
  const recent = useMemo(
    () =>
      [...lakes]
        .sort((a, b) => String(b.created_at ?? '').localeCompare(String(a.created_at ?? '')))
        .slice(0, 4),
    [lakes],
  )

  /** Active connections in reach — counted by the server, not inferred here. */
  const dataSourcesActive: number = data?.data_sources_active ?? 0

  /**
   * Products by how they are COMPILED.
   *
   * Reads `compilation_method`, which the server has already resolved — a
   * stored NULL means the default (`okf_files`), not "no method". Counting the
   * raw column here would report 1 OKF product where the truth is all of them,
   * because 37 of 38 rows store NULL.
   */
  const byMethod = useMemo(() => {
    let okf = 0
    let neo4j = 0
    for (const p of products) {
      if (p.compilation_method === 'neo4j_graphrag') neo4j += 1
      else if (p.compilation_method === 'okf_files') okf += 1
    }
    return { okf, neo4j }
  }, [products])

  const rampItems = useMemo(
    () => lakes.map((l) => ({ id: l.id, label: l.name, value: l.concepts ?? 0 })),
    [lakes],
  )
  const top3 = useMemo(() => {
    const ranked = [...lakes].sort((a, b) => (b.concepts ?? 0) - (a.concepts ?? 0))
    const t = ranked.slice(0, 3).reduce((a, l) => a + (l.concepts ?? 0), 0)
    return totals.concepts ? Math.round((t / totals.concepts) * 100) : 0
  }, [lakes, totals.concepts])

  return (
    <div className="animate-fade-up">
      <PageHero
        eyebrow="Lakes"
        title="Context Lakes"
        sub="Create and manage the domains that organize your context."
        actions={
          <button className="btn btn-brand" onClick={() => setCreating(true)}>
            <Plus size={14} /> New lake
          </button>
        }
      />

      {loading && <Loading rows={3} />}
      {error && <ErrorNote error={error} />}

      {lakes.length > 0 && (
        <>
          {/* The summary band sits on the same wash as the title, exactly as it
              does on a pwc.in section — one ground, not a card floating on it. */}
          <div className="hx-summary-band">
            <MetricStrip cols={5}>
              <StatTile
                label="Context lakes"
                value={lakes.length}
                tone="brand"
              />
              <StatTile
                label="Context products"
                value={totals.products}
                tone="muted"
              />
              <StatTile
                label="Data sources active"
                value={dataSourcesActive}
                tone="muted"
              />
              <StatTile
                label="OKF built products"
                value={byMethod.okf}
                tone="muted"
              />
              <StatTile
                label="Neo4j built products"
                value={byMethod.neo4j}
                tone="muted"
              />
            </MetricStrip>

            <Ramp
              items={rampItems}
              emptyCount={totals.empty}
              emptyLabel={`of ${lakes.length} lakes hold no concepts yet`}
              unit="concepts"
              lede="Concept Distribution"
              onPick={(id) => {
                const l = lakes.find((x) => x.id === id)
                if (l) setQ(l.name)
              }}
              onPickEmpty={() => {
                setQ('')
                setOnlyEmpty(true)
              }}
            />
          </div>

          {/* THE BRAND BAND AND THE 01–02–03 STEP CARDS WERE HERE.
              Removed by product decision. The band restated the open-decision
              count the KPI strip already carries at the top of this page, and
              the three steps are a first-run explainer on a screen somebody
              reaches every working day. Nothing is stranded: the queue is
              still one click away in the rail under My work, and the
              open-items filter above still narrows this page to it. */}

          {recent.length > 0 && (
            <>
              <SectionHead title="Recently created" right={<span>Newest first</span>} />
              <BlockRow>
                {recent.map((l) => (
                  <Block
                    key={l.id}
                    name={l.name}
                    note={l.description}
                    // THE COUNT, not the list. `l.products` is the server's
                    // own count for the lake — the same number the All lakes
                    // table prints — rather than the length of a client-side
                    // filter over a separately fetched products array, which
                    // would disagree with it the moment either is paged.
                    // Newest first, capped at three inside the card. The
                    // COUNT is the server's own — the same number the All
                    // lakes table prints — rather than the length of this
                    // client-side filter, which would disagree the moment
                    // either side is paged.
                    items={products
                      .filter((p) => p.lake_id === l.id)
                      .slice(0, 3)
                      .map((p) => ({ id: p.id, name: p.name }))}
                    count={l.products ?? 0}
                    createdAt={l.created_at}
                    owner={{
                      mine: l.mine,
                      email: l.owner_email,
                      name: l.owner_name,
                      role: l.owner_role,
                    }}
                    onClick={() => navigate(`/lakes/${l.id}`)}
                  />
                ))}
              </BlockRow>
            </>
          )}

          <SectionHead
            title="All lakes"
            right={<span>{filtered.length} of {lakes.length} shown</span>}
          />

          <FilterBar
            search={q}
            onSearch={setQ}
            placeholder="Filter by name or key"
            right={
              <>
                <SelectFilter
                  label="Status"
                  value={status}
                  onChange={setStatus}
                  options={[
                    { value: 'all', label: 'All' },
                    { value: 'active', label: 'Active' },
                    { value: 'other', label: 'Everything else' },
                  ]}
                />
                <SelectFilter
                  label="Created"
                  value={created}
                  onChange={(v: string) => setCreated(v as CreatedWindow)}
                  options={CREATED_WINDOWS.map((w) => ({ value: w.value, label: w.label }))}
                />
                <SelectFilter
                  label="Sort"
                  value={sort}
                  onChange={setSort}
                  options={[
                    { value: 'weight', label: 'Most developed' },
                    { value: 'name', label: 'Name (A–Z)' },
                    { value: 'concepts', label: 'Concepts' },
                    { value: 'edges', label: 'Edges' },
                    { value: 'products', label: 'Products' },
                    { value: 'open', label: 'Open items' },
                    { value: 'created', label: 'Newest' },
                  ]}
                />
                <Segmented
                  size="sm"
                  ariaLabel="View"
                  value={view}
                  onChange={setView}
                  options={[
                    { value: 'table', label: <Rows3 size={13} />, title: 'Table' },
                    { value: 'featured', label: <LayoutGrid size={13} />, title: 'Cards' },
                  ]}
                />
              </>
            }
          />

          {(onlyOpen || onlyEmpty) && (
            /* Two of this page's filters are reachable only from the summary
               band. Without a visible record of them a reader can land in a
               filtered list with nothing in the toolbar to explain it. */
            <div className="flex flex-wrap items-center gap-2 pt-3">
              <span className="text-[12px] text-ink-500">Filtered by</span>
              {onlyOpen && (
                <button
                  className="chip chip-brand"
                  onClick={() => setOnlyOpen(false)}
                  aria-label="Remove filter: has open items"
                >
                  Has open items <X size={11} />
                </button>
              )}
              {onlyEmpty && (
                <button
                  className="chip chip-brand"
                  onClick={() => setOnlyEmpty(false)}
                  aria-label="Remove filter: no concepts yet"
                >
                  No concepts yet <X size={11} />
                </button>
              )}
              <button
                className="btn btn-link !text-[12px]"
                onClick={() => {
                  setOnlyOpen(false)
                  setOnlyEmpty(false)
                  setQ('')
                  setStatus('all')
                }}
              >
                Clear all
              </button>
            </div>
          )}

          {filtered.length === 0 && (
            <div className="surface-card mt-4">
              <Empty
                title="No lakes match these filters"
                detail="Widen the status filter or clear the search term to see the rest of the estate."
                action={
                  <button
                    className="btn btn-light"
                    onClick={() => {
                      setQ('')
                      setStatus('all')
                      setOnlyOpen(false)
                      setOnlyEmpty(false)
                    }}
                  >
                    Reset filters
                  </button>
                }
              />
            </div>
          )}

          {view === 'featured' && featured.length > 0 && (
            <div className="stagger mt-4 grid gap-4 lg:grid-cols-2">
              {filtered.map((l) => (
                <LakeCard
                  key={l.id}
                  lake={l}
                  rank={0}
                  products={productsByLake.get(l.id) ?? []}
                  onDelete={mayDelete(l.owner_user_id) ? () => setDeleting(l) : undefined}
                />
              ))}
            </div>
          )}

          {view === 'table' && filtered.length > 0 && (
            <div className="surface-card mt-4 overflow-hidden">
              <MiniTable
                rows={filtered}
                columns={columns}
                rowKey={(l) => l.id}
                sort={tableSort}
                onSortChange={setTableSort}
                onRowClick={(l) => navigate(`/lakes/${l.id}`)}
              />
            </div>
          )}

          <div className="flex flex-wrap items-center justify-between gap-3 py-4 text-[12px] text-ink-500">
            <span>
              Showing {filtered.length} of {lakes.length} lakes
            </span>
          </div>
        </>
      )}

      {data && lakes.length === 0 && (
        <div className="surface-card mt-4 p-6">
          <Empty
            title="This workspace has no lakes yet"
            action={
              <div className="flex gap-2">
                <Link to="/catalogue/connections/new" className="btn btn-light">
                  Connect a source
                </Link>
                <button className="btn btn-brand" onClick={() => setCreating(true)}>
                  <Plus size={14} /> New lake
                </button>
              </div>
            }
          />
        </div>
      )}

      {deleting && (
        <DeleteLakeDialog
          lakeId={deleting.id}
          lakeName={deleting.name}
          onClose={() => setDeleting(null)}
          onDone={(message) => {
            setDeleting(null)
            setToast(message)
            reload()
          }}
        />
      )}
      {toast && <Toast message={toast} onDone={() => setToast(null)} />}

      {creating && (
        <NewLakeDialog
          onClose={() => setCreating(false)}
          onCreated={(id) => {
            setCreating(false)
            // Straight into the lake that was just named. `reload()` still runs
            // for the case where the server did not return an id, so the list
            // behind is never stale either way.
            // The confirmation rides ALONG THE NAVIGATION rather than being
            // shown here, because this screen unmounts immediately. The cockpit
            // reads it once on mount; see LakeCockpit.
            if (id) navigate(`/lakes/${id}`, { state: { toast: 'Lake created' } })
            else reload()
          }}
        />
      )}
    </div>
  )
}

/** The estate as a CSV — the same rows the table is showing, nothing more. */
/* ------------------------------------------------------------------ card -- */

function LakeCard({ lake: l, rank, products, onDelete }: {
  lake: any; rank: number; products: any[]; onDelete?: () => void
}) {
  const empty = (l.concepts ?? 0) === 0
  return (
    <Link
      to={`/lakes/${l.id}`}
      className="surface-card surface-card-hover surface-card-brand group flex h-full flex-col overflow-hidden"
    >
      <div className="flex items-start justify-between gap-4 px-5 pb-4 pt-5">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <RankMark n={rank} />
            <ObjectMark kind="lake" size={24} label="" />
            <h3 className="truncate font-serif text-[19px] leading-tight text-ink-900">{l.name}</h3>
            <Badge tone={l.status === 'active' ? 'ok' : 'muted'}>{l.status}</Badge>
          </div>
          {l.description && (
            <p className="mt-2 line-clamp-2 text-[12.5px] leading-relaxed text-ink-500">
              {l.description}
            </p>
          )}
        </div>
        <span className="flex shrink-0 items-start gap-2">
          {onDelete && (
            <button
              type="button"
              title="Delete lake"
              aria-label={`Delete ${l.name}`}
              onClick={(e) => {
                e.preventDefault()    // the card is a link to the lake
                e.stopPropagation()
                onDelete()
              }}
              className="btn btn-light !px-1.5 !py-1 hover:!border-danger hover:!text-danger"
            >
              <Trash2 size={13} />
            </button>
          )}
          <ArrowRight
            size={17}
            className="mt-1 shrink-0 text-ink-300 transition-transform duration-200 ease-swift group-hover:translate-x-1 group-hover:text-link"
          />
        </span>
      </div>

      {/* The lake's shape, as one line. Concepts against edges says more about
          what state a lake is in than either number does alone. `mt-auto`
          pins everything below to the foot of the card, so two cards in a row
          align on their figures rather than on whether one had a description. */}
      <div className="mt-auto" />

      {/* The hierarchy, made visible: a lake holds products. */}
      {products.length > 0 ? (
        <div className="grad-steel-r border-t border-ink-900/[0.05] px-5 py-2.5">
          <div className="text-[10px] font-semibold uppercase tracking-[0.1em] text-ink-400">
            Context products
          </div>
          <div className="mt-1.5 flex flex-wrap gap-1.5">
            {products.map((p) => (
              <span key={p.id} className="chip chip-light">
                {p.name}
                <span className="ml-1 text-ink-300">{p.lifecycle ?? 'draft'}</span>
              </span>
            ))}
          </div>
        </div>
      ) : (
        <div
          className={cx(
            'border-t border-ink-900/[0.05] px-5 py-2.5 text-[11.5px]',
            empty ? 'bg-warn/[0.05] text-warn' : 'bg-paper-50 text-ink-400',
          )}
        >
          {empty ? 'No meaning curated yet — open the lake and compose.' : 'No product built here yet.'}
        </div>
      )}
    </Link>
  )
}

/* ---------------------------------------------------------------- dialog -- */

/**
 * Creating a lake is a confirmation-shaped act — one name, one description — so
 * it is the rare case where a dialog is correct rather than a route. Anything
 * needing its own tabs was always a page.
 */
function NewLakeDialog({
  onClose,
  onCreated,
}: {
  onClose: () => void
  onCreated: (id?: string) => void
}) {
  /**
   * A right-side drawer, not a centred modal.
   *
   * The modal it replaced opened over the middle of the list with a lattice
   * cover band across its header — the same decorative treatment the page
   * headers just lost. A drawer keeps the estate visible behind it, which is
   * what you want when the first thing you do after creating a lake is find it
   * in the list.
   *
   * WHAT IS AND IS NOT ON THIS FORM. `POST /lakes` takes key, name,
   * description and scope_path. It does NOT take an owner — the mock showed an
   * Owner select and it is deliberately absent here, because a field that
   * silently discards what you typed is worse than no field.
   */
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<HelixError | null>(null)

  async function submit() {
    setBusy(true)
    setError(null)
    try {
      // The server derives `key` and `scope_path` itself — a create with just a
      // name comes back carrying both — so neither is asked for or sent.
      const created: any = await api.createLake({ name, description } as any)
      onCreated(created?.id)
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(false)
    }
  }

  const valid = name.trim().length > 0

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.key === 'Escape') onClose()
    }
    document.addEventListener('keydown', onKey)
    const prev = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      document.removeEventListener('keydown', onKey)
      document.body.style.overflow = prev
    }
  }, [onClose])

  /* PORTALLED ON PURPOSE.
   * The page root carries `animate-fade-up`, and an ancestor with a transform
   * becomes the containing block for `position: fixed` descendants. Rendered
   * in place, this drawer resolved against the page instead of the viewport:
   * 2468px tall, starting below the topbar, with a scrim over the entire
   * document rather than the screen. Mounting on <body> is what makes `fixed`
   * mean fixed. */
  return createPortal(
    <div className="fixed inset-0 z-[80]">
      <div className="scrim" onClick={onClose} aria-hidden="true" />
      <aside
        role="dialog"
        aria-modal="true"
        aria-labelledby="new-lake-title"
        className="animate-slide-in-right absolute inset-y-0 right-0 flex w-[min(28rem,100vw)] flex-col border-l border-ink-900/[0.14] bg-paper shadow-dialog"
      >
        <header className="flex shrink-0 items-start gap-4 border-b border-ink-900/[0.08] px-5 py-4">
          <div className="min-w-0">
            <h2 id="new-lake-title" className="heading-intro">
              New lake
            </h2>
            <p className="mt-1 text-[12px] text-ink-500">A lake is created empty. Connect a source next.</p>
          </div>
          <button onClick={onClose} className="btn btn-ghost ml-auto !p-1.5" aria-label="Close">
            <X size={17} />
          </button>
        </header>

        <div className="flex min-h-0 flex-1 flex-col gap-[18px] overflow-y-auto px-5 py-5">
          {error && <ErrorNote error={error} />}

          <label className="flex flex-col gap-1.5">
            <span className="field-label">Name</span>
            <input
              className="field-input"
              value={name}
              autoFocus
              onChange={(e) => setName(e.target.value)}
              placeholder="e.g. Indirect Tax"
            />
          </label>

          <label className="flex flex-col gap-1.5">
            <span className="field-label">
              Description <span className="font-normal text-ink-400">(optional)</span>
            </span>
            <textarea
              className="field-input !h-auto min-h-[4.5rem] resize-y !py-2 leading-relaxed"
              value={description}
              rows={3}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="What this lake is for, and who owns the decisions in it."
            />
          </label>
        </div>

        <footer className="flex shrink-0 justify-end gap-2 border-t border-ink-900/[0.08] bg-paper-50 px-5 py-3.5">
          <button className="btn btn-light" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <button className="btn btn-brand" onClick={submit} disabled={busy || !valid}>
            {busy ? <Loader2 size={14} className="hx-round animate-spin" /> : <Plus size={14} />}
            Create lake
          </button>
        </footer>
      </aside>
    </div>,
    document.body,
  )
}

import { Fragment, useMemo, useState } from 'react'
import { NavLink, Outlet, useLocation, useNavigate, useParams } from 'react-router-dom'
import {
  Boxes,
  Database,
  Gauge,
  Gavel,
  Library,
  Map,
  Settings,
  ShieldCheck,
  Share2,
  Sparkles,
  Trash2,
} from 'lucide-react'
import { api, useApi } from '../../lib/api'
import { cx, ErrorNote, Loading } from '../../components/ui'
import { Toast } from '../../components/Toast'
import { DeleteLakeDialog, useMayDeleteLake } from '../../components/DeleteLakeDialog'

/**
 * The Lake Cockpit — the single most important structural decision in the
 * product, and an inversion of how most tools work.
 *
 * In most tools you pick a *function* first — open the graph viewer, then hunt
 * for your project. Here you open the **object** — your HR Operations lake —
 * and the functions appear as tabs on it: compose, graph, curate, keep fresh,
 * release, test.
 *
 * A lake's truth stops being smeared across six pages that never quite agree,
 * and lives in one place.
 */

/**
 * **Products sits second, immediately after Overview.** The lake is a
 * container and a shared meaning layer; the products inside it are what get
 * built, versioned and served. Burying that tab at the end — or, as it was,
 * omitting it from this array while the route existed — made the whole product
 * level unreachable and left the lake looking like the terminal object. It is
 * not: it is the parent.
 *
 * `Release` is deliberately absent here. A lake has no environments and never
 * ships; releasing belongs to a product and lives in the product cockpit.
 */
/**
 * The tab order IS the build sequence — the same one the product cockpit uses,
 * so a creator who learns the rhythm once knows it at both scopes.
 *
 *   READ      Data Fabric   what physical data this lake reads
 *   BUILD     Compose       build the shared meaning, and pick the models
 *   ALIGN     Ontology      the published vocabulary it adopts
 *   CURATE    Atlas         every concept — table, glossary, conflicts, graph
 *   CONSTRAIN Rules         what must hold over them
 *   PROVE     Govern        certification, scorecards, freshness
 *   SERVE     Products      what is carved out of it and shipped
 *
 * Products sits LATE here and second in the product cockpit, and the asymmetry
 * is the point: from a lake, a product is an output; from a product, the lake
 * is context you already have.
 */
/**
 * WHICH LAKE TABS ARE OFFERED. Hidden, not removed.
 *
 * Work happens at PRODUCT level here, not lake level, so the lake keeps the
 * two tabs that are genuinely about the lake — what it is, and what is built
 * on it — and withholds the rest. Every hidden tab's ROUTE still exists in
 * `App.tsx` and every screen behind it is untouched: a bookmarked
 * `/lakes/:id/atlas` still opens, and moving a name back into this list brings
 * its tab back with it. Only the strip stops advertising them.
 */
/* OVERVIEW IS HIDDEN, NOT DELETED. Its route now redirects to Products
   (see App.tsx), so `/lakes/:id` lands on the thing people come here to do.
   `TabOverview` and its component are untouched — putting `''` back in this
   set brings the tab back exactly as it was. */
const VISIBLE_LAKE_TABS = new Set(['products'])

const ALL_TABS = [
  { to: '', label: 'Overview', icon: Gauge, end: true, phase: 'start' },
  // Second, not eleventh. A lake exists so that products can be built on
  // it, and building one is the first thing most people come here to do —
  // it was sitting behind eight other tabs.
  { to: 'products', label: 'Products', icon: Boxes, phase: 'build' },

  // ---- what it reads ----------------------------------------------------
  // The physical layer, in one place. It absorbed the former standalone
  // Lineage tab and the source picker that used to sit on Overview: a canvas
  // of tables with no route to their schema, and a schema picker filed next to
  // certification counts, were two halves of one screen.
  { to: 'fabric', label: 'Data Fabric', icon: Database, phase: 'input' },

  // ---- building the shared meaning --------------------------------------
  { to: 'compose', label: 'Compose', icon: Sparkles, phase: 'build' },
  // Adopting a published vocabulary is what a new lake does first — an empty
  // graph viewer is the screen this tab exists to avoid.
  { to: 'ontology', label: 'Ontology', icon: Library, phase: 'build' },

  // ---- curating it ------------------------------------------------------
  // Graph is a face on the Atlas rather than a tab: it draws the same concepts
  // the Atlas table lists.
  { to: 'atlas', label: 'Atlas', icon: Map, phase: 'curate' },
  // After Atlas: a rule has to BE a concept before it can be made executable,
  // so authoring comes first in the tab order too.
  { to: 'rules', label: 'Rules', icon: Gavel, phase: 'curate' },

  // ---- proving it, then what gets served from it ------------------------
  // Certification, scorecards, bulk, time-travel AND freshness share a tab
  // because they share a user: whoever owns whether this lake can be relied on.
  { to: 'govern', label: 'Govern', icon: ShieldCheck, phase: 'ship' },
  { to: 'settings', label: 'Settings', icon: Settings, phase: 'ship' },
]

const TABS = ALL_TABS.filter((t) => VISIBLE_LAKE_TABS.has(t.to))

/** A stable, one-line explanation for every lake route, including routes whose
 * tab is currently folded into another surface but can still be opened from a
 * bookmark or deep link. Object descriptions belong in Settings; the masthead
 * explains the screen the reader is on. */
const TAB_DESCRIPTIONS: Record<string, string> = {
  '': 'Review this lake and the context built from it.',
  products: 'View and manage the context products built from this lake.',
  fabric: 'Inspect the source data and structure available to this lake.',
  compose: 'Build shared context from the lake’s source data.',
  ontology: 'Choose the vocabulary used across this lake.',
  atlas: 'Explore and curate the concepts in this lake.',
  rules: 'Review the rules that govern this lake’s context.',
  govern: 'Review quality, freshness, and certification for this lake.',
  pulse: 'Track changes arriving from the lake’s sources.',
  playground: 'Test questions against the context in this lake.',
  knowledge: 'Export this lake’s context in standard formats.',
  release: 'Review release activity for products in this lake.',
  settings: 'Manage this lake’s details and source configuration.',
  concepts: 'Review the selected concept and its relationships.',
}

/**
 * Three tabs came off this strip, and none of them lost a route.
 *
 * Thirteen tabs is not navigation, it is a menu — and a strip that overflows
 * its own container has stopped telling anybody what a lake is *for*. Each of
 * the three had an owner already:
 *
 * · **Pulse** → Govern. Freshness and certification are the same steward
 *   asking the same question: can this be relied on today.
 * · **Interchange** → Data Fabric. Exporting a lake's structure is a fabric
 *   act; it sat at the far end of the strip from everything it works on.
 * · **Playground** → Compose. "Try what you just built" belongs beside the
 *   thing that built it, not eight tabs away.
 *
 * The routes stay mounted so a bookmark, a ledger deep link and the in-page
 * links from their new owners all still resolve. Removing a tab is a claim
 * about where something belongs; removing a route is a claim that it is gone,
 * and only the first is true here.
 */
export const FOLDED_TABS = [
  { to: 'pulse', label: 'Pulse', into: 'govern' },
  { to: 'knowledge', label: 'Interchange', into: 'fabric' },
  { to: 'playground', label: 'Playground', into: 'compose' },
  { to: 'graph', label: 'Graph', into: 'atlas' },
]

export function LakeCockpit() {
  const { lakeId = '' } = useParams()
  const location = useLocation()
  /* CAPTURED ONCE, ON MOUNT, and deliberately not read again.
     `/lakes/:id` immediately redirects to `products`, and that redirect
     replaces the history entry — so the router state carrying this message is
     gone a tick after arrival. A `useState` initialiser runs before that
     happens, which is why the toast survives the hop; reading `location.state`
     during render instead would show it for one frame and then lose it. It
     also means a refresh or a Back does not replay the message, which is
     correct: the lake was created once. */
  const [toast, setToast] = useState<string | null>(
    () => (location.state as { toast?: string } | null)?.toast ?? null,
  )
  const { data, error, loading, reload } = useApi<any>(() => api.lakeOverview(lakeId), [lakeId])
  // Deletion plan D4 -- above the early returns, like every hook here.
  const navigate = useNavigate()
  const mayDelete = useMayDeleteLake()
  const [deleting, setDeleting] = useState(false)

  /* `/lakes/{id}/overview` carries no product count — it reports concepts,
     edges, connections and the open queues. The operations list is the one
     place products are enumerated, and the Products tab already reads it, so
     this is a warm cache hit rather than a second round trip in practice. */
  const { data: prodData } = useApi<any>(() => api.products(), [])
  const products = useMemo(
    () => (prodData?.products ?? []).filter((p: any) => p.lake_id === lakeId).length,
    [prodData, lakeId],
  )

  // Same reasoning as ProductCockpit: a refetch must not unmount the tab.
  if (loading && !data) return <Loading rows={5} />
  if (error) return <ErrorNote error={error} />

  const lake = data?.lake ?? {}
  const activeRoute = location.pathname.split('/').filter(Boolean)[2] ?? ''
  const tabDescription = TAB_DESCRIPTIONS[activeRoute] ?? TAB_DESCRIPTIONS['']

  /* The masthead carries FIGURES, not only a name. The lake's shape is the
     first thing a steward checks on arriving, and it was previously two tabs
     away — so the numbers ride in the header and the Overview tab is free to
     explain them rather than repeat them. */
  const concepts = (data?.concepts_by_type ?? []).reduce((s: number, t: any) => s + t.count, 0)
  const edges = (data?.edges_by_family ?? []).reduce((s: number, f: any) => s + f.count, 0)
  /* What gets BUILT on the lake, which is the question people arrive with.
     Typed edges are an internal measure of the graph's density — useful on
     the Atlas, not on the masthead of every tab. */
  const sel = data?.source_selection

  return (
    <div className="space-y-5 animate-fade-up">
      {/* Object header — the lake itself, not the current function. */}
      <div className="hx-page-header">
        <div className="hx-zone">
          <div className="hx-head">
            <div>
              <h1 className="hx-title">{lake.name}</h1>
              <p className="hx-sub">{tabDescription}</p>
            </div>
            {/* NO STATUS, NO "NO ENVIRONMENTS".
                `active` was on every lake — a badge that never varies is
                decoration, and it would earn its place only when a lake can be
                something else, at which point the exception is worth drawing.
                "no environments" answered a question nobody had asked yet: it
                exists to pre-empt "where is UAT for this lake", which is a
                sentence in the docs rather than a permanent chip beside the
                title. Both are still facts; neither is news. */}
            {mayDelete(lake.owner_user_id) && (
              <button
                type="button"
                onClick={() => setDeleting(true)}
                className="btn btn-light !px-3 !py-1.5 !text-[12px] hover:!border-danger hover:!text-danger"
              >
                <Trash2 size={13} /> Delete
              </button>
            )}
          </div>
          {deleting && (
            <DeleteLakeDialog
              lakeId={lakeId}
              lakeName={lake.name}
              onClose={() => setDeleting(false)}
              onDone={(message, res) => {
                setDeleting(false)
                // The lake is gone, so its page is too: back to the Lakes page, which shows the message.
                if (res.lake_deleted) navigate('/lakes', { state: { toast: message } })
                else {
                  setToast(message)
                  reload()
                }
              }}
            />
          )}
        </div>
        <div className="hx-header-followup">
          <div className="hx-figs" style={{ ['--hx-cols' as string]: '3' }}>
            <div className="hx-fig">
              <span className="k">Concepts</span>
              <span className="v">{concepts}</span>
            </div>
            <div className="hx-fig">
              <span className="k">Products</span>
              <span className="v">{products}</span>
            </div>
            <div className="hx-fig">
              <span className="k">Sources</span>
              <span className="v">{sel ? `${sel.bound}/${sel.available}` : '—'}</span>
            </div>
          </div>

          {/* Planes as lenses on the object, never as destinations. */}
          <nav className="tabstrip mt-1 pb-0">
            {TABS.map((t, i) => (
              <Fragment key={t.to || 'overview'}>
                {/* A hairline where the work changes hands — a rhythm the strip
                    suggests, not a second navigation to parse. */}
                {i > 0 && t.phase !== TABS[i - 1].phase && (
                  <span aria-hidden className="mx-1.5 my-2 w-px shrink-0 self-stretch bg-ink-900/[0.10]" />
                )}
                <NavLink
                  to={t.to}
                  end={t.end}
                  className={({ isActive }) => cx('subtab', isActive && 'subtab-active')}
                >
                  <t.icon size={14} strokeWidth={2} />
                  {t.label}
                </NavLink>
              </Fragment>
            ))}
          </nav>
        </div>
      </div>

      <Outlet context={{ lakeId, overview: data, reload }} />

      {/* Sits on the cockpit rather than in the tab, so it survives the index
          redirect into Products. */}
      {toast && <Toast message={toast} onDone={() => setToast(null)} />}
    </div>
  )
}

function HeadFigure({
  label,
  value,
  tone,
}: {
  label: string
  value: number | string
  tone?: 'warn'
}) {
  return (
    <div className="min-w-0">
      <div className="text-[9.5px] font-semibold uppercase tracking-[0.11em] text-ink-400">
        {label}
      </div>
      <div
        className={cx(
          'figure mt-0.5 text-[18px] font-semibold leading-none',
          tone === 'warn' ? 'text-warn' : 'text-ink-900',
        )}
      >
        {typeof value === 'number' ? value.toLocaleString() : value}
      </div>
    </div>
  )
}

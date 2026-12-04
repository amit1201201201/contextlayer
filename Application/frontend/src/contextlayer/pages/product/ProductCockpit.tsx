import { Fragment, useState } from 'react'
import { NavLink, Outlet, useLocation, useNavigate, useParams } from 'react-router-dom'
import { Trash2 } from 'lucide-react'
import { DeleteProductDialog, useMayDeleteProduct } from '../../components/DeleteProductDialog'
import { Toast } from '../../components/Toast'
import { AskDock } from '../../components/OperatingModel'
import {
  Check,
  Database,
  GitCompareArrows as Gauge2,
  Gauge,
  Gavel,
  Library,
  // NOT the DOM's `Lock` (the Web Locks API interface, which is global and
  // resolves silently as a type). Without this import TSX said "'Lock' cannot
  // be used as a JSX component" rather than "cannot find name".
  Lock,
  Map,
  MessageCircleQuestion, RadioTower,
  Rocket,
  Ruler,
  Settings,
  Share2,
  ShieldCheck,
  Sparkles,
} from 'lucide-react'
import { api, useApi } from '../../lib/api'
import { Badge, cx, ErrorNote, Loading } from '../../components/ui'

/**
 * The Context Product Cockpit.
 *
 * The Lake Cockpit answers *"what does this domain mean?"*. This answers a
 * different question — *"what does **this product** mean, and what does it
 * serve?"* — and they are not the same question, which is why this is its own
 * object with its own tabs rather than a filter on the lake.
 *
 * **A product is an overlay, not a copy.** Everything it does not define
 * itself, it inherits from the lake's shared layer; what it does define wins
 * on that path for this product alone. So every count in this cockpit splits
 * into *owned* and *inherited*, and the Atlas marks each row's layer. A
 * product that shows "142 concepts" without saying that 138 of them came from
 * the lake has told you nothing about what you own.
 *
 * The tab set deliberately mirrors the lake's, because the operations are the
 * same operations at a narrower scope — compose, inspect, curate, release,
 * test. What differs is the scope banner, which is always visible: you are
 * looking at one product's slice, and the lake is one click up.
 */

/**
 * The tab order IS the build sequence.
 *
 * A cockpit's strip is read left to right by somebody who has never used the
 * product, and they will try the tabs in that order. The previous order was
 * the order the tabs were BUILT in — Compose second, the physical layer ninth
 * — so a new product opened on a screen that asked you to brief an Autopilot
 * about sources you had not chosen yet, and the tab where you choose them sat
 * past the fold.
 *
 * So the strip now follows the work:
 *
 *   READ      Data Fabric   what physical data this product reads
 *   DECIDE    Methods       how it will be turned into meaning
 *   BUILD     Compose       build it — and choose the models that do
 *   ALIGN     Ontology      the published vocabulary it adopts
 *   CURATE    Atlas         every concept it resolves — table, glossary, graph
 *   CONSTRAIN Rules         what must hold over them
 *   MEASURE   Metrics       the approved numbers
 *   PROVE     Govern        can it be relied on
 *   SHIP      Release       freeze, promote, roll back
 *
 * `phase` drives a hairline separator in the strip, so the four movements are
 * visible without adding a second row of navigation.
 */
/**
 * Whether the product opens on an Overview tab.
 *
 * Off. The build starts at Data Fabric, and a summary of a product that has
 * not been built yet is a screen of zeroes standing between the reader and the
 * first thing they have to do. The ROUTE is untouched — `App.tsx` still mounts
 * the index element, so a bookmark, a link from the Lakes table or a ledger
 * entry pointing at a product still resolves to it. Only the entrance is gone.
 */
const SHOW_OVERVIEW_TAB = false

const TABS = [
  { to: '', label: 'Overview', icon: Gauge, end: true, phase: 'start' },

  // ---- what it reads, and how that becomes meaning ----------------------
  { to: 'fabric', label: 'Data Fabric', icon: Database, phase: 'input' },
  { to: 'methods', label: 'Methods', icon: Gauge2, phase: 'input' },
  // The Neo4j path, end to end, on one screen: connect, agree an ontology,
  // build, and look at what was built. `method` shows it only while the product
  // compiles with Neo4j.
  //
  // **The Neo4j flow is self-contained, and the strip reflects that.** Compose,
  // the Semantic Model and the Atlas carry `hideForMethod` below, so a product
  // on this method sees one surface for the whole job rather than four that
  // each own a slice of it. The build runs from that tab
  // (`POST /products/{id}/build`), not from Compose.
  //
  // TWO THINGS THIS DOES NOT DO, and both are deliberate:
  //
  //   * it hides ENTRANCES, never rooms. Every route stays mounted in App.tsx,
  //     so a bookmark, a grant or a ledger deep link into Compose or the Atlas
  //     still resolves for a Neo4j product, and switching method back restores
  //     the strip exactly as it was. Nothing is deleted and nothing is lost.
  //   * it never hides the CONTEXT STUDIO. That screen holds the review queue
  //     MEDIATE runs through, and a build on any method pauses there when it
  //     hits an identity question. Routing around it would be the one change
  //     that makes a method able to assert merges nobody approved.
  //
  // Scoped to this method by key, so every other product — OKF included — sees
  // the strip it has always seen.
  {
    to: 'graph-build',
    label: 'Build Context Graph',
    icon: Share2,
    phase: 'input',
    method: 'neo4j_graphrag',
  },

  // ---- building it ------------------------------------------------------
  { to: 'compose', label: 'Compose', icon: Sparkles, phase: 'build', hideForMethod: 'neo4j_graphrag' },
  // 'Semantic Model', not 'Ontology'. The tab holds the step that MODELS
  // the business — entities, relationships, metrics, glossary, rules —
  // and 'Ontology' read as a reference-data screen, so people finished
  // Compose → Generate and never found the button that produces the
  // semantic layer. The route stays `ontology` so existing links work.
  { to: 'ontology', label: 'Semantic Model', icon: Library, phase: 'build', hideForMethod: 'neo4j_graphrag' },

  // ---- curating what came out -------------------------------------------
  // STUDIO BEFORE ATLAS, and the order is the workflow's, not the data's.
  // Authoring the governing layer is what a steward does once the semantic
  // model exists; the Atlas is where they then read and correct what the whole
  // pipeline produced. Atlas last in this pair means the reader arrives at the
  // register of concepts after everything that writes into it has run.
  //
  // RULES AND METRICS ARE GONE, and this replaces both.
  //
  // They rendered the semantic model's own output on screens of their own —
  // the same rows the Atlas already lists, and nothing on either screen could
  // change them. What was missing had nowhere to live: the layer that governs
  // how this meaning may be ACTED ON. A rule saying "an employee must hold one
  // active assignment" is a statement about the world and belongs in the
  // Atlas; "an Associate may not read a Partner's compensation" is an
  // instruction to the runtime, and it belongs here.
  { to: 'context', label: 'Context Studio', icon: ShieldCheck, phase: 'curate' },
  // Graph is not here: it is a face on the Atlas, because it draws the same
  // concepts this table lists. Two tabs over one collection is how a steward
  // curates in one and never notices the other disagrees.
  { to: 'atlas', label: 'Atlas', icon: Map, phase: 'curate', hideForMethod: 'neo4j_graphrag' },

  // ---- proving it, then shipping it -------------------------------------
  // Playground FIRST in this group, because it is the step that answers "does
  // this work" and everything after it assumes the answer is yes. The route
  // existed and was reachable only by typing the URL: it had no tab, so the
  // one surface that shows whether the product actually answers anything was
  // invisible from the product.
  { to: 'playground', label: 'Playground', icon: MessageCircleQuestion, phase: 'ship' },
  // RELEASE FOLLOWS PLAYGROUND. The strip is the build sequence, and shipping is
  // what you do once the Playground has told you the product answers.
  { to: 'release', label: 'Release', icon: Rocket, phase: 'ship' },
  // PULSE IS A TAB AGAIN, and this time it has something to be.
  //
  // It was folded into Govern when it held only a change feed — "freshness and
  // certification are one question" was true of a read-only stream. It is not
  // true of a control: this tab now carries the schedule that refreshes the
  // product and the approval that lets the refreshed bundle serve, and a
  // decision waiting on a person cannot live two clicks inside another tab.
  //
  // LAST, because it is the only tab that is not a step. Everything before it
  // happens once, in order, to get a product shipped; Pulse is what runs
  // afterwards, for as long as the product lives.
  { to: 'pulse', label: 'Pulse', icon: RadioTower, phase: 'ship' },
  { to: 'govern', label: 'Govern', icon: ShieldCheck, phase: 'ship' },
  { to: 'settings', label: 'Settings', icon: Settings, phase: 'ship' },
]

/** Concise masthead copy for every product route. This is intentionally owned
 * by the route rather than by the product record: saved product descriptions
 * vary in length and may be empty, while every tab needs a predictable single
 * line that says what work happens there. */
const TAB_DESCRIPTIONS: Record<string, string> = {
  '': 'Review this product’s status and next steps.',
  fabric: 'Choose and inspect the source data this product reads.',
  methods: 'Choose how source data becomes governed context.',
  'graph-build': 'Build and inspect this product’s context graph.',
  compose: 'Generate context from the selected source data.',
  ontology: 'Build and review this product’s semantic model.',
  context: 'Create and review the controls applied at runtime.',
  atlas: 'Explore and curate this product’s concepts.',
  playground: 'Test questions against this product’s context.',
  release: 'Promote, inspect, or roll back product versions.',
  pulse: 'Schedule refreshes and review incoming changes.',
  govern: 'Review product quality, trust, and compliance.',
  interchange: 'Export this product’s context in standard formats.',
  settings: 'Manage this product’s details and ownership.',
  concepts: 'Review the selected concept and its relationships.',
}

/** Tabs the strip does not offer. Hidden, not deleted — every route in
 *  `App.tsx` still resolves, so a bookmark or an in-page link into Govern or
 *  Settings opens exactly as before. Removing a name from this set puts the tab
 *  back where it already sits in `TABS`. */
const HIDDEN_PRODUCT_TABS = new Set(['govern', 'settings'])

/**
 * Folded, not deleted — the same three as the lake cockpit, for the same
 * reasons, and reached from the tab that now owns each.
 *
 * A product's strip carried fifteen tabs, which is a menu rather than
 * navigation. Every route below stays mounted so a bookmark, a grant and a
 * ledger deep link all still resolve.
 *
 *   Pulse       → Govern    freshness and certification are one question
 *   Interchange → Fabric    exporting structure is a fabric act
 *   Playground  → Compose   "try what you built" belongs beside the builder
 *   Lineage     → Fabric    it is a lens there, with the schema behind it
 */
export const PRODUCT_FOLDED_TABS = [
  { to: 'pulse', label: 'Pulse', into: 'govern' },
  { to: 'interchange', label: 'Interchange', into: 'fabric' },
  { to: 'playground', label: 'Playground', into: 'compose' },
  { to: 'lineage', label: 'Lineage', into: 'fabric' },
  { to: 'graph', label: 'Graph', into: 'atlas' },
]

/**
 * Whether the product header prints its readouts — listing state, stage chip,
 * the own/inherited/overriding counts and the chosen-sources tally.
 *
 * Off. See the note beside the block itself; every figure is still computed
 * and still reachable on the tab that owns it.
 */
const SHOW_HEADER_STATS = false


/**
 * WHERE THIS PRODUCT HAS GOT TO, and therefore which tab is next.
 *
 * A new product opens on twelve tabs, every one of them live, and nothing on
 * the screen says which of them to press first. The order is not guessable
 * either — the tabs run left to right in workflow order, but a reader has no
 * way to know that Compose will refuse until sources are chosen, or that the
 * Semantic Model has nothing to model until a graph exists.
 *
 * So a tab is one of three things:
 *
 *   done      — the step it owns has produced something
 *   next      — the step to do now; marked, and the only one marked
 *   waiting   — its input does not exist yet
 *
 * **A WAITING TAB IS DIMMED AND STILL CLICKABLE.** Disabling it would be the
 * obvious move and it is the wrong one: a steward auditing a half-built
 * product has every right to look at an empty Atlas, and a strip that refuses
 * teaches nothing about why. Dimming states the recommendation; the reader
 * keeps the authority. The tooltip says what is missing.
 */
type Stage = 'done' | 'next' | 'waiting' | 'open'

interface Progress {
  sources_bound?: number
  technical_concepts?: number
  business_concepts?: number
  context_artifacts?: number
  compiled_at?: string | null
  versions_cut?: number
}

/** What each gated tab needs before it has anything to do. */
function stageOf(route: string, pr: Progress): { stage: Stage; needs?: string } {
  const sources = (pr.sources_bound ?? 0) > 0
  // The technical graph — tables and documents read out of the sources. This
  // is what Compose → Generate produces first, and what the Atlas renders.
  const tech = (pr.technical_concepts ?? 0) > 0
  // Entities, relationships, metrics, glossary, rules. The Semantic Model step.
  const business = (pr.business_concepts ?? 0) > 0
  const context = (pr.context_artifacts ?? 0) > 0

  switch (route) {
    case 'fabric':
      // Always the first step, and never dimmed: with no sources there is
      // nothing anywhere else in the product to look at.
      return sources ? { stage: 'done' } : { stage: 'next' }

    case 'methods':
      return sources
        ? { stage: tech ? 'done' : 'open' }
        : { stage: 'waiting', needs: 'Choose sources on Data Fabric first.' }

    case 'compose':
      if (!sources) return { stage: 'waiting', needs: 'Choose sources on Data Fabric first.' }
      return tech ? { stage: 'done' } : { stage: 'next' }

    case 'ontology':
      if (!tech) {
        return {
          stage: 'waiting',
          needs: 'Run Generate on Compose first — the semantic model is built from the graph.',
        }
      }
      return business ? { stage: 'done' } : { stage: 'next' }

    case 'atlas':
      // Reachable as soon as the TECHNICAL graph exists, not once the semantic
      // model does. The Atlas is where a steward reads what was produced, and
      // tables and documents are worth reading before entities exist.
      return tech
        ? { stage: 'done' }
        : { stage: 'waiting', needs: 'Run Generate on Compose to produce something to read.' }

    case 'context':
      if (!business) {
        return {
          stage: 'waiting',
          needs: 'Build the Semantic Model first — guardrails govern the meaning it produces.',
        }
      }
      return context ? { stage: 'done' } : { stage: 'next' }

    // Everything downstream opens once there is a product to prove, ship or
    // govern. Playground with no graph answers nothing; Release with nothing
    // built freezes an empty bundle.
    case 'playground':
    case 'pulse':
    case 'govern':
    case 'release':
      return business || context
        ? { stage: 'open' }
        : { stage: 'waiting', needs: 'Build the product first — there is nothing to run yet.' }

    // Overview and Settings are always available. A product's name and owner
    // are editable on the day it is created.
    default:
      return { stage: 'open' }
  }
}

export function ProductCockpit() {
  const { productId = '' } = useParams()
  const location = useLocation()
  const { data, error, loading, reload } = useApi<any>(
    () => api.productOverview(productId),
    [productId],
  )
  const navigate = useNavigate()
  const mayDelete = useMayDeleteProduct()
  const [deleting, setDeleting] = useState(false)
  const [toast, setToast] = useState<string | null>(null)

  // Only blank the cockpit on the FIRST load. A refetch — which any tab can
  // trigger after it writes something — used to swap the whole Outlet for a
  // skeleton, unmounting the tab mid-interaction and destroying its state. The
  // symptom was Generate finishing, the page appearing to refresh itself, and
  // the user landing back on Compose with the completion screen never shown and
  // no idea whether the work had happened. It had; the screen had been thrown
  // away. Subsequent loads keep the last good data on screen.
  if (loading && !data) return <Loading rows={5} />
  if (error) return <ErrorNote error={error} />

  const product = data?.product ?? {}
  const lake = product.lake ?? {}
  const activeRoute = location.pathname.split('/').filter(Boolean)[2] ?? ''
  const tabDescription = TAB_DESCRIPTIONS[activeRoute] ?? TAB_DESCRIPTIONS['']
  // THE SERVER'S ANSWER, not a rule re-derived here. A second copy would be
  // the copy that hides a control which would have worked, or shows one that
  // 403s. `undefined` from an older response means "no opinion" — treated as
  // editable, so a stale client degrades to the behaviour it had before.
  const canEdit = product.can_edit !== false
  const meaning = data?.meaning ?? {}
  const live = (data?.versions ?? []).find((v: any) => v.serving)

  // A tab carrying `method` belongs to one compilation method and is shown only
  // while the product uses it. Filtered here rather than inside the tab itself
  // so the STRIP does not offer a door onto a screen that would have nothing to
  // say — a tab that renders "this does not apply to you" is a tab that taught
  // the reader nothing and cost them a click to find out.
  //
  // The route stays mounted regardless (see App.tsx), so a bookmark or a link
  // still resolves after somebody switches method. Hiding the entrance is not
  // the same as removing the room.
  const progress: Progress = data?.progress ?? {}
  const method = product.compilation_method
  const visibleTabs = TABS.filter((t) => {
    // The index tab, hidden by flag — see `SHOW_OVERVIEW_TAB`.
    if (t.to === '' && !SHOW_OVERVIEW_TAB) return false
    if (HIDDEN_PRODUCT_TABS.has(t.to)) return false
    // `method`  — belongs to one method; shown only under it.
    // `hideForMethod` — belongs to every method EXCEPT one.
    //
    // Two fields rather than one, because they are different statements and
    // collapsing them would make a tab that is absent under a method
    // indistinguishable from one that is exclusive to it — which is the
    // difference between "the Atlas is not part of this flow" and "Build
    // Context Graph only exists in it".
    if (t.method && t.method !== method) return false
    if (t.hideForMethod && t.hideForMethod === method) return false
    return true
  })

  return (
    <div className="space-y-5 animate-fade-up">
      {/* Same masthead as the lake cockpit: flat wash, serif title, figures
          divided by rules. It used to be a rounded peach card with an isometric
          watermark, which made the two cockpits read as different products. */}
      <div className="hx-page-header">
        <div className="hx-zone">
          <div className="hx-head">
            <div>
              <h1 className="hx-title">{product.name}</h1>
              <p className="hx-sub">{tabDescription}</p>
            </div>
            {/* "Ask this product" was here, and is gone by product decision.
                `AskDock` is untouched and the Playground tab still puts a
                question to this product — the header simply no longer carries
                a second entrance to it. */}
            {product.id && mayDelete(product.owner_user_id) && (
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
            <DeleteProductDialog
              productId={productId}
              productName={product.name}
              onClose={() => setDeleting(false)}
              onDone={(message, res) => {
                setDeleting(false)
                // The product is gone, so its page is too: back to the lake, which shows the message. Straight to
                // `products`: the index redirect remounts the cockpit (AppShell keys pages by path) and drops the state.
                if (res.product_deleted) navigate(`/lakes/${lake.id ?? ''}/products`, { state: { toast: message } })
                else {
                  setToast(message)
                  reload()
                }
              }}
            />
          )}
          {toast && <Toast message={toast} onDone={() => setToast(null)} />}
        </div>

          {/* THE HEADER READOUTS ARE HIDDEN, NOT DELETED — see
              `SHOW_HEADER_STATS`. The listing state, the own-meaning-layer
              chip, the stage chip, the own/inherited/overriding counts and the
              chosen-sources tally all still compute; the header simply stops
              printing them. Every one of them is answerable on the tab that
              owns it — Atlas for the overlay, Release for the stage, Data
              Fabric for the sources — and stacked above the tab strip they
              made the first thing on every product screen a wall of figures
              nobody had asked for. */}
          {SHOW_HEADER_STATS && (
            <div className="hx-header-followup flex flex-wrap items-center gap-x-5 gap-y-2 py-3 text-[12px]">
              <Badge tone={product.listing_state === 'listed' ? 'ok' : 'muted'}>
                {product.listing_state ?? 'unlisted'}
              </Badge>
              {product.owns_meaning_layer && (
                <span
                  className="chip chip-brand"
                  title="This product compiles its own meaning on top of the lake's shared layer."
                >
                  own meaning layer
                </span>
              )}
              {live ? (
                <span className="chip chip-brand">live · {live.version}</span>
              ) : (
                <span className="chip chip-light">stage · dev</span>
              )}
              <ScopeStat
                label="own"
                value={meaning.owned_by_product ?? 0}
                tone="brand"
                title="Concepts this product defines. These override the lake on the same path — for this product only."
              />
              <ScopeStat
                label="inherited"
                value={meaning.inherited_from_lake ?? 0}
                tone="muted"
                title="Resolved from the lake's shared layer. Editing them in the lake changes every product that has not forked them."
              />
              <ScopeStat
                label="overriding"
                value={meaning.overriding_lake ?? 0}
                tone="warn"
                title="Own concepts sitting on a path the lake also defines. The lake's version still exists and still serves every other product."
              />
              <span className="text-ink-300">·</span>
              {/* CHOSEN, not available. This counted every source the Catalogue
                  offers and labelled it "bound", so a product reading one of six
                  reported six. */}
              <span className="text-ink-500">
                {data?.source_selection?.bound ?? 0} of {data?.source_selection?.available ?? 0}{' '}
                source{(data?.source_selection?.available ?? 0) === 1 ? '' : 's'} chosen
              </span>
            </div>
          )}

          <nav className="hx-header-followup tabstrip pb-0">
            {visibleTabs.map((t, i) => (
              <Fragment key={t.to || 'overview'}>
                {/* A hairline where the work changes hands. It carries no
                    label: the phases are a rhythm the strip should suggest,
                    not a second navigation the reader has to parse. */}
                {i > 0 && t.phase !== visibleTabs[i - 1].phase && (
                  <span aria-hidden className="mx-1.5 my-2 w-px shrink-0 self-stretch bg-ink-900/[0.10]" />
                )}
                {(() => {
                  const { stage, needs } = stageOf(t.to, progress)
                  return (
                    <NavLink
                      to={t.to}
                      end={t.end}
                      title={
                        needs ??
                        (stage === 'next' ? `Next step: ${t.label}` : undefined)
                      }
                      className={({ isActive }) =>
                        cx(
                          'subtab',
                          isActive && 'subtab-active',
                          // Only when NOT active: a dimmed tab the reader is
                          // standing on tells them the page they can see is
                          // somehow not really open, which is nonsense.
                          !isActive && stage === 'waiting' && 'subtab-waiting',
                          !isActive && stage === 'next' && 'subtab-next',
                        )
                      }
                    >
                      <t.icon size={14} strokeWidth={2} />
                      {t.label}
                      {/* A dot, not a word. The strip has twelve entries and a
                          "next" label on one of them would set the width of
                          every other.

                          `hx-round` is not decoration: rule 1 in helix.css
                          squares every element with `border-radius: 0
                          !important`, so the pip's own radius was overridden
                          and it rendered as a square. `hx-round` is the class
                          that rule exempts, and this is exactly the case its
                          comment names — roundness that carries meaning. */}
                      {stage === 'next' && (
                        <span aria-hidden className="subtab-pip hx-round" />
                      )}
                      {/* `subtab-tick`, not a Tailwind colour: the strip sets
                          `[data-product] .subtab svg { color: var(--g-700) }`,
                          which out-specifies a utility class on the element —
                          so `text-ok` rendered grey. The class beats it. */}
                      {stage === 'done' && (
                        <Check size={11} strokeWidth={3} className="subtab-tick" aria-hidden />
                      )}
                    </NavLink>
                  )
                })()}
              </Fragment>
            ))}
          </nav>
      </div>

      {/* Controls that do not respond are indistinguishable from a broken
          page. Say why once, at the top, rather than leaving somebody to
          discover it by pressing things. */}
      {!canEdit && (
        <div>
          <div className="flex flex-wrap items-center gap-2 rounded-xl border border-ink-900/[0.08] bg-paper-50 px-3 py-2 text-[12px] text-ink-600">
            <Lock size={13} className="text-ink-400" />
            <span>
              <b className="text-ink-900">Read-only.</b> You can open every tab and read the
              concepts, the Atlas and the graph — but this product belongs to someone else, so
              nothing here can be changed or run.
            </span>
          </div>
        </div>
      )}

      {/* `lake.id`, NOT `product.lake_id` — the overview nests the lake, and
          the flat key does not exist. Every product tab that opens a concept
          editor or a drawer keys off this, so an undefined here fails as a
          404 three components away from the mistake. */}
      {/* READ-ONLY IS A NATIVE THING, so it is done natively.

          `<fieldset disabled>` makes every descendant button, input, select
          and textarea inert — all twelve tabs, and any tab added later, with
          no per-control edit and nothing to forget. Links are NOT form
          controls, so tab navigation still works: you can walk the whole
          product, open Atlas, read the concepts and the graph, and press
          nothing.

          The alternative was `disabled` on every control across twelve files,
          which is the same "fifty chances to forget" the capability guard was
          restructured to avoid.

          `display: contents` keeps the fieldset out of the layout — its
          default border, margin and min-width would otherwise reflow every
          tab. Disabling is an element semantic and survives it. */}
      {canEdit ? (
        <Outlet context={{ productId, lakeId: lake.id, overview: data, reload }} />
      ) : (
        <fieldset disabled data-readonly style={{ display: 'contents' }}>
          <Outlet context={{ productId, lakeId: lake.id, overview: data, reload }} />
        </fieldset>
      )}
    </div>
  )
}

function ScopeStat({
  label,
  value,
  tone,
  title,
}: {
  label: string
  value: number
  tone: 'brand' | 'muted' | 'warn'
  title: string
}) {
  return (
    <span className="inline-flex items-baseline gap-1.5" title={title}>
      <span
        className={cx(
          'figure text-[21px] leading-none',
          tone === 'brand' && 'text-brand-600',
          tone === 'muted' && 'text-ink-400',
          tone === 'warn' && (value > 0 ? 'text-warn' : 'text-ink-300'),
        )}
      >
        {value}
      </span>
      <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-500">
        {label}
      </span>
    </span>
  )
}

import { useMemo, useState } from 'react'
import { createPortal } from 'react-dom'
import { Link, useNavigate, useOutletContext } from 'react-router-dom'
import { Clock, GitBranch, Maximize2, Radar, Share2, Sparkles, X } from 'lucide-react'
import { BusinessGraph } from '../../components/canvas/BusinessGraph'
import { Markdown } from '../../components/Markdown'
import { BusinessLens } from '../../components/canvas/BusinessLens'
import { ConceptExplorer } from '../../components/canvas/ConceptExplorer'
import { api, useApi, type HelixError } from '../../lib/api'
import { Badge, Chip, cx, Empty, ErrorNote, Loading, Section, Segmented, TONE } from '../../components/ui'

/**
 * The Context Graph — the semantic core, rendered.
 *
 * **Neighbourhood-first: this never draws fifty thousand nodes.** The backend
 * returns a bounded slice and reports truncation; drawing everything is how a
 * graph view becomes an unreadable hairball people stop opening.
 *
 * Three things here exist nowhere else in the category:
 *
 * · **Time travel over two clocks.** Valid time is when a fact was true in the
 *   business; record time is when the platform learned it. They move
 *   independently, which is what makes *"what did the policy say in March, as
 *   we understood it in April?"* a real question.
 * · **Blast radius is deliberately unbounded** while retrieval caps at depth 3.
 *   A real impact chain runs column → metric → rule → product → dashboard →
 *   agent. Stopping at 3 reports a change as safe when it is not.
 * · **Inferred edges render differently** — dashed, and never as fact.
 */

const FAMILY_COLOR: Record<string, string> = {
  grounding: '#5B6472',
  structure: '#7D7D7D',
  governance: '#D04A02',
  time: '#8F3202',
  quality: '#B26A00',
  expertise: '#1F7A6C',
  consumption: '#DB536A',
}

/** Sensitivity, as a ramp rather than a set of unrelated hues — the whole point
 *  is that these are ORDERED, and a lens where `pii` and `internal` look
 *  equally alarming teaches nothing. */
const SENSITIVITY_COLOR: Record<string, string> = {
  public: '#1F7A6C',
  internal: '#5B6472',
  confidential: '#B26A00',
  pii: '#C42618',
  secret: '#8F3202',
}

/** One hue per source namespace, assigned by sorted position so the same lake
 *  colours identically on every load — a legend that shuffles is not a legend. */
const NAMESPACE_COLORS = ['#5B6472', '#1F7A6C', '#B26A00', '#7D7D7D', '#8F3202', '#DB536A']

const TYPE_COLOR: Record<string, string> = {
  Entity: '#D04A02',
  Metric: '#EB8C00',
  'Business Rule': '#C42618',
  'Glossary Term': '#1F7A6C',
  Skill: '#5B6472',
  'Source Table': '#7D7D7D',
  Document: '#8F3202',
  'Attested Computation': '#B26A00',
  'Anti-Pattern': '#DB536A',
  Process: '#4d5560',
  'Few-Shot Example': '#969ca5',
}

export function TabGraph() {
  const { lakeId } = useOutletContext<any>()
  const navigate = useNavigate()
  const [validAt, setValidAt] = useState('')
  const [recordedAt, setRecordedAt] = useState('')
  const [selected, setSelected] = useState<string | null>(null)
  /** Business = the semantic walk; Technical = every node and edge. */
  const [view, setView] = useState<'technical' | 'business'>('technical')
  /**
   * Overlay lenses.
   *
   * Only lenses backed by data that actually exists are offered. The
   * specification also names freshness, usage heat and version diff; those need
   * Pulse telemetry and utilisation counts that this build does not yet
   * collect, and a lens that colours every node identically because its input
   * is empty is worse than an absent one — it looks like an answer.
   */
  const [lens, setLens] = useState<'type' | 'family' | 'sensitivity' | 'source'>(
    'type',
  )

  const { data, error, loading } = useApi<any>(
    () => api.graph(lakeId, { valid_at: validAt || undefined, recorded_at: recordedAt || undefined, limit: 300 }),
    [lakeId, validAt, recordedAt],
  )

  const nodes: any[] = data?.nodes ?? []
  const edges: any[] = data?.edges ?? []

  const layout = useMemo(() => computeLayout(nodes, edges), [nodes, edges])
  const selectedNode = nodes.find((n) => n.id === selected) ?? null

  return (
    <div className="space-y-5">
      <div className="grid gap-5 lg:grid-cols-4">
        <Section
          className="lg:col-span-3"
          title="Graph Explorer"
          icon={<Share2 size={15} />}
          sub="Neighbourhood-first — a bounded slice, never the whole lake."
          right={
            <div className="flex items-center gap-2">
              <Segmented
                size="sm"
                value={lens}
                onChange={setLens}
                options={[
                  { value: 'type', label: 'Type' },
                  { value: 'family', label: 'Edge family' },
                  {
                    value: 'sensitivity',
                    label: 'Sensitivity',
                    title: 'What a consumer may see. Masking is applied per grant, not per concept.',
                  },
                  {
                    value: 'source',
                    label: 'Source',
                    title:
                      'Which system each concept came from. After EXTRACT the namespaces are strangers — this lens is where you see that, and where a canonical entity sitting above them becomes visible.',
                  },
                ]}
              />
              {data?.truncated && (
                <Badge tone="warn" title="Truncation is always reported. A silently partial subgraph is worse than a slow one, because nothing downstream can tell.">
                  truncated
                </Badge>
              )}
            </div>
          }
          bodyClass="p-0"
        >
          {loading && <Loading rows={6} />}
          {error && <div className="p-5"><ErrorNote error={error as HelixError} /></div>}
          {data && nodes.length === 0 && (
            <Empty
              icon={<Share2 size={19} />}
              title="No concepts at this coordinate."
              detail={
                validAt || recordedAt
                  ? 'Nothing was in force at the temporal coordinate you selected. Clear the clocks to see the live view.'
                  : 'This lake has no concepts yet. Brief the Autopilot on the Compose tab.'
              }
            />
          )}
          {/* The same explorer the product mounts. The old GraphCanvas below
              drew a fixed radial scatter with no zoom and no search — fine for
              a screenshot, useless for finding anything in a lake with more
              than about thirty concepts. */}
          {data && nodes.length > 0 && (
            <div className="space-y-3 p-3">
              <Segmented
                ariaLabel="Graph view"
                size="sm"
                value={view}
                onChange={(v) => setView(v)}
                options={[
                  { value: 'technical', label: 'Technical' },
                  {
                    value: 'business',
                    label: 'Business',
                    title:
                      'The semantic model walked one relationship at a time — the language a domain expert speaks. Two lenses, one graph.',
                  },
                ]}
              />
              {view === 'business' ? (
                <BusinessLens
                  lakeId={lakeId}
                  nodes={nodes}
                  edges={edges}
                  height={580}
                  onOpen={(path) => navigate(`/lakes/${lakeId}/concepts/${path}`)}
                />
              ) : (
                <ConceptExplorer
                  nodes={nodes}
                  edges={edges}
                  lens={lens as any}
                  onLensChange={setLens as any}
                  selected={selected}
                  onSelect={setSelected}
                  height={620}
                />
              )}
            </div>
          )}
        </Section>

        <div className="space-y-5">
          {/* Two clocks, moved independently. */}
          <Section title="Time travel" icon={<Clock size={15} />} sub="Two clocks, moved independently.">
            <div className="space-y-3">
              <label className="block">
                <span className="text-[11px] font-semibold uppercase tracking-wide text-ink-400">Valid at</span>
                <input
                  type="date"
                  value={validAt}
                  onChange={(e) => setValidAt(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-ink-900/[0.12] px-2.5 py-1.5 text-[12.5px]"
                />
                <span className="mt-1 block text-[10.5px] leading-snug text-ink-400">
                  When the fact was true in the business.
                </span>
              </label>
              <label className="block">
                <span className="text-[11px] font-semibold uppercase tracking-wide text-ink-400">Recorded at</span>
                <input
                  type="datetime-local"
                  value={recordedAt}
                  onChange={(e) => setRecordedAt(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-ink-900/[0.12] px-2.5 py-1.5 text-[12.5px]"
                />
                <span className="mt-1 block text-[10.5px] leading-snug text-ink-400">
                  When the platform learned it. A frozen product version pins this.
                </span>
              </label>
              {(validAt || recordedAt) && (
                <>
                  <button
                    className="btn btn-light w-full !py-1.5 !text-[12px]"
                    onClick={() => {
                      setValidAt('')
                      setRecordedAt('')
                    }}
                  >
                    Back to live
                  </button>
                  <div className="rounded-lg border border-warn/30 bg-warn/[0.06] px-3 py-2 text-[11px] leading-snug text-ink-600">
                    Historical view — <strong>editing is disabled</strong>, so nobody edits believing
                    they are looking at the present.
                  </div>
                </>
              )}
              {data?.resolved_at && (
                <div className="rounded-lg bg-paper-100 px-3 py-2 font-mono text-[10.5px] text-ink-500">
                  valid {data.resolved_at.valid_at} · recorded {data.resolved_at.recorded_at}
                </div>
              )}
            </div>
          </Section>

          <Section title="Legend" icon={<GitBranch size={15} />}>
            <div className="space-y-1.5">
              {Object.entries(
                lens === 'family'
                  ? FAMILY_COLOR
                  : lens === 'sensitivity'
                    ? SENSITIVITY_COLOR
                    : lens === 'source'
                      ? { 'canonical (above all sources)': TONE.brand }
                      : TYPE_COLOR,
              )
                .slice(0, lens === 'family' ? 7 : 8)
                .map(([k, v]) => (
                  <div key={k} className="flex items-center gap-2 text-[11.5px] text-ink-600">
                    <span className="h-2.5 w-2.5 rounded-full" style={{ background: v }} />
                    {k}
                  </div>
                ))}
            </div>
            <div className="mt-3 border-t border-ink-900/[0.06] pt-2.5">
              <div className="flex items-center gap-2 text-[11px] text-ink-500">
                <svg width="24" height="6">
                  <line x1="0" y1="3" x2="24" y2="3" stroke="#B26A00" strokeWidth="1.6" strokeDasharray="3 3" />
                </svg>
                proposed — never fact
              </div>
            </div>
          </Section>
        </div>
      </div>

      {selectedNode && (
        <ConceptDrawer lakeId={lakeId} path={selectedNode.path} onClose={() => setSelected(null)} />
      )}
    </div>
  )
}

// ---------------------------------------------------------------------------
//  Canvas — a force-free deterministic layout
// ---------------------------------------------------------------------------
/**
 * Concepts are grouped by type into bands, and positioned deterministically.
 *
 * A force simulation looks impressive and settles somewhere different every
 * load, which makes *"the thing I clicked last time"* unfindable. A steward
 * opening the same lake twice should see the same map.
 */
function computeLayout(nodes: any[], edges: any[]) {
  const byType = new Map<string, any[]>()
  nodes.forEach((n) => {
    const arr = byType.get(n.type) ?? []
    arr.push(n)
    byType.set(n.type, arr)
  })

  const types = [...byType.keys()].sort()
  const pos = new Map<string, { x: number; y: number }>()
  const W = 1000
  const bandH = 118

  types.forEach((t, ti) => {
    const group = byType.get(t)!
    const perRow = Math.max(1, Math.min(group.length, Math.floor(W / 132)))
    group.forEach((n, i) => {
      const row = Math.floor(i / perRow)
      const col = i % perRow
      const rowCount = Math.min(perRow, group.length - row * perRow)
      const spacing = W / (rowCount + 1)
      pos.set(n.id, {
        x: spacing * (col + 1),
        y: ti * bandH + row * 44 + 60,
      })
    })
  })

  const height = types.reduce((h, t) => {
    const group = byType.get(t)!
    const perRow = Math.max(1, Math.min(group.length, Math.floor(W / 132)))
    return h + bandH + Math.floor((group.length - 1) / perRow) * 44
  }, 60)

  return { pos, types, byType, width: W, height: Math.max(height, 320) }
}

function GraphCanvas({
  nodes,
  edges,
  layout,
  lens,
  selected,
  onSelect,
}: {
  nodes: any[]
  edges: any[]
  layout: ReturnType<typeof computeLayout>
  lens: 'type' | 'family' | 'sensitivity' | 'source'
  selected: string | null
  onSelect: (id: string | null) => void
}) {
  const { pos, width, height } = layout

  // Stable, sorted — so a namespace keeps its colour across renders.
  const namespaces = useMemo(
    () => new Set<string>(nodes.map((n) => n.namespace).filter(Boolean)),
    [nodes],
  )

  const neighbours = useMemo(() => {
    if (!selected) return null
    const s = new Set<string>([selected])
    edges.forEach((e) => {
      if (e.from === selected) s.add(e.to)
      if (e.to === selected) s.add(e.from)
    })
    return s
  }, [selected, edges])

  function nodeColor(n: any) {
    if (lens === 'sensitivity') return SENSITIVITY_COLOR[n.sensitivity] ?? TONE.muted
    if (lens === 'source') {
      // A canonical entity has NO namespace — it sits above the sources rather
      // than inside one. Colouring it brand orange is the point of this lens:
      // it is the only thing on screen that belongs to no single system.
      if (!n.namespace) return TONE.brand
      return NAMESPACE_COLORS[
        [...namespaces].sort().indexOf(n.namespace) % NAMESPACE_COLORS.length
      ]
    }
    return TYPE_COLOR[n.type] ?? '#7D7D7D'
  }

  return (
    <div className="overflow-auto p-3">
      <svg viewBox={`0 0 ${width} ${height}`} className="h-[520px] w-full min-w-[720px]">
        {/* Type band labels */}
        {layout.types.map((t, ti) => (
          <text key={t} x={8} y={ti * 118 + 34} className="fill-ink-400" style={{ fontSize: 11, fontWeight: 600 }}>
            {t.toUpperCase()}
          </text>
        ))}

        {edges.map((e, i) => {
          const a = pos.get(e.from)
          const b = pos.get(e.to)
          if (!a || !b) return null
          const dim = neighbours && !(neighbours.has(e.from) && neighbours.has(e.to))
          const proposed = e.state === 'proposed'
          return (
            <g key={i} opacity={dim ? 0.1 : proposed ? 0.75 : 0.5}>
              <path
                d={`M${a.x},${a.y} C${a.x},${(a.y + b.y) / 2} ${b.x},${(a.y + b.y) / 2} ${b.x},${b.y}`}
                fill="none"
                stroke={lens === 'family' ? FAMILY_COLOR[e.family] ?? '#bdc2c9' : '#bdc2c9'}
                strokeWidth={proposed ? 1.4 : 1.1}
                strokeDasharray={proposed ? '3 3' : undefined}
              />
            </g>
          )
        })}

        {nodes.map((n) => {
          const p = pos.get(n.id)
          if (!p) return null
          const dim = neighbours && !neighbours.has(n.id)
          const isSel = n.id === selected
          return (
            <g
              key={n.id}
              transform={`translate(${p.x},${p.y})`}
              opacity={dim ? 0.2 : 1}
              className="cursor-pointer"
              onClick={() => onSelect(isSel ? null : n.id)}
            >
              <circle r={isSel ? 8 : 5.5} fill={nodeColor(n)} stroke="#fff" strokeWidth={isSel ? 2.5 : 1.5} />
              <text
                y={-11}
                textAnchor="middle"
                className={cx('pointer-events-none', isSel ? 'fill-ink-900' : 'fill-ink-500')}
                style={{ fontSize: 9.5, fontWeight: isSel ? 700 : 500 }}
              >
                {truncate(n.title ?? n.path, 20)}
              </text>
            </g>
          )
        })}
      </svg>
      <div className="px-2 pb-1 text-[11px] text-ink-400">
        {nodes.length} concept(s) · {edges.length} edge(s) · click a node to isolate its neighbourhood
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------
//  Concept drawer
// ---------------------------------------------------------------------------
export function ConceptDrawer({
  lakeId,
  path,
  onClose,
  productId,
  scrim = true,
}: {
  lakeId: string
  path: string
  onClose: () => void
  /** When set, "Open full page" resolves through the product's overlay. */
  productId?: string
  /** Dim the page behind the drawer. **Off for the 3D graph**, where the thing
   *  behind is the reason the drawer opened.
   *
   *  The scrim is not only a second dimmer over a canvas that already dims
   *  itself. It is a full-viewport `z-50` layer over the WebGL surface, so
   *  while a concept is selected the graph's own OrbitControls are dead and a
   *  drag-to-orbit is read as click-to-dismiss. Turning it off has to turn off
   *  the pointer trap, not just the wash. */
  scrim?: boolean
}) {
  const { data, error, loading } = useApi<any>(() => api.conceptDetail(lakeId, path), [lakeId, path])
  const [impact, setImpact] = useState<any>(null)
  const [expanded, setExpanded] = useState(false)

  // PORTALLED TO `document.body`, and it has to be.
  //
  // `position: fixed` is only relative to the VIEWPORT while no ancestor has a
  // transform, filter or containment. One did, so the drawer was laid out
  // inside the page column instead: it began below the top bar rather than at
  // the top of the screen, ran off the bottom of the window, and the scrollbar
  // it showed was scrolling a box taller than the screen — you could not reach
  // the end of a long concept however far you scrolled. The same `z-50` also
  // stopped winning against the `z-30` top bar, because an ancestor that
  // establishes a containing block establishes a stacking context too, so the
  // two were never being compared with each other.
  //
  // `animate-fade-up` is the likely culprit and not the only possible one: it
  // ends at `translateY(0)` under `fill-mode: both`, and an IDENTITY transform
  // creates a containing block exactly as a real one does — so the property
  // holds forever after the animation visibly finishes. Portalling fixes the
  // whole class rather than the one ancestor, which matters because any future
  // wrapper with a transform would silently reintroduce it.
  return createPortal(
    <div className={cx('fixed inset-0 z-50 flex justify-end', !scrim && 'pointer-events-none')}>
      <div
        className={cx(
          'absolute inset-0',
          scrim ? 'bg-ink-900/20 backdrop-blur-[2px]' : 'pointer-events-none',
        )}
        onClick={scrim ? onClose : undefined}
      />
      {/* THE FRAME DOES NOT SCROLL; THE BODY BELOW DOES.
          This was one element doing both jobs — `flex flex-col overflow-y-auto`
          with a `sticky` header inside it. That combination is fragile: the
          header participates in the scroll it is trying to pin itself against,
          and any flex child that will not shrink stops the container ever
          overflowing, so the scrollbar never appears and long content is simply
          cut off. The schema on a wide table is exactly that content.
          Split in two instead: the aside is a fixed-height column, and the body
          is one child that owns the scroll. `min-h-0` is the load-bearing half
          of that — a flex child defaults to `min-height:auto` and refuses to
          shrink below its content, which is precisely how an `overflow-y-auto`
          ends up never activating. */}
      <aside className="pointer-events-auto relative flex h-full w-full max-w-[560px] flex-col overflow-hidden border-l border-ink-900/10 bg-paper shadow-overlay">
        <div className="flex shrink-0 items-start justify-between gap-3 border-b border-ink-900/[0.07] bg-paper px-5 py-4">
          <div className="min-w-0">
            <div className="font-mono text-[10.5px] text-ink-400">{path}</div>
            <h3 className="mt-0.5 truncate font-serif text-[19px] text-ink-900">{data?.title ?? '—'}</h3>
          </div>
          <div className="flex shrink-0 items-center gap-1">
            {/* The drawer summarises; the page is the concept's permanent
                address. Every mention anywhere should be able to end there. */}
            <Link
              to={
                productId
                  ? `/products/${productId}/concepts/${path}`
                  : `/lakes/${lakeId}/concepts/${path}`
              }
              onClick={onClose}
              className="btn btn-ghost !px-2 !py-1.5 text-[11.5px] font-medium"
            >
              Open full page
            </Link>
            <button onClick={onClose} className="btn btn-ghost !p-1.5">
              <X size={16} />
            </button>
          </div>
        </div>

        <div className="panel-scroll min-h-0 flex-1 overflow-y-auto">
        {loading && <Loading rows={5} />}
        {error && <div className="p-5"><ErrorNote error={error as HelixError} /></div>}

        {data && (
          <div className="space-y-5 p-5">
            <div className="flex flex-wrap gap-2">
              <Chip variant="brand">{data.type}</Chip>
              <Chip>{data.lifecycle}</Chip>
              <Chip title="Sensitivity decides masking — a pii field never reaches a model in plaintext.">
                {data.sensitivity}
              </Chip>
              {data.via_autopilot && (
                <Chip variant="light" title="Dual attribution — an AI-executed edit is never anonymous.">
                  via Autopilot
                </Chip>
              )}
            </div>

            {/* The Business Graph — what this concept relates to, grouped by
                predicate. Placed above the trust panels because "what is this
                connected to" is the question people open a concept to answer;
                the trust surface is what they check once they have found it. */}
            {data.id && (
              <div>
                <div className="flex items-center justify-between pb-1.5">
                  <span className="text-[10px] font-semibold uppercase tracking-wide text-ink-400">
                    Business Graph
                  </span>
                  <button
                    onClick={() => setExpanded(true)}
                    className="btn btn-ghost !px-2 !py-1 !text-[11px]"
                    title="Open this graph over the page"
                  >
                    <Maximize2 size={12} /> Expand
                  </button>
                </div>
                <BusinessGraph
                  lakeId={lakeId}
                  conceptId={data.id}
                  title={data.title}
                  height={300}
                  // The drawer scrolls, so the wheel belongs to the drawer.
                  // Zoom is on the canvas buttons and in the expanded view.
                  zoomOnWheel={false}
                  // Without this the canvas walks the lake's shared layer and
                  // draws nothing for a product-owned concept — directly above
                  // the "EDGES · N" list that proves the edges exist.
                  productId={productId}
                />
              </div>
            )}

            {/* The anti-definition renders ABOVE the definition — a reader who
                has absorbed the wrong one is harder to correct. */}
            {(data.not ?? []).length > 0 && (
              <div className="rounded-xl border border-danger/25 bg-danger/[0.05] p-3.5">
                <div className="text-[10px] font-semibold uppercase tracking-wide text-danger">Not</div>
                {data.not.map((n: any, i: number) => (
                  <div key={i} className="mt-1.5">
                    <div className="text-[13px] font-semibold text-ink-900">Not {n.term}</div>
                    {n.why && <p className="mt-0.5 text-[12px] leading-relaxed text-ink-600">{n.why}</p>}
                    {n.instead && <p className="mt-1 text-[11.5px] text-ink-500">→ {n.instead}</p>}
                  </div>
                ))}
              </div>
            )}

            {data.description && (
              <div>
                <div className="text-[10px] font-semibold uppercase tracking-wide text-ink-400">Definition</div>
                <p className="mt-1 text-[13px] leading-relaxed text-ink-700">{data.description}</p>
              </div>
            )}

            {data.body && (
              <div>
                <div className="text-[10px] font-semibold uppercase tracking-wide text-ink-400">Body</div>
                {/* It was a `pre`, so a body written in markdown — which is how
                    every synthesised concept is written — showed its `##` and
                    its `-` as literal characters. */}
                <div className="mt-1 rounded-lg bg-paper-100 p-3">
                  <Markdown source={data.body} showToggle={false} />
                </div>
              </div>
            )}

            <div>
              <div className="mb-1.5 flex items-center justify-between">
                <span className="text-[10px] font-semibold uppercase tracking-wide text-ink-400">
                  Edges · {data.edges?.length ?? 0}
                </span>
                <button
                  className="btn btn-light !px-2.5 !py-1 !text-[11px]"
                  onClick={() => api.impact(lakeId, [data.id]).then(setImpact)}
                >
                  <Radar size={12} /> Blast radius
                </button>
              </div>
              <ul className="space-y-1">
                {(data.edges ?? []).map((e: any, i: number) => (
                  <li key={i} className="flex items-center gap-2 rounded-lg bg-paper-50 px-2.5 py-1.5 text-[11.5px]">
                    <span
                      className="h-2 w-2 shrink-0 rounded-full"
                      style={{ background: FAMILY_COLOR[e.family] ?? '#bdc2c9' }}
                    />
                    <span className="font-mono text-ink-500">{e.direction === 'out' ? '→' : '←'}</span>
                    <span className="font-semibold text-brand-600">{e.edge_type}</span>
                    <span className="truncate text-ink-600">{e.other_title ?? e.other_path}</span>
                    {e.state === 'proposed' && (
                      <span className="ml-auto shrink-0 text-[10px] font-semibold text-warn" title={e.explanation}>
                        proposed
                      </span>
                    )}
                  </li>
                ))}
              </ul>
            </div>

            {impact && (
              <div className="rounded-xl border border-ink-900/[0.07] bg-paper-50 p-3.5">
                <div className="text-[10px] font-semibold uppercase tracking-wide text-ink-400">
                  What breaks if this changes
                </div>
                <div className="mt-1.5 text-[12.5px] text-ink-700">
                  {impact.total} affected concept(s), max depth {impact.max_depth_reached}.
                </div>
                <p className="mt-1 text-[10.5px] leading-snug text-ink-400">
                  Deliberately unbounded, unlike retrieval. A real chain runs column → metric → rule
                  → product → dashboard → agent; stopping at three would report this as safe.
                </p>
              </div>
            )}

            {(data.revisions ?? []).length > 0 && (
              <div>
                <div className="text-[10px] font-semibold uppercase tracking-wide text-ink-400">History</div>
                <ul className="mt-1 space-y-1">
                  {data.revisions.slice(0, 6).map((r: any) => (
                    <li key={r.revision_no} className="flex items-center gap-2 text-[11.5px] text-ink-500">
                      <span className="font-mono">v{r.revision_no}</span>
                      <span className="font-mono text-ink-300">{r.content_hash}</span>
                      {r.via_autopilot && <span className="text-[10px] text-brand-600">via Autopilot</span>}
                    </li>
                  ))}
                </ul>
                <p className="mt-1.5 text-[10.5px] leading-snug text-ink-400">
                  Superseded rows are retained, never overwritten — which is what lets a frozen
                  version read the graph exactly as it stood at freeze.
                </p>
              </div>
            )}
          </div>
        )}
        </div>
      </aside>

      {/* THE EXPANDED GRAPH.
          A sibling of the drawer rather than a child of it, so it is not
          clipped by the drawer's 560px column or its scroll container — the
          request was to see the graph on the whole page, and a child of a
          scrolling 560px panel cannot be that however it is styled. */}
      {expanded && data?.id && (
        <div className="pointer-events-auto absolute inset-0 z-10 flex flex-col bg-paper">
          <div className="flex items-center justify-between border-b border-ink-900/[0.07] px-5 py-3">
            <div className="min-w-0">
              <div className="text-[10px] font-semibold uppercase tracking-wide text-ink-400">
                Business Graph
              </div>
              <h3 className="truncate font-serif text-[19px] text-ink-900">{data.title}</h3>
            </div>
            <button onClick={() => setExpanded(false)} className="btn btn-ghost !p-1.5">
              <X size={16} />
            </button>
          </div>
          <div className="min-h-0 flex-1 p-4">
            <BusinessGraph
              lakeId={lakeId}
              conceptId={data.id}
              title={data.title}
              // Nothing scrolls here, so the wheel is the graph's again.
              height={Math.max(360, window.innerHeight - 130)}
              productId={productId}
            />
          </div>
        </div>
      )}
    </div>,
    document.body,
  )
}

function truncate(s: string, n: number) {
  return s.length > n ? `${s.slice(0, n - 1)}…` : s
}

import { useMemo, useState } from 'react'
import { useNavigate, useOutletContext } from 'react-router-dom'
import { Boxes, Map as MapIcon, Route } from 'lucide-react'
import { api, useApi, type HelixError } from '../../lib/api'
import { Chip, ErrorNote, Loading, Segmented, cx } from '../../components/ui'
import { TechnicalFlow } from '../../components/canvas/TechnicalFlow'
import { BusinessLens } from '../../components/canvas/BusinessLens'
import { Graph3D } from '../../components/canvas/Graph3D'
import { ConceptDrawer } from '../lake/TabGraph'

/**
 * The product's graph — **three graphs sharing one store**, not one graph.
 *
 * The previous control offered "Business" and "Technical", and both words were
 * doing the wrong job: they named the RENDERER (a hub-and-spoke walk versus a
 * whole-canvas map), not the CONTENT. So choosing "Business" still drew source
 * tables joined by foreign keys, because that is what the graph held — which is
 * exactly the complaint that started this work: a business graph showing
 * `references` and `referenced by`, between tables.
 *
 * The two axes are now separate and both are honest:
 *
 * * **Layer** — what you are looking at. The organisation (entities and the
 *   domain verbs between them), its meaning (glossary, metrics, rules and what
 *   they govern), or the estate (tables, documents, foreign keys). These are
 *   classified on the server from node type and edge family, so a verb
 *   registered next week lands in the right layer with no change here.
 * * **View** — how it is drawn. `Walk` follows one concept's relationships a hop
 *   at a time and is how you read a model you do not know; `Map` shows the whole
 *   slice at once and is how you judge its shape.
 *
 * The counts sit on the switcher deliberately. An empty business layer is a real
 * and important finding — it means nothing has modelled this estate yet — and it
 * must not look like a broken screen.
 */
type Layer = 'business' | 'semantic' | 'context' | 'technical' | 'all'

const LAYER_COPY: Record<Layer, { label: string; blurb: string }> = {
  business: {
    label: 'Business',
    blurb:
      'What the organisation is: its entities and the verbs between them, in its own words. Every arrow here is a statement somebody agreed to.',
  },
  semantic: {
    label: 'Meaning',
    blurb:
      'What things mean and what must be true — glossary terms, metrics and business rules, and the concepts they govern.',
  },
  context: {
    label: 'Context',
    blurb:
      'What the organisation has DECIDED about all of it — policies and guardrails approved from real documents, each cited to the sentence it came from and linked to what it governs. Authored in the Context Studio.',
  },
  technical: {
    label: 'Technical',
    blurb:
      'The estate underneath: source tables, documents, declared foreign keys, and the grounding edges that tie meaning back to a column.',
  },
  all: {
    label: 'Everything',
    blurb:
      'Every layer at once. Honest, and usually crowded — the technical layer outnumbers the others by a wide margin.',
  },
}

/** Which renderers the toolbar offers. See the note at its call site. */
const VISIBLE_VIEWS = new Set(['space'])

export function ProductGraph() {
  const { productId, lakeId } = useOutletContext<any>()
  const navigate = useNavigate()
  //: How far back "changed" means. It reaches the SERVER, not a client-side
  //: filter: the change events are not in the graph payload, they are joined to
  //: it, and joining fewer of them is cheaper than shipping all of them.
  const [changedWithin, setChangedWithin] = useState<'24h' | '7d' | '30d' | '90d' | 'all'>('7d')

  const { data, error, loading, reload } = useApi<any>(
    () =>
      api.productGraph(
        productId,
        changedWithin === 'all' ? undefined : { changed_within: changedWithin },
      ),
    [productId, changedWithin],
  )
  const [selected, setSelected] = useState<string | null>(null)
  const [onlyOwn, setOnlyOwn] = useState(false)
  //: NODE TYPES TO LEAVE OUT. Subtractive on purpose.
  //:
  //: The layer switcher is one-or-everything, and "everything" is dominated by
  //: the technical layer — so the only way to see the business layer WITH the
  //: documents that evidence it was to pick "Everything" and read past a few
  //: hundred columns. An exclusion set composes with the layer instead of
  //: replacing it: keep everything, drop the two types that are drowning it.
  //:
  //: Empty by default, because a filter that hides things before anybody asked
  //: makes a graph look smaller than it is.
  const [excluded, setExcluded] = useState<Set<string>>(new Set())
  //: EVERYTHING, not one layer. Opening on a single layer hides the other three
  //: and reads as a product that only modelled that one — the context layer in
  //: particular would never be seen by somebody who did not know to look for
  //: it. Crowded is the honest first impression; the switcher is right there.
  const [layer, setLayer] = useState<Layer>('all')
  //: Three renderers over ONE graph. The flat views answer "what is connected
  //: to this one thing"; the 3D view answers "what shape is the whole product".
  //: Neither is a worse version of the other, so this is a toggle rather than a
  //: migration — but the SHAPE is the first question, so it opens there.
  const [view, setView] = useState<'walk' | 'map' | 'space'>('space')
  const [rendering, setRendering] = useState(false)
  const [renderError, setRenderError] = useState<HelixError | null>(null)

  async function render() {
    setRendering(true)
    setRenderError(null)
    try {
      await api.renderProjection(lakeId, productId)
      reload()
    } catch (e) {
      setRenderError(e as HelixError)
    } finally {
      setRendering(false)
    }
  }

  const allNodes: any[] = data?.nodes ?? []
  const allEdges: any[] = data?.edges ?? []
  const counts = data?.layer_counts ?? {}

  /** Layer, then the product overlay, then excluded types, then containment. */
  const { nodes, edges, tally } = useMemo(() => {
    let ns = allNodes
    if (layer !== 'all') ns = ns.filter((n) => n.semantic_layer === layer)
    if (onlyOwn) ns = ns.filter((n) => n.layer === 'product')

    // Counted BEFORE the exclusion is applied, so the numbers on the chips do
    // not move as you toggle them. A count that changes when you click a
    // different chip cannot be used to decide what to drop next.
    const counted = new Map<string, number>()
    for (const n of ns) {
      const k = n.type || 'Concept'
      counted.set(k, (counted.get(k) ?? 0) + 1)
    }
    const tally = [...counted.entries()].sort((a, b) => b[1] - a[1])

    if (excluded.size) ns = ns.filter((n) => !excluded.has(n.type || 'Concept'))
    const visible = new Set(ns.map((n) => n.id))
    // An edge survives only if BOTH ends did. Drawing a half-edge into a node
    // the filter removed is how a filtered graph starts asserting relationships
    // to things that are not on the screen.
    const es = allEdges.filter(
      (e) =>
        visible.has(e.from) &&
        visible.has(e.to) &&
        (layer === 'all' || e.semantic_layer === layer),
    )
    return { nodes: ns, edges: es, tally }
  }, [allNodes, allEdges, layer, onlyOwn, excluded])

  const selectedNode = nodes.find((n) => n.id === selected) ?? null
  // An empty canvas has two causes and they need different words. "This layer
  // holds nothing" is a finding about the product; "you hid all of it" is a
  // finding about the filter, and showing the first for the second reports a
  // modelled layer as unmodelled.
  const empty = nodes.length === 0
  const emptiedByFilter = empty && excluded.size > 0

  return (
    <div className="space-y-5">
      {/* NO HEADING, AND NO SECOND CARD. This component is only ever rendered
          inside the Atlas's graph face — never routed on its own — under a
          Section already titled "The concept graph". Its own `Section` stacked
          a second title and a second blurb directly beneath the first, and left
          the reader to work out that "Product graph" and "The concept graph"
          were the same thing.
          A plain wrapper rather than a title-less `Section`: that component
          renders its header strip unconditionally, so an empty title leaves a
          bordered grey bar. The Atlas panel around this is already the frame,
          and a card inside a card was the other half of the clash. */}
      <div>
        {loading && <Loading rows={4} />}
        {error && (
          <div className="p-5">
            <ErrorNote error={error} />
          </div>
        )}

        {/* The projection's own account of itself. Never rendered, stale and
            current are three different states, and only the server knows
            which — so it says so here instead of the canvas guessing. */}
        {data && data.rendered === false && (
          <div className="m-3 rounded-xl border border-warn/30 bg-warn/[0.06] p-4">
            <div className="text-[12.5px] font-semibold text-ink-900">
              This product's concepts are compiled — its projection was never rendered.
            </div>
            <p className="mt-1 max-w-[80ch] text-[11.5px] leading-relaxed text-ink-600">
              {data.note}
            </p>
            {renderError && <div className="mt-2"><ErrorNote error={renderError} /></div>}
            <button
              onClick={render}
              disabled={rendering}
              className="btn-brand mt-3 rounded-lg px-3.5 py-1.5 text-[12px] font-semibold disabled:opacity-50"
            >
              {rendering ? 'Rendering…' : 'Render it now'}
            </button>
            <span className="ml-2 text-[11px] text-ink-500">
              Seconds, not minutes — it re-serialises what is already stored.
            </span>
          </div>
        )}

        {/* THE BUTTON IS THE MESSAGE.
            This banner carried the server's `note` — "Read from the Google Open
            Knowledge Format + pgvector projection. It is STALE — the concepts
            have moved since it was rendered; render again to refresh." Three
            sentences of internal architecture to say one thing a person can act
            on, and the act itself was a quiet grey button at the far end of it.
            The banner still appears ONLY when the projection is stale, so its
            presence is the whole signal; what it needed was emphasis on the
            action, not an explanation of the storage format. `data.note` is
            still returned and still correct — it is simply not the copy for
            this surface. */}
        {data && data.rendered !== false && data.stale && (
          /* NO BANNER AROUND IT. The warn-tinted panel was carrying a message
             that is gone, so all it framed was a button — a coloured box whose
             only content already announces itself. The pulse is the signal now. */
          <div className="mx-3 mt-3 flex flex-wrap items-center gap-3">
            <button
              onClick={render}
              disabled={rendering}
              /* `hx-attention` pulses a ring outward while the projection is
                 stale. Dropped while rendering: a control that is already
                 working does not also need to ask to be pressed. */
              className={cx(
                'btn-brand rounded-lg px-4 py-2 text-[12.5px] font-semibold disabled:opacity-50',
                !rendering && 'hx-attention',
              )}
            >
              {rendering ? 'Rendering…' : 'Refresh the Graph Projection'}
            </button>
            {renderError && <ErrorNote error={renderError} />}
          </div>
        )}

        {data && (
          <div className="space-y-3 p-3">
            <div className="flex flex-wrap items-center gap-2">
              <Segmented
                ariaLabel="Semantic layer"
                value={layer}
                onChange={(v) => {
                  setLayer(v as Layer)
                  setSelected(null)
                }}
                options={(['business', 'semantic', 'context', 'technical', 'all'] as Layer[]).map((k) => ({
                  value: k,
                  label:
                    k === 'all'
                      ? LAYER_COPY[k].label
                      : `${LAYER_COPY[k].label} · ${counts?.[k]?.nodes ?? 0}`,
                }))}
              />

              {/* Renderer, not content. Small on purpose — it is the second
                  question a reader has, never the first. */}
              <div className="inline-flex overflow-hidden rounded-lg border border-ink-900/[0.12]">
                {/* WALK AND MAP ARE HIDDEN, NOT DELETED. Their entries stay in
                    this list and their render branches below are untouched —
                    dropping either key from `VISIBLE_VIEWS` brings the button
                    back exactly as it was. The default was already `space`, so
                    nothing has to change to keep the canvas working. */}
                {([
                  { k: 'walk', icon: <Route size={12} />, label: 'Walk' },
                  { k: 'map', icon: <MapIcon size={12} />, label: 'Map' },
                  { k: 'space', icon: <Boxes size={12} />, label: '3D' },
                ] as const).filter((o) => VISIBLE_VIEWS.has(o.k)).map((o) => (
                  <button
                    key={o.k}
                    type="button"
                    onClick={() => setView(o.k)}
                    aria-pressed={view === o.k}
                    className={cx(
                      'inline-flex items-center gap-1.5 px-2.5 py-1 text-[11.5px] transition',
                      view === o.k
                        ? 'bg-ink-900/[0.06] font-semibold text-ink-900'
                        : 'text-ink-500 hover:text-ink-800',
                    )}
                  >
                    {o.icon}
                    {o.label}
                  </button>
                ))}
              </div>

              <label className="ml-auto flex cursor-pointer items-center gap-2 text-[12px] text-ink-600">
                <input
                  type="checkbox"
                  checked={onlyOwn}
                  onChange={(e) => {
                    setOnlyOwn(e.target.checked)
                    setSelected(null)
                  }}
                  className="accent-brand-500"
                />
                Own layer only
                <span className="font-mono text-ink-400">
                  {allNodes.filter((n) => n.layer === 'product').length}/{allNodes.length}
                </span>
              </label>
            </div>

            {/* WHAT TO LEAVE OUT.
                Below the layer switcher rather than beside it, because it
                refines that choice instead of competing with it. Only shown
                when there is more than one type to distinguish — a single-type
                slice has nothing to exclude and the row would be noise. */}
            {tally.length > 1 && (
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="text-[10px] font-semibold uppercase tracking-wide text-ink-400">
                  Hide
                </span>
                {tally.map(([type, n]) => {
                  const off = excluded.has(type)
                  return (
                    <button
                      key={type}
                      type="button"
                      onClick={() => {
                        setExcluded((prev) => {
                          const next = new Set(prev)
                          if (!next.delete(type)) next.add(type)
                          return next
                        })
                        setSelected(null)
                      }}
                      aria-pressed={off}
                      className={cx(
                        'inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] transition',
                        off
                          ? 'border-ink-900/[0.12] bg-ink-900/[0.05] text-ink-400 line-through'
                          : 'border-ink-900/[0.12] text-ink-600 hover:text-ink-900',
                      )}
                    >
                      {type}
                      <span className="font-mono text-[10px] text-ink-400">{n}</span>
                    </button>
                  )
                })}
                {excluded.size > 0 && (
                  <button
                    type="button"
                    onClick={() => {
                      setExcluded(new Set())
                      setSelected(null)
                    }}
                    className="ml-1 text-[11px] text-brand-600 hover:underline"
                  >
                    Show all
                  </button>
                )}
              </div>
            )}

            {emptiedByFilter ? (
              <div className="flex h-[240px] flex-col items-center justify-center gap-2 rounded-2xl border border-ink-900/[0.07] bg-paper-50">
                <div className="text-[13px] text-ink-600">Every type in this layer is hidden.</div>
                <button
                  onClick={() => setExcluded(new Set())}
                  className="btn btn-light !px-3 !py-1.5 !text-[12px]"
                >
                  Show all
                </button>
              </div>
            ) : empty ? (
              <EmptyLayer layer={layer} counts={counts} onSwitch={setLayer} />
            ) : view === 'walk' ? (
              <BusinessLens
                lakeId={lakeId}
                nodes={nodes}
                edges={edges}
                height={600}
                productId={productId}
                onOpen={(path) => navigate(`/products/${productId}/concepts/${path}`)}
              />
            ) : view === 'space' ? (
              <Graph3D
                nodes={nodes}
                edges={edges}
                selected={selected}
                onSelect={setSelected}
                height={640}
                changes={data?.changes}
                changedWithin={changedWithin}
                onChangedWithin={setChangedWithin}
              />
            ) : (
              <TechnicalFlow
                nodes={nodes}
                edges={edges}
                selected={selected}
                onSelect={setSelected}
                onOpen={(path) => navigate(`/products/${productId}/concepts/${path}`)}
                height={640}
              />
            )}
          </div>
        )}
      </div>

      {selectedNode && (
        <ConceptDrawer
          lakeId={lakeId}
          productId={productId}
          path={selectedNode.path}
          onClose={() => setSelected(null)}
          // NO SCRIM OVER THE 3D VIEW. In `space` the graph is what the reader
          // is looking at and the drawer is the annotation — washing the canvas
          // and swallowing its pointer events makes a click read as "everything
          // went dark and a panel appeared", which is the opposite of showing
          // the node's neighbourhood. The 2D views keep today's modal feel.
          scrim={view !== 'space'}
        />
      )}
    </div>
  )
}

/**
 * An empty layer, explained rather than shrugged at.
 *
 * "No nodes" is true and useless. The reader needs to know *which* layer is
 * empty, *why* that happens, and that the other two may not be — an empty
 * business layer beside a technical layer holding ninety tables is a specific,
 * fixable diagnosis, and it is the one most products in this state actually
 * have.
 */
function EmptyLayer({
  layer,
  counts,
  onSwitch,
}: {
  layer: Layer
  counts: Record<string, { nodes: number; edges: number }>
  onSwitch: (l: Layer) => void
}) {
  const why: Record<Layer, string> = {
    business:
      'Nothing has modelled this estate into business entities yet. Build the model on the Semantic Model tab: it reads the schema and the documents, proposes entities and the verbs between them, and you decide what lands.',
    semantic:
      'No glossary terms, metrics or business rules are in this product yet. They come from your documents — the Semantic Model tab drafts them with the sentence each one was taken from.',
    context:
      'Nothing governs this product yet. Upload a policy in the Context Studio, approve what the readers propose, then re-sync — approved instructions land here as nodes linked to what they govern.',
    technical:
      'No source tables or documents are bound to this product. Bind sources on the Sources tab, then compile.',
    all: 'This product holds no concepts at all yet. Compile it, then build the model.',
  }
  const elsewhere = (['business', 'semantic', 'context', 'technical'] as Layer[]).filter(
    (k) => k !== layer && (counts?.[k]?.nodes ?? 0) > 0,
  )
  return (
    <div className="grid place-items-center rounded-xl border border-dashed border-ink-900/[0.14] p-10 text-center">
      <div className="max-w-[52ch]">
        <div className="text-[13px] font-semibold text-ink-800">
          The {LAYER_COPY[layer].label.toLowerCase()} layer is empty
        </div>
        <p className="mt-1.5 text-[11.5px] leading-relaxed text-ink-500">{why[layer]}</p>
        {elsewhere.length > 0 && (
          <div className="mt-3 flex flex-wrap items-center justify-center gap-2">
            <span className="text-[11px] text-ink-400">Not empty:</span>
            {elsewhere.map((k) => (
              <button key={k} type="button" onClick={() => onSwitch(k)}>
                <Chip>
                  {LAYER_COPY[k].label} · {counts[k].nodes}
                </Chip>
              </button>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}

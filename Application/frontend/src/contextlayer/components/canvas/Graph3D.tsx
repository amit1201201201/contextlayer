import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import ForceGraph3D from 'react-force-graph-3d'
import SpriteText from 'three-spritetext'
import { Maximize2, Minimize2, Moon, RotateCcw, Search, Sun, Tag, Type } from 'lucide-react'
import { cx } from '../../components/ui'

/**
 * The concept graph in three dimensions.
 *
 * **Why a second renderer rather than a replacement.** The flat views answer
 * "what is connected to this one thing" — a walk outward from a starting node,
 * read left to right. That is the right shape for tracing a single lineage and
 * the wrong shape for the question this view answers: *what does the whole
 * product look like, and where are its clusters?* Ninety nodes and eighty-eight
 * edges laid out in a plane become a wall of boxes and orthogonal lines; the
 * same graph in space separates into the communities the force layout finds,
 * and the density that was noise becomes the signal.
 *
 * Both stay. A toggle, not a migration — neither view is a worse version of the
 * other, and replacing one with the other would lose a real capability.
 *
 * **The stack is the one the reference project uses** — Three.js + d3-force via
 * `3d-force-graph` — reached through `react-force-graph-3d`, its React binding
 * by the same author. The reference is a standalone vanilla-JS app with its own
 * Express server; vendoring it would have meant a second application inside a
 * React one, and rewriting it into React anyway. Using the library it is built
 * on gets the same rendering with none of that.
 */

/** What the Helix graph API returns. `from`/`to`, not `source`/`target`. */
export interface GraphNode {
  id: string
  title?: string
  path?: string
  type?: string
  layer?: string
  semantic_layer?: string
  sensitivity?: string
  /**
   * What Pulse last saw change at the SOURCE behind this node.
   *
   * Two clocks, and they answer different questions. `observed_at` is when the
   * change happened in the source; `captured_at` is when Pulse saw it. They are
   * usually minutes apart and occasionally days — and the gap between them is
   * exactly how long the product was answering from stale ground.
   *
   * `observed_at` is null for a schema change, which is detected by comparing
   * two captures and therefore has no moment of its own.
   */
  source_change?: {
    kind?: string
    op?: string
    observed_at?: string | null
    captured_at?: string | null
  }
  /**
   * That Pulse RE-DERIVED this concept because something upstream moved.
   *
   * A different fact from `source_change`, with a different clock: the source
   * is where the change entered, this is where the product responded to it.
   * On the sample data `orders` moved at 20:42 and five concepts were
   * re-derived at 21:00 — eighteen minutes in which the product was answering
   * from ground that had shifted. Collapsing the two into one colour would
   * throw that interval away.
   */
  derived_change?: {
    trigger?: string
    derived_at?: string | null
  }
  /**
   * When the MEANING moved — a third clock, and the one a steward asks about.
   *
   * `recorded_from` is record time: when the Lake came to believe this
   * revision. `effective_from` is valid time: when it became true in the
   * business — a DATE, because a policy takes effect on the 1st of April and
   * not at 09:14:22, and null on most concepts because most meaning has no
   * commencement date.
   */
  meaning_changed?: {
    recorded_from?: string | null
    effective_from?: string | null
  }
}
export interface GraphEdge {
  from: string
  to: string
  /**
   * When the link was asserted, and when it was agreed to.
   *
   * Two stamps because `accept_edge` promotes a proposal with an in-place
   * UPDATE rather than a supersede-and-insert, so `recorded_from` never moves
   * off the moment of assertion. Without `accepted_at` the proposed ->
   * accepted transition leaves no trace at all — and 130 live edges on this
   * deployment are still proposals.
   */
  link_changed?: {
    asserted_at?: string | null
    accepted_at?: string | null
  }
  label?: string
  inverse_label?: string
  edge_type?: string
  family?: string
  is_bridge?: boolean
  semantic_layer?: string
  state?: string
}

/**
 * Colour carries the SEMANTIC LAYER, because that is the distinction the
 * product is organised around and the one a reader is usually asking about.
 *
 * Not sensitivity: a graph coloured by sensitivity looks like a risk report and
 * answers a question nobody opened this screen to ask. Not node type either —
 * there are too many for colour to stay legible, and type is already on the
 * label.
 */
const LAYER_COLOR: Record<string, string> = {
  business: '#D04A02', // PwC orange — the layer people actually talk in
  semantic: '#2D7FF9',
  // Approved policy and guardrails. Deliberately the one warning-coloured layer:
  // these are the nodes that REFUSE people, and a reader scanning the canvas
  // should be able to see where the enforcement is without opening anything.
  context: '#B45309',
  // PURPLE, NOT GREY. Grey reads as "disabled" or "not loaded" — the two things
  // this layer is not. It is the plumbing, and plumbing is a legitimate thing to
  // look at; a colour that says "ignore me" made a third of the graph look
  // broken. Chosen to sit away from both the orange business layer and the blue
  // semantic one so three layers are still separable at a glance.
  technical: '#7C5CE6',
}
const DEFAULT_COLOR = '#B0B7C3'

/**
 * Two themes, because a graph is looked at in two situations.
 *
 * LIGHT is the default here, which is the opposite of what a standalone graph
 * tool would choose. An unlit ground makes a coloured node read as emissive, and
 * that is why every graph tool ships dark first — but those tools own the whole
 * window. This canvas sits inside a warm, light application, where a black
 * rectangle in the middle of the page reads as something that failed to load.
 *
 * Dark stays one click away, for the situation light is bad at: a dim room, a
 * projector, or a screenshot going into a dark deck. It is also the better
 * renderer whenever the canvas is full screen.
 *
 * Every colour that touches the canvas is in here. A theme that changes the
 * background and leaves the labels white is worse than no theme at all.
 */
const THEME = {
  dark: {
    bg: '#0B1020',
    label: '#E2E8F0',
    labelDim: 'rgba(226,232,240,0.25)',
    edge: 'rgba(148,163,184,0.55)',
    // DIMMED, NOT DELETED. `three-forcegraph` multiplies every link colour by
    // its own `linkOpacity`, whose default is 0.2 — so an 0.10 alpha renders at
    // 0.02 and composites to a 3/255 delta against this background. The whole
    // edge structure vanished on click while the label sprites stayed lit, i.e.
    // text floating over nothing. 0.30 survives the 5x divide and still reads
    // as clearly secondary to a lit edge.
    edgeDim: 'rgba(148,163,184,0.30)',
    edgeLabel: 'rgba(226,232,240,0.75)',
    unlit: 'rgba(148,163,184,0.28)',
    dimNode: 'rgba(176,183,195,0.26)',
    // THE BRIGHTEST THING ON SCREEN, because the ground is dark.
    //
    // This was '#111827' on a '#0B1020' background — 1.07:1 contrast, and the
    // only selection cue the node itself carries. Clicking a node made it
    // disappear. The light theme below states the rule correctly and this is
    // its inverse, which is the half that was missed: on a light ground the
    // selected node must be the darkest thing, on a dark ground the lightest.
    selected: '#F8FAFC',
    chrome: 'bg-black/30 text-white/80 border-white/15',
    chromeActive: 'bg-paper/20 text-white',
    panel: 'bg-black/35 text-white/80',
  },
  light: {
    bg: '#F7F8FA',
    label: '#1F2937',
    labelDim: 'rgba(31,41,55,0.25)',
    edge: 'rgba(71,85,105,0.45)',
    edgeDim: 'rgba(71,85,105,0.30)',
    edgeLabel: 'rgba(31,41,55,0.72)',
    unlit: 'rgba(100,116,139,0.25)',
    dimNode: 'rgba(148,163,184,0.20)',
    // Near-black rather than white: on a light ground the SELECTED node has to
    // be the darkest thing on screen, not the lightest.
    selected: '#0F172A',
    chrome: 'bg-paper/70 text-ink-700 border-ink-900/15',
    chromeActive: 'bg-ink-900/10 text-ink-900',
    panel: 'bg-paper/75 text-ink-700',
  },
} as const
//: Amber rather than red: a source changing is news, not a fault.
//:
//: Two shades because there are two facts. The saturated one is WHERE THE
//: CHANGE ENTERED — a source Pulse watched move. The pale one is WHAT IT
//: REACHED — a concept Pulse re-derived in response. One colour for both would
//: answer "something here is stale" and lose "and this is where it came from",
//: which is the half a reader needs to act.
const CHANGED_COLOR = '#F2B705'
const DERIVED_COLOR = '#8B6F1F'

/** Bigger nodes for the layer a human reads first, not for degree. */
/** `null` stays null: a schema change has no observation moment, and
 *  printing "—" is honest where printing the capture time would not be. */
function fmt(iso?: string | null): string | null {
  if (!iso) return null
  const d = new Date(iso)
  return Number.isNaN(d.getTime())
    ? null
    : d.toLocaleString(undefined, {
        month: 'short',
        day: 'numeric',
        hour: '2-digit',
        minute: '2-digit',
      })
}

/** Bigger nodes for the layer a human reads first, not for degree. */
const LAYER_SIZE: Record<string, number> = { business: 9, semantic: 6, technical: 4 }

/**
 * A layer, as data rather than as a constant.
 *
 * This component grew up against the OKF product graph, whose layers are
 * `business` / `semantic` / `technical`, and it hardcoded that triple in three
 * places: the node colour, the node size, and the legend. The Neo4j context
 * graph draws the same shapes over a different vocabulary — entity type,
 * source, record — so the triple had to become a parameter.
 *
 * Omit `layers` and every existing caller behaves exactly as before: the maps
 * below are MERGED over the defaults rather than replacing them, so a layer the
 * caller does not mention (`context`, which is in `LAYER_COLOR` but was never
 * in the legend) keeps its colour instead of falling through to grey.
 */
export interface GraphLayer {
  key: string
  label: string
  color: string
  size?: number
}

/** The legend the OKF graph has always shown, as the default. */
const DEFAULT_LAYERS: GraphLayer[] = (['business', 'semantic', 'technical'] as const).map((k) => ({
  key: k,
  label: k,
  color: LAYER_COLOR[k],
  size: LAYER_SIZE[k],
}))

/**
 * A link end, as an id.
 *
 * **`source`/`target` do not stay strings.** The force engine REPLACES them
 * with the node objects it resolved them to, in place, on the same array this
 * component handed it. So a comparison written against the ids the data went in
 * with silently stops matching the moment the layout runs — and the symptom is
 * not an error, it is a neighbourhood of zero for every node, which reads as
 * "nothing is connected to this" rather than as a bug.
 */
const endId = (end: any): string => (end && typeof end === 'object' ? end.id : end)

/** Curvature per edge, so two edges never draw on the same line.
 *
 *  A straight edge A->B and another B->A occupy exactly the same pixels: the
 *  pair renders as one line carrying two arrowheads and two labels, which is
 *  what made the canvas look like the labels were printed over the graph.
 *  Parallel edges between one pair — two verbs for the same two things, which
 *  this estate has — collide the same way.
 *
 *  KEYED ON THE EDGE OBJECT, not on a composed string. `react-force-graph`
 *  hands the very same objects back to `linkCurvature`, so a `Map` keyed on
 *  identity needs no key scheme to get right, and an earlier attempt at one had
 *  the writer and the reader using different formats — every lookup missed and
 *  every edge stayed straight.
 *
 *  Built once per dataset: `linkCurvature` is called for every edge on every
 *  tick, and recomputing this at sixty frames a second turns a crowded graph
 *  into a stuttering one.
 */
function buildCurveMap(links: any[]): Map<any, number> {
  const byPair = new Map<string, any[]>()
  for (const l of links) {
    const a = endId(l.source)
    const b = endId(l.target)
    // UNORDERED: A->B and B->A are the pair that overlaps.
    const key = a < b ? `${a}|${b}` : `${b}|${a}`
    const bucket = byPair.get(key)
    if (bucket) bucket.push(l)
    else byPair.set(key, [l])
  }

  const out = new Map<any, number>()
  for (const bucket of byPair.values()) {
    // One edge between a pair stays straight. A graph where everything curves
    // is harder to read, not easier.
    if (bucket.length < 2) continue
    bucket.forEach((l, i) => {
      // Alternate sides so a reciprocal pair bows apart rather than together,
      // widening the arc as more edges share the pair.
      const side = i % 2 === 0 ? 1 : -1
      out.set(l, side * (0.14 + Math.floor(i / 2) * 0.1))
    })
  }
  return out
}

/** How far along each edge its label sits, as a fraction from source to target.
 *
 *  EVERY LABEL AT THE MIDPOINT IS ITS OWN COLLISION. Curvature already stops
 *  edges BETWEEN THE SAME PAIR from stacking, but it does nothing for the other
 *  case: a dozen edges converging on one hub. Their midpoints all land at
 *  roughly half the distance to that hub, so the labels form a tight ring
 *  around it and print over each other — which is the "grounded in" pile-up
 *  around a document node.
 *
 *  Sliding each label a little way along its own edge breaks that ring: two
 *  edges arriving from a similar direction now carry their names at different
 *  radii. The fractions stay near the middle, because a label pushed close to
 *  an endpoint stops reading as belonging to the edge and starts reading as
 *  belonging to the node.
 *
 *  DETERMINISTIC, AND KEYED ON THE EDGE OBJECT — same reasoning as
 *  `buildCurveMap`. A label that moved between frames would be worse than one
 *  that overlaps.
 */
const LABEL_TS = [0.5, 0.38, 0.62, 0.44, 0.56] as const

function buildLabelTMap(links: any[]): Map<any, number> {
  const out = new Map<any, number>()
  links.forEach((l, i) => out.set(l, LABEL_TS[i % LABEL_TS.length]))
  return out
}

type Window = '24h' | '7d' | '30d' | '90d' | 'all'

export function Graph3D({
  nodes,
  edges,
  selected,
  onSelect,
  height = 560,
  changes,
  changedWithin,
  onChangedWithin,
  layers,
}: {
  nodes: GraphNode[]
  edges: GraphEdge[]
  selected?: string | null
  onSelect?: (id: string | null) => void
  height?: number
  /** The server's own count for the window — the honest denominator. */
  changes?: { events?: number; nodes_touched?: number; since?: string | null }
  changedWithin?: Window
  onChangedWithin?: (w: Window) => void
  /** The layer vocabulary to colour, size and label by. See `GraphLayer`.
   *  Omitted, this is the OKF triple and nothing changes. */
  layers?: ReadonlyArray<GraphLayer>
}) {
  //: The layer vocabulary, resolved once. MERGED over the defaults, never
  //: replacing them: `LAYER_COLOR` carries a `context` layer that has never been
  //: in the legend, and a caller who names three layers must not silently strip
  //: the colour off a fourth.
  const palette = useMemo(() => layers ?? DEFAULT_LAYERS, [layers])
  //: Whether a Changes mode would have anything to say. `changes` is the
  //: count the server sends; the node scan is the fallback for a caller that
  //: ships change flags without that summary. With neither -- the Neo4j
  //: context graph, which has no change feed at all -- the toggle is hidden
  //: rather than offered and then painting every node unlit, which reads as a
  //: broken canvas rather than as an empty one.
  const hasChanges = useMemo(
    () =>
      !!changes ||
      nodes.some((n: any) => n.source_change || n.derived_change || n.meaning_changed),
    [changes, nodes],
  )
  const layerColor = useMemo(
    () => ({ ...LAYER_COLOR, ...Object.fromEntries(palette.map((l) => [l.key, l.color])) }),
    [palette],
  )
  const layerSize = useMemo(
    () => ({
      ...LAYER_SIZE,
      ...Object.fromEntries(palette.flatMap((l) => (l.size == null ? [] : [[l.key, l.size]]))),
    }),
    [palette],
  )

  const holder = useRef<HTMLDivElement | null>(null)
  const fg = useRef<any>(null)
  const [full, setFull] = useState(false)
  const [showEdgeLabels, setShowEdgeLabels] = useState(true)
  //: Node names, drawn in the scene. The reference project shows them and it is
  //: right to: a graph of unlabelled spheres is a picture of connectivity, not
  //: of meaning, and "what IS that node" should not require a hover.
  const [showNodeLabels, setShowNodeLabels] = useState(true)
  //: Colour can carry ONE meaning at a time. Structure (which layer a concept
  //: belongs to) is the default because it is the question most readers open
  //: with; Changes repaints the same graph by what has moved. A single view
  //: trying to show both would need two colour channels and have one.
  const [mode, setMode] = useState<'structure' | 'changes'>('structure')
  //: LIGHT, because this canvas does not own the window. Dark is the right
  //: default for a standalone graph tool — an unlit ground makes a coloured node
  //: read as emissive — but here it sits inside a warm, light application, and a
  //: black rectangle in the middle of one reads as something that failed to
  //: load. The toggle is in the corner for the projector case.
  const [theme, setTheme] = useState<'dark' | 'light'>('light')
  //: A node-TYPE filter, which is a different axis from the semantic layer the
  //: page already filters on: layer answers "which of the three readings", type
  //: answers "entities or rules or metrics". Both are useful and neither
  //: substitutes for the other.
  const [typeFilter, setTypeFilter] = useState<string>('all')
  //: Search HIGHLIGHTS rather than filters. Removing everything that does not
  //: match would answer "where is X" by deleting the context that makes the
  //: answer meaningful — the point of finding a node in a graph is seeing what
  //: it sits among.
  const [query, setQuery] = useState('')
  const T = THEME[theme]
  const framed = useRef(false)
  //: Flipped once the engine has resolved link ends from ids to node objects.
  const [settled, setSettled] = useState(0)
  const [size, setSize] = useState({ w: 800, h: height })

  // `react-force-graph` needs explicit pixel dimensions — it will not derive
  // them from a flex parent, and given none it renders at a default size that
  // ignores the container entirely.
  useEffect(() => {
    const el = holder.current
    if (!el) return
    const measure = () =>
      setSize({ w: el.clientWidth || 800, h: el.clientHeight || height })
    measure()
    const ro = new ResizeObserver(measure)
    ro.observe(el)
    return () => ro.disconnect()
  }, [height, full])

  // Fullscreen is the browser's, not a CSS class: a graph you want to fill the
  // laptop screen should escape the app chrome, and Escape should get you out
  // the way it does everywhere else.
  useEffect(() => {
    const onChange = () => setFull(Boolean(document.fullscreenElement))
    document.addEventListener('fullscreenchange', onChange)
    return () => document.removeEventListener('fullscreenchange', onChange)
  }, [])

  const toggleFull = useCallback(() => {
    if (document.fullscreenElement) void document.exitFullscreen()
    else void holder.current?.requestFullscreen?.()
  }, [])

  /**
   * `from`/`to` become `source`/`target`, and every edge is checked against the
   * nodes actually present.
   *
   * A link naming an absent node is not ignored by the force layout — it
   * INVENTS the node to satisfy the reference, so a filtered graph silently
   * grows unlabelled ghosts wherever an edge pointed outside the filter.
   */
  /** The node types present, with counts — the filter offers only what exists. */
  const types = useMemo(() => {
    const c = new Map<string, number>()
    for (const n of nodes) c.set(n.type || 'Concept', (c.get(n.type || 'Concept') ?? 0) + 1)
    return [...c.entries()].sort((a, b) => b[1] - a[1])
  }, [nodes])

  const graph = useMemo(() => {
    framed.current = false
    if (typeFilter === 'all') {
      const present = new Set(nodes.map((n) => n.id))
      return {
        nodes: nodes.map((n) => ({ ...n })),
        links: edges
          .filter((e) => present.has(e.from) && present.has(e.to))
          .map((e) => ({ ...e, source: e.from, target: e.to })),
      }
    }

    // THE FILTER NARROWS THE FOCUS, NOT THE CONTEXT.
    //
    // Every edge in a product graph runs between two DIFFERENT node types, so
    // dropping every other type took the far end of every relationship with it.
    // Filtering to `Document` drew six isolated dots and `0 edges` — over a
    // product whose documents carry FORTY-FIVE `grounded_in` edges from the
    // rules and terms that cite them. The picture said "unconnected" and a
    // footnote said otherwise; the picture won, and the reader believed it.
    //
    // So the chosen type is kept at full weight and its DIRECT NEIGHBOURS come
    // with it, dimmed. That is what filtering to a type asks for: show me
    // these, and what they are attached to.
    //
    // One hop, never two. Neighbours are context for the selection; pulling in
    // theirs in turn rebuilds the whole graph one filter at a time.
    const focus = new Set(
      nodes.filter((n) => (n.type || 'Concept') === typeFilter).map((n) => n.id),
    )
    const context = new Set<string>()
    for (const e of edges) {
      if (focus.has(e.from) && !focus.has(e.to)) context.add(e.to)
      else if (focus.has(e.to) && !focus.has(e.from)) context.add(e.from)
    }
    const present = new Set([...focus, ...context])
    return {
      nodes: nodes
        .filter((n) => present.has(n.id))
        .map((n) => ({ ...n, offFilter: !focus.has(n.id) })),
      links: edges
        .filter((e) => present.has(e.from) && present.has(e.to))
        .map((e) => ({ ...e, source: e.from, target: e.to })),
    }
  }, [nodes, edges, typeFilter])

  /** Which nodes the search matches. Empty query matches nothing, not everything. */
  //: Recomputed only when the rendered graph changes, never per frame.
  const curveMap = useMemo(() => buildCurveMap(graph.links ?? []), [graph])
  const labelTMap = useMemo(() => buildLabelTMap(graph.links ?? []), [graph])

  const matches = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return null
    const hit = new Set<string>()
    for (const n of graph.nodes as any[]) {
      if (
        String(n.title ?? '').toLowerCase().includes(q) ||
        String(n.path ?? '').toLowerCase().includes(q)
      )
        hit.add(n.id)
    }
    return hit
  }, [query, graph.nodes])

/** Everything one hop from the selected node, in either direction. */
function neighbourhoodOf(selected: string, links: any[]) {
  const nodeIds = new Set<string>([selected])
  const linkKeys = new Set<string>()
  for (const l of links) {
    const a = endId(l.source)
    const b = endId(l.target)
    if (a === selected || b === selected) {
      nodeIds.add(a)
      nodeIds.add(b)
      linkKeys.add(`${a}->${b}`)
    }
  }
  return { nodeIds, linkKeys }
}

  const neighbourhood = useMemo(
    () => (selected ? neighbourhoodOf(selected, graph.links) : null),
    // `settled` is in the deps on purpose: the link ends are only ids until the
    // engine resolves them, so a neighbourhood computed before that is empty.
    [selected, graph.links, settled],
  )

  // Edges dropped purely because the type filter removed an endpoint — the
  // difference between "this type has no relationships" and "its relationships
  // all point at types you have hidden".
  // How much context the filter pulled in. Reported instead of the old count of
  // what it had HIDDEN: nothing is hidden now, and a number describing an
  // absence was the footnote that lost to the picture.
  const contextCount = useMemo(
    () => (graph.nodes as any[]).filter((n) => n.offFilter).length,
    [graph.nodes],
  )

  const dim = (id: string) =>
    (Boolean(neighbourhood) && !neighbourhood!.nodeIds.has(id)) ||
    Boolean(matches && !matches.has(id))

  /** How many VISIBLE nodes carry a change — not the event count, which counts
   *  sources the current layer filter may have removed entirely. */
  const changed = useMemo(
    () => graph.nodes.filter((n: any) => n.source_change || n.derived_change).length,
    [graph.nodes],
  )
  const sourceLit = useMemo(
    () => graph.nodes.filter((n: any) => n.source_change).length,
    [graph.nodes],
  )

  const nodeColor = useCallback(
    (n: any) => {
      if (n.id === selected) return T.selected
      if (dim(n.id)) return T.dimNode
      // Context pulled in by the type filter: present so its relationships can
      // be drawn, quiet so the type actually chosen stays the subject.
      if (n.offFilter) return T.dimNode
      // Search dims the misses rather than hiding them — see `matches`.
      if (matches && !matches.has(n.id)) return T.dimNode
      if (mode === 'changes') {
        // NOT a gradient by age: with every source changing on one day a
        // gradient renders as a flat wash that looks like data and is not.
        if (n.source_change) return CHANGED_COLOR
        if (n.derived_change) return DERIVED_COLOR
        return T.unlit
      }
      return layerColor[n.semantic_layer] ?? DEFAULT_COLOR
    },
    [selected, neighbourhood, mode, matches, T, layerColor],
  )

  // Sprites keep the colour they were built with, so a theme or label change
  // has to re-invoke the accessors. `refresh()` does that in place.
  useEffect(() => {
    fg.current?.refresh?.()
  }, [theme, showNodeLabels, showEdgeLabels, mode])

  // **Layout density.** The defaults are tuned for small graphs and let a
  // disconnected node drift far enough that fitting the whole scene shrinks the
  // cluster everybody came to look at. A firmer charge and a bounded link
  // distance keep the communities legible without collapsing them into a ball.
  useEffect(() => {
    const g = fg.current
    if (!g) return
    g.d3Force('charge')?.strength(-140).distanceMax(400)
    g.d3Force('link')?.distance(55)
  }, [graph])

  // Fly to the node and frame it, so selecting from the list moves the camera
  // rather than leaving the reader to find the thing they just chose.
  //
  // ALONG THE CURRENT VIEW DIRECTION, not the ray from the world origin. The
  // old form placed the camera at `n * ratio`, which throws the reader's
  // orientation away — two nodes on opposite sides of the layout swing the view
  // 180° for what is meant to be a small move — and is numerically arbitrary
  // near the centroid, where `n/|n|` is noise. At the origin exactly it was
  // worse than arbitrary: `Math.hypot(0,0,0)` is 0, so `ratio` is Infinity,
  // `n.x * ratio` is NaN, and a THREE camera at NaN renders an empty canvas.
  // The old guard (`n.x == null`) does not catch x=0.
  useEffect(() => {
    const g = fg.current
    if (!selected || !g) return
    const n: any = graph.nodes.find((x) => x.id === selected)
    if (!n || n.x == null) return

    const cam = g.cameraPosition()
    let dx = cam.x - n.x
    let dy = cam.y - n.y
    let dz = (cam.z ?? 0) - (n.z || 0)
    let len = Math.hypot(dx, dy, dz)
    // Camera already on top of the node: pick any stable direction rather than
    // dividing by zero.
    if (!Number.isFinite(len) || len < 1e-6) {
      dx = 0; dy = 0; dz = 1; len = 1
    }
    const d = 150
    g.cameraPosition(
      { x: n.x + (dx / len) * d, y: n.y + (dy / len) * d, z: (n.z || 0) + (dz / len) * d },
      n,
      900,
    )
  }, [selected, graph.nodes])

  return (
    <div
      ref={holder}
      className={cx(
        'relative overflow-hidden rounded-xl border border-ink-900/[0.08]',
        full && 'rounded-none border-0',
      )}
      style={{ height: full ? '100vh' : height, background: T.bg }}
    >
      <ForceGraph3D
        ref={fg}
        width={size.w}
        height={size.h}
        graphData={graph}
        backgroundColor={T.bg}
        showNavInfo={false}
        nodeId="id"
        nodeLabel={(n: any) =>
          `<div style="font:12px system-ui;padding:2px 4px">
             <strong>${n.title ?? n.id}</strong><br/>
             <span style="opacity:.7">${n.type ?? ''} · ${n.semantic_layer ?? ''}</span><br/>
             <span style="opacity:.5;font-family:monospace">${n.path ?? ''}</span>
             ${
               n.source_change || n.derived_change
                 ? `<div style="margin-top:4px;padding-top:4px;border-top:1px solid rgba(255,255,255,.15)">
                      ${
                        n.source_change
                          ? `<strong style="color:#F2B705">${n.source_change.op ?? 'changed'}</strong>
                             <span style="opacity:.7"> · ${n.source_change.kind ?? ''}</span><br/>
                             <span style="opacity:.7">changed ${fmt(n.source_change.observed_at) ?? '—'}</span><br/>
                             <span style="opacity:.7">seen ${fmt(n.source_change.captured_at) ?? '—'}</span>`
                          : ''
                      }
                      ${
                        n.derived_change
                          ? `${n.source_change ? '<br/>' : ''}<strong style="color:#C9A227">re-derived</strong>
                             <span style="opacity:.7"> ${fmt(n.derived_change.derived_at) ?? '—'}</span>`
                          : ''
                      }
                    </div>`
                 : ''
             }
             ${
               n.meaning_changed?.recorded_from
                 ? `<div style="margin-top:4px;padding-top:4px;border-top:1px solid rgba(255,255,255,.15)">
                      <span style="opacity:.7">meaning recorded ${fmt(n.meaning_changed.recorded_from)}</span>
                      ${
                        n.meaning_changed.effective_from
                          ? `<br/><span style="opacity:.7">effective from ${n.meaning_changed.effective_from}</span>`
                          : ''
                      }
                    </div>`
                 : ''
             }
           </div>`
        }
        nodeColor={nodeColor}
        nodeVal={(n: any) =>
          // Half weight for context, so the filtered type reads as the
          // subject even where the context outnumbers it.
          (layerSize[n.semantic_layer] ?? 2.5) * (n.offFilter ? 0.45 : 1)
        }
        nodeOpacity={0.95}
        nodeResolution={12}
        nodeThreeObjectExtend
        nodeThreeObject={(n: any) => {
          if (!showNodeLabels) return null as any
          const sprite = new SpriteText(n.title ?? n.id)
          sprite.color = dim(n.id) ? T.labelDim : T.label
          sprite.textHeight = 4.5
          // Clear of the sphere, or the label sits inside the node it names.
          //
          // Cast: `SpriteText` extends `THREE.Sprite` and therefore HAS
          // `.position`, but its bundled types do not re-declare the inherited
          // members, so TypeScript cannot see it.
          ;(sprite as unknown as { position: { set(x: number, y: number, z: number): void } })
            .position.set(0, (layerSize[n.semantic_layer] ?? 4) + 5, 0)
          return sprite
        }}
        cooldownTicks={200}
        onEngineStop={() => {
          if (framed.current) return
          framed.current = true
          setSettled((n) => n + 1)
          window.setTimeout(() => fg.current?.zoomToFit(500, 30), 250)
        }}
        onNodeClick={(n: any) => onSelect?.(n.id === selected ? null : n.id)}
        onBackgroundClick={() => onSelect?.(null)}
        // THE RELATIONSHIP, on the edge. A graph whose edges are unlabelled
        // says two things are related and refuses to say how, which is the
        // half that carries the meaning.
        linkLabel={(l: any) => {
          const name = l.label ?? l.edge_type ?? ''
          const c = l.link_changed
          if (!c) return name
          // The two stamps, and the gap between them: an edge asserted in
          // March and accepted in August spent five months as somebody's
          // proposal, which is the interesting fact about it.
          const asserted = fmt(c.asserted_at)
          const accepted = fmt(c.accepted_at)
          return (
            `<div style="font:11px system-ui;padding:2px 4px">` +
            `<strong>${name}</strong>` +
            (asserted ? `<br/><span style="opacity:.7">asserted ${asserted}</span>` : '') +
            (accepted
              ? `<br/><span style="opacity:.7">accepted ${accepted}</span>`
              : `<br/><span style="opacity:.7;color:#F2B705">still proposed</span>`) +
            `</div>`
          )
        }}
        linkColor={(l: any) =>
          neighbourhood && !neighbourhood.linkKeys.has(`${endId(l.source)}->${endId(l.target)}`)
            ? T.edgeDim
            : l.is_bridge
              ? '#F2B705'
              : T.edge
        }
        // PROMOTED, not merely "everything else subtracted". A selection used to
        // leave the edges it was showcasing at exactly the colour and width they
        // already had, so the only visible change on click was that the rest got
        // darker — which reads as a blackout, not as a highlight.
        linkWidth={(l: any) =>
          neighbourhood && neighbourhood.linkKeys.has(`${endId(l.source)}->${endId(l.target)}`)
            ? (l.is_bridge ? 2.6 : 2.0)
            : l.is_bridge
              ? 1.4
              : 0.6
        }
        // CURVED WHERE TWO EDGES WOULD SHARE A LINE.
        //
        // A straight edge between A and B and another between B and A occupy
        // exactly the same pixels, so a reciprocal pair renders as one line with
        // two arrowheads and two labels stacked on it — which is what made the
        // canvas look like the labels were printed over the graph. Parallel
        // edges between the same pair (two verbs for one pair, which this
        // estate has) have the same problem.
        //
        // Curvature is assigned per PAIR, not per edge, so the two halves of a
        // reciprocal pair bow in opposite directions and every parallel edge
        // gets its own arc. Straight lines are kept for the common case: a
        // graph where everything curves is harder to read, not easier.
        linkCurvature={(l: any) => curveMap.get(l) ?? 0}
        linkDirectionalArrowLength={3.2}
        linkDirectionalArrowRelPos={1}
        linkDirectionalParticles={(l: any) =>
          neighbourhood && neighbourhood.linkKeys.has(`${endId(l.source)}->${endId(l.target)}`) ? 2 : 0
        }
        linkDirectionalParticleWidth={1.6}
        linkThreeObjectExtend
        linkThreeObject={(l: any) => {
          if (!showEdgeLabels) return null as any
          const text = l.label ?? l.edge_type ?? ''
          if (!text) return null as any
          const sprite = new SpriteText(text)
          // A RELATIONSHIP NAME MUST NOT OUTLIVE THE LINE IT NAMES.
          //
          // This was an unconditional `T.edgeLabel`, alone among the accessors
          // in ignoring the selection: `linkColor` dims, `linkDirectionalParticles`
          // dims, the NODE label sprite dims — this one stayed at full 0.75 alpha
          // while its edge fell away. Bright text over invisible lines is most of
          // why a selected graph read as debris rather than as a neighbourhood.
          //
          // Same predicate as `linkColor` above, and the highlighted name is
          // enlarged so the thing being showcased is legible.
          const lit =
            !neighbourhood ||
            neighbourhood.linkKeys.has(`${endId(l.source)}->${endId(l.target)}`)
          sprite.color = lit ? T.edgeLabel : T.labelDim
          sprite.textHeight = lit && neighbourhood ? 4 : 3
          return sprite
        }}
        /* THE LABEL HAS TO FOLLOW THE CURVE ITS EDGE WAS GIVEN.
         *
         * This placed every sprite at the midpoint of the straight CHORD
         * between the two nodes. The lines are not straight: `linkCurvature`
         * above bows each edge of a parallel bundle to a different side, which
         * is what stops the LINES overlapping. The labels were never told, so
         * all of them landed on the one point the chord midpoint always is —
         * two verbs between the same pair of tables printed exactly on top of
         * each other, which reads as a single word with cut and doubled
         * letters. It also left every label floating off the line it names.
         *
         * So offset the sprite the same way the curve bows. For the quadratic
         * arc this library draws, the peak sits about `curvature * length / 2`
         * from the chord, perpendicular to it — so that is the offset, taken
         * along a perpendicular built from the chord itself.
         *
         * The `0.9` guard picks a reference axis that is not parallel to the
         * chord: a cross product with a parallel vector is the zero vector, and
         * normalising that is a division by zero — the label would vanish for
         * exactly the vertical edges, which is a worse bug than the one being
         * fixed.
         */
        linkPositionUpdate={(sprite: any, { start, end }: any, link: any) => {
          if (!sprite) return
          const sz = start.z ?? 0
          const ez = end.z ?? 0
          // `t`, not always 0.5 — see `buildLabelTMap`. Edges converging on one
          // hub used to put every label at the same radius around it.
          const t = labelTMap.get(link) ?? 0.5
          const mx = start.x + (end.x - start.x) * t
          const my = start.y + (end.y - start.y) * t
          const mz = sz + (ez - sz) * t

          const curve = curveMap.get(link) ?? 0
          if (!curve) {
            sprite.position.set(mx, my, mz)
            return
          }

          const dx = end.x - start.x
          const dy = end.y - start.y
          const dz = ez - sz
          const len = Math.hypot(dx, dy, dz) || 1

          const [ax, ay, az] = Math.abs(dz / len) > 0.9 ? [0, 1, 0] : [0, 0, 1]
          let px = dy * az - dz * ay
          let py = dz * ax - dx * az
          let pz = dx * ay - dy * ax
          const plen = Math.hypot(px, py, pz) || 1
          px /= plen
          py /= plen
          pz /= plen

          // THE ARC'S OFFSET AT `t`, not at its peak. A quadratic bow is widest
          // in the middle and closes to nothing at both ends; `4t(1-t)` is that
          // profile, equal to 1 at t=0.5. Without it a label slid to t=0.38
          // would keep the peak's full offset and float off its own curve.
          const off = ((curve * len) / 2) * (4 * t * (1 - t))
          sprite.position.set(mx + px * off, my + py * off, mz + pz * off)
        }}
      />

      {/* Mode and window, top-left, where the legend they govern can be read
          against them. Only shown once there is something to say. */}
      <div className="absolute left-3 top-3 flex flex-wrap items-center gap-1.5">
        {hasChanges && (
        <div className={cx('inline-flex overflow-hidden rounded-md border backdrop-blur-sm', T.chrome)}>
          {(['structure', 'changes'] as const).map((m) => (
            <button
              key={m}
              type="button"
              onClick={() => setMode(m)}
              aria-pressed={mode === m}
              className={cx(
                'px-2.5 py-1 text-[11px] transition',
                mode === m ? T.chromeActive : T.chrome,
              )}
            >
              {m === 'structure' ? 'Structure' : 'Changes'}
            </button>
          ))}
        </div>
        )}

        {mode === 'changes' && onChangedWithin && (
          <div className={cx('inline-flex overflow-hidden rounded-md border backdrop-blur-sm', T.chrome)}>
            {(['24h', '7d', '30d', '90d', 'all'] as const).map((w) => (
              <button
                key={w}
                type="button"
                onClick={() => onChangedWithin(w)}
                aria-pressed={changedWithin === w}
                className={cx(
                  'px-2 py-1 text-[11px] transition',
                  changedWithin === w ? T.chromeActive : T.chrome,
                )}
              >
                {w}
              </button>
            ))}
          </div>
        )}
      </div>

      {/* Find and narrow. Below the mode switch so the two rows read as
          "what am I looking at" then "which part of it". */}
      <div className="absolute left-3 top-12 flex flex-wrap items-center gap-1.5">
        <div className="relative">
          <Search
            size={12}
            className={cx(
              'absolute left-2 top-1/2 -translate-y-1/2',
              theme === 'dark' ? 'text-white/40' : 'text-ink-400',
            )}
          />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Find a concept…"
            className={cx(
              'w-[150px] rounded-md border py-1 pl-6 pr-2 text-[11px] outline-none backdrop-blur-sm',
              T.chrome,
            )}
          />
        </div>

        <select
          value={typeFilter}
          onChange={(e) => {
            setTypeFilter(e.target.value)
            // CLEAR THE SELECTION WITH THE FILTER.
            //
            // `typeFilter` is this component's state while `selected` lives in
            // the parent, so narrowing to a type that excludes the selected node
            // left an id that is no longer in `graph.nodes`. `neighbourhoodOf`
            // then returns an empty neighbourhood, `dim()` is true for EVERY
            // remaining node, and the canvas goes uniformly dark under a chip
            // reading "0 connected". The parent already does this for its own
            // controls; this select was the one that did not.
            onSelect?.(null)
          }}
          aria-label="Node type"
          className={cx(
            'rounded-md border px-1.5 py-1 text-[11px] outline-none backdrop-blur-sm',
            T.chrome,
          )}
        >
          <option value="all">All types · {nodes.length}</option>
          {types.map(([t, n]) => (
            <option key={t} value={t}>
              {t} · {n}
            </option>
          ))}
        </select>

        {/* The count is the honest half of a search: "no match" and "matched
            everything" look identical on a dimmed graph otherwise. */}
        {matches && (
          <span
            className={cx(
              'rounded-md border px-2 py-1 text-[11px] backdrop-blur-sm',
              T.chrome,
            )}
          >
            {matches.size} match{matches.size === 1 ? '' : 'es'}
          </span>
        )}
      </div>

      {/* Controls, over the canvas. Deliberately few. */}
      <div className="absolute right-3 top-3 flex flex-col gap-1.5">
        <CanvasButton
          title={full ? 'Exit full screen' : 'Full screen'}
          onClick={toggleFull}
          theme={theme}
        >
          {full ? <Minimize2 size={14} /> : <Maximize2 size={14} />}
        </CanvasButton>
        <CanvasButton
          title={theme === 'dark' ? 'Light background' : 'Dark background'}
          onClick={() => setTheme((t) => (t === 'dark' ? 'light' : 'dark'))}
          theme={theme}
        >
          {theme === 'dark' ? <Sun size={14} /> : <Moon size={14} />}
        </CanvasButton>
        <CanvasButton
          title={showNodeLabels ? 'Hide concept names' : 'Show concept names'}
          active={showNodeLabels}
          onClick={() => setShowNodeLabels((v) => !v)}
          theme={theme}
        >
          <Type size={14} />
        </CanvasButton>
        <CanvasButton
          title={showEdgeLabels ? 'Hide relationship names' : 'Show relationship names'}
          active={showEdgeLabels}
          onClick={() => setShowEdgeLabels((v) => !v)}
          theme={theme}
        >
          <Tag size={14} />
        </CanvasButton>
        <CanvasButton
          title="Re-centre"
          onClick={() => fg.current?.zoomToFit(500, 30)}
          theme={theme}
        >
          <RotateCcw size={14} />
        </CanvasButton>
      </div>

      {/* The legend earns its place: colour is the only thing on screen whose
          meaning cannot be read off the node itself. */}
      <div className={cx('pointer-events-none absolute bottom-3 left-3 flex flex-wrap items-center gap-3 rounded-lg px-3 py-1.5 text-[11px] backdrop-blur-sm', T.panel)}>
        {mode === 'structure' ? (
          palette.map((l) => (
            <span key={l.key} className="inline-flex items-center gap-1.5">
              <span
                className="inline-block h-2 w-2 rounded-full"
                style={{ background: l.color }}
              />
              {l.label}
            </span>
          ))
        ) : (
          <>
            <span className="inline-flex items-center gap-1.5">
              <span
                className="inline-block h-2 w-2 rounded-full"
                style={{ background: CHANGED_COLOR }}
              />
              source changed {sourceLit > 0 && <span className="opacity-60">{sourceLit}</span>}
            </span>
            <span className="inline-flex items-center gap-1.5">
              <span
                className="inline-block h-2 w-2 rounded-full"
                style={{ background: DERIVED_COLOR }}
              />
              re-derived{' '}
              {changed - sourceLit > 0 && (
                <span className="opacity-60">{changed - sourceLit}</span>
              )}
            </span>
            {/* The DENOMINATOR, from the server. "3 lit" means nothing without
                "of 5 events" — and with no events at all the graph must say so
                rather than render an unlit scene that looks like a failure. */}
            <span className="opacity-70">
              {changed} of {graph.nodes.length} · {changes?.events ?? 0} event
              {(changes?.events ?? 0) === 1 ? '' : 's'}
            </span>
          </>
        )}
        <span className="inline-flex items-center gap-1.5">
          <span className="inline-block h-[2px] w-3.5" style={{ background: '#F2B705' }} />
          bridge
        </span>
        <span className="opacity-60">
          {graph.nodes.length} nodes · {graph.links.length} edges
          {/* THE ZERO IS GONE, NOT EXPLAINED.
            *
            * Every edge in a product graph runs between two DIFFERENT node
            * types, so narrowing to one type used to strip all of them:
            * "Document · 6" reported 0 edges over documents carrying 45.
            *
            * That was patched with a count of what the filter had hidden, and a
            * count was not enough — a footnote loses to six isolated dots in the
            * middle of the canvas, and a reader looking at those dots concludes
            * the documents are unlinked. So the filter now KEEPS the far end of
            * each relationship, dimmed, and the edges are simply drawn. This
            * line reports how much context that pulled in. */}
          {typeFilter !== 'all' && contextCount > 0 && (
            <span className="opacity-70">
              {' '}· {contextCount} connected shown dimmed for context
            </span>
          )}
        </span>
      </div>

      {/* Nothing moved. Said plainly, because an unlit graph and a broken join
          look identical, and the reader has no way to tell them apart. */}
      {mode === 'changes' && changed === 0 && (
        <div className="pointer-events-none absolute inset-x-0 top-1/2 -translate-y-1/2 text-center">
          <span className={cx('rounded-lg px-3 py-2 text-[12px] backdrop-blur-sm', T.panel)}>
            Nothing changed in this window.
          </span>
        </div>
      )}

      {selected && (
        <div className={cx('pointer-events-none absolute left-3 bottom-12 rounded-lg px-3 py-1.5 text-[11.5px] backdrop-blur-sm', T.panel)}>
          {neighbourhood!.nodeIds.size - 1} connected · click the background to clear
        </div>
      )}
    </div>
  )
}

function CanvasButton({
  title,
  onClick,
  active,
  theme = 'light',
  children,
}: {
  title: string
  onClick: () => void
  active?: boolean
  theme?: 'dark' | 'light'
  children: React.ReactNode
}) {
  const T = THEME[theme]
  return (
    <button
      type="button"
      title={title}
      aria-label={title}
      onClick={onClick}
      className={cx(
        'inline-flex h-7 w-7 items-center justify-center rounded-md border backdrop-blur-sm transition',
        active ? T.chromeActive : T.chrome,
      )}
    >
      {children}
    </button>
  )
}

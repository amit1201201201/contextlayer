import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Focus, Maximize2, Search, X } from 'lucide-react'
import { Canvas, NODE_H, NODE_W, type CanvasEdge, type CanvasNode } from './Canvas'
import { Chip, cx } from '../ui'

/**
 * The context graph, as something you can actually explore.
 *
 * The two concept graphs this replaces were both dead ends. The lake's drew a
 * fixed radial scatter with no zoom and no search; the product's was a bare SVG
 * of dots and labels, so a fifteen-concept product rendered as fifteen dots you
 * could not search, focus, or walk. Neither answered the question a graph exists
 * to answer — *what is connected to this, and why*.
 *
 * Four things make it explorable, and each replaces a specific failure:
 *
 * · **Search** over path, title, type and namespace. A graph you cannot find a
 *   node in is a picture. Enter jumps to the first hit and centres it.
 * · **Zoom and pan**, inherited from `Canvas` — the same renderer lineage uses,
 *   rather than a third one that drifts from both.
 * · **Click to focus.** The selected node and its immediate neighbours stay
 *   lit; everything else dims. That is the neighbourhood, drawn.
 * · **Double-click to walk.** The graph re-roots on that node, so exploring is
 *   a sequence of small readable views instead of one hairball. `Show all`
 *   returns.
 *
 * The layout is deterministic — index-keyed, no physics, no animation frame. A
 * graph that settles differently on each render cannot be reasoned about or
 * screenshotted into a review.
 */

export interface ConceptNode {
  id: string
  path: string
  title: string
  type: string
  namespace: string
  sensitivity?: string
  /** `product` = owned here, `lake` = inherited from the shared layer. */
  layer?: string
}

export interface ConceptEdge {
  from: string
  to: string
  edge_type: string
  family?: string
  state?: string
  layer?: string
}

/** Ordered, because the ramp has to mean something at a glance. */
const SENSITIVITY_RANK = ['public', 'internal', 'confidential', 'pii', 'restricted']

export type Lens = 'type' | 'layer' | 'namespace' | 'sensitivity'

const PALETTE = [
  '#D04A02', '#2E6B8A', '#6A7F3F', '#8A5A2B', '#5B5F97',
  '#9A3B5C', '#3F7C6A', '#7A6A2F', '#4A4A55', '#A65A3A',
]

function colourFor(lens: Lens, n: ConceptNode, keys: string[]): string {
  if (lens === 'layer') return n.layer === 'product' ? '#D04A02' : '#9AA0A6'
  if (lens === 'sensitivity') {
    const i = SENSITIVITY_RANK.indexOf(n.sensitivity ?? 'internal')
    return ['#7A8A6A', '#5B7C99', '#B8860B', '#B03E02', '#8B1A1A'][Math.max(0, i)]
  }
  const key = lens === 'type' ? n.type : n.namespace
  const i = keys.indexOf(key)
  return PALETTE[(i < 0 ? 0 : i) % PALETTE.length]
}

/**
 * Concentric rings, largest namespace innermost.
 *
 * Deliberately not force-directed. A force layout looks organic and is
 * unusable for review: it moves under you, it never renders the same twice,
 * and two people looking at "the graph" are not looking at the same picture.
 */
function layout(nodes: ConceptNode[], edges: ConceptEdge[]) {
  const degree = new Map<string, number>()
  edges.forEach((e) => {
    degree.set(e.from, (degree.get(e.from) ?? 0) + 1)
    degree.set(e.to, (degree.get(e.to) ?? 0) + 1)
  })

  // Best-connected first, so the hubs land on the inner rings where there is
  // room for their edges to fan out.
  const ordered = [...nodes].sort(
    (a, b) =>
      (degree.get(b.id) ?? 0) - (degree.get(a.id) ?? 0) ||
      a.path.localeCompare(b.path),
  )

  const pos = new Map<string, { x: number; y: number }>()
  const GAP_X = NODE_W + 90
  const GAP_Y = NODE_H + 70
  let placed = 0
  let ring = 0

  while (placed < ordered.length) {
    const capacity = ring === 0 ? 1 : ring * 6
    const take = Math.min(capacity, ordered.length - placed)
    const radius = ring * Math.max(GAP_X, GAP_Y) * 0.82
    for (let i = 0; i < take; i++) {
      const n = ordered[placed + i]
      const a = ring === 0 ? 0 : (Math.PI * 2 * i) / take - Math.PI / 2
      pos.set(n.id, {
        x: 1400 + Math.cos(a) * radius,
        y: 900 + Math.sin(a) * radius * 0.78,
      })
    }
    placed += take
    ring += 1
  }
  return pos
}

export function ConceptExplorer({
  nodes,
  edges,
  lens: lensProp,
  onLensChange,
  selected,
  onSelect,
  height = 620,
  right,
}: {
  nodes: ConceptNode[]
  edges: ConceptEdge[]
  lens?: Lens
  onLensChange?: (l: Lens) => void
  selected: string | null
  onSelect: (id: string | null) => void
  height?: number
  /** Extra toolbar content — scope toggles the caller owns. */
  right?: React.ReactNode
}) {
  const [q, setQ] = useState('')
  const [root, setRoot] = useState<string | null>(null)
  const [lensState, setLensState] = useState<Lens>('type')
  const lens = lensProp ?? lensState
  const setLens = onLensChange ?? setLensState
  const boxRef = useRef<HTMLInputElement | null>(null)

  // `/` focuses search — the shortcut every explorer has, and the reason a
  // keyboard user does not have to reach for the mouse to find a node.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === '/' && document.activeElement?.tagName !== 'INPUT') {
        e.preventDefault()
        boxRef.current?.focus()
      }
      if (e.key === 'Escape') {
        setQ('')
        onSelect(null)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onSelect])

  const adjacency = useMemo(() => {
    const m = new Map<string, Set<string>>()
    edges.forEach((e) => {
      if (!m.has(e.from)) m.set(e.from, new Set())
      if (!m.has(e.to)) m.set(e.to, new Set())
      m.get(e.from)!.add(e.to)
      m.get(e.to)!.add(e.from)
    })
    return m
  }, [edges])

  /** Double-click re-roots: this node plus everything within one hop. */
  const inView = useMemo(() => {
    if (!root) return nodes
    const keep = new Set<string>([root, ...(adjacency.get(root) ?? [])])
    return nodes.filter((n) => keep.has(n.id))
  }, [nodes, root, adjacency])

  const needle = q.trim().toLowerCase()
  const matches = useMemo(() => {
    if (!needle) return null
    return new Set(
      inView
        .filter(
          (n) =>
            n.title.toLowerCase().includes(needle) ||
            n.path.toLowerCase().includes(needle) ||
            n.type.toLowerCase().includes(needle) ||
            n.namespace.toLowerCase().includes(needle),
        )
        .map((n) => n.id),
    )
  }, [inView, needle])

  const keys = useMemo(
    () =>
      [...new Set(inView.map((n) => (lens === 'type' ? n.type : n.namespace)))]
        .filter(Boolean)
        .sort(),
    [inView, lens],
  )

  const pos = useMemo(() => layout(inView, edges), [inView, edges])

  const neighbours = useMemo(
    () => (selected ? new Set([selected, ...(adjacency.get(selected) ?? [])]) : null),
    [selected, adjacency],
  )

  const jumpToFirst = useCallback(() => {
    if (!matches || matches.size === 0) return
    const first = inView.find((n) => matches.has(n.id))
    if (first) onSelect(first.id)
  }, [matches, inView, onSelect])

  const canvasNodes: CanvasNode[] = useMemo(
    () =>
      inView.map((n) => {
        const p = pos.get(n.id) ?? { x: 0, y: 0 }
        const colour = colourFor(lens, n, keys)
        // Dimming is a search AND a selection concern. A node dimmed by both
        // must not read as "matched but unrelated".
        const dimmed =
          (matches !== null && !matches.has(n.id)) ||
          (neighbours !== null && !neighbours.has(n.id))
        const degree = adjacency.get(n.id)?.size ?? 0

        return {
          id: n.id,
          x: p.x,
          y: p.y,
          render: ({ selected: sel, hovered }) => (
            <div
              onDoubleClick={(e) => {
                e.stopPropagation()
                setRoot(root === n.id ? null : n.id)
                onSelect(n.id)
              }}
              title={`${n.path}\n${n.type} · ${n.namespace}\nDouble-click to walk from here`}
              className={cx(
                'flex h-full w-full flex-col justify-center gap-1 rounded-xl border bg-paper px-3 py-2 transition',
                sel
                  ? 'border-brand-500 shadow-card'
                  : hovered
                    ? 'border-ink-900/25 shadow-sm'
                    : 'border-ink-900/[0.10]',
                dimmed && !sel && 'opacity-25',
              )}
              style={{ borderLeft: `3px solid ${colour}` }}
            >
              <div className="flex items-center gap-1.5">
                <span className="truncate text-[12.5px] font-semibold text-ink-900">
                  {n.title}
                </span>
                {n.layer === 'product' && (
                  <span
                    className="ml-auto h-1.5 w-1.5 shrink-0 rounded-full bg-pwc-logo-bright"
                    title="Owned by this product"
                  />
                )}
              </div>
              <div className="flex items-center gap-1.5 text-[10px] text-ink-400">
                <span className="truncate">{n.type}</span>
                <span className="text-ink-200">·</span>
                <span className="truncate">{n.namespace}</span>
                {degree > 0 && (
                  <span className="ml-auto shrink-0 font-mono">{degree}</span>
                )}
              </div>
            </div>
          ),
        }
      }),
    [inView, pos, lens, keys, matches, neighbours, adjacency, root, onSelect],
  )

  const visible = useMemo(() => new Set(inView.map((n) => n.id)), [inView])
  const canvasEdges: CanvasEdge[] = useMemo(
    () =>
      edges
        .filter((e) => visible.has(e.from) && visible.has(e.to))
        .map((e, i) => ({
          id: `${e.from}-${e.edge_type}-${e.to}-${i}`,
          from: e.from,
          to: e.to,
          // The type IS the meaning. An unlabelled edge says two things are
          // related and nothing about how, which is the part that matters.
          label: e.edge_type,
          dashed: e.state === 'proposed' || e.state === 'inferred',
          color:
            neighbours && !(neighbours.has(e.from) && neighbours.has(e.to))
              ? 'rgba(0,0,0,0.06)'
              : undefined,
          vertical: true,
        })),
    [edges, visible, neighbours],
  )

  const rootNode = root ? nodes.find((n) => n.id === root) : null

  return (
    <ConceptCanvasShell
      searchBox={
        <div className="flex items-center gap-2">
          <label className="relative">
            <Search
              size={13}
              className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-ink-400"
            />
            <input
              ref={boxRef}
              value={q}
              onChange={(e) => setQ(e.target.value)}
              onKeyDown={(e) => e.key === 'Enter' && jumpToFirst()}
              placeholder="Search concepts…  /"
              className="w-56 rounded-lg border border-ink-900/[0.10] bg-paper py-1.5 pl-8 pr-7 text-[12px] outline-none placeholder:text-ink-400 focus:border-brand-500"
            />
            {q && (
              <button
                onClick={() => setQ('')}
                className="absolute right-2 top-1/2 -translate-y-1/2 text-ink-400 hover:text-ink-700"
                aria-label="Clear search"
              >
                <X size={12} />
              </button>
            )}
          </label>
          {matches && (
            <span className="text-[11.5px] text-ink-500">
              {matches.size} match{matches.size === 1 ? '' : 'es'}
            </span>
          )}
          <select
            value={lens}
            onChange={(e) => setLens(e.target.value as Lens)}
            className="rounded-lg border border-ink-900/[0.10] bg-paper px-2 py-1.5 text-[12px] outline-none focus:border-brand-500"
            title="What the colour means"
          >
            <option value="type">Colour by type</option>
            <option value="namespace">Colour by source namespace</option>
            <option value="layer">Colour by layer</option>
            <option value="sensitivity">Colour by sensitivity</option>
          </select>
          {rootNode && (
            <button
              className="btn btn-light !px-2.5 !py-1 !text-[11.5px]"
              onClick={() => setRoot(null)}
              title="Return to the whole graph"
            >
              <Maximize2 size={12} /> Show all ({nodes.length})
            </button>
          )}
          {right}
        </div>
      }
      footer={
        rootNode ? (
          <>
            <Focus size={12} className="text-brand-600" />
            Walking from <strong className="text-ink-800">{rootNode.title}</strong> — showing it
            and its {inView.length - 1} direct neighbour
            {inView.length - 1 === 1 ? '' : 's'}. Double-click any node to walk again.
          </>
        ) : (
          <>
            <strong className="text-ink-800">{inView.length}</strong> concepts ·{' '}
            <strong className="text-ink-800">{canvasEdges.length}</strong> typed edges. Click to
            see a neighbourhood, double-click to walk from a node, scroll to zoom.
          </>
        )
      }
    >
      <Canvas
        nodes={canvasNodes}
        edges={canvasEdges}
        selected={selected}
        onSelect={onSelect}
        height={height}
        empty={
          <div className="text-center">
            <p className="text-[13px] font-medium text-ink-700">Nothing to draw yet.</p>
            <p className="mt-1 text-[12px] text-ink-500">
              Compile this product on the Compose tab, or adopt a vocabulary on Ontology.
            </p>
          </div>
        }
      />
    </ConceptCanvasShell>
  )
}

function ConceptCanvasShell({
  searchBox,
  footer,
  children,
}: {
  searchBox: React.ReactNode
  footer: React.ReactNode
  children: React.ReactNode
}) {
  return (
    <div className="overflow-hidden rounded-xl border border-ink-900/[0.08] bg-paper">
      <div className="flex flex-wrap items-center gap-2 border-b border-ink-900/[0.06] px-3 py-2">
        {searchBox}
      </div>
      {children}
      <div className="flex flex-wrap items-center gap-1.5 border-t border-ink-900/[0.06] px-3 py-2 text-[11.5px] text-ink-500">
        {footer}
      </div>
    </div>
  )
}

export { Chip }

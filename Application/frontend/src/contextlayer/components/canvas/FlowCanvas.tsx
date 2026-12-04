import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Background,
  BackgroundVariant,
  Controls,
  Handle,
  MarkerType,
  MiniMap,
  Panel,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useReactFlow,
  type Edge,
  type Node,
  type NodeProps,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import { ChevronRight, Crosshair, Home, Maximize2, Search, X } from 'lucide-react'

import { cx } from '../ui'
import { ObjectMark } from '../BrandMark'

/**
 * The canvas every graph in the product is drawn on — now on React Flow.
 *
 * The previous engine was hand-rolled: a transform over absolutely-positioned
 * divs with an SVG layer beneath. It could draw, but it could not be *used* —
 * nodes were fixed where the layout put them, there were no arrowheads, no
 * fit-to-view, no minimap, and no way to follow one relationship through a
 * dense graph. A picture of a graph rather than a graph.
 *
 * React Flow (MIT) supplies the interaction contract a reader expects from a
 * canvas — drag, pan, zoom, fit, select, minimap — so this file spends its
 * effort on the two things that are *ours*:
 *
 * · **Typed nodes that read like the object they stand for.** A Source Table, a
 *   Metric and a verb are three different shapes, not three colours of the same
 *   rectangle.
 * · **Focus dims the rest.** Selecting a node lifts it and every edge touching
 *   it to full strength and drops everything else to a wash. On a graph with
 *   sixty edges that is the difference between "there is a relationship here
 *   somewhere" and reading the one you asked about.
 */

export interface FlowNodeData extends Record<string, unknown> {
  label: string
  kind?: string
  sub?: string
  /** The hub the walk started from — carries a home badge. */
  root?: boolean
  /** A verb between two objects, drawn as a pill rather than a card. */
  pill?: boolean
  count?: number
  /** Referenced but absent from this projection. Drawn, never hidden. */
  ghost?: boolean
  onExpand?: () => void
  expandable?: boolean
  expanded?: boolean
  /** True when this card is currently "opened" — its neighbours are
   *  showing on the canvas and it can be folded back down. */
  foldable?: boolean
  onFold?: () => void
}

/* ------------------------------------------------------------------ nodes -- */

function ConceptNode({ data, selected }: NodeProps) {
  const d = data as FlowNodeData
  return (
    <div
      className={cx(
        'group relative min-w-[168px] max-w-[240px] rounded-xl border bg-paper px-3 py-2.5 transition',
        selected
          ? 'border-[#D04A02] shadow-[0_0_0_3px_rgba(208,74,2,0.12)]'
          : d.ghost
            ? 'border-dashed border-ink-900/20'
            : 'border-ink-900/[0.12] hover:border-ink-900/25',
      )}
    >
      <Handle type="target" position={Position.Left} className="!h-1.5 !w-1.5 !border-0 !bg-ink-300" />
      {d.root && (
        <span className="absolute -left-2 -top-2 grid h-5 w-5 place-items-center rounded-md bg-[#D04A02] text-white">
          <Home size={11} />
        </span>
      )}
      {d.kind && (
        <div className="mb-1 flex items-center gap-1.5">
          <ObjectMark kind={d.kind} size={11} variant="bare" label="" />
          <span className="text-[9.5px] font-semibold uppercase tracking-[0.1em] text-ink-400">
            {d.ghost ? 'not in this bundle' : d.kind}
          </span>
        </div>
      )}
      <div className="truncate text-[12.5px] font-semibold leading-snug text-ink-900" title={d.label}>
        {d.label}
      </div>
      {d.sub && <div className="mt-0.5 truncate font-mono text-[10px] text-ink-400">{d.sub}</div>}
      {d.expandable && (
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation()
            d.onExpand?.()
          }}
          title={d.expanded ? 'Collapse' : 'Expand this node'}
          className="absolute -right-2.5 top-1/2 z-10 grid h-5 w-5 -translate-y-1/2 place-items-center rounded-md border border-ink-900/15 bg-paper text-[13px] leading-none text-ink-500 opacity-0 shadow-sm transition group-hover:opacity-100 hover:border-[#D04A02] hover:text-link"
        >
          {d.expanded ? '−' : '+'}
        </button>
      )}
      {d.foldable && (
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation()
            d.onFold?.()
          }}
          title="Fold this branch back down"
          className="absolute -right-2 -top-2 z-10 grid h-5 w-5 place-items-center rounded-md border border-ink-900/15 bg-paper text-[13px] leading-none text-ink-500 opacity-0 shadow-sm transition group-hover:opacity-100 hover:border-[#D04A02] hover:text-link"
        >
          −
        </button>
      )}
      <Handle type="source" position={Position.Right} className="!h-1.5 !w-1.5 !border-0 !bg-ink-300" />
    </div>
  )
}

/** A relationship, drawn as a clickable pill the way the reference does it. */
function VerbNode({ data, selected }: NodeProps) {
  const d = data as FlowNodeData
  return (
    <div
      className={cx(
        'flex items-center gap-2 rounded-full border px-3 py-1.5 transition',
        selected
          ? 'border-[#D04A02] bg-brand-50 text-link'
          : 'border-ink-900/[0.12] bg-paper text-ink-600 hover:border-ink-900/25',
      )}
    >
      <Handle type="target" position={Position.Left} className="!h-1.5 !w-1.5 !border-0 !bg-ink-300" />
      {d.count !== undefined && (
        <span className="figure text-[11.5px] font-semibold text-ink-800">{d.count}</span>
      )}
      <span className="whitespace-nowrap text-[11.5px]">{d.label}</span>
      {d.expandable && (
        <ChevronRight
          size={12}
          className={cx('shrink-0 transition', d.expanded && 'rotate-90')}
        />
      )}
      <Handle type="source" position={Position.Right} className="!h-1.5 !w-1.5 !border-0 !bg-ink-300" />
    </div>
  )
}

const NODE_TYPES = { concept: ConceptNode, verb: VerbNode }

/* ----------------------------------------------------------------- canvas -- */

function CanvasInner({
  nodes,
  edges,
  height,
  onNodeClick,
  onNodeDoubleClick,
  onNodeDragStop,
  emptyNote,
  toolbarRight,
  active = true,
}: {
  nodes: Node[]
  edges: Edge[]
  height: number
  onNodeClick?: (id: string) => void
  onNodeDoubleClick?: (id: string) => void
  /** A drag ended — the reader's own placement, for callers that persist it. */
  onNodeDragStop?: (id: string, position: { x: number; y: number }) => void
  emptyNote?: React.ReactNode
  toolbarRight?: React.ReactNode
  /**
   * Whether this canvas is the one the reader is currently looking at.
   * `ConnectionDetail.tsx`'s Relationships tab keeps this component mounted
   * under `visibility: hidden` while another tab is showing (so a reader's
   * drag positions and expand/collapse state survive the trip) rather than
   * unmounting it — which means `focus`/search below, being local state,
   * would otherwise survive right along with it and read as "stuck" dimming
   * when the reader comes back. Tying a reset to the active/inactive edge
   * keeps the wash a function of *this visit* to the canvas rather than
   * every visit since the page loaded. Defaults to `true` so callers that
   * never leave the screen (`TabLineage.tsx`, `TabFabric.tsx`) are unaffected.
   */
  active?: boolean
}) {
  const rf = useReactFlow()
  const [focus, setFocus] = useState<string | null>(null)
  const [q, setQ] = useState('')
  const [showSearch, setShowSearch] = useState(false)
  const searchRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    if (showSearch) searchRef.current?.focus()
  }, [showSearch])

  // Reset on every active/inactive transition (including the mount-time
  // "became active" edge) — a reader returning to this tab always gets a
  // clean, undimmed canvas rather than whatever focus/search they left
  // mid-exploration on a previous visit.
  useEffect(() => {
    setFocus(null)
    setQ('')
    setShowSearch(false)
  }, [active])

  // Belt-and-braces even while active: if the focused node stops being part
  // of the graph (folded away, or the root changed under it), `lit` below
  // would match nothing at all and every remaining node would read as
  // permanently dimmed with no node left to un-dim it — so drop focus the
  // moment it no longer names a node actually on screen, rather than
  // trusting whatever last set it to still be correct now.
  useEffect(() => {
    if (focus && !nodes.some((n) => n.id === focus)) setFocus(null)
  }, [nodes, focus])

  /** Everything touching the focused node, so the rest can recede. */
  const lit = useMemo(() => {
    if (!focus) return null
    const ids = new Set<string>([focus])
    edges.forEach((e) => {
      if (e.source === focus) ids.add(e.target)
      if (e.target === focus) ids.add(e.source)
    })
    return ids
  }, [focus, edges])

  const hits = useMemo(() => {
    const needle = q.trim().toLowerCase()
    if (!needle) return null
    return new Set(
      nodes
        .filter((n) => String((n.data as FlowNodeData)?.label ?? '').toLowerCase().includes(needle))
        .map((n) => n.id),
    )
  }, [q, nodes])

  // Focus dims; search dims harder. Both are read-time washes over the same
  // graph — the node set never changes, so nothing a reader saw disappears.
  const shown = useMemo<Node[]>(
    () =>
      nodes.map((n) => {
        const dimmedByFocus = lit ? !lit.has(n.id) : false
        const dimmedBySearch = hits ? !hits.has(n.id) : false
        const dim = dimmedByFocus || dimmedBySearch
        return {
          ...n,
          style: { ...(n.style ?? {}), opacity: dim ? 0.22 : 1, transition: 'opacity .18s' },
          selected: n.id === focus,
        }
      }),
    [nodes, lit, hits, focus],
  )

  const shownEdges = useMemo<Edge[]>(
    () =>
      edges.map((e) => {
        const on = !lit || lit.has(e.source) === false || lit.has(e.target) === false ? false : true
        const active = lit ? e.source === focus || e.target === focus : false
        return {
          ...e,
          animated: active,
          style: {
            ...(e.style ?? {}),
            stroke: active ? '#D04A02' : '#94A0AE',
            strokeWidth: active ? 2.2 : 1.3,
            opacity: lit ? (active ? 1 : on ? 0.25 : 0.08) : 0.75,
            transition: 'opacity .18s, stroke .18s',
          },
          markerEnd: {
            type: MarkerType.ArrowClosed,
            width: 16,
            height: 16,
            color: active ? '#D04A02' : '#94A0AE',
          },
          labelStyle: { fontSize: 10.5, fill: '#64707E' },
          labelBgStyle: { fill: '#fff', fillOpacity: 0.9 },
          labelBgPadding: [4, 2] as [number, number],
          labelBgBorderRadius: 4,
        }
      }),
    [edges, lit, focus],
  )

  const fit = useCallback(() => rf.fitView({ padding: 0.18, duration: 320 }), [rf])

  return (
    <div style={{ height }} className="relative w-full">
      <ReactFlow
        nodes={shown}
        edges={shownEdges}
        nodeTypes={NODE_TYPES}
        fitView
        fitViewOptions={{ padding: 0.18 }}
        minZoom={0.2}
        maxZoom={2.2}
        proOptions={{ hideAttribution: true }}
        nodesDraggable
        nodesConnectable={false}
        elevateNodesOnSelect
        onNodeClick={(_, n) => {
          setFocus((prev) => (prev === n.id ? null : n.id))
          onNodeClick?.(n.id)
        }}
        onNodeDoubleClick={(_, n) => onNodeDoubleClick?.(n.id)}
        onNodeDragStop={(_, n) => onNodeDragStop?.(n.id, n.position)}
        onPaneClick={() => setFocus(null)}
        className="[&_.react-flow__attribution]:hidden"
      >
        <Background variant={BackgroundVariant.Dots} gap={18} size={1} color="#D8DEE6" />
        <Controls
          showInteractive={false}
          className="!bottom-3 !left-3 !rounded-lg !border !border-ink-900/10 !bg-paper !shadow-sm"
        />
        <MiniMap
          pannable
          zoomable
          className="!bottom-3 !right-3 !rounded-lg !border !border-ink-900/10 !bg-paper"
          maskColor="rgba(20,23,28,0.06)"
          nodeColor={(n) =>
            (n.data as FlowNodeData)?.pill ? '#E7EBF0' : (n.data as FlowNodeData)?.root ? '#D04A02' : '#FFB58F'
          }
        />

        {/* Canvas tools, top-right, exactly where a reader reaches for them. */}
        <Panel position="top-right" className="!m-3 flex items-center gap-1.5">
          {showSearch ? (
            <div className="flex items-center gap-1.5 rounded-lg border border-ink-900/10 bg-paper px-2.5 py-1.5 shadow-sm">
              <Search size={13} className="text-ink-400" />
              <input
                ref={searchRef}
                value={q}
                onChange={(e) => setQ(e.target.value)}
                placeholder="Find in canvas…"
                className="w-[168px] bg-transparent text-[12px] outline-none"
              />
              <button
                onClick={() => {
                  setQ('')
                  setShowSearch(false)
                }}
                className="text-ink-400 hover:text-ink-700"
              >
                <X size={13} />
              </button>
            </div>
          ) : (
            <ToolButton onClick={() => setShowSearch(true)} title="Find in canvas">
              <Search size={14} />
            </ToolButton>
          )}
          <ToolButton onClick={fit} title="Fit to view">
            <Maximize2 size={14} />
          </ToolButton>
          {focus && (
            <ToolButton onClick={() => setFocus(null)} title="Clear focus — show everything">
              <Crosshair size={14} />
            </ToolButton>
          )}
          {toolbarRight}
        </Panel>

        {q && hits && hits.size === 0 && (
          <Panel position="top-center" className="!mt-14">
            <div className="rounded-lg border border-warn/30 bg-warn/10 px-3 py-1.5 text-[11.5px] text-ink-700">
              Nothing on this canvas matches “{q}”.
            </div>
          </Panel>
        )}
      </ReactFlow>

      {nodes.length === 0 && (
        <div className="pointer-events-none absolute inset-0 grid place-items-center">
          <div className="pointer-events-auto max-w-[46ch] text-center">{emptyNote}</div>
        </div>
      )}
    </div>
  )
}

function ToolButton({
  children,
  onClick,
  title,
}: {
  children: React.ReactNode
  onClick: () => void
  title: string
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      title={title}
      className="grid h-[30px] w-[30px] place-items-center rounded-lg border border-ink-900/10 bg-paper text-ink-500 shadow-sm transition hover:border-[#D04A02] hover:text-link"
    >
      {children}
    </button>
  )
}

export function FlowCanvas(props: Parameters<typeof CanvasInner>[0]) {
  return (
    <ReactFlowProvider>
      <CanvasInner {...props} />
    </ReactFlowProvider>
  )
}

/* ----------------------------------------------------------------- layout -- */

/**
 * Hub-and-spoke placement: the focus in the middle, its verbs in a column
 * beside it, and each verb's members fanned out past that.
 *
 * Deterministic on purpose. A force simulation settles somewhere different on
 * every load, so the graph a reader describes to a colleague is not the graph
 * the colleague opens — and nodes stay draggable, so anyone who wants a
 * different arrangement can simply make one.
 */
export function hubSpokeLayout(
  hub: { id: string; data: FlowNodeData },
  groups: Array<{ id: string; data: FlowNodeData; members: Array<{ id: string; data: FlowNodeData }> }>,
): { nodes: Node[]; edges: Edge[] } {
  const nodes: Node[] = [
    { id: hub.id, type: 'concept', position: { x: 0, y: 0 }, data: { ...hub.data, root: true } },
  ]
  const edges: Edge[] = []

  const VERB_X = 300
  const MEMBER_X = 620
  const ROW = 62

  const totalRows = groups.reduce((n, g) => n + Math.max(1, g.members.length), 0)
  let row = -(totalRows - 1) / 2

  groups.forEach((g) => {
    const span = Math.max(1, g.members.length)
    const centre = row + (span - 1) / 2
    nodes.push({
      id: g.id,
      type: 'verb',
      position: { x: VERB_X, y: centre * ROW },
      data: g.data,
    })
    edges.push({
      id: `${hub.id}->${g.id}`,
      source: hub.id,
      target: g.id,
      type: 'smoothstep',
    })
    g.members.forEach((m, i) => {
      nodes.push({
        id: m.id,
        type: 'concept',
        position: { x: MEMBER_X, y: (row + i) * ROW },
        data: m.data,
      })
      edges.push({
        id: `${g.id}->${m.id}`,
        source: g.id,
        target: m.id,
        type: 'smoothstep',
      })
    })
    row += span
  })

  return { nodes, edges }
}

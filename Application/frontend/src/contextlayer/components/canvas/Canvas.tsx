import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
  type WheelEvent as ReactWheelEvent,
} from 'react'

import { INK, SURFACE, cx } from '../ui'

/**
 * The canvas every graph in the product is drawn on.
 *
 * One engine, because a lineage diagram and an ontology map are the same
 * problem — nodes, typed edges, pan, zoom, expand — and shipping two of them
 * guarantees the one you are not looking at rots. Lineage, the ER view and the
 * Business Graph are all thin configurations of this file.
 *
 * **HTML cards over an SVG edge layer, sharing one transform.** Nodes are real
 * DOM nodes: text stays crisp at every zoom, they take focus and keyboard, and
 * a badge inside one is an ordinary component rather than hand-placed `<text>`.
 * Edges are SVG underneath, because bezier routing in DOM is not a thing. The
 * two layers carry the *same* `translate/scale`, so they cannot drift apart.
 *
 * **Layout is deterministic and computed by the caller.** A force simulation
 * looks impressive and settles somewhere different every load, which makes
 * *"the node I clicked last time"* unfindable. Somebody opening the same lake
 * twice sees the same map, in the same place.
 *
 * **No graph library.** Not stubbornness: published artifacts run under a strict
 * CSP with no external hosts, the bundle is already 700 kB, and every layout we
 * need is a few dozen lines. What a library would buy us here is force-directed
 * layout, which we do not want.
 */

// ---------------------------------------------------------------------------
//  Model
// ---------------------------------------------------------------------------

export interface CanvasNode {
  id: string
  x: number
  y: number
  w?: number
  h?: number
  /** Anything the caller wants to render inside the card. */
  render: (state: { selected: boolean; hovered: boolean }) => ReactNode
  /** Shown on the left/right edge as a `+` when there is more to pull in. */
  expandLeft?: number
  expandRight?: number
  onExpand?: (side: 'left' | 'right') => void
  /** Excluded from fit-to-view framing — used for ghost/placeholder nodes. */
  ephemeral?: boolean
}

export interface CanvasEdge {
  id: string
  from: string
  to: string
  label?: string
  color?: string
  /** A proposed or inferred edge. Rendered dashed — never as settled fact. */
  dashed?: boolean
  /** Routed out of the bottom rather than the right. Used by radial layouts. */
  vertical?: boolean
}

export const NODE_W = 224
export const NODE_H = 78

// ---------------------------------------------------------------------------
//  Geometry
// ---------------------------------------------------------------------------

/**
 * A horizontal bezier from the right edge of `a` to the left edge of `b`.
 *
 * The control points push out proportionally to the gap, so a short hop is a
 * gentle curve and a long one does not fold back over its own node. Straight
 * lines were tried first and are unreadable the moment two edges share an
 * endpoint — they overlap exactly.
 */
function edgePath(
  a: { x: number; y: number; w: number; h: number },
  b: { x: number; y: number; w: number; h: number },
  vertical: boolean,
): string {
  if (vertical) {
    const x1 = a.x + a.w / 2
    const y1 = a.y + a.h
    const x2 = b.x + b.w / 2
    const y2 = b.y
    const dy = Math.max(28, Math.abs(y2 - y1) * 0.45)
    return `M${x1},${y1} C${x1},${y1 + dy} ${x2},${y2 - dy} ${x2},${y2}`
  }
  const x1 = a.x + a.w
  const y1 = a.y + a.h / 2
  const x2 = b.x
  const y2 = b.y + b.h / 2
  const dx = Math.max(36, Math.abs(x2 - x1) * 0.42)
  return `M${x1},${y1} C${x1 + dx},${y1} ${x2 - dx},${y2} ${x2},${y2}`
}

// ---------------------------------------------------------------------------
//  Canvas
// ---------------------------------------------------------------------------

export interface CanvasProps {
  nodes: CanvasNode[]
  edges: CanvasEdge[]
  selected?: string | null
  onSelect?: (id: string | null) => void
  height?: number | string
  /** Rendered top-left over the canvas — lens pickers, filters, legends. */
  toolbar?: ReactNode
  /** Shown centred when there is nothing to draw. */
  empty?: ReactNode
  minimap?: boolean
  /** Whether the wheel zooms this canvas.
   *
   *  ON for a canvas that owns its page. **OFF for one embedded in a scrolling
   *  panel**, because the handler below calls `preventDefault` and so consumes
   *  every wheel event over the canvas: in a drawer, the graph sat at the top
   *  and swallowed the wheel for its whole height, which reads as "the panel
   *  does not scroll" rather than as "the graph is zooming". Zoom stays
   *  reachable there through the +/- buttons and the expand control. */
  zoomOnWheel?: boolean
  className?: string
}

export function Canvas({
  nodes,
  edges,
  selected = null,
  onSelect,
  height = 560,
  toolbar,
  empty,
  minimap = true,
  zoomOnWheel = true,
  className,
}: CanvasProps) {
  const wrap = useRef<HTMLDivElement | null>(null)
  const [view, setView] = useState({ x: 0, y: 0, k: 1 })
  const [hovered, setHovered] = useState<string | null>(null)
  const [size, setSize] = useState({ w: 1200, h: 560 })
  const drag = useRef<{ x: number; y: number; vx: number; vy: number } | null>(null)
  const [panning, setPanning] = useState(false)

  const byId = useMemo(() => {
    const m = new Map<string, Required<Pick<CanvasNode, 'x' | 'y' | 'w' | 'h'>> & CanvasNode>()
    nodes.forEach((n) =>
      m.set(n.id, { ...n, w: n.w ?? NODE_W, h: n.h ?? NODE_H } as any),
    )
    return m
  }, [nodes])

  // ---- the drawing's own bounds, used by fit and by the minimap ----------
  const bounds = useMemo(() => {
    const real = nodes.filter((n) => !n.ephemeral)
    if (!real.length) return { x: 0, y: 0, w: 1, h: 1 }
    let minX = Infinity
    let minY = Infinity
    let maxX = -Infinity
    let maxY = -Infinity
    real.forEach((n) => {
      minX = Math.min(minX, n.x)
      minY = Math.min(minY, n.y)
      maxX = Math.max(maxX, n.x + (n.w ?? NODE_W))
      maxY = Math.max(maxY, n.y + (n.h ?? NODE_H))
    })
    return { x: minX, y: minY, w: maxX - minX, h: maxY - minY }
  }, [nodes])

  useLayoutEffect(() => {
    const el = wrap.current
    if (!el) return
    const ro = new ResizeObserver(([entry]) => {
      const r = entry.contentRect
      setSize({ w: r.width, h: r.height })
    })
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  const fit = useCallback(() => {
    if (!bounds.w || !bounds.h) return
    const pad = 56
    const k = Math.min(
      (size.w - pad * 2) / bounds.w,
      (size.h - pad * 2) / bounds.h,
      1.15,
    )
    const kk = Math.max(0.2, Math.min(k, 1.15))
    setView({
      k: kk,
      x: (size.w - bounds.w * kk) / 2 - bounds.x * kk,
      y: (size.h - bounds.h * kk) / 2 - bounds.y * kk,
    })
  }, [bounds, size])

  // Fit whenever the drawing changes shape, but NOT on every render — a canvas
  // that re-frames while you are reading it is worse than one that never fits.
  const shape = `${nodes.length}:${edges.length}:${Math.round(bounds.w)}x${Math.round(bounds.h)}`
  const lastShape = useRef('')
  useEffect(() => {
    if (shape !== lastShape.current && size.w > 1) {
      lastShape.current = shape
      fit()
    }
  }, [shape, fit, size.w])

  // ---- pan ---------------------------------------------------------------
  //
  // **A press on the chrome is not a press on the canvas.** The zoom buttons,
  // the fit control and any caller's toolbar all live inside this root, so a
  // pointerdown on them bubbles here — and `setPointerCapture` below then
  // retargets the compatibility mouse events to the root, so the `click` never
  // reaches the button that was actually pressed.
  //
  // The visible consequence was worse than an unresponsive button: **`Fit to
  // view` was unclickable**, so panning the graph off screen left a blank
  // canvas with no way back. Every control on it was decorative.
  function onPointerDown(e: React.PointerEvent) {
    const target = e.target as HTMLElement
    if (target.closest('[data-canvas-node]') || target.closest('[data-canvas-chrome]')) {
      return
    }
    drag.current = { x: e.clientX, y: e.clientY, vx: view.x, vy: view.y }
    setPanning(true)
    ;(e.currentTarget as HTMLElement).setPointerCapture(e.pointerId)
  }
  function onPointerMove(e: React.PointerEvent) {
    // **Read the ref and the event NOW, not inside the updater.**
    //
    // The guard below used to be followed by `drag.current!.vx` *inside* the
    // `setView` callback. That callback does not run here -- React runs it
    // later, during the render phase -- and `endPan` is bound to
    // `onPointerLeave` as well as `onPointerUp`. So dragging the graph past the
    // edge of the canvas nulled the ref between the guard and the updater, and
    // the non-null assertion became:
    //
    //     TypeError: Cannot read properties of null (reading 'vx')
    //
    // which took down the entire page, because a render-phase throw unmounts
    // the whole React tree. A `!` is a promise about a value that cannot change;
    // this one was about a mutable ref read across a scheduling boundary.
    //
    // Captured in a local, the closure holds a value that is non-null by
    // construction and cannot be invalidated by anything that happens next.
    const from = drag.current
    if (!from) return
    const dx = e.clientX - from.x
    const dy = e.clientY - from.y
    setView((v) => ({ ...v, x: from.vx + dx, y: from.vy + dy }))
  }
  function endPan() {
    drag.current = null
    setPanning(false)
  }

  // ---- zoom, anchored on the cursor -------------------------------------
  function onWheel(e: ReactWheelEvent) {
    if (!wrap.current) return
    // Not `preventDefault` first: returning before it leaves the event to the
    // scrolling ancestor, which is the entire point of the flag.
    if (!zoomOnWheel) return
    e.preventDefault()
    const rect = wrap.current.getBoundingClientRect()
    const px = e.clientX - rect.left
    const py = e.clientY - rect.top
    setView((v) => {
      const k = Math.max(0.2, Math.min(2.4, v.k * (e.deltaY < 0 ? 1.12 : 1 / 1.12)))
      // Keep the point under the cursor fixed. Zooming to the centre instead
      // means every zoom is followed by a pan to find what you were looking at.
      return { k, x: px - ((px - v.x) / v.k) * k, y: py - ((py - v.y) / v.k) * k }
    })
  }

  function nudgeZoom(dir: 1 | -1) {
    setView((v) => {
      const k = Math.max(0.2, Math.min(2.4, v.k * (dir > 0 ? 1.2 : 1 / 1.2)))
      return { k, x: size.w / 2 - ((size.w / 2 - v.x) / v.k) * k, y: size.h / 2 - ((size.h / 2 - v.y) / v.k) * k }
    })
  }

  const transform = `translate(${view.x}px, ${view.y}px) scale(${view.k})`
  const isEmpty = nodes.length === 0

  return (
    <div
      ref={wrap}
      className={cx(
        'canvas-surface relative overflow-hidden rounded-2xl border',
        panning ? 'cursor-grabbing' : 'cursor-grab',
        className,
      )}
      style={{ height, borderColor: SURFACE.hairPanel }}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={endPan}
      onPointerLeave={endPan}
      onWheel={onWheel}
      role="application"
      aria-label="Graph canvas"
    >
      {/* The dotted ground. It scales with the view so zoom is legible even in
          empty space — without it, a pan across a blank area feels broken. */}
      <div
        aria-hidden
        className="pointer-events-none absolute inset-0"
        style={{
          backgroundImage: `radial-gradient(${INK[200]} 1px, transparent 1px)`,
          backgroundSize: `${22 * view.k}px ${22 * view.k}px`,
          backgroundPosition: `${view.x}px ${view.y}px`,
          opacity: 0.55,
        }}
      />

      {!isEmpty && (
        <>
          {/* ---- edges ---- */}
          {/*
            `overflow-visible` is load-bearing, not tidying.

            An outermost `<svg>` clips its content to its own viewport — that is
            the UA default — and this one is sized to the CANVAS (`h-full
            w-full`), then transformed. So every edge whose geometry fell outside
            the visible rect was cut at a hard vertical line, while the nodes
            beside it drew fine: the node layer is a `<div>`, and a div does not
            clip absolutely positioned children.

            The result was a graph whose right-hand relationships simply ended in
            mid-air — `Company -> Industry` and `Company -> Location` drawn as
            stubs pointing at cards that were plainly there. It looked like
            missing data and was pure geometry, and it got worse the wider the
            graph, which is to say the more useful the graph.

            Nothing escapes the canvas: the root already carries
            `overflow-hidden`, which is the clip that should exist. This removes
            the second, accidental one.
          */}
          <svg
            className="pointer-events-none absolute inset-0 h-full w-full overflow-visible"
            style={{ transform, transformOrigin: '0 0' }}
            aria-hidden
          >
            <defs>
              <marker
                id="cv-arrow"
                viewBox="0 0 8 8"
                refX="7"
                refY="4"
                markerWidth="7"
                markerHeight="7"
                orient="auto-start-reverse"
              >
                <path d="M0,0 L8,4 L0,8 z" fill={INK[400]} />
              </marker>
            </defs>
            {edges.map((e) => {
              const a = byId.get(e.from)
              const b = byId.get(e.to)
              if (!a || !b) return null
              const lit =
                hovered === e.from || hovered === e.to ||
                selected === e.from || selected === e.to
              return (
                <g key={e.id}>
                  <path
                    d={edgePath(a as any, b as any, Boolean(e.vertical))}
                    fill="none"
                    stroke={lit ? e.color ?? INK[600] : e.color ?? INK[300]}
                    strokeWidth={lit ? 2 : 1.4}
                    strokeDasharray={e.dashed ? '5 4' : undefined}
                    markerEnd="url(#cv-arrow)"
                    opacity={lit ? 1 : 0.85}
                  />
                  {e.label && lit && (
                    <text
                      x={((a.x + a.w + b.x) / 2) | 0}
                      y={((a.y + a.h / 2 + b.y + b.h / 2) / 2 - 7) | 0}
                      textAnchor="middle"
                      style={{ fontSize: 10.5, fontWeight: 600, paintOrder: 'stroke' }}
                      stroke="#fff"
                      strokeWidth={3.5}
                      fill={INK[600]}
                    >
                      {e.label}
                    </text>
                  )}
                </g>
              )
            })}
          </svg>

          {/* ---- nodes ---- */}
          <div
            className="absolute inset-0"
            style={{ transform, transformOrigin: '0 0' }}
          >
            {nodes.map((n) => {
              const w = n.w ?? NODE_W
              const h = n.h ?? NODE_H
              const isSel = selected === n.id
              return (
                <div
                  key={n.id}
                  data-canvas-node
                  className="absolute"
                  style={{ left: n.x, top: n.y, width: w, minHeight: h }}
                  onMouseEnter={() => setHovered(n.id)}
                  onMouseLeave={() => setHovered((p) => (p === n.id ? null : p))}
                >
                  <button
                    type="button"
                    onClick={(ev) => {
                      ev.stopPropagation()
                      onSelect?.(isSel ? null : n.id)
                    }}
                    className={cx(
                      'canvas-card w-full text-left transition',
                      isSel && 'canvas-card--selected',
                    )}
                    style={{ minHeight: h }}
                  >
                    {n.render({ selected: isSel, hovered: hovered === n.id })}
                  </button>

                  {/* Expand handles, on the edge they pull from. The count is
                      on the pill because "+" alone does not say whether it is
                      worth clicking. */}
                  {!!n.expandLeft && (
                    <ExpandPill
                      side="left"
                      count={n.expandLeft}
                      onClick={() => n.onExpand?.('left')}
                    />
                  )}
                  {!!n.expandRight && (
                    <ExpandPill
                      side="right"
                      count={n.expandRight}
                      onClick={() => n.onExpand?.('right')}
                    />
                  )}
                </div>
              )
            })}
          </div>
        </>
      )}

      {isEmpty && empty && (
        <div className="absolute inset-0 grid place-items-center px-6">{empty}</div>
      )}

      {toolbar && (
        <div data-canvas-chrome className="absolute left-3 top-3 z-10">{toolbar}</div>
      )}

      {/* ---- controls ---- */}
      <div data-canvas-chrome
           className="absolute bottom-3 right-3 z-10 flex items-center gap-1 rounded-xl border bg-paper/95 p-1 backdrop-blur"
           style={{ borderColor: SURFACE.hairInteractive }}>
        <CtlButton label="Zoom out" onClick={() => nudgeZoom(-1)}>−</CtlButton>
        <span
          className="w-11 text-center text-[11px] tabular-nums text-ink-500"
          aria-live="off"
        >
          {Math.round(view.k * 100)}%
        </span>
        <CtlButton label="Zoom in" onClick={() => nudgeZoom(1)}>+</CtlButton>
        <span className="mx-0.5 h-4 w-px" style={{ background: SURFACE.hairInteractive }} />
        <CtlButton label="Fit to view" onClick={fit}>
          <svg width="13" height="13" viewBox="0 0 16 16" fill="none" aria-hidden>
            <path d="M2 6V2h4M14 6V2h-4M2 10v4h4M14 10v4h-4" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
          </svg>
        </CtlButton>
      </div>

      {minimap && !isEmpty && (
        <Minimap bounds={bounds} nodes={nodes} view={view} size={size} />
      )}
    </div>
  )
}

function CtlButton({
  children,
  label,
  onClick,
}: {
  children: ReactNode
  label: string
  onClick: () => void
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      title={label}
      aria-label={label}
      className="grid h-7 w-7 place-items-center rounded-lg text-[13px] text-ink-600 transition hover:bg-ink-900/[0.05] hover:text-ink-900"
    >
      {children}
    </button>
  )
}

function ExpandPill({
  side,
  count,
  onClick,
}: {
  side: 'left' | 'right'
  count: number
  onClick: () => void
}) {
  const style: CSSProperties =
    side === 'left'
      ? { left: -13, top: '50%', transform: 'translateY(-50%)' }
      : { right: -13, top: '50%', transform: 'translateY(-50%)' }
  return (
    <button
      type="button"
      onClick={(e) => {
        e.stopPropagation()
        onClick()
      }}
      title={`Show ${count} more`}
      aria-label={`Show ${count} more`}
      className="absolute z-10 grid h-[26px] min-w-[26px] place-items-center rounded-full border bg-paper px-1.5 text-[10.5px] font-semibold text-ink-600 shadow-sm transition hover:border-brand-500 hover:text-brand-600"
      style={{ ...style, borderColor: SURFACE.hairInteractive }}
    >
      {count}
    </button>
  )
}

/**
 * The minimap.
 *
 * Earns its space only on a drawing bigger than the viewport, so it hides
 * itself on small ones rather than sitting there as decoration.
 */
function Minimap({
  bounds,
  nodes,
  view,
  size,
}: {
  bounds: { x: number; y: number; w: number; h: number }
  nodes: CanvasNode[]
  view: { x: number; y: number; k: number }
  size: { w: number; h: number }
}) {
  const W = 148
  const H = 96
  const s = Math.min(W / Math.max(bounds.w, 1), H / Math.max(bounds.h, 1))
  if (bounds.w * view.k <= size.w && bounds.h * view.k <= size.h) return null

  const vx = (-view.x / view.k - bounds.x) * s
  const vy = (-view.y / view.k - bounds.y) * s
  const vw = (size.w / view.k) * s
  const vh = (size.h / view.k) * s

  return (
    <div
      className="pointer-events-none absolute bottom-3 left-3 z-10 overflow-hidden rounded-xl border bg-paper/95 backdrop-blur"
      style={{ width: W, height: H, borderColor: SURFACE.hairInteractive }}
      aria-hidden
    >
      <svg width={W} height={H}>
        {nodes.map((n) => (
          <rect
            key={n.id}
            x={(n.x - bounds.x) * s}
            y={(n.y - bounds.y) * s}
            width={Math.max(2, (n.w ?? NODE_W) * s)}
            height={Math.max(2, (n.h ?? NODE_H) * s)}
            rx={1.5}
            fill={INK[300]}
          />
        ))}
        <rect
          x={Math.max(0, vx)}
          y={Math.max(0, vy)}
          width={Math.min(W, vw)}
          height={Math.min(H, vh)}
          fill="none"
          stroke="#D04A02"
          strokeWidth={1.5}
          rx={2}
        />
      </svg>
    </div>
  )
}

// ---------------------------------------------------------------------------
//  Layouts — deterministic, and chosen by what the drawing is FOR
// ---------------------------------------------------------------------------

/**
 * Left-to-right layered layout, for anything that flows: lineage, ER, impact.
 *
 * Depth comes from the longest path to a node, not the shortest, so a table
 * fed by both a raw source and a two-hop transformation sits to the right of
 * BOTH — which is the whole point of reading a lineage diagram left to right.
 * Shortest-path depth puts it beside its own upstream and the arrows fold back.
 */
export function layeredLayout(
  ids: string[],
  edges: { from: string; to: string }[],
  opts: { nodeW?: number; nodeH?: number; gapX?: number; gapY?: number } = {},
) {
  const nodeW = opts.nodeW ?? NODE_W
  const nodeH = opts.nodeH ?? NODE_H
  const gapX = opts.gapX ?? 108
  const gapY = opts.gapY ?? 30

  const out = new Map<string, string[]>()
  const indeg = new Map<string, number>()
  ids.forEach((i) => {
    out.set(i, [])
    indeg.set(i, 0)
  })
  edges.forEach((e) => {
    if (!out.has(e.from) || !indeg.has(e.to)) return
    out.get(e.from)!.push(e.to)
    indeg.set(e.to, (indeg.get(e.to) ?? 0) + 1)
  })

  // Longest-path depth by Kahn order. A cycle leaves nodes unranked, so they
  // are appended at the end rather than dropped — a cyclic graph is still a
  // graph somebody needs to look at.
  const depth = new Map<string, number>()
  const queue = ids.filter((i) => (indeg.get(i) ?? 0) === 0)
  queue.forEach((i) => depth.set(i, 0))
  const work = [...queue]
  const seen = new Set(work)
  while (work.length) {
    const id = work.shift()!
    const d = depth.get(id) ?? 0
    for (const nxt of out.get(id) ?? []) {
      depth.set(nxt, Math.max(depth.get(nxt) ?? 0, d + 1))
      indeg.set(nxt, (indeg.get(nxt) ?? 1) - 1)
      if ((indeg.get(nxt) ?? 0) <= 0 && !seen.has(nxt)) {
        seen.add(nxt)
        work.push(nxt)
      }
    }
  }
  const maxDepth = Math.max(0, ...[...depth.values()])
  ids.forEach((i) => {
    if (!depth.has(i)) depth.set(i, maxDepth + 1)
  })

  const columns = new Map<number, string[]>()
  ids.forEach((i) => {
    const d = depth.get(i) ?? 0
    columns.set(d, [...(columns.get(d) ?? []), i])
  })

  const pos = new Map<string, { x: number; y: number }>()
  const tallest = Math.max(
    1,
    ...[...columns.values()].map((c) => c.length),
  )
  const colHeight = tallest * (nodeH + gapY)
  ;[...columns.keys()]
    .sort((a, b) => a - b)
    .forEach((d) => {
      const col = columns.get(d)!
      const h = col.length * (nodeH + gapY) - gapY
      col.forEach((id, i) => {
        pos.set(id, {
          x: d * (nodeW + gapX),
          y: (colHeight - h) / 2 + i * (nodeH + gapY),
        })
      })
    })
  return pos
}

/**
 * Hub-and-spoke, for an ontology entity and what it relates to.
 *
 * The subject sits left of centre and its relationship GROUPS fan out, each
 * group carrying its members. Grouping by predicate rather than drawing one
 * spoke per neighbour is what stops an entity with forty relations becoming a
 * sunburst nobody can read: you see *"has metric · 3"* and open it.
 */
export function hubLayout(
  hubId: string,
  groups: { key: string; members: string[] }[],
  opts: { nodeW?: number; nodeH?: number; groupW?: number } = {},
) {
  const nodeW = opts.nodeW ?? NODE_W
  const nodeH = opts.nodeH ?? NODE_H
  const groupW = opts.groupW ?? 150
  const gapY = 22
  const rowH = nodeH + gapY

  const pos = new Map<string, { x: number; y: number }>()
  const totalRows = groups.reduce((n, g) => n + Math.max(1, g.members.length), 0)
  const height = Math.max(rowH, totalRows * rowH)

  pos.set(hubId, { x: 0, y: height / 2 - nodeH / 2 })

  let row = 0
  groups.forEach((g) => {
    const span = Math.max(1, g.members.length)
    const centre = (row + span / 2) * rowH - rowH / 2
    pos.set(`group:${g.key}`, { x: nodeW + 96, y: centre + nodeH / 2 - 16 })
    g.members.forEach((m, i) => {
      pos.set(m, { x: nodeW + 96 + groupW + 96, y: (row + i) * rowH })
    })
    row += span
  })
  return pos
}

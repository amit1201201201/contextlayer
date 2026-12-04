import { useMemo, useRef, useState, type ReactNode } from 'react'
import type { Edge, Node } from '@xyflow/react'

import { FlowCanvas, type FlowNodeData } from './FlowCanvas'
import { INK, TONE, cx } from '../ui'

/**
 * Lineage, drawn the way a data engineer reads it: **left to right, upstream to
 * downstream, one card per asset**. Built on React Flow via `FlowCanvas`.
 *
 * This file runs in **two modes**, selected by which callback the caller
 * supplies:
 *
 * · **Legacy re-root** (`onReroot`, no `rootId`/`expandedIds`/`onExpandGhost`) —
 *   the original behaviour: a full longest-path relayout on every render,
 *   and clicking a ghost card tears the canvas down and rebuilds a fresh
 *   one-hop window centred on whatever was clicked. `TabLineage.tsx` and
 *   `TabFabric.tsx` use this mode and are unaffected by anything below.
 * · **Expand-in-place** (`onExpandGhost`, with `rootId`/`expandedIds`) — a
 *   ghost card's count is a door, not a destination: clicking it merges the
 *   real neighbours it represents into the canvas the caller already built,
 *   rather than rebuilding around a new centre. A fold control on any
 *   expanded card folds its branch back to a ghost, recursively. Card
 *   positions are assigned once, the first time a card appears, and never
 *   moved again by a later expand/collapse elsewhere on the canvas — so a
 *   reader's drag is never silently undone. `ConnectionDetail.tsx`'s
 *   Relationships tab is the only caller of this mode. See
 *   docs/superpowers/specs/2026-08-17-relationship-canvas-expand-collapse-design.md.
 *
 * Two things are true in both modes:
 * · **Provenance is drawn, not footnoted.** A declared foreign key and a guess
 *   the platform has not had confirmed must not look identical, because people
 *   plan migrations off this screen. Inferred edges are dashed; see the note on
 *   `PROVENANCE_CSS` for why the colour has to be forced.
 * · **Nothing is silently dropped.** Neighbours outside the current projection
 *   come back as ghost cards carrying their count, so the reader can see that
 *   the graph continues, rather than reading a truncated picture as a complete
 *   one.
 */

/* ------------------------------------------------------------ provenance -- */

export type Provenance = 'declared' | 'settled' | 'inferred'

export const PROVENANCE: Record<
  Provenance,
  { label: string; color: string; dash?: string; why: string }
> = {
  declared: {
    label: 'Declared FK',
    color: INK[500],
    why: 'The source itself says so — a foreign key in its own schema.',
  },
  settled: {
    label: 'Settled by a human',
    color: TONE.brand,
    why: 'Decided during mediation. Stronger than the DDL, because a person weighed it.',
  },
  inferred: {
    label: 'Inferred, unconfirmed',
    color: TONE.warn,
    dash: '5 4',
    why: 'The platform proposed it and nobody has confirmed it. Do not plan a migration on this.',
  },
}

/**
 * `FlowCanvas` paints every edge grey, and orange while it is focused — a
 * sensible default for a canvas that does not know what its edges mean. Here it
 * would erase the one distinction this screen exists to make, and the stroke is
 * set inline by the canvas, so only `!important` can reach past it.
 *
 * Declared edges are deliberately left alone: they are the default and the most
 * common, so they keep the canvas's own grey and its orange focus highlight.
 * Settled and inferred edges hold their colour *even while focused* — focus
 * already reads from the animation, the extra weight, and everything else
 * dropping to a wash, whereas repainting a hypothesis in the same orange as a
 * confirmed join is exactly the confusion the provenance colour prevents.
 */
const PROVENANCE_CSS = `
.hx-prov-settled .react-flow__edge-path { stroke: ${TONE.brand} !important; }
.hx-prov-inferred .react-flow__edge-path { stroke: ${TONE.warn} !important; }
.hx-prov-column .react-flow__edge-path { stroke: ${INK[300]} !important; }
`

/* ---------------------------------------------------------------- layout -- */

const CARD_W = 240
const CARD_H = 88
const ROW_GAP = 30
const LANE_GAP = 96
const PILL_W = 216
const PILL_PITCH = 34
const COL_GAP = 28
/** Past this, a column list stops being a schema and becomes a scroll. */
const COL_CAP = 10
/**
 * Widest a card ever gets: itself plus its schema pill column, when expanded.
 * Expand-in-place mode's lanes are fixed-width (unlike `legacyLayout`, which
 * widens the one lane that needs it), so the lane pitch has to assume the
 * worst case up front — otherwise a card expanded *after* its neighbour lane
 * was already laid out spills its pills straight through cards that were
 * placed with no idea a neighbour might grow. See the `invoices`/`payments`
 * and `warehouse_id` overlap in the bug writeup: both were this lane being
 * sized for a bare card and then a schema pill column (or a same-lane
 * neighbour, see `ROW_STEP` below) landing on top of whatever was already
 * there.
 */
const EXPANDED_CARD_W = CARD_W + COL_GAP + PILL_W
/** Horizontal step between a card and a neighbour revealed from it — expand-in-place mode only. */
const LANE_W = EXPANDED_CARD_W + LANE_GAP
/** Vertical step used to pack a newly-placed card clear of its lane-mates — expand-in-place mode only. */
const ROW_STEP = CARD_H + ROW_GAP

/**
 * Longest-path rank — the column each asset sits in. Legacy mode only.
 *
 * Longest path rather than shortest: a table that is both a direct source and a
 * three-hop ancestor of the same mart belongs downstream of everything that
 * feeds it, otherwise its arrow points backwards and the whole reason to draw
 * the graph left-to-right is lost. Nodes left unranked by a cycle are appended
 * to the far right rather than dropped — a cyclic lineage graph is still one
 * somebody has to look at, and usually the reason they opened the screen.
 */
function rankNodes(ids: string[], edges: Array<{ from: string; to: string }>) {
  const out = new Map<string, string[]>()
  const indeg = new Map<string, number>()
  ids.forEach((id) => {
    out.set(id, [])
    indeg.set(id, 0)
  })
  edges.forEach((e) => {
    if (!out.has(e.from) || !indeg.has(e.to) || e.from === e.to) return
    out.get(e.from)!.push(e.to)
    indeg.set(e.to, (indeg.get(e.to) ?? 0) + 1)
  })

  const rank = new Map<string, number>()
  const work = ids.filter((id) => (indeg.get(id) ?? 0) === 0)
  work.forEach((id) => rank.set(id, 0))
  const seen = new Set(work)
  while (work.length) {
    const id = work.shift()!
    const d = rank.get(id) ?? 0
    for (const next of out.get(id) ?? []) {
      rank.set(next, Math.max(rank.get(next) ?? 0, d + 1))
      indeg.set(next, (indeg.get(next) ?? 1) - 1)
      if ((indeg.get(next) ?? 0) <= 0 && !seen.has(next)) {
        seen.add(next)
        work.push(next)
      }
    }
  }
  const max = ids.length ? Math.max(0, ...rank.values()) : 0
  ids.forEach((id) => {
    if (!rank.has(id)) rank.set(id, max + 1)
  })
  return rank
}

/* ----------------------------------------------------------------- types -- */

/** The lineage payload as the API returns it — mirrors `graph/lineage.py`. */
export interface LineageAsset {
  id: string
  path: string
  title: string
  node_type: string
  namespace?: string | null
  depth?: number
  sensitivity?: string | null
  columns?: Array<{ name: string; type?: string; nullable?: boolean; primary_key?: boolean }>
  more_upstream?: number
  more_downstream?: number
  /** Who/which direction first revealed this asset. Absent for the root. Expand-in-place mode only. */
  revealedBy?: { of: string; dir: 'up' | 'down' }
}

export interface LineageLink {
  id: string
  from: string
  to: string
  edge_type: string
  provenance: Provenance
  label?: string | null
  columns?: Array<{ from: string; to: string }>
}

/**
 * `connection / schema` — the only part of a path that tells a reader which
 * system a card came from. Derived from the path rather than the namespace
 * because the path is what the loader keyed on (`connection/schema/object`);
 * namespace is free text and is empty on plenty of assets.
 */
function originOf(a: LineageAsset): string | undefined {
  const parts = (a.path ?? '').split('/').filter(Boolean)
  if (parts.length >= 2) return `${parts[0]} / ${parts[1]}`
  return a.namespace ?? parts[0] ?? undefined
}

/** A block on the canvas — either a real asset card or a "N more" ghost. */
type Block =
  | { kind: 'asset'; id: string; asset: LineageAsset }
  | { kind: 'ghost'; id: string; of: string; label: string; dir: 'up' | 'down' }

/**
 * The default wording for a ghost card's count — `TabLineage.tsx` and
 * `TabFabric.tsx` draw genuinely directional data-pipeline lineage, where
 * "upstream"/"downstream" is the correct vocabulary. A caller drawing
 * something else (foreign keys inside one database — symmetric, not a
 * pipeline) overrides this via `directionLabel` rather than the wording
 * being forked into a second copy of `buildBlocks`.
 */
const defaultDirectionLabel = (count: number, dir: 'up' | 'down') =>
  dir === 'up' ? `${count} more upstream` : `${count} more downstream`

function buildBlocks(
  assets: LineageAsset[],
  directionLabel: (count: number, dir: 'up' | 'down') => string = defaultDirectionLabel,
): Block[] {
  const blocks: Block[] = assets.map((a) => ({ kind: 'asset' as const, id: a.id, asset: a }))
  assets.forEach((a) => {
    if (a.more_upstream) {
      blocks.push({ kind: 'ghost', id: `more:up:${a.id}`, of: a.id, dir: 'up', label: directionLabel(a.more_upstream, 'up') })
    }
    if (a.more_downstream) {
      blocks.push({ kind: 'ghost', id: `more:down:${a.id}`, of: a.id, dir: 'down', label: directionLabel(a.more_downstream, 'down') })
    }
  })
  return blocks
}

/**
 * Legacy layout — the original longest-path-rank + barycentre-ordered lanes,
 * recomputed fresh on every render. Exact port, just against the unified
 * `Block` type (a ghost's rank is derived from the asset it hangs off, one
 * lane in the appropriate direction).
 */
function legacyLayout(
  blocks: Block[],
  ids: string[],
  links: LineageLink[],
  byId: Map<string, LineageAsset>,
  open: Set<string>,
): Map<string, { x: number; y: number }> {
  const rank = rankNodes(
    ids,
    links.filter((e) => byId.has(e.from) && byId.has(e.to)),
  )
  const blockRank = (b: Block) => {
    if (b.kind === 'asset') return rank.get(b.id) ?? 0
    const r = rank.get(b.of) ?? 0
    return b.dir === 'up' ? r - 1 : r + 1
  }

  const lanes = new Map<number, Block[]>()
  blocks.forEach((b) => {
    const r = blockRank(b)
    lanes.set(r, [...(lanes.get(r) ?? []), b])
  })
  const order = [...lanes.keys()].sort((a, b) => a - b)

  const parents = new Map<string, string[]>()
  links.forEach((e) => {
    if (!byId.has(e.from) || !byId.has(e.to)) return
    parents.set(e.to, [...(parents.get(e.to) ?? []), e.from])
  })

  const pos = new Map<string, { x: number; y: number }>()
  const slot = new Map<string, number>()
  let x = 0

  order.forEach((r) => {
    const lane = lanes.get(r)!
    const keyed = lane.map((b) => {
      const ups = (parents.get(b.kind === 'asset' ? b.id : b.of) ?? [])
        .map((p) => slot.get(p))
        .filter((v): v is number => v !== undefined)
      const bary = ups.length ? ups.reduce((s, v) => s + v, 0) / ups.length : Number.MAX_SAFE_INTEGER
      const name = b.kind === 'asset' ? b.asset.title : b.label
      return { b, bary, name }
    })
    keyed.sort((a, b) => a.bary - b.bary || a.name.localeCompare(b.name))

    const expandedHere = keyed.some(
      (k) => k.b.kind === 'asset' && open.has(k.b.id) && (k.b.asset.columns?.length ?? 0) > 0,
    )
    const laneW = CARD_W + (expandedHere ? COL_GAP + PILL_W : 0)

    let y = 0
    keyed.forEach((k, i) => {
      const b = k.b
      if (b.kind === 'asset') slot.set(b.id, i)
      pos.set(b.id, { x, y })
      const cols = b.kind === 'asset' && open.has(b.id) ? (b.asset.columns ?? []).slice(0, COL_CAP) : []
      const extra = b.kind === 'asset' && open.has(b.id) ? (b.asset.columns?.length ?? 0) - cols.length : 0
      const stackH = (cols.length + (extra > 0 ? 1 : 0)) * PILL_PITCH
      y += Math.max(CARD_H, stackH) + ROW_GAP
    })

    const laneH = y - ROW_GAP
    keyed.forEach((k) => {
      const p = pos.get(k.b.id)!
      pos.set(k.b.id, { x: p.x, y: p.y - laneH / 2 })
    })

    x += laneW + LANE_GAP
  })

  return pos
}

/**
 * How tall a block's card can ever get on screen — a bare card, or (for an
 * asset with columns) the schema-pill stack it grows into once expanded,
 * whichever is taller. A card's position is assigned once and never moved
 * (see the note on `expandLayout`), and whether it's expanded is a
 * later, independent click (`open` in the component below) — so at
 * placement time there is no way to know whether this card will still be a
 * bare 88px box or a multi-row pill stack by the time the reader looks at
 * it. Reserving the tall case up front, the same way `LANE_W` reserves for
 * the wide case, is what makes "assigned once" safe: a neighbour placed
 * later can never land somewhere this card might still grow into.
 */
function footprintOf(b: Block): number {
  if (b.kind !== 'asset') return CARD_H
  const total = b.asset.columns?.length ?? 0
  if (!total) return CARD_H
  const shown = Math.min(total, COL_CAP)
  const rows = shown + (total > shown ? 1 : 0)
  return Math.max(CARD_H, rows * PILL_PITCH)
}

/**
 * Expand-in-place layout — append-only. A card's position is assigned once,
 * the first time it's visible, anchored beside whichever card revealed it,
 * and never moved again. `posCache` is the caller's ref, mutated in place and
 * returned, so it survives across renders (and, via seeded `initialPositions`,
 * across root switches / page reloads for a caller that persists drags).
 */
function expandLayout(
  blocks: Block[],
  rootId: string,
  posCache: Map<string, { x: number; y: number }>,
): Map<string, { x: number; y: number }> {
  const pos = posCache
  const blockById = new Map(blocks.map((b) => [b.id, b] as const))
  const heightOf = (id: string) => {
    const b = blockById.get(id)
    return b ? footprintOf(b) : CARD_H
  }

  const laneOccupancy = new Map<number, Array<{ y: number; h: number }>>()
  const laneOf = (x: number) => Math.round(x / LANE_W)
  pos.forEach((p, id) => {
    const lane = laneOf(p.x)
    laneOccupancy.set(lane, [...(laneOccupancy.get(lane) ?? []), { y: p.y, h: heightOf(id) }])
  })
  /**
   * Claim the nearest free slot to `nearY` in `lane`, searching outward in
   * both directions rather than only downward, and checking against each
   * occupant's own (potentially pill-stack-tall) footprint rather than a
   * fixed card height.
   *
   * Three bugs lived here before. The free-check compared against
   * `ROW_STEP * 0.6` (≈71px) while a bare card is 88px tall, so two cards
   * could be accepted as little as 71px apart and visibly overlap by ~17px
   * — the `invoices`/`payments` collision. The search only ever incremented
   * `y`, so a busy lane pushed every later card monotonically downward with
   * no ceiling, which is how a ghost card anchored near the top of a lane
   * could end up displaced dozens of rows down, overlapping unrelated cards
   * far from the node it belongs to (the orphaned "N more" ghost drifting
   * onto `support_tickets`). And the check treated every card as a uniform
   * `ROW_STEP` tall regardless of its schema — a card with a dozen columns
   * expanded stacks pills well past the next row down, and nothing here
   * accounted for that, so an expanded card's pills could run straight
   * through whatever landed below it in the same lane.
   */
  const claim = (lane: number, nearY: number, h: number) => {
    const taken = laneOccupancy.get(lane) ?? []
    const clear = (occ: { y: number; h: number }, y: number) =>
      y + h + ROW_GAP <= occ.y || occ.y + occ.h + ROW_GAP <= y
    const free = (y: number) => taken.every((t) => clear(t, y))
    let y = nearY
    for (let step = 1; !free(y); step++) {
      const down = nearY + step * ROW_STEP
      y = free(down) ? down : nearY - step * ROW_STEP
    }
    laneOccupancy.set(lane, [...taken, { y, h }])
    return y
  }

  if (!pos.has(rootId) && blocks.some((b) => b.id === rootId)) {
    pos.set(rootId, { x: 0, y: claim(0, 0, heightOf(rootId)) })
  }

  const placeOnce = () => {
    let placedAny = false
    blocks.forEach((b) => {
      if (pos.has(b.id)) return
      if (b.kind === 'ghost') {
        const anchor = pos.get(b.of)
        if (!anchor) return // owner not placed yet on this pass; picked up once it is
        const lane = laneOf(anchor.x) + (b.dir === 'up' ? -1 : 1)
        pos.set(b.id, { x: lane * LANE_W, y: claim(lane, anchor.y, heightOf(b.id)) })
        placedAny = true
        return
      }
      const a = b.asset
      if (a.id === rootId) return // placed above
      const reveal = a.revealedBy
      const anchor = reveal ? pos.get(reveal.of) : undefined
      if (!anchor) return // will be placed once its revealer has a position
      const lane = laneOf(anchor.x) + (reveal!.dir === 'up' ? -1 : 1)
      pos.set(b.id, { x: lane * LANE_W, y: claim(lane, anchor.y, heightOf(a.id)) })
      placedAny = true
    })
    return placedAny
  }
  // Repeated passes catch anchors placed only during an earlier pass in this
  // same batch (a revealed-by chain more than one hop deep). Bounded by
  // block count so a dangling reference can't loop forever.
  for (let i = 0; i < blocks.length; i++) {
    if (!placeOnce()) break
  }

  return pos
}

/* ------------------------------------------------------------- component -- */

export function LineageFlow({
  assets,
  links,
  rootId,
  expandedIds,
  height = 560,
  onSelect,
  onOpenConcept,
  onReroot,
  onExpandGhost,
  onFold,
  initialPositions,
  onPositionChange,
  directionLabel,
  emptyNote,
  toolbarRight,
  active,
}: {
  assets: LineageAsset[]
  links: LineageLink[]
  /** The current root. Required for expand-in-place mode; resets the position cache when it changes. */
  rootId?: string
  /** Which visible, non-root asset ids currently show a fold control. Expand-in-place mode only. */
  expandedIds?: Set<string>
  height?: number
  /** Single click — the canvas focuses it; the page reports on it. */
  onSelect?: (id: string) => void
  /** Double click — the concept drawer, i.e. the schema and everything else. */
  onOpenConcept?: (asset: LineageAsset) => void
  /** Legacy mode: a ghost card was clicked — re-walk the graph from that asset. */
  onReroot?: (id: string) => void
  /** Expand-in-place mode: a ghost card was clicked — reveal its neighbours in place. Providing this switches the component into expand-in-place mode. */
  onExpandGhost?: (of: string, dir: 'up' | 'down') => void
  /** Expand-in-place mode: an expanded card's fold control was clicked. */
  onFold?: (id: string) => void
  /** Expand-in-place mode: seed the position cache (e.g. from persisted drag positions) whenever the root changes. */
  initialPositions?: Map<string, { x: number; y: number }>
  /** Expand-in-place mode: a card finished being dragged — the reader's own placement. */
  onPositionChange?: (id: string, position: { x: number; y: number }) => void
  /** Wording for a ghost card's count, e.g. `(3, 'up') => "3 more upstream"` (the default). Override for callers where "upstream"/"downstream" is the wrong vocabulary — see `defaultDirectionLabel`. */
  directionLabel?: (count: number, dir: 'up' | 'down') => string
  emptyNote?: ReactNode
  toolbarRight?: ReactNode
  /** Whether this canvas is the tab/view currently on screen — see the note on `FlowCanvas`'s `active` prop. Omit for a canvas that's never hidden without unmounting. */
  active?: boolean
}) {
  const legacy = !onExpandGhost
  const [open, setOpen] = useState<Set<string>>(new Set())

  // Append-only: a card's position is set once, the first time it appears,
  // and never touched again by a later expand/collapse elsewhere on the
  // canvas. Cleared (and reseeded from `initialPositions`) only when the
  // root itself changes. Legacy mode never touches this.
  const posCache = useRef<Map<string, { x: number; y: number }>>(new Map())
  const lastRoot = useRef<string | null>(null)
  if (!legacy && rootId !== undefined && rootId !== lastRoot.current) {
    posCache.current = new Map(initialPositions ?? [])
    lastRoot.current = rootId
  }

  const byId = useMemo(
    () => new Map(assets.map((a) => [a.id, a] as const)),
    [assets],
  )

  /**
   * Every column that carries a join, per asset. Expanding a table is almost
   * always somebody hunting the join key, so the expanded list marks them
   * rather than making the reader cross-reference the edge labels.
   */
  const joinCols = useMemo(() => {
    const m = new Map<string, Set<string>>()
    const add = (id: string, col?: string) => {
      if (!col) return
      if (!m.has(id)) m.set(id, new Set())
      m.get(id)!.add(col)
    }
    links.forEach((e) => {
      ;(e.columns ?? []).forEach((c) => {
        add(e.from, c.from)
        add(e.to, c.to)
      })
    })
    return m
  }, [links])

  const { nodes, edges } = useMemo<{ nodes: Node[]; edges: Edge[] }>(() => {
    if (!assets.length) return { nodes: [], edges: [] }

    const ids = assets.map((a) => a.id)
    const blocks = buildBlocks(assets, directionLabel)

    const pos =
      !legacy && rootId !== undefined
        ? expandLayout(blocks, rootId, posCache.current)
        : legacyLayout(blocks, ids, links, byId, open)

    const flowNodes: Node[] = []
    const flowEdges: Edge[] = []

    // ---- cards -----------------------------------------------------------
    blocks.forEach((b) => {
      const p = pos.get(b.id)
      if (!p) return // dangling anchor (should not happen given a well-formed revealedBy chain)

      if (b.kind === 'ghost') {
        flowNodes.push({
          id: b.id,
          type: 'concept',
          position: p,
          data: {
            label: b.label,
            sub: legacy ? 'click to re-centre' : 'click to expand',
            ghost: true,
          } satisfies FlowNodeData,
        })
        const other = b.dir === 'up' ? { source: b.id, target: b.of } : { source: b.of, target: b.id }
        flowEdges.push({
          id: `ghost:${b.id}`,
          ...other,
          type: 'smoothstep',
          style: { strokeDasharray: '2 4' },
        })
        return
      }

      const a = b.asset
      const cols = a.columns ?? []
      flowNodes.push({
        id: a.id,
        type: 'concept',
        position: p,
        data: {
          label: a.title,
          kind: a.node_type,
          sub: originOf(a),
          ...(!legacy && rootId !== undefined ? { root: a.id === rootId } : {}),
          expandable: cols.length > 0,
          expanded: open.has(a.id),
          onExpand: () =>
            setOpen((s) => {
              const next = new Set(s)
              if (next.has(a.id)) next.delete(a.id)
              else next.add(a.id)
              return next
            }),
          ...(!legacy && rootId !== undefined
            ? { foldable: a.id !== rootId && (expandedIds?.has(a.id) ?? false), onFold: () => onFold?.(a.id) }
            : {}),
        } satisfies FlowNodeData,
      })

      if (!open.has(a.id) || cols.length === 0) return

      // The expanded schema, as pills on the canvas rather than a list under
      // it. The old drawing could not place them against the canvas transform,
      // so the column list appeared in a strip below and the reader had to hold
      // the card and its schema in two different places at once.
      const shown = cols.slice(0, COL_CAP)
      const jc = joinCols.get(a.id) ?? new Set<string>()
      shown.forEach((c, i) => {
        const id = `col:${a.id}:${i}`
        const marks = [c.type, c.primary_key ? 'pk' : null, jc.has(c.name) ? 'join' : null]
          .filter(Boolean)
          .join(' · ')
        flowNodes.push({
          id,
          type: 'verb',
          position: { x: p.x + CARD_W + COL_GAP, y: p.y + i * PILL_PITCH },
          data: { label: marks ? `${c.name} · ${marks}` : c.name, pill: true } satisfies FlowNodeData,
        })
        flowEdges.push({
          id: `has:${id}`,
          source: a.id,
          target: id,
          type: 'smoothstep',
          className: 'hx-prov-column',
          style: { strokeDasharray: '1 4' },
        })
      })
      if (cols.length > shown.length) {
        const id = `col:${a.id}:more`
        flowNodes.push({
          id,
          type: 'verb',
          position: { x: p.x + CARD_W + COL_GAP, y: p.y + shown.length * PILL_PITCH },
          data: {
            label: `+${cols.length - shown.length} more — open the schema`,
            pill: true,
            count: cols.length,
          } satisfies FlowNodeData,
        })
        flowEdges.push({
          id: `has:${id}`,
          source: a.id,
          target: id,
          type: 'smoothstep',
          className: 'hx-prov-column',
          style: { strokeDasharray: '1 4' },
        })
      }
    })

    // ---- relationships ---------------------------------------------------
    links.forEach((e) => {
      if (!byId.has(e.from) || !byId.has(e.to)) return
      const meta = PROVENANCE[e.provenance] ?? PROVENANCE.declared
      const cols = e.columns ?? []
      flowEdges.push({
        id: e.id,
        source: e.from,
        target: e.to,
        type: 'smoothstep',
        // The join keys on the arrow itself. On an ER diagram that is the
        // answer to the only question the arrow raises — join on what?
        label: cols.length
          ? cols.map((c) => `${c.from} → ${c.to}`).join(', ')
          : (e.label ?? e.edge_type.replace(/_/g, ' ')),
        className: `hx-prov-${e.provenance}`,
        style: meta.dash ? { strokeDasharray: meta.dash } : undefined,
      })
    })

    return { nodes: flowNodes, edges: flowEdges }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [assets, links, byId, open, joinCols, legacy, rootId, expandedIds, directionLabel])

  const counts = useMemo(() => {
    const c: Record<string, number> = {}
    links.forEach((e) => {
      c[e.provenance] = (c[e.provenance] ?? 0) + 1
    })
    return c
  }, [links])

  return (
    <div>
      <style>{PROVENANCE_CSS}</style>
      <FlowCanvas
        nodes={nodes}
        edges={edges}
        height={height}
        emptyNote={emptyNote}
        toolbarRight={toolbarRight}
        active={active}
        onNodeClick={(id) => {
          // A ghost card is a door: legacy mode re-walks the graph from the
          // asset whose neighbours were cut off; expand-in-place mode merges
          // those neighbours into the canvas already on screen.
          if (id.startsWith('more:')) {
            const [, dir, of] = id.split(':')
            if (legacy) onReroot?.(of)
            else onExpandGhost?.(of, dir as 'up' | 'down')
            return
          }
          if (id.startsWith('col:')) return
          onSelect?.(id)
        }}
        onNodeDoubleClick={(id) => {
          const owner = id.startsWith('col:') ? id.split(':')[1] : id
          const a = byId.get(owner)
          if (a) onOpenConcept?.(a)
        }}
        onNodeDragStop={
          legacy
            ? undefined
            : (id, position) => {
                posCache.current.set(id, position)
                onPositionChange?.(id, position)
              }
        }
      />
      <ProvenanceLegend counts={counts} />
    </div>
  )
}

/* ---------------------------------------------------------------- legend -- */

/** Three lines, no paragraph. The tooltip carries the argument. */
function ProvenanceLegend({ counts }: { counts: Record<string, number> }) {
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 border-t border-ink-900/[0.06] px-5 py-2.5">
      {(Object.keys(PROVENANCE) as Provenance[]).map((k) => {
        const v = PROVENANCE[k]
        const on = Boolean(counts[k])
        return (
          <span
            key={k}
            title={v.why}
            className={cx(
              'inline-flex items-center gap-1.5 text-[11px]',
              on ? 'text-ink-600' : 'text-ink-300',
            )}
          >
            <svg width="20" height="6" aria-hidden focusable="false">
              <line
                x1="0"
                y1="3"
                x2="20"
                y2="3"
                stroke={on ? v.color : INK[300]}
                strokeWidth="1.8"
                strokeDasharray={v.dash}
              />
            </svg>
            {v.label}
            {on ? <span className="figure text-ink-500">· {counts[k]}</span> : null}
          </span>
        )
      })}
      <span className="ml-auto text-[11px] text-ink-400">
        Click to focus · double-click for the schema
      </span>
    </div>
  )
}

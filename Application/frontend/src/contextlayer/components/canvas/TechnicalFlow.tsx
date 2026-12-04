import { useMemo } from 'react'
import type { Edge, Node } from '@xyflow/react'

import { FlowCanvas, type FlowNodeData } from './FlowCanvas'

/**
 * The technical lens — every node and every edge, on the real canvas.
 *
 * The business lens answers "what does this mean and what is it related to".
 * This one answers "what is actually in here" — so it shows the whole set and
 * does not group anything away. That makes layout the entire problem: a
 * hundred nodes placed badly is a hairball no amount of styling rescues.
 *
 * **Layered by type, not by force.** Sources on the left, the things compiled
 * from them in the middle, the meaning authored on top of those on the right.
 * That ordering is the product's own model of how meaning is built, so the
 * picture teaches the model rather than merely displaying it — and it is
 * deterministic, so the graph a reader describes is the graph a colleague
 * opens. Nodes stay draggable for anyone who wants a different arrangement.
 */

/** Left-to-right bands. Anything unrecognised lands in the middle. */
const BAND: Record<string, number> = {
  Connection: 0,
  'Source Table': 0,
  Document: 0,
  Entity: 1,
  Concept: 1,
  'Glossary Term': 1,
  Process: 1,
  Metric: 2,
  'Business Rule': 2,
  'Decision Rule': 2,
}

export function TechnicalFlow({
  nodes,
  edges,
  selected,
  onSelect,
  onOpen,
  height = 640,
}: {
  nodes: Array<{ id: string; title?: string; path?: string; type?: string; layer?: string }>
  edges: Array<{
    from: string
    to: string
    edge_type?: string
    label?: string
    /** What every graph payload in this product actually calls it. */
    state?: string
    /** The column name. Accepted too, so a caller reading straight from the
     *  edge table is not silently mis-styled — see the note at `dashed`. */
    proposal_state?: string
  }>
  selected?: string | null
  onSelect?: (id: string | null) => void
  onOpen?: (path: string) => void
  height?: number
}) {
  const { flowNodes, flowEdges } = useMemo(() => {
    const bands = new Map<number, string[]>()
    nodes.forEach((n) => {
      const b = BAND[n.type ?? 'Concept'] ?? 1
      bands.set(b, [...(bands.get(b) ?? []), n.id])
    })

    const pos = new Map<string, { x: number; y: number }>()
    const COL = 330
    const ROW = 74
    bands.forEach((ids, b) => {
      ids.forEach((id, i) => {
        pos.set(id, { x: b * COL, y: (i - (ids.length - 1) / 2) * ROW })
      })
    })

    const flowNodes: Node[] = nodes.map((n) => ({
      id: n.id,
      type: 'concept',
      position: pos.get(n.id) ?? { x: 0, y: 0 },
      data: {
        label: n.title ?? n.path ?? n.id,
        kind: n.type ?? 'Concept',
        sub: n.path,
      } as FlowNodeData,
    }))

    const flowEdges: Edge[] = edges.map((e, i) => {
      // A proposed edge is drawn dashed. It is a claim awaiting a person, and
      // rendering it identically to a settled one would let a proposal read as
      // a fact — the one thing this product may not do.
      //
      // **This read the wrong field and therefore never fired.** The column is
      // `helix_edges.proposal_state`, but every graph payload serialises it as
      // `state` (product_routes.py, and all three compile methods), so
      // `e.proposal_state` was always undefined and EVERY edge rendered solid.
      // The comment above has been true as an intention and false as a
      // description for as long as it has existed — which is the worst kind of
      // safety property, because it reads as satisfied.
      //
      // Both names are accepted rather than one corrected: a silent restyle is
      // exactly the failure being fixed, so a caller that hands over rows
      // straight from the table must not re-introduce it.
      const proposed = (e.state ?? e.proposal_state) === 'proposed'
      return {
        id: `${e.from}->${e.to}-${i}`,
        source: e.from,
        target: e.to,
        type: 'smoothstep',
        // The registry's business reading when the payload carries one, so this
        // canvas says "reports to" where the walk does, rather than `reports_to`.
        label: e.label ?? e.edge_type?.replace(/_/g, ' '),
        style: proposed ? { strokeDasharray: '5 4' } : undefined,
      }
    })

    return { flowNodes, flowEdges }
  }, [nodes, edges])

  return (
    <FlowCanvas
      nodes={flowNodes}
      edges={flowEdges}
      height={height}
      onNodeClick={(id) => onSelect?.(id === selected ? null : id)}
      onNodeDoubleClick={(id) => {
        const n = nodes.find((x) => x.id === id)
        if (n?.path) onOpen?.(n.path)
      }}
      emptyNote={
        <div>
          <div className="text-[13px] font-semibold text-ink-800">Nothing to draw yet</div>
          <p className="mt-1 text-[11.5px] leading-relaxed text-ink-500">
            Compile this product, or adopt a vocabulary, and the graph appears here.
          </p>
        </div>
      }
    />
  )
}

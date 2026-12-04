import { useMemo, useState } from 'react'

import { api, useApi } from '../../lib/api'
import { ErrorNote, Loading } from '../ui'
import { FlowCanvas, hubSpokeLayout, type FlowNodeData } from './FlowCanvas'
import { phrase } from './BusinessGraph'

/**
 * The Business Graph — one concept, and everything it relates to, walkable.
 *
 * The shape is hub-and-spoke with the **verb between the objects made into its
 * own node**: `Prescription → 3 is governed by → [three rules]`. That is the
 * one decision that makes a semantic model readable to somebody who does not
 * already know it. A conventional node-edge drawing forces the reader to
 * recover the predicate from an arrow's direction and a tiny label, and arrow
 * direction is precisely what people misread. Here the relationship is a thing
 * you can see, count and click.
 *
 * Grouping also does the density work for free: a concept with forty neighbours
 * is six verbs, not forty boxes, and the reader opens the one they came for.
 */
export function BusinessGraphFlow({
  lakeId,
  conceptId,
  productId,
  title,
  height = 520,
  graph,
  onOpen,
}: {
  lakeId: string
  conceptId: string
  productId?: string
  title?: string
  height?: number
  /** A graph already in hand — see `BusinessGraph` for why this is not
   *  optional in a projection-backed cockpit. */
  graph?: { nodes: any[]; edges: any[] }
  onOpen?: (path: string) => void
}) {
  const [focus, setFocus] = useState(conceptId)
  const [openGroup, setOpenGroup] = useState<string | null>(null)

  const local = Boolean(graph)
  const { data, error, loading } = useApi<any>(
    () =>
      local
        ? Promise.resolve(null)
        : api.neighborhood(lakeId, { seeds: [focus], depth: 1, product_id: productId }),
    [lakeId, focus, productId, local],
  )

  const { nodes: allNodes, edges: allEdges } = useMemo(() => {
    if (!graph) return { nodes: data?.nodes ?? [], edges: data?.edges ?? [] }
    return { nodes: graph.nodes, edges: graph.edges }
  }, [graph, data])

  const byId = useMemo(
    () => new Map<string, any>(allNodes.map((n: any) => [n.id, n])),
    [allNodes],
  )
  const hub = byId.get(focus)

  /** One group per predicate + direction, each carrying its members. */
  const groups = useMemo(() => {
    const g = new Map<string, { key: string; label: string; members: string[] }>()
    allEdges.forEach((e: any) => {
      const outgoing = e.from === focus
      if (!outgoing && e.to !== focus) return
      const other = outgoing ? e.to : e.from
      if (other === focus) return
      const key = `${outgoing ? 'out' : 'in'}:${e.edge_type}`
      const entry =
        g.get(key) ??
        {
          key,
          // The registry's words first. A verb this build has never heard of —
          // which every domain predicate is — still reads as English.
          label: phrase(e.edge_type, outgoing, {
            label: e.label,
            inverse_label: e.inverse_label,
          }),
          members: [],
        }
      if (!entry.members.includes(other)) entry.members.push(other)
      g.set(key, entry)
    })
    return [...g.values()].sort((a, b) => b.members.length - a.members.length)
  }, [allEdges, focus])

  const { nodes, edges } = useMemo(() => {
    if (!hub) return { nodes: [], edges: [] }
    const mk = (id: string): { id: string; data: FlowNodeData } => {
      const n: any = byId.get(id)
      return {
        id,
        data: {
          label: n?.title ?? String(id).split('/').pop() ?? id,
          kind: n?.type ?? 'Concept',
          sub: n?.path,
          ghost: !n,
          expandable: Boolean(n),
        },
      }
    }
    // ONE BOX PER NEIGHBOUR while nothing is expanded.
    //
    // A concept reachable by two verbs was drawn once per group: two boxes for
    // one thing, and two React children with the same key — which warns on
    // every render and lets the canvas duplicate or drop nodes as it updates.
    // Node ids have to stay real concept ids, because clicking one re-centres
    // the walk on it, so the duplicate is dropped rather than renamed.
    //
    // Nothing is hidden. Open a verb and its full membership renders, which is
    // where a second relationship is legible anyway.
    const drawn = new Set<string>([focus])
    return hubSpokeLayout(
      { id: focus, data: { label: hub.title ?? title ?? 'Concept', kind: hub.type, sub: hub.path } },
      groups.map((grp) => {
        const showing = openGroup === null || openGroup === grp.key
        const members = !showing
          ? []
          : openGroup === grp.key
            ? grp.members
            : grp.members.filter((id) => !drawn.has(id))
        if (openGroup === null) members.forEach((id) => drawn.add(id))
        return {
          id: grp.key,
          data: {
            label: grp.label,
            // The COUNT is the group's true size, not the number drawn. A
            // reader deciding whether to expand needs to know what is in there.
            count: grp.members.length,
            pill: true,
            expandable: true,
            expanded: openGroup === grp.key,
          } as FlowNodeData,
          members: members.map(mk),
        }
      }),
    )
  }, [hub, groups, openGroup, byId, focus, title])

  if (loading) return <Loading rows={4} />
  if (error) return <ErrorNote error={error} />
  if (!hub) {
    return (
      <div className="grid place-items-center p-10 text-center">
        <div className="max-w-[46ch]">
          <div className="text-[13px] font-semibold text-ink-800">Nothing to walk from here</div>
          <p className="mt-1.5 text-[11.5px] leading-relaxed text-ink-500">
            This concept has no relationships in the graph that was loaded.
          </p>
        </div>
      </div>
    )
  }

  return (
    <FlowCanvas
      nodes={nodes}
      edges={edges}
      height={height}
      onNodeClick={(id) => {
        // A verb pill opens or closes its members; a concept re-centres the
        // walk on itself, which is how you travel the model one hop at a time.
        if (groups.some((g) => g.key === id)) {
          setOpenGroup((prev) => (prev === id ? null : id))
          return
        }
        if (id !== focus && byId.has(id)) setFocus(id)
      }}
      onNodeDoubleClick={(id) => {
        const n: any = byId.get(id)
        if (n?.path) onOpen?.(n.path)
      }}
    />
  )
}

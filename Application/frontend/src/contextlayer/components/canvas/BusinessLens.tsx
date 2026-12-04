import { useMemo, useState } from 'react'

import { cx } from '../ui'
import { ObjectMark } from '../BrandMark'
import { BusinessGraphFlow } from './BusinessGraphFlow'

/**
 * The Business lens — one root, walked outward, over whatever graph slice the
 * mounting page already holds.
 *
 * Both cockpits offer the same walk (a semantic model that reads differently
 * per screen would be two ontologies), so the picker + canvas live here once.
 * Roots are ranked by degree: the busiest business concepts are where a
 * newcomer should start, and a lake with no business concepts yet says so
 * instead of drawing tables and calling them meaning.
 */
export function BusinessLens({
  lakeId,
  nodes,
  edges,
  height = 600,
  productId,
  onOpen,
}: {
  lakeId: string
  nodes: Array<{ id: string; title: string; path: string; type: string }>
  edges: Array<{ from: string; to: string }>
  height?: number
  /** The layer to walk — passed straight through to the canvas. A product that
   *  owns its meaning layer keeps its concepts out of the lake's shared one. */
  productId?: string
  onOpen?: (path: string) => void
}) {
  const [root, setRoot] = useState<string | null>(null)

  const roots = useMemo(() => {
    const degree = new Map<string, number>()
    edges.forEach((e) => {
      degree.set(e.from, (degree.get(e.from) ?? 0) + 1)
      degree.set(e.to, (degree.get(e.to) ?? 0) + 1)
    })
    // Source Tables ARE business objects in a lean semantic model — the
    // `prescriptions` table IS the Prescription concept — and their declared
    // FK joins are genuine, walkable relationships. Including them makes the
    // semantic model (patients ← encounters ← prescriptions → drugs, across
    // the settled cross-database join) walkable, not just the pack taxonomy.
    const business = nodes.filter((n) =>
      [
        'Entity', 'Metric', 'Business Rule', 'Glossary Term', 'Process',
        // Documents belong here too. When the caller has already narrowed to
        // the technical layer, excluding them left policy documents reachable
        // only as somebody else's neighbour — never as a starting point — which
        // is backwards for the one artefact a reader most often arrives holding.
        'Source Table', 'Document',
      ].includes(n.type),
    )
    const pool = business.length > 0 ? business : nodes
    return [...pool].sort((a, b) => (degree.get(b.id) ?? 0) - (degree.get(a.id) ?? 0))
  }, [nodes, edges])

  const rootNode = roots.find((r) => r.id === root) ?? roots[0] ?? null

  if (!rootNode) {
    return (
      <div className="grid place-items-center p-10 text-center">
        <div>
          <div className="text-[13px] font-semibold text-ink-800">
            No business concepts to walk yet
          </div>
          <p className="mt-1.5 max-w-[44ch] text-[11.5px] leading-relaxed text-ink-500">
            Entities, metrics and rules appear here once a compile drafts them or a person
            authors them in Atlas. The technical lens shows what exists today.
          </p>
        </div>
      </div>
    )
  }

  return (
    <>
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="text-[10.5px] font-semibold uppercase tracking-wide text-ink-400">
          Start from
        </span>
        {roots.slice(0, 7).map((r) => (
          <button
            key={r.id}
            type="button"
            onClick={() => setRoot(r.id)}
            className={cx(
              'inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[11.5px] transition',
              rootNode.id === r.id
                ? 'border-pwc-logo-bright text-link'
                : 'border-ink-900/[0.12] text-ink-600 hover:border-ink-900/[0.24]',
            )}
          >
            <ObjectMark kind={r.type} size={12} variant="bare" label="" />
            {r.title}
          </button>
        ))}
      </div>
      <BusinessGraphFlow
        key={rootNode.id}
        lakeId={lakeId}
        conceptId={rootNode.id}
        title={rootNode.title}
        height={height}
        productId={productId}
        // Walk the graph this lens was ALREADY handed. Re-fetching it by
        // concept UUID assumed every node has one — false the moment the graph
        // is read from a rendered projection, whose ids are that store's keys
        // (the OKF bundle's are file paths) and whose ghost nodes have no row
        // at all. That mismatch is what answered 422 on every root chip.
        //
        // It also makes the two lenses agree by construction: the business walk
        // and the technical canvas now draw the SAME node and edge set, rather
        // than one rendering a fetched neighbourhood the other never loaded.
        // The walk is therefore bounded by what the page fetched — which is the
        // right bound, since that is what the lens claims to be a view of.
        graph={{ nodes, edges }}
        onOpen={onOpen}
      />
    </>
  )
}

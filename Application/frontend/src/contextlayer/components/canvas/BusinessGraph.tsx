import { useMemo, useState } from 'react'
import { BookOpen, Boxes, FileText, Ruler, ScrollText, Share2, Shield } from 'lucide-react'

import { api, useApi } from '../../lib/api'
import { ObjectMark } from '../BrandMark'
import { Chip, ErrorNote, INK, Loading, TONE, cx } from '../ui'
import { Canvas, hubLayout, NODE_W, type CanvasEdge, type CanvasNode } from './Canvas'

/**
 * The Business Graph — one concept, and everything it relates to.
 *
 * **Grouped by predicate, not one spoke per neighbour.** An entity with forty
 * relations drawn as forty spokes is a sunburst nobody can read. Grouped, you
 * see *"has metric · 3"* and open the one you care about — which is also how a
 * person describes the thing out loud: *"a Subscription has three metrics and
 * is billed by an Invoice."*
 *
 * **This is the ontology, not the data.** The arrows here are meaning —
 * governs, measures, is held by. Nothing flows along them, which is why they
 * are deliberately absent from the Lineage view and it from here. A screen that
 * mixed them would put *"references a primary key"* beside *"is governed by a
 * policy"* and leave a reader unable to tell which they may join on.
 */

const TYPE_ICON: Record<string, typeof Boxes> = {
  Entity: Share2,
  Metric: Ruler,
  'Business Rule': Shield,
  'Glossary Term': BookOpen,
  Document: FileText,
  Process: ScrollText,
}

/** A relationship reads differently in each direction, and both are true. */
export function phrase(
  edgeType: string,
  outgoing: boolean,
  /** The registry's own words for this edge, when the server sent them.
   *
   *  These WIN over the table below, and that is the point. The table can only
   *  ever describe verbs that existed when it was written, so a domain verb
   *  registered for a supply chain last Tuesday would fall through to the
   *  generic `is <verb> of` reading — grammatical, and not what the business
   *  says. The registry carries `label` and `inverse_label` precisely so the
   *  canvas does not need to know the vocabulary in advance. */
  registry?: { label?: string | null; inverse_label?: string | null },
): string {
  if (outgoing && registry?.label) return registry.label
  if (!outgoing && registry?.inverse_label) return registry.inverse_label

  // Readable business verbs for the structural relationships that carry the
  // semantic model. A declared FK reads as "references" outbound and "is
  // referenced by" inbound; a synonymy edge reads the same both ways.
  const forward: Record<string, string> = {
    joins_via: 'references',
    same_as: 'is the same as',
    synonym_of: 'is also known as',
  }
  const t = forward[edgeType] ?? edgeType.replace(/_/g, ' ')
  if (outgoing) return t
  // The inbound reading. "governs" seen from the governed end is "is governed
  // by" — rendering both as "governs" makes the arrow direction the only clue,
  // and arrow direction is exactly what people misread.
  const inverse: Record<string, string> = {
    governs: 'is governed by',
    measures: 'is measured by',
    grounded_in: 'grounds',
    part_of: 'contains',
    owned_by: 'owns',
    serves: 'is served by',
    invokes: 'is invoked by',
    surfaced_by: 'surfaces',
    consumed_by: 'consumes',
    derived_from: 'derives',
    applies_to: 'has applying',
    constrains: 'is constrained by',
    instance_of: 'has instance',
    joins_via: 'is referenced by',
    // Synonymy and identity read the same in both directions.
    synonym_of: 'is also known as',
    same_as: 'is the same as',
  }
  return inverse[edgeType] ?? `is ${t} of`
}

export function BusinessGraph({
  lakeId,
  conceptId,
  title,
  height = 460,
  zoomOnWheel = true,
  productId,
  graph,
  onOpen,
}: {
  lakeId: string
  conceptId: string
  title?: string
  height?: number
  /** Off when this graph sits inside something that scrolls — see `Canvas`. */
  zoomOnWheel?: boolean
  /** Which meaning layer to walk. Required whenever the concept belongs to a
   *  product that owns its layer — a lake-only walk cannot see those edges and
   *  renders an empty canvas beside a non-zero edge count. */
  productId?: string
  /** A graph already in hand. When given, the walk is computed FROM IT and no
   *  request is made.
   *
   *  This is not just an optimisation. A method that renders into its own store
   *  identifies nodes by that store's own keys — the OKF bundle's are file
   *  paths (`clinical_db_2/tables/drugs.md`), and its ghost nodes, which are
   *  links to things the bundle does not contain, have no database row at all.
   *  Walking those through an endpoint that takes `seeds: list[uuid.UUID]`
   *  cannot work and answered 422. The caller that owns a rendered graph passes
   *  it here; only callers holding a real concept UUID (the drawer) fetch. */
  graph?: { nodes: any[]; edges: any[] }
  /** When given, a selected node offers "Open profile" — the walk can end at
   *  the concept's permanent address instead of only re-centring. */
  onOpen?: (path: string) => void
}) {
  const [focus, setFocus] = useState(conceptId)
  const [openGroup, setOpenGroup] = useState<string | null>(null)
  const [selected, setSelected] = useState<string | null>(null)

  const local = Boolean(graph)
  const { data, error, loading } = useApi<any>(
    () =>
      local
        ? Promise.resolve(null)
        : api.neighborhood(lakeId, {
            seeds: [focus],
            depth: 1,
            product_id: productId,
            // BOTH ENDS. This canvas answers "what relates to this", and the
            // walk defaulted to following arrows only forwards — so a concept
            // whose drawer listed six edges was drawn with the two that left
            // it and none of the four that pointed at it. Every `measures`,
            // `governs` and `sliced_by` edge in this estate is inbound.
            direction: 'both',
          }),
    [lakeId, focus, productId, local],
  )

  /** The depth-1 slice around `focus`, from whichever source we have. */
  const { nodes, edges } = useMemo<{ nodes: any[]; edges: any[] }>(() => {
    if (!graph) return { nodes: data?.nodes ?? [], edges: data?.edges ?? [] }
    const touching = graph.edges.filter((e: any) => e.from === focus || e.to === focus)
    const ids = new Set<string>([focus])
    touching.forEach((e: any) => {
      ids.add(e.from)
      ids.add(e.to)
    })
    const byId = new Map(graph.nodes.map((n: any) => [n.id, n]))
    const slice = [...ids].map(
      (id) =>
        byId.get(id) ?? {
          // A referenced node the graph does not carry. Kept, never dropped —
          // a link to something absent is a real fact about the projection.
          id,
          title: String(id).split('/').pop()?.replace(/\.md$/, '') ?? id,
          path: id,
          type: 'Concept',
        },
    )
    return { nodes: slice, edges: touching }
  }, [graph, data, focus])

  const hub = nodes.find((n: any) => n.id === focus)

  /** One group per predicate, each carrying its members. */
  const groups = useMemo(() => {
    const g = new Map<string, { key: string; label: string; members: string[] }>()
    edges.forEach((e: any) => {
      const outgoing = e.from === focus
      const other = outgoing ? e.to : e.from
      if (other === focus) return
      const label = phrase(e.edge_type, outgoing)
      const key = `${outgoing ? 'out' : 'in'}:${e.edge_type}`
      const entry = g.get(key) ?? { key, label, members: [] }
      if (!entry.members.includes(other)) entry.members.push(other)
      g.set(key, entry)
    })
    return [...g.values()].sort((a, b) => b.members.length - a.members.length)
  }, [edges, focus])

  // Only the opened group shows its members. Everything expanded at once is
  // the sunburst again.
  const shown = groups.map((grp) => ({
    ...grp,
    members: openGroup === null || openGroup === grp.key ? grp.members : [],
  }))

  const layout = useMemo(
    () => hubLayout(focus, shown, { nodeH: 70 }),
    [focus, shown],
  )

  const byId = new Map(nodes.map((n: any) => [n.id, n]))

  const canvasNodes: CanvasNode[] = []
  const canvasEdges: CanvasEdge[] = []

  if (hub) {
    const p = layout.get(focus) ?? { x: 0, y: 0 }
    canvasNodes.push({
      id: focus,
      x: p.x,
      y: p.y,
      h: 70,
      render: () => (
        <div>
          <div className="canvas-eyebrow" style={{ color: TONE.brand }}>
            {hub.type}
          </div>
          <div className="mt-1 truncate text-[13px] font-semibold text-ink-900">
            {hub.title}
          </div>
          <div className="truncate text-[10.5px] text-ink-400">{hub.path}</div>
        </div>
      ),
    })
  }

  shown.forEach((grp) => {
    const gp = layout.get(`group:${grp.key}`)
    if (!gp) return
    const isOpen = openGroup === grp.key
    canvasNodes.push({
      id: `group:${grp.key}`,
      x: gp.x,
      y: gp.y,
      w: 150,
      h: 34,
      render: () => (
        <div className="flex items-center gap-1.5">
          <span
            className="grid h-[18px] min-w-[18px] place-items-center rounded-full px-1 text-[10px] font-bold text-white"
            style={{ background: isOpen ? TONE.brand : INK[400] }}
          >
            {groups.find((g) => g.key === grp.key)?.members.length ?? 0}
          </span>
          <span className="truncate text-[11.5px] font-medium text-ink-700">
            {grp.label}
          </span>
        </div>
      ),
    })
    canvasEdges.push({
      id: `e:${focus}:${grp.key}`,
      from: focus,
      to: `group:${grp.key}`,
      color: isOpen ? TONE.brand : INK[300],
    })

    grp.members.forEach((m) => {
      const n = byId.get(m)
      const mp = layout.get(m)
      if (!n || !mp) return
      const Icon = TYPE_ICON[n.type] ?? Boxes
      canvasNodes.push({
        id: m,
        x: mp.x,
        y: mp.y,
        h: 70,
        render: () => (
          // The native tooltip carries the definition — hover answers "what
          // does this mean?" without leaving the walk.
          <div title={n.description ?? undefined}>
            <div className="flex items-center gap-1.5">
              {/* Our own object language — a Metric reads as ontology-family
                  here exactly as it does in Atlas and on the Graph. */}
              <ObjectMark kind={n.type} size={13} variant="bare" label="" />
              <span className="canvas-eyebrow">{n.type}</span>
            </div>
            <div className="mt-1 truncate text-[12px] font-semibold text-ink-900">
              {n.title}
            </div>
            <div className="truncate text-[10.5px] text-ink-400">{n.path}</div>
          </div>
        ),
      })
      canvasEdges.push({
        id: `e:${grp.key}:${m}`,
        from: `group:${grp.key}`,
        to: m,
        color: isOpen ? TONE.brand : INK[300],
      })
    })
  })

  function onSelect(id: string | null) {
    if (id?.startsWith('group:')) {
      const key = id.slice(6)
      setOpenGroup((cur) => (cur === key ? null : key))
      return
    }
    setSelected(id)
  }

  return (
    <div className="space-y-2">
      {error && <ErrorNote error={error} />}
      {loading && <Loading />}

      {data && (
        <>
          <Canvas
            nodes={canvasNodes}
            edges={canvasEdges}
            selected={selected}
            onSelect={onSelect}
            height={height}
            zoomOnWheel={zoomOnWheel}
            minimap={false}
            empty={
              <div className="max-w-[42ch] text-center">
                <div className="text-[13px] font-semibold text-ink-800">
                  Nothing relates to {title ?? 'this concept'} yet
                </div>
                <p className="mt-1.5 text-[11.5px] leading-relaxed text-ink-500">
                  Relationships are typed and deliberate here — they are authored or
                  settled, never assumed. Link it to a metric, a rule or an entity in
                  Atlas and it will appear.
                </p>
              </div>
            }
            toolbar={
              <div className="flex items-center gap-2 rounded-xl border border-ink-900/[0.08] bg-paper/95 px-2.5 py-1.5 text-[11px] text-ink-500 backdrop-blur">
                <span>Click a group to open it</span>
                {openGroup && (
                  <button
                    type="button"
                    onClick={() => setOpenGroup(null)}
                    className="text-link hover:underline"
                  >
                    collapse
                  </button>
                )}
              </div>
            }
          />

          <div className="flex flex-wrap items-center gap-1.5">
            {groups.map((g) => (
              <button
                key={g.key}
                type="button"
                onClick={() => setOpenGroup((c) => (c === g.key ? null : g.key))}
                className={cx(
                  'rounded-lg border px-2.5 py-1 text-[11px] transition',
                  openGroup === g.key
                    ? 'border-pwc-logo-bright text-link'
                    : 'border-ink-900/[0.12] text-ink-600 hover:border-ink-900/[0.22]',
                )}
              >
                {g.members.length} {g.label}
              </button>
            ))}
            {focus !== conceptId && (
              <button
                type="button"
                onClick={() => {
                  setFocus(conceptId)
                  setOpenGroup(null)
                }}
                className="ml-auto text-[11px] text-link hover:underline"
              >
                back to {title ?? 'the start'}
              </button>
            )}
          </div>

          {selected && byId.get(selected) && (
            <div className="flex flex-wrap items-center gap-2 rounded-xl border border-ink-900/[0.08] bg-paper p-3">
              <Chip variant="hollow">{byId.get(selected).type}</Chip>
              <span className="text-[12.5px] font-semibold text-ink-800">
                {byId.get(selected).title}
              </span>
              <code className="text-[10.5px] text-ink-400">{byId.get(selected).path}</code>
              {byId.get(selected).description && (
                <p className="w-full text-[11.5px] leading-snug text-ink-500">
                  {byId.get(selected).description}
                </p>
              )}
              <button
                type="button"
                onClick={() => {
                  setFocus(selected)
                  setOpenGroup(null)
                  setSelected(null)
                }}
                className="ml-auto rounded-lg border border-ink-900/[0.14] px-2.5 py-1 text-[11.5px] text-ink-700 transition hover:border-brand-500 hover:text-brand-600"
              >
                Centre on this
              </button>
              {onOpen && (
                <button
                  type="button"
                  onClick={() => onOpen(byId.get(selected).path)}
                  className="rounded-lg border border-ink-900/[0.14] px-2.5 py-1 text-[11.5px] font-medium text-brand-600 transition hover:border-brand-500"
                >
                  Open profile
                </button>
              )}
            </div>
          )}
        </>
      )}
    </div>
  )
}

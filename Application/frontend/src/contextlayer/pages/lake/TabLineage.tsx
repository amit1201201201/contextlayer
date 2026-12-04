import { useMemo, useState } from 'react'
import { useOutletContext } from 'react-router-dom'
import { Columns3, GitBranch, Link2, Table2 } from 'lucide-react'

import { api, useApi } from '../../lib/api'
import { Badge, Chip, ErrorNote, Loading, Segmented } from '../../components/ui'
import { Panel } from '../../components/patterns'
import { LineageFlow, type LineageAsset, type LineageLink } from '../../components/canvas/LineageFlow'
import { ConceptDrawer } from './TabGraph'

/**
 * Lineage and the ER view.
 *
 * **Two questions, one canvas, and they are deliberately not merged.**
 *
 * · *Lineage* — where did this come from and what breaks if I change it. Drawn
 *   from the grounding and derivation families, because those are the edges
 *   along which data actually moves.
 * · *ER* — how do these tables relate. Drawn from the sources' own **declared
 *   foreign keys**, plus join rules a human settled at MEDIATE.
 *
 * A single "relationships" view that mixed them would put *"this metric is
 * governed by that policy"* on the same arrow as *"this column references that
 * primary key"*, and a data engineer reading it could not tell which arrows
 * they are allowed to join on.
 *
 * **Provenance is drawn, not footnoted.** A declared foreign key is solid; a
 * relationship the platform inferred and nobody confirmed is dashed. A lineage
 * diagram that presents a hypothesis as a fact is worse than none, because
 * people plan migrations from it. The drawing itself lives in `LineageFlow`;
 * this file is the page around it — scope, mode, and what happens when you open
 * something.
 *
 * The three explanatory paragraphs that used to sit above the canvas are gone.
 * They said, at length, that the graph is derived on read rather than stored,
 * that governance edges live on the Graph because nothing flows along them, and
 * that ambiguous column resolutions are listed rather than guessed. All three
 * are still true, all three are recorded here and in `graph/lineage.py`, and
 * none of them were being read by anybody who had already opened the screen to
 * look at a diagram.
 */

type Ctx = { lakeId: string; productId?: string }

const MODES = {
  er: {
    title: 'How these tables relate',
    icon: <Link2 size={15} />,
    sub: 'Declared foreign keys, plus the join rules a human settled at MEDIATE.',
    empty: 'No foreign key is declared between these tables and no join rule has been settled — a finding about the estate, not an empty screen.',
  },
  lineage: {
    title: 'Where this came from',
    icon: <GitBranch size={15} />,
    sub: 'Grounding and derivation edges — the paths along which data actually moves.',
    empty: 'Nothing feeds anything here yet. Ground an Entity on a source table, or run a compile.',
  },
  columns: {
    title: 'Which columns carry the water',
    icon: <Columns3 size={15} />,
    sub: 'Columns traced into the meaning that reads them. Ambiguous resolutions are listed, never drawn.',
    empty: 'No column-level path resolved. Bindings and metric recipes are what this view parses.',
  },
} as const

export default function TabLineage() {
  const { lakeId, productId } = useOutletContext<Ctx>()
  const [mode, setMode] = useState<'er' | 'lineage' | 'columns'>('er')
  const [root, setRoot] = useState<string | null>(null)
  const [selected, setSelected] = useState<string | null>(null)
  const [openPath, setOpenPath] = useState<string | null>(null)

  const { data, error, loading } = useApi<any>(
    () => api.lineage(lakeId, { mode, product_id: productId, root_id: root ?? undefined }),
    [lakeId, mode, productId, root],
  )

  const nodes: LineageAsset[] = data?.nodes ?? []
  const edges: LineageLink[] = data?.edges ?? []

  // Only draw what is connected, plus the root. A canvas showing eighty
  // unconnected cards is a list with extra steps — and it buries the seven
  // relationships that are the entire reason to open this screen.
  const connected = useMemo(() => {
    const touched = new Set<string>()
    edges.forEach((e) => {
      touched.add(e.from)
      touched.add(e.to)
    })
    if (root) touched.add(root)
    return nodes.filter((n) => touched.has(n.id))
  }, [nodes, edges, root])

  const sel = selected ? nodes.find((n) => n.id === selected) : null
  const view = MODES[mode]

  return (
    <div className="space-y-4">
      <Panel
        title={view.title}
        icon={view.icon}
        sub={view.sub}
        bodyClass="p-0"
        right={
          <div className="flex items-center gap-2">
            {root && (
              <button
                type="button"
                onClick={() => setRoot(null)}
                className="rounded-lg border border-ink-900/[0.14] px-2.5 py-1 text-[11.5px] text-ink-600 transition hover:border-brand-500 hover:text-brand-600"
              >
                Show everything
              </button>
            )}
            <Segmented
              size="sm"
              value={mode}
              onChange={(v: any) => {
                setMode(v)
                setRoot(null)
              }}
              options={[
                { value: 'er', label: 'ER', title: 'Foreign keys and settled joins' },
                { value: 'lineage', label: 'Lineage', title: 'What feeds what' },
                {
                  value: 'columns',
                  label: 'Columns',
                  title:
                    'Column-level: what exactly breaks if this column changes — parsed from governed bindings and recipes',
                },
              ]}
            />
          </div>
        }
      >
        {error && (
          <div className="p-5">
            <ErrorNote error={error} />
          </div>
        )}
        {loading && (
          <div className="p-5">
            <Loading />
          </div>
        )}

        {data && (
          <LineageFlow
            assets={connected}
            links={edges}
            height={560}
            onSelect={setSelected}
            // Double-click opens the concept drawer — the same drawer Atlas and
            // the Graph open, so a table's schema is read in one place in the
            // product rather than three approximations of one.
            onOpenConcept={(a) => setOpenPath(a.path)}
            onReroot={setRoot}
            emptyNote={
              <div className="max-w-[46ch] text-center">
                <div className="text-[13px] font-semibold text-ink-800">Nothing to draw here</div>
                <p className="mt-1.5 text-[11.5px] leading-relaxed text-ink-500">{view.empty}</p>
              </div>
            }
          />
        )}
      </Panel>

      {data && (
        <div className="flex flex-wrap items-center gap-3 text-[11.5px] text-ink-500">
          <Chip variant="hollow">{connected.length} drawn</Chip>
          <Chip variant="hollow">{edges.length} relationships</Chip>
          {nodes.length > connected.length && (
            <span title="Assets with no relationship in this view are not drawn. That is a finding about the estate — an asset nothing joins to and nothing reads is exactly what a reconciliation pass is for — not a filter hiding data.">
              {nodes.length - connected.length} unconnected, not drawn
            </span>
          )}
          {data.truncated && <Badge tone="warn">Capped at {data.cap}</Badge>}
        </div>
      )}

      {/* Resolutions the parser refused to guess at. Listed, not drawn — a
          lineage diagram that guesses is worse than one that says it cannot
          tell, because the guess is indistinguishable from the facts around it. */}
      {mode === 'columns' && (data?.unresolved?.length ?? 0) > 0 && (
        <Panel title="Could not resolve — listed instead of guessed" icon={<Columns3 size={15} />}>
          <ul className="space-y-1">
            {data.unresolved.map((u: any, i: number) => (
              <li key={i} className="text-[12px] leading-snug text-ink-600">
                {u.what}: <span className="text-ink-500">{u.why}</span>
              </li>
            ))}
          </ul>
        </Panel>
      )}

      {sel && (
        <Panel title={sel.title} icon={<Table2 size={15} />} sub={sel.path}>
          <div className="flex flex-wrap items-center gap-2">
            <Chip variant="hollow">{sel.node_type}</Chip>
            {sel.namespace && <Chip variant="hollow">{sel.namespace}</Chip>}
            {sel.sensitivity && (
              <Badge tone={sel.sensitivity === 'confidential' || sel.sensitivity === 'pii' ? 'warn' : 'muted'}>
                {sel.sensitivity}
              </Badge>
            )}
            <button
              type="button"
              onClick={() => setRoot(sel.id)}
              className="ml-auto rounded-lg border border-ink-900/[0.14] px-3 py-1.5 text-[12px] text-ink-700 transition hover:border-brand-500 hover:text-brand-600"
            >
              Focus on this
            </button>
          </div>
        </Panel>
      )}

      {openPath && (
        <ConceptDrawer
          lakeId={lakeId}
          path={openPath}
          productId={productId}
          onClose={() => setOpenPath(null)}
        />
      )}
    </div>
  )
}

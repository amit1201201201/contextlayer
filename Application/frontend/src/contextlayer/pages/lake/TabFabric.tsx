import { useEffect, useMemo, useState, type ReactNode } from 'react'
import { Link, useOutletContext } from 'react-router-dom'
import {
  Blocks,
  Check,
  ChevronRight,
  Columns3,
  Database,
  FileText,
  Gauge,
  GitBranch,
  Key,
  KeyRound,
  Layers,
  Link2,
  Loader2,
  Search,
  ShieldAlert,
  SlidersHorizontal,
  Table2,
  X,
} from 'lucide-react'

import { api, useApi, type HelixError } from '../../lib/api'
import { Badge, Chip, Empty, ErrorNote, Loading, Segmented, cx } from '../../components/ui'
import {
  InsightNote,
  Meter,
  MetricStrip,
  Panel,
  SelectFilter,
  StatTile,
} from '../../components/patterns'
import { ChartFrame, DonutChart, HBars, ProportionBar, VIZ } from '../../components/charts'
import { BrandMark } from '../../components/BrandMark'
import {
  catalogueEntryForKind,
  categoryForKind,
  categoryOrder,
  type CatalogueCategory,
} from '../../lib/connectorCatalog'
import { LineageFlow, type LineageAsset, type LineageLink } from '../../components/canvas/LineageFlow'
import { AuthoringAssists } from '../atlas/AuthoringAssists'
import { ProfileLens } from './FabricProfile'
import { ConceptDrawer } from './TabGraph'

/**
 * The Data Product Fabric — everything about the *physical* side of this lake,
 * in one place.
 *
 * ── Why this tab exists ───────────────────────────────────────────────────
 * The physical layer was scattered across three surfaces that each held a
 * quarter of the answer. Which sources this lake reads lived on Overview, next
 * to certification counts it has nothing to do with. Lineage was a top-level
 * tab of its own, which put "how do these tables join" a peer of "what does
 * this lake mean" — and a data engineer opening it found a canvas with no way
 * to reach the schema behind any box on it. Nothing anywhere showed a column
 * list, a data type, or a foreign key as a *table*.
 *
 * So the six questions a data person actually asks are six lenses on one
 * object, in the order they get asked:
 *
 *   Estate         what are we reading, and can we trust the pipe
 *   Schema         what is declared — tables, columns, types, keys
 *   Profile        what is actually IN it — read from the rows themselves
 *   Relationships  how do these tables join (ER, declared vs inferred)
 *   Lineage        where did this come from, and what breaks if it changes
 *   Enrichment     what does it MEAN — descriptions drafted, decided by a human
 *
 * ── Two planes, and the line between them is drawn on screen ──────────────
 * Estate, Schema and Relationships are **structural**: they come from the
 * discovery pass, which reads a catalogue and no rows at all. Everything there
 * is free, exact and safe to run on arrival.
 *
 * Profile is the **data plane**. It reads values, it costs the source real
 * work, and what comes back can disclose business content — so it is never
 * something a page load does on somebody's behalf. It is a button on one named
 * object, it says what it will do before it does it, and every run is ledgered
 * with the object it touched and the person who asked.
 *
 * That distinction is the reason the two are separate lenses rather than one
 * merged screen. A column list that silently became a row scan the moment you
 * scrolled would make the elevation invisible, and an invisible elevation is
 * one nobody can govern.
 */

type Ctx = { lakeId: string; overview: any; reload?: () => void; productId?: string }

type Lens = 'estate' | 'schema' | 'profile' | 'relationships' | 'lineage' | 'enrichment'

/* -------------------------------------------------------------- discovery -- */

interface FabricObject {
  id: string
  connection_id: string
  connection_name: string
  connection_kind: string
  kind: string
  schema?: string | null
  name: string
  columns: Array<{ name: string; type?: string; nullable?: boolean; position?: number }>
  foreign_keys: Array<{
    constraint_name?: string
    constrained_columns?: string[]
    referred_table?: string
    referred_columns?: string[]
  }>
  suggested_sensitivity?: string | null
  evidence?: Array<{ why?: string; column?: string; defect?: boolean; target?: string }>
  confidence?: number | null
  first_seen_at?: string | null
}

/**
 * Every discovered object across the sources this lake compiles from.
 *
 * One request per connection, in parallel. The discovery endpoint is per
 * connection by design — a source is the unit that gets approved, paused and
 * revoked — so the fan-out belongs here rather than in a server-side join that
 * would hide which source failed.
 */
function useFabricObjects(connections: any[]) {
  const [objects, setObjects] = useState<FabricObject[]>([])
  const [loading, setLoading] = useState(false)
  const [failed, setFailed] = useState<string[]>([])

  const ids = connections.map((c) => c.id).join(',')

  useEffect(() => {
    if (!connections.length) {
      setObjects([])
      return
    }
    let live = true
    setLoading(true)
    setFailed([])
    Promise.all(
      connections.map(async (c) => {
        try {
          const res: any = await api.connectionObjects(c.id, { limit: 200 })
          return (res?.objects ?? []).map((o: any) => ({
            ...o,
            connection_id: c.id,
            connection_name: c.name,
            connection_kind: c.kind ?? 'source',
            columns: o.columns ?? [],
            foreign_keys: o.foreign_keys ?? [],
          })) as FabricObject[]
        } catch {
          // A source that will not answer is named, not silently dropped — an
          // estate view missing a source without saying so is a wrong estate.
          if (live) setFailed((f) => [...f, c.name])
          return [] as FabricObject[]
        }
      }),
    )
      .then((all) => {
        if (!live) return
        setObjects(all.flat())
      })
      .finally(() => {
        if (live) setLoading(false)
      })
    return () => {
      live = false
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ids])

  return { objects, loading, failed }
}

/* ------------------------------------------------------------------ page -- */

export default function TabFabric() {
  const { lakeId, overview, reload, productId } = useOutletContext<Ctx>()
  const [lens, setLens] = useState<Lens>('estate')
  /** Shared between Schema and Profile — one selection, two lenses on it. */
  const [selectedId, setSelectedId] = useState<string | null>(null)

  /**
   * The sources in scope, from whichever overview supplied them.
   *
   * The two payloads disagree on the key — a lake's overview returns
   * `connections`, a product's returns `sources` — and this component was
   * written against the lake's alone. Mounted under a product it therefore
   * found nothing and rendered a workspace with six live sources as an empty
   * estate, on the tab whose entire job is to say what is being read.
   */
  const connections: any[] = overview?.connections ?? overview?.sources ?? []
  const bound = useMemo(() => connections.filter((c) => c.bound !== false), [connections])
  const { objects, loading, failed } = useFabricObjects(bound)

  const stats = useMemo(() => summarise(objects), [objects])

  return (
    <div className="space-y-4">
      {/* The lens switcher rides its own bar rather than a page hero: the
          cockpit masthead above already names the lake, and this row has to
          stay reachable while the canvases below take the height. */}
      <div className="surface-card flex flex-wrap items-center gap-3 px-4 py-3">
        <span className="grad-ember grid h-9 w-9 shrink-0 place-items-center rounded-xl text-link ring-1 ring-inset ring-white/60">
          <Database size={16} />
        </span>
        <div className="min-w-0">
          {/* THE SCOPE CHIP AND THE SUBTITLE WERE HERE. Both said which layer
              this tab writes to — "this product" / "the lake", and the sentence
              under it. The breadcrumb above already names the product, and the
              lens strip to the right is what a reader came here to use. */}
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[13.5px] font-semibold text-ink-900">Data Product Fabric</span>
          </div>
        </div>
        <Segmented
          className="ml-auto"
          size="sm"
          ariaLabel="Fabric lens"
          value={lens}
          onChange={setLens}
          options={[
            { value: 'estate', label: 'Estate', title: 'What we read, and whether the pipe can be trusted' },
            { value: 'schema', label: 'Schema', title: 'Tables, columns, types and keys' },
            {
              value: 'profile',
              label: 'Profile',
              title: 'What is actually IN the column — read from the rows',
            },
            { value: 'relationships', label: 'Relationships', title: 'How these tables join — declared vs inferred' },
            { value: 'lineage', label: 'Lineage', title: 'Where this came from, and what breaks if it changes' },
            { value: 'enrichment', label: 'Enrichment', title: 'Descriptions drafted by AI, decided by a person' },
          ]}
        />
        {/* Interchange came off the tab strip and lives here now: exporting a
            lake's structure is a fabric act, and it used to sit at the far end
            of a thirteen-tab row from everything it works on. */}
        <Link
          to="../knowledge"
          className="btn btn-light !px-2.5 !py-1 !text-[11.5px]"
          title="Export and import this lake's structure — OKF bundles, RDF, JSON-LD."
        >
          <Blocks size={12} /> Interchange
        </Link>
      </div>

      {failed.length > 0 && (
        <InsightNote tone="warn" icon={<ShieldAlert size={14} />}>
          {failed.length} source(s) did not answer discovery — <strong>{failed.join(', ')}</strong>.
          Everything below excludes them.
        </InsightNote>
      )}

      {lens === 'estate' && (
        <EstateLens
          lakeId={lakeId}
          productId={productId}
          connections={connections}
          selection={overview?.source_selection}
          objects={objects}
          stats={stats}
          loading={loading}
          onChanged={reload}
          onOpenProfile={() => setLens('profile')}
        />
      )}
      {lens === 'schema' && (
        <SchemaLens
          objects={objects}
          loading={loading}
          stats={stats}
          selectedId={selectedId}
          onSelect={setSelectedId}
          onProfile={(id) => {
            setSelectedId(id)
            setLens('profile')
          }}
        />
      )}
      {lens === 'profile' && (
        <ProfileLens
          object={
            (objects.find((o) => o.id === selectedId) ??
              objects.find((o) => o.kind === 'table') ??
              objects[0]) as any
          }
        />
      )}
      {lens === 'relationships' && (
        <CanvasLens lakeId={lakeId} productId={productId} mode="er" />
      )}
      {lens === 'lineage' && <CanvasLens lakeId={lakeId} productId={productId} mode="lineage" />}
      {lens === 'enrichment' && <AuthoringAssists lakeId={lakeId} />}
    </div>
  )
}

/* ------------------------------------------------------------- summarise -- */

interface FabricStats {
  objects: number
  tables: number
  documents: number
  columns: number
  nullable: number
  keys: number
  relationships: number
  bySource: Array<{ label: string; value: number }>
  byKind: Array<{ label: string; value: number }>
  byType: Array<{ label: string; value: number }>
  flagged: number
  orphans: number
}

/**
 * Does this object have a SCHEMA, or is it a file?
 *
 * A document is catalogued with four descriptive fields — `filename`,
 * `extension`, `size_bytes`, `relative_path` — so that it has a row shape at
 * all. They are facts ABOUT the file, not columns of a table, and counting
 * them made "Columns catalogued" a mixture of two different things: a PDF
 * contributed four to the same number as a table with twenty-eight.
 *
 * `view` counts as structured for the same reason `table` does: it has real
 * columns with real types. The rest of this file already draws that line at
 * line 1344; this puts it in one place so the count and the icon cannot
 * disagree.
 */
function hasSchema(o: FabricObject): boolean {
  return o.kind === 'table' || o.kind === 'view'
}

/**
 * Every figure here is counted from the discovery metadata — no sampling, no
 * estimate, no model. A type distribution is exactly the column list grouped;
 * "orphans" is exactly the set of tables no declared foreign key touches.
 *
 * COLUMNS ARE COUNTED FROM STRUCTURED OBJECTS ONLY — see `hasSchema`.
 */
function summarise(objects: FabricObject[]): FabricStats {
  const byType = new Map<string, number>()
  const bySource = new Map<string, number>()
  const byKind = new Map<string, number>()
  let columns = 0
  let nullable = 0
  let keys = 0
  let relationships = 0
  let flagged = 0
  let orphans = 0

  const joined = new Set<string>()
  for (const o of objects) {
    for (const fk of o.foreign_keys ?? []) {
      joined.add(o.name)
      if (fk.referred_table) joined.add(fk.referred_table)
      relationships += 1
      keys += (fk.constrained_columns ?? []).length
    }
  }

  for (const o of objects) {
    bySource.set(o.connection_name, (bySource.get(o.connection_name) ?? 0) + 1)
    byKind.set(o.kind ?? 'object', (byKind.get(o.kind ?? 'object') ?? 0) + 1)
    if (o.suggested_sensitivity) flagged += 1
    if (o.kind === 'table' && !joined.has(o.name)) orphans += 1
    // A document's four descriptive fields are not columns. Skipping the whole
    // loop also keeps them out of the TYPE distribution, where `text x3,
    // numeric x1` per file was quietly reshaping the chart.
    if (!hasSchema(o)) continue
    for (const c of o.columns ?? []) {
      columns += 1
      if (c.nullable) nullable += 1
      const t = normaliseType(c.type)
      byType.set(t, (byType.get(t) ?? 0) + 1)
    }
  }

  const rank = (m: Map<string, number>) =>
    [...m.entries()].map(([label, value]) => ({ label, value })).sort((a, b) => b.value - a.value)

  return {
    objects: objects.length,
    tables: objects.filter(hasSchema).length,
    documents: objects.filter((o) => !hasSchema(o)).length,
    columns,
    nullable,
    keys,
    relationships,
    bySource: rank(bySource),
    byKind: rank(byKind),
    byType: rank(byType),
    flagged,
    orphans,
  }
}

/** `character varying(255)` → `text`. Families, so the chart says something. */
function normaliseType(raw?: string): string {
  const t = (raw ?? 'unknown').toLowerCase().replace(/\(.*\)/, '').trim()
  if (/char|text|string|uuid|json|clob/.test(t)) return 'text'
  if (/int|serial|numeric|decimal|float|double|real|money/.test(t)) return 'numeric'
  if (/date|time|stamp/.test(t)) return 'temporal'
  if (/bool|bit/.test(t)) return 'boolean'
  if (/blob|bytea|binary/.test(t)) return 'binary'
  if (/array|enum/.test(t)) return 'enumerated'
  return t || 'unknown'
}

/* ------------------------------------------------------------ estate lens -- */

/** The five capability flags a connector declares. Flags, not promises. */
const CAPABILITIES: Array<{ key: string; label: string; good: string; bad: string }> = [
  {
    key: 'incremental',
    label: 'Incremental',
    good: 'Reads only what changed since the last watermark.',
    bad: 'Every sync is a full read.',
  },
  {
    key: 'change_feed',
    label: 'Change feed',
    good: 'The source publishes changes; nothing has to be polled.',
    bad: 'No change feed — freshness comes from a poll interval.',
  },
  {
    key: 'deletes_detectable',
    label: 'Deletes seen',
    good: 'A removed row is detected.',
    bad: 'A watermark poll cannot see deletions: a row that vanishes leaves no updated_at behind.',
  },
  {
    key: 'schema_evolution',
    label: 'Schema drift',
    good: 'A column added or dropped upstream is detected and raised.',
    bad: 'Schema changes are not detected.',
  },
  {
    key: 'pushdown',
    label: 'Pushdown',
    good: 'Filters run at the source, so less data crosses the wire.',
    bad: 'Filters run after the read.',
  },
]

/**
 * Whether the Estate lens carries its five analysis panels under the source
 * picker. Off — every one of them is still reachable on the Schema and Profile
 * lenses, which is where the question they answer is actually asked.
 */
const SHOW_ESTATE_ANALYSIS = false

function EstateLens({
  lakeId,
  productId,
  connections,
  selection,
  objects,
  stats,
  loading,
  onChanged,
  onOpenProfile,
}: {
  lakeId: string
  productId?: string
  connections: any[]
  selection: any
  objects: FabricObject[]
  stats: FabricStats
  loading: boolean
  onChanged?: () => void
  onOpenProfile: () => void
}) {
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState<Set<string>>(new Set())
  const [saving, setSaving] = useState(false)
  const [selErr, setSelErr] = useState<HelixError | null>(null)

  async function save() {
    setSaving(true)
    setSelErr(null)
    try {
      // The scope that is on screen is the scope that gets written.
      //
      // This called `setLakeSources` unconditionally. Mounted under a product
      // — which it has been since the tab was routed there — choosing sources
      // silently rewrote the LAKE's selection, changing what every OTHER
      // product in that lake compiles from. A picker that edits a different
      // object than the one you are looking at is worse than one that refuses.
      if (productId) {
        await api.setProductSources(productId, { connection_ids: [...draft] })
      } else {
        await api.setLakeSources(lakeId, { connection_ids: [...draft] })
      }
      setEditing(false)
      onChanged?.()
    } catch (e) {
      setSelErr(e as HelixError)
    } finally {
      setSaving(false)
    }
  }

  const objectsBySource = useMemo(() => {
    const m = new Map<string, number>()
    for (const o of objects) m.set(o.connection_id, (m.get(o.connection_id) ?? 0) + 1)
    return m
  }, [objects])

  const nullPct = stats.columns ? Math.round((stats.nullable / stats.columns) * 100) : 0

  return (
    <div className="space-y-4">
      <MetricStrip>
        <StatTile
          icon={<Database size={18} />}
          label="Sources read"
          value={selection ? `${selection.bound}` : connections.length}
          caption={selection ? `of ${selection.available} your Catalogue offers` : 'Read in place'}
          tone={selection && !selection.chosen ? 'warn' : 'brand'}
        />
        <StatTile
          icon={<Table2 size={18} />}
          label="Objects discovered"
          value={loading ? '…' : stats.objects}
          tone="muted"
          caption={`${stats.tables} table(s) · ${stats.documents} document(s)`}
        />
        <StatTile
          icon={<Columns3 size={18} />}
          label="Columns catalogued"
          value={loading ? '…' : stats.columns}
          tone="muted"
          caption={`${nullPct}% declared nullable`}
        />
        {/* "DECLARED JOINS" IS GONE. It counted foreign-key constraints, which
            is a property of the schema rather than of this product's health,
            and its caption swung between "every table participates in a key"
            and a warning about orphans — a scolding on a screen whose job is
            to say what was read. The number still exists on the Relationships
            lens, where a join can be looked at rather than only counted, and
            the orphan figure still drives the completeness meter below. */}
      </MetricStrip>

      {/* ---- the sources themselves ---------------------------------- */}
      <Panel
        title={productId ? 'Sources this product compiles from' : 'Sources this lake compiles from'}
        icon={<Database size={15} />}
        sub={
          selection?.note && selection.note.length <= 80
            ? selection.note
            : `${connections.filter((c: any) => c.bound !== false).length} of ${connections.length} bound`
        }
        bodyClass="p-0"
        right={
          connections.length > 0 &&
          (editing ? (
            <div className="flex items-center gap-2">
              <button
                className="btn btn-light !px-2.5 !py-1 !text-[11.5px]"
                onClick={() => setEditing(false)}
              >
                Cancel
              </button>
              <button
                className="btn btn-brand !px-2.5 !py-1 !text-[11.5px]"
                disabled={saving}
                onClick={save}
              >
                {saving ? <Loader2 size={12} className="animate-spin" /> : <Check size={12} />}
                Save
              </button>
            </div>
          ) : (
            /* THE PRIMARY ACTION, STYLED AS ONE. A product that reads nothing
               compiles nothing, so on a fabric with `0 of 22 bound` this is the
               only thing on the screen worth pressing — and it was a grey
               `btn-light` at 11.5px, quieter than the tab strip above it. */
            <button
              className="btn btn-brand"
              onClick={() => {
                setDraft(new Set(connections.filter((c) => c.bound !== false).map((c) => c.id)))
                setSelErr(null)
                setEditing(true)
              }}
            >
              <SlidersHorizontal size={14} /> Choose sources
            </button>
          ))
        }
        footer={
          editing
            ? draft.size === 0
              ? `Nothing selected — a compile against this ${productId ? 'product' : 'lake'} is refused rather than quietly producing an empty graph.`
              : productId
                ? `${draft.size} of ${connections.length} selected for THIS product. The lake's own selection is untouched.`
                : `${draft.size} of ${connections.length} selected. Products inherit this unless they choose their own.`
            : undefined
        }
      >
        {selErr && (
          <div className="p-5 pb-0">
            <ErrorNote error={selErr} />
          </div>
        )}
        {connections.length === 0 ? (
          <Empty
            title="Your Catalogue has no approved sources."
            detail="A Department Admin approves connectors in Catalogue → Connections."
          />
        ) : (
          <SourcePicker
            connections={connections}
            editing={editing}
            draft={draft}
            objectsBySource={objectsBySource}
            onToggle={(id) => {
              const next = new Set(draft)
              next.has(id) ? next.delete(id) : next.add(id)
              setDraft(next)
            }}
            onToggleMany={(ids, on) => {
              const next = new Set(draft)
              for (const id of ids) on ? next.add(id) : next.delete(id)
              setDraft(next)
            }}
          />
        )}
      </Panel>

      {/* ---- the shape of what was discovered ------------------------
          HIDDEN — see `SHOW_ESTATE_ANALYSIS`. Five panels of schema analysis
          (column type families, structural health, object kinds, the source
          donut and the Value profiling pointer) sat under the source picker on
          the Estate lens. Each is a real reading, and each is reachable on the
          lens that owns it — Schema and Profile are two clicks away in the
          strip above. Stacked under a picker, they answered questions nobody
          had asked yet. */}
      {SHOW_ESTATE_ANALYSIS && loading && <Loading rows={3} />}

      {SHOW_ESTATE_ANALYSIS && !loading && stats.objects > 0 && (
        <>
          {/* Two columns rather than two rows. The type distribution is short
              and the source donut is tall, so side by side in a single grid
              they left a 300px void under the shorter one; nesting keeps each
              column packed and the page reads as two arguments, not six tiles. */}
          <div className="grid items-start gap-4 xl:grid-cols-3">
            <div className="space-y-4 xl:col-span-2">
              <ChartFrame
                title="What every column is made of"
                question="Columns by declared type family."
                // ACROSS THE STRUCTURED OBJECTS, not all of them. Documents no
                // longer contribute columns, so `stats.objects` here would
                // divide a real number by a population that did not produce it.
                source={`${stats.columns.toLocaleString()} column(s) across ${stats.tables} table(s). Counted from the catalogue — no rows were read.`}
              >
                <HBars
                  data={stats.byType}
                  labelWidth={110}
                  barHeight={22}
                  gap={9}
                  valueFormat={(n) => `${n}`}
                />
              </ChartFrame>

              <div className="grid items-start gap-4 sm:grid-cols-2">
                <Panel title="Structural health" icon={<Layers size={15} />}>
                  <div className="space-y-4">
                    <Meter
                      label="Columns declared NOT NULL"
                      right={`${stats.columns - stats.nullable} / ${stats.columns}`}
                      value={stats.columns - stats.nullable}
                      max={stats.columns}
                      tone="ok"
                    />
                    <Meter
                      label="Tables in a declared key"
                      right={`${stats.tables - stats.orphans} / ${stats.tables}`}
                      value={stats.tables - stats.orphans}
                      max={Math.max(1, stats.tables)}
                      tone={stats.orphans ? 'warn' : 'ok'}
                    />
                    <Meter
                      label="Objects with a sensitivity suggestion"
                      right={`${stats.flagged} / ${stats.objects}`}
                      value={stats.flagged}
                      max={Math.max(1, stats.objects)}
                      tone="brand"
                    />
                  </div>
                </Panel>

                <Panel title="Object kinds" icon={<FileText size={15} />}>
                  <div className="space-y-3">
                    <ProportionBar
                      height={10}
                      parts={stats.byKind.map((k, i) => ({
                        ...k,
                        color: VIZ.series[i % VIZ.series.length],
                      }))}
                    />
                    <div className="space-y-1.5">
                      {stats.byKind.map((k, i) => (
                        <div key={k.label} className="flex items-center gap-2 text-[12px]">
                          <span
                            aria-hidden
                            className="h-[9px] w-[14px] shrink-0 rounded-[2px]"
                            style={{ background: VIZ.series[i % VIZ.series.length] }}
                          />
                          <span className="capitalize text-ink-600">{k.label}</span>
                          <span className="figure ml-auto font-semibold text-ink-900">{k.value}</span>
                        </div>
                      ))}
                    </div>
                  </div>
                </Panel>
              </div>
            </div>

            <div className="space-y-4">
              <ChartFrame
                title="Where the objects are"
                question="Discovered objects by source."
                source="One discovery pass per source; a source that did not answer is excluded and named above."
              >
                <div className="flex flex-col items-center gap-4">
                  <DonutChart
                    data={stats.bySource.map((s, i) => ({
                      ...s,
                      color: VIZ.series[i % VIZ.series.length],
                    }))}
                    size={158}
                    thickness={25}
                    centerValue={stats.objects}
                    centerLabel="objects"
                  />
                  <div className="w-full space-y-1.5">
                    {stats.bySource.map((s, i) => (
                      <div key={s.label} className="flex items-center gap-2 text-[12px]">
                        <span
                          aria-hidden
                          className="h-[9px] w-[14px] shrink-0 rounded-[2px]"
                          style={{ background: VIZ.series[i % VIZ.series.length] }}
                        />
                        <span className="truncate text-ink-600">{s.label}</span>
                        <span className="figure ml-auto font-semibold text-ink-900">{s.value}</span>
                      </div>
                    ))}
                  </div>
                </div>
              </ChartFrame>

              <ProfilePointer onOpen={onOpenProfile} />
            </div>
          </div>
        </>
      )}

      {SHOW_ESTATE_ANALYSIS && !loading && stats.objects === 0 && connections.length > 0 && (
        <Panel title="Nothing discovered yet" icon={<Table2 size={15} />}>
          <Empty
            title="No objects have been catalogued from these sources."
            detail="Run a discovery pass on a connection in Catalogue → Connections. Discovery reads the catalogue, not the rows."
          />
        </Panel>
      )}
    </div>
  )
}

/**
 * The pointer to the data plane.
 *
 * This panel used to be an apology: profiling was not built, so it said so and
 * named the grant it would need. It is now a door — the statistics exist, they
 * are computed from the rows, and the only thing standing between the reader
 * and them is one deliberate click on one named table.
 *
 * It stays a panel rather than becoming a silent auto-run because the elevation
 * is the point. Structure is free; values are not.
 */
function ProfilePointer({ onOpen }: { onOpen: () => void }) {
  return (
    <Panel title="Value profiling" icon={<Gauge size={15} />} tone="brand">
      <div className="space-y-3">
        <div className="text-[12.5px] font-semibold text-ink-900">
          Measured from the rows, not inferred from the schema.
        </div>
        <div className="space-y-1.5 border-t border-ink-900/[0.06] pt-3">
          {[
            ['Completeness and null counts', 'per column'],
            ['Cardinality and candidate keys', 'per column'],
            ['Min · max · quartiles · std dev', 'numeric and temporal'],
            ['Value distributions', 'bucketed histogram'],
            ['Most frequent values', 'top 8, with counts'],
            ['Pattern coverage', 'email · uuid · code · phone'],
            ['Sample rows', 'as the source returned them'],
          ].map(([what, how]) => (
            <div key={what} className="flex items-baseline justify-between gap-3 text-[11.5px]">
              <span className="text-ink-600">{what}</span>
              <span className="shrink-0 text-ink-400">{how}</span>
            </div>
          ))}
        </div>
        <button className="btn btn-brand w-full !text-[12px]" onClick={onOpen}>
          <Gauge size={13} /> Open the Profile lens
        </button>
        <p className="text-[11px] leading-relaxed text-ink-400">
          Profiling reads rows and is ledgered against the object it touched. It runs when you
          ask it to, never on a page load.
        </p>
      </div>
    </Panel>
  )
}


/* ==========================================================================
   The source picker.
   --------------------------------------------------------------------------
   WHAT IT REPLACED. A flat two-column grid of cards, one per connection, each
   carrying a five-flag capability matrix. With 28 approved sources that is a
   wall roughly two screens tall, in no order, where choosing four things means
   reading twenty-eight cards — and the flags, which matter when you are
   diagnosing ONE source, are noise when you are picking several.

   Now it is a disclosure list grouped the way somebody thinks about their
   estate: by family, then by connector. Families collapse, a family header
   selects or clears everything under it, and the counts sit on the header so a
   collapsed group still says where you stand. The per-source detail did not
   disappear — it lives on the connection's own page in the Catalogue, which is
   where you go when the question is about one source.
   ========================================================================== */

/* `SOURCE_FAMILIES` AND `familyOf` WERE HERE, AND THEY HAD DRIFTED.
   Five regexes over the connector kind, maintained separately from the
   catalogue every other screen files sources by. Neither `box` nor `dropbox`
   matched any pattern, so two connectors this platform ships appeared under
   "Other sources" on this tab and under "Files & Storage" in Context Connect —
   the same source, two answers, and nothing on either screen admitting it.
   Replaced by `categoryForKind`, which reads the catalogue itself. */

function SourcePicker({
  connections,
  editing,
  draft,
  objectsBySource,
  onToggle,
  onToggleMany,
}: {
  connections: any[]
  editing: boolean
  draft: Set<string>
  objectsBySource: Map<string, number>
  onToggle: (id: string) => void
  onToggleMany: (ids: string[], on: boolean) => void
}) {
  const [q, setQ] = useState('')
  const [shut, setShut] = useState<Record<string, boolean>>({})

  const isOn = (c: any) => (editing ? draft.has(c.id) : c.bound !== false)

  /* GROUPED BY THE CONNECTOR CATALOGUE, not by a second taxonomy.
     `categoryForKind` reads `lib/connectorCatalog.ts` — the same list the
     Context Connect picker renders — so a source files itself the same way on
     both screens. The five regexes that used to live in this file are gone;
     they had already drifted, putting Box and Dropbox under "Other". */
  const groups = useMemo(() => {
    const needle = q.trim().toLowerCase()
    const rows = connections.filter(
      (c) =>
        !needle ||
        String(c.name ?? '').toLowerCase().includes(needle) ||
        String(c.key ?? '').toLowerCase().includes(needle) ||
        String(c.kind ?? '').toLowerCase().includes(needle),
    )
    const byTitle = new Map<string, { cat: CatalogueCategory; rows: any[] }>()
    for (const c of rows) {
      const cat = categoryForKind(c.kind)
      if (!byTitle.has(cat.title)) byTitle.set(cat.title, { cat, rows: [] })
      byTitle.get(cat.title)!.rows.push(c)
    }
    return [...byTitle.values()].sort(
      (a, b) => categoryOrder(a.cat.title) - categoryOrder(b.cat.title),
    )
  }, [connections, q])

  if (!groups.length) {
    return (
      <div className="p-4">
        <Empty title="No source matches that" />
      </div>
    )
  }

  return (
    <div className="p-4">
      {connections.length > 6 && (
        <input
          className="field-input mb-4 !h-[32px] !text-[12.5px]"
          placeholder="Filter sources by name, key or connector"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          aria-label="Filter sources"
        />
      )}

      <div className="grid gap-4 lg:grid-cols-2 2xl:grid-cols-3">
        {groups.map(({ cat, rows }) => {
          const bound = rows.filter(isOn).length
          /* The distinct vendors in this category, for the plate. Deduplicated
             by kind: eight PostgreSQL connections are one logo, not eight. */
          const kinds = [...new Set(rows.map((c) => String(c.kind ?? '')))].slice(0, 4)
          return (
            <div key={cat.title} className="hx-card-soft flex flex-col p-5">
              <div className="flex items-start justify-between gap-3">
                <div className="flex items-center gap-1.5">
                  {kinds.map((k) => (
                    <BrandMark key={k} kind={k} size={34} label="" />
                  ))}
                </div>
                {editing && (
                  <button
                    type="button"
                    className="btn btn-light !px-2 !py-0.5 !text-[11px]"
                    onClick={() =>
                      onToggleMany(rows.map((c) => c.id), bound < rows.length)
                    }
                  >
                    {bound < rows.length ? 'Select all' : 'Clear'}
                  </button>
                )}
              </div>

              <h3 className="mt-3.5 flex items-baseline gap-2 text-[14px] font-semibold text-ink-900">
                {cat.title}
                <span className="text-[11.5px] font-normal text-ink-400">
                  {bound} of {rows.length} bound
                </span>
              </h3>
              {/* The catalogue's own one-line description of the category. */}
              <p className="mt-1 text-[12px] leading-relaxed text-ink-600">{cat.blurb}</p>

              {/* CAPPED AND SCROLLED, so a category with eight connections
                  does not set the height of a row where its neighbour has one.
                  `max-h` rather than a fixed height: three rows should not
                  leave five rows' worth of empty card under them. */}
              <div className="mt-4 max-h-[15.5rem] space-y-px overflow-y-auto border-t border-ink-900/[0.07] pt-3">
                {rows.map((c) => {
                  const on = isOn(c)
                  const entry = catalogueEntryForKind(c.kind)
                  return (
                    <div
                      key={c.id}
                      onClick={() => editing && onToggle(c.id)}
                      className={cx(
                        'flex items-center gap-2.5 rounded-lg px-2 py-2',
                        editing && 'cursor-pointer hover:bg-paper-50',
                        !on && 'opacity-50',
                      )}
                    >
                      {editing && (
                        <span
                          className={cx(
                            'grid h-4 w-4 shrink-0 place-items-center rounded border',
                            on
                              ? 'border-[color:var(--o-ink)] bg-[color:var(--o-ink)] text-white'
                              : 'border-ink-900/25',
                          )}
                          aria-hidden
                        >
                          {on && <Check size={10} strokeWidth={3} />}
                        </span>
                      )}
                      <BrandMark kind={c.kind} size={26} label="" />
                      <span className="min-w-0 flex-1">
                        <span className="block truncate text-[12.5px] font-medium text-ink-900">
                          {c.name}
                        </span>
                        {/* WHAT THE SOURCE IS, not what this connection is
                            called. The catalogue's product name for the kind —
                            "PostgreSQL" where the row says "Neon HR Core" — so
                            a reader who does not recognise a connection name
                            still knows what system it reaches. */}
                        <span className="block truncate text-[11px] text-ink-500">
                          {entry?.name ?? String(c.kind ?? 'source')}
                        </span>
                      </span>
                      <span className="shrink-0 text-[11px] tabular-nums text-ink-400">
                        {objectsBySource.get(c.id) ?? c.objects ?? 0}
                      </span>
                      {c.status !== 'active' && <Badge tone="muted">{c.status}</Badge>}
                    </div>
                  )
                })}
              </div>
            </div>
          )
        })}
      </div>
    </div>
  )
}

function SourceCard({
  conn: c,
  on,
  editing,
  objects,
  productId,
  onToggle,
}: {
  conn: any
  on: boolean
  editing: boolean
  objects?: number
  productId?: string
  onToggle: () => void
}) {
  const caps = c.capabilities ?? {}
  return (
    <div
      onClick={onToggle}
      className={cx(
        'relative overflow-hidden rounded-xl border p-4 transition-all duration-200 ease-swift',
        editing && 'cursor-pointer hover:border-brand-500/40',
        on ? 'border-ink-900/[0.09] bg-paper' : 'border-dashed border-ink-900/[0.12] bg-paper-50 opacity-70',
      )}
    >
      <div className="flex items-start gap-2.5">
        {editing && (
          <span
            className={cx(
              'mt-0.5 grid h-4 w-4 shrink-0 place-items-center rounded border',
              on ? 'border-brand-500 bg-brand-500 text-white' : 'border-ink-900/20',
            )}
            aria-hidden
          >
            {on && <Check size={10} strokeWidth={3} />}
          </span>
        )}
        <span
          className={cx(
            'grid h-9 w-9 shrink-0 place-items-center rounded-xl ring-1 ring-inset',
            on ? 'grad-ember text-link ring-white/60' : 'bg-ink-900/[0.04] text-ink-400 ring-ink-900/[0.05]',
          )}
        >
          {c.kind === 'files' ? <FileText size={16} /> : <Database size={16} />}
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="truncate text-[13.5px] font-semibold text-ink-900">{c.name}</span>
            <Badge tone={c.status === 'active' ? 'ok' : 'muted'}>{c.status}</Badge>
            {!editing && c.bound === false && (
              <Chip
                variant="hollow"
                title={`Reachable in this workspace, but this ${productId ? 'product' : 'lake'} does not compile from it.`}
              >
                excluded
              </Chip>
            )}
          </div>
          <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-ink-500">
            <span className="font-mono">{c.kind}</span>
            <span
              title="The declared capture tier. Freshness honesty is a feature — no fake 'live' badges."
            >
              tier {c.capture_tier ?? 'T5'}
            </span>
            <span>{objects ?? c.objects ?? 0} object(s)</span>
            {c.read_only_verified && (
              <span
                className="font-medium text-ok"
                title="Read-only comes from the GRANT on the technical user, not from an OAuth scope — and it was verified, not assumed."
              >
                read-only verified
              </span>
            )}
          </div>
        </div>
      </div>

      {/* The capability matrix. Five declared flags, each a claim the platform
          will be held to — so a false one is drawn as plainly as a true one. */}
      <div className="mt-3 flex flex-wrap gap-1.5 border-t border-ink-900/[0.06] pt-3">
        {CAPABILITIES.map((cap) => {
          const yes = caps[cap.key] === true
          return (
            <span
              key={cap.key}
              title={yes ? cap.good : cap.bad}
              className={cx(
                'inline-flex items-center gap-1 rounded-md px-1.5 py-[3px] text-[10.5px] font-medium',
                yes ? 'bg-ok/10 text-ok' : 'bg-ink-900/[0.05] text-ink-400',
              )}
            >
              {yes ? <Check size={9} strokeWidth={3} /> : <X size={9} strokeWidth={3} />}
              {cap.label}
            </span>
          )
        })}
      </div>
    </div>
  )
}

/* ------------------------------------------------------------ schema lens -- */

function SchemaLens({
  objects,
  loading,
  stats,
  selectedId,
  onSelect,
  onProfile,
}: {
  objects: FabricObject[]
  loading: boolean
  stats: FabricStats
  selectedId: string | null
  onSelect: (id: string) => void
  onProfile: (id: string) => void
}) {
  const [q, setQ] = useState('')
  const [source, setSource] = useState('all')
  const [kind, setKind] = useState('all')

  const sources = useMemo(
    () => [...new Set(objects.map((o) => o.connection_name))].sort(),
    [objects],
  )

  const filtered = useMemo(() => {
    const needle = q.trim().toLowerCase()
    return objects
      .filter((o) => {
        if (source !== 'all' && o.connection_name !== source) return false
        if (kind !== 'all' && o.kind !== kind) return false
        if (!needle) return true
        return (
          o.name.toLowerCase().includes(needle) ||
          (o.schema ?? '').toLowerCase().includes(needle) ||
          o.columns.some((c) => c.name.toLowerCase().includes(needle))
        )
      })
      .sort((a, b) => a.name.localeCompare(b.name))
  }, [objects, q, source, kind])

  const selected = objects.find((o) => o.id === selectedId) ?? filtered[0] ?? null

  if (loading) return <Loading rows={5} />
  if (objects.length === 0)
    return (
      <Panel title="Schema" icon={<Table2 size={15} />}>
        <Empty
          title="No object has been catalogued."
          detail="Run a discovery pass on a source in Catalogue → Connections."
        />
      </Panel>
    )

  return (
    <div className="grid items-start gap-4 xl:grid-cols-[340px_minmax(0,1fr)]">
      {/* ---- the browser ------------------------------------------- */}
      <Panel title="Objects" icon={<Table2 size={15} />} bodyClass="p-0" className="xl:sticky xl:top-4">
        <div className="space-y-2 border-b border-ink-900/[0.06] p-3">
          <div className="relative">
            <Search
              size={14}
              className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-ink-400"
            />
            <input
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder="Table or column name…"
              className="input-search w-full"
              aria-label="Search objects and columns"
            />
          </div>
          <div className="flex flex-wrap gap-2">
            <SelectFilter
              label="Source"
              value={source}
              onChange={setSource}
              options={[
                { value: 'all', label: `All (${objects.length})` },
                ...sources.map((s) => ({ value: s, label: s })),
              ]}
            />
            <SelectFilter
              label="Kind"
              value={kind}
              onChange={setKind}
              options={[
                { value: 'all', label: 'All kinds' },
                ...stats.byKind.map((k) => ({ value: k.label, label: `${k.label} · ${k.value}` })),
              ]}
            />
          </div>
        </div>

        <ul className="max-h-[620px] overflow-y-auto">
          {filtered.length === 0 && (
            <li className="px-4 py-6 text-center text-[12px] text-ink-400">
              Nothing matches that.
            </li>
          )}
          {filtered.map((o) => {
            const active = selected?.id === o.id
            return (
              <li key={o.id}>
                <button
                  type="button"
                  onClick={() => onSelect(o.id)}
                  className={cx(
                    'flex w-full items-start gap-2.5 border-b border-ink-900/[0.04] px-4 py-2.5 text-left transition-colors',
                    active ? 'bg-brand-50/70' : 'hover:bg-paper-50',
                  )}
                >
                  <span
                    className={cx(
                      'mt-0.5 shrink-0',
                      active ? 'text-link' : 'text-ink-300',
                    )}
                  >
                    {o.kind === 'table' ? <Table2 size={14} /> : <FileText size={14} />}
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="flex items-center gap-1.5">
                      <span
                        className={cx(
                          'truncate text-[12.5px] font-medium',
                          active ? 'text-ink-900' : 'text-ink-700',
                        )}
                      >
                        {o.name}
                      </span>
                      {o.suggested_sensitivity && (
                        <span
                          className="h-1.5 w-1.5 shrink-0 rounded-full bg-warn"
                          title={`Suggested sensitivity: ${o.suggested_sensitivity}`}
                        />
                      )}
                    </span>
                    <span className="mt-0.5 flex items-center gap-2 text-[10.5px] text-ink-400">
                      <span className="truncate font-mono">
                        {o.schema ? `${o.schema}.` : ''}
                        {o.connection_name}
                      </span>
                      <span className="ml-auto shrink-0" title={`${o.columns.length} column(s)`}>
                        {o.columns.length}c
                      </span>
                      {o.foreign_keys.length > 0 && (
                        <span
                          className="shrink-0 text-link"
                          title={`${o.foreign_keys.length} declared foreign key(s)`}
                        >
                          {o.foreign_keys.length}fk
                        </span>
                      )}
                    </span>
                  </span>
                </button>
              </li>
            )
          })}
        </ul>
      </Panel>

      {/* ---- the object -------------------------------------------- */}
      {selected ? (
        <ObjectDetail object={selected} all={objects} onOpen={onSelect} onProfile={onProfile} />
      ) : (
        <Panel title="Pick an object" icon={<Table2 size={15} />}>
          <Empty title="Nothing selected." />
        </Panel>
      )}
    </div>
  )
}

/** One object: its identity, its columns as a real table, and its keys. */
/**
 * A document, described as a document.
 *
 * WHAT THIS DELIBERATELY DOES NOT DO YET: show the file. A viewer is the right
 * answer here — a reviewer checking an extraction needs the source, and
 * `editor_routes.concept_file` already streams one inline for exactly that
 * reason. It cannot serve THESE documents. That endpoint resolves a path under
 * `helix_connections.config.root_path`, which only the `files` connector has;
 * an `azure_blob` connection carries `container`/`account_name` and no root, so
 * the stream 404s with "the connection this file came from is gone".
 *
 * So a viewer needs a blob fetch behind that route first. Until it exists this
 * panel states what the catalogue actually knows rather than dressing four
 * catalogue columns up as a schema.
 */
function DocumentFacts({ o }: { o: any }) {
  const facts = [
    ['File', o.name],
    ['Source', o.connection_name],
    ['Path', o.schema_name ?? '—'],
  ].filter(([, v]) => v)

  return (
    <Panel
      title={o.name}
      icon={<FileText size={15} />}
      sub={`Catalogued from ${o.connection_name}. Helix stores the text it extracted, not the file.`}
    >
      <dl className="grid gap-x-8 gap-y-3 sm:grid-cols-2">
        {facts.map(([k, v]) => (
          <div key={String(k)} className="min-w-0">
            <dt className="text-[10.5px] font-semibold uppercase tracking-[0.1em] text-ink-400">
              {k}
            </dt>
            <dd className="mt-0.5 truncate font-mono text-[12px] text-ink-800" title={String(v)}>
              {String(v)}
            </dd>
          </div>
        ))}
      </dl>
      <p className="mt-4 text-[12px] leading-relaxed text-ink-500">
        A document has no columns, keys or nullability. Its meaning is in the
        passages the readers extracted from it — those are on the Semantic Model
        and in Atlas, against the concepts they produced.
      </p>
    </Panel>
  )
}

function ObjectDetail({
  object: o,
  all,
  onOpen,
  onProfile,
}: {
  object: FabricObject
  all: FabricObject[]
  onOpen: (id: string) => void
  onProfile: (id: string) => void
}) {
  /** Columns constrained by a declared foreign key, so the table can mark them. */
  const fkCols = useMemo(() => {
    const s = new Set<string>()
    for (const fk of o.foreign_keys ?? []) (fk.constrained_columns ?? []).forEach((c) => s.add(c))
    return s
  }, [o])

  /** Tables that point AT this one — the other half of the join. */
  const inbound = useMemo(
    () =>
      all
        .filter((x) => (x.foreign_keys ?? []).some((fk) => fk.referred_table === o.name))
        .map((x) => ({
          from: x,
          fks: (x.foreign_keys ?? []).filter((fk) => fk.referred_table === o.name),
        })),
    [all, o.name],
  )

  /** Columns a classification rule flagged, with the rule's own reason. */
  const flags = useMemo(() => {
    const m = new Map<string, { why: string; target?: string }>()
    for (const e of o.evidence ?? [])
      if (e.column && e.why) m.set(e.column, { why: e.why, target: e.target })
    return m
  }, [o])

  /**
   * Evidence, grouped by the reason rather than listed per column.
   *
   * One rule firing on six free-text columns produced six identical paragraphs
   * — the repetition read as six findings when it is one finding about six
   * columns, which is a materially different thing to a steward triaging it.
   */
  const evidenceGroups = useMemo(() => {
    const m = new Map<string, { why: string; target?: string; defect: boolean; columns: string[] }>()
    for (const e of o.evidence ?? []) {
      if (!e.why) continue
      const g = m.get(e.why) ?? { why: e.why, target: e.target, defect: !!e.defect, columns: [] }
      if (e.column) g.columns.push(e.column)
      g.defect = g.defect || !!e.defect
      m.set(e.why, g)
    }
    return [...m.values()].sort((a, b) => b.columns.length - a.columns.length)
  }, [o])

  const typeMix = useMemo(() => {
    const m = new Map<string, number>()
    for (const c of o.columns) {
      const t = normaliseType(c.type)
      m.set(t, (m.get(t) ?? 0) + 1)
    }
    return [...m.entries()]
      .map(([label, value], i) => ({ label, value, color: VIZ.series[i % VIZ.series.length] }))
      .sort((a, b) => b.value - a.value)
  }, [o])

  const nullable = o.columns.filter((c) => c.nullable).length

  /* IS THIS A RELATIONAL OBJECT AT ALL?
     A document has no schema. What the catalogue records for a PDF is four
     columns — `filename`, `extension`, `size_bytes`, `relative_path` — which
     are facts about the FILE, not fields inside it. Rendering them under
     "COLUMNS / NULLABLE / OUTBOUND KEYS", beside a foreign-key panel reading
     "no declared foreign key touches this object" and a donut breaking those
     four down by type family, describes a document as a badly-designed table.
     Every one of those panels is true and none of them is about the document.
     `isRelational` gates them; a document gets its own panel below. */
  const isRelational = o.kind === 'table' || o.kind === 'view'

  return (
    <div className="space-y-4">
      {!isRelational && <DocumentFacts o={o} />}
      {isRelational && (
      <Panel
        title={
          <span className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-[14px]">
              {o.schema ? <span className="text-ink-400">{o.schema}.</span> : null}
              {o.name}
            </span>
            <Chip variant="hollow">{o.kind}</Chip>
            {o.suggested_sensitivity && (
              <Badge tone="warn" title="A suggestion for a steward to confirm — never applied silently.">
                suggested · {o.suggested_sensitivity}
              </Badge>
            )}
          </span>
        }
        icon={o.kind === 'table' ? <Table2 size={15} /> : <FileText size={15} />}
        sub={`Declared structure, from ${o.connection_name}'s catalogue.`}
        bodyClass="p-0"
        right={
          o.kind === 'table' || o.kind === 'view' ? (
            <button
              className="btn btn-brand !px-2.5 !py-1 !text-[11.5px]"
              onClick={() => onProfile(o.id)}
              title="Read this table's rows and compute per-column statistics. Ledgered."
            >
              <Gauge size={12} /> Profile the rows
            </button>
          ) : undefined
        }
      >
        {/* The object's own figures, counted from its catalogue entry. */}
        <div className="grid grid-cols-2 divide-x divide-ink-900/[0.05] border-b border-ink-900/[0.05] sm:grid-cols-4">
          <MiniFigure label="Columns" value={o.columns.length} />
          <MiniFigure
            label="Nullable"
            value={`${nullable}`}
            note={o.columns.length ? `${Math.round((nullable / o.columns.length) * 100)}%` : undefined}
          />
          <MiniFigure label="Outbound keys" value={o.foreign_keys.length} />
          <MiniFigure label="Referenced by" value={inbound.length} />
        </div>

        {/* ---- the column table -------------------------------------- */}
        {o.columns.length === 0 ? (
          <Empty title="No columns catalogued for this object." />
        ) : (
          <div className="scroll-x">
            <table className="w-full min-w-[620px] border-collapse">
              <thead>
                <tr className="grad-steel-r">
                  {['#', 'Column', 'Type', 'Nullable', 'Key', 'Flags'].map((h, i) => (
                    <th
                      key={h}
                      className={cx(
                        'border-b border-ink-900/[0.08] px-3.5 py-2.5 text-[10.5px] font-semibold uppercase tracking-[0.09em] text-ink-500',
                        i === 0 ? 'w-[46px] text-right' : 'text-left',
                      )}
                    >
                      {h}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {[...o.columns]
                  .sort((a, b) => (a.position ?? 0) - (b.position ?? 0))
                  .map((c) => {
                    const isFk = fkCols.has(c.name)
                    const flag = flags.get(c.name)
                    return (
                      <tr
                        key={c.name}
                        className="border-b border-ink-900/[0.04] transition-colors last:border-0 hover:bg-brand-50/40"
                      >
                        <td className="px-3.5 py-2 text-right font-mono text-[11px] text-ink-300">
                          {c.position ?? '—'}
                        </td>
                        <td className="px-3.5 py-2">
                          <span className="font-mono text-[12.5px] font-medium text-ink-900">
                            {c.name}
                          </span>
                        </td>
                        <td className="px-3.5 py-2">
                          <span className="inline-flex items-center gap-1.5">
                            <span
                              aria-hidden
                              className="h-[9px] w-[9px] shrink-0 rounded-[2px]"
                              style={{ background: typeColour(normaliseType(c.type)) }}
                            />
                            <span className="font-mono text-[11.5px] text-ink-600">
                              {c.type ?? 'unknown'}
                            </span>
                          </span>
                        </td>
                        <td className="px-3.5 py-2">
                          {c.nullable ? (
                            <span className="text-[11.5px] text-ink-400">nullable</span>
                          ) : (
                            <span className="text-[11.5px] font-medium text-ok">NOT NULL</span>
                          )}
                        </td>
                        <td className="px-3.5 py-2">
                          {isFk ? (
                            <span
                              className="inline-flex items-center gap-1 rounded-md bg-brand-50 px-1.5 py-[3px] text-[10.5px] font-semibold text-link"
                              title="Constrained by a declared foreign key."
                            >
                              <Key size={9} /> FK
                            </span>
                          ) : (
                            <span className="text-ink-200">—</span>
                          )}
                        </td>
                        {/* A mark, not the sentence. One classification rule
                            fires on every free-text column in a table, so
                            printing its reason per row rendered the same
                            paragraph six times and drowned the columns it was
                            annotating. The reason is on the hover and, grouped,
                            in the evidence panel below. */}
                        <td className="px-3.5 py-2">
                          {flag ? (
                            <span
                              className="inline-flex items-center gap-1 rounded-md bg-warn/10 px-1.5 py-[3px] text-[10.5px] font-medium text-warn"
                              title={flag.why}
                            >
                              <ShieldAlert size={9} />
                              {flag.target ?? 'flagged'}
                            </span>
                          ) : (
                            <span className="text-ink-200">—</span>
                          )}
                        </td>
                      </tr>
                    )
                  })}
              </tbody>
            </table>
          </div>
        )}
      </Panel>
      )}

      {isRelational && (
      <div className="grid items-start gap-4 lg:grid-cols-2">
        {/* ---- keys, both directions ------------------------------- */}
        <Panel title="Declared relationships" icon={<KeyRound size={15} />} bodyClass="p-0">
          {o.foreign_keys.length === 0 && inbound.length === 0 ? (
            <Empty
              title="No declared foreign key touches this object."
            />
          ) : (
            <ul className="divide-y divide-ink-900/[0.05]">
              {o.foreign_keys.map((fk, i) => (
                <li key={`out${i}`} className="px-4 py-2.5">
                  <div className="flex flex-wrap items-center gap-1.5 text-[12px]">
                    <span className="rounded bg-ink-900/[0.05] px-1.5 py-0.5 font-mono text-[11px] text-ink-700">
                      {(fk.constrained_columns ?? []).join(', ')}
                    </span>
                    <span className="text-ink-400">→</span>
                    <button
                      type="button"
                      onClick={() => {
                        const t = all.find((x) => x.name === fk.referred_table)
                        if (t) onOpen(t.id)
                      }}
                      className="rounded bg-brand-50 px-1.5 py-0.5 font-mono text-[11px] font-medium text-link transition-colors hover:bg-brand-100"
                    >
                      {fk.referred_table}.{(fk.referred_columns ?? []).join(', ')}
                    </button>
                    <Badge tone="ok" className="ml-auto">
                      declared
                    </Badge>
                  </div>
                  {fk.constraint_name && (
                    <div className="mt-1 font-mono text-[10px] text-ink-300">
                      {fk.constraint_name}
                    </div>
                  )}
                </li>
              ))}
              {inbound.map((entry) =>
                entry.fks.map((fk, i) => (
                  <li key={`in${entry.from.id}${i}`} className="bg-paper-50/60 px-4 py-2.5">
                    <div className="flex flex-wrap items-center gap-1.5 text-[12px]">
                      <button
                        type="button"
                        onClick={() => onOpen(entry.from.id)}
                        className="rounded bg-paper px-1.5 py-0.5 font-mono text-[11px] font-medium text-ink-700 ring-1 ring-inset ring-ink-900/[0.08] transition-colors hover:text-link"
                      >
                        {entry.from.name}.{(fk.constrained_columns ?? []).join(', ')}
                      </button>
                      <span className="text-ink-400">→</span>
                      <span className="rounded bg-ink-900/[0.05] px-1.5 py-0.5 font-mono text-[11px] text-ink-700">
                        {(fk.referred_columns ?? []).join(', ')}
                      </span>
                      <span className="ml-auto text-[10.5px] text-ink-400">inbound</span>
                    </div>
                  </li>
                )),
              )}
            </ul>
          )}
        </Panel>

        {/* ---- this object's own composition ----------------------- */}
        <ChartFrame
          title="Column composition"
          question="This object's columns by declared type family."
          source="Counted from the catalogue entry. No values were read — see Value profiling on the Estate lens."
        >
          {typeMix.length === 0 ? (
            <Empty title="No columns to profile." />
          ) : (
            <div className="flex flex-wrap items-center gap-5">
              <DonutChart
                data={typeMix}
                size={140}
                thickness={22}
                centerValue={o.columns.length}
                centerLabel="columns"
              />
              <div className="min-w-[150px] flex-1 space-y-1.5">
                {typeMix.map((t) => (
                  <div key={t.label} className="flex items-center gap-2 text-[12px]">
                    <span
                      aria-hidden
                      className="h-[9px] w-[14px] shrink-0 rounded-[2px]"
                      style={{ background: t.color }}
                    />
                    <span className="text-ink-600">{t.label}</span>
                    <span className="figure ml-auto font-semibold text-ink-900">{t.value}</span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </ChartFrame>
      </div>
      )}

      {/* NO "WHY THIS WAS FLAGGED" PANEL. It rendered on every object,
          and on an unclassified estate its only content was a sentence
          saying no classification rules are configured — a permanent
          panel explaining that a feature is switched off. `evidenceGroups`
          is still computed and still drives the flags column in the table
          above; only this restatement of it is gone. */}
    </div>
  )
}

function MiniFigure({ label, value, note }: { label: string; value: ReactNode; note?: string }) {
  return (
    <div className="px-4 py-3">
      <div className="text-[10px] font-semibold uppercase tracking-[0.09em] text-ink-400">
        {label}
      </div>
      <div className="mt-1 flex items-baseline gap-1.5">
        <span className="figure text-[19px] font-semibold leading-none text-ink-900">{value}</span>
        {note && <span className="text-[11px] text-ink-400">{note}</span>}
      </div>
    </div>
  )
}

/** The type families share the estate palette, so the swatch means one thing. */
function typeColour(family: string): string {
  const order = ['text', 'numeric', 'temporal', 'boolean', 'binary', 'enumerated']
  const i = order.indexOf(family)
  return i >= 0 ? VIZ.series[i % VIZ.series.length] : VIZ.series[5]
}

/* ----------------------------------------------------------- canvas lens -- */

const CANVAS = {
  er: {
    title: 'How these tables relate',
    icon: <Link2 size={15} />,
    sub: 'Declared foreign keys, plus the join rules a human settled at MEDIATE.',
    empty:
      'No foreign key is declared between these tables and no join rule has been settled — a finding about the estate, not an empty screen.',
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

/**
 * The two canvases, which are the same component at two scopes.
 *
 * ER and lineage stay separate views rather than one "relationships" canvas:
 * merging them would put *"this metric is governed by that policy"* on the same
 * arrow as *"this column references that primary key"*, and a data engineer
 * reading it could not tell which arrows they are allowed to join on.
 *
 * **Provenance is drawn, not footnoted.** A declared foreign key is solid; a
 * relationship the platform inferred and nobody confirmed is dashed. A diagram
 * that presents a hypothesis as a fact is worse than none, because people plan
 * migrations from it.
 */
function CanvasLens({
  lakeId,
  productId,
  mode: initial,
}: {
  lakeId: string
  productId?: string
  mode: 'er' | 'lineage'
}) {
  const [mode, setMode] = useState<'er' | 'lineage' | 'columns'>(initial)
  const [root, setRoot] = useState<string | null>(null)
  const [selected, setSelected] = useState<string | null>(null)
  const [openPath, setOpenPath] = useState<string | null>(null)

  useEffect(() => {
    setMode(initial)
    setRoot(null)
  }, [initial])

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
  const view = CANVAS[mode]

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
            {initial === 'lineage' && (
              <Segmented
                size="sm"
                value={mode}
                onChange={(v: any) => {
                  setMode(v)
                  setRoot(null)
                }}
                options={[
                  { value: 'lineage', label: 'Table level', title: 'What feeds what' },
                  {
                    value: 'columns',
                    label: 'Column level',
                    title:
                      'What exactly breaks if this column changes — parsed from governed bindings and recipes',
                  },
                ]}
              />
            )}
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
            <span title="Assets with no relationship in this view are not drawn. That is a finding about the estate — not a filter hiding data.">
              {nodes.length - connected.length} unconnected, not drawn
            </span>
          )}
          {data.truncated && <Badge tone="warn">Capped at {data.cap}</Badge>}
          <span className="ml-auto">
            Derived when you open it — there is no stored lineage table, so nothing here can go
            stale behind your back.
          </span>
        </div>
      )}

      {/* Resolutions the parser refused to guess at. Listed, not drawn — a
          lineage diagram that guesses is worse than one that says it cannot
          tell, because the guess is indistinguishable from the facts around it. */}
      {mode === 'columns' && (data?.unresolved?.length ?? 0) > 0 && (
        <Panel
          title="Could not resolve — listed instead of guessed"
          icon={<Columns3 size={15} />}
          tone="warn"
        >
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
              <Badge
                tone={sel.sensitivity === 'confidential' || sel.sensitivity === 'pii' ? 'warn' : 'muted'}
              >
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

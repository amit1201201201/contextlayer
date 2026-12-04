import { useEffect, useMemo, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import {
  ArrowLeft,
  Columns3,
  Database,
  FlaskConical,
  Link2,
  Loader2,
  Maximize2,
  Minimize2,
  RefreshCw,
  ScrollText,
  Search,
  Settings2,
  ShieldCheck,
  Table2,
  Trash2,
} from 'lucide-react'
import { BrandMark } from '../../components/BrandMark'
import { LineageFlow, type LineageAsset, type LineageLink } from '../../components/canvas/LineageFlow'
import {
  buildDirectedIndex,
  initCanvasState,
  expandNode,
  collapseNode,
  computeVisible,
  type CanvasState,
} from '../../components/canvas/relationshipCanvasState'
import { api, useApi, useAsync, type HelixError } from '../../lib/api'
import { dateTime, ago as relativeTime } from '../../lib/format'
import { ago } from '../areas/Dashboard'
import {
  CLASSIFICATION_HELP,
  ClassificationStatus,
  ClassificationWhy,
  sharedClassificationReasons,
} from './ClassificationEvidence'
import {
  Badge,
  Chip,
  CodeBlock,
  Empty,
  ErrorNote,
  Field,
  Loading,
  Metric,
  Section,
  Segmented,
  Select,
  cx,
} from '../../components/ui'

/**
 * One bound source, in full.
 *
 * The Connections board answers *is it up*. This answers the two questions that
 * follow — **what does it hold** and **has it been reliable** — and it is where
 * the operator lands from every row on that board, from the command palette,
 * and from a failing test.
 *
 * Reliability needs **history, not a latest row**: a source that failed four
 * times this week and passed once is not the same source as one that has always
 * passed, and the board cannot tell them apart. So the test tab is a list, and
 * a failure keeps its grant script attached — the fix stays one copy away long
 * after the failure scrolled off the board.
 */
type Tab = 'objects' | 'relationships' | 'tests' | 'config'

export function ConnectionDetail() {
  const { connectionId = '' } = useParams()
  const navigate = useNavigate()
  const [tab, setTab] = useState<Tab>('objects')
  const [busy, setBusy] = useState<null | 'test' | 'discover' | 'delete'>(null)
  const [actionError, setActionError] = useState<HelixError | null>(null)
  const [confirming, setConfirming] = useState(false)
  const [forceNeeded, setForceNeeded] = useState<any[] | null>(null)
  const [relRoot, setRelRoot] = useState<string | null>(null)
  const [relFullscreen, setRelFullscreen] = useState(false)

  const conn = useApi<any>(() => api.connection(connectionId), [connectionId])
  const objs = useApi<any>(() => api.connectionObjects(connectionId), [connectionId])

  const c = conn.data
  const objects: any[] = objs.data?.objects ?? []
  // The same rule the API applies (app/connect/object_counts.py): `prefix` and
  // `folder` rows are CONTAINERS, and what a reader counts is the files inside
  // them. Everything else is one row per real object.
  const itemCount = objects.reduce(
    (n, o) =>
      n + (o.kind === 'prefix' || o.kind === 'folder' ? (o.columns?.length ?? 0) : 1),
    0,
  )

  /** Declared foreign keys, flattened across objects into readable pairs. */
  const relationships = useMemo(() => {
    const out: { from: string; to: string; cols: string; toCols: string }[] = []
    for (const o of objects) {
      for (const fk of o.foreign_keys ?? []) {
        const toTable = fk.references_table ?? fk.referred_table
        if (!toTable) continue
        const fromCols = fk.constrained_columns ?? (fk.column ? [fk.column] : [])
        const toCols = fk.referred_columns ?? (fk.references_column ? [fk.references_column] : [])
        out.push({
          from: o.name,
          to: toTable,
          cols: fromCols.join(', '),
          toCols: toCols.join(', '),
        })
      }
    }
    return out
  }, [objects])

  /**
   * The same declared foreign keys, projected into the id-keyed graph the
   * relationship canvas draws from — built once, entirely client-side, from
   * `objects` the Objects tab already fetched. No second API call: expanding
   * a node in the canvas below only changes what's *rendered* out of this
   * same graph, never triggers a fetch.
   */
  const relGraph = useMemo(() => buildRelationshipGraph(objects), [objects])

  async function run(what: 'test' | 'discover') {
    setBusy(what)
    setActionError(null)
    try {
      if (what === 'test') await api.testConnection(connectionId)
      else await api.discoverConnection(connectionId)
      conn.reload()
      objs.reload()
    } catch (e) {
      setActionError(e as HelixError)
    } finally {
      setBusy(null)
    }
  }

  async function remove(force = false) {
    setBusy('delete')
    setActionError(null)
    try {
      await api.deleteConnection(connectionId, force)
      navigate('/catalogue/connections')
    } catch (e) {
      const err = e as HelixError
      const ns = (err as any)?.details?.namespaces
      if (ns?.length) setForceNeeded(ns)
      else setActionError(err)
    } finally {
      setBusy(null)
    }
  }

  if (conn.loading) return <Loading rows={6} />
  if (conn.error) return <ErrorNote error={conn.error} />
  if (!c) return null

  const lastTest = c.tests?.[0]
  const failures = (c.tests ?? []).filter((t: any) => !t.ok).length

  const dialog = confirming && (
    <div className="fixed inset-0 z-50 grid place-items-center p-4">
      <div
        className="absolute inset-0 bg-ink-900/25 backdrop-blur-[2px]"
        onClick={() => {
          setConfirming(false)
          setForceNeeded(null)
        }}
      />
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Remove source"
        className="relative w-full max-w-[500px] overflow-hidden rounded-2xl border border-ink-900/10 bg-paper shadow-overlay"
      >
        <div className="px-5 py-4">
          <h3 className="heading-intro">
            {forceNeeded ? 'This source has been compiled' : `Remove ${c.name}?`}
          </h3>
          {!forceNeeded ? (
            <p className="mt-2 text-[12.5px] leading-relaxed text-ink-600">
              The connection, its discovery history and its stored key are removed. The
              ledger keeps a record of the connection after it's removed.
            </p>
          ) : (
            <>
              <p className="mt-2 text-[12.5px] leading-relaxed text-ink-600">
                {forceNeeded.length} namespace{forceNeeded.length === 1 ? ' was' : 's were'}{' '}
                compiled from this source. Removing it leaves those concepts without a
                source — they will remain visible but unbacked by real data.
              </p>
              <div className="mt-3 max-h-40 overflow-y-auto rounded-lg border border-warn/25 bg-warn/[0.05]">
                {forceNeeded.map((n: any) => (
                  <div
                    key={`${n.lake}:${n.namespace}`}
                    className="border-b border-ink-900/[0.05] px-3 py-1.5 text-[11.5px] last:border-0"
                  >
                    <span className="font-mono text-ink-700">{n.namespace}</span>
                    <span className="text-ink-400"> in {n.lake}</span>
                  </div>
                ))}
              </div>
            </>
          )}
          {actionError && (
            <div className="mt-3">
              <ErrorNote error={actionError} />
            </div>
          )}
        </div>
        <div className="flex items-center justify-end gap-2 border-t border-ink-900/[0.07] bg-paper-50 px-5 py-3">
          <button
            className="btn btn-light"
            onClick={() => {
              setConfirming(false)
              setForceNeeded(null)
            }}
          >
            Cancel
          </button>
          <button
            className="btn btn-brand"
            disabled={busy === 'delete'}
            onClick={() => remove(Boolean(forceNeeded))}
          >
            {busy === 'delete' ? (
              <Loader2 size={14} className="animate-spin" />
            ) : (
              <Trash2 size={14} />
            )}
            {forceNeeded ? 'Remove anyway' : 'Remove'}
          </button>
        </div>
      </div>
    </div>
  )

  return (
    <div className="space-y-5 animate-fade-up">
      {dialog}

      <Link
        to="/catalogue/connections"
        className="inline-flex items-center gap-1.5 text-[12px] text-ink-500 hover:text-brand-600"
      >
        <ArrowLeft size={13} /> Connections
      </Link>

      {/* ---- identity ---------------------------------------------------- */}
      <div className="panel overflow-hidden">
        <div className="flex flex-wrap items-start justify-between gap-4 p-5">
          <div className="flex min-w-0 items-center gap-3.5">
            <BrandMark kind={c.connector_kind} size={44} label="" />
            <div className="min-w-0">
              <h1 className="heading-page">{c.name}</h1>
              <div className="mt-1 flex flex-wrap items-center gap-2 font-mono text-[11px] text-ink-400">
                <span>{c.key}</span>
                <span className="text-ink-200">·</span>
                <span>
                  {c.connector_kind} {c.connector_version}
                </span>
                <span className="text-ink-200">·</span>
                <span>{c.auth_method}</span>
              </div>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              className="btn btn-light"
              disabled={busy !== null}
              onClick={() => run('test')}
              title="Reach the source and attempt a write inside a transaction that is rolled back."
            >
              {busy === 'test' ? (
                <Loader2 size={14} className="animate-spin" />
              ) : (
                <FlaskConical size={14} />
              )}
              Test
            </button>
            <button
              className="btn btn-light"
              disabled={busy !== null}
              onClick={() => run('discover')}
              title="Re-read structure. Existing concepts are untouched — discovery proposes, it never writes meaning."
            >
              {busy === 'discover' ? (
                <Loader2 size={14} className="animate-spin" />
              ) : (
                <RefreshCw size={14} />
              )}
              Re-discover
            </button>
            <button
              className="btn btn-light hover:!border-danger hover:!text-danger"
              disabled={busy !== null}
              onClick={() => setConfirming(true)}
            >
              <Trash2 size={14} /> Remove
            </button>
          </div>
        </div>

        {c.status !== 'active' && (
          <div className="border-t border-warn/25 bg-warn/[0.06] px-5 py-2.5 text-[12px] text-ink-700">
            This source is <strong>{c.status}</strong>
            {c.paused_reason ? ` — ${c.paused_reason}` : ''}. Nothing reads from it while
            it is not active.
          </div>
        )}
        {actionError && !confirming && (
          <div className="border-t border-ink-900/[0.06] p-4">
            <ErrorNote error={actionError} />
          </div>
        )}
      </div>

      {/* ---- the two numbers ----------------------------------------------
          Read-only/write-capable and capture tier used to live here too, but
          as headline KPIs they didn't hold up across the connector catalogue:
          "verified" means a real GRANT/write check for the SQL family and is
          a hardcoded constant for most SaaS/API connectors, and capture tier
          is jargon (T4) a reader has to decode. Both are still surfaced where
          they're actually actionable — read-only per attempt in the Tests
          tab, capture cadence as an editable "Sync frequency" in Configuration. */}
      <div className="grid gap-3 sm:grid-cols-2">
        <Metric
          icon={<Table2 size={19} />}
          label="Objects discovered"
          value={c.objects}
          tone="brand"
        />
        <Metric
          icon={<FlaskConical size={19} />}
          label="Last test"
          value={!lastTest ? 'never' : lastTest.ok ? 'passed' : lastTest.failure_class}
          tone={!lastTest ? 'muted' : lastTest.ok ? 'ok' : 'danger'}
          hint={lastTest ? ago(lastTest.at) : 'This source has not been reached yet'}
        />
      </div>

      {/* ---- what a compile made of it ----------------------------------- */}
      {c.compiled_into?.length > 0 && (
        <div className="panel flex flex-wrap items-center gap-2 px-4 py-3 text-[12px] text-ink-600">
          <Database size={14} className="text-brand-500" />
          <span>Compiled into</span>
          {c.compiled_into.map((n: any) => (
            <Link key={`${n.lake_id}:${n.namespace}`} to={`/lakes/${n.lake_id}`}>
              <Chip variant="light" title={`namespace ${n.namespace} in ${n.lake}`}>
                {n.namespace}
                <span className="ml-1 text-ink-400">{n.lake}</span>
              </Chip>
            </Link>
          ))}
          <span className="text-ink-400">— concepts here are grounded in this source.</span>
        </div>
      )}

      {/* ---- tabs --------------------------------------------------------- */}
      <Section
        title={
          {
            objects: 'Discovered structure',
            relationships: 'Declared relationships',
            tests: 'Test history',
            config: 'Configuration',
          }[tab]
        }
        icon={
          {
            objects: <Columns3 size={15} />,
            relationships: <Link2 size={15} />,
            tests: <ScrollText size={15} />,
            config: <Settings2 size={15} />,
          }[tab]
        }
        sub={
          {
            objects: 'Table and column structure only — row-level values are never read here.',
            relationships: 'Read from the source’s own foreign keys, not inferred.',
            tests: 'Full test history — every manual Test, plus scheduled checks the moment reachability changed.',
            config: 'What this connection was configured with. Secrets are stored in the vault and never shown.',
          }[tab]
        }
        right={
          <Segmented<Tab>
            size="sm"
            ariaLabel="Connection detail view"
            value={tab}
            onChange={setTab}
            options={[
              // `itemCount`, not `objects.length`. A bucket is ONE catalogue
              // row holding its files, so the array length says 1 where the
              // metric directly above says 6 — the same number, twice, on one
              // screen, disagreeing with itself.
              { value: 'objects', label: `Objects ${itemCount ? `· ${itemCount}` : ''}` },
              {
                value: 'relationships',
                label: `Relationships ${relationships.length ? `· ${relationships.length}` : ''}`,
              },
              {
                value: 'tests',
                label: `Tests ${failures ? `· ${failures} failed` : ''}`,
              },
              { value: 'config', label: 'Configuration' },
            ]}
          />
        }
        bodyClass="p-0"
      >
        {/* min-height matches the canvas's fixed 520px below. The canvas stays
            `position: absolute` (see the comment on it) so it never
            contributes to this container's height itself — without an
            explicit floor here, the Relationships tab renders into a
            zero-height box the moment no OTHER (in-flow) tab is active,
            which reads as "the canvas is empty" when it's actually just
            been laid out into nothing. */}
        <div className="relative" style={{ minHeight: 520 }}>
          {tab === 'objects' && <ObjectsTab loading={objs.loading} objects={objects} />}
          {tab === 'tests' && <TestsTab tests={c.tests ?? []} />}
          {tab === 'config' && <ConfigTab conn={c} onSaved={conn.reload} />}
          {/* Always mounted, never unmounted, so a reader's exploration —
              drag positions, expand/collapse state — survives a trip to
              another tab and back. `visibility: hidden` rather than
              `display: none`: React Flow measures its container via
              ResizeObserver at mount and does not reliably recover once
              that container reports zero size, so the wrapper keeps its
              real dimensions (matching the fixed height passed to
              LineageFlow) at all times regardless of which tab shows. */}
          {/* FULLSCREEN IS A CHANGE OF BOX, NOT OF MOUNT. The canvas keeps its
              node positions, expansions and root because the element is never
              remounted -- it is the same div with different geometry. React
              Flow recovers from a resize; it does not reliably recover from a
              remount or from a container that reports zero size. */}
          <div
            style={
              relFullscreen
                ? {
                    position: 'fixed',
                    inset: 0,
                    zIndex: 60,
                    background: 'var(--paper, #fff)',
                    visibility: 'visible',
                    pointerEvents: 'auto',
                  }
                : {
                    position: 'absolute',
                    top: 0,
                    left: 0,
                    width: '100%',
                    height: 520,
                    visibility: tab === 'relationships' ? 'visible' : 'hidden',
                    pointerEvents: tab === 'relationships' ? 'auto' : 'none',
                    zIndex: tab === 'relationships' ? undefined : -1,
                  }
            }
          >
            <RelationshipsTab
              graph={relGraph}
              rootId={relRoot}
              onRootChange={setRelRoot}
              connectionId={connectionId}
              active={tab === 'relationships'}
              fullscreen={relFullscreen}
              onToggleFullscreen={() => setRelFullscreen((v) => !v)}
            />
          </div>
        </div>
      </Section>
    </div>
  )
}

// --------------------------------------------------------------------------
//  Objects
// --------------------------------------------------------------------------
function ObjectsTab({
  loading,
  objects,
}: {
  loading: boolean
  objects: any[]
}) {
  const sharedWhy = sharedClassificationReasons(objects)
  const [open, setOpen] = useState<string | null>(null)

  if (loading) return <Loading rows={4} />
  if (!objects.length)
    return (
      <Empty
        icon={<Table2 size={19} />}
        title="Nothing discovered yet."
      />
    )

  return (
    <>
      <ClassificationStatus reasons={sharedWhy} />
      <div className="overflow-x-auto">
        <table className="tbl">
          <thead>
            <tr>
              <th>Object</th>
              <th>Kind</th>
              {/* `!` forces `!important` — `.tbl thead th` sets `text-align:
                  left` through a three-part selector that outranks a bare
                  `.text-right` utility on the header regardless of source
                  order (see Connections.tsx for the same fix). */}
              <th className="!text-right">Fields</th>
              <th title={CLASSIFICATION_HELP}>Sensitivity suggestion</th>
              <th title="Matched tenant rule. Hover a value for the full evidence.">Rule match</th>
            </tr>
          </thead>
          <tbody>
            {objects.map((o) => {
              const tabular = o.kind === 'table' || o.kind === 'view'
              const expanded = open === o.id
              return (
                <>
                  <tr
                    key={o.id}
                    className={cx(tabular && 'cursor-pointer')}
                    onClick={() => tabular && setOpen(expanded ? null : o.id)}
                  >
                    <td>
                      <span className="font-medium text-ink-900">{o.name}</span>
                      {/* ONE FILE, READ TWO WAYS. A workbook with a header row
                          is discovered as a TABLE (queryable, joinable) and as a
                          DOCUMENT (citable), because both are ordinary questions
                          of the same sheet. Unsaid, the catalogue shows more
                          rows than there are files and reads as duplicated. */}
                      {o.paired_with && (
                        <div className="mt-0.5 text-[10.5px] text-ink-400">
                          {o.kind === 'table' || o.kind === 'view'
                            ? `the table in ${o.paired_with}`
                            : `also catalogued as ${o.paired_with}`}
                        </div>
                      )}
                      {o.schema && (
                        <span className="ml-1.5 font-mono text-[10.5px] text-ink-300">
                          {o.schema}
                        </span>
                      )}
                    </td>
                    <td className="text-[11.5px] text-ink-500">{o.kind}</td>
                    {/* A document has no columns — showing a number invites
                        somebody to go looking for a schema that isn't there.

                        A CONTAINER IS THE EXCEPTION and was being swept up by
                        that rule: `prefix` and `folder` rows carry their FILES
                        in `columns`, so blanking them printed "—" on the one
                        row whose number the reader came for. Labelled, because
                        a bare 6 under a "Fields" heading is the same confusion
                        in a smaller box. */}
                    <td className="text-right font-mono text-[12px] text-ink-600">
                      {tabular ? (
                        (o.columns ?? []).length
                      ) : o.kind === 'prefix' || o.kind === 'folder' ? (
                        <span title="Files inside this container">
                          {(o.columns ?? []).length} files
                        </span>
                      ) : (
                        <span className="text-ink-300">—</span>
                      )}
                    </td>
                    <td>
                      {o.suggested_sensitivity ? (
                        <Badge tone={o.suggested_sensitivity === 'pii' ? 'warn' : 'muted'}>
                          {o.suggested_sensitivity}
                          {o.confidence ? ` · ${o.confidence}` : ''}
                        </Badge>
                      ) : (
                        <span className="text-[11.5px] text-ink-300">none suggested</span>
                      )}
                    </td>
                    <td className="max-w-[380px] text-[11px] leading-snug text-ink-500">
                      <ClassificationWhy evidence={o.evidence} shared={sharedWhy} />
                    </td>
                  </tr>
                  {expanded && (
                    <tr key={`${o.id}-cols`}>
                      <td colSpan={5} className="!bg-paper-50 !py-3">
                        <div className="flex flex-wrap gap-1.5">
                          {(o.columns ?? []).map((col: any) => (
                            <span
                              key={col.name ?? col}
                              className="rounded-md border border-ink-900/[0.08] bg-paper px-2 py-1 font-mono text-[11px] text-ink-700"
                            >
                              {col.name ?? col}
                              {col.type && (
                                <span className="ml-1.5 text-ink-300">{col.type}</span>
                              )}
                            </span>
                          ))}
                        </div>
                      </td>
                    </tr>
                  )}
                </>
              )
            })}
          </tbody>
        </table>
      </div>
    </>
  )
}

// --------------------------------------------------------------------------
//  Relationships
// --------------------------------------------------------------------------

/**
 * `objects[]` (with each object's own declared `foreign_keys`) projected into
 * the id-keyed graph the canvas draws from. Declared FKs reference the
 * *table name*, not an id — this is the one seam: object ids are real and
 * stable (`o.id`), so every node in the graph is keyed by that id, and a name
 * is resolved to an id once here, up front, exactly the way the flattened
 * table view above already matched FKs to objects (by name only).
 */
function buildRelationshipGraph(objects: any[]) {
  const assetById = new Map<string, LineageAsset>()
  const idByName = new Map<string, string>()
  objects.forEach((o) => {
    if (!o?.id) return
    assetById.set(o.id, {
      id: o.id,
      path: [o.schema, o.name].filter(Boolean).join('/'),
      title: o.name,
      node_type: o.kind ?? 'table',
      namespace: o.schema ?? null,
      columns: (o.columns ?? []).map((col: any) => ({
        name: col.name,
        type: col.type,
        nullable: col.nullable,
        primary_key: col.primary_key,
      })),
    })
    if (o.name && !idByName.has(o.name)) idByName.set(o.name, o.id)
  })

  const linksAll: LineageLink[] = []
  const seen = new Set<string>()
  objects.forEach((o) => {
    if (!o?.id) return
    for (const fk of o.foreign_keys ?? []) {
      const toName = fk.references_table ?? fk.referred_table
      if (!toName) continue
      const toId = idByName.get(toName)
      // A declared FK pointing at a table this connection didn't discover
      // (a different schema, a system table) has no node to draw it to —
      // dropped here rather than drawn to nowhere.
      if (!toId || toId === o.id) continue
      const fromCols: string[] = fk.constrained_columns ?? (fk.column ? [fk.column] : [])
      const toCols: string[] = fk.referred_columns ?? fk.references_columns ?? (fk.references_column ? [fk.references_column] : [])
      const key = `${o.id}->${toId}:${fk.constraint_name ?? fromCols.join(',') ?? ''}`
      if (seen.has(key)) continue
      seen.add(key)
      linksAll.push({
        id: key,
        from: o.id,
        to: toId,
        edge_type: 'foreign_key',
        provenance: 'declared',
        columns: fromCols.length ? fromCols.map((c, i) => ({ from: c, to: toCols[i] ?? toCols[0] ?? '' })) : undefined,
      })
    }
  })

  const neighborsOf = new Map<string, Set<string>>()
  linksAll.forEach((l) => {
    if (!neighborsOf.has(l.from)) neighborsOf.set(l.from, new Set())
    if (!neighborsOf.has(l.to)) neighborsOf.set(l.to, new Set())
    neighborsOf.get(l.from)!.add(l.to)
    neighborsOf.get(l.to)!.add(l.from)
  })

  const byDegree = [...assetById.values()].sort((a, b) => {
    const da = neighborsOf.get(a.id)?.size ?? 0
    const db = neighborsOf.get(b.id)?.size ?? 0
    return db - da || a.title.localeCompare(b.title)
  })

  return { assetById, linksAll, neighborsOf, byDegree }
}

/** `localStorage`-backed drag-position cache, keyed by connection — not a backend field. */
function loadPosCache(key: string): Map<string, { x: number; y: number }> {
  try {
    const raw = localStorage.getItem(key)
    if (!raw) return new Map()
    const obj = JSON.parse(raw) as Record<string, { x: number; y: number }>
    return new Map(Object.entries(obj))
  } catch {
    return new Map()
  }
}
function savePosCacheEntry(key: string, id: string, pos: { x: number; y: number }) {
  try {
    const raw = localStorage.getItem(key)
    const obj = raw ? (JSON.parse(raw) as Record<string, { x: number; y: number }>) : {}
    obj[id] = pos
    localStorage.setItem(key, JSON.stringify(obj))
  } catch {
    // Best-effort — a full localStorage or private-browsing mode should not
    // break the canvas, just skip persistence for this drag.
  }
}

function RelationshipsTab({
  graph,
  rootId,
  onRootChange,
  connectionId,
  active,
  fullscreen,
  onToggleFullscreen,
}: {
  graph: ReturnType<typeof buildRelationshipGraph>
  rootId: string | null
  onRootChange: (id: string | null) => void
  connectionId: string
  fullscreen: boolean
  onToggleFullscreen: () => void
  /** Whether the Relationships tab is the one currently showing — this
   *  component stays mounted under `visibility: hidden` while another tab
   *  is active (see the wrapper in the parent) so exploration state
   *  survives the trip, but the canvas's own focus/dim state should not:
   *  see `FlowCanvas`'s `active` prop. */
  active: boolean
}) {
  const { assetById, linksAll, neighborsOf, byDegree } = graph
  const [query, setQuery] = useState('')
  const [pickerOpen, setPickerOpen] = useState(false)

  /** The canvas takes a number, so fullscreen has to measure. The 320 floor is
   *  load-bearing: React Flow does not reliably recover from a container that
   *  reports zero size, and a very short window would otherwise get close. */
  const TOOLBAR_H = 44
  const [viewportH, setViewportH] = useState(
    () => (typeof window === 'undefined' ? 900 : window.innerHeight),
  )
  useEffect(() => {
    if (!fullscreen) return
    const onResize = () => setViewportH(window.innerHeight)
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onToggleFullscreen()
    }
    onResize()
    window.addEventListener('resize', onResize)
    window.addEventListener('keydown', onKey)
    // The page behind must not scroll under a fixed overlay.
    const prevOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      window.removeEventListener('resize', onResize)
      window.removeEventListener('keydown', onKey)
      document.body.style.overflow = prevOverflow
    }
  }, [fullscreen, onToggleFullscreen])
  const canvasHeight = fullscreen ? Math.max(320, viewportH - TOOLBAR_H) : 520
  const [canvas, setCanvas] = useState<CanvasState | null>(null)
  const [canvasRoot, setCanvasRoot] = useState<string | null>(null)
  const [pending, setPending] = useState<{ target: string } | null>(null)

  const index = useMemo(
    () => buildDirectedIndex(linksAll, (id) => assetById.get(id)?.title ?? id),
    [linksAll, assetById],
  )

  // No table has been explicitly picked yet — default to the busiest one
  // (most FK relationships) so the canvas renders immediately instead of
  // gating behind a picker. Derived rather than written back into `rootId`
  // itself, so it keeps tracking the busiest table (e.g. across a
  // re-discover) right up until the reader actually picks one of their own.
  const effectiveRootId = rootId ?? byDegree[0]?.id ?? null

  // A fresh CanvasState whenever the effective root actually changes
  // underneath us (including the very first render, auto-rooted). Every
  // node starts collapsed except the root itself — `initCanvasState` opens
  // only the root, so its immediate neighbours are the sole ones visible
  // until the reader clicks to expand further. Re-deriving on every render
  // would erase expand/collapse progress the reader just built up.
  if (effectiveRootId && effectiveRootId !== canvasRoot) {
    setCanvas(initCanvasState(effectiveRootId))
    setCanvasRoot(effectiveRootId)
  }

  const hasGrown = Boolean(canvas && canvas.expanded.size > 1)

  function requestRootChange(target: string) {
    if (hasGrown) setPending({ target })
    else onRootChange(target)
    setPickerOpen(false)
    setQuery('')
  }
  function confirmPending() {
    if (pending) onRootChange(pending.target)
    setPending(null)
  }

  const visible = useMemo(() => {
    if (!effectiveRootId || !assetById.has(effectiveRootId) || !canvas) return null
    return computeVisible(canvas, effectiveRootId, index)
  }, [effectiveRootId, assetById, canvas, index])

  const { assets, links } = useMemo(() => {
    if (!visible) return { assets: [] as LineageAsset[], links: [] as LineageLink[] }
    const ghostByAsset = new Map<string, { up?: number; down?: number }>()
    visible.ghosts.forEach((g) => {
      const cur = ghostByAsset.get(g.of) ?? {}
      cur[g.dir] = g.count
      ghostByAsset.set(g.of, cur)
    })
    const assets: LineageAsset[] = [...visible.visited].map((id) => {
      const a = assetById.get(id)!
      const g = ghostByAsset.get(id)
      return {
        ...a,
        more_upstream: g?.up,
        more_downstream: g?.down,
        revealedBy: visible.revealedVia.get(id),
      }
    })
    const links = linksAll.filter((l) => visible.visited.has(l.from) && visible.visited.has(l.to))
    return { assets, links }
  }, [visible, assetById, linksAll])

  const expandedIds = useMemo(
    () =>
      canvas && effectiveRootId
        ? new Set([...canvas.expanded].filter((id) => id !== effectiveRootId))
        : new Set<string>(),
    [canvas, effectiveRootId],
  )

  function handleExpandGhost(of: string, dir: 'up' | 'down') {
    setCanvas((c) => (c ? expandNode(c, of, dir, index) : c))
  }
  function handleFold(id: string) {
    setCanvas((c) => (c ? collapseNode(c, id) : c))
  }

  // Drag positions persist per connection, in localStorage — not a backend
  // field. Seeded into the canvas whenever the root changes; written back on
  // every drag-stop.
  const posKey = `helix:canvas-pos:${connectionId}`
  const initialPositions = useMemo(() => loadPosCache(posKey), [posKey])
  function handlePositionChange(id: string, pos: { x: number; y: number }) {
    savePosCacheEntry(posKey, id, pos)
  }

  // No FKs declared at all, or graph projection failed to resolve any real
  // relationship (e.g. every declared FK pointed at an undiscovered table) —
  // the same empty state either way, and a safe fallback rather than an
  // interactive canvas with nothing to explore.
  if (!linksAll.length)
    return (
      <Empty
        icon={<Link2 size={19} />}
        title="No foreign keys declared."
      />
    )
  // Unreachable given the check above — a non-empty `linksAll` always
  // leaves at least one asset with a neighbour, and `byDegree` lists every
  // asset — but narrows the type for what follows without an assertion.
  if (!effectiveRootId) return null

  const root = assetById.get(effectiveRootId)
  const q = query.trim().toLowerCase()
  const pickerList = (q ? byDegree.filter((a) => a.title.toLowerCase().includes(q)) : byDegree).filter(
    (a) => (neighborsOf.get(a.id)?.size ?? 0) > 0,
  )

  const confirmBar = pending && (
    <div className="flex items-center justify-between gap-3 border-b border-warn/25 bg-warn/[0.06] px-4 py-2.5 text-[12px] text-ink-700">
      <span>
        Switch to <strong>{assetById.get(pending.target)?.title ?? pending.target}</strong>? The current
        exploration will be cleared.
      </span>
      <div className="flex shrink-0 items-center gap-2">
        <button className="btn btn-light !py-1 !text-[11.5px]" onClick={() => setPending(null)}>
          Cancel
        </button>
        <button className="btn btn-brand !py-1 !text-[11.5px]" onClick={confirmPending}>
          Switch
        </button>
      </div>
    </div>
  )

  return (
    <div>
      {confirmBar}
      {/* A compact "jump to table" control, not a required first step — the
          canvas below is always live. Switching tables here re-roots it the
          same way clicking a node's neighbours does, reusing the
          confirm-before-discard guard above once the reader has actually
          expanded something. */}
      <div className="relative flex items-center justify-between gap-3 border-b border-ink-900/[0.06] px-4 py-2.5">
        <div className="relative">
          <button
            type="button"
            onClick={() => setPickerOpen((o) => !o)}
            className="flex items-center gap-1.5 rounded-lg border border-ink-900/10 bg-paper px-2.5 py-1.5 text-[12px] text-ink-600 shadow-sm transition hover:border-brand-300 hover:text-brand-600"
          >
            <Search size={13} className="text-ink-400" />
            Jump to table…
          </button>
          {pickerOpen && (
            <>
              <div className="fixed inset-0 z-10" onClick={() => setPickerOpen(false)} />
              <div className="absolute left-0 top-[calc(100%+6px)] z-20 w-72 overflow-hidden rounded-xl border border-ink-900/10 bg-paper shadow-overlay">
                <div className="relative border-b border-ink-900/[0.06] p-2">
                  <Search
                    size={13}
                    className="pointer-events-none absolute left-4 top-1/2 -translate-y-1/2 text-ink-300"
                  />
                  <input
                    autoFocus
                    value={query}
                    onChange={(e) => setQuery(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Escape') setPickerOpen(false)
                      if (e.key === 'Enter' && pickerList[0]) requestRootChange(pickerList[0].id)
                    }}
                    placeholder="Find a table…"
                    className="field-input w-full !py-1.5 !pl-7 !text-[12.5px]"
                  />
                </div>
                <div className="max-h-72 divide-y divide-ink-900/[0.05] overflow-y-auto">
                  {pickerList.map((a) => {
                    const degree = neighborsOf.get(a.id)?.size ?? 0
                    return (
                      <button
                        key={a.id}
                        onClick={() => requestRootChange(a.id)}
                        className={cx(
                          'flex w-full items-center justify-between gap-3 px-3 py-2 text-left transition-colors hover:bg-paper-50',
                          a.id === effectiveRootId && 'bg-brand-50/60',
                        )}
                      >
                        <span className="min-w-0">
                          <span className="block truncate text-[12px] font-medium text-ink-900">{a.title}</span>
                          {a.namespace && (
                            <span className="block truncate font-mono text-[10.5px] text-ink-400">
                              {a.namespace}
                            </span>
                          )}
                        </span>
                        <span className="shrink-0 text-[10.5px] text-ink-400">
                          {degree} relationship{degree === 1 ? '' : 's'}
                        </span>
                      </button>
                    )
                  })}
                  {pickerList.length === 0 && (
                    <div className="px-3 py-6 text-center text-[12px] text-ink-400">
                      No table matches "{query}".
                    </div>
                  )}
                </div>
              </div>
            </>
          )}
        </div>
        <span className="min-w-0 flex-1 truncate text-[11.5px] text-ink-400">
          Centred on <strong className="text-ink-700">{root?.title}</strong> — click "+" on any card to expand
          it, "−" to fold a branch back down.
        </span>
        <button
          type="button"
          onClick={onToggleFullscreen}
          aria-pressed={fullscreen}
          title={fullscreen ? 'Exit full screen (Esc)' : 'Expand to full screen'}
          className="flex shrink-0 items-center gap-1.5 rounded-lg border border-ink-900/10 bg-paper px-2.5 py-1.5 text-[12px] text-ink-600 shadow-sm transition hover:border-brand-300 hover:text-brand-600"
        >
          {fullscreen ? <Minimize2 size={13} /> : <Maximize2 size={13} />}
          {fullscreen ? 'Exit full screen' : 'Full screen'}
        </button>
      </div>
      <LineageFlow
        assets={assets}
        links={links}
        rootId={effectiveRootId}
        expandedIds={expandedIds}
        height={canvasHeight}
        active={active}
        onSelect={() => {}}
        onExpandGhost={handleExpandGhost}
        onFold={handleFold}
        initialPositions={initialPositions}
        onPositionChange={handlePositionChange}
        // Foreign keys inside one database are symmetric, not a directional
        // pipeline — "references" / "referenced by" instead of the
        // upstream/downstream wording `TabLineage.tsx`/`TabFabric.tsx` use
        // for actual lineage.
        directionLabel={(count, dir) =>
          dir === 'up' ? `${count} more referenced by` : `${count} more references`
        }
        emptyNote={
          <div className="max-w-[46ch] text-center">
            <div className="text-[13px] font-semibold text-ink-800">Nothing to draw here</div>
            <p className="mt-1.5 text-[11.5px] leading-relaxed text-ink-500">
              {root?.title} has no visible relationships in this projection.
            </p>
          </div>
        }
      />
    </div>
  )
}

// --------------------------------------------------------------------------
//  Tests
// --------------------------------------------------------------------------
function TestsTab({ tests }: { tests: any[] }) {
  if (!tests.length)
    return (
      <Empty
        icon={<FlaskConical size={19} />}
        title="This source has never been tested."
      />
    )
  return (
    <div className="divide-y divide-ink-900/[0.06]">
      {tests.map((t) => (
        <div key={t.id} className="p-4">
          <div className="flex flex-wrap items-center gap-2.5">
            <Badge tone={t.ok ? 'ok' : 'danger'}>{t.ok ? 'passed' : t.failure_class}</Badge>
            {t.trigger === 'scheduled' && (
              <Chip
                variant="light"
                icon={<RefreshCw size={11} />}
                title="Written by the Sync frequency sweep, not a click on Test — Pulse only logs one of these when reachability actually changes, not on every tick."
              >
                scheduled
              </Chip>
            )}
            <span className="text-[12px] text-ink-500">{ago(t.at)}</span>
            {t.latency_ms != null && (
              <Chip variant="light">{t.latency_ms} ms</Chip>
            )}
            {t.server_version && <Chip variant="light">{t.server_version}</Chip>}
            {t.read_only_verified === true && <Chip variant="light">read-only verified</Chip>}
            {t.read_only_verified === false && (
              <Chip
                variant="light"
                title="The technical user CAN write. Read-only comes from the GRANT, not from our intention to only issue SELECTs."
              >
                write-capable
              </Chip>
            )}
          </div>

          {t.failure_detail && (
            <p className="mt-2 font-mono text-[11.5px] leading-relaxed text-ink-600">
              {t.failure_detail}
            </p>
          )}
          {t.remediation && (
            <p className="mt-1.5 text-[12px] leading-relaxed text-ink-700">{t.remediation}</p>
          )}
          {/* The single most useful artefact a failed permission test can
              produce. It stays attached to the failure rather than being
              regenerated, so the fix is one copy away weeks later. */}
          {t.grant_script && (
            <CodeBlock
              className="mt-3"
              language="sql"
              caption="Least-privilege grant — includes the FUTURE clause, so tables created after today are covered too."
              code={t.grant_script}
            />
          )}
        </div>
      ))}
    </div>
  )
}

// --------------------------------------------------------------------------
//  Configuration
// --------------------------------------------------------------------------
// `capture_tier` is a T-code, not a boolean, and it's already surfaced in
// words by the "Sync frequency" field above — it also happens to be stored
// inside this same JSON blob (see `Capabilities.as_dict()`), so it's
// filtered out here rather than listed a second time as a nonsensical
// yes/no badge.
const CAPABILITY_LABELS: Record<string, string> = {
  incremental: 'Incremental sync',
  change_feed: 'Live change feed',
  pushdown: 'Query pushdown',
  schema_evolution: 'Schema evolution',
  deletes_detectable: 'Delete detection',
}

function ConfigTab({ conn, onSaved }: { conn: any; onSaved: () => void }) {
  const caps = Object.entries(conn.capabilities ?? {}).filter(([k]) => k !== 'capture_tier')
  // `pulse_interval_seconds` has its own control below — listing it a second
  // time in the raw key/value dump would say the same thing twice and let
  // the two drift if only one were ever updated.
  const cfg = Object.entries(conn.config ?? {}).filter(([k]) => k !== 'pulse_interval_seconds')

  return (
    <div>
      <PulseIntervalField conn={conn} onSaved={onSaved} />
      <div className="grid gap-0 border-t border-ink-900/[0.06] md:grid-cols-2 md:divide-x md:divide-ink-900/[0.06]">
        <div className="p-4">
          <h4 className="mb-3 text-[11px] font-semibold uppercase tracking-[0.14em] text-ink-400">
            Declared capabilities
          </h4>
          {!caps.length && <p className="text-[12px] text-ink-400">None declared.</p>}
          <ul className="space-y-1.5">
            {caps.map(([k, v]) => (
              <li
                key={k}
                className="flex items-center justify-between gap-3 text-[12px]"
                title={
                  k === 'deletes_detectable' && !v
                    ? 'A row removed at the source will not be flagged as removed here.'
                    : undefined
                }
              >
                <span className="text-ink-600">{CAPABILITY_LABELS[k] ?? k}</span>
                <Badge tone={v ? 'ok' : 'muted'}>{v ? 'yes' : 'no'}</Badge>
              </li>
            ))}
          </ul>
        </div>

        <div className="p-4">
          <h4 className="mb-3 text-[11px] font-semibold uppercase tracking-[0.14em] text-ink-400">
            Connection settings
          </h4>
          {!cfg.length && <p className="text-[12px] text-ink-400">Nothing beyond the credential.</p>}
          <ul className="space-y-1.5">
            {cfg.map(([k, v]) => (
              <li key={k} className="flex items-start justify-between gap-3 text-[12px]">
                <span className="font-mono text-ink-600">{k}</span>
                <span className="break-all text-right font-mono text-ink-800">
                  {Array.isArray(v) ? v.join(', ') : String(v)}
                </span>
              </li>
            ))}
          </ul>
          <div className="mt-3 flex items-center gap-2 rounded-lg border border-ink-900/[0.07] bg-paper-50 px-3 py-2">
            <ShieldCheck size={14} className="shrink-0 text-ok" />
            <p className="text-[11.5px] leading-relaxed text-ink-600">
              {conn.has_credential
                ? 'The credential is held in the vault and referenced by this connection. It is not readable through any API, including this one.'
                : 'No credential is stored for this source.'}
            </p>
          </div>
        </div>
      </div>
    </div>
  )
}

// --------------------------------------------------------------------------
//  Pulse capture interval
// --------------------------------------------------------------------------
/**
 * Human labels mapped to the exact seconds `schedule.due()` accepts.
 *
 * Bounds mirror the backend's own clamp — 60s (`max(60, …)`) to 2,592,000s
 * (`min(…, 2_592_000)`, thirty days) — so a value picked here is never
 * silently rewritten by the server to something shorter. No "or a custom
 * number of days" input: a free-text day count invites values nobody can
 * reason about later ("why is this one set to 11 days?"), where a short,
 * fixed list of common real-world cadences is what an operator scanning the
 * dropdown actually recognises and can compare across sources at a glance.
 */
const PULSE_INTERVAL_OPTIONS: { value: string; label: string }[] = [
  { value: '900', label: 'Every 15 minutes' },
  { value: '1800', label: 'Every 30 minutes' },
  { value: '3600', label: 'Every hour' },
  { value: '21600', label: 'Every 6 hours' },
  { value: '86400', label: 'Every day' },
  { value: '604800', label: 'Every week' },
  { value: '2592000', label: 'Every month' },
]

//: What the default resolves to for each connection, in words a reader who
//: never saw the codebase can act on — never the internal tier code
//: (T1..T6) itself. This is what makes the dropdown's default row say
//: "Every hour (default for this source)" instead of the meaningless
//: "Automatic" — the actual number is the fact that matters, not the word
//: describing where it came from.
const AUTO_INTERVAL_LABEL: Record<string, string> = {
  T1: 'Every 15 minutes', T2: 'Every 15 minutes', T3: 'Every 30 minutes',
  T4: 'Every hour', T5: 'Every 6 hours', T6: 'Every hour',
}

function PulseIntervalField({ conn, onSaved }: { conn: any; onSaved: () => void }) {
  const stored = conn.config?.pulse_interval_seconds
  const initial = stored != null ? String(stored) : ''
  const [choice, setChoice] = useState(initial)
  const dirty = choice !== initial

  const save = useAsync(async () => {
    await api.updateConnection(conn.id, {
      pulse_interval_seconds: choice === '' ? null : Number(choice),
    })
    onSaved()
  })

  const isFileConn = conn.connector_kind === 'files'
  const defaultLabel = isFileConn ? 'Every 5 minutes' : AUTO_INTERVAL_LABEL[conn.capture_tier] ?? 'Every 6 hours'

  // The default row shows the real number, not a word like "Automatic" — the
  // number is the fact that matters, read directly off the control with no
  // extra click. The mechanism (why it can move) is a tooltip, not a
  // permanent paragraph: one sentence stays on screen, the rest is there
  // for whoever actually needs it.
  const options = [
    { value: '', label: `${defaultLabel} (default)` },
    ...PULSE_INTERVAL_OPTIONS,
  ]

  return (
    <div className="border-b border-ink-900/[0.06] p-4">
      <Field
        label="Sync frequency"
        hint={
          choice === ''
            ? `${defaultLabel}, following this source's default.`
            : 'Fixed for this source — will not change automatically.'
        }
        action={
          <button
            type="button"
            className="btn btn-light btn-sm"
            disabled={!dirty || save.loading}
            onClick={() => save.run()}
          >
            {save.loading && <Loader2 size={13} className="animate-spin" />}
            {save.loading ? 'Saving…' : 'Save'}
          </button>
        }
      >
        <span
          title="How often Helix re-checks this source's tables and columns for changes — not how often row data is read, which runs separately. Leaving this on default means the schedule can change later if the platform's defaults change; picking a fixed option locks it in for this source only."
        >
          <Select
            value={choice}
            onChange={(e) => setChoice(e.target.value)}
            options={options}
            className="w-full max-w-[260px]"
          />
        </span>
      </Field>
      <SyncStatus conn={conn} dirty={dirty} />
      {save.error && (
        <div className="mt-2.5">
          <ErrorNote error={save.error} />
        </div>
      )}
    </div>
  )
}

/**
 * "When will this actually sync" — the question the dropdown alone cannot
 * answer. A user who picks "Every week" and comes back in three days has no
 * way to tell whether that week is half over or about to reset; this reads
 * the same watermark the scheduler itself checks (`pulse/schedule.py::due`),
 * so it can never promise a time the worker doesn't agree with.
 *
 * Deliberately says "next check" rather than a bare clock time: the sweep
 * that drains due sources runs on its own ~60s cadence
 * (`jobs/worker.py::SWEEP_SECONDS`) and processes the most-overdue
 * connections first, so a busy tenant's actual sync can trail the computed
 * time by anywhere from seconds to a couple of minutes. Promising the exact
 * second would be a number this page cannot back up.
 */
function SyncStatus({ conn, dirty }: { conn: any; dirty: boolean }) {
  const lastSyncedAt = conn.last_synced_at as string | null | undefined
  const nextSyncDueAt = conn.next_sync_due_at as string | null | undefined
  const overdue = nextSyncDueAt != null && new Date(nextSyncDueAt).getTime() <= Date.now()

  return (
    <div className="mt-2.5 flex flex-wrap items-center gap-x-2 gap-y-1.5">
      {!lastSyncedAt ? (
        <span className="inline-flex items-center gap-1.5 text-[12px] text-ink-400">
          <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-ink-300" aria-hidden="true" />
          Never synced yet — due at the worker's next check
        </span>
      ) : (
        <span className="inline-flex flex-wrap items-center gap-x-1.5 gap-y-1 text-[12px]">
          <span
            className={cx('h-1.5 w-1.5 shrink-0 rounded-full', overdue ? 'bg-warn' : 'bg-ok')}
            aria-hidden="true"
          />
          <span className="text-ink-400" title={dateTime(lastSyncedAt)}>
            Last synced {relativeTime(lastSyncedAt)}
          </span>
          <span className="text-ink-300" aria-hidden="true">·</span>
          {overdue ? (
            <span className="font-medium text-warn">Overdue — syncing at the next check</span>
          ) : (
            <span className="font-medium text-ink-700">
              Next sync {relativeTime(nextSyncDueAt)}
              <span className="ml-1 font-normal text-ink-400">({dateTime(nextSyncDueAt)})</span>
            </span>
          )}
        </span>
      )}
      {dirty && (
        <Badge tone="info" className="ml-1">
          Unsaved — click Save to apply this schedule
        </Badge>
      )}
    </div>
  )
}

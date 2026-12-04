import { useEffect, useMemo, useState } from 'react'
import { Link, useOutletContext } from 'react-router-dom'
import {
  ArrowRight,
  Check,
  CircleAlert,
  Database,
  FileText,
  Loader2,
  Lock,
  Network,
  Play,
  Plus,
  RotateCcw,
  Sparkles,
  Table2,
  Trash2,
  Unlock,
} from 'lucide-react'
import { api, useApi, type HelixError } from '../../lib/api'
import { Graph3D, type GraphLayer } from '../../components/canvas/Graph3D'
import { ErrorBoundary } from '../../components/ErrorBoundary'
import { ModelPicker } from '../../components/ModelPicker'
import { Chip, Empty, ErrorNote, Loading, Section, cx } from '../../components/ui'

/**
 * Build Context Graph — the Neo4j pipeline, on one screen.
 *
 * **The graph holds CONTEXT, not data.** A database contributes what it means —
 * entity types, the tables and columns realising them, the joins between them —
 * and its rows stay where they are. Documents contribute records, because they
 * have no system of record to point at. That split is the whole design: graph
 * size tracks schema complexity, so a billion-row table is one node.
 *
 * The order is enforced by the server, not by this screen: propose → edit →
 * FREEZE → build. Freezing is the moment somebody takes responsibility for what
 * the graph will assert, and the build refuses a draft.
 *
 * **State is read from the server, never remembered here.** A wizard cursor
 * would disagree with reality the moment a build finished in another tab, and
 * the disagreement is invisible — the screen shows a stale step with nothing
 * saying so.
 */
export function ProductGraphBuild() {
  const { productId } = useOutletContext<any>()

  const onto = useApi<any>(() => api.graphOntology(productId), [productId])
  const graph = useApi<any>(() => api.graphContext(productId, { limit: 300 }), [productId])
  const connections = useApi<any>(() => api.connections({ connector_kind: 'neo4j' }), [])

  const [err, setErr] = useState<HelixError | null>(null)

  const live = (connections.data?.connections ?? []).filter((c: any) => c.status === 'active')
  const ontology = onto.data?.ontology ?? null
  // The fallback is what the screen shows when the fetch FAILED, so it must not
  // look like an answer. Zeros alone read as "this product has no sources" —
  // a statement about the product, when the truth is that we never heard back.
  const sources = onto.data?.sources ?? {
    structured: 0, documents: 0, passages: 0,
    chosen: 0, available: 0, undiscovered: [],
    unknown: true,
  }
  const frozen = ontology?.state === 'frozen'

  if (onto.loading || connections.loading) return <Loading rows={5} />

  return (
    <div className="space-y-4">
      {err && <ErrorNote error={err} onRetry={() => setErr(null)} />}
      {onto.error && <ErrorNote error={onto.error} onRetry={() => onto.reload()} />}

      <TargetBanner live={live} graphId={ontology?.graph_id} />
      <SourcesPanel sources={sources} productId={productId} onDone={() => onto.reload()}
                    onError={setErr} />

      <OntologyPanel
        productId={productId}
        ontology={ontology}
        defaultGraphId={onto.data?.default_graph_id ?? 'context-graph'}
        sources={sources}
        onChanged={() => onto.reload()}
        onError={setErr}
      />

      <GraphPanel
        productId={productId}
        frozen={frozen}
        ready={live.length > 0}
        ontology={ontology}
        graph={graph.data}
        loading={graph.loading}
        onReload={() => { graph.reload(); onto.reload() }}
        onError={setErr}
      />
    </div>
  )
}

/* --------------------------------------------------------------- target */

function TargetBanner({ live, graphId }: { live: any[]; graphId?: string }) {
  if (live.length === 0) {
    return (
      <div className="flex items-start gap-2 rounded-lg border border-warn/30 bg-warn/[0.06] px-3 py-2.5 text-[12.5px] text-ink-700">
        <CircleAlert size={14} className="mt-0.5 shrink-0 text-warn" />
        <span>
          No active Neo4j connection. The graph has nowhere to be written.{' '}
          <Link to="/catalogue/connections/new" className="font-medium text-brand-600 hover:underline">
            Connect an instance →
          </Link>
        </span>
      </div>
    )
  }
  const one = live[0]
  return (
    <div className="flex flex-wrap items-center gap-2 rounded-lg border border-ink-900/[0.08] bg-white px-3 py-2 text-[12.5px]">
      <Database size={14} className="text-ok" />
      <span className="font-medium text-ink-800">{one.name}</span>
      <Chip variant="light">{one.config?.database || 'default db'}</Chip>
      {graphId && (
        <>
          <span className="text-ink-400">/</span>
          <Chip variant="brand">{graphId}</Chip>
        </>
      )}
      <Link to="/catalogue/connections" className="ml-auto text-[12px] font-medium text-brand-600 hover:underline">
        Manage
      </Link>
    </div>
  )
}

/* -------------------------------------------------------------- sources */

/**
 * What the sources can contribute — and it differs by kind, which is the point.
 *
 * Tables contribute CONTEXT and need no reading: their structure is already in
 * the catalogue. Documents contribute RECORDS and must be opened first, because
 * discovery finds files without looking inside them. Showing one combined
 * "sources" count would hide exactly the distinction that decides what the
 * graph will contain.
 *
 * **A zero is only shown once it is known to be a zero.** Four different
 * situations used to render identically as "0 structured, 0 documents": nothing
 * chosen, chosen but never scanned, genuinely empty, and the request failing.
 * Each has a different remedy — pick a source, run discovery, pick a different
 * source, retry — so a reader shown the wrong one does the wrong thing and the
 * screen keeps agreeing with them.
 */
function SourcesPanel({
  sources, productId, onDone, onError,
}: {
  sources: any
  productId: string
  onDone: () => void
  onError: (e: HelixError) => void
}) {
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<string | null>(null)
  const [failed, setFailed] = useState<{ object: string; why: string }[]>([])
  const [outcome, setOutcome] = useState<'ok' | 'bad' | null>(null)

  /**
   * Read the chosen documents into passages.
   *
   * **The outcome is reported HERE, beside the button.** It used to set a note
   * in the success colour and push errors to the page container, which renders
   * at the top — so pressing this while scrolled to the Sources panel showed
   * nothing at all, whether it worked, refused, or failed. "Nothing happens"
   * was the accurate description of a request that had answered every time.
   */
  async function read() {
    setBusy(true); setNote(null); setFailed([]); setOutcome(null)
    try {
      const r = await api.readGraphSources(productId)
      const problems = r.failures ?? []
      setFailed(problems)
      setNote(
        r.note ??
          (r.passages
            ? `Read ${r.read} of ${r.documents} document(s) — ${r.passages} passages.`
            : 'No passages were produced.'),
      )
      setOutcome(r.ok && !problems.length ? 'ok' : 'bad')
      onDone()
    } catch (e) { onError(e as HelixError) } finally { setBusy(false) }
  }

  const needsReading = sources.documents > 0 && sources.passages === 0
  const unknown = sources.unknown || !!sources.error
  const nothingChosen = !unknown && !sources.chosen
  const undiscovered: string[] = sources.undiscovered ?? []
  // A count is a claim. Until the survey came back, show that it did not.
  const n = (v: number) => (unknown ? '—' : v)

  return (
    <Section title="Sources" sub="What each source can contribute to the graph.">
      <div className="space-y-3 p-4 text-[13px] text-ink-600">
        {unknown && (
          <div className="flex items-start gap-2 rounded-lg border border-warn/30 bg-warn/[0.06] px-3 py-2">
            <CircleAlert size={13} className="mt-0.5 shrink-0 text-warn" />
            <span className="text-[12.5px] text-ink-700">
              {sources.error ??
                'Could not read what these sources contain. The counts below are unknown, not zero.'}
            </span>
          </div>
        )}

        {nothingChosen && (
          <div className="flex flex-wrap items-center gap-2 rounded-lg border border-ink-900/[0.08] bg-ink-900/[0.02] px-3 py-2">
            <span className="text-[12.5px] text-ink-700">
              {sources.available
                ? `No source chosen yet — ${sources.available} available in your Catalogue.`
                : 'No sources in your Catalogue yet. Connect one first.'}
            </span>
          </div>
        )}

        {!!undiscovered.length && (
          <div className="flex flex-wrap items-center gap-2 rounded-lg border border-warn/30 bg-warn/[0.06] px-3 py-2">
            <CircleAlert size={13} className="shrink-0 text-warn" />
            <span className="text-[12.5px] text-ink-700">
              Chosen but never scanned: {undiscovered.join(', ')}. Run discovery in
              Data Fabric — nothing here can see inside a source that has not been
              looked at.
            </span>
          </div>
        )}

        <div className="grid gap-3 sm:grid-cols-2">
          <div className="rounded-lg border border-ink-900/[0.08] p-3">
            <div className="flex items-center gap-2">
              <Table2 size={14} className="text-ink-400" />
              <span className="font-medium text-ink-800">{n(sources.structured)} structured</span>
            </div>
            <p className="mt-1 text-[12px] leading-relaxed text-ink-500">
              Contribute <strong className="text-ink-700">context</strong> — entity types
              grounded in their tables and columns. The rows stay in the source; the
              graph says which table to ask.
            </p>
          </div>
          <div className="rounded-lg border border-ink-900/[0.08] p-3">
            <div className="flex items-center gap-2">
              <FileText size={14} className="text-ink-400" />
              <span className="font-medium text-ink-800">{n(sources.documents)} documents</span>
              {sources.passages > 0 && <Chip variant="light">{sources.passages} passages</Chip>}
            </div>
            <p className="mt-1 text-[12px] leading-relaxed text-ink-500">
              Contribute <strong className="text-ink-700">records</strong> — the entities
              they name. They have no schema to point at, so their content is the
              evidence.
            </p>
          </div>
        </div>

        {/*
          **A next step, not a fault.** This was styled in the warning colour
          with an alert icon, which is the vocabulary this screen uses for
          "something went wrong" — an unreachable target, a source that was
          never scanned. Reading documents is simply the first thing you do,
          every time, and dressing it as a problem sent somebody looking for an
          error that was never there.

          Discovery deliberately lists files without opening them: listing a
          drive is cheap and reading its contents is not, and one is a
          permission the other does not imply.
        */}
        {needsReading && (
          <div className="flex flex-wrap items-center gap-2 rounded-lg border border-brand-600/25 bg-brand-600/[0.04] px-3 py-2">
            <FileText size={13} className="shrink-0 text-brand-600" />
            <span className="text-[12.5px] text-ink-700">
              Next: open these files so the graph can read them. No model is
              called — this only turns them into passages.
            </span>
            <button className="btn btn-light !py-1 !text-[11.5px]" onClick={read} disabled={busy}>
              {busy ? <Loader2 size={12} className="animate-spin" /> : <FileText size={12} />}
              Read documents
            </button>
          </div>
        )}
        {/* Coloured by what actually happened. A refusal used to render in the
            success colour, which reads as "done" to anyone scanning. */}
        {note && (
          <p className={cx(
            'text-[12px]',
            outcome === 'bad' ? 'text-warn' : outcome === 'ok' ? 'text-ok' : 'text-ink-600',
          )}>
            {note}
          </p>
        )}
        {failed.map((f) => (
          <p key={f.object} className="text-[11.5px] leading-relaxed text-ink-600">
            <span className="font-medium text-ink-700">{f.object}</span> — {f.why}
          </p>
        ))}

        <Link to="../fabric" className="inline-flex items-center gap-1 text-[12.5px] font-medium text-brand-600 hover:underline">
          Choose sources in Data Fabric <ArrowRight size={13} />
        </Link>
      </div>
    </Section>
  )
}

/* ------------------------------------------------------------- ontology */

type Ent = { key: string; label: string; description?: string; properties?: any[]; grounding?: any[] }
type Rel = { key: string; label: string; from: string; to: string; description?: string; join?: any; origin?: string }

/**
 * The schema, and the only place a person shapes it.
 *
 * **This edits TYPES, never records.** `Customer` is an entity type; `Acme Ltd`
 * is a record and belongs in the graph, not here. The distinction is what makes
 * the ontology reusable across every source that realises it.
 *
 * Edits are held locally and saved as a whole document, because an ontology is
 * valid or invalid as a unit — a relationship is only meaningful against the
 * entity list it ships with. Saving each keystroke would validate against
 * states that exist in no request and refuse edits mid-typing.
 */
function OntologyPanel({
  productId, ontology, defaultGraphId, sources, onChanged, onError,
}: {
  productId: string
  ontology: any
  defaultGraphId: string
  sources: any
  onChanged: () => void
  onError: (e: HelixError) => void
}) {
  const [graphId, setGraphId] = useState<string>(ontology?.graph_id ?? defaultGraphId)
  const [entities, setEntities] = useState<Ent[]>(ontology?.entities ?? [])
  const [rels, setRels] = useState<Rel[]>(ontology?.relationships ?? [])
  const [busy, setBusy] = useState<string | null>(null)
  const [dirty, setDirty] = useState(false)
  const [problems, setProblems] = useState<string[]>([])

  // The server is the truth. A local draft that survived a reload would let two
  // tabs disagree about the schema, and the one that saved last would win
  // silently.
  useEffect(() => {
    setGraphId(ontology?.graph_id ?? defaultGraphId)
    setEntities(ontology?.entities ?? [])
    setRels(ontology?.relationships ?? [])
    setDirty(false)
  }, [ontology?.id, ontology?.state])

  const frozen = ontology?.state === 'frozen'
  const keys = useMemo(() => entities.map((e) => e.key), [entities])

  function mutate(fn: () => void) { fn(); setDirty(true); setProblems([]) }

  async function run(what: string, fn: () => Promise<any>) {
    setBusy(what); setProblems([])
    try { await fn(); onChanged() }
    catch (e) {
      const err = e as any
      const list = err?.details?.problems ?? err?.detail?.error?.details?.problems
      if (Array.isArray(list) && list.length) setProblems(list)
      else onError(err as HelixError)
    }
    finally { setBusy(null) }
  }

  const canPropose = sources.structured > 0 || sources.passages > 0

  return (
    <Section
      title="Ontology"
      sub="The schema the graph is built to — entity types and how they relate. Never records."
      right={
        <span className="flex items-center gap-2">
          {frozen ? (
            <Chip variant="brand"><Lock size={10} className="mr-1 inline" />frozen</Chip>
          ) : (
            <Chip variant="light">draft</Chip>
          )}
          <ModelPicker compact />
        </span>
      }
    >
      <div className="space-y-3 p-4">
        {/* ---- graph id ---- */}
        <label className="flex flex-wrap items-center gap-2 text-[12.5px]">
          <span className="font-medium text-ink-700">Graph ID</span>
          <input
            value={graphId}
            disabled={frozen}
            onChange={(e) => mutate(() => setGraphId(e.target.value))}
            className="field-input !py-1 !text-[12.5px] font-mono disabled:opacity-60"
            placeholder="context-graph"
          />
          <span className="text-[11.5px] text-ink-500">
            The name this graph carries inside Neo4j, so you can find it in Browser.
          </span>
        </label>

        {problems.length > 0 && (
          <div className="rounded-lg border border-danger/30 bg-danger/[0.05] px-3 py-2">
            <p className="text-[12px] font-medium text-ink-800">This ontology cannot be saved:</p>
            <ul className="mt-1 list-disc pl-4 text-[12px] text-ink-600">
              {problems.slice(0, 8).map((p, i) => <li key={i}>{p}</li>)}
            </ul>
          </div>
        )}

        {/* ---- actions ---- */}
        <div className="flex flex-wrap items-center gap-2 border-b border-ink-900/[0.06] pb-3">
          <button
            className="btn btn-light !py-1.5 !text-[12px]"
            disabled={busy !== null || frozen || !canPropose}
            onClick={() => run('propose', () => api.proposeGraphOntology(productId, { graph_id: graphId }))}
            title={canPropose ? '' : 'Choose a source first'}
          >
            {busy === 'propose' ? <Loader2 size={13} className="animate-spin" /> : <Sparkles size={13} />}
            {entities.length ? 'Re-propose' : 'Propose from sources'}
          </button>

          <button
            className="btn btn-light !py-1.5 !text-[12px]"
            disabled={busy !== null || frozen || !dirty}
            onClick={() => run('save', () =>
              api.saveGraphOntology(productId, { graph_id: graphId, entities, relationships: rels }))}
          >
            {busy === 'save' ? <Loader2 size={13} className="animate-spin" /> : <Check size={13} />}
            Save changes
          </button>

          {frozen ? (
            <button
              className="btn btn-light !py-1.5 !text-[12px]"
              disabled={busy !== null}
              onClick={() => run('unfreeze', () => api.unfreezeGraphOntology(productId))}
            >
              <Unlock size={13} /> Unfreeze to edit
            </button>
          ) : (
            <button
              className="btn btn-brand !py-1.5 !text-[12px]"
              disabled={busy !== null || dirty || entities.length === 0}
              title={dirty ? 'Save your changes first' : ''}
              onClick={() => run('freeze', () => api.freezeGraphOntology(productId))}
            >
              {busy === 'freeze' ? <Loader2 size={13} className="animate-spin" /> : <Lock size={13} />}
              Freeze — {entities.length} entities, {rels.length} relationships
            </button>
          )}
        </div>

        {entities.length === 0 ? (
          <Empty
            icon={<Sparkles size={18} />}
            title="No schema yet"
            detail={
              canPropose
                ? 'Propose one from your sources — a database’s own keys and columns, and whatever the documents state.'
                : 'Choose a source in the Data Fabric first. A schema is derived from what the sources describe.'
            }
          />
        ) : (
          <>
            <EntityEditor
              entities={entities} frozen={frozen}
              onChange={(next) => mutate(() => setEntities(next))}
              onRemove={(key) => mutate(() => {
                setEntities(entities.filter((e) => e.key !== key))
                // A relationship pointing at a removed entity cannot be saved,
                // so it goes with it rather than failing validation later on a
                // change the reader has forgotten making.
                setRels(rels.filter((r) => r.from !== key && r.to !== key))
              })}
            />
            <RelationshipEditor
              rels={rels} keys={keys} frozen={frozen}
              onChange={(next) => mutate(() => setRels(next))}
            />
          </>
        )}
      </div>
    </Section>
  )
}

function EntityEditor({
  entities, frozen, onChange, onRemove,
}: {
  entities: Ent[]; frozen: boolean
  onChange: (next: Ent[]) => void
  onRemove: (key: string) => void
}) {
  function add() {
    const key = `Entity${entities.length + 1}`
    onChange([...entities, { key, label: key, description: '', properties: [], grounding: [] }])
  }
  return (
    <div>
      <div className="mb-2 flex items-center justify-between">
        <h4 className="text-[11px] font-semibold uppercase tracking-wider text-ink-500">
          Entity types ({entities.length})
        </h4>
        {!frozen && (
          <button className="btn btn-light !py-1 !text-[11.5px]" onClick={add}>
            <Plus size={12} /> Add entity
          </button>
        )}
      </div>
      <ul className="space-y-1.5">
        {entities.map((e, i) => (
          <li key={e.key} className="rounded-lg border border-ink-900/[0.08] bg-white px-2.5 py-2">
            <div className="flex items-center gap-2">
              <input
                value={e.label}
                disabled={frozen}
                onChange={(ev) => {
                  const next = [...entities]
                  next[i] = { ...e, label: ev.target.value }
                  onChange(next)
                }}
                className="min-w-0 flex-1 rounded border border-transparent bg-transparent px-1 py-0.5 text-[13px] font-medium text-ink-800 hover:border-ink-900/[0.12] focus:border-brand-500 focus:outline-none disabled:opacity-70"
              />
              <Chip variant="light">{e.key}</Chip>
              {(e.properties?.length ?? 0) > 0 && (
                <Chip variant="light">{e.properties!.length} props</Chip>
              )}
              {!frozen && (
                <button
                  onClick={() => onRemove(e.key)}
                  title="Remove this entity"
                  className="shrink-0 rounded p-1 text-ink-400 hover:bg-ink-900/[0.05] hover:text-danger"
                >
                  <Trash2 size={13} />
                </button>
              )}
            </div>
            {e.description && (
              <p className="mt-0.5 pl-1 text-[12px] leading-relaxed text-ink-500">{e.description}</p>
            )}
            {/* GROUNDING — the reason this is a context layer and not a glossary.
                Shows which tables and columns realise the entity; empty means it
                came from documents and has no schema behind it, which is a fact
                worth seeing rather than an omission to hide. */}
            {(e.grounding?.length ?? 0) > 0 ? (
              <div className="mt-1 flex flex-wrap gap-1 pl-1">
                {e.grounding!.slice(0, 6).map((g: any, gi: number) => (
                  <span key={gi} className="rounded bg-ink-900/[0.04] px-1.5 py-0.5 font-mono text-[10.5px] text-ink-600">
                    {[g.schema, g.table].filter(Boolean).join('.')}
                    {g.columns?.length ? ` · ${g.columns.slice(0, 4).join(', ')}` : ''}
                  </span>
                ))}
              </div>
            ) : (
              <p className="mt-1 pl-1 text-[11px] text-ink-400">not grounded in a table</p>
            )}
          </li>
        ))}
      </ul>
    </div>
  )
}

function RelationshipEditor({
  rels, keys, frozen, onChange,
}: {
  rels: Rel[]; keys: string[]; frozen: boolean
  onChange: (next: Rel[]) => void
}) {
  function add() {
    if (keys.length === 0) return
    onChange([...rels, {
      key: 'RELATES_TO', label: 'relates to', from: keys[0], to: keys[0], origin: 'inferred',
    }])
  }
  function set(i: number, patch: Partial<Rel>) {
    const next = [...rels]
    next[i] = { ...next[i], ...patch }
    if (patch.label !== undefined) {
      next[i].key = (patch.label || 'RELATES_TO')
        .toUpperCase().replace(/[^A-Z0-9]+/g, '_').replace(/^_+|_+$/g, '') || 'RELATES_TO'
    }
    onChange(next)
  }
  return (
    <div>
      <div className="mb-2 mt-4 flex items-center justify-between">
        <h4 className="text-[11px] font-semibold uppercase tracking-wider text-ink-500">
          Relationships ({rels.length})
        </h4>
        {!frozen && (
          <button className="btn btn-light !py-1 !text-[11.5px]" onClick={add} disabled={keys.length === 0}>
            <Plus size={12} /> Add relationship
          </button>
        )}
      </div>
      <ul className="space-y-1">
        {rels.map((r, i) => (
          <li key={`${r.key}-${i}`} className="flex flex-wrap items-center gap-1.5 rounded px-2 py-1 text-[12.5px] hover:bg-ink-900/[0.02]">
            <select
              value={r.from} disabled={frozen}
              onChange={(e) => set(i, { from: e.target.value })}
              className="rounded border border-ink-900/[0.12] bg-white px-1 py-0.5 text-[12px] disabled:opacity-70"
            >
              {keys.map((k) => <option key={k} value={k}>{k}</option>)}
            </select>
            <input
              value={r.label} disabled={frozen}
              onChange={(e) => set(i, { label: e.target.value })}
              className="w-40 rounded border border-transparent bg-transparent px-1 py-0.5 font-mono text-[11.5px] text-brand-600 hover:border-ink-900/[0.12] focus:border-brand-500 focus:outline-none disabled:opacity-70"
            />
            <select
              value={r.to} disabled={frozen}
              onChange={(e) => set(i, { to: e.target.value })}
              className="rounded border border-ink-900/[0.12] bg-white px-1 py-0.5 text-[12px] disabled:opacity-70"
            >
              {keys.map((k) => <option key={k} value={k}>{k}</option>)}
            </select>
            {/* DECLARED vs INFERRED. A foreign key the database states is a
                fact; a join a model proposed is a suggestion. Marking them
                alike would make every relationship equally trustworthy. */}
            {r.origin === 'declared' ? (
              <Chip variant="light" title={`${r.join?.left} = ${r.join?.right}`}>declared</Chip>
            ) : (
              <Chip variant="hollow">inferred</Chip>
            )}
            {!frozen && (
              <button
                onClick={() => onChange(rels.filter((_, j) => j !== i))}
                className="ml-auto shrink-0 rounded p-1 text-ink-400 hover:bg-ink-900/[0.05] hover:text-danger"
              >
                <Trash2 size={12} />
              </button>
            )}
          </li>
        ))}
      </ul>
    </div>
  )
}

/* ---------------------------------------------------------------- graph */

function GraphPanel({
  productId, frozen, ready, ontology, graph, loading, onReload, onError,
}: {
  productId: string
  frozen: boolean
  ready: boolean
  ontology: any
  graph: any
  loading: boolean
  onReload: () => void
  onError: (e: HelixError) => void
}) {
  const [job, setJob] = useState<{ id: string; state: string } | null>(null)
  const [step, setStep] = useState<{ message: string; progress: number | null } | null>(null)
  const [starting, setStarting] = useState(false)
  const [opts, setOpts] = useState({ enrich_semantics: true, extract_records: true })

  // `completed`, NOT `succeeded`. The job CHECK admits
  // queued|leased|running|blocked|completed|failed|dead, and this list used to
  // contain a state the database cannot hold -- so a build that finished was
  // never recognised as finished: the spinner ran until the tab closed and the
  // graph below never refreshed, both from one wrong word.
  const SETTLED = ['completed', 'failed', 'dead']
  const running = job != null && !SETTLED.includes(job.state)

  async function build() {
    setStarting(true)
    setStep(null)
    try {
      const r = await api.buildGraph(productId, opts)
      setJob({ id: r.job_id, state: r.state })
      void watch(r.job_id)
    } catch (e) { onError(e as HelixError) } finally { setStarting(false) }
  }

  /**
   * Follow the run by replaying its event log from a sequence number.
   *
   * Polled rather than `EventSource`, because that is what every other run in
   * this product does and replaying from a seq is what makes a mid-run refresh
   * RESUME instead of starting blank.
   *
   * Enrichment is minutes of model calls, so a spinner alone leaves an operator
   * unable to tell a working build from a wedged one -- which is the moment
   * people kill a run that was about to finish and pay for the whole pass again.
   */
  async function watch(id: string) {
    let seq = 0
    let misses = 0

    for (;;) {
      const ev: any = await api.jobEventsPolled(id, seq).catch(() => null)

      let why = ''
      for (const e of ev?.events ?? []) {
        seq = Math.max(seq, e.seq ?? seq)
        setStep({
          message: e.message ?? '',
          // `null` means the server could not place this phase. Keeping the
          // previous fraction is honest; showing 0 would say it restarted.
          progress: typeof e.payload?.progress === 'number' ? e.payload.progress : null,
        })
        // `/jobs/{id}/events` does not expose the job's `error` column, so the
        // reason has to come from the narration — which is why the build emits
        // a final error event rather than only writing the row.
        if (e.event_type === 'error' && e.message) why = e.message
      }

      const state = ev?.job?.state ?? ''
      if (SETTLED.includes(state)) {
        setJob({ id, state })
        if (state === 'completed') onReload()
        else onError({ message: why || 'The build failed.' } as HelixError)
        return
      }

      // A failing poll is indistinguishable from "still running" once `.catch`
      // has turned it into null, so count the misses rather than spin forever
      // against a job that is never going to answer.
      if (ev === null) {
        misses += 1
        if (misses >= 10) {
          setJob({ id, state: 'failed' })
          onError({ message: 'Lost contact with the build.' } as HelixError)
          return
        }
      } else {
        misses = 0
      }
      await new Promise((r) => setTimeout(r, 1200))
    }
  }

  const counts = graph?.counts ?? {}
  const built = graph?.rendered

  return (
    <Section
      title="The graph"
      sub={
        built
          ? 'Read back from Neo4j — meaning, sources and records as one graph.'
          : 'Freeze the ontology, then build. The graph holds context; your rows stay in the source.'
      }
      right={
        <button className="btn btn-light !py-1 !text-[11.5px]" onClick={onReload} disabled={loading}>
          {loading ? <Loader2 size={12} className="animate-spin" /> : <RotateCcw size={12} />}
          Refresh
        </button>
      }
    >
      <div className="space-y-3 p-4">
        <div className="flex flex-wrap items-center gap-3">
          <button
            className={cx('btn !py-1.5 !text-[12px]', frozen && ready ? 'btn-brand' : 'btn-light opacity-60')}
            disabled={!frozen || !ready || starting || running}
            onClick={build}
            title={!frozen ? 'Freeze the ontology first' : !ready ? 'Connect a Neo4j instance first' : ''}
          >
            {starting || running
              ? <><Loader2 size={13} className="animate-spin" />Building…</>
              : <><Play size={13} /> Build the graph</>}
          </button>

          <label className="flex items-center gap-1.5 text-[12px] text-ink-600">
            <input type="checkbox" checked={opts.enrich_semantics} disabled={running}
                   onChange={(e) => setOpts({ ...opts, enrich_semantics: e.target.checked })} />
            Describe tables with a model
          </label>
          <label className="flex items-center gap-1.5 text-[12px] text-ink-600">
            <input type="checkbox" checked={opts.extract_records} disabled={running}
                   onChange={(e) => setOpts({ ...opts, extract_records: e.target.checked })} />
            Extract records from documents
          </label>
        </div>

        {!frozen && (
          <p className="text-[12px] text-ink-500">
            The ontology must be frozen first — it is what the build is constrained to.
          </p>
        )}
        {job?.state === 'failed' && (
          <p className="flex items-center gap-1.5 text-[12.5px] text-danger">
            <CircleAlert size={13} /> The build failed. Its reason is on the job.
          </p>
        )}
        {running && (
          <div className="space-y-1.5 rounded-lg border border-ink-900/[0.08] bg-ink-900/[0.02] p-3">
            {/*
              A determinate bar, because the two model stages report `batch i of N`
              and the server turns that into a fraction. An indeterminate spinner
              through several minutes of enrichment is what makes people kill a
              run that was about to finish — and then pay for the whole pass again.

              `pct === null` means the server could not place the phase, so the
              bar holds its last width rather than resetting to zero.
            */}
            <div className="flex items-center justify-between gap-3 text-[12.5px]">
              <span className="flex items-center gap-1.5 text-ink-700">
                <Loader2 size={12} className="animate-spin text-brand-600" />
                {step?.message || 'Starting…'}
              </span>
              {step?.progress != null && (
                <span className="tabular-nums text-ink-500">
                  {Math.round(step.progress * 100)}%
                </span>
              )}
            </div>
            <div className="h-1.5 overflow-hidden rounded-full bg-ink-900/[0.08]">
              <div
                className={cx(
                  'h-full rounded-full bg-brand-600 transition-[width] duration-500 ease-out',
                  step?.progress == null && 'animate-pulse',
                )}
                style={{ width: `${Math.max(2, (step?.progress ?? 0.02) * 100)}%` }}
              />
            </div>
            <p className="text-[11.5px] text-ink-500">
              Runs on the server — you can leave this page. Enrichment is cached, so
              the next build is fast unless the schema changes.
            </p>
          </div>
        )}

        {built ? (
          <>
            {/*
              A build that lost its records is not a built graph when documents
              were the only source — what is left in Neo4j is the ontology
              echoed back, and four neutral chips reporting it read as success.
              The counts stay (the schema layer is real) but they no longer
              speak for the run on their own.
            */}
            {graph?.status === 'schema_only' && (
              <div className="flex items-start gap-2 rounded-lg border border-warn/30 bg-warn/[0.06] px-3 py-2.5">
                <CircleAlert size={14} className="mt-0.5 shrink-0 text-warn" />
                <div className="space-y-1">
                  <p className="text-[12.5px] font-medium text-ink-800">
                    Only the schema was written — this graph has no records yet.
                  </p>
                  <p className="text-[12px] leading-relaxed text-ink-600">
                    {graph.records_note ?? 'Record extraction did not complete.'}
                  </p>
                  {(graph.records_problems ?? []).map((why: string, i: number) => (
                    <p key={i} className="text-[11.5px] leading-relaxed text-ink-500">
                      · {why}
                    </p>
                  ))}
                </div>
              </div>
            )}
            {graph?.status === 'partial' && (
              <div className="flex items-start gap-2 rounded-lg border border-warn/30 bg-warn/[0.06] px-3 py-2.5">
                <CircleAlert size={14} className="mt-0.5 shrink-0 text-warn" />
                <span className="text-[12.5px] text-ink-700">
                  Context written; records did not complete.{' '}
                  {graph.records_note ?? ''}
                </span>
              </div>
            )}

            <div className="flex flex-wrap gap-2 text-[12px]">
              <Chip variant="light">{counts.entities ?? 0} entity types</Chip>
              <Chip variant="light">{counts.sources ?? 0} sources</Chip>
              {/* Tinted, not a new Chip variant — `ChipVariant` is shared and
                  widening it for one screen is not this tab's call. */}
              <Chip
                variant="light"
                className={cx(!counts.instances && 'border-warn/40 text-warn')}
              >
                {counts.instances ?? 0} records
              </Chip>
              <Chip variant="light">{counts.relationships ?? 0} relationships</Chip>
              {ontology?.built_at && (
                <span className="text-ink-500">built {String(ontology.built_at).slice(0, 16).replace('T', ' ')}</span>
              )}
            </div>
            {/*
              Bounded, because a crash in here used to take the whole page.
              React unmounts the entire tree when a render throws and nothing
              catches it, so one bad frame in the canvas replaced the app with
              white — no message, no way to tell it from a hang or a logout.
            */}
            <ErrorBoundary label="The graph" onReset={onReload}>
              <ContextGraphCanvas nodes={graph.nodes ?? []} edges={graph.edges ?? []} />
            </ErrorBoundary>
          </>
        ) : (
          <Empty
            icon={<Network size={18} />}
            title="Nothing has been built yet"
            detail={graph?.note ?? 'Freeze the ontology and build to see the graph here.'}
          />
        )}
      </div>
    </Section>
  )
}

/* ---------------------------------------------------------------- canvas */

/** What each of the three layers means, and how it reads on the canvas.
 *
 *  Drawing them identically would hide the distinction the graph exists to
 *  show: an `Entity` is a TYPE this estate models, a `Source` is a physical
 *  place data sits, and a `Record` is something a document actually named.
 *  "Customer the concept" and "customers the table" are not the same node and
 *  a reader must never have to guess which one they are looking at.
 */
const LAYER = {
  entity: { label: 'Entity type', color: '#D04A02', bg: 'rgba(208,74,2,0.06)' },
  source: { label: 'Source', color: '#1F7A6C', bg: 'rgba(31,122,108,0.06)' },
  instance: { label: 'Record', color: '#5B6472', bg: 'rgba(91,100,114,0.06)' },
} as const

type LayerKey = keyof typeof LAYER

/** The store's vocabulary, mapped to this screen's.
 *
 *  `entity_graph` labels its three layers `meaning`, `source` and **`record`**.
 *  This function tested for `instance` — the Cypher LABEL, not the value the
 *  query returns — so every extracted record fell through to the default and
 *  drew as an entity type. The legend then stated, in the product's own words,
 *  that "Dr. Meera Sharma" was a type this estate models.
 *
 *  Mapped explicitly rather than by prefix so a fourth layer is a visible
 *  failure here instead of silently becoming an entity.
 */
const LAYER_OF: Record<string, LayerKey> = {
  meaning: 'entity',
  entity: 'entity',
  source: 'source',
  record: 'instance',
  instance: 'instance',
}

function layerOf(n: any): LayerKey {
  return LAYER_OF[String(n?.graph_layer ?? '').toLowerCase()] ?? 'entity'
}

/**
 * The whole context graph, drawn at once — with the renderer the OKF product
 * graph already uses.
 *
 * **This screen used to draw its own graph.** It laid nodes out with
 * `layeredLayout` and painted them as flat boxes on `Canvas`, while the Atlas
 * drew the same kind of thing — concepts and the relationships between them —
 * as a 3D force graph. Two renderers for one idea, and the split was not a
 * decision anybody made: it was which component each screen reached for first.
 * A reader who learned to read the graph in the Atlas arrived here and found a
 * different picture with different controls.
 *
 * `Graph3D` brings its own legend, search, theme toggle, label switches and
 * full screen — all of which this file previously hand-rolled, down to a
 * portalled overlay with its own focus trap. That is deleted rather than kept
 * beside the component that already does it.
 *
 * What is passed rather than assumed is the LAYER VOCABULARY. The OKF graph is
 * organised into business / semantic / technical; a context graph read back
 * from Neo4j is organised into entity type / source / record. Same shapes,
 * different words — so the words are a prop.
 */

/** The three layers, in the shape `Graph3D` colours, sizes and labels by.
 *
 *  The sizes mirror the OKF graph on purpose: its largest node is the layer
 *  people talk in, which here is the entity type. A record is smallest because
 *  there are the most of them and each one matters least on its own. */
const GRAPH_LAYERS: GraphLayer[] = (Object.keys(LAYER) as LayerKey[]).map((k) => ({
  key: k,
  label: LAYER[k].label,
  color: LAYER[k].color,
  size: { entity: 9, source: 6, instance: 4 }[k],
}))

function ContextGraphCanvas({ nodes, edges }: { nodes: any[]; edges: any[] }) {
  const [selected, setSelected] = useState<string | null>(null)

  const drawn = useMemo(() => {
    // **Deduplicated by id, before anything else.**
    //
    // Node ids are `entity_type:name_key`, and the three layers are read from
    // Neo4j independently — nothing guarantees a record's key cannot collide
    // with an entity's. Two nodes sharing an id give React two children with
    // the same `key`, which is where reconciliation stops being predictable:
    // it can drop or reuse the wrong subtree on the next interaction, and the
    // symptom appears while panning rather than on load, long after the cause.
    const byId = new Map<string, any>()
    nodes.forEach((n: any) => { if (n?.id && !byId.has(n.id)) byId.set(n.id, n) })
    const unique = [...byId.values()]

    // An edge to a node that was not returned would render as an arrow into
    // empty space. The read is capped by `limit`, so this is normal, not a bug.
    const live = edges.filter((e: any) => byId.has(e.from) && byId.has(e.to))

    const graphNodes = unique.map((n: any) => ({
      ...n,
      id: n.id,
      title: n.title || n.path || n.id,
      // What the hover card shows and what the renderer type-filter groups by.
      // The store keeps the useful word in `detail`.
      type: n.detail || LAYER[layerOf(n)].label,
      // The one field the renderer colours and sizes by. Mapped through
      // `layerOf` so the store vocabulary (`meaning`, `record`) lands on the
      // keys `GRAPH_LAYERS` declares rather than falling through to grey.
      semantic_layer: layerOf(n),
    }))

    const graphEdges = live.map((e: any) => ({
      from: e.from,
      to: e.to,
      label: e.edge_type,
      edge_type: e.edge_type,
      // AN INFERRED JOIN IS A PROPOSAL; a declared one is the database's own
      // statement. Drawing them alike would make every relationship equally
      // trustworthy, which is to say equally untrustworthy.
      //
      // The old canvas drew inferred edges dashed. `Graph3D` has no dashed
      // links; what it has is a hover card that reads "still proposed" for an
      // edge carrying no `accepted_at`. That is a weaker signal — it costs a
      // hover — and it is the honest one available here rather than none.
      link_changed: e.origin === 'inferred' ? { accepted_at: null } : undefined,
    }))

    return { graphNodes, graphEdges }
  }, [nodes, edges])

  // The renderer draws an empty scene as an empty scene, which on this screen
  // is indistinguishable from a build that has not run. The cause is knowable
  // and actionable, so it is said rather than drawn.
  if (drawn.graphNodes.length === 0) {
    return (
      <div className="grid h-[240px] place-items-center rounded-2xl border border-ink-900/[0.07] bg-paper-50">
        <div className="max-w-[46ch] text-center">
          <div className="text-[13px] font-semibold text-ink-800">Nothing drawn yet</div>
          <p className="mt-1.5 text-[11.5px] leading-relaxed text-ink-500">
            The graph read back empty. Build it, or check the Neo4j connection.
          </p>
        </div>
      </div>
    )
  }

  return (
    <Graph3D
      nodes={drawn.graphNodes}
      edges={drawn.graphEdges}
      selected={selected}
      onSelect={setSelected}
      height={640}
      layers={GRAPH_LAYERS}
    />
  )
}

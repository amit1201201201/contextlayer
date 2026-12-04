import { useCallback, useEffect, useRef, useState } from 'react'
import { useOutletContext } from 'react-router-dom'
import { FileUp, Gavel, Loader2, Network, ShieldCheck } from 'lucide-react'
import { api, type HelixError } from '../../lib/api'
import { ErrorNote, Section, cx } from '../../components/ui'
import { Orchestration, readNarration } from './context/Orchestration'
import { Registry } from './context/Review'
import { Sources } from './context/Sources'
import { Synthesis } from './context/Synthesis'

/**
 * Context Studio — the layer above the Semantic Model.
 *
 * This tab replaced Rules and Metrics. Those showed the semantic model's own
 * output on screens of their own, which the Atlas already renders and which
 * nothing on them could change. What was missing is the layer that governs how
 * that meaning may be ACTED ON, and it had nowhere to live.
 *
 * Two sections, because they are two different jobs:
 *
 *   AUTHORING    documents in, instructions out, and into the model
 *   RESOLUTION   the review queue, and a rehearsal of what would happen
 *
 * ── WHY THE RUN LIVES ON THE SERVER ──────────────────────────────────────
 *
 * The authoring pass is started, not awaited. It returns a run id; the page
 * polls the run's own durable narration. That one decision buys three things
 * that a long-held request cannot:
 *
 *   * the orchestration can be SHOWN while it happens, rather than as a spinner
 *     followed by everything at once;
 *   * switching tabs and coming back REPLAYS the run instead of showing a blank
 *     panel while work continues invisibly — which is what this screen used to
 *     do, and the reason a run in progress felt like a run that had been lost;
 *   * a reload does not abandon anything. The work was never in the browser.
 *
 * The only thing kept in the browser is which run to look at and which section
 * is open — a pointer, not state. Everything the pointer refers to is read back
 * from the server, so two tabs cannot disagree about what happened.
 */

/** Where the pointer lives. Per product, so two products do not share a run. */
const REMEMBER = (productId: string) => `helix.ctxstudio.${productId}`

type Remembered = { runId?: string; view?: 'authoring' | 'resolution' }

function recall(productId: string): Remembered {
  try {
    return JSON.parse(sessionStorage.getItem(REMEMBER(productId)) ?? '{}')
  } catch {
    // A private window, cleared storage, or a browser refusing site data. The
    // Studio still works; it simply opens on the default section.
    return {}
  }
}

function remember(productId: string, patch: Remembered) {
  try {
    const next = { ...recall(productId), ...patch }
    sessionStorage.setItem(REMEMBER(productId), JSON.stringify(next))
  } catch {
    /* see `recall` */
  }
}

export function ProductContext() {
  const { productId } = useOutletContext<any>()
  const initial = useRef(recall(productId))

  const [view, setView] = useState<'authoring' | 'resolution'>(
    initial.current.view ?? 'authoring',
  )
  const [registry, setRegistry] = useState<any>(null)
  const [bindable, setBindable] = useState<any[]>([])
  const [lastRun, setLastRun] = useState<any>(null)
  const [error, setError] = useState<HelixError | null>(null)

  const load = useCallback(async () => {
    try {
      const [reg, latest, pick] = await Promise.all([
        api.contextArtifacts(productId),
        api.latestContextRun(productId),
        api.bindableConcepts(productId),
      ])
      setRegistry(reg)
      setLastRun(latest?.run ?? null)
      setBindable(pick?.concepts ?? [])
      setError(null)
    } catch (e) {
      setError(e as HelixError)
    }
  }, [productId])

  useEffect(() => { void load() }, [load])

  useEffect(() => { remember(productId, { view }) }, [productId, view])

  // PUBLISHING FROM WHERE THE APPROVING HAPPENS.
  //
  // Approving an artifact makes it enforce. It does not put it in the
  // repository, the graph or the Atlas — the sync does, and it lived only on
  // the Authoring tab under a button labelled "Re-sync product". Somebody who
  // approved a hundred policies here and then opened the Atlas saw
  // `Context · 0` and concluded the product had lost their work.
  //
  // The run itself is still shown on the Authoring canvas, which is the one
  // place orchestration is drawn, so this hands the run over and switches to
  // it rather than building a second progress display.
  const [publishing, setPublishing] = useState(false)

  async function publish() {
    setPublishing(true)
    setError(null)
    try {
      const out = await api.syncContext(productId)
      initial.current.runId = out.run_id
      remember(productId, { runId: out.run_id, view: 'authoring' })
      setView('authoring')
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setPublishing(false)
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center gap-1 rounded-xl border border-ink-900/10 bg-white p-1">
        {([
          { key: 'authoring', label: 'Authoring', Icon: FileUp },
          { key: 'resolution', label: 'Resolution', Icon: ShieldCheck },
        ] as const).map(({ key, label, Icon }) => (
          <button
            key={key}
            type="button"
            onClick={() => setView(key)}
            className={cx(
              'flex flex-1 items-center justify-center gap-1.5 rounded-lg px-3 py-1.5 text-[12.5px] font-semibold transition-colors',
              view === key
                ? 'fill-brand'
                : 'text-ink-600 hover:bg-ink-50 hover:text-ink-900',
            )}
          >
            <Icon size={13} /> {label}
          </button>
        ))}
      </div>

      {error && <ErrorNote error={error} />}

      {view === 'authoring' ? (
        <Authoring
          productId={productId}
          registry={registry}
          initialRunId={initial.current.runId}
          latestRunId={lastRun?.id}
          onChanged={load}
        />
      ) : (
        <>
          <Registry
            data={registry}
            onDecided={load}
            lastRun={lastRun}
            bindable={bindable}
            onPublish={publish}
            publishing={publishing}
          />
          {/* THE RESOLUTION REHEARSAL IS NOT RENDERED.
              Its "Asked by" control offered a fixed career ladder — intern,
              analyst, associate, consultant, manager, director, partner,
              chairperson — written into the component as a literal array. That
              is one firm's grades hard-coded into a product that is supposed to
              read its roles from the customer's own registry, so on any other
              estate the control asks the wrong question with confidence.
              `Resolver` is still exported from ./context/Review and still
              works; it comes back the day its roles come from the registry
              rather than from a list in the file. */}
        </>
      )}
    </div>
  )
}

/* ──────────────────────────────────────────────────────────── authoring */

/** How often a running run is polled. Fast enough to feel live, slow enough
 *  that a page left open overnight is not a load-bearing client. */
const POLL_MS = 1100

function Authoring({
  productId, registry, initialRunId, latestRunId, onChanged,
}: {
  productId: string
  registry: any
  initialRunId?: string
  /** The product's most recent run, from the server. See `adopt` below. */
  latestRunId?: string
  onChanged: () => void
}) {
  const [files, setFiles] = useState<File[]>([])
  const [runId, setRunId] = useState<string | null>(initialRunId ?? null)
  const [events, setEvents] = useState<any[]>([])
  const [state, setState] = useState<string>('idle')
  const [kind, setKind] = useState<'author' | 'sync'>('author')
  const [error, setError] = useState<HelixError | null>(null)
  const cursor = useRef(0)
  const finished = useRef<string | null>(null)

  const running = state === 'running'

  // ---- adopt the server's latest run when this browser has no pointer -----
  //
  // `sessionStorage` only knows about runs THIS tab started. A run started in
  // another tab, on another machine, or before the browser was reopened would
  // leave the canvas blank while the server held the whole narration — which is
  // the "I came back and it was gone" the durable narration exists to prevent.
  //
  // Only when there is nothing to show. A run this tab started must never be
  // replaced by an older one just because the registry refreshed.
  useEffect(() => {
    if (!runId && latestRunId) {
      cursor.current = 0
      setRunId(latestRunId)
    }
  }, [runId, latestRunId])

  // ---- one poller, for whichever run this page is pointed at --------------
  //
  // Runs on mount too, which is what replays a run after a tab switch: the
  // events are already on the server, so the canvas fills in before the next
  // tick rather than starting blank.
  useEffect(() => {
    if (!runId) return
    let dead = false
    let timer = 0

    async function tick() {
      try {
        const out = await api.contextRunProgress(productId, runId!, cursor.current)
        if (dead) return
        if (out.events?.length) {
          setEvents((prev) => [...prev, ...out.events])
          cursor.current = out.cursor ?? cursor.current
        }
        // The run's OWN state, not an assumption. An adopted run is usually
        // already finished, and showing a spinner over a completed run is a
        // screen claiming work is happening that is not.
        setState(out.state ?? 'complete')
        if (out.state && out.state !== 'running') {
          // Reload the registry ONCE per finished run. Without the guard the
          // poller keeps firing a full refresh every second against a run that
          // is not going to change again.
          if (finished.current !== runId) {
            finished.current = runId
            onChanged()
          }
          return
        }
      } catch {
        // A poll that fails is not a run that failed — the run is on the
        // server and will be there on the next tick. Swallowed so a flaky
        // second does not clear a canvas mid-orchestration.
      }
      if (!dead) timer = window.setTimeout(tick, POLL_MS)
    }

    void tick()
    return () => { dead = true; window.clearTimeout(timer) }
  }, [productId, runId, onChanged])

  function begin(id: string, which: 'author' | 'sync') {
    cursor.current = 0
    finished.current = null
    setEvents([])
    setKind(which)
    setState('running')
    setRunId(id)
    remember(productId, { runId: id })
  }

  async function author() {
    if (!files.length) return
    setError(null)
    try {
      const up = await api.uploadDocuments(files)
      const out = await api.startContextAuthoring(productId, {
        root_path: up.root_path,
        files: files.map((f) => f.name),
      })
      begin(out.run_id, 'author')
    } catch (e) {
      setError(e as HelixError)
    }
  }

  const [clearing, setClearing] = useState(false)

  async function clearContext() {
    /* CONFIRMED, BECAUSE IT IS NOT UNDOABLE FROM THE UI. The rows are closed on
       record time rather than deleted, so nothing is lost to an auditor — but
       nothing on this screen brings them back either, and re-authoring costs a
       full run of nine readers. The count is in the prompt so the number being
       closed is the number the person agreed to. */
    const n = registry?.counts?.total ?? 0
    if (!window.confirm(
      `Close ${n} context artifact(s) on this product?

` +
      'They stop being live and stop being enforced. History is kept — this ' +
      'closes them rather than deleting them — but you will need to author ' +
      'again to replace them.',
    )) return
    setError(null)
    setClearing(true)
    try {
      await api.clearContext(productId)
      // `onChanged`, not a local reload: the registry lives on the parent and
      // the Resolution tab reads the same object, so refreshing only this
      // component would leave that tab showing the artifacts just closed.
      onChanged()
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setClearing(false)
    }
  }

  async function sync() {
    setError(null)
    try {
      const out = await api.syncContext(productId)
      begin(out.run_id, 'sync')
    } catch (e) {
      setError(e as HelixError)
    }
  }

  const view = readNarration(events)
  const synced = events.filter((e) => e.phase === 'sync_done').slice(-1)[0] ?? null

  return (
    <Section
      title="Context Authoring"
      icon={<Gavel size={15} />}
    >
      {error && <ErrorNote error={error} />}

      <div className="grid gap-3 lg:grid-cols-[minmax(0,0.85fr)_minmax(0,1.1fr)_minmax(0,0.95fr)]">
        <Panel label="Sources" hint="What the readers are given">
          <Sources
            files={files}
            setFiles={setFiles}
            onAuthor={author}
            onSync={sync}
            onClear={clearContext}
            clearing={clearing}
            artifacts={registry?.counts?.total ?? 0}
            busy={running && kind === 'author'}
            syncing={running && kind === 'sync'}
            unpublished={registry?.counts?.unpublished ?? 0}
          />
        </Panel>

        <Panel
          label="Agentic orchestration"
          hint={
            running
              ? kind === 'sync' ? 'Writing into the model' : 'Nine readers, concurrently'
              : 'Idle'
          }
          badge={running ? <Loader2 size={12} className="animate-spin text-brand-600" /> : null}
          flush
        >
          <Orchestration
            view={view}
            running={running}
            empty={
              registry?.counts?.total
                ? 'Idle — the registry on the right is from an earlier run.'
                : undefined
            }
          />
        </Panel>

        <Panel label="Context artifacts" hint="What the run produced">
          <Synthesis
            productId={productId}
            artifacts={registry?.artifacts ?? []}
            counts={registry?.counts}
            synced={synced}
          />
        </Panel>
      </div>
    </Section>
  )
}

function Panel({
  label, hint, badge, children, flush,
}: {
  label: string
  hint?: string
  badge?: React.ReactNode
  children: React.ReactNode
  flush?: boolean
}) {
  return (
    // A FIXED HEIGHT, not a minimum. With `min-h` the grid row grows to the
    // tallest column, so a product with forty artifacts stretched all three
    // panels down the page and buried the orchestration below the fold — the
    // one thing this screen exists to show. Pinned, each column scrolls inside
    // itself instead.
    <div className="flex h-[560px] flex-col rounded-xl border border-ink-900/10 bg-ink-50/40">
      <div className="flex items-center gap-2 border-b border-ink-900/8 px-3 py-2">
        <Network size={12} className="text-ink-400" />
        <span className="text-[11.5px] font-semibold text-ink-800">{label}</span>
        {hint && <span className="truncate text-[10.5px] text-ink-500">· {hint}</span>}
        <span className="ml-auto">{badge}</span>
      </div>
      <div className={cx('min-h-0 flex-1', flush ? 'p-1.5' : 'p-2.5')}>{children}</div>
    </div>
  )
}

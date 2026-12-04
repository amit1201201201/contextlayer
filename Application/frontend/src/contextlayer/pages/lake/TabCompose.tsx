import { useEffect, useMemo, useState } from 'react'
import { useOutletContext } from 'react-router-dom'
import {
  Ban,
  Boxes,
  Brain,
  Check,
  CircleHelp,
  Layers,
  Loader2,
  MessageSquare,
  Paperclip,
  Play,
  Send,
  Sparkles,
  TriangleAlert,
  Wand2,
} from 'lucide-react'
import { api, useApi, useJobStream, type HelixError } from '../../lib/api'
import { ComposeChat } from './ComposeChat'
import { GenerateDialog } from './GenerateDialog'
import { ModelFabric } from './ModelFabric'
import { ModelPicker } from '../../components/ModelPicker'
import { useMe } from '../../lib/session'
import { Badge, Chip, Empty, ErrorNote, Loading, Section, cx } from '../../components/ui'
import { useGuard } from '../../lib/capabilities'

/**
 * Compose — the Autopilot.
 *
 * The interaction order is the whole point, and it is the inverse of the usual
 * one: **you brief it, it proposes a plan, you approve, and only then does it
 * act.** The old order — pick sources, press Transform, a lake appears, and
 * *then* the human starts fixing what the machine guessed — put the human after
 * the machine instead of before and during it.
 *
 * Two layout decisions here are product decisions rather than styling:
 *
 * · **The right rail shows what the machine heard.** Structured extraction is
 *   lossy, so the extracted structures sit beside the prose that produced them
 *   and a mis-extraction is visible immediately rather than discovered after a
 *   compile has acted on it. The prose is kept verbatim, so it is recoverable.
 * · **`Will not do` renders at equal visual weight**, never in an accordion.
 *   What the Autopilot declined is as informative as what it proposes — and an
 *   empty list is a *warning*, because an Autopilot that excluded nothing
 *   usually means the brief stated no boundaries.
 */
export function TabCompose() {
  /**
   * Mounted under BOTH cockpits, deliberately.
   *
   * The compile pipeline does not change with scope — EXTRACT, RECONCILE,
   * MEDIATE, UNIFY run identically — and the only difference is the
   * `product_id` written on the concepts at the end. Cloning this file for the
   * product would create two pipelines that drift, and the one that drifts is
   * always the one you are not looking at.
   *
   * When `productId` is present the run writes that product's own layer;
   * absent, it writes the lake's shared layer that every product inherits.
   */
  const { lakeId, overview, productId, reload: reloadOverview } = useOutletContext<any>()
  const me = useMe()
  const scopedToProduct = Boolean(productId)
  // Whether the person reading may change this product. Still read by the
  // Generate button, which a disabled fieldset DOES reach — it is a real form
  // control. (The note here used to be about the Playground link, which was not
  // one and needed its own guard; that button has since been removed.)
  const canEdit = overview?.product?.can_edit !== false
  const productName = overview?.product?.name

  /**
   * THE BY-HAND PIPELINE IS HIDDEN, NOT DELETED.
   *
   * Brief → Composition Plan → Conversation → Staged compile is the same
   * build taken one step at a time, and every line of it still works. Nobody
   * uses it: the way this product is actually operated is to choose two models
   * and press Generate, so five stacked sections that play no part in that
   * read as a screen the reader is failing to understand.
   *
   * A flag rather than a deletion, deliberately. The manual path is the only
   * way to read a plan before it runs, and that is a real need for a reviewer —
   * it should come back behind a control, not be rewritten from scratch. Flip
   * this to `true` and the whole flow returns exactly as it was.
   */
  const SHOW_MANUAL_PIPELINE = false

  /** Both models bound and saved. Generate stays hidden until then. */
  const [modelsReady, setModelsReady] = useState(false)

  const [thread, setThread] = useState<any>(null)
  const [brief, setBrief] = useState<any>(null)
  const [plan, setPlan] = useState<any>(null)
  const [memory, setMemory] = useState<any[]>([])
  const [run, setRun] = useState<any>(null)
  const [events, setEvents] = useState<any[]>([])
  const [conflicts, setConflicts] = useState<any[]>([])

  /** The reconciliation wire's list key is `proposals`; only undecided ones
   *  are questions. Reading `c.conflicts` here left this ALWAYS empty — the
   *  decide cards never rendered, and the empty state looked like a page
   *  with nothing to do while the run sat paused. */
  const openProposals = (c: any): any[] =>
    ((c?.proposals ?? c?.conflicts ?? []) as any[]).filter((p) => !p.decided)
  const [error, setError] = useState<HelixError | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const compileGuard = useGuard('lakes', 'lake.compile')
  const [prose, setProse] = useState('')
  const [indexResult, setIndexResult] = useState<string | null>(null)
  //: The job whose narration is open. Separate from `run` because a refresh
  //: mid-compile must be able to resume the stream from a job id alone.
  const [streamingJob, setStreamingJob] = useState<string | null>(null)

  // Live narration. The events are the SAME rows the runner persists — the
  // stream is a delivery mechanism, not a second source of truth, which is why
  // a refresh mid-run resumes rather than losing the story.
  const stream = useJobStream(streamingJob)

  useEffect(() => {
    if (!streamingJob) return

    // The stream carries two kinds of frame. Narration rows have a `seq`; the
    // terminal `state` / `stream.end` frames do not, and rendering those in the
    // console would print two blank lines at the end of every run.
    const narration = stream.events.filter((e: any) => e && e.seq != null)
    if (narration.length) setEvents(narration)

    // **The run's own state, taken from the server.** Nothing here used to
    // learn that a job had finished: `run.state` was set at POST time to
    // `running` and only ever overwritten with `blocked`. Every other state —
    // completed, failed — was invisible to the screen, which is why a finished
    // compile and a crashed one looked identical.
    const terminal = [...stream.events]
      .reverse()
      .find((e: any) => e && e.seq == null && typeof e.state === 'string')

    // A run that stops at MEDIATE is not a failure — it is the product asking
    // for the decision only a human may make. Pull the questions the moment the
    // stream says so, rather than making the user press anything.
    const blocked = narration.some((e: any) => e?.phase === 'MEDIATE' && e?.kind === 'blocked')

    // The phase the last event came from, so the banner can say which stage is
    // running rather than naming the one the job started in.
    const phase = narration.length ? narration[narration.length - 1]?.phase : null
    const nextState = blocked ? 'blocked' : (terminal?.state ?? null)

    if (nextState || phase) {
      setRun((r: any) =>
        r ? { ...r, state: nextState ?? r.state, phase: phase ?? r.phase } : r,
      )
    }

    if (blocked) {
      void api
        .openConflicts(lakeId, productId)
        .then((c: any) => setConflicts(openProposals(c)))
        .catch(() => undefined)
    }
  }, [stream.events, stream.state, streamingJob, lakeId])

  /**
   * When the stream ends, ask the server what the job actually is.
   *
   * **The stream is a delivery optimisation; the job row is the truth.** A
   * screen whose only route to "this finished" is a frame arriving is a screen
   * that stays wrong whenever the frame does not: a backgrounded tab that lost
   * the connection, a proxy that closed an idle response, retries that ran out
   * — and, as seen, a terminal frame that simply did not make it into the last
   * render. The symptom was a run showing **Running — UNIFY** directly above
   * its own **"Compile complete."** line, which is the screen disagreeing with
   * itself in a way no user can resolve.
   *
   * `closed` covers the ordinary terminal end as well; re-reading one row there
   * is cheap and removes a whole class of "sometimes it sticks".
   */
  useEffect(() => {
    if (!streamingJob) return
    if (stream.state !== 'closed' && stream.state !== 'failed') return

    let live = true
    void api
      .jobEventsPolled(streamingJob)
      .then((r: any) => {
        if (!live) return
        const job = r.job ?? {}
        if (r.events?.length) setEvents(r.events)
        setRun((prev: any) =>
          prev
            ? { ...prev, state: job.state ?? prev.state, phase: job.phase ?? prev.phase }
            : prev,
        )
        if (job.state === 'blocked') {
          void api
            .openConflicts(lakeId, productId)
            .then((c: any) => setConflicts(openProposals(c)))
            .catch(() => undefined)
        }
      })
      .catch(() => undefined)

    return () => {
      live = false
    }
  }, [stream.state, streamingJob, lakeId])
  const [files, setFiles] = useState<any[]>([])
  /** The one-click agent path. */
  const [generating, setGenerating] = useState(false)

  /**
   * Cold-load restore.
   *
   * **This tab is unmounted every time you leave it** — `compose` is a sibling
   * route under the cockpit layout, so React Router throws away every
   * `useState` while the header (the layout) keeps its numbers. That is why the
   * page could report "No thread open on this lake" directly beneath a header
   * counting 27 concepts the thread had just produced.
   *
   * None of this is caching: the server holds the thread, the run and the
   * narration already. The browser was simply the only thing that ever knew
   * their ids, and nothing fetched them back. So we re-derive the chain from
   * the two things the URL gives us — lake and product.
   */
  const [restoring, setRestoring] = useState(true)

  useEffect(() => {
    let live = true
    setRestoring(true)
    void (async () => {
      // 1 · the thread. A READ, not the get-or-create POST: merely opening a
      //     tab must not write, and must not 403 for someone who may only read.
      const t: any = await api.currentThread(lakeId, productId).catch(() => null)
      if (!live) return
      if (t?.thread) setThread((prev: any) => prev ?? t.thread)

      // 2 · the most recent compile for THIS scope, finished ones included —
      //     the live-only filter made this a no-op for the commonest case.
      const r: any = await api
        .latestCompile(lakeId, productId, { includeFinished: true })
        .catch(() => null)
      if (!live) return
      if (r?.job) {
        setRun((prev: any) => prev ?? { job_id: r.job.job_id, run_id: r.job.run_id, ...r.job })
        // Subscribe ONLY to a job that can still emit. Opening an SSE stream
        // against a completed job is a connection that hangs forever.
        if (r.job.live) setStreamingJob((prev) => prev ?? r.job.job_id)
        else {
          // Terminal: fetch the narration once so the run card is not blank.
          const ev: any = await api.jobEventsPolled(r.job.job_id).catch(() => null)
          if (live && ev?.events) setEvents((prev) => (prev.length ? prev : ev.events))
        }
        // Blocked runs still need their decide cards back.
        if (r.job.state === 'blocked') {
          const c: any = await api.openConflicts(lakeId, productId).catch(() => null)
          if (live && c) setConflicts(openProposals(c))
        }
      }
      if (live) setRestoring(false)
    })()
    return () => {
      live = false
    }
    // Lake/product identity only — this restores once per cockpit entry.
  }, [lakeId, productId])

  const {
    data: conns,
    loading: connsLoading,
    error: connsError,
  } = useApi<any>(() => api.connections({ status: 'active' }), [lakeId, productId])
  const allSources: any[] = conns?.connections ?? []
  /**
   * The sources this scope actually compiles.
   *
   * `api.connections` is ORG-wide. Planning and compiling off that list meant a
   * product bound to one of six sources still pulled all six into its own
   * meaning layer — the header had already been fixed to count CHOSEN rather
   * than available; the tab that acts on the value had not.
   */
  const boundIds: string[] = overview?.source_selection?.bound_ids ?? []
  const sources = productId && boundIds.length > 0
    ? allSources.filter((s) => boundIds.includes(s.id))
    : allSources
  const withObjects = sources.filter((s) => s.objects > 0)

  async function open() {
    setBusy('thread')
    setError(null)
    try {
      // Send NO workspace. The server derives it from the lake, which is the
      // only correct source — workspace is control-plane, never something a
      // client should assert. The expression that used to guess it here
      // resolved to `undefined` under the product cockpit anyway (that overview
      // nests the lake as `{id,name,key}` with no workspace on it), so this
      // only ever worked because the server backfilled it. Left in place it is
      // a trap: a future overview that grows a truthy-but-wrong field would
      // start asserting the wrong workspace.
      setThread(await api.openThread(lakeId, undefined, true, productId))
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(null)
    }
  }

  /**
   * Upload now, reference at post time.
   *
   * The files land in a server-named folder immediately rather than being held
   * in the browser until the brief is posted: a half-written brief that loses
   * its attachments on a refresh is the kind of small betrayal that stops
   * people using a feature at all.
   */
  async function attach(picked: File[]) {
    if (!picked.length) return
    setBusy('attach')
    setError(null)
    try {
      const r: any = await api.uploadDocuments(picked)
      setFiles((prev) => [...prev, ...(r.stored ?? [])])
      if ((r.refused ?? []).length) {
        // Refusals are shown, never swallowed. A file silently dropped for its
        // extension is one the user believes the Autopilot has read.
        setIndexResult(null)
        setError({
          code: 'upload.partially_refused',
          message: `${r.refused.length} file(s) were not accepted.`,
          remediation: `Accepted types: ${(r.limits?.accepted ?? []).join(', ')}`,
        } as any)
      }
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(null)
    }
  }

  async function submitBrief() {
    if (!thread) return
    setBusy('brief')
    setError(null)
    try {
      const r: any = await api.postBrief(lakeId, thread.id, prose, {
        uploaded_file_refs: files,
      })
      setBrief(r)
      const m: any = await api.memory(lakeId, thread.id)
      setMemory(m.memory ?? [])
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(null)
    }
  }

  async function draft() {
    if (!thread) return
    setBusy('plan')
    setError(null)
    try {
      setPlan(
        await api.draftPlan(lakeId, {
          thread_id: thread.id,
          connection_ids: withObjects.map((s) => s.id),
          // The plan must be drafted at the SAME scope the run will execute
          // at. `runCompile` has always sent `product_id`; this did not send
          // the matching scope, so a product compile planned against the
          // lake's shared layer and then wrote to the product's own — the two
          // halves reconciling different worlds, with nothing on screen to say
          // so.
          compile_scope: scopedToProduct ? 'product' : 'lake',
          target_product_id: productId,
        }),
      )
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(null)
    }
  }

  async function approve() {
    if (!plan) return
    setBusy('approve')
    setError(null)
    try {
      // Optimistic concurrency: approving a plan someone revised under you must fail.
      await api.approvePlan(lakeId, plan.id, plan.version)
      setPlan({ ...plan, state: 'approved' })
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(null)
    }
  }

  /**
   * Striking returns a NEW plan version rather than mutating this one, so the
   * local state is replaced wholesale. Merging fields would leave `version`
   * stale, and the next approve would then fail optimistic concurrency for a
   * reason the user could not see.
   */
  async function strikeItems(itemIds: string[], reason: string) {
    if (!plan) return
    setBusy('strike')
    setError(null)
    try {
      setPlan(
        await api.strikePlanItems(lakeId, plan.id, {
          item_ids: itemIds,
          reason,
          expected_version: plan.version,
        }),
      )
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(null)
    }
  }

  /**
   * Indexing, as an explicit act.
   *
   * `runIndexEmbed` existed in the API client with no caller anywhere in the
   * app: the endpoint was reachable by curl and by nothing a person could
   * click. A lake compiled through the UI was therefore never embedded, and
   * the first symptom was an agent answering "I have no governed context" —
   * which reads as an empty product rather than an unindexed one.
   */
  async function runIndex() {
    setBusy('index')
    setError(null)
    try {
      const r: any = await api.runIndexEmbed(lakeId, productId)
      setIndexResult(
        r.ok
          ? `${r.embedded} embedded in ${r.calls} call(s) via ${r.model}. ` +
            `Re-running is free — only what has no vector is done again.`
          : `${r.error ?? 'Indexing degraded.'} ${r.remediation ?? ''}`,
      )
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(null)
    }
  }

  /**
   * Start the run and narrate it live.
   *
   * This used to await the whole compile inside one request. Minutes of work
   * behind a thirty-second browser ceiling meant the screen said "the API did
   * not answer in time" while the compile ran to completion — so the run is
   * detached, and `useJobStream` reads the events the runner persists as it
   * writes them.
   */
  async function compile() {
    if (!plan) {
      // A silent `return` here read as a dead button. The plan is not restored
      // on a cold load (the run is), so this is reachable on a re-entered tab
      // and has to say what is missing rather than doing nothing.
      setError({
        code: 'plan.not_loaded',
        message: 'The approved plan is not loaded on this screen.',
        remediation:
          'A compile runs against a specific approved plan. Draft one above (or approve the existing draft) and run it — the previous run and its narration stay on screen.',
      } as unknown as HelixError)
      return
    }
    setBusy('compile')
    setError(null)
    setEvents([])
    try {
      const r: any = await api.runCompile(lakeId, {
        plan_id: plan.id,
        thread_id: thread?.id,
        connection_ids: withObjects.map((c) => c.id),
        // Present ⇒ the concepts land on this product's own layer, overlaying
        // the shared one. Absent ⇒ they land on the shared layer itself.
        product_id: productId,
      })
      setRun(r)
      setStreamingJob(r.job_id)
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(null)
    }
  }

  /**
   * Settle one question — including every copy of it.
   *
   * Takes a LIST because the queue asks the same question more than once: the
   * same pair surfaced by two passes is two rows and one judgment, and making
   * someone answer it twice to unblock their own pipeline is the kind of
   * friction that gets a checkpoint resented rather than read. One click
   * settles the question; the server still records each proposal separately.
   */
  async function decide(ids: string[], action: string, reason?: string) {
    setBusy(ids[0])
    setError(null)
    try {
      // The contract's field is `decision`. Sending `action` 422'd — found,
      // like the empty refs, the first time a human drove this in a browser.
      //
      // **`reason` is not optional for park or reject.** The server raises
      // `reconciliation.reason_required` for those two, and `decide-many`
      // records the failure per proposal rather than raising — so this button
      // returned HTTP 200, settled nothing, and the response said "Each was
      // recorded as its own decision under your name." Park was a no-op that
      // reported success. The client already accepted `reason`; only the call
      // dropped it.
      const r: any = await api.decideReconciliationMany(lakeId, {
        proposal_ids: ids,
        decision: action,
        reason,
      })
      if ((r?.failed ?? []).length) {
        throw Object.assign(new Error(r.note ?? 'Nothing was recorded.'), {
          message: r.failed[0]?.why ?? r.note,
        })
      }
      const c: any = await api.openConflicts(lakeId, productId)
      const remaining = openProposals(c)
      setConflicts(remaining)
      // Resume only once every question is settled — the server refuses
      // otherwise, and asking it to refuse is worse than not asking.
      if (remaining.length === 0 && run?.job_id) {
        const resumed: any = await api.resumeCompileRun(run.job_id)
        setRun({ ...run, ...resumed })
        const ev: any = await api.jobEventsPolled(run.job_id)
        setEvents(ev.events ?? [])
      }
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(null)
    }
  }

  /**
   * Which layer this run writes into — stated before anything is typed, not in
   * a confirm dialog after the plan is approved. Compiling into the shared
   * layer when you meant the product's own layer changes what every other
   * product in the lake reads, and it is not obvious afterwards that it did.
   */
  /* THE "WRITING INTO …" BANNER IS HIDDEN, NOT DELETED.
     It named which layer a build writes to, which matters — but it repeated on
     every Compose visit for a scope the reader chose by navigating here. The
     JSX is kept whole behind the same flag as the manual pipeline, so it comes
     back with it. */
  const scopeBanner = SHOW_MANUAL_PIPELINE ? (
    <div
      className={cx(
        'flex flex-wrap items-center gap-x-3 gap-y-1.5 rounded-xl border px-4 py-2.5 text-[12.5px]',
        scopedToProduct
          ? 'border-brand-500/30 bg-brand-50/50'
          : 'border-ink-900/[0.08] bg-paper',
      )}
    >
      {scopedToProduct ? <Boxes size={15} className="text-brand-600" /> : <Layers size={15} className="text-ink-400" />}
      <span className="text-ink-700">
        Writing into{' '}
        {scopedToProduct ? (
          <>
            <strong className="text-ink-900">{productName ?? 'this product'}</strong>’s own meaning
            layer
          </>
        ) : (
          <>
            the lake’s <strong className="text-ink-900">shared</strong> meaning layer
          </>
        )}
      </span>
      <span className="text-ink-400">
        {scopedToProduct
          ? '— it overlays the shared layer for this product only. Every other product keeps what the lake says.'
          : '— every product in this lake inherits it, except where a product has forked that path.'}
      </span>
    </div>
  ) : null

  // ---- still restoring ---------------------------------------------------
  // NEVER show "no thread" before the read that would find one has returned.
  // Rendering an empty state during a fetch is how a tab switch reported that
  // months of work did not exist.
  if (restoring && !thread) {
    return (
      <div className="space-y-5">
        {scopeBanner}
        <Section
          title="Compose"
          icon={<Sparkles size={15} />}
          sub="Picking up where this lake left off…"
        >
          <Loading rows={4} />
        </Section>
      </div>
    )
  }

  // ---- no thread yet -----------------------------------------------------
  //
  // ONLY WHEN THE MANUAL PIPELINE IS SHOWN. A thread is the brief's container,
  // and the brief is hidden — `GenerateDialog` opens a thread of its own
  // (`api.openThread`), so the one-click path never needed one to exist first.
  // Left unguarded, a product with no thread got an "Open thread" empty state
  // instead of the models-then-Generate flow, which is the whole screen for a
  // product that has never been composed.
  if (!thread && SHOW_MANUAL_PIPELINE) {
    return (
      <div className="space-y-5">
        {scopeBanner}
        <Section
          title="Compose"
          icon={<Sparkles size={15} />}
          sub="Brief the Autopilot in plain language. It reads the discovered schema first, so its questions are informed rather than generic."
        >
          <Empty
            icon={<Wand2 size={19} />}
            tone="brand"
            title="No thread open on this lake."
            action={
              <button className="btn btn-brand" onClick={open} disabled={busy === 'thread'}>
                {busy === 'thread' ? <Loader2 size={14} className="animate-spin" /> : null}
                {busy === 'thread' ? 'Opening…' : 'Open thread'}
              </button>
            }
          />
          {error && (
            <div className="mt-4">
              <ErrorNote error={error} />
            </div>
          )}
        </Section>

        {/* The two inputs a compile actually has: what it reads, and what it
            reasons with. They sit side by side because they are the same
            decision asked twice, and because a builder who has chosen sources
            and not models has configured half a compile. */}
        <div className="grid items-start gap-5 xl:grid-cols-2">
          <SourceReadiness sources={sources} withObjects={withObjects} loading={connsLoading} error={connsError as HelixError | null} />
          <ModelFabric lakeId={lakeId} productId={productId} />
        </div>
      </div>
    )
  }

  return (
    <div className="space-y-5">
      {scopeBanner}

      {/* STEP ONE, AND IT COMES FIRST NOW.
          The models are an INPUT to Generate, so choosing them is not a detail
          to read afterwards — it is the first thing the screen asks for. Sat
          below the button, a builder could press Generate having chosen
          nothing, which is not a choice, it is accepting somebody else's. */}
      <ModelFabric
        lakeId={lakeId}
        productId={productId}
        onReadyChange={setModelsReady}
      />

      {/* STEP TWO, revealed only once step one is SAVED — see `modelsReady`. */}
      {modelsReady ? (
        <div className="flex flex-wrap items-center gap-4 rounded-2xl border border-pwc-logo-bright/30 bg-gradient-to-r from-brand-50 to-white px-5 py-4">
          <span className="grid h-11 w-11 shrink-0 place-items-center rounded-xl bg-[#D04A02] text-white">
            <Sparkles size={19} />
          </span>
          <div className="min-w-[260px] flex-1">
            <div className="text-[14px] font-semibold text-ink-900">
              Let the agent build it
            </div>
            <p className="mt-0.5 text-[12px] leading-relaxed text-ink-600">
              Reads every connected source and document, builds the ontology, metrics and
              relationships, renders the bundle and indexes it.
            </p>
          </div>
          <div className="flex shrink-0 items-center gap-2">
            <button
              onClick={() => setGenerating(true)}
              disabled={!canEdit}
              title={canEdit ? undefined : 'This product belongs to someone else.'}
              className="btn-brand rounded-lg px-4 py-2 text-[12.5px] font-semibold disabled:cursor-not-allowed disabled:opacity-40"
            >
              Generate
            </button>
            {/* NO PLAYGROUND BUTTON. This strip is one instruction — build the
                thing — and a second button beside it offered the opposite act
                (query what is already built) at equal weight. Playground keeps
                its own tab in the product strip above, which is where somebody
                goes to try a product rather than to compile one. */}
          </div>
        </div>
      ) : (
        /* SAYS WHAT IS MISSING. A build control that is simply absent leaves
           the reader looking for it; naming the one thing standing in the way
           turns a dead end into an instruction. */
        <div className="flex items-center gap-3 rounded-2xl border border-dashed border-ink-900/[0.14] bg-paper-50 px-5 py-4">
          <span className="grid h-9 w-9 shrink-0 place-items-center rounded-xl bg-ink-900/[0.04] text-ink-400">
            <Sparkles size={17} />
          </span>
          <p className="text-[12.5px] leading-relaxed text-ink-600">
            Choose a reasoning model and an embedding model above, then save them.
            <span className="text-ink-400"> Generate appears once both are bound.</span>
          </p>
        </div>
      )}

      {generating && (
        <GenerateDialog
          lakeId={lakeId}
          productId={productId}
          sources={withObjects}
          documents={overview?.documents ?? 0}
          method={overview?.product?.compilation_method ?? 'okf_files'}
          onClose={() => setGenerating(false)}
          onDone={() => {
            reloadOverview?.()
          }}
        />
      )}

      {/* Model Fabric has moved ABOVE Generate — see step one. */}

      {SHOW_MANUAL_PIPELINE && (
      <>
      <div className="flex flex-wrap items-center gap-2 rounded-xl border border-ink-900/[0.07] bg-paper px-4 py-2.5">
        <MessageSquare size={15} className="text-brand-500" />
        <span className="font-mono text-[11.5px] text-ink-600">{thread.id.slice(0, 8)}…</span>
        <Badge tone="brand">{thread.state}</Badge>
        {/* Point-of-use model choice, ON the workbench. The same choice the
            dock shows — one preference, carried on every model-assisted
            request: extraction, entity naming, induction, drafting, embed. */}
        <ModelPicker />
        <span
          className="ml-auto text-[11px] text-ink-400"
          title="owner_user_id records who OPENED the thread. It is never an authorisation input — a resident thread re-entered months later by a different person must not silently act with the first person's authority."
        >
          acting as <strong className="text-ink-700">{(me?.role ?? '—').replace(/_/g, ' ')}</strong> —
          capability resolves from who is acting now, not who opened this
        </span>
      </div>

      {error && <ErrorNote error={error} />}

      {/* ---- Brief ---------------------------------------------------- */}
      <div className="grid gap-5 lg:grid-cols-5">
        <Section
          className="lg:col-span-3"
          title="Brief"
          icon={<Sparkles size={15} />}
          sub="Versioned, never updated in place. Revising writes v2, and the prose is kept verbatim so a mis-extraction is always recoverable."
        >
          <textarea
            value={prose}
            onChange={(e) => setProse(e.target.value)}
            rows={9}
            className="field-input w-full text-[13.5px] leading-relaxed"
            placeholder="What is this lake for? What do particular words mean here? What should be left out, and what is confidential?"
          />
          {/* Attachments.
              `post_brief` has always accepted `uploaded_file_refs` and the
              server has always stored them on the brief — there was simply no
              control, so the field was reachable by curl and by nothing a
              person could click. What belongs here is material that shapes THIS
              build: a scope note, a list of house abbreviations, a marked-up
              protocol. Documents the organisation governs and re-reads on a
              schedule belong on a Files connection instead, and the hint says
              so rather than leaving people to guess. */}
          <div className="mt-3 rounded-xl border border-dashed border-ink-900/[0.16] p-3">
            <label className="flex cursor-pointer flex-wrap items-center gap-2.5">
              <Paperclip size={14} className="shrink-0 text-brand-600" />
              <span className="text-[12px] font-medium text-ink-700">
                Attach files to this brief
              </span>
              <input
                type="file"
                multiple
                className="hidden"
                onChange={(e) => attach(Array.from(e.target.files ?? []))}
              />
              <span className="rounded-md border border-ink-900/[0.14] px-2.5 py-1 text-[11.5px] text-ink-600">
                {busy === 'attach' ? 'Uploading…' : 'Choose files'}
              </span>
              <span className="text-[10.5px] leading-snug text-ink-400">
                For material that shapes this build — a scope note, your house
                abbreviations, an annotated protocol. Documents the organisation
                governs belong on a Files connection instead.
              </span>
            </label>
            {files.length > 0 && (
              <div className="mt-2 flex flex-wrap gap-1.5">
                {files.map((f: any, i: number) => (
                  <Chip key={i} variant="hollow">
                    {f.name ?? f.filename ?? 'file'}
                  </Chip>
                ))}
              </div>
            )}
          </div>

          <div className="mt-3 flex flex-wrap items-center gap-3">
            <button
              className="btn btn-brand"
              onClick={submitBrief}
              disabled={!prose.trim() || busy === 'brief'}
            >
              {busy === 'brief' ? <Loader2 size={14} className="animate-spin" /> : <Send size={14} />}
              {busy === 'brief' ? 'Reading…' : 'Post brief'}
            </button>
            <span className="text-[11.5px] text-ink-400">
              Posting a brief writes no meaning. It produces a plan, and nothing else.
            </span>
          </div>
        </Section>

        <aside className="space-y-3 lg:col-span-2">
          <div className="text-[11px] font-semibold uppercase tracking-[0.14em] text-ink-400">
            What the Autopilot heard
          </div>

          {!brief ? (
            <div className="rounded-xl border border-dashed border-ink-900/[0.14] bg-paper-50 p-4 text-[12px] leading-relaxed text-ink-400">
              Post the brief and the extracted structures appear here, beside your words — so a
              mis-extraction is visible before anything acts on it.
            </div>
          ) : (
            <>
              <Extracted
                title="Synonyms"
                items={brief.structured?.synonyms}
                render={(s: any) => `${s.term} → ${s.canonical}`}
              />
              <Extracted
                title="Exclusions"
                items={brief.structured?.exclusions}
                render={(s: any) => `${s.subject} excludes ${(s.excluded ?? []).join(', ')}`}
              />
              <Extracted
                title="Sensitivity"
                items={brief.structured?.sensitivity_directives}
                render={(s: any) => `${s.subject} → ${s.level}`}
              />

              <div className="rounded-xl border border-brand-200/70 bg-brand-50 p-3.5">
                <div className="flex items-center gap-2">
                  <Brain size={14} className="text-brand-600" />
                  <span className="text-[12px] font-semibold text-ink-900">
                    Memory seeded — {brief.memory_seeded ?? 0}
                  </span>
                </div>
                <p className="mt-1.5 text-[11px] leading-relaxed text-ink-600">
                  The brief is the <strong>first writer into memory</strong>, not a second store.
                  Follow-ups resolve against these decision objects rather than a transcript, which
                  is what makes <em>“the rule we agreed in August”</em> answerable.
                </p>
                <ul className="mt-2 space-y-0.5">
                  {memory.slice(0, 8).map((m) => (
                    <li key={m.id} className="font-mono text-[10.5px] text-ink-500">
                      {m.kind}: {m.key}
                    </li>
                  ))}
                </ul>
              </div>
            </>
          )}
        </aside>
      </div>

      {/* ---- Plan ------------------------------------------------------ */}
      <Section
        title="Composition Plan"
        icon={<Wand2 size={15} />}
        sub="An artefact, not a chat scroll — versioned, reviewable, approvable. Nothing executes until you approve it."
        right={
          plan ? (
            <div className="flex items-center gap-2">
              <Chip>v{plan.version}</Chip>
              <Badge tone={plan.state === 'approved' ? 'ok' : 'warn'}>{plan.state}</Badge>
            </div>
          ) : (
            <button className="btn btn-brand !px-3 !py-1.5 !text-[12px]" onClick={draft} disabled={busy === 'plan'}>
              {busy === 'plan' ? <Loader2 size={13} className="animate-spin" /> : <Wand2 size={13} />}
              {busy === 'plan' ? 'Drafting…' : 'Draft a plan'}
            </button>
          )
        }
      >
        {!plan ? (
          <Empty
            title="No plan drafted yet."
          />
        ) : (
          <PlanReview
            plan={plan}
            onApprove={approve}
            approving={busy === 'approve'}
            onStrike={strikeItems}
            striking={busy === 'strike'}
          />
        )}
      </Section>

      {/* Outside the approval gate on purpose. Open questions exist BEFORE a
          plan is approved — that is when they most need answering — and a chat
          that appears only after approval answers them too late. */}
      <ComposeChat
        lakeId={lakeId}
        threadId={thread?.id ?? null}
        openQuestions={plan?.open_questions ?? []}
      />

      {(plan?.state === 'approved' || run) && (
        <Section
          title="Staged compile"
          icon={<Play size={15} />}
          sub="EXTRACT → RECONCILE → MEDIATE → UNIFY, narrated against the plan you approved."
          right={
            // Show the run control whenever nothing is in flight — NOT merely
            // when no run exists. Restoring finished runs (which the mount
            // effect now does) made `!run` false forever, so returning to this
            // tab permanently hid the only way to start a compile.
            !run || run.live === false || ['completed', 'done', 'failed', 'dead'].includes(run.state) ? (
              <button
                className="btn btn-brand !px-3 !py-1.5 !text-[12px]"
                onClick={compile}
                // THE SERVER'S REASON, NOT A SECOND COPY OF THE RULE.
                // `compileGuard` comes from `area_actions` on /me, which the
                // same resolver produces that decides whether this area is
                // visible at all -- so "why is this greyed" and "why did the
                // API refuse" are one answer instead of two lists to keep in
                // step. The plan check stays first: it is a state problem, and
                // a missing plan is more actionable than a missing permission.
                disabled={busy === 'compile' || !plan || compileGuard.denied}
                title={
                  !plan
                    ? 'The approved plan is not loaded on this screen. Draft or approve a plan above to run one.'
                    : (compileGuard.reason ?? undefined)
                }
              >
                {busy === 'compile' ? <Loader2 size={13} className="animate-spin" /> : <Play size={13} />}
                {busy === 'compile' ? 'Starting…' : run ? 'Run again' : 'Execute plan'}
              </button>
            ) : null
          }
        >
          {!run ? (
            <Empty
              title="Not run yet."
            />
          ) : (
            <CompileRun
              run={run}
              events={events}
              conflicts={conflicts}
              onDecide={decide}
              busy={busy}
              onIndex={runIndex}
              indexResult={indexResult}
            />
          )}
        </Section>
      )}
      </>
      )}
    </div>
  )
}

/**
 * The narrated run, and the checkpoint where it stops.
 *
 * A `blocked` run renders as a **question**, not an error. It is the product
 * working: the deep pass found something the plan did not settle, and merging
 * on a guess is the one shortcut that would make every earlier safeguard
 * pointless.
 */
function CompileRun({
  run,
  events,
  conflicts,
  onDecide,
  busy,
  onIndex,
  indexResult,
}: {
  run: any
  events: any[]
  conflicts: any[]
  onDecide: (ids: string[], action: string, reason?: string) => void
  busy: string | null
  onIndex: () => void
  indexResult: string | null
}) {
  //: Which question is being parked, and the note that makes the park valid.
  //: Held per card rather than globally so opening one does not clear another.
  const [parking, setParking] = useState<string | null>(null)
  const [parkNote, setParkNote] = useState('')

  // **Five states, not two.** This was `blocked ? paused : complete`, so
  // `queued`, `running` and `failed` all rendered as a green tick reading
  // "Compile complete." — the detached POST returns `state: "running"`, which
  // meant the banner announced success about two seconds after the click,
  // every time, while the run had not started a single phase.
  //
  // A run that is still working must look like it is working. A run that died
  // must say so; claiming success over a failure is the worst of the five.
  const blocked = run.state === 'blocked'
  const failed = run.state === 'failed' || run.state === 'dead'
  const done = run.state === 'completed' || run.state === 'done'
  const working = !blocked && !failed && !done

  // The same pair raised twice is ONE question. Collapsing them here is what
  // turns "six cards blocking my pipeline" back into the three judgments the
  // run actually needs from a person.
  const questions = useMemo(() => {
    const m = new Map<string, any>()
    conflicts.forEach((c) => {
      const key = `${c.conflict_type}|${c.left_ref ?? c.left}|${c.right_ref ?? c.right}`
      const g = m.get(key)
      if (g) g.ids.push(c.id)
      else m.set(key, { ...c, key, ids: [c.id] })
    })
    return [...m.values()]
  }, [conflicts])

  // Only offer one answer for everything when everything IS the same question
  // type. A merge-all across a semantic collision and a synonymy pair would be
  // one click applying two different judgments.
  const allSameRecommendation =
    questions.length > 0 && questions.every((q) => q.conflict_type === 'synonymy')

  const tone = blocked
    ? 'border-warn/30 bg-warn/[0.06]'
    : failed
      ? 'border-danger/30 bg-danger/[0.06]'
      : done
        ? 'border-ok/25 bg-ok/[0.05]'
        : 'border-brand-500/25 bg-brand-500/[0.05]'

  const headline = blocked
    ? `Paused at MEDIATE — ${run.unresolved} identity question(s) need you.`
    : failed
      ? `Compile failed in ${run.phase ?? 'an early phase'}. Nothing further was written.`
      : done
        ? 'Compile complete. Every concept is unverified until a steward says otherwise.'
        : `Running — ${run.phase ?? 'EXTRACT'}. This reads every bound source, so it takes minutes, not seconds.`

  return (
    <div className="space-y-4">
      <div className={cx('flex flex-wrap items-center gap-3 rounded-xl border px-4 py-3', tone)}>
        {blocked ? (
          <TriangleAlert size={16} className="text-warn" />
        ) : failed ? (
          <TriangleAlert size={16} className="text-danger" />
        ) : working ? (
          <Loader2 size={16} className="animate-spin text-brand-600" />
        ) : (
          <Check size={16} className="text-ok" />
        )}
        <span className="text-[13px] font-semibold text-ink-900">{headline}</span>
        <span className="ml-auto font-mono text-[11px] text-ink-400">
          {String(run.run_id ?? '').slice(0, 8)} · {run.phase}
        </span>
      </div>

      {/* The step between "compiled" and "findable".
          Deliberately a button and not an automatic tail of the compile:
          embedding is the one model call whose output is STORED, and it is
          charged per token to whoever owns the binding. A compile that spent
          that money without being asked would be the wrong default — so the
          cost is stated here, before the click. */}
      {done && (
        <div className="mt-2 flex flex-wrap items-center gap-3 rounded-xl border border-ink-900/[0.08] bg-paper p-3">
          <Sparkles size={15} className="shrink-0 text-brand-600" />
          <div className="min-w-0 flex-1">
            <div className="text-[12.5px] font-semibold text-ink-800">
              Make this findable by meaning
            </div>
            <p className="mt-0.5 text-[11.5px] leading-relaxed text-ink-500">
              {indexResult
                ? indexResult
                : 'Embeds every concept and passage that has no vector yet — one batched ' +
                  'call, and re-running is free because the work is selected by what is ' +
                  'missing. Skip it and retrieval still works and still cites; a question ' +
                  'phrased in different words from the concept simply will not find it.'}
            </p>
          </div>
          <button
            type="button"
            disabled={busy === 'index'}
            onClick={onIndex}
            className="btn-brand shrink-0 rounded-lg px-3.5 py-1.5 text-[12px] font-semibold disabled:opacity-50"
          >
            {busy === 'index' ? 'Indexing…' : 'Index now'}
          </button>
        </div>
      )}

      <div className="max-h-[280px] overflow-y-auto rounded-xl border border-ink-900/[0.08] bg-ink-900/[0.02] py-1.5">
        {events.map((e) => (
          <div key={e.seq} className="flex gap-3 px-3 py-1">
            <span className="w-7 shrink-0 text-right font-mono text-[10.5px] text-ink-300">{e.seq}</span>
            <span className="w-[68px] shrink-0 font-mono text-[10.5px] text-brand-500">{e.phase}</span>
            <span
              className={cx(
                'text-[11.5px] leading-snug',
                e.level === 'warn' ? 'text-warn' : e.level === 'error' ? 'text-danger' : 'text-ink-600',
              )}
            >
              {e.message}
            </span>
          </div>
        ))}
      </div>

      {blocked && questions.length > 0 && (
        <div className="space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <div className="text-[11px] font-semibold uppercase tracking-[0.12em] text-ink-500">
              Identity questions
            </div>
            <span className="text-[11px] text-ink-400">
              {questions.length === conflicts.length
                ? `${conflicts.length} to settle`
                : `${conflicts.length} raised · ${questions.length} distinct — duplicates settle together`}
            </span>
            {/* The compile is STOPPED until these are answered. When the whole
                remaining set is the same kind of question with the same
                recommendation, answering it once is the honest interaction —
                clicking "merge" eight times is not eight judgments. */}
            {questions.length > 1 && allSameRecommendation && (
              <button
                className="btn btn-brand ml-auto !px-3 !py-1.5 !text-[12px]"
                onClick={() => onDecide(questions.flatMap((q) => q.ids), 'map')}
                disabled={busy !== null}
                title="Every remaining question is a source-table ↔ pack-entity synonymy pair. Each is still recorded as its own decision."
              >
                Same thing — merge all {questions.length}
              </button>
            )}
          </div>
          {questions.map((c) => (
            <div key={c.key} className="rounded-xl border border-ink-900/[0.10] bg-paper p-4">
              <div className="flex flex-wrap items-center gap-2">
                <Badge tone={c.conflict_type === 'semantic_collision' ? 'danger' : 'warn'}>
                  {String(c.conflict_type).replace(/_/g, ' ')}
                </Badge>
                {c.ids.length > 1 && (
                  <Chip
                    variant="hollow"
                    title="The same pair was raised more than once. One answer settles every copy — and each is still recorded separately."
                  >
                    asked {c.ids.length}×
                  </Chip>
                )}
                {c.measured_pct != null && (
                  <Chip
                    variant="brand"
                    title="Counted by SQL. Re-run the query below and you get the same number — that is what makes this evidence rather than an assertion."
                  >
                    {Math.round(c.measured_pct * 100)}% measured overlap
                  </Chip>
                )}
                {c.measured_pct == null && c.confidence != null && (
                  <Chip
                    variant="hollow"
                    title="No SQL measurement applies to this pair; the score is structural (name and shape similarity), which is why a human decides it."
                  >
                    confidence {Math.round(c.confidence * 100)}%
                  </Chip>
                )}
              </div>
              {/* The wire says left_ref/right_ref; the old fields rendered two
                  EMPTY boxes — found the first time a human walked this in a
                  browser rather than through the API. */}
              <div className="mt-2 grid gap-2 sm:grid-cols-2">
                <div className="rounded-lg bg-paper-50 px-3 py-2 font-mono text-[11.5px] text-ink-800">
                  {c.left_ref ?? c.left ?? '—'}
                </div>
                <div className="rounded-lg bg-paper-50 px-3 py-2 font-mono text-[11.5px] text-ink-800">
                  {c.right_ref ?? c.right ?? '—'}
                </div>
              </div>
              {c.measurement_sql && (
                <pre className="mt-2 max-h-24 overflow-auto rounded-lg bg-ink-900/[0.04] p-2.5 font-mono text-[10.5px] text-ink-600">
                  {c.measurement_sql}
                </pre>
              )}
              <div className="mt-3 flex flex-wrap gap-1.5">
                <button
                  className="btn btn-brand !px-3 !py-1.5 !text-[12px]"
                  onClick={() => onDecide(c.ids, 'map')}
                  disabled={busy !== null}
                >
                  Same thing — merge
                </button>
                <button
                  className="btn btn-light !px-3 !py-1.5 !text-[12px]"
                  onClick={() => onDecide(c.ids, 'keep_distinct')}
                  disabled={busy !== null}
                >
                  Genuinely different
                </button>
                <button
                  className="btn btn-ghost !px-3 !py-1.5 !text-[12px]"
                  onClick={() => setParking(parking === c.key ? null : c.key)}
                  disabled={busy !== null}
                  title="Park blocks nothing and guesses nothing, but keeps an owner."
                >
                  Park
                </button>
              </div>

              {/* **Park needs a sentence, and the server has always said so.**
                  It raises `reconciliation.reason_required`, so the button that
                  sent no reason settled nothing while reporting success. The
                  note is also the useful half: "ask Priya, she owns this" is
                  what stops the next compile re-raising the same question. */}
              {parking === c.key && (
                <div className="mt-2 flex flex-wrap items-center gap-2">
                  <input
                    autoFocus
                    value={parkNote}
                    onChange={(e) => setParkNote(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' && parkNote.trim()) {
                        onDecide(c.ids, 'park', parkNote.trim())
                        setParking(null)
                        setParkNote('')
                      }
                    }}
                    placeholder="Why park it? e.g. ask Priya, she owns this table"
                    className="field-input min-w-[280px] flex-1 !py-1.5 text-[12px]"
                  />
                  <button
                    className="btn btn-light !px-3 !py-1.5 !text-[12px]"
                    disabled={!parkNote.trim() || busy !== null}
                    onClick={() => {
                      onDecide(c.ids, 'park', parkNote.trim())
                      setParking(null)
                      setParkNote('')
                    }}
                  >
                    Park it
                  </button>
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

// ---------------------------------------------------------------------------
function PlanReview({
  plan,
  onApprove,
  approving,
  onStrike,
  striking,
}: {
  plan: any
  onApprove: () => void
  approving: boolean
  onStrike?: (itemIds: string[], reason: string) => void
  striking?: boolean
}) {
  //  Striking items is the control every item's rationale promises ("strike it
  //  out if it is not part of this lake"), and it is load-bearing: EXTRACT
  //  models exactly the objects the approved plan maps, so what survives here
  //  is precisely what gets built. Selection is per item, never select-all —
  //  removing 27 items with one click is not a review.
  const [struck, setStruck] = useState<string[]>([])
  const [strikeReason, setStrikeReason] = useState('')

  const items: any[] = plan.items ?? []
  const willNot: string[] = plan.will_not_do ?? []
  const questions: any[] = plan.open_questions ?? []
  const findings: any[] = plan.reconciliation_findings ?? []
  const s = plan.summary ?? {}

  const byKind = items.reduce<Record<string, any[]>>((acc, i) => {
    ;(acc[i.kind] ??= []).push(i)
    return acc
  }, {})

  // An approved plan is the contract the compile runs against, so it does not
  // move underneath it. Revise before approving.
  const canStrike = Boolean(onStrike) && plan.state !== 'approved'

  return (
    <div className="space-y-5">
      <div className="grid gap-3 sm:grid-cols-4">
        <Tile label="Objects read" value={s.objects_read ?? 0} />
        <Tile label="Entities proposed" value={s.entities_proposed ?? 0} />
        <Tile
          label="Joins from declared keys"
          value={s.joins_from_declared_keys ?? 0}
          hint="Facts the source states, not inferences"
          tone="ok"
        />
        <Tile
          label="Sensitivity proposals"
          value={s.sensitivity_proposals ?? 0}
          hint="From your rules — awaiting a steward"
        />
      </div>

      {/* The provenance line a reader trusts to know what to double-check, so
          it must not overclaim. It asserted "no model was involved" even after
          entity naming started asking one. */}
      {s.derivation === 'deterministic_from_discovered_schema' && (
        <div className="rounded-xl border border-ink-900/[0.07] bg-paper-50 px-4 py-2.5 text-[11.5px] leading-relaxed text-ink-500">
          This plan was derived <strong>deterministically from the discovered schema</strong> — no
          model was involved. Every item traces to an object, a column or a key that discovery
          actually found.
        </div>
      )}
      {s.derivation === 'mixed_schema_and_model' && (
        <div className="rounded-xl border border-ink-900/[0.07] bg-paper-50 px-4 py-2.5 text-[11.5px] leading-relaxed text-ink-500">
          <strong>Structure is deterministic; naming is not.</strong> Mappings, join rules and
          sensitivity tags trace to an object, a column or a key discovery actually found. The
          entity <em>names</em> were proposed by{' '}
          <span className="font-mono">{(s.model_assisted ?? ['a model']).join(', ')}</span> — each
          row carries what named it, and striking one costs nothing.
        </div>
      )}

      {Object.entries(byKind).map(([kind, list]) => (
        <div key={kind}>
          <div className="mb-1.5 flex items-center gap-2">
            <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-500">
              {kind.replace(/_/g, ' ')} · {list.length}
            </span>
            {list[0]?.deterministic ? (
              <Chip title="Applied mechanically. The model does not get to re-litigate a decision already settled.">
                deterministic
              </Chip>
            ) : (
              <Chip variant="light" title="Authored generatively against the plan's intent, then reviewed in Atlas.">
                generative
              </Chip>
            )}
          </div>
          <ul className="space-y-1">
            {list.map((i, idx) => {
              const isStruck = struck.includes(i.id)
              return (
                <li
                  key={i.id ?? idx}
                  className={cx(
                    'flex items-start gap-2.5 rounded-lg border px-3.5 py-2.5 transition-colors',
                    isStruck
                      ? 'border-ink-900/[0.07] bg-paper opacity-55'
                      : 'border-ink-900/[0.07] bg-paper',
                  )}
                >
                  {canStrike && (
                    <input
                      type="checkbox"
                      checked={isStruck}
                      onChange={(e) =>
                        setStruck((prev) =>
                          e.target.checked ? [...prev, i.id] : prev.filter((x) => x !== i.id),
                        )
                      }
                      className="mt-0.5 accent-brand-500"
                      title="Strike this item. It will not be compiled, and the reason is recorded on the next plan version."
                    />
                  )}
                  <div className="min-w-0">
                    <div
                      className={cx(
                        'text-[12.5px] font-medium text-ink-900',
                        isStruck && 'line-through',
                      )}
                    >
                      {label(i)}
                    </div>
                    {i.rationale && (
                      <div className="mt-0.5 text-[11px] leading-relaxed text-ink-500">
                        {i.rationale}
                      </div>
                    )}
                  </div>
                </li>
              )
            })}
          </ul>
        </div>
      ))}

      {/* Equal visual weight — never an accordion. */}
      <div
        className={cx(
          'rounded-xl border p-4',
          willNot.length === 0 ? 'border-warn/30 bg-warn/[0.05]' : 'border-ink-900/[0.10] bg-paper',
        )}
      >
        <div className="flex items-center gap-2">
          {willNot.length === 0 ? (
            <TriangleAlert size={15} className="text-warn" />
          ) : (
            <Ban size={15} className="text-ink-500" />
          )}
          <span className="text-[13px] font-semibold text-ink-900">Will not do</span>
        </div>
        {willNot.length === 0 ? (
          <p className="mt-1.5 text-[12px] leading-relaxed text-ink-700">
            <strong>The Autopilot excluded nothing.</strong> That is usually a sign the brief stated
            no boundaries rather than that none exist — check that what you meant to leave out was
            actually heard, in the panel above.
          </p>
        ) : (
          <ul className="mt-2 space-y-1">
            {willNot.map((w, i) => (
              <li key={i} className="text-[12.5px] leading-relaxed text-ink-600">
                · {w}
              </li>
            ))}
          </ul>
        )}
      </div>

      {questions.length > 0 && (
        <div className="rounded-xl border border-ink-900/[0.10] bg-paper p-4">
          <div className="flex items-center gap-2">
            <CircleHelp size={15} className="text-brand-500" />
            <span className="text-[13px] font-semibold text-ink-900">
              Open questions · {questions.length}
            </span>
          </div>
          {/* `ruled_out` is rendered HERE and not only in the chat below.
              This panel is where the plan is judged, and a question shown
              without the candidates already eliminated reads as though the
              Autopilot never looked — which is the exact impression the
              foreign-key pass was written to remove. */}
          <ul className="mt-2 space-y-1.5">
            {questions.map((q, i) => (
              <li key={i} className="text-[12.5px] leading-relaxed text-ink-600">
                {q.question}
                {q?.ruled_out?.length > 0 && (
                  <span className="mt-0.5 block font-mono text-[10.5px] text-ink-400">
                    already ruled out by declared keys: {q.ruled_out.join(', ')}
                  </span>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}

      {findings.length > 0 && (
        <div className="rounded-xl border border-ink-900/[0.10] bg-paper p-4">
          <div className="text-[13px] font-semibold text-ink-900">
            Cross-source identity · {findings.length}
          </div>
          <ul className="mt-2 space-y-1.5">
            {findings.map((f, i) => (
              <li key={i} className="text-[12px] text-ink-600">
                <span className="font-mono text-[11px]">{f.left}</span> vs{' '}
                <span className="font-mono text-[11px]">{f.right}</span>
                <span className="ml-2 text-ink-400">{f.evidence?.basis}</span>
              </li>
            ))}
          </ul>
          <p className="mt-2 text-[11px] leading-relaxed text-ink-400">
            A name match is a candidate, not a match. Nothing merges until the deep pass counts real
            value overlap and a human decides.
          </p>
        </div>
      )}

      {canStrike && struck.length > 0 && (
        <div className="flex flex-wrap items-center gap-3 rounded-xl border border-warn/30 bg-warn/[0.05] px-4 py-3">
          <Ban size={15} className="text-warn" />
          <span className="text-[12.5px] text-ink-800">
            <strong>{struck.length}</strong> item{struck.length === 1 ? '' : 's'} struck — they will
            not be compiled.
          </span>
          <input
            value={strikeReason}
            onChange={(e) => setStrikeReason(e.target.value)}
            placeholder="Why? This is recorded in the next version's Will-not-do."
            className="field-input min-w-[240px] flex-1 !py-1.5 text-[12px]"
          />
          <button
            className="btn btn-light !text-[12px]"
            onClick={() => setStruck([])}
            disabled={striking}
          >
            Clear
          </button>
          <button
            className="btn btn-brand !text-[12px]"
            onClick={() => onStrike?.(struck, strikeReason.trim())}
            disabled={striking || strikeReason.trim().length < 3}
            title="Revises the plan into a new version. The struck items stay readable on this one."
          >
            {striking ? <Loader2 size={13} className="animate-spin" /> : <Ban size={13} />}
            Revise plan
          </button>
        </div>
      )}

      {/* HITL gate 1. */}
      <div className="flex flex-wrap items-center gap-3 border-t border-ink-900/[0.07] pt-4">
        {plan.state === 'approved' ? (
          <span className="flex items-center gap-2 text-[13px] font-semibold text-ok">
            <Check size={15} /> Plan approved — execution may proceed.
          </span>
        ) : (
          <>
            <button className="btn btn-brand" onClick={onApprove} disabled={approving}>
              {approving ? <Loader2 size={14} className="animate-spin" /> : <Check size={14} />}
              {approving ? 'Approving…' : 'Approve plan'}
            </button>
            <span className="max-w-2xl text-[11.5px] leading-relaxed text-ink-400">
              Approving a plan is the operator's own act against an ungated Dev lake, so it
              deliberately does not enter the approval engine — the gate here is{' '}
              <em>a human read it</em>, not maker ≠ checker. The gates that do require a second
              person come later, at the Test freeze and the Prod release.
            </span>
          </>
        )}
      </div>
    </div>
  )
}

function label(i: any): string {
  const sp = i.spec ?? {}
  if (i.kind === 'join_rule') {
    return `${sp.from}.${(sp.from_columns ?? []).join(', ')} → ${sp.to}.${(sp.to_columns ?? []).join(', ')}`
  }
  if (i.kind === 'table_mapping') return `${sp.entity} ← ${sp.source}.${sp.object}`
  if (i.kind === 'sensitivity_tag') return `${sp.object} → ${sp.level}`
  return sp.name ?? sp.object ?? i.kind
}

function Tile({
  label,
  value,
  hint,
  tone,
}: {
  label: string
  value: any
  hint?: string
  tone?: 'ok'
}) {
  return (
    <div
      className={cx(
        'rounded-xl border p-3.5',
        tone === 'ok' ? 'border-ok/25 bg-ok/[0.05]' : 'border-ink-900/[0.07] bg-paper',
      )}
    >
      <div className="text-[10px] font-semibold uppercase tracking-[0.1em] text-ink-400">{label}</div>
      <div className="mt-1 font-display text-[21px] font-bold leading-none text-ink-900">{value}</div>
      {hint && <div className="mt-1 text-[10.5px] leading-snug text-ink-400">{hint}</div>}
    </div>
  )
}

function Extracted({
  title,
  items,
  render,
}: {
  title: string
  items?: any[]
  render: (i: any) => string
}) {
  return (
    <div className="rounded-xl border border-ink-900/[0.07] bg-paper p-3.5">
      <div className="text-[11.5px] font-semibold text-ink-700">
        {title} — {items?.length ?? 0}
      </div>
      {!items?.length ? (
        <div className="mt-1 text-[11px] text-ink-300">Nothing detected.</div>
      ) : (
        <ul className="mt-1.5 space-y-1">
          {items.map((i, idx) => (
            <li key={idx} className="text-[11.5px] leading-snug text-ink-600">
              {render(i)}
              {i.quote && (
                <span className="ml-1 text-ink-300">— “{String(i.quote).slice(0, 52)}”</span>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

/**
 * Sources must be discovered before a brief is worth writing: informed
 * clarifying questions are impossible without a schema, and pretending
 * otherwise is exactly what makes an Autopilot feel like a chatbot.
 */
function SourceReadiness({
  sources,
  withObjects,
  loading,
  error,
}: {
  sources: any[]
  withObjects: any[]
  loading?: boolean
  error?: HelixError | null
}) {
  return (
    <Section title="Bound sources" sub="The Autopilot reads these before it asks you anything.">
      {/* "Not fetched yet" and "fetch failed" are NOT "no active source".
          Collapsing all three into one empty array is what put a flat denial on
          screen beside a header reading "3 of 3 sources chosen". */}
      {loading ? (
        <Loading rows={3} />
      ) : error ? (
        <ErrorNote error={error} />
      ) : sources.length === 0 ? (
        <Empty
          title="No active source."
        />
      ) : (
        <ul className="space-y-1.5">
          {sources.map((s) => (
            <li
              key={s.id}
              className="flex flex-wrap items-center gap-2 rounded-lg border border-ink-900/[0.07] bg-paper-50 px-3 py-2"
            >
              <span className="text-[12.5px] font-medium text-ink-900">{s.name}</span>
              <Chip>{s.connector_kind}</Chip>
              {s.objects > 0 ? (
                <Badge tone="ok">{s.objects} object(s) discovered</Badge>
              ) : (
                <Badge tone="warn">not discovered yet</Badge>
              )}
            </li>
          ))}
        </ul>
      )}
      {sources.length > 0 && withObjects.length === 0 && (
        <p className="mt-3 text-[12px] leading-relaxed text-warn">
          No source has been discovered. Run discovery from the connection page — a plan is derived
          from discovered structure, and there is none yet.
        </p>
      )}
    </Section>
  )
}

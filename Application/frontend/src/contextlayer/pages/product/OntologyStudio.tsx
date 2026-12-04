import { useEffect, useMemo, useRef, useState } from 'react'
import {
  ArrowRight,
  Check,
  FileText,
  Loader2,
  Quote,
  RotateCcw,
  Sparkles,
  Table2,
  Trash2,
  TriangleAlert,
} from 'lucide-react'

import { api, type HelixError } from '../../lib/api'
import { Badge, Chip, ErrorNote, cx } from '../../components/ui'
import { PassageEvidence } from '../../components/PassageEvidence'
import { ASSETS } from '../../../design/assets'

/**
 * The Ontology Studio — the engine's proposals, reviewed as one pack.
 *
 * Everything on this screen was proposed by the agent and NONE of it is
 * applied. The review model is the same inversion used everywhere else in the
 * product: the reviewer is not confirming eighty correct things, they are
 * hunting for the wrong ones. Everything is kept unless struck.
 *
 * **The citation is the entire point of the layout.** Each row carries the
 * evidence that justified it — the columns it was derived from, or the sentence
 * it was lifted out of, with the document it came from. A reviewer who cannot
 * see why a concept was proposed will approve it unread, and eighty unread
 * approvals is not governance, it is laundering.
 */

type Kind =
  | 'predicates'
  | 'entities'
  | 'relationships'
  | 'metrics'
  | 'glossary'
  | 'rules'
  //: The sixth knowledge class. Present here so `pick` can carry it to the
  //: server; a kind the reviewer can strike must be a kind this union knows.
  | 'attributes'

const SECTIONS: Array<{ key: Kind; label: string; blurb: string }> = [
  // Predicates lead, and that ordering is not cosmetic. Accepting one changes
  // the lake's TYPE SYSTEM and unblocks the relationships beneath it, so a
  // reviewer who strikes a verb should see what it costs before they scroll
  // past the relationships that depended on it.
  {
    key: 'predicates',
    label: 'New relationship types',
    blurb: 'Verbs your business needs that the registry does not have yet',
  },
  { key: 'entities', label: 'Entities', blurb: 'The things this business talks about, and where each attribute lives' },
  { key: 'relationships', label: 'Relationships', blurb: 'How they connect, and what evidences it' },
  { key: 'metrics', label: 'Metrics', blurb: 'Numbers, with the contract that makes them reproducible' },
  { key: 'glossary', label: 'Glossary', blurb: 'Terms the documents define' },
  { key: 'rules', label: 'Business rules', blurb: 'Obligations the documents state' },
]

export function OntologyStudio({
  lakeId,
  productId,
  onDone,
}: {
  lakeId: string
  productId?: string
  onDone?: () => void
}) {
  // The proposals now come from the SERVER, not from a hand-off.
  //
  // They used to arrive through a module-level Map with a 30-minute TTL:
  // `:synthesize` returned them in the response body and wrote nothing, so a
  // refresh lost the set and this screen then re-ran the whole engine and
  // produced a DIFFERENT one than the user had just been told was waiting.
  // The build job persists them instead, so the hand-off is a read.
  const [phase, setPhase] = useState<'idle' | 'running' | 'review' | 'saving' | 'done'>('idle')

  /** Seconds since the build started. The ONLY honest progress signal there is.
   *
   * `:synthesize` is one blocking POST — there is no event stream to subscribe
   * to — so a percentage bar here would be invented. An elapsed clock beside
   * the real pass list tells somebody the run is alive and roughly where it is
   * without asserting a position the server never sent. */
  const [elapsed, setElapsed] = useState(0)
  useEffect(() => {
    if (phase !== 'running') return
    setElapsed(0)
    const t = setInterval(() => setElapsed((n) => n + 1), 1000)
    return () => clearInterval(t)
  }, [phase])
  const [result, setResult] = useState<any>(null)
  const [struck, setStruck] = useState<Set<string>>(new Set())
  const [accepted, setAccepted] = useState<{
    generation: number
    reviewed_at: string | null
    entities: number
    relationships: number
    metrics: number
    glossary: number
    rules: number
  } | null>(null)
  const [error, setError] = useState<HelixError | null>(null)
  const [created, setCreated] = useState<{ n: number; edges: number; verbs: number }>({
    n: 0,
    edges: 0,
    verbs: 0,
  })

  // Read the pack the last build left, if there is one. A product that was
  // built minutes ago should open on its proposals, not on an empty screen
  // with a button that would spend another minute of model calls.
  useEffect(() => {
    let live = true
    if (!productId) return
    api
      .productSynthesis(productId)
      .then((r) => {
        if (!live) return
        // ALREADY ACCEPTED is a state, not the absence of one.
        //
        // `read_live_pack` filters `state = 'proposed'`, so an accepted pack
        // vanishes from this response -- and the tab rendered that the same
        // way as never-built: an invitation to build. A steward who had just
        // accepted 91 proposals came back to exactly the screen they started
        // from, with nothing acknowledging the 86 concepts they landed.
        if (!r?.pack && r?.accepted) {
          setAccepted(r.accepted)
          return
        }
        if (!r?.pack) return
        if (r.pack.unreadable) {
          setError({ message: r.pack.note } as HelixError)
          return
        }
        setResult(r.pack)
        // ACCEPT IT, do not queue a review.
        //
        // A proposed pack found on mount means a build finished while nobody
        // was watching — the follower died with the page. Rendering it as a
        // review screen made "I navigated away and came back" produce a
        // different outcome from "I stayed", and the outcome it produced is the
        // approval gate this product deliberately removed: an item-by-item
        // strike list, from the same person who just asked for the build.
        //
        // `acceptPack` still lands on the review screen if the server REFUSES
        // (the 40-predicate cap is the expected case). That is a person being
        // asked because the machine could not finish, which is the one time
        // asking is right.
        void acceptPack(r.pack, new Set())
      })
      .catch(() => {
        // A missing pack is not an error state: the product may simply never
        // have been built. The idle screen with its Run button is correct.
      })
    return () => {
      live = false
    }
  }, [productId])

  const idOf = (kind: Kind, i: number) => `${kind}:${i}`
  const strike = (id: string, on: boolean) =>
    setStruck((s) => {
      const n = new Set(s)
      on ? n.add(id) : n.delete(id)
      return n
    })

  /** The engine's own narration, newest last. Replayed from seq 0 on mount, so
   *  a refresh mid-run resumes the story instead of losing it. */
  const [live, setLive] = useState<PassEvent[]>([])

  /** Live while this component is mounted. The poll loop below outlives a
   *  navigation otherwise: it would keep calling `setPhase` on an unmounted
   *  tree, and — worse — a second mount would start a SECOND follower against
   *  the same job, doubling the narration. */
  const alive = useRef(true)
  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
    }
  }, [])

  /** Follow a job that is ALREADY RUNNING, from `fromSeq`.
   *
   *  Split out of `run` because it has two callers and used to have one. The
   *  loop lived inside the click handler, so it existed only for as long as the
   *  page did: navigating away killed the follower, `phase` reset to `idle` on
   *  the next mount, and the studio showed its opening card while the job ran
   *  on to completion unwatched. Nothing was lost except every sign of it —
   *  which invites the one response that makes it worse, clicking Build again.
   */
  /** Follow a job that is ALREADY RUNNING, from `fromSeq`.
   *
   *  Split out of `run`, which had it inline. The loop therefore existed only
   *  for as long as the page did: navigating away killed the follower, `phase`
   *  reset to `idle` on the next mount, and the studio showed its opening card
   *  while the job ran on to completion unwatched. Nothing was lost except
   *  every sign of it — which invites the one response that makes it worse,
   *  clicking Build again.
   *
   *  `fromSeq` is what makes RESUMING different from restarting: the events
   *  already narrated are replayed from the server rather than lost, so a
   *  return mid-build picks the story up where it was.
   */
  async function follow(jobId: string, fromSeq = 0) {
    // NARROWS `productId` for the whole function. Both callers already have
    // one — the click handler takes the lake path when there is none, and the
    // recovery effect returns early — but the compiler cannot see that across
    // a closure, and the alternative (`productId!`) asserts something the type
    // does not say and the test that guards this file matches on.
    if (!productId) return
    let seq = fromSeq
    let settled = false
    let misses = 0

    // Polled rather than EventSource, because that is what every other run in
    // this product does and `jobEventsPolled` replays from a seq — which is
    // what makes a mid-run refresh resume rather than start blank.
    while (!settled) {
      if (!alive.current) return
      const ev: any = await api.jobEventsPolled(jobId, seq).catch(() => null)
      for (const e of ev?.events ?? []) {
        seq = Math.max(seq, e.seq ?? seq)
        if (e.phase === 'SYNTHESIZE' && e.message) {
          setLive((prev) => [
            ...prev,
            {
              message: e.message,
              passKey: e.payload?.pass_key ?? '',
              state: e.payload?.state ?? '',
              proposed: e.payload?.proposed,
              verified: e.payload?.verified,
            },
          ])
        }
        if (e.event_type === 'error') {
          setError({ message: e.message } as HelixError)
          setPhase('idle')
          return
        }
      }
      // `ev.job.state`, NOT `ev.state`. The route nests the job -- reading
      // the flat key produced `undefined`, `settled` never became true, and
      // the loop polled for as long as the tab stayed open: every pass
      // showed its green tick while the header timer ran on, and the review
      // screen below (which only renders once this loop EXITS) never
      // appeared. One wrong key read as three separate bugs.
      const state = ev?.job?.state ?? ''
      settled = ['completed', 'failed', 'dead'].includes(state)

      // A poll that keeps failing must not spin silently either. `.catch`
      // above turns a network error into `null`, which is indistinguishable
      // here from "still running" -- so count them and give up rather than
      // poll a dead job until the access token expires.
      if (ev === null) {
        misses += 1
        if (misses >= 10) {
          setError({ message: 'Lost contact with the run.' } as HelixError)
          setPhase('idle')
          return
        }
      } else {
        misses = 0
      }
      if (!settled) await new Promise((r) => setTimeout(r, 1200))
    }

    if (!alive.current) return

    // The pack the job persisted. Read rather than returned: the job's own
    // result lives in `helix_synthesis_packs`, which is also what a refresh
    // reads, so there is one source for what was proposed.
    const r = await api.productSynthesis(productId).catch(() => null)
    if (!alive.current) return
    if (r?.pack && !r.pack.unreadable) {
      setResult(r.pack)
      setStruck(new Set())
      // **Building the model IS the decision.** This used to stop here and
      // ask the person to approve, item by item, the ontology they had just
      // asked for -- a second decision about the same act, in the same
      // sitting, which is the shape nobody reads and everybody clicks
      // through. What lands is now written straight away and is visible in
      // the Atlas, where it can be edited, commented on and ultimately
      // approved ONCE, for the whole product.
      //
      // Nothing is lost: the pack is persisted either way, `accept` writes
      // everything as `draft` rather than as settled fact, and a refusal
      // drops through to the review screen with the reason.
      await acceptPack(r.pack, new Set())
    } else {
      setPhase('idle')
    }
  }

  async function run() {
    setPhase('running')
    setError(null)
    setLive([])
    try {
      // The JOB path needs a product; the lake-level door has none, so it keeps
      // the synchronous call. Narration is a product-scoped feature because the
      // job row is — not a capability being withheld.
      if (!productId) {
        const r = await api.synthesizeOntology(lakeId)
        setResult(r)
        setStruck(new Set())
        setPhase('review')
        return
      }
      // A DURABLE JOB, not a blocking POST. See `api.buildOntologyJob`.
      //
      // The route is idempotent: asked while one is already running it returns
      // that job rather than starting a second, so a double click costs one
      // wasted request and not two engines proposing over one estate.
      const job = await api.buildOntologyJob(productId)
      await follow(job.job_id, 0)
    } catch (e) {
      setError(e as HelixError)
      setPhase('idle')
    }
  }

  /** RESUME A BUILD THAT WAS ALREADY RUNNING when this page mounted.
   *
   *  Read-only: `ontologyBuildStatus` is a GET, so visiting a product cannot
   *  start a build. `ontology:build` would have answered the same question, but
   *  it is a POST and asking it on mount would build a model on every product
   *  somebody merely opened.
   */
  useEffect(() => {
    if (!productId) return
    let cancelled = false
    ;(async () => {
      const s = await api.ontologyBuildStatus(productId).catch(() => null)
      if (cancelled || !alive.current || !s?.running) return
      setPhase('running')
      setError(null)
      setLive([])
      // From seq 0, not from `s.last_event_seq`: the point of coming back is to
      // SEE what happened, and starting at the server's high-water mark would
      // resume a narration with none of its story.
      await follow(s.job_id, 0)
    })()
    return () => {
      cancelled = true
    }
  }, [productId])

  const kept = useMemo(() => {
    if (!result) return {} as Record<Kind, any[]>
    const pick = (k: Kind, arr: any[]) =>
      (arr ?? []).filter((_: any, i: number) => !struck.has(idOf(k, i)))
    return {
      predicates: pick('predicates', result.predicates),
      entities: pick('entities', result.entities),
      relationships: pick('relationships', result.relationships),
      metrics: pick('metrics', result.metrics),
      glossary: pick('glossary', result.glossary),
      rules: pick('rules', result.rules),
    } as Record<Kind, any[]>
  }, [result, struck])

  // A struck predicate takes its relationships with it — they cannot be written
  // without the verb. Counting them in "will be created" would promise facts
  // the accept cannot deliver, and the reviewer would find them missing later
  // with nothing on screen explaining why.
  const total = Object.entries(kept).reduce(
    (n, [k, a]) =>
      n +
      (a?.length ?? 0) +
      (k === 'predicates'
        ? (a ?? []).reduce((m: number, p: any) => m + (p.relationships?.length ?? 0), 0)
        : 0),
    0,
  )

  /**
   * Write the pack. **Takes the pack explicitly** so the automatic path can
   * call it in the same tick the build finishes -- `kept` is a `useMemo` over
   * `result`, and `result` is not readable until React has re-rendered.
   */
  async function acceptPack(pack: any, omit: Set<string>) {
    const pick = (k: Kind) =>
      ((pack?.[k] ?? []) as any[]).filter((_: any, i: number) => !omit.has(idOf(k, i)))
    setPhase('saving')
    setError(null)
    try {
      const r = await api.acceptSynthesis(lakeId, {
        product_id: productId,
        predicates: pick('predicates'),
        entities: pick('entities'),
        relationships: pick('relationships'),
        metrics: pick('metrics'),
        glossary: pick('glossary'),
        rules: pick('rules'),
        attributes: pick('attributes'),
      })
      setCreated({
        n: (r.created ?? []).length,
        edges: r.edges ?? 0,
        verbs: (r.registered_verbs ?? []).length,
      })
      // Accepted proposals are no longer proposals. Leaving them cached would
      // re-offer concepts that now exist.
      setPhase('done')
      onDone?.()
    } catch (e) {
      // **The review screen is the FALLBACK, not the gate.** The server caps
      // predicates at 40 because accepting one widens the lake's type system
      // rather than its contents, and that cap is a 422 -- never a silent
      // truncation. When it fires (or anything else refuses) the person lands
      // here with the error and can strike items and retry. That is a person
      // being asked because the machine genuinely could not finish, which is
      // a different thing from asking for approval on every build.
      setError(e as HelixError)
      setPhase('review')
    }
  }

  /** The manual retry, from the fallback review screen. */
  function save() {
    return acceptPack(result, struck)
  }

  /* ------------------------------------------------------------------ idle */
  // ACCEPTED, AND SAYING SO. Shown before the idle screen because "you have
  // already done this" is the answer to the question the idle screen asks.
  // A steward who accepts and comes back should not be greeted by the button
  // they already pressed.
  if (accepted && phase === 'idle') {
    return (
      <div className="rounded-2xl border border-ok/30 bg-ok/[0.05] p-6 text-center">
        <Check size={22} className="mx-auto text-ok" />
        <div className="mt-2 text-[14px] font-semibold text-ink-900">
          This model is accepted
        </div>
        <p className="mx-auto mt-1 max-w-[62ch] text-[12.5px] leading-relaxed text-ink-600">
          Generation {accepted.generation} landed {accepted.entities} entities,{' '}
          {accepted.relationships} relationships, {accepted.metrics} metrics,{' '}
          {accepted.glossary} glossary terms and {accepted.rules} rules — all{' '}
          <strong>drafts</strong>. They are on the Atlas tab, and in the
          bundle on Repository.
          {accepted.reviewed_at && (
            <> Accepted {new Date(accepted.reviewed_at).toLocaleString()}.</>
          )}
        </p>
        <button
          onClick={() => {
            setAccepted(null)
            void run()
          }}
          className="btn btn-light mt-4 !px-4 !py-2 !text-[12.5px]"
        >
          Model again
        </button>
        <p className="mx-auto mt-2 max-w-[62ch] text-[11px] leading-relaxed text-ink-500">
          Re-running proposes against the estate as it stands now — useful after
          connecting a source or uploading a document. Nothing already accepted is
          removed.
        </p>
      </div>
    )
  }

  if (phase === 'idle' || phase === 'running') {
    /* A CARD, NOT A BAR.
     *
     * The two paragraphs that used to sit here were removed, and what was left
     * — an icon and a button on one line — read as a toolbar stranded at the
     * top of an empty page. This tab has nothing else on it until a model has
     * been built, so the one thing it offers should look like an offer.
     *
     * Same shape as the Guardrails catalogue card: plate, name, one line of
     * what it does, action across the foot. One line, not four — enough for a
     * reader to know what the button will do without the page becoming
     * something to read.
     */
    return (
      <div className="space-y-4">
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
          <div className="hx-card-soft flex flex-col p-5">
            <span className="grid h-11 w-11 place-items-center rounded-xl border border-ink-900/[0.08] bg-white">
              <Sparkles size={20} className="text-[#D04A02]" />
            </span>

            <h3 className="mt-3.5 text-[14px] font-semibold text-ink-900">
              Semantic model
            </h3>
            <p className="mt-1 text-[12px] leading-relaxed text-ink-600">
              Reads the connected schemas and documents, then proposes entities,
              relationships, metrics and rules as drafts in the Atlas.
            </p>

            {/* `mt-auto` so the action sits on the foot of the card whatever
                the description wraps to — a row of these must line up. */}
            <div className="mt-auto pt-5">
              {phase === 'idle' ? (
                <button
                  onClick={run}
                  className="btn-brand w-full rounded-lg px-4 py-2.5 text-[12.5px] font-semibold"
                >
                  Build the model <ArrowRight size={13} className="ml-1 inline" />
                </button>
              ) : (
                <span className="flex w-full items-center justify-center gap-2 rounded-lg border border-ink-900/[0.08] bg-paper-50 px-4 py-2.5 text-[12.5px] font-medium text-ink-600">
                  <Loader2 size={15} className="animate-spin text-link" />
                  Modelling…
                  <span className="tabular-nums text-ink-400">
                    {Math.floor(elapsed / 60)}:{String(elapsed % 60).padStart(2, '0')}
                  </span>
                </span>
              )}
            </div>
          </div>
        </div>

        {/* Full width, under the card: a progress bar squeezed into a third of
            the row is a progress bar nobody can read. */}
        {phase === 'running' && <BuildProgress elapsed={elapsed} live={live} />}
        {error && <ErrorNote error={error} />}
      </div>
    )
  }

  /* ------------------------------------------------------------------ done */
  /* THE PACK IS BEING WRITTEN — SHOW THAT, NOT THE PACK.
   *
   * `saving` had no branch of its own, so it fell through to the review screen
   * below: the full strike list, headed "Everything is kept unless you strike
   * it — 98 will be created", rendered while the accept POST was already in
   * flight. On a pack of that size the write takes long enough to read the
   * list, so the automatic path LOOKED like an approval gate that ticked itself
   * — the exact screen this product removed on purpose.
   *
   * The review screen is still the fallback: `acceptPack` sets `review` when
   * the server refuses (the 40-predicate cap is the expected case), and that is
   * a person being asked because the machine could not finish.
   *
   * The mark rather than a spinner, matching AgentFabric's `LoadingComponent`
   * — the same wait, in the same product family, should look the same.
   */
  if (phase === 'saving') {
    return (
      <div
        role="status"
        className="flex flex-col items-center justify-center gap-4 rounded-2xl border border-ink-900/[0.08] bg-paper px-6 py-16"
      >
        <img
          src={ASSETS.pwcLogo.src}
          alt=""
          aria-hidden="true"
          className="h-[56px] w-auto animate-pulse"
        />
        <div className="text-center">
          <div className="text-[14px] font-semibold text-ink-900">Writing the model</div>
          <p className="mt-1 text-[12px] text-ink-500">
            {total} item(s) landing as drafts.
          </p>
        </div>
      </div>
    )
  }

  if (phase === 'done') {
    return (
      <div className="rounded-2xl border border-ok/30 bg-ok/[0.06] p-6 text-center">
        <Check size={26} className="mx-auto text-ok" />
        <div className="mt-2 text-[15px] font-semibold text-ink-900">
          {created.n} concepts and {created.edges} relationships created
        </div>
        <p className="mx-auto mt-1 max-w-[52ch] text-[12px] leading-relaxed text-ink-600">
          All <strong>drafts</strong>, each with its citation recorded. Read them on
          the Atlas — the graph is on the Graph tab.
        </p>
        {created.verbs > 0 && (
          <p className="mx-auto mt-2 max-w-[56ch] text-[11.5px] leading-relaxed text-ink-500">
            {created.verbs} new relationship type{created.verbs === 1 ? '' : 's'} joined this
            lake's registry. Unlike the concepts above, that is a change to the{' '}
            <strong className="text-ink-700">type system</strong> — every concept in this lake may
            now use {created.verbs === 1 ? 'it' : 'them'}, and the Type Registry lists{' '}
            {created.verbs === 1 ? 'it' : 'them'} alongside the built-ins.
          </p>
        )}
        <button onClick={() => setPhase('idle')} className="btn btn-light mt-4 !text-[12px]">
          Model again
        </button>
      </div>
    )
  }

  /* ---------------------------------------------------------------- review */
  const r = result ?? {}
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2 rounded-xl border border-ink-900/[0.08] bg-paper px-4 py-3">
        {/* Tables and documents counted apart. Together they read as one
            number that matches neither: a creator who connected nine tables and
            six policies was told the engine had read "15 tables". */}
        <Chip variant="hollow">{r.profile?.tables ?? 0} tables</Chip>
        <Chip variant="hollow">{r.profile?.columns ?? 0} columns</Chip>
        {(r.profile?.documents ?? 0) > 0 && (
          <Chip variant="hollow">{r.profile.documents} documents</Chip>
        )}
        <Chip variant="hollow">{r.profile?.passages ?? 0} passages</Chip>
        {(r.rejected_count ?? 0) > 0 && (
          <Chip variant="hollow">{r.rejected_count} unevidenced, dropped</Chip>
        )}
        <span className="ml-auto text-[11.5px] text-ink-500">
          Everything is kept unless you strike it —{' '}
          <strong className="text-ink-800">{total}</strong> will be created
        </span>
      </div>

      {error && <ErrorNote error={error} />}

      {SECTIONS.map((s) => {
        const rows: any[] = r[s.key] ?? []
        if (!rows.length) return null
        return (
          <section key={s.key} className="rounded-2xl border border-ink-900/[0.07] bg-paper">
            <header className="flex items-center gap-2 border-b border-ink-900/[0.06] px-5 py-3">
              <span className="text-[13px] font-semibold text-ink-900">{s.label}</span>
              <span className="text-[11.5px] text-ink-400">{rows.length}</span>
              <span className="text-[11.5px] text-ink-500">— {s.blurb}</span>
            </header>
            <ul className="divide-y divide-ink-900/[0.05]">
              {groupByDocument(rows).map(({ document, items }) => (
                <li key={document || '—'}>
                  {/* Rules and glossary terms are read the way they were
                      written: one document at a time. A flat list of sixty-two
                      obligations from four unrelated policies is the same
                      information arranged so nobody finishes it. Grouping
                      hides nothing — it just matches how a person reviews. */}
                  {document && (
                    <div className="flex items-center gap-2 bg-paper-50 px-5 py-1.5">
                      <FileText size={11} className="text-ink-300" />
                      <span className="text-[10.5px] font-semibold uppercase tracking-[0.08em] text-ink-500">
                        {document}
                      </span>
                      <span className="text-[10.5px] text-ink-400">{items.length}</span>
                    </div>
                  )}
                  <ul className="divide-y divide-ink-900/[0.05]">
                    {items.map(({ row, i }) => {
                const id = idOf(s.key, i)
                const out = struck.has(id)
                return (
                  <li
                    key={id}
                    className={cx('px-5 py-3 transition', out && 'bg-ink-900/[0.015] opacity-55')}
                  >
                    <div className="flex items-start gap-2">
                      <div className="min-w-0 flex-1">
                        {s.key === 'predicates' ? (
                          <PredicateHead row={row} out={out} />
                        ) : s.key === 'relationships' ? (
                          <div className={cx('text-[12.5px]', out && 'line-through')}>
                            <strong className="text-ink-900">{row.from}</strong>{' '}
                            <span className="rounded bg-brand-50 px-1.5 py-0.5 font-mono text-[11px] text-link">
                              {row.verb}
                            </span>{' '}
                            <strong className="text-ink-900">{row.to}</strong>
                          </div>
                        ) : (
                          <div
                            className={cx(
                              'flex flex-wrap items-center gap-x-2 gap-y-1 text-[12.5px] font-semibold text-ink-900',
                              out && 'line-through',
                            )}
                          >
                            {row.name ?? row.title}
                            {row.established === false && (
                              <span className="text-[10.5px] font-normal text-ink-400">
                                mentioned once
                              </span>
                            )}
                            {row.computable === false && <NotComputable missing={row.missing} />}
                            {row.severity && <SeverityChip severity={row.severity} />}
                          </div>
                        )}
                        {(row.definition || row.means || row.statement || row.why) && (
                          <p className="mt-0.5 text-[11.5px] leading-snug text-ink-600">
                            {row.definition || row.means || row.statement || row.why}
                          </p>
                        )}
                        {s.key === 'metrics' && <MetricContract row={row} />}
                        {s.key === 'rules' && <RuleContract row={row} />}
                        {/* The evidence. Columns, or the sentence — never nothing. */}
                        <Evidence row={row} lakeId={lakeId} productId={productId} />
                        {s.key === 'entities' && <Attributes rows={row.attributes} />}
                      </div>
                      <button
                        type="button"
                        onClick={() => strike(id, !out)}
                        title={out ? 'Put it back' : 'Strike it'}
                        className="shrink-0 rounded p-1 text-ink-400 hover:bg-ink-900/[0.05] hover:text-danger"
                      >
                        {out ? <RotateCcw size={13} /> : <Trash2 size={13} />}
                      </button>
                    </div>
                  </li>
                      )
                    })}
                  </ul>
                </li>
              ))}
            </ul>
          </section>
        )
      })}

      <div className="sticky bottom-3 flex flex-wrap items-center gap-3 rounded-xl border border-ink-900/[0.1] bg-paper/95 px-5 py-3 backdrop-blur">
        <span className="text-[11.5px] text-ink-500">
          {struck.size > 0 && (
            <>
              <strong className="text-ink-800">{struck.size}</strong> struck ·{' '}
            </>
          )}
          Everything lands as a <strong className="text-ink-800">draft</strong> — nothing goes live.
        </span>
        {/* NO BUSY STATE HERE ANY MORE. Pressing this sets `saving`, and
            `saving` now returns the writing screen above rather than falling
            through to this one — so the spinner it used to swap in could never
            render. TypeScript proved it: with the early return in place, the
            `phase === 'saving'` it tested was narrowed to `never`. */}
        <button
          onClick={save}
          disabled={total === 0}
          className="btn-brand ml-auto rounded-lg px-4 py-2 text-[12.5px] font-semibold disabled:opacity-50"
        >
          {`Accept ${total} as drafts`}
        </button>
      </div>
    </div>
  )
}

/**
 * Rows bucketed by the document they came from, order preserved.
 *
 * Schema-derived rows carry no document and fall into a single unlabelled
 * bucket, which renders exactly as the flat list did — so entities and
 * relationships are unaffected and only the document-derived sections gain
 * the grouping.
 */
function groupByDocument(rows: any[]): Array<{ document: string; items: Array<{ row: any; i: number }> }> {
  const buckets = new Map<string, Array<{ row: any; i: number }>>()
  rows.forEach((row, i) => {
    const doc = String(row.document ?? row.document_evidence?.[0]?.document ?? '')
    buckets.set(doc, [...(buckets.get(doc) ?? []), { row, i }])
  })
  return [...buckets.entries()].map(([document, items]) => ({ document, items }))
}

/**
 * A proposed verb, and what it unblocks.
 *
 * This section is different in kind from every other one on the page and the
 * layout says so. Accepting an entity adds a concept; accepting this adds a
 * word to the language the whole lake may speak from then on. So it shows the
 * reading in both directions — the thing a reader needs to judge whether the
 * verb is right — and states plainly how many relationships are waiting on it,
 * because striking it silently drops them.
 */
function PredicateHead({ row, out }: { row: any; out: boolean }) {
  const waiting = row.relationships?.length ?? 0
  return (
    <>
      <div className={cx('flex flex-wrap items-center gap-2 text-[12.5px]', out && 'line-through')}>
        <span className="rounded bg-brand-50 px-1.5 py-0.5 font-mono text-[11.5px] font-semibold text-link">
          {row.verb}
        </span>
        <span className="text-ink-500">
          reads “<strong className="font-medium text-ink-800">{row.label}</strong>” forward,
          “<strong className="font-medium text-ink-800">{row.inverse_label}</strong>” back
        </span>
        {row.cardinality && (
          <Chip variant="hollow">{String(row.cardinality).replace(/_/g, '–')}</Chip>
        )}
      </div>
      {row.examples?.length > 0 && (
        <ul className="mt-1 space-y-0.5">
          {row.examples.slice(0, 4).map((ex: string) => (
            <li key={ex} className="text-[11.5px] text-ink-600">
              <ArrowRight size={10} className="mr-1 inline text-ink-300" />
              {ex}
            </li>
          ))}
        </ul>
      )}
      {waiting > 0 && (
        <p className="mt-1 text-[10.5px] text-ink-400">
          {out ? (
            <span className="text-warn">
              {waiting} relationship{waiting === 1 ? '' : 's'} will be dropped with it — nothing
              can be written with an unregistered verb.
            </span>
          ) : (
            <>
              Registers the type, then writes {waiting} relationship{waiting === 1 ? '' : 's'} with
              it.
            </>
          )}
        </p>
      )}
    </>
  )
}

/**
 * The mapping layer, rendered where the reviewer already is.
 *
 * Business name on the left, physical column on the right, and the semantic
 * role between them — which is the generic form of the distinction that makes
 * a semantic layer worth having: two money columns are both money and are not
 * the same number. A filtered mapping shows its condition, because *"base pay
 * is the line where component = 'Base salary'"* is the kind of derivation that
 * otherwise lives only in somebody's head.
 */
function Attributes({ rows }: { rows?: any[] }) {
  const [open, setOpen] = useState(false)
  if (!rows?.length) return null
  const shown = open ? rows : rows.slice(0, 4)
  return (
    <div className="mt-2 rounded-lg border border-ink-900/[0.07] bg-paper-50/60 p-2">
      <div className="mb-1 text-[10px] font-semibold uppercase tracking-[0.09em] text-ink-400">
        Attributes — business name → where it lives
      </div>
      <ul className="space-y-0.5">
        {shown.map((a: any) => (
          <li key={a.name} className="flex flex-wrap items-baseline gap-x-1.5 text-[10.5px]">
            <span className="font-medium text-ink-700">{a.name}</span>
            <RoleDot role={a.semantic_role} />
            <span className="text-ink-300">→</span>
            <span className="font-mono text-ink-500">{a.maps_to}</span>
            {a.filter && (
              <span className="rounded bg-paper px-1 py-px font-mono text-[9.5px] text-link">
                where {a.filter}
              </span>
            )}
          </li>
        ))}
      </ul>
      {rows.length > 4 && (
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          className="mt-1 text-[10.5px] text-ink-400 underline-offset-2 hover:text-ink-700 hover:underline"
        >
          {open ? 'Show fewer' : `+${rows.length - 4} more`}
        </button>
      )}
    </div>
  )
}

/** Nine roles, nine colours. Colour is a hint; the word is the answer. */
function RoleDot({ role }: { role?: string }) {
  if (!role) return null
  const tone: Record<string, string> = {
    identifier: 'bg-ink-400',
    monetary: 'bg-[#D04A02]',
    quantity: 'bg-[#7D8B99]',
    rate: 'bg-[#B03E02]',
    temporal: 'bg-[#4A7C8C]',
    category: 'bg-[#8C7A4A]',
    text: 'bg-ink-300',
    boolean: 'bg-[#5A7D5A]',
    geo: 'bg-[#6A5A8C]',
  }
  return (
    <span className="inline-flex items-center gap-1 text-[9.5px] text-ink-400" title={role}>
      <span className={cx('inline-block h-1.5 w-1.5 rounded-full', tone[role] ?? 'bg-ink-300')} />
      {role}
    </span>
  )
}

/**
 * A metric that cannot be produced, said out loud.
 *
 * The alternative is what every catalogue does: the metric is defined, a
 * consumer asks for it, and something returns empty. Naming the missing column
 * turns a mystery into a backlog item — and it is the same check in every
 * domain, because it is a column lookup, not a business judgement.
 */
function NotComputable({ missing }: { missing?: string[] }) {
  return (
    <span
      className="inline-flex items-center gap-1 rounded border border-warn/40 bg-warn/[0.1] px-1.5 py-px text-[9.5px] font-semibold uppercase tracking-wide text-ink-700"
      title={
        missing?.length
          ? `The estate has no ${missing.join(', ')}`
          : 'A required attribute is missing from the connected sources'
      }
    >
      <TriangleAlert size={9} className="text-warn" />
      not computable
      {missing?.length ? <span className="font-mono font-normal normal-case">· {missing[0]}</span> : null}
    </span>
  )
}

function SeverityChip({ severity }: { severity: string }) {
  const tone: Record<string, string> = {
    high: 'border-danger/40 bg-danger/[0.08] text-danger',
    medium: 'border-warn/40 bg-warn/[0.1] text-ink-700',
    low: 'border-ink-900/[0.14] bg-ink-900/[0.03] text-ink-500',
  }
  return (
    <span
      className={cx(
        'rounded border px-1.5 py-px text-[9.5px] font-semibold uppercase tracking-wide',
        tone[severity] ?? tone.low,
      )}
    >
      {severity}
    </span>
  )
}

/** Unit, grain and dimensions — what makes two teams compute one number. */
function MetricContract({ row }: { row: any }) {
  const bits: Array<[string, string]> = []
  if (row.unit) bits.push(['unit', row.unit])
  if (row.grain) bits.push(['per', row.grain])
  if (row.numerator) bits.push(['numerator', row.numerator])
  if (row.denominator) bits.push(['denominator', row.denominator])
  if (!bits.length && !row.dimensions?.length) return null
  return (
    <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-[10.5px] text-ink-500">
      {bits.map(([k, v]) => (
        <span key={k}>
          <span className="text-ink-400">{k}</span>{' '}
          <span className="text-ink-700">{v}</span>
        </span>
      ))}
      {row.dimensions?.length > 0 && (
        <span>
          <span className="text-ink-400">sliceable by</span>{' '}
          <span className="text-ink-700">{row.dimensions.join(', ')}</span>
        </span>
      )}
    </div>
  )
}

/** What the obligation applies to, and what must hold. */
function RuleContract({ row }: { row: any }) {
  if (!row.applies_to && !row.condition && !row.effective_from) return null
  return (
    <div className="mt-1 flex flex-wrap items-baseline gap-x-3 gap-y-1 text-[10.5px] text-ink-500">
      {row.applies_to && (
        <span>
          <span className="text-ink-400">applies to</span>{' '}
          <span className="font-medium text-ink-700">{row.applies_to}</span>
        </span>
      )}
      {row.condition && (
        <span className="text-ink-600">
          <span className="text-ink-400">must hold:</span> {row.condition}
        </span>
      )}
      {row.effective_from && (
        <span>
          <span className="text-ink-400">from</span>{' '}
          <span className="font-mono text-ink-700">{row.effective_from}</span>
        </span>
      )}
    </div>
  )
}

/** Columns, or the quoted sentence. A proposal with neither never got here. */
function Evidence({
  row,
  lakeId,
  productId,
}: {
  row: any
  lakeId: string
  productId?: string
}) {
  // Which citation the reviewer has opened. One at a time: the point is
  // to read a sentence in context, and four expanded cards is the
  // document panel this exists to avoid opening.
  const [openPassage, setOpenPassage] = useState<string | null>(null)
  const cols: string[] = row.grounded_in ?? row.via ?? []

  // EVERY citation, not `document_evidence[0]`.
  //
  // A schema entity that documents also named carries several citations
  // (`merge_with_schema_entities` appends them), and corroborating hits beyond
  // the first are recorded in `also_cited_in`. Showing one told a reviewer the
  // claim rested on a single sentence when it rested on three — and
  // `established` is computed from exactly the evidence that was being hidden,
  // so the badge and the evidence disagreed.
  const docs: any[] =
    (Array.isArray(row.document_evidence) ? row.document_evidence : []).filter(
      (d: any) => d?.quote,
    ) || []
  if (!docs.length && row.quote) docs.push(row)
  const alsoCited: string[] = row.also_cited_in ?? []
  const occurrences: number | undefined = row.occurrences
  return (
    <div className="mt-1.5 space-y-1">
      {cols.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5">
          <Table2 size={11} className="shrink-0 text-ink-300" />
          {cols.slice(0, 4).map((c) => (
            <span key={c} className="font-mono text-[10.5px] text-ink-500">
              {c}
            </span>
          ))}
          {cols.length > 4 && (
            <span className="text-[10.5px] text-ink-400">+{cols.length - 4}</span>
          )}
        </div>
      )}
      {docs.map((d: any, i: number) => {
        const pid = d.passage_id ? String(d.passage_id) : null
        const isOpen = pid !== null && openPassage === pid
        return (
          <div key={`${pid ?? 'q'}-${i}`}>
            <div className="flex items-start gap-1.5">
              <Quote size={11} className="mt-0.5 shrink-0 text-ink-300" />
              <span className="text-[10.5px] italic leading-snug text-ink-500">
                “{d.quote}”
                {d.document && (
                  <span className="not-italic text-ink-400"> — {d.document}</span>
                )}
                {/* The stored quote is a SNIPPET. The passage behind it carries
                    the heading path that makes the snippet mean what it means,
                    the page a reader can check, and whether it came off a scan.
                    Opening it here is what keeps a reviewer in the queue. */}
                {pid && (
                  <button
                    type="button"
                    onClick={() => setOpenPassage(isOpen ? null : pid)}
                    className="ml-1.5 not-italic text-[10px] font-medium text-brand-600 hover:underline"
                  >
                    {isOpen ? 'hide source' : 'read in context'}
                  </button>
                )}
              </span>
            </div>
            {isOpen && pid && (
              <div className="mt-1.5 pl-4">
                <PassageEvidence lakeId={lakeId} passageId={pid} productId={productId} />
              </div>
            )}
          </div>
        )
      })}
      {(alsoCited.length > 0 || (occurrences ?? 0) > docs.length) && (
        <div className="flex items-center gap-1 pl-4 text-[10.5px] text-ink-400">
          <FileText size={10} />
          {/* The number `established` turns on. A claim corroborated across
              several passages is a stronger claim, and hiding the count made
              the badge unexplainable. */}
          cited in {Math.max(occurrences ?? 0, docs.length + alsoCited.length)} passage(s)
          {row.established && ' — corroborated'}
        </div>
      )}
      {cols.length === 0 && docs.length === 0 && row.evidence === 'domain' && (
        <span className="flex items-center gap-1 text-[10.5px] text-ink-400">
          <FileText size={10} /> asserted from the domain, not from the schema
        </span>
      )}
    </div>
  )
}


interface PassEvent {
  message: string
  passKey: string
  state: string
  proposed?: number
  verified?: number
}

/** What the build is doing, while it does it.
 *
 * `:synthesize` is ONE blocking POST. There is no event stream, so there is no
 * honest per-pass progress to render — and inventing a bar that creeps to 90%
 * is the kind of thing that makes a person trust nothing else on the screen.
 *
 * What IS true: the passes always run in this order, entities gates the three
 * that follow it, and the clock is real. So the list is shown as the plan it
 * is, with the schema pass marked as the one everything waits on, and the
 * elapsed time doing the reassurance a fake percentage would otherwise do.
 *
 * The counts arrive for real when the run lands — see the review panel.
 */
function BuildProgress({ elapsed, live }: { elapsed: number; live: PassEvent[] }) {
  /* NAMES, NOT SENTENCES. Each row carried a second line of explanation —
     "sanctioned verbs only", "proposed, never assumed", "the others wait on
     this" — restating the engine's design rules at somebody watching a
     progress list. A stage list answers "where is it up to"; the reasoning
     belongs in the docs, and the live narration under each row already says
     what THIS run is doing. `hint` is still supported for a stage that one day
     needs one; none does. */
  const PASSES = [
    { key: 'entities', label: 'Entities', hint: '' },
    // A GROUP, NAMED AS ONE. It was "Relationships, metrics and documents" —
    // the three rows that follow it, listed again on the line above them, so
    // step 2 read as a duplicate of steps 3 to 5. It exists to say those three
    // run together, so that is what it says.
    { key: 'concurrent', label: 'Parallel passes', hint: '' },
    { key: 'relationships', label: 'Relationships', hint: '' },
    { key: 'metrics', label: 'Metrics', hint: '' },
    { key: 'documents', label: 'Glossary and rules', hint: '' },
    { key: 'predicates', label: 'New verbs', hint: '' },
  ]
  const byKey = new Map(live.map((e) => [e.passKey, e]))
  const started = new Set(live.map((e) => e.passKey))
  const latest = live[live.length - 1]

  // A ROW CANNOT SPIN ONCE A LATER ONE HAS FINISHED.
  //
  // The concurrent group was announced `running` and, for a while, never given
  // a matching `done` — so its row span for the whole run while the three
  // passes beneath it showed green. The engine emits the closing event now, but
  // this makes a missing one cosmetic rather than a screen that says "stuck"
  // about work that finished: the order is fixed, so anything above a completed
  // pass is completed too.
  const lastDone = PASSES.reduce(
    (acc, p, i) => (byKey.get(p.key)?.state === 'done' ? i : acc),
    -1,
  )

  return (
    <div className="mt-4 overflow-hidden rounded-xl border border-ink-900/[0.08] bg-paper/70">
      <div className="flex items-baseline justify-between border-b border-ink-900/[0.06] px-4 py-2.5">
        <span className="text-[11px] font-semibold uppercase tracking-wider text-ink-500">
          Modelling the business
        </span>
        <span className="tabular-nums text-[11px] text-ink-400">
          {Math.floor(elapsed / 60)}:{String(elapsed % 60).padStart(2, '0')}
        </span>
      </div>

      <ol className="divide-y divide-ink-900/[0.05]">
        {PASSES.map((p) => {
          const ev = byKey.get(p.key)
          const done = ev?.state === 'done' || PASSES.indexOf(p) < lastDone
          const running = started.has(p.key) && !done
          const waiting = !started.has(p.key)
          return (
            <li key={p.key} className="flex items-start gap-3 px-4 py-2.5">
              <span
                className={cx(
                  'mt-[2px] flex h-4 w-4 shrink-0 items-center justify-center rounded-full border',
                  done && 'border-emerald-600/30 bg-emerald-50 text-emerald-700',
                  running && 'border-[#D04A02] bg-[#D04A02] text-white',
                  waiting && 'border-ink-900/12 bg-paper text-ink-300',
                )}
              >
                {done ? (
                  <Check size={10} strokeWidth={3} />
                ) : running ? (
                  <Loader2 size={10} className="animate-spin" />
                ) : (
                  <span className="h-1 w-1 rounded-full bg-current" />
                )}
              </span>
              <span className="min-w-0 flex-1">
                <span
                  className={cx(
                    'block text-[12px] leading-tight',
                    waiting ? 'text-ink-400' : 'text-ink-700',
                  )}
                >
                  {p.label}
                </span>
                {/* The engine's OWN sentence once it has spoken, the static
                  * hint before that. Never both — a line that says two things
                  * about one pass is a line nobody reads. */}
                <span className="block text-[10.5px] leading-tight text-ink-400">
                  {ev?.message ?? p.hint}
                </span>
              </span>
              {typeof ev?.proposed === 'number' && (
                <span className="shrink-0 tabular-nums text-[11px] font-medium text-ink-600">
                  {ev.proposed}
                  {typeof ev.verified === 'number' && (
                    <span className="text-ink-400"> / {ev.verified} kept</span>
                  )}
                </span>
              )}
            </li>
          )
        })}
      </ol>

      {/* Only while there is nothing else to show. Once the first pass reports,
          the rows themselves are the status — a standing sentence under them
          about what the run does NOT do was one more thing to read every time. */}
      {!latest && (
        <p className="border-t border-ink-900/[0.06] px-4 py-2.5 text-[10.5px] text-ink-500">
          Starting the run…
        </p>
      )}
    </div>
  )
}

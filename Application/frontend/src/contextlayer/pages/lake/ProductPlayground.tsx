import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  ArrowRight,
  ArrowUp,
  Ban,
  Binary,
  ChevronDown,
  Copy,
  Check,
  Database,
  EyeOff,
  KeyRound,
  Loader2,
  Lock,
  MessagesSquare,
  Plus,
  Pencil,
  Send,
  Sparkles,
  Trash2,
  Zap,
} from 'lucide-react'
import { api, useApi, type HelixError } from '../../lib/api'
import { ErrorNote, Loading, cx, stageApproved, stageLabel } from '../../components/ui'
import { RichText, ResultTable } from '../../components/chat/RichText'
import { getPreferredModel, setPreferredModel } from '../../lib/http'
import { useStreamedText } from '../../components/chat/useStreamedText'

/**
 * Ask the product what a named consumer would be told.
 *
 * **The screen this replaced could not ask anything.** The consumer selector
 * used to live in a Consumers panel on this tab; that panel was removed because
 * it duplicated Catalogue → Consumers, and nothing took over setting
 * `actingId`. The banner said "choose a consumer above" and there was no above.
 * The selector is now in the composer bar where the choice belongs — beside the
 * question it changes — and the first consumer is chosen on load so the page
 * works the moment it opens.
 *
 * **Why the layout is a chat and not a form.** Testing a Context Product is a
 * conversation: you ask, read, narrow, ask again, and later come back to see
 * what you concluded. A one-shot input over a result panel forced every one of
 * those into a page reload. Sessions on the left, transcript in the middle, a
 * composer pinned to the bottom — the arrangement is conventional because the
 * task is conventional, and a reviewer should not have to learn this screen.
 *
 * The parts that are *not* conventional are the ones this product has to say:
 * every answer carries the grant it was produced under, the concepts that were
 * in context and why, the SQL that ran, and the rows it returned. A general
 * chat surface has nowhere to put those. Here they sit under each answer,
 * folded away until asked for.
 */
export function ProductPlayground({
  productId,
  lakeId,
}: {
  productId: string
  /** Optional: the lake this product sits in, for the bound-model chip. */
  lakeId?: string
}) {
  const { data, error, loading, reload } = useApi<any>(() => api.consumersFor(productId), [productId])
  const consumers: any[] = data?.consumers ?? []

  const [actingId, setActingId] = useState<string | null>(null)
  /** Which version to read. `''` is Dev — the live Lake, which has no version
   *  row, so it cannot be represented by an id. */
  const [versionId, setVersionId] = useState<string>('')
  const [issuing, setIssuing] = useState(false)
  const [question, setQuestion] = useState('')
  const [askError, setAskError] = useState<HelixError | null>(null)

  /** Guards the auto-issue below. See the comment at the `consumers.length === 0`
   *  branch for why this is a ref rather than a piece of state. */
  const autoIssued = useRef(false)
  useEffect(() => {
    if (loading || error) return
    if ((data?.consumers ?? []).length > 0) return
    if (autoIssued.current) return
    autoIssued.current = true
    setIssuing(true)
    api
      .playgroundSandbox(productId)
      .then(() => reload())
      .catch((e) => setAskError(e as HelixError))
      .finally(() => setIssuing(false))
  }, [loading, error, data, productId, reload])
  const [busy, setBusy] = useState(false)
  /** The question just asked, shown in the transcript until the run comes back. */
  const [pending, setPending] = useState<string | null>(null)

  const [sessions, setSessions] = useState<any[]>([])
  const [sessionId, setSessionId] = useState<string | null>(null)
  const [runs, setRuns] = useState<any[]>([])
  const [renaming, setRenaming] = useState<string | null>(null)
  const [renameText, setRenameText] = useState('')
  /** The run id whose answer should be revealed rather than simply appear.
   *  Set only by `ask()`, so re-opening a session replays instantly. */
  const [streamId, setStreamId] = useState<string | null>(null)
  const tail = useRef<HTMLDivElement | null>(null)
  const box = useRef<HTMLTextAreaElement | null>(null)
  const shell = useRef<HTMLDivElement | null>(null)

  const acting = consumers.find((c) => c.consumer_id === actingId)

  // The published versions, so a reviewer can ask what UAT will actually serve
  // BEFORE promoting it. Only frozen versions appear: Dev is this product's
  // unfrozen draft and deliberately has no row, so it is the option with no id.
  const { data: vdata } = useApi<any>(() => api.productVersions(productId), [productId])
  const versions: any[] = vdata?.versions ?? []

  // EVERY VERSION OF THIS PRODUCT, not every credential-and-version pair.
  //
  // The list used to be built per consumer, and a grant pinned to v1 offered
  // only v1 -- so a product whose single share was pinned could not be asked
  // about v2 at all, however frozen and approved v2 was. The screen exists to
  // put a question to a version; which credential carries it is not the choice
  // being made here.
  //
  // Safe because the SERVER decides the same way: `playground_routes` resolves
  // `chosen = body.as_version_id or grant.product_version_id` -- an explicitly
  // requested version outranks the grant's pin -- and validates that the
  // version belongs to this product before pinning the read to it.
  //
  // A consumer is still required: a run is recorded against a grant. The first
  // one is used for every option, so the credential is constant across the list
  // and only the version varies.
  const readOptions: ReadOption[] = useMemo(() => {
    const c = consumers[0]
    if (!c) return []
    const rows = [{ id: '', version: null, stage: 'dev' }, ...versions]
    return rows.map((v: any) => ({
      key: `${c.consumer_id}:${v.id ?? ''}`,
      consumerId: c.consumer_id,
      consumerName: c.name,
      versionId: v.id ?? '',
      version: v.version ?? null,
      stage: v.stage ?? 'dev',
      serving: Boolean(v.serving),
      frozenAt: v.frozen_at ?? null,
      approvedAt: v.approved_at ?? null,
      masked: c.masked_fields ?? [],
      pinnedByGrant: false,
    }))
  },
    [consumers, versions],
  )
  const optionKey = `${actingId ?? ''}:${versionId}`

  // A grant pinned to a version makes `versionId=''` unreachable, so the
  // default selection has to follow the options rather than assume Dev exists.
  useEffect(() => {
    if (readOptions.length === 0) return
    if (readOptions.some((o) => o.key === optionKey)) return
    const first = readOptions[0]
    setActingId(first.consumerId)
    setVersionId(first.versionId)
  }, [readOptions, optionKey])

  const loadSessions = useCallback(async () => {
    const r: any = await api.playgroundSessions(productId).catch(() => null)
    setSessions(r?.sessions ?? [])
    return r?.sessions ?? []
  }, [productId])

  const loadRuns = useCallback(async (sid: string | null) => {
    if (!sid) return setRuns([])
    const r: any = await api.playgroundSessionRuns(sid).catch(() => null)
    setRuns(r?.runs ?? [])
  }, [])

  useEffect(() => {
    void loadSessions()
  }, [loadSessions])

  useEffect(() => {
    void loadRuns(sessionId)
  }, [sessionId, loadRuns])

  useEffect(() => {
    tail.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [runs.length, busy])

  // FIT THE TAB BY MEASURING IT, not by guessing at the chrome above. The
  // stylesheet used `calc(100vh - 15rem)`, and that number is only right for
  // one combination of breadcrumb, product header and tab strip -- every other
  // page depth left either a gap below the composer or a scrollbar. Reading the
  // element's own top offset is correct at any depth and at any zoom.
  useEffect(() => {
    const el = shell.current
    if (!el) return
    const fit = () => {
      const top = el.getBoundingClientRect().top
      el.style.height = `${Math.max(360, Math.round(window.innerHeight - top))}px`
    }
    fit()
    window.addEventListener('resize', fit)
    return () => window.removeEventListener('resize', fit)
  }, [])


  async function newSession() {
    const r: any = await api.playgroundNewSession(productId).catch(() => null)
    if (r?.id) {
      await loadSessions()
      setSessionId(r.id)
      setRuns([])
      box.current?.focus()
    }
  }

  async function removeSession(id: string) {
    await api.playgroundDeleteSession(id).catch(() => undefined)
    const left = await loadSessions()
    if (sessionId === id) setSessionId(left[0]?.id ?? null)
  }

  async function commitRename(id: string) {
    const title = renameText.trim()
    setRenaming(null)
    if (!title) return
    await api.playgroundRenameSession(id, { title }).catch(() => undefined)
    await loadSessions()
  }

  async function ask(text?: string) {
    const asked = (text ?? question).trim()
    if (!actingId || asked.length < 3 || busy) return
    /* CLEARED HERE, NOT AFTER THE AWAIT.
       `setQuestion('')` used to run once `askAsConsumer` resolved — thirteen
       seconds later on the run in the screenshot. For all of that time the
       question sat in the composer while the thinking line ran above it, so it
       read as though nothing had been sent. The text is already captured in
       `asked`, so there is nothing to lose by clearing now.
       `pending` holds it so the transcript can show the question the moment it
       is asked, instead of only once the server answers. */
    setPending(asked)
    setQuestion('')
    setBusy(true)
    setAskError(null)
    try {
      let sid = sessionId
      if (!sid) {
        const created: any = await api.playgroundNewSession(productId).catch(() => null)
        sid = created?.id ?? null
        if (sid) setSessionId(sid)
      }
      await api.askAsConsumer(productId, {
        question: asked,
        as_consumer_id: actingId,
        // ALWAYS SENT, null for Dev. Omitting it did not mean "the live Lake"
        // to the server: absent fell through to the grant's own pin, so
        // choosing Dev against a pinned share answered from that share's
        // version and the run's footer said so. The route now reads
        // `model_fields_set`, so an explicit null is a request for Dev and a
        // missing key still means "whatever the grant names".
        as_version_id: versionId || null,
        ...(sid ? { session_id: sid } : {}),
      })
      const before = runs.length
      const r: any = await api.playgroundSessionRuns(sid!).catch(() => null)
      const next = r?.runs ?? []
      setRuns(next)
      // Reveal only what just arrived. Comparing lengths rather than trusting
      // the last row means a transcript that failed to grow does not animate a
      // stale answer as though it were new.
      if (next.length > before) setStreamId(next[next.length - 1]?.id ?? null)
      // Only now: the real exchange is on screen, so the optimistic copy would
      // be a duplicate of the row directly above it.
      setPending(null)
      await loadSessions()
    } catch (e) {
      setAskError(e as HelixError)
      // The question is not lost on a failure — it goes back in the box so it
      // can be sent again without being retyped.
      setQuestion(asked)
      setPending(null)
    } finally {
      setBusy(false)
    }
  }

  // ── states that are not the chat ────────────────────────────────────────
  if (loading) {
    return (
      <div className="flex h-64 items-center justify-center text-[12.5px] text-ink-400">
        <Loader2 size={15} className="hx-round mr-2 animate-spin" /> Loading grants…
      </div>
    )
  }
  if (error) return <ErrorNote error={error} />

  async function issueSandbox() {
    setIssuing(true)
    try {
      await api.playgroundSandbox(productId)
      reload()
    } catch (e) {
      setAskError(e as HelixError)
    } finally {
      setIssuing(false)
    }
  }

  if (consumers.length === 0) {
    /* ISSUE IT, DO NOT ASK FOR IT.
     *
     * This was a full-page stop: a heading, a paragraph explaining that a run
     * is recorded against a grant and a grant belongs to a consumer, and a
     * button to make one. Every reader pressed the button — there is no second
     * choice on the screen — so the page was a modal asking permission to do
     * the only thing it can do, in front of somebody who came here to ask a
     * question.
     *
     * `autoIssued` is a ref, not state: it must not reset on the re-render that
     * `reload()` causes, or a deployment where the sandbox cannot be created
     * would issue one on every render for ever.
     *
     * A FAILURE STILL SURFACES. If the sandbox cannot be issued the error is
     * shown with a retry, because silently spinning is the one outcome worse
     * than the dialog this replaces.
     */
    if (askError) {
      return (
        <div className="space-y-3">
          <ErrorNote error={askError} />
          <button
            className="btn btn-brand"
            disabled={issuing}
            onClick={() => void issueSandbox()}
          >
            {issuing ? <Loader2 size={14} className="hx-round animate-spin" /> : <KeyRound size={14} />}
            Try again
          </button>
        </div>
      )
    }
    return <Loading rows={4} />
  }

  const chat = (
    <div ref={shell} className="hx-chat">
      {/* ── sessions ─────────────────────────────────────────────────── */}
      <aside className="hx-chat-rail">
        {/* THE SAME SHAPE AS AGENT FABRIC'S PLAYGROUND RAIL. One product, two
            chat surfaces, and they read as different applications: a bare
            full-width button here, a labelled Sessions box with a count there.
            Matching the structure -- title, COUNT row, bordered Sessions header
            with New on its right -- costs nothing and stops the two feeling
            like different products. */}
        <div className="hx-chat-railhead flex flex-col gap-2">
          <div className="flex items-center justify-between px-1">
            <span className="text-[11px] font-semibold uppercase tracking-wide text-ink-500">
              Conversations
            </span>
            <span className="text-[11px] text-ink-500">{sessions.length}</span>
          </div>

          <div className="flex items-center justify-between rounded-md border border-ink-900/[0.10] bg-paper px-2.5 py-2">
            <div className="flex items-center gap-2 text-ink-500">
              <MessagesSquare size={15} />
              <span className="text-[11px] font-semibold uppercase tracking-wide">
                Sessions
              </span>
            </div>
            <button
              className="btn btn-light !h-8 !gap-1.5 !rounded-md !px-2.5 !text-[12px]"
              onClick={newSession}
              title="New chat"
            >
              <Plus size={13} /> New
            </button>
          </div>
        </div>

        <div className="hx-chat-sessions">
          {sessions.length === 0 && (
            <p className="hx-chat-railnote">
              Your conversations appear here. The first question names one.
            </p>
          )}
          {sessions.map((sn) => (
            <div
              key={sn.id}
              className={cx('hx-chat-session', sn.id === sessionId && 'is-on')}
            >
              {renaming === sn.id ? (
                <input
                  autoFocus
                  value={renameText}
                  onChange={(e) => setRenameText(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') void commitRename(sn.id)
                    if (e.key === 'Escape') setRenaming(null)
                  }}
                  onBlur={() => void commitRename(sn.id)}
                  className="field-input w-full !py-0.5 text-[12px]"
                />
              ) : (
                <>
                  <button className="hx-chat-sessionbtn" onClick={() => setSessionId(sn.id)} title={sn.title}>
                    <span className="hx-chat-sessiont">{sn.title}</span>
                    <span className="hx-chat-sessionm">
                      {sn.runs} question{sn.runs === 1 ? '' : 's'}
                    </span>
                  </button>
                  <span className="hx-chat-sessionacts">
                    <button
                      title="Rename"
                      onClick={() => {
                        setRenameText(sn.title)
                        setRenaming(sn.id)
                      }}
                    >
                      <Pencil size={11} />
                    </button>
                    <button
                      title="Delete this conversation and everything asked in it"
                      onClick={() => void removeSession(sn.id)}
                    >
                      <Trash2 size={11} />
                    </button>
                  </span>
                </>
              )}
            </div>
          ))}
        </div>
      </aside>

      {/* ── conversation ─────────────────────────────────────────────── */}
      <section className="hx-chat-main">
        {/* NO HEADER AT ALL. It held a title, a sentence and a Full screen
            button; the first two repeated what the page and the composer pill
            already say, and the third is unnecessary now the playground fills
            the tab by measurement. An empty 2.875rem bar is worse than none. */}

        <div className="hx-chat-scroll">
          <div className="hx-chat-col">
            {runs.length === 0 && !busy ? (
              <Opening
                product={acting?.name}
                onPick={(q) => {
                  setQuestion(q)
                  void ask(q)
                }}
              />
            ) : (
              runs.map((r) => (
                <Exchange key={r.id} run={r} stream={r.id === streamId} />
              ))
            )}

            {/* The same markup the real exchange uses, so the question does not
                change shape when the server answers and the optimistic copy is
                swapped for the recorded one. */}
            {pending && (
              <div className="hx-msg is-me">
                <div className="hx-msg-bubble">{pending}</div>
              </div>
            )}

            {busy && (
              <div className="hx-msg is-ai">
                <span className="hx-msg-avatar" aria-hidden="true">
                  <Sparkles size={13} />
                </span>
                <div className="hx-msg-body">
                  <span className="hx-thinking">
                    <i /><i /><i />
                    {/* GENERIC, BECAUSE THE STAGES ARE NOT KNOWN HERE. It read
                        "Retrieving governed context, planning SQL,
                        synthesising…" on every question — including ones that
                        touch no table and produce no SQL at all, like the rule
                        lookup in the screenshot. A fixed line that names a step
                        the run may never take is worse than one that does not
                        name steps. */}
                    <em>Thinking…</em>
                  </span>
                </div>
              </div>
            )}
            <div ref={tail} />
          </div>
        </div>

        {/* ── composer ───────────────────────────────────────────────── */}
        <div className="hx-chat-foot">
          <div className="hx-chat-col">
            {askError && (
              <div className="mb-2">
                <ErrorNote error={askError} />
              </div>
            )}

            <div className="hx-composer">
              <textarea
                ref={box}
                rows={1}
                value={question}
                onChange={(e) => {
                  setQuestion(e.target.value)
                  const el = e.currentTarget
                  el.style.height = 'auto'
                  el.style.height = Math.min(el.scrollHeight, 168) + 'px'
                }}
                onKeyDown={(e) => {
                  // Enter sends, Shift+Enter breaks the line. The reverse is
                  // what a comment box does; this is a chat.
                  if (e.key === 'Enter' && !e.shiftKey) {
                    e.preventDefault()
                    void ask()
                  }
                }}
                placeholder={`Ask what ${acting?.name ?? 'this consumer'} would ask…`}
                className="hx-composer-in"
              />
              {/* THE BAR. Two controls and a send button — the identity the
                  run is recorded against, and the model that will reason.
                  Both were already required to ask; they were just spread
                  across a label, a paragraph and a separate picker. */}
              <div className="hx-composer-bar">
                {/* ONE control, not two. Who is asking and which version
                    answers are a single decision — "Sandbox, reading UAT
                    0.1.0" is one identity to test, and splitting it across two
                    selects made you assemble it yourself and left the invalid
                    halves selectable.

                    MERGE NOTE: main-platform restyled the grant `<select>`
                    into `.hx-pill` here. That control is gone rather than
                    restyled — this replaces it — but the pill class stays in
                    the stylesheet because `BoundModels` below still uses it. */}
                <ReadAs
                  options={readOptions}
                  value={optionKey}
                  onChange={(o) => {
                    setActingId(o.consumerId)
                    setVersionId(o.versionId)
                  }}
                />

                <BoundModels lakeId={lakeId} productId={productId} />

                {acting?.masked_fields?.length > 0 && (
                  <span className="hx-maskchip" title="This consumer cannot read these fields">
                    <EyeOff size={11} /> {acting.masked_fields.join(', ')} masked
                  </span>
                )}

                <button
                  className="hx-composer-send hx-round"
                  onClick={() => void ask()}
                  disabled={!actingId || question.trim().length < 3 || busy}
                  title="Send (Enter)"
                >
                  {busy ? <Loader2 size={14} className="hx-round animate-spin" /> : <ArrowUp size={15} />}
                </button>
              </div>
            </div>

          </div>
        </div>
      </section>
    </div>
  )

  return chat
}

// ---------------------------------------------------------------------------
/** One readable identity: a consumer, and the version it reads. */
interface ReadOption {
  key: string
  consumerId: string
  consumerName: string
  /** `''` is Dev — the live Lake, which has no version row to point at. */
  versionId: string
  version: string | null
  stage: string
  serving: boolean
  frozenAt: string | null
  approvedAt: string | null
  masked: string[]
  pinnedByGrant: boolean
}

/** Stage → a modifier the stylesheet colours from tokens.
 *
 *  Named rather than coloured here on purpose: a hex or a Tailwind palette
 *  class in a component is how the design system forks, and it would also skip
 *  the dark-mode block that redefines every one of these tokens. `test` and
 *  `uat` are both pre-production and share a band; only `prod` is separate. */
const STAGE_TINT: Record<string, string> = {
  dev: 'is-dev',
  test: 'is-pre',
  uat: 'is-pre',
  prod: 'is-prod',
}

// `stageLabel` and `stageApproved` are shared — see components/ui. Three
// screens needed this mapping and two of them had it wrong.
/**
 * Who is asking, and which version answers — one control.
 *
 * These were two selects. They are one decision: "Sandbox reading UAT 0.1.0"
 * is the identity being tested, and a reviewer who picks a consumer and then
 * separately picks a version has to hold the pairing in their head and can
 * choose halves that do not go together. A grant pinned to a version offers
 * exactly that version here, so the invalid combination is not on the screen
 * rather than being validated after the fact.
 *
 * A native `<select>` cannot carry a stage badge, a serving marker and a
 * frozen date per row, and those are the three things that tell a tester which
 * line to pick. Hence a listbox — with the keyboard behaviour a `<select>`
 * would have given for free, because losing that is not an acceptable price
 * for the badges.
 */
function ReadAs({
  options,
  value,
  onChange,
}: {
  options: ReadOption[]
  value: string
  onChange: (o: ReadOption) => void
}) {
  const [open, setOpen] = useState(false)
  const [cursor, setCursor] = useState(0)
  const wrap = useRef<HTMLDivElement | null>(null)
  const current = options.find((o) => o.key === value) ?? options[0]

  // ONE ROW PER VERSION OF THIS PRODUCT, grouped by environment.
  //
  // The list is built as (credential × version), because a run is made through
  // a grant. Several credentials can reach the same frozen version -- an
  // unpinned sandbox reaches every one, and each shared credential reaches the
  // one it is pinned to -- so the raw list showed `UAT · v1` three times for a
  // product that has exactly ONE UAT version. That reads as three versions.
  //
  // Collapsed to the version, which is what is actually being chosen. The
  // credential still decides masking and row filters, so the representative is
  // picked deterministically -- a grant PINNED to this version first, since
  // that is a real consumer's view of it, and the sandbox only when nothing
  // else reaches it. Which credential answered stays visible in the bar, where
  // its masked fields are already listed.
  const STAGE_ORDER = ['dev', 'uat', 'prod']
  const byVersion = options.reduce<Map<string, ReadOption>>((acc, o) => {
    const seen = acc.get(o.versionId)
    if (!seen || (o.pinnedByGrant && !seen.pinnedByGrant)) acc.set(o.versionId, o)
    return acc
  }, new Map())
  const unique = Array.from(byVersion.values())

  useEffect(() => {
    if (!open) return
    setCursor(Math.max(0, unique.findIndex((o) => o.key === value)))
    // Pointer-down, not click: a click listener fires after the button's own
    // handler has already toggled the panel back open.
    const away = (e: PointerEvent) => {
      if (!wrap.current?.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('pointerdown', away)
    return () => document.removeEventListener('pointerdown', away)
  }, [open, options, value])

  if (!current) return null

  const groups = STAGE_ORDER
    .map((st) => [
      st.toUpperCase(),
      unique.filter((o) => (o.stage || 'dev').toLowerCase() === st),
    ] as [string, ReadOption[]])
    .filter(([, rows]) => rows.length > 0)

  const label = (o: ReadOption) =>
    o.version ? `${stageLabel(o.stage)} · ${o.version}` : 'Dev · live'

  function commit(o: ReadOption) {
    onChange(o)
    setOpen(false)
  }

  return (
    <div className="relative" ref={wrap}>
      <button
        type="button"
        className="hx-readas"
        aria-haspopup="listbox"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        onKeyDown={(e) => {
          if (e.key === 'ArrowDown' || e.key === 'Enter') {
            e.preventDefault()
            setOpen(true)
          }
        }}
        title="Who is asking, and which version answers"
      >
        <span className="hx-readas-who">{current.consumerName}</span>
        <span className={cx('hx-readas-tag', STAGE_TINT[current.stage] ?? STAGE_TINT.dev)}>
          {label(current)}
        </span>
        <ChevronDown size={12} className={cx('hx-readas-chev', open && 'is-open')} />
      </button>

      {open && (
        <div
          className="hx-readas-pop"
          role="listbox"
          tabIndex={-1}
          // The panel takes focus so the arrow keys work without the caller
          // having to guess where focus went.
          ref={(el) => el?.focus()}
          onKeyDown={(e) => {
            if (e.key === 'Escape') return setOpen(false)
            if (e.key === 'ArrowDown') {
              e.preventDefault()
              // `unique`, not `options`: the list is collapsed to one row per
              // version, so walking the raw pairs would step onto entries that
              // render nothing and leave no row highlighted.
              setCursor((c) => Math.min(unique.length - 1, c + 1))
            }
            if (e.key === 'ArrowUp') {
              e.preventDefault()
              setCursor((c) => Math.max(0, c - 1))
            }
            if (e.key === 'Enter') {
              e.preventDefault()
              commit(unique[cursor])
            }
          }}
        >
          {groups.map(([name, rows]) => (
            <div key={name} className="hx-readas-group">
              <div className="hx-readas-grouph">{name}</div>
              {rows.map((o) => {
                const i = unique.indexOf(o)
                return (
                  <button
                    key={o.key}
                    type="button"
                    role="option"
                    aria-selected={o.key === value}
                    className={cx(
                      'hx-readas-row',
                      o.key === value && 'is-on',
                      i === cursor && 'is-cursor',
                    )}
                    onPointerEnter={() => setCursor(i)}
                    onClick={() => commit(o)}
                  >
                    <span className={cx('hx-readas-tag', STAGE_TINT[o.stage] ?? STAGE_TINT.dev)}>
                      {label(o)}
                    </span>
                    <span className="hx-readas-note">
                      {o.versionId ? (
                        <>
                          <Lock size={10} />
                          {/* The badge says which ENVIRONMENT; this says
                              whether anyone approved it. Both frozen versions
                              read UAT, and only one of them has cleared the
                              gate — collapsing that into the badge would let a
                              candidate pass for the approved build. */}
                          {stageApproved(o.stage, o.approvedAt)
                            ? `frozen ${o.frozenAt ? new Date(o.frozenAt).toLocaleDateString() : ''}`
                            : 'candidate · not yet approved'}
                        </>
                      ) : (
                        // NOT "the Lake you are editing". What gets published
                        // is the PRODUCT — a version row carries `product_id`
                        // and freezes that product's concepts — so naming the
                        // lake here told somebody they were about to publish
                        // the wrong thing.
                        "this product's current draft"
                      )}
                    </span>
                    {o.serving && <span className="hx-readas-serving">serving</span>}
                    {o.pinnedByGrant && (
                      <span className="hx-readas-serving" title="This grant is pinned to one version">
                        pinned
                      </span>
                    )}
                    {o.key === value && <Check size={12} className="hx-readas-tick" />}
                  </button>
                )
              })}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

// ---------------------------------------------------------------------------
/**
 * The empty state.
 *
 * A blank transcript with a blinking box is the least helpful moment in any
 * chat product — the user has to invent the shape of a good question before
 * they know what the thing can do. Four openers, phrased as the questions this
 * screen exists to answer, remove that.
 */
function Opening({ product, onPick }: { product?: string; onPick: (q: string) => void }) {
  /* ONE LINE, CENTRED ON THE COLUMN.
   *
   * The heading, a paragraph explaining whose grant is being used, and four
   * suggested prompts were here. All three were true and none of them was
   * being read: a person arriving at a chat surface types, and the prompts in
   * particular were a menu of questions about the product rather than the
   * questions anybody actually had. The identity is still stated — it is in
   * the bar, on the control that sets it, where it is a fact about the next
   * message rather than a paragraph above an empty screen.
   */
  return (
    <div className="hx-open">
      <h2 className="hx-open-h">
        How can <span className="hx-open-i">I</span> help you?
      </h2>
    </div>
  )
}


// ---------------------------------------------------------------------------
/**
 * The models this product is BOUND to, in the bar.
 *
 * Reads the same `scopeModels` the Model Fabric panel writes, so what appears
 * here is what was saved on Compose — not the whole catalogue. A picker
 * offering forty registrations on a screen whose product reasons with one is a
 * picker that invites somebody to test with a model the product does not use,
 * and then report the result as the product's behaviour.
 *
 * **The embedding is shown and is not selectable.** It resolves from its own
 * slot and ignores a per-call preference — an index written by one embedding
 * model cannot be searched by another, so offering a choice here would be
 * offering one that silently does nothing. It is displayed because "which
 * vectors am I searching" is a fair question to ask of an answer.
 *
 * Choosing a reasoning model sets `X-Helix-Model`, which `lib/http` already
 * sends on every request — so this control is a real per-call override rather
 * than a label.
 */
function BoundModels({ lakeId, productId }: { lakeId?: string; productId: string }) {
  const { data } = useApi<any>(
    () => (lakeId ? api.scopeModels(lakeId, productId) : Promise.resolve(null)),
    [lakeId, productId],
  )
  const [pref, setPref] = useState<string>(getPreferredModel() ?? '')

  const slots: any[] = data?.slots ?? []
  const catalogue: any[] = data?.catalogue ?? []
  const chatBound = slots.find((s) => s.bindable && !s.embedding && s.bound)?.bound?.model
  const embedBound = slots.find((s) => s.embedding && s.bound)?.bound?.model
  const chatModels = catalogue.filter((m) => !m.embedding && m.status === 'active')

  // Nothing bound yet: say so rather than render an empty select. Compose is
  // where it is fixed, and the tooltip says that.
  if (!chatBound && chatModels.length === 0) {
    return (
      <span className="hx-pill hx-pill-quiet" title="Bind a reasoning model in Compose → Model Fabric.">
        <Sparkles size={12} /> No model bound
      </span>
    )
  }

  const current = pref || chatBound?.key || ''
  return (
    <>
    {/* THE EMBEDDING, STATED. It was in this control's tooltip and a tooltip
        is not an answer to "which vectors am I searching" — the question came
        back the first time somebody read the bar. Shown as a chip rather than
        a second select because it is genuinely not choosable here: the index
        was written by this model, and a different one cannot read it. */}
    {embedBound && (
      <span
        className="hx-pill hx-pill-quiet"
        title="The index this product searches was written by this embedding model. It resolves from its own slot and is not a per-run choice — an index written by one model cannot be searched by another."
      >
        <Binary size={12} />
        {embedBound.model_name}
      </span>
    )}
    <label
      className="hx-pill"
      title="Reasoning model for this run. Overrides the bound model for this question only."
    >
      <Sparkles size={12} />
      <select
        value={current}
        onChange={(e) => {
          const v = e.target.value
          setPref(v)
          // Empty means "use whatever the scope resolves", which is what the
          // header's absence already means — so it is cleared, not sent blank.
          setPreferredModel(v || null)
        }}
      >
        {/* LABELLED BY REGISTRATION, not by model name. Several registrations
            point at the same underlying model — three of this catalogue's
            entries are `gpt-5.4-mini` under different keys and different
            credentials — so a list built from `model_name` showed the same
            word three times and gave no way to tell which one would be used. */}
        {chatBound && (
          <option value={chatBound.key}>
            {chatBound.name ?? chatBound.model_name} · bound
          </option>
        )}
        {chatModels
          .filter((m) => m.key !== chatBound?.key)
          .map((m) => (
            <option key={m.key} value={m.key}>
              {m.name ? `${m.name} · ${m.model_name}` : m.model_name}
            </option>
          ))}
      </select>
      <ChevronDown size={12} />
    </label>
    </>
  )
}

// ---------------------------------------------------------------------------
/**
 * A citation path, read as a person would say it.
 *
 * The evidence list rendered `c.title ?? c.path`, and the API is not sending a
 * title — so every row was the raw key: `rules/basic_pay_within_salary_band`,
 * twenty-seven of them, in a column. That is the identifier the graph uses, and
 * it is the wrong thing to show somebody deciding whether to trust an answer.
 *
 * The path already carries both halves of what a reader needs: the FOLDER says
 * what kind of thing it is, the SLUG says which one. So it is split rather than
 * printed.
 *
 * A real `title` still wins when one arrives — this is a fallback for the shape
 * the server actually returns today, not a replacement for it.
 */
const CITE_KINDS: Record<string, string> = {
  rules: 'Rules',
  rule: 'Rules',
  glossary: 'Glossary',
  terms: 'Glossary',
  metrics: 'Metrics',
  entities: 'Entities',
  documents: 'Documents',
  tables: 'Tables',
  passages: 'Documents',
}

function readCite(c: any): { kind: string; label: string } {
  const path = String(c?.path ?? '')
  const slash = path.indexOf('/')
  const folder = slash > 0 ? path.slice(0, slash) : ''
  const rest = slash > 0 ? path.slice(slash + 1) : path
  const kind = CITE_KINDS[folder.toLowerCase()] ?? (folder ? folder : 'Other')

  // A title that is just the path again is not a title.
  const given = typeof c?.title === 'string' ? c.title.trim() : ''
  if (given && given !== path) return { kind, label: given }

  const words = rest.replace(/\.[a-z0-9]+$/i, '').replace(/[_-]+/g, ' ').trim()
  const label = words ? words.charAt(0).toUpperCase() + words.slice(1) : path
  return { kind, label }
}

/** One question and the answer it produced. */
function Exchange({ run, stream }: { run: any; stream: boolean }) {
  // **Two shapes reach this component and they disagree on two field names.** A
  // LIVE ask returns `answer` and `concepts`; a run replayed from the session
  // transcript returns `answer_md` and `citations`, because that is what the
  // columns are called. Reading only the live names rendered a stored run with
  // no answer at all.
  const answer: string = run.answer ?? run.answer_md ?? ''
  const evidence: any[] = run.concepts ?? run.citations ?? []
  const outcome = run.outcome as 'answered' | 'refused' | 'errored'
  const shown = useStreamedText(answer, stream)
  const live = run.live_data
  const [openEv, setOpenEv] = useState(false)
  const [copied, setCopied] = useState(false)

  // A citation may be a full object (live) or a bare path string (replayed).
  const cites = useMemo(
    () => evidence.map((c: any) => (typeof c === 'string' ? { path: c, title: c } : c)),
    [evidence],
  )

  /* GROUPED BY WHAT THEY ARE. Twenty-seven rows in one flat column is a list
     nobody reads to the end; the same twenty-seven under "Rules · 18",
     "Glossary · 6", "Documents · 2" is a shape somebody can judge at a glance —
     and judging the shape is the actual question ("did it answer from policy or
     from a table?"). Insertion order is kept within each group so the model's
     own ranking survives. */
  const grouped = useMemo(() => {
    const m = new Map<string, Array<{ c: any; label: string; n: number }>>()
    cites.forEach((c: any, i: number) => {
      const { kind, label } = readCite(c)
      const arr = m.get(kind) ?? []
      arr.push({ c, label, n: i + 1 })
      m.set(kind, arr)
    })
    return [...m.entries()].sort((a, b) => b[1].length - a[1].length)
  }, [cites])

  return (
    <div className="hx-ex" data-testid="exchange">
      <div className="hx-msg is-me">
        <div className="hx-msg-bubble">{run.question}</div>
      </div>

      <div className="hx-msg is-ai">
        <span className="hx-msg-avatar" aria-hidden="true">
          <Sparkles size={13} />
        </span>
        <div className="hx-msg-body" data-testid="answer">
          {outcome === 'refused' && (
            <div className="hx-verdict is-warn">
              <Ban size={14} />
              <span>
                <b>Refused — no governed context matched.</b>{' '}
                {run.refusal_reason ||
                  'Nothing was fabricated. This is recorded as a coverage gap rather than an answer.'}
              </span>
            </div>
          )}
          {outcome === 'errored' && (
            <div className="hx-verdict is-err">
              <Zap size={14} />
              <span>
                <b>The retrieval could not run{run.error_class ? ` · ${run.error_class}` : ''}.</b>{' '}
                Counted as an error, not a refusal — a refusal is a coverage gap worth fixing, an
                error is an outage, and merging them would make the refusal rate useless.
              </span>
            </div>
          )}

          {shown && <RichText>{shown}</RichText>}

          {/* The SQL that ran, and the rows it returned. Both were computed by
              the gateway and thrown away by the response shape — a tester
              checking what a consumer receives needs to see the rows, because
              seeing them IS the check. */}
          {live?.sql && <RichText>{'```sql\n' + live.sql + '\n```'}</RichText>}

          {live?.executed && Array.isArray(live.rows) && live.rows.length > 0 && (
            <ResultTable columns={live.columns ?? []} rows={live.rows} caption="Live rows, masked for this grant" />
          )}

          {live?.requested && !live.executed && (
            <div className="hx-verdict is-warn">
              <Database size={14} />
              <span>
                <b>Live data was wanted but not read.</b>{' '}
                {live.planner_reason || 'The query was refused or the source was unreachable.'} The
                answer above is from documents alone — no number in it was measured.
              </span>
            </div>
          )}

          {run.warnings?.length > 0 && (
            <ul className="hx-warns">
              {run.warnings.map((w: string, i: number) => (
                <li key={i}>{w}</li>
              ))}
            </ul>
          )}

          {/* The receipt. Folded, because it is what you check when you doubt
              the answer, not what you read every time. */}
          <div className="hx-msg-foot">
            {cites.length > 0 && (
              <button className="hx-foot-btn" onClick={() => setOpenEv((v) => !v)}>
                <ChevronDown size={12} className={cx('hx-foot-chev', openEv && 'is-open')} />
                {/* The BREAKDOWN, not just a total. "27 sources" says how much
                    was read; "18 rules · 6 glossary · 2 documents" says what
                    kind of thing the answer stands on, which is the part a
                    business reader is actually weighing. */}
                {grouped.map(([kind, rows], i) => (
                  <span key={kind}>
                    {i > 0 && ' · '}
                    {rows.length} {kind.toLowerCase()}
                  </span>
                ))}
              </button>
            )}
            <button
              className="hx-foot-btn"
              onClick={() => {
                navigator.clipboard
                  ?.writeText(answer)
                  .then(() => {
                    setCopied(true)
                    window.setTimeout(() => setCopied(false), 1400)
                  })
                  .catch(() => undefined)
              }}
            >
              {copied ? <Check size={12} /> : <Copy size={12} />}
              {copied ? 'Copied' : 'Copy'}
            </button>
            <span className="hx-foot-meta">
              {/* Which version answered. A transcript that mixes a Dev answer
                  and a UAT answer without saying so invites a conclusion about
                  the wrong one — and checking that they DIFFER is the whole
                  reason the selector exists. */}
              <span title="The version this answer was read from">
                {run.reading?.version
                  ? `${run.reading.version} · ${stageLabel(String(run.reading.stage))}`
                  : 'Dev · live'}
              </span>
              {run.latency_ms != null && <span>{run.latency_ms} ms</span>}
              {run.ledger_id && <span>ledger {String(run.ledger_id).slice(0, 8)}</span>}
            </span>
          </div>

          {openEv && (
            <ul className="hx-cites">
              {grouped.flatMap(([kind, rows]) => [
                <li key={`h-${kind}`} className="hx-cite-head">
                  {kind} <span>{rows.length}</span>
                </li>,
                ...rows.map(({ c, label, n }) => (
                <li key={c.path ?? n} className={cx(c.pinned && 'is-pin')}>
                  <span className="hx-cite-n">{n}</span>
                  <span className="hx-cite-b">
                    {/* The readable name; the raw key stays on `title` so the
                        exact path is still one hover away for anyone auditing. */}
                    <span className="hx-cite-t" title={c.path}>{label}</span>
                    {c.inclusion_reason && <span className="hx-cite-r">{c.inclusion_reason}</span>}
                  </span>
                  {c.pinned && (
                    <span
                      className="hx-cite-tag"
                      title="Arrived by attachment, not by score. The trimmer has no code path that reaches it."
                    >
                      governing
                    </span>
                  )}
                  {c.redacted && (
                    <span
                      className="hx-cite-tag is-warn"
                      title="A masked rule becomes a stub: the model must know a governing rule exists even when it cannot read it."
                    >
                      redacted
                    </span>
                  )}
                </li>
                )),
              ])}
            </ul>
          )}
        </div>
      </div>
    </div>
  )
}

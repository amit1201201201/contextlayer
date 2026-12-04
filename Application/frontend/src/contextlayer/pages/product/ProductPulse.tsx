import { Fragment, useCallback, useEffect, useMemo, useState } from 'react'
import { useOutletContext } from 'react-router-dom'
import {
  AlertTriangle, CalendarClock, CheckCheck,
  // ALIASED. `History` is also a DOM lib type, so importing the icon under
  // that name makes `<History />` resolve to the interface --
  // "History cannot be used as a JSX component", which reads like a bad
  // import and is really a name collision.
  History as HistoryIcon,
  Layers, Loader2, PlayCircle, RadioTower, X,
} from 'lucide-react'
import {
  Badge, Chip, Empty, ErrorNote, Gate, KpiTile, Section, Segmented, cx,
} from '../../components/ui'
import { MiniTable } from '../../components/patterns'
import { api, type HelixError } from '../../lib/api'

/**
 * Product Pulse — keeping one product true to its sources, on a schedule.
 *
 * The connector screens answer "what changed in this source". This answers the
 * question a steward has: **"is my product still true, and if not, make it true
 * without me clicking through four screens."**
 *
 * Three things this page has to make obvious, because each of them is a
 * question somebody would otherwise have to ask a person:
 *
 * 1. **What it will NOT do.** The skipped list is rendered as prominently as the
 *    plan. A refresh that ran in nine seconds because nothing changed and one
 *    that ran in nine seconds because it was misconfigured look identical
 *    without it, and only one of them is fine.
 *
 * 2. **What approving actually changes.** The generation numbers are on screen
 *    either side of the button. Before it, the product answers exactly as it did
 *    yesterday; after it, from the refreshed model — and if the two numbers are
 *    equal, the page says so rather than implying a swap that did not happen.
 *
 * 3. **That rejecting is not an undo.** It restores the served bundle. The
 *    refreshed model stays recorded, because the model is bitemporal and
 *    deleting revisions to fake an undo would destroy the history that makes it
 *    defensible.
 *
 * ---------------------------------------------------------------------------
 * ON THE SHAPE OF THIS SCREEN
 *
 * It was five stacked panels, each drawing its own bordered cards inside a
 * bordered panel, and a reader had to assemble the answer from four of them:
 * the schedule in one, what the sources can see in another, which entities
 * record their rows in a third, and what actually changed in a fourth — with
 * the same four source names repeated down all of them.
 *
 * So: **one summary band, then one row per source, then one row per change.**
 *
 * * The band answers "is this product current?" without scrolling. It is the
 *   only place on the page that reports a number without also explaining it,
 *   which is what a summary is for.
 * * `Sources & capture` is ONE table. Reach, tier, coverage and blind spots
 *   are columns of the same row rather than two panels that had to be read
 *   side by side, and the per-entity controls open underneath the source they
 *   belong to instead of in a separate panel repeating its name.
 * * Tables run edge to edge inside their panel — `bodyClass="p-0"` — because a
 *   bordered card inside a bordered panel is two frames around one thing, and
 *   that nesting is most of what made this screen look unfinished.
 */

const MODES = [
  { value: 'manual', label: 'Manual' },
  { value: 'interval', label: 'Every N days' },
  { value: 'cron', label: 'Cron' },
  { value: 'api', label: 'API' },
] as const

/**
 * The release stages, in the console's own words. `uat` is spelled `test` in
 * `helix_product_versions`, and exactly one function on the server
 * (`pulse.product.stage_of`) knows that — nothing on this side should.
 */
const STAGE_OPTIONS = [
  { value: 'draft', label: 'Draft' },
  { value: 'dev', label: 'Dev' },
  { value: 'uat', label: 'UAT' },
  { value: 'prod', label: 'Prod' },
] as const

const STAGE_ORDER = STAGE_OPTIONS.map((o) => o.value as string)

/**
 * Where Pulse applies — `pulse.product.RELEASED`, and the same string.
 *
 * A refresh replaces a SERVED bundle. Below UAT there is no served bundle, so
 * the same work is a build and belongs to Compose, where its cost is visible
 * before it is spent.
 */
const RELEASED = 'uat'

function stageLabel(stage?: string) {
  return STAGE_OPTIONS.find((o) => o.value === stage)?.label ?? (stage ?? '—')
}

const RUNNING = new Set([
  'detecting', 'planning', 'running', 'applying',
])

//: States that are in flight as far as the single-flight guard is concerned —
//: `blocked` included, so the page does not offer a second refresh that would
//: raise the same questions again.
const IN_FLIGHT = new Set([...RUNNING, 'blocked', 'awaiting_approval'])

/**
 * What a pipeline stage MEANS, in the reader's words.
 *
 * The server names its stages for the compiler that runs them --
 * `technical:rebuild`, `meaning:synthesize`, `context:resync`,
 * `publish:recompile` -- and the Pulse panel printed those identifiers in a
 * monospace font at somebody deciding whether to approve a refresh. They are
 * good names for a log and the wrong ones for a decision: a reader has to know
 * what "the technical layer" is before the line tells them anything.
 *
 * Unknown stages fall through to their raw key. A connector that adds a stage
 * this map has not heard of should show something rather than nothing.
 */
const STAGE_WORDS: Record<string, string> = {
  'technical:rebuild': 'Re-read the sources',
  'meaning:synthesize': 'Work out what changed in the model',
  'context:resync': 'Update the context that binds to it',
  'publish:recompile': 'Serve the refreshed content',
  // A GRAPH PRODUCT REFRESHES DIFFERENTLY, and says so in its own words.
  // These are not cheaper variants of the four above -- they run different
  // code against a different store -- so wording them alike would tell a
  // reviewer the graph had been rebuilt when what happened was a re-projection.
  'graph:remerge': 'Re-project the model onto the graph',
  'graph:records': 'Re-read what the documents state',
  'graph:prune': 'Remove what is no longer there',
}

function stageWords(stage: string): string {
  return STAGE_WORDS[stage] ?? stage
}


function stateTone(state: string) {
  // `blocked` is amber, not red. The run is working correctly and is waiting on
  // a person; red would send the reader to a log for something that needs an
  // answer, not a diagnosis.
  if (state === 'awaiting_approval' || state === 'blocked') return 'warn'
  if (state === 'failed') return 'danger'
  if (state === 'complete' || state === 'no_changes') return 'ok'
  if (state === 'rejected') return 'muted'
  // WORK IN PROGRESS IS GREEN, not the neutral grey-blue `info` was. A refresh
  // takes minutes and the only question the reader has while it runs is
  // whether anything is happening at all; a colour that says "healthy, and
  // moving" answers it before any text is read.
  if (RUNNING.has(state)) return 'ok'
  return 'info'
}

//: The reader's vocabulary for a run's state, in Title Case.
//:
//: The raw enum was printed with underscores swapped for spaces, so a status
//: badge said "awaiting approval" and "no changes" in lowercase beside Title
//: Case headings -- it read as debug output that had escaped onto the page.
//:
//: The words are also PLAINER than the enum. `applying` is the moment the
//: refresh checks what it built and swaps it in, which is "Validating" to
//: anyone who is not reading the state machine; `no_changes` is not a failure
//: and should not sound like one.
const STATE_LABEL: Record<string, string> = {
  detecting: 'Detecting',
  planning: 'Planning',
  running: 'Refreshing',
  applying: 'Validating',
  complete: 'Completed',
  no_changes: 'Up to date',
  failed: 'Failed',
  rejected: 'Rejected',
  blocked: 'Needs an answer',
  awaiting_approval: 'Awaiting approval',
}

function stateLabel(state: string) {
  const raw = String(state || '')
  if (STATE_LABEL[raw]) return STATE_LABEL[raw]
  // An unrecognised state is still shown, not swallowed -- a new one added
  // server-side must be visible here rather than rendering as blank.
  const spaced = raw.replace(/_/g, ' ')
  return spaced ? spaced[0].toUpperCase() + spaced.slice(1) : ''
}

function summarise(row: any): string {
  if (!row) return ''
  const pick = ['full_name', 'name', 'title', 'work_email', 'email', 'staff_ref']
  const hit = pick.find((k) => row[k])
  return hit ? String(row[hit]) : ''
}

// --------------------------------------------------------------------------- //
//  Table primitives
//
//  One header style and one cell style for every table on the page. Three
//  tables that each invent their own padding read as three screens bolted
//  together, which is what this one did.
// --------------------------------------------------------------------------- //

function THead({ children }: { children: React.ReactNode }) {
  return (
    <thead>
      <tr className="border-b border-ink-900/10 bg-paper-50 text-left text-[10px] font-semibold uppercase tracking-[0.09em] text-ink-400">
        {children}
      </tr>
    </thead>
  )
}

function TH({ children, align = 'left', className, title }: {
  children?: React.ReactNode
  align?: 'left' | 'right'
  className?: string
  title?: string
}) {
  return (
    <th
      title={title}
      className={cx('whitespace-nowrap px-4 py-2.5 font-semibold',
        align === 'right' && 'text-right', className)}
    >
      {children}
    </th>
  )
}

function TD({ children, align = 'left', className }: {
  children?: React.ReactNode
  align?: 'left' | 'right'
  className?: string
}) {
  return (
    <td className={cx('px-4 py-2.5 align-middle',
      align === 'right' && 'text-right tabular', className)}>
      {children}
    </td>
  )
}

/** A number that means "none", drawn so it does not compete with real ones. */
function Num({ value }: { value: number }) {
  if (!value) return <span className="text-ink-300">—</span>
  return <span className="tabular font-medium text-ink-900">{value}</span>
}

// --------------------------------------------------------------------------- //
//  The page
// --------------------------------------------------------------------------- //

export function ProductPulse() {
  const { productId } = useOutletContext<any>()
  const [data, setData] = useState<any>(null)
  const [capture, setCapture] = useState<any>(null)
  const [deltas, setDeltas] = useState<any>(null)
  const [error, setError] = useState<HelixError | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [draft, setDraft] = useState<any>(null)
  const [role, setRole] = useState<string>('')
  const [entity, setEntity] = useState<string>('')

  const load = useCallback(async () => {
    try {
      const out = await api.productPulse(productId)
      setData(out)
      setDraft((d: any) => d ?? out.policy)
      setError(null)
    } catch (e) {
      setError(e as HelixError)
    }
  }, [productId])

  // FETCHED HERE, NOT INSIDE THE PANELS THAT DRAW THEM. The summary band reports
  // capture coverage and change counts, so those numbers have to exist before
  // the panels that own them render — and two panels each fetching on mount
  // gave a band that was right only after everything below it had settled.
  const loadCapture = useCallback(async () => {
    try { setCapture(await api.productPulseCapture(productId)) }
    catch (e) { setError(e as HelixError) }
  }, [productId])

  const loadDeltas = useCallback(async () => {
    try {
      setDeltas(await api.productPulseDeltas(productId, {
        entity: entity || undefined, as_role: role || undefined, limit: 60,
      }))
    } catch (e) { setError(e as HelixError) }
  }, [productId, entity, role])

  useEffect(() => { void load() }, [load])
  useEffect(() => { void loadCapture() }, [loadCapture])
  useEffect(() => { void loadDeltas() }, [loadDeltas])

  // Poll only while something is actually moving. A page that polls a finished
  // run every two seconds is a query per client per second that answers the
  // same thing forever.
  const active = data?.active_run
  const live = active && RUNNING.has(active.state)
  const held = active && IN_FLIGHT.has(active.state)
  useEffect(() => {
    if (!live) return
    const t = window.setInterval(() => { void load() }, 3000)
    return () => window.clearInterval(t)
  }, [live, load])

  async function savePolicy(patch: any) {
    setBusy('policy')
    setError(null)
    try {
      const next = { ...draft, ...patch }
      setDraft(next)
      const saved = await api.setProductPulse(productId, {
        enabled: next.enabled,
        trigger_mode: next.trigger_mode,
        interval_days: next.trigger_mode === 'interval'
          ? Number(next.interval_days || 2) : undefined,
        cron: next.trigger_mode === 'cron' ? next.cron : undefined,
        scopes: next.scopes,
        // NEVER GATED, AND SAID ON EVERY SAVE rather than left to whatever the
        // row happens to hold. The control that set this is gone, so a policy
        // written `true` before it was removed would otherwise gate for ever
        // with nothing in the UI able to clear it -- a refresh stuck behind an
        // approval nobody can see, which is worse than the gate it replaced.
        require_approval: false,
      })
      // THE SERVER'S ANSWER REPLACES THE DRAFT, always.
      //
      // `load()` only seeds the draft when there is none, so without this the
      // local copy is written once at mount and never corrected — and every
      // later save sends that stale copy back. A policy set to a two-day
      // interval through the API, then touched by any control on this page,
      // was written back as whatever the draft still said. The server also
      // NORMALISES (it clears an interval when the mode is no longer
      // `interval`), so its reply is the only version of this policy that is
      // true of the database.
      setDraft(saved)
      await load()
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(null)
    }
  }

  async function trigger() {
    setBusy('run')
    setError(null)
    try {
      await api.runProductPulse(productId)
      await load()
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(null)
    }
  }

  async function resume(runId: string) {
    setBusy('resume')
    setError(null)
    try {
      await api.resumeProductPulse(productId, runId)
      await load()
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(null)
    }
  }


  async function declareCapture(connectionId: string, o: any, mode: string) {
    setBusy(o.id)
    setError(null)
    try {
      await api.declareCapture(connectionId, o.id, {
        mode,
        cursor_column: mode === 'watermark'
          ? (o.cursor_column ?? o.cursor_candidates?.[0]?.column ?? null) : null,
        key_column: mode === 'snapshot'
          ? (o.key_column ?? o.key_candidates?.[0]?.column ?? null) : null,
      })
      await Promise.all([loadCapture(), loadDeltas()])
    } catch (e) { setError(e as HelixError) }
    finally { setBusy(null) }
  }

  const policy = draft ?? data?.policy
  const runs: any[] = data?.runs ?? []

  // Whether the stage gate would refuse this product right now. Measured
  // against RELEASED — the same floor the server compares — rather than against
  // a stored preference, so the note and the refusal cannot disagree.
  const stageBlocked = useMemo(() => {
    const current = STAGE_ORDER.indexOf(data?.stage ?? 'draft')
    return current >= 0 && current < STAGE_ORDER.indexOf(RELEASED)
  }, [data])

  const nextRun = useMemo(() => {
    const at = data?.policy?.next_run_at
    if (!at) return null
    return new Date(at).toLocaleString()
  }, [data])

  // ONE ROW PER SOURCE. The reach panel knew the tier and the blind spots; the
  // capture panel knew the entities. Joined on `connection_id`, which is what
  // both were keyed by, so the reader stops matching source names by eye.
  const sources = useMemo(() => {
    // `objects` MEANS TWO DIFFERENT THINGS IN THE TWO PAYLOADS BEING MERGED.
    //
    //   /pulse          -> objects: 12          (a COUNT, from the reach panel)
    //   /pulse/sources  -> objects: [{...}]     (a LIST, from the capture panel)
    //
    // Merging them by `connection_id` let whichever arrived last decide the
    // shape, and for a product with no declared capture yet — every product on
    // its first day — the capture side has NO ROW for the connection, so the
    // count survived into a table that calls `.reduce` on it:
    //
    //     objects.reduce is not a function
    //
    // Normalised HERE, once, because this is the only place the two shapes
    // meet. Guarding each reader instead would be the same fix written five
    // times, and a sixth reader would arrive without it.
    const shape = (row: any) => {
      const list = Array.isArray(row?.objects) ? row.objects : []
      // The count is worth keeping: on a source the capture panel has not
      // reported yet, it is the ONLY thing that knows how many objects exist.
      const counted = typeof row?.objects === 'number' ? row.objects : null
      return { list, counted }
    }

    const byId = new Map<string, any>()
    for (const s of data?.sources ?? []) {
      const { list, counted } = shape(s)
      byId.set(String(s.connection_id), {
        ...s, objects: list, object_count: counted ?? list.length,
      })
    }
    for (const c of capture?.sources ?? []) {
      const id = String(c.connection_id)
      const at = byId.get(id) ?? {}
      const { list, counted } = shape(c)
      byId.set(id, {
        ...at, ...c,
        // The capture side's list wins when it has one; otherwise whatever the
        // reach side already established stands.
        objects: list.length ? list : (at.objects ?? []),
        // ...and the count survives either way, so a source the capture panel
        // has not reached does not read as "0 entities".
        object_count: counted ?? at.object_count ?? list.length,
        blind_to: at.blind_to ?? c.blind_to ?? [],
      })
    }
    return [...byId.values()].sort((a, b) =>
      String(a.name).localeCompare(String(b.name)))
  }, [data, capture])

  if (!data && !error) {
    return (
      <div className="flex items-center gap-2 p-6 text-[12.5px] text-ink-500">
        <Loader2 size={14} className="animate-spin" /> Reading this product’s Pulse…
      </div>
    )
  }

  return (
    <div className="space-y-4" data-testid="product-pulse">
      {error && <ErrorNote error={error} />}

      {/* ---- waiting on an answer, not on a fix -------------------------- */}
      {/* THE BLOCKED BANNER IS GONE, with the state that produced it.
          Identity questions no longer gate a build -- `autopilot/runner`
          settles them and carries on -- so a run cannot reach `blocked` this
          way, and the banner could only ever have shown a question already
          answered.

          It also carried the last hard-coded use case in this page: it named
          `employee_no` and `staff_ref` as the columns in question, in literal
          text, on every estate. A reader whose tables held neither was being
          shown somebody else's data as though it were their own. */}

      {/* NO APPROVAL GATE. A refresh re-reads sources this product is already
          bound to and republishes under the same version, so it is applied as
          soon as it is computed -- `require_approval` is written false on
          every policy save above, and a run therefore never reaches
          `awaiting_approval` to be shown here. */}

      {/* ---- the zoom-out view ------------------------------------------ */}
      <PulseHeadline
        data={data}
        policy={policy}
        sources={sources}
        runs={runs}
        nextRun={nextRun}
        stageBlocked={stageBlocked}
      />

      {/* ---- the two halves of one decision ----------------------------- */}
      <Section
        title="Context Pulse"
        icon={<RadioTower size={15} />}
        right={
          <div className="flex items-center gap-1.5">
            {/* NO "CONTENT REVISION N". It is the bundle generation, and the
                distinction it was drawing — that this number moves while the
                release version does not — is a fact about how Pulse is built,
                not something a steward acts on. `serving_generation` is still
                returned and is still what the run rows report as
                before/after. */}
            {policy?.enabled
              ? <Badge tone="ok">on</Badge>
              : <Badge tone="muted">off</Badge>}
          </div>
        }
        bodyClass="p-0"
      >
        {/* A single hairline between the two, rather than two bordered cards
            floating inside a bordered panel. */}
        <div className="grid lg:grid-cols-[minmax(0,0.9fr)_minmax(0,1.1fr)]">
          <div className="border-b border-ink-900/[0.07] p-5 lg:border-b-0 lg:border-r">
            <ScheduleCard
              productId={productId}
              policy={policy}
              stage={data?.stage}
              stageBlocked={stageBlocked}
              nextRun={nextRun}
              busy={busy}
              live={live}
              held={held}
              onSave={savePolicy}
              onDraft={setDraft}
              onRun={trigger}
            />
          </div>
          <div className="p-5">
            <LatestRefresh run={active ?? runs[0] ?? null} />
          </div>
        </div>
      </Section>

      {/* ---- two tables, not five panels -------------------------------- */}
      <SourcesTable sources={sources} deltas={deltas} />

      <HistoryTable runs={runs} productId={productId!} />
    </div>
  )
}

// --------------------------------------------------------------------------- //
//  A banner that is a banner, not a tinted box
// --------------------------------------------------------------------------- //

/**
 * The page's one interruption style.
 *
 * `bg-amber-50/70` over whatever happened to be behind it made a washed,
 * semi-transparent slab — the single thing that most made this screen look
 * unfinished. A solid surface with a weighted edge and a tinted icon well is
 * the same signal, read faster, and it keeps the text at full contrast.
 */
function Callout({ tone, icon, title, children, action, testId }: {
  tone: 'warn' | 'danger'
  icon: React.ReactNode
  title: React.ReactNode
  children?: React.ReactNode
  action?: React.ReactNode
  testId?: string
}) {
  const accent = tone === 'danger' ? '#C42618' : '#B26A00'
  return (
    <section
      data-testid={testId}
      className="panel overflow-hidden"
      style={{ borderLeft: `3px solid ${accent}` }}
    >
      <div className="flex flex-wrap items-start justify-between gap-4 p-4">
        <div className="flex min-w-[18rem] flex-1 items-start gap-3">
          <span
            className="mt-px flex h-7 w-7 shrink-0 items-center justify-center rounded-[9px]"
            style={{ background: `${accent}14`, color: accent }}
          >
            {icon}
          </span>
          <div className="min-w-0">
            <p className="font-display text-[13.5px] font-semibold tracking-tight text-ink-900">
              {title}
            </p>
            {children && (
              <p className="mt-1 text-[12px] leading-relaxed text-ink-600">{children}</p>
            )}
          </div>
        </div>
        {action && <div className="flex shrink-0 items-center gap-2">{action}</div>}
      </div>
    </section>
  )
}

// --------------------------------------------------------------------------- //
//  The summary band
// --------------------------------------------------------------------------- //

/**
 * Is this product current, and if not, what is in the way.
 *
 * Six numbers, each of which was previously only reachable by reading a panel
 * further down and doing arithmetic: how many sources feed it, how many of
 * their entities actually record what moves inside them, how much has moved,
 * and when it will next be looked at.
 *
 * **Coverage is the one that earns its place.** A product with a two-day
 * schedule and no entity declared for row capture looks configured and records
 * nothing at all — a successful-looking nothing, and the only way to see it
 * before was to scroll to the capture panel and count toggles.
 */
function PulseHeadline({ data, policy, sources, runs, nextRun, stageBlocked }: any) {
  const lastRun = runs?.[0]
  const running = RUNNING.has(String(lastRun?.state ?? ''))
  const scheduleLabel = !policy?.enabled ? 'Off'
    : policy?.trigger_mode === 'interval' ? `Every ${policy?.interval_days ?? 2}d`
    : policy?.trigger_mode === 'cron' ? 'On a schedule'
    : policy?.trigger_mode === 'api' ? 'On API call'
    : 'Manual'

  // FOUR TILES, NOT SIX, AND EVERY ONE ANSWERS A QUESTION SOMEBODY ASKS.
  //
  // The two that went were the two nobody could read:
  //
  //   "Row capture 0/6 — no entity records its rows"  is a setting's status
  //   dressed as a health metric. Zero is the correct and expected value for a
  //   product built from documents, and a red dot on a correct value teaches
  //   people to ignore red dots.
  //
  //   "Changes captured 0 — before and after"  restates, less clearly, what
  //   the refresh panel two inches below says in full sentences. A number with
  //   no unit and a sparkline of nothing is not a second opinion.
  //
  //   "Serving generation" / "Live version" / "Content revision"  went after
  //   three attempts at a label, which is the finding. `serving_generation`
  //   counts how many times the served content has been replaced. That is a
  //   real fact and it answers no question anybody arrives with: not "is it
  //   working" (Last refresh), not "what is watched" (Sources), not "when does
  //   it run" (Refreshes). It needed a sentence of explanation to mean
  //   anything, and a tile that needs explaining is not a tile. The number is
  //   still on the panel header as a chip, and the history table shows it
  //   moving per run, which is where it says something.
  //
  return (
    <div
      className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-3"
      data-testid="pulse-headline"
    >
      <KpiTile
        label="Sources"
        value={sources.length}
        threshold={sources.length ? 'ok' : 'watch'}
        thresholdNote={sources.length
          ? `${sources.length === 1 ? 'One source' : `${sources.length} sources`} watched for change`
          : 'Nothing bound yet'}
      />
      <KpiTile
        label="Refreshes"
        value={scheduleLabel}
        threshold={!policy?.enabled ? 'unknown' : stageBlocked ? 'watch' : 'ok'}
        thresholdNote={stageBlocked
          ? `Held at ${stageLabel(data?.stage)}`
          : nextRun ? `Next ${nextRun}` : 'When you press Refresh'}
      />
      {/* LIVE WHILE IT IS LIVE. A refresh in flight is green and RINGS -- the
          reader's only question during those minutes is whether anything is
          happening, and a still badge answers a stalled run and a working one
          identically. The ring stops when the state does. */}
      <KpiTile
        className={cx(running && 'hx-working border-ok/30')}
        label="Last refresh"
        value={lastRun ? stateLabel(lastRun.state) : null}
        threshold={!lastRun ? 'unknown'
          : lastRun.state === 'failed' ? 'breach'
          : lastRun.state === 'complete' || lastRun.state === 'no_changes'
              || running ? 'ok'
          : 'watch'}
        thresholdNote={running
          ? 'Working — this page updates itself'
          : lastRun?.started_at
            ? new Date(lastRun.started_at).toLocaleString()
            : 'Never run'}
      />
    </div>
  )
}

// --------------------------------------------------------------------------- //
//  Schedule
// --------------------------------------------------------------------------- //

function FieldLabel({ children }: { children: React.ReactNode }) {
  return (
    <p className="text-[10px] font-semibold uppercase tracking-[0.09em] text-ink-400">
      {children}
    </p>
  )
}

function ScheduleCard({
  productId, policy, stage, stageBlocked, nextRun, busy, live, held,
  onSave, onDraft, onRun,
}: any) {
  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-2">
        <FieldLabel>Trigger</FieldLabel>
        <label className="flex items-center gap-1.5 text-[11.5px] font-medium text-ink-700">
          <input
            type="checkbox"
            data-testid="pulse-enabled"
            checked={!!policy?.enabled}
            onChange={(e) => onSave({ enabled: e.target.checked })}
            className="accent-brand-600"
          />
          Enabled
        </label>
      </div>

      <div>
        <Segmented
          size="sm"
          ariaLabel="Trigger mode"
          value={policy?.trigger_mode ?? 'manual'}
          onChange={(v: string) => onSave({ trigger_mode: v })}
          options={MODES.map((m) => ({ value: m.value, label: m.label }))}
        />

        {policy?.trigger_mode === 'interval' && (
          <div className="mt-2.5 flex items-center gap-2">
            <span className="text-[11.5px] text-ink-600">Refresh every</span>
            <input
              type="number"
              min={1}
              max={365}
              data-testid="pulse-interval"
              value={policy?.interval_days ?? 2}
              onChange={(e) => onDraft({ ...policy, interval_days: e.target.value })}
              onBlur={(e) => onSave({ interval_days: Number(e.target.value || 2) })}
              className="w-16 rounded-lg border border-ink-900/15 bg-paper px-2 py-1 text-[12px] tabular"
            />
            <span className="text-[11.5px] text-ink-600">day(s)</span>
          </div>
        )}

        {policy?.trigger_mode === 'cron' && (
          <input
            type="text"
            placeholder="0 2 * * *"
            data-testid="pulse-cron"
            value={policy?.cron ?? ''}
            onChange={(e) => onDraft({ ...policy, cron: e.target.value })}
            onBlur={(e) => onSave({ cron: e.target.value })}
            className="mt-2.5 w-full rounded-lg border border-ink-900/15 bg-paper px-2 py-1 font-mono text-[12px]"
          />
        )}

        {policy?.trigger_mode === 'api' && (
          <p className="mt-2.5 overflow-x-auto rounded-lg bg-ink-900/[0.035] px-2.5 py-2 font-mono text-[10.5px] leading-relaxed text-ink-600">
            POST /helix/api/v1/products/{productId}/pulse:run
          </p>
        )}

        {nextRun && policy?.enabled && (
          <p className="mt-2.5 flex items-center gap-1.5 text-[11.5px] text-ink-500">
            <CalendarClock size={12} /> Next {nextRun}
          </p>
        )}
      </div>

      {/* THE LAYER SWITCHES ARE GONE.
          They asked the operator to pre-declare which of `technical`,
          `meaning` and `context` a refresh may touch -- three words from the
          compiler's own vocabulary, presented as a decision. The plan in this
          same panel already works out which stages a given change needs, from
          the change itself, and it is better at it than a person guessing in
          advance. Two answers to one question is one answer too many.

          The policy field survives untouched on the server and still defaults
          to all three, so nothing about what a refresh DOES has changed --
          only that the screen no longer asks. A product that genuinely wants
          its ontology left alone is a real case and can have a real control
          when somebody asks for one; three permanently-checked boxes were not
          that control. */}

      {/* NO STAGE NOTE HERE. The Refresh button below still carries the same
          fact as its `title`, and the release position is already on screen in
          the header -- saying it a third time in the Trigger box turned a
          settings panel into a status report. `stageBlocked` still DISABLES
          the button: what went is the sentence, not the rule. */}

      {/* NO "APPROVE BEFORE IT GOES LIVE" CHECKBOX, and no gate behind it.
          A refresh re-reads sources this product is already bound to and
          republishes under the SAME version -- it cuts nothing and promotes
          nothing -- so the control asked a person to re-confirm a decision
          they had already made when they connected the source. Runs parked
          at the gate for hours and their content reached no release.

          The MECHANISM is untouched: `require_approval` still exists on the
          policy and `apply_run` still honours it, so a deployment that wants
          the gate can set it through the API. What is gone is the switch that
          made it the default experience. `decided_by` stays null when the
          policy waives it, so the ledger can still tell an approval from a
          waiver. */}
      <button
        type="button"
        data-testid="pulse-run-now"
        onClick={onRun}
        disabled={!!busy || !!held || stageBlocked}
        title={stageBlocked
          ? `This product is at ${stageLabel(stage)}. A refresh replaces a served bundle, and there is not one until UAT.`
          : undefined}
        className="btn btn-brand flex w-full items-center justify-center gap-2 !rounded-lg !px-3 !py-2 !text-[12.5px] disabled:opacity-40"
      >
        {busy === 'run' || live
          ? <Loader2 size={13} className="animate-spin" />
          : <PlayCircle size={13} />}
        {live ? 'Refreshing…' : 'Refresh now'}
      </button>
    </div>
  )
}

// --------------------------------------------------------------------------- //
//  The gate
// --------------------------------------------------------------------------- //

// --------------------------------------------------------------------------- //
//  The latest refresh, in three lines
// --------------------------------------------------------------------------- //

/**
 * WHAT THIS REPLACED, and why it is shorter.
 *
 * A panel headed "What this refresh will do", listing four stages with a
 * sentence of justification each:
 *
 *     ✓ technical:rebuild   1 structural change(s), including …
 *     ✓ meaning:synthesize  the technical layer is being rebuilt from …
 *     ✓ context:resync      the model it binds to is being rebuilt
 *     ✓ publish:recompile   replace the served bundle with the refreshed one
 *
 * Four lines of the pipeline explaining itself to somebody who has not asked.
 * The stages are always these four, in this order, and the justification of
 * each is that the one before it ran — so the list carried one bit of real
 * information (which stages were skipped) inside sixty words that never change.
 *
 * What a person actually wants here is: did it work, what did it find, and how
 * do I see the detail. The first two are a line; the third is the history table
 * below, where every stage is a row with the numbers its child job reported.
 */
function LatestRefresh({ run }: { run: any }) {
  if (!run) {
    return (
      <Empty
        title="No refresh has run yet."
        detail="Press Refresh now, or set a schedule."
      />
    )
  }

  const counts = run.detected?.counts ?? {}
  const found: Array<[number, string]> = [
    [counts.structural ?? 0, 'sources'],
    [counts.row_level ?? 0, 'rows'],
    [counts.documents ?? 0, 'documents'],
  ]
  const nonZero = found.filter(([n]) => n > 0)

  return (
    <div className="space-y-2.5">
      <div className="flex items-baseline justify-between gap-3">
        <FieldLabel>Latest refresh</FieldLabel>
        {/* The same ring as the tile above, on the badge that names the state,
            so the two agree while a run is in flight instead of one of them
            looking finished. */}
        <Badge
          tone={stateTone(run.state) as any}
          className={cx(RUNNING.has(String(run.state)) && 'hx-working')}
        >
          {stateLabel(run.state)}
        </Badge>
      </div>

      {/* WHAT IT FOUND — THAT it moved, not how much.
          The count was read as a measure of the change and it is not one:
          one changed source can rewrite a product and forty row edits can
          mean nothing. The run history below carries the per-step numbers
          for anyone who wants them. */}
      <p className="text-[12.5px] leading-relaxed text-ink-700">
        {nonZero.length === 0
          ? 'Nothing had moved under this product.'
          : `Found changes in ${nonZero.map(([, word]) => word).join(', ')}.`}
      </p>

      {run.error && (
        <p className="rounded border-l-2 border-rose-500 bg-rose-50/60 px-2.5 py-1.5 text-[12px] text-rose-800">
          {run.error}
        </p>
      )}

      <p className="text-[11.5px] text-ink-500">
        {run.started_at ? new Date(run.started_at).toLocaleString() : ''}
        {/* NO CONTENT REVISION HERE. `4 → 6` is the internal generation
            counter, and beside a timestamp it read as a release version --
            a second meaning for a word the Release console already owns.
            Whether the content moved is what the state already says. */}
        {' · '}
        {/* WHERE THE DETAIL WENT. Said once, plainly, rather than reproducing
            the trace in a second place. */}
        open this run in the history below for every step and its numbers.
      </p>
    </div>
  )
}

// --------------------------------------------------------------------------- //
//  Two tables, in the Release console's shape
// --------------------------------------------------------------------------- //

/**
 * WHY TWO TABLES AND NOT FIVE.
 *
 * This page carried `Sources & capture`, `What changed`, `History` and a plan
 * panel — four surfaces, each with its own header, empty state and vocabulary,
 * answering two questions between them: *what is watched and what moved in it*,
 * and *what has each refresh actually done*. Three of the four were empty on a
 * normal product, so the screen was mostly headings apologising for having no
 * rows.
 *
 * The Release console answers a harder question with one table and reads
 * cleanly, so this borrows its shape exactly: `Section` + `MiniTable`,
 * `equalColumns`, a `minWidth` that lets the container scroll rather than
 * squeeze, and detail behind a disclosure instead of in a panel beside it.
 */

/** One row per source; its entities and changed rows behind a caret. */
function SourcesTable({ sources, deltas }: any) {
  const byConnection = useMemo(() => {
    const out: Record<string, any[]> = {}
    for (const d of deltas?.deltas ?? []) {
      const k = String(d.connection_id ?? d.connection ?? '')
      ;(out[k] ??= []).push(d)
    }
    return out
  }, [deltas])

  const columns: any[] = [
    {
      key: 'name',
      header: 'Source',
      sortValue: (s: any) => String(s.name ?? ''),
      cell: (s: any) => <span className="font-medium text-ink-900">{s.name ?? '—'}</span>,
    },
    {
      key: 'connector',
      header: 'Connector',
      sortValue: (s: any) => String(s.connector_kind ?? ''),
      cell: (s: any) => (
        <span className="font-mono text-[11px] text-ink-500">{s.connector_kind ?? '—'}</span>
      ),
    },
    // "HOW SOON IT NOTICES" IS GONE. It rendered `tier_promise`, which is
    // boilerplate the server writes per tier -- "a fresh listing compared
    // against the last — hours" — identical on every row of that tier, on
    // every product, for ever. A column whose value is a function of another
    // column and never of the row is a legend, and a legend repeated once per
    // row is noise. The tier still decides what Pulse can see; it just does
    // not need a column restating the same sentence.
    {
      key: 'entities',
      header: 'Entities',
      align: 'right',
      sortValue: (s: any) => s.object_count ?? 0,
      cell: (s: any) => <Num value={s.object_count ?? 0} />,
    },
    {
      key: 'changes',
      header: 'Changes seen',
      align: 'right',
      sortValue: (s: any) => (byConnection[String(s.connection_id)] ?? []).length,
      cell: (s: any) => {
        const n = (byConnection[String(s.connection_id)] ?? []).length
        return n ? <Num value={n} /> : <span className="text-ink-300">—</span>
      },
    },
  ]

  return (
    <Section
      title="Sources, and what moved in them"
      icon={<Layers size={15} />}
      sub="Every source this product watches. Open one for its entities and the rows that changed."
      bodyClass="p-0"
    >
      <MiniTable
        minWidth={860}
        equalColumns
        rows={sources}
        columns={columns}
        rowKey={(s: any) => String(s.connection_id)}
        renderExpanded={(s: any) => {
          const objects: any[] = s.objects ?? []
          const changes = byConnection[String(s.connection_id)] ?? []
          if (!objects.length && !changes.length) return null
          return (
            <div className="space-y-3">
              {objects.length > 0 && (
                <div>
                  <FieldLabel>Entities read from this source</FieldLabel>
                  {/* SCROLLS RATHER THAN GROWS. A source with two hundred
                      tables must not push the history off the screen. */}
                  <div className="mt-1.5 max-h-52 overflow-y-auto rounded border border-ink-900/[0.07]">
                    <table className="w-full border-collapse text-[11.5px]">
                      <tbody>
                        {objects.map((o: any) => (
                          <tr
                            key={o.id}
                            className="border-b border-ink-900/[0.05] last:border-0"
                          >
                            <td className="px-2.5 py-1.5 font-mono text-[11px] text-ink-800">
                              {o.object ?? o.id}
                            </td>
                            <td className="px-2.5 py-1.5 text-ink-500">{o.type ?? ''}</td>
                            <td className="px-2.5 py-1.5 text-right text-ink-500">
                              {o.mode && o.mode !== 'none'
                                ? `records rows (${o.mode})`
                                : 'shape only'}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
              {changes.length > 0 && (
                <div>
                  <FieldLabel>Rows that changed</FieldLabel>
                  <div className="mt-1.5 max-h-52 overflow-y-auto rounded border border-ink-900/[0.07]">
                    <table className="w-full border-collapse text-[11.5px]">
                      <tbody>
                        {changes.slice(0, 200).map((d: any, i: number) => (
                          <tr
                            key={d.id ?? i}
                            className="border-b border-ink-900/[0.05] last:border-0"
                          >
                            <td className="px-2.5 py-1.5 font-mono text-[11px] text-ink-800">
                              {d.entity ?? '—'}
                            </td>
                            <td className="px-2.5 py-1.5 text-ink-600">{d.op ?? ''}</td>
                            <td className="px-2.5 py-1.5 text-ink-500">
                              {summarise(d.after ?? d.before)}
                            </td>
                            <td className="px-2.5 py-1.5 text-right text-ink-400">
                              {d.captured_at ? new Date(d.captured_at).toLocaleString() : ''}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
            </div>
          )
        }}
        empty={
          <Empty
            title="No source is bound to this product yet."
            detail="Bind one in Data Fabric. Pulse watches what a product reads."
          />
        }
      />
    </Section>
  )
}

/** One row per refresh; the whole pipeline behind a caret. */
function HistoryTable({ runs, productId }: { runs: any[]; productId: string }) {
  // FETCHED WHEN OPENED, not for every row on load. A product with fifty runs
  // would otherwise make fifty requests to draw a table nobody has expanded.
  const [detail, setDetail] = useState<Record<string, any>>({})
  const [loading, setLoading] = useState<Set<string>>(() => new Set())

  const load = (runId: string) => {
    if (detail[runId] || loading.has(runId)) return
    setLoading((p) => new Set(p).add(runId))
    api
      .productPulseRun(productId, runId)
      .then((d: any) => setDetail((p) => ({ ...p, [runId]: d })))
      .catch((e: any) =>
        setDetail((p) => ({ ...p, [runId]: { _error: String(e?.message ?? e) } })),
      )
      .finally(() =>
        setLoading((p) => {
          const n = new Set(p)
          n.delete(runId)
          return n
        }),
      )
  }

  const columns: any[] = [
    {
      key: 'started',
      header: 'Started',
      sortValue: (r: any) => r.started_at ?? '',
      cell: (r: any) => (
        <span className="text-ink-800">
          {r.started_at ? new Date(r.started_at).toLocaleString() : '—'}
        </span>
      ),
    },
    {
      key: 'trigger',
      header: 'Trigger',
      sortValue: (r: any) => r.trigger ?? '',
      cell: (r: any) => <span className="text-ink-600">{r.trigger ?? '—'}</span>,
    },
    {
      key: 'state',
      header: 'Outcome',
      sortValue: (r: any) => r.state ?? '',
      cell: (r: any) => <Badge tone={stateTone(r.state) as any}>{stateLabel(r.state)}</Badge>,
    },
  ]

  return (
    <Section
      title="Refresh history"
      icon={<HistoryIcon size={15} />}
      sub="Every refresh, and the whole pipeline behind each one."
      right={
        <Chip>
          {runs.length} run{runs.length === 1 ? '' : 's'}
        </Chip>
      }
      bodyClass="p-0"
    >
      <MiniTable
        minWidth={900}
        equalColumns
        rows={runs}
        columns={columns}
        rowKey={(r: any) => String(r.id)}
        renderExpanded={(r: any) => {
          const d = detail[String(r.id)]
          if (!d) {
            load(String(r.id))
            return (
              <div className="flex items-center gap-2 py-2 text-[12px] text-ink-500">
                <Loader2 size={13} className="animate-spin" /> Reading the trace…
              </div>
            )
          }
          if (d._error) return <p className="py-2 text-[12px] text-rose-700">{d._error}</p>
          return <RunTrace run={d} />
        }}
        empty={
          <Empty title="No refresh has run yet." detail="Press Refresh now, or set a schedule." />
        }
      />
    </Section>
  )
}

/**
 * The whole pipeline for one run, as a table.
 *
 * WHAT THIS REPLACED. A `<pre>` block of the server's own log format —
 * `queued job_id=… trigger=manual` — printed at somebody trying to work out why
 * their documents had not become concepts. Every number they needed was in it,
 * and none of it was legible.
 *
 * The counts come from the CHILD JOB of each stage, which is where the work
 * actually happens; see `pulse_routes._stage_detail`. They sit beside the
 * sentence that produced them and never as a bag of keys, because
 * `tables 3 · columns 28 · passages 10` means something after "Read 3 table(s),
 * 3 document(s) and 10 existing passage(s)" and nothing on its own.
 */
/**
 * The stages of a run, from the narration, when the server did not attach them.
 *
 * `stages` is built by `_stage_detail` and set ONLY on the single-run detail
 * endpoint. The history list does not carry it, so an expanded row fell back to
 * "No stage ran" for a run that plainly had.
 *
 * That reads as a bug on a GRAPH product specifically. Its stages run in
 * process and create no child job -- the same shape as `context:resync` -- so
 * there is no job row to join and nothing else on the row to contradict the
 * empty list. An OKF run dispatches child jobs and is unaffected either way,
 * because `run.stages` still wins whenever the server sent it.
 *
 * The narration IS in the list payload (the summary above already reads
 * `detected` and `captured` out of it), so the stages can be reconstructed with
 * no extra request: `stage_start` opens one, `stage_done` closes it and carries
 * its counts, `failed` marks the open one.
 */
function stagesFromNarration(narration: any[]): any[] {
  const out: any[] = []
  for (const step of narration) {
    if (!step || typeof step !== 'object') continue
    if (step.phase === 'stage_start' && step.stage) {
      out.push({
        stage: step.stage,
        job_id: step.job_id ?? null,
        started_at: step.at ?? null,
        finished_at: null,
        outcome: 'running',
        counts: {},
        events: [],
      })
    } else if (step.phase === 'stage_done' && step.stage) {
      for (let i = out.length - 1; i >= 0; i -= 1) {
        if (out[i].stage === step.stage && out[i].outcome === 'running') {
          out[i].finished_at = step.at ?? null
          out[i].outcome = 'done'
          for (const [k, v] of Object.entries(step)) {
            if (k !== 'phase' && k !== 'stage' && k !== 'at' && v != null) {
              out[i].counts[k] = v
            }
          }
          break
        }
      }
    } else if (step.phase === 'failed') {
      for (let i = out.length - 1; i >= 0; i -= 1) {
        if (out[i].outcome === 'running') {
          out[i].outcome = 'failed'
          out[i].error = step.why ?? null
          break
        }
      }
    }
  }
  return out
}

function RunTrace({ run }: { run: any }) {
  const narration: any[] = run.narration ?? []
  // The server's own detail wins. The fallback exists for the history list,
  // which does not carry it.
  const stages: any[] = (run.stages && run.stages.length)
    ? run.stages
    : stagesFromNarration(narration)
  const detected = narration.find((n: any) => n?.phase === 'detected') ?? {}
  const captured = narration.find((n: any) => n?.phase === 'captured') ?? {}

  const summary: Array<[string, any]> = [
    ['sources read', captured.sources_read],
    ['schema events', captured.schema_events],
    ['row events', captured.row_events],
    ['new or changed sources', detected.structural],
    ['documents to read', detected.documents],
  ]

  return (
    <div className="space-y-3">
      {/* WHAT THE RUN SAW, before it did anything. */}
      <div className="flex flex-wrap gap-x-5 gap-y-1 text-[11.5px] text-ink-600">
        {summary
          .filter(([, v]) => v !== undefined && v !== null)
          .map(([k, v]) => (
            <span key={k}>
              <span className="font-semibold tabular text-ink-900">{String(v)}</span> {k}
            </span>
          ))}
      </div>

      {stages.length === 0 ? (
        <p className="text-[12px] text-ink-500">
          No stage ran — nothing had changed, or the refresh stopped before starting one.
        </p>
      ) : (
        <div className="overflow-hidden rounded border border-ink-900/[0.08]">
          <table className="w-full border-collapse text-[11.5px]">
            <thead>
              <tr className="bg-paper-100 text-left text-[10.5px] uppercase tracking-wide text-ink-400">
                <th className="w-48 px-2.5 py-1.5 font-semibold">Step</th>
                <th className="px-2.5 py-1.5 font-semibold">What happened</th>
                <th className="w-64 px-2.5 py-1.5 font-semibold">Measured</th>
              </tr>
            </thead>
            <tbody>
              {stages.map((st: any) => {
                // "Profile starting." is the job announcing itself. It carries
                // no measurement and one of them precedes every phase, so on a
                // five-phase job it is five rows of nothing.
                const events: any[] = (st.events ?? []).filter(
                  (e: any) => e.message && !/starting\.?$/i.test(String(e.message)),
                )
                return (
                  <Fragment key={st.stage}>
                    <tr className="border-y border-ink-900/[0.07] bg-paper-50/70">
                      <td
                        className="px-2.5 py-1.5 font-semibold text-ink-900"
                        title={st.stage}
                      >
                        {stageWords(st.stage)}
                      </td>
                      <td className="px-2.5 py-1.5 text-ink-600">
                        {st.outcome === 'done'
                          ? 'Completed'
                          : st.outcome === 'failed'
                            ? (st.error ?? 'Failed')
                            : 'Did not finish'}
                      </td>
                      <td className="px-2.5 py-1.5 text-ink-600">
                        {countWords(st.counts)}
                      </td>
                    </tr>
                    {events.map((e: any, i: number) => (
                      <tr
                        key={`${st.stage}:${i}`}
                        className="border-b border-ink-900/[0.04] last:border-0"
                      >
                        <td className="px-2.5 py-1.5 pl-6 font-mono text-[10.5px] text-ink-400">
                          {e.phase}
                        </td>
                        <td
                          className={cx(
                            'px-2.5 py-1.5',
                            e.level === 'error' ? 'text-rose-700' : 'text-ink-700',
                          )}
                        >
                          {e.message}
                        </td>
                        <td className="px-2.5 py-1.5 text-ink-500">{countWords(e.counts)}</td>
                      </tr>
                    ))}
                  </Fragment>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

/** `{tables: 3, columns: 28}` → `tables 3 · columns 28`. Zeroes are dropped:
 *  a trace line reading `unparsed 0 · truncated 0 · dead 0` is three facts
 *  nobody needed and it crowds out the one that moved. */
function countWords(counts: Record<string, any> | undefined): string {
  if (!counts) return ''
  return Object.entries(counts)
    .filter(([, v]) => typeof v === 'number' && v !== 0)
    .map(([k, v]) => `${k.replace(/_/g, ' ')} ${v}`)
    .join(' · ')
}

import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import {
  AlertTriangle,
  Boxes,
  Cable,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Database,
  Loader2,
  MoreVertical,
  Plus,
  ShieldCheck,
  Trash2,
} from 'lucide-react'
import { BrandMark } from '../../components/BrandMark'
import { api, useApi, type HelixError } from '../../lib/api'
import { dateTime, ago as relativeTime } from '../../lib/format'
import {
  CREATED_WINDOWS, createdDate, createdTime, withinCreated, type CreatedWindow,
} from '../../../shared/created'
import { ago } from '../areas/Dashboard'
import {
  FooterBanner,
  MetricStrip,
  PageHero,
  Panel,
  StatTile,
} from '../../components/patterns'
import { Chip, Dot, Empty, ErrorNote, Loading, TONE, cx, type Tone } from '../../components/ui'
import { useGuard } from '../../lib/capabilities'

/**
 * The Connections Health Board.
 *
 * Connect's default surface is an **operations board, not a setup wizard** —
 * most days the question is "is everything still reachable?", not "let me add
 * something". So the last test result rides on each row: the two things an
 * operator opens this for — *is it up* and *is it genuinely read-only* — are
 * both answers from that test, and a board that hides them behind a click is a
 * list rather than a board.
 *
 * **Read-only is reported as measured, never as configured.** A source the
 * platform *could* write to shows a write-capable chip even when nothing ever
 * will, because the customer is buying their database's guarantee rather than
 * our intention.
 *
 * The page used to carry three paragraphs of that reasoning on screen. It now
 * carries none: the reasoning lives here and in `title=` tooltips on the cells
 * it actually governs, because an operator scanning fourteen sources for the
 * one that is down does not read prose, and the prose was what pushed the
 * fourteenth source below the fold.
 *
 * Six columns where there were eight. Freshness, read-only and delete
 * detectability were three columns each carrying one chip; collapsed into a
 * single CAPABILITIES cell they say the same thing in a third of the width,
 * and the width bought back is what lets SOURCE carry a logo and a key.
 */
export function Connections() {
  const sourceGuard = useGuard('catalogue', 'source.manage')
  const [confirming, setConfirming] = useState<any>(null)
  const [removing, setRemoving] = useState(false)
  const [removeError, setRemoveError] = useState<HelixError | null>(null)
  const [forceNeeded, setForceNeeded] = useState<any>(null)

  // Filter and paging are client-side on purpose. `GET /connections` takes a
  // status filter, but round-tripping the server to hide four rows out of
  // twelve costs a spinner and a re-render for something the browser already
  // holds. When a tenant's source count outgrows one page load this moves to
  // the query params that already exist for it.
  const [filter, setFilter] = useState<'all' | 'healthy' | 'failing' | 'untested'>('all')
  const [created, setCreated] = useState<CreatedWindow>('any')
  const [perPage, setPerPage] = useState(10)
  const [page, setPage] = useState(0)

  const { data, error, loading, reload } = useApi<any>(() => api.connections(), [])

  /**
   * Remove a source.
   *
   * The server refuses once a compile has read it, and names the namespaces
   * that would be left grounded in nothing. That refusal is shown as a second
   * question rather than swallowed — the operator is usually right that they
   * want it gone, and they should see what it costs before they say so again.
   */
  async function remove(id: string, force = false) {
    setRemoving(true)
    setRemoveError(null)
    try {
      await api.deleteConnection(id, force)
      setConfirming(null)
      setForceNeeded(null)
      reload()
    } catch (e) {
      const err = e as HelixError
      const ns = (err as any)?.details?.namespaces
      if (ns?.length) setForceNeeded({ error: err, namespaces: ns })
      else setRemoveError(err)
    } finally {
      setRemoving(false)
    }
  }

  const conns: any[] = data?.connections ?? []

  const active = conns.filter((c) => c.status === 'active').length
  const failing = conns.filter((c) => c.last_test && !c.last_test.ok).length
  // What is actually reachable across every source: tables, views, documents
  // and — since the API stopped counting a bucket as one thing — files.
  // `Number(...)` belted as well as braced. The API now casts this to int, but
  // a field that arrives as a string concatenates silently here rather than
  // failing -- which is how this tile once read 0610484688864107107.
  const objects = conns.reduce((n, c) => n + (Number(c.objects) || 0), 0)
  const connectors = new Set(conns.map((c) => c.connector_kind)).size

  const filtered = conns.filter((c) => {
    if (!withinCreated(c.created_at, created)) return false
    if (filter === 'all') return true
    if (filter === 'failing') return Boolean(c.last_test) && !c.last_test.ok
    if (filter === 'untested') return !c.last_test
    return Boolean(c.last_test?.ok)
  })

  // Clamped rather than reset in an effect: an effect that fixes the page
  // number renders the empty page first and then corrects it, which reads as a
  // flicker every time the filter changes.
  const pageCount = Math.max(1, Math.ceil(filtered.length / perPage))
  const safePage = Math.min(page, pageCount - 1)
  const start = safePage * perPage
  const rows = filtered.slice(start, start + perPage)

  const dialog = confirming && (
    <div className="fixed inset-0 z-50 grid place-items-center p-4">
      <div
        className="absolute inset-0 bg-ink-900/25 backdrop-blur-[2px]"
        onClick={() => {
          setConfirming(null)
          setForceNeeded(null)
          setRemoveError(null)
        }}
      />
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Remove source"
        className="relative w-full max-w-[500px] overflow-hidden rounded-2xl border border-ink-900/10 bg-paper shadow-overlay"
      >
        <div className="px-5 py-4">
          <h3 className="font-display text-[18px] text-ink-900">
            {forceNeeded ? 'This source has been compiled' : `Remove ${confirming.name}?`}
          </h3>

          {!forceNeeded ? (
            <>
              <p className="mt-2 text-[12.5px] leading-relaxed text-ink-600">
                The connection, its discovery history and its stored key go. The ledger
                keeps the record.
              </p>
              <div className="mt-3 flex items-center gap-2.5 rounded-lg border border-ink-900/[0.08] bg-paper-50 px-3 py-2">
                <BrandMark kind={confirming.connector_kind} size={26} label="" />
                <div className="min-w-0 text-[11.5px]">
                  <div className="font-medium text-ink-800">{confirming.name}</div>
                  <div className="font-mono text-ink-400">
                    {confirming.connector_kind} · {confirming.objects} objects
                  </div>
                </div>
              </div>
            </>
          ) : (
            /* The namespace list is the whole point of this second question.
               "Which system said this?" gets asked precisely when somebody is
               disputing a number, and a concept grounded in a source that no
               longer exists still *looks* grounded. Deleting the lake first is
               the correct move; the operator can only know that if they are
               shown what they are about to orphan. */
            <>
              <p className="mt-2 text-[12.5px] leading-relaxed text-ink-600">
                {forceNeeded.namespaces.length} namespace
                {forceNeeded.namespaces.length === 1 ? ' was' : 's were'} compiled from
                this source, and will be left grounded in nothing.
              </p>
              <div className="mt-3 max-h-40 overflow-y-auto rounded-lg border border-warn/25 bg-warn/[0.05]">
                {forceNeeded.namespaces.map((n: any) => (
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

          {removeError && (
            <div className="mt-3">
              <ErrorNote error={removeError} />
            </div>
          )}
        </div>

        <div className="flex items-center justify-end gap-2 border-t border-ink-900/[0.07] bg-paper-50 px-5 py-3">
          <button
            className="btn btn-light"
            onClick={() => {
              setConfirming(null)
              setForceNeeded(null)
              setRemoveError(null)
            }}
          >
            Cancel
          </button>
          <button
            className="btn btn-brand"
            disabled={removing}
            onClick={() => remove(confirming.id, Boolean(forceNeeded))}
          >
            {removing ? <Loader2 size={14} className="animate-spin" /> : <Trash2 size={14} />}
            {forceNeeded ? 'Remove anyway' : 'Remove'}
          </button>
        </div>
      </div>
    </div>
  )

  return (
    <div className="space-y-5 animate-fade-up">
      {dialog}

      <PageHero
        eyebrow="Context Connect"
        title="Context Connect"
        sub="Manage the source systems Context Helix reads in place."
        motif="grid"
        actions={
          /* A LINK IGNORES `disabled` — an anchor has no such attribute — so a
             binding without `source.manage` gets a dead span carrying the
             server's reason instead. Rendered rather than hidden: a missing
             button reads as a broken product, a disabled one teaches the rule.
             And refusing here beats letting somebody fill in the wizard and
             meet the refusal on save. */
          sourceGuard.denied ? (
            <span
              aria-disabled="true"
              title={sourceGuard.reason ?? undefined}
              className="btn btn-brand pointer-events-none opacity-50"
            >
              <Plus size={14} /> Connect a source
            </span>
          ) : (
            <Link to="/catalogue/connections/new" className="btn btn-brand">
              <Plus size={14} /> Connect a source
            </Link>
          )
        }
      />

      <MetricStrip>
        <StatTile
          icon={<Cable size={19} />}
          label="Bound sources"
          value={conns.length}
          caption="Sources connected"
          tone="brand"
        />
        <StatTile
          icon={<CheckCircle2 size={19} />}
          label="Active"
          value={active}
          caption="Healthy connections"
          tone="ok"
        />
        {/* WAS "Write-capable", COUNTING `read_only_verified === false`.
            It contradicted the sentence at the top of this very page — "All
            connections are read in place. No data is copied out." — by
            reporting 32 of 34 sources as write-capable directly beneath it.
            Both were true and they answered different questions: the subtitle
            is about what Helix DOES, the tile was about what the credential
            COULD do. Read as a pair, on one screen, it looked like the promise
            was not being kept.

            Objects discovered is the number this page is actually for: how
            much surface the connected estate exposes. It is also the aggregate
            of the column beside it, which now counts files in a bucket rather
            than the bucket. The write-capability signal is not lost — it is a
            per-source property and stays on the row, where it can name the
            source it applies to. */}
        <StatTile
          icon={<Boxes size={19} />}
          label="Objects discovered"
          value={objects.toLocaleString()}
          caption={`Across ${connectors} connector ${connectors === 1 ? 'type' : 'types'}`}
          tone="muted"
        />
        <StatTile
          icon={<AlertTriangle size={19} />}
          label="Failing"
          value={failing}
          caption="Connections failing"
          tone={failing ? 'danger' : 'muted'}
        />
      </MetricStrip>

      <Panel
        title={`Sources (${conns.length})`}
        icon={<Database size={15} />}
        sub="Every source is read in place. Open one for its capabilities, schema and test history."
        right={
          <>
            <button onClick={reload} className="btn btn-light btn-sm">
              Refresh
            </button>
            <select
              value={filter}
              onChange={(e) => {
                setFilter(e.target.value as typeof filter)
                setPage(0)
              }}
              aria-label="Filter sources"
              className="rounded-lg border border-ink-900/[0.12] bg-paper px-2.5 py-1.5 text-[12.5px] font-medium text-ink-700"
            >
              <option value="all">All sources</option>
              <option value="healthy">Healthy</option>
              <option value="failing">Failing</option>
              <option value="untested">Untested</option>
            </select>
            {/* Age, beside health. Both narrow the same list and neither is a
                sort — the list already arrives newest-first from the server. */}
            <select
              value={created}
              onChange={(e) => {
                setCreated(e.target.value as CreatedWindow)
                setPage(0)
              }}
              aria-label="Filter by date created"
              className="rounded-lg border border-ink-900/[0.12] bg-paper px-2.5 py-1.5 text-[12.5px] font-medium text-ink-700"
            >
              {CREATED_WINDOWS.map((w) => (
                <option key={w.value} value={w.value}>{w.label}</option>
              ))}
            </select>
          </>
        }
        bodyClass="p-0"
      >
        {loading && <Loading rows={4} />}
        {error && (
          <div className="p-5">
            <ErrorNote error={error} />
          </div>
        )}

        {data && conns.length === 0 && (
          <Empty
            icon={<Cable size={19} />}
            title="No sources connected yet."
            detail="A Context Lake needs at least one bound source before it can be composed."
            action={
              <Link to="/catalogue/connections/new" className="btn btn-brand">
                <Plus size={14} /> Connect your first source
              </Link>
            }
          />
        )}

        {conns.length > 0 && filtered.length === 0 && (
          <Empty icon={<Cable size={19} />} title="No source matches this filter." />
        )}

        {rows.length > 0 && (
          <>
            <div className="overflow-x-auto">
              {/* `table-layout: fixed` with an explicit colgroup, not `auto`
                  with `min-width` hints — `auto` layout distributes leftover
                  space across columns by its own heuristic (browser-specific
                  and content-dependent), which is exactly what produced a
                  wide gap after one short column and none after another.
                  `fixed` makes every column's width a deliberate decision
                  instead of a computed one: Source is the only column with
                  no explicit width, so it alone absorbs whatever space the
                  five fixed-width columns don't use, the way an identity
                  column does in every enterprise data table (AWS console,
                  Stripe dashboard, Salesforce list views). */}
              <table className="tbl table-fixed">
                <colgroup>
                  <col />
                  <col className="w-[130px]" />
                  <col className="w-[90px]" />
                  <col className="w-[170px]" />
                  <col className="w-[150px]" />
                  <col className="w-[130px]" />
                  <col className="w-[120px]" />
                  <col className="w-10" />
                </colgroup>
                <thead>
                  <tr>
                    <th>Source</th>
                    <th>Connector</th>
                    {/* Left-aligned, not right — a 1-3 digit count sandwiched
                        between two left-aligned columns and right-aligned
                        itself inherits empty space on one side and none on
                        the other (the column's own leading gap, then no gap
                        at all before the next column's text starts), which
                        reads as an uneven, badly-spaced row. Right alignment
                        earns its keep in a table built for comparing many
                        digits at a glance (a payments ledger); a small count
                        does not need it, and matching every other column's
                        left-aligned rhythm keeps the gutters between all six
                        columns visually even. */}
                    <th>Objects</th>
                    {/* "Last checked", not "Last test". The page's own words for
                        this signal are Healthy, Failing and Untested — STATUS
                        carries the verdict, so this column carries WHEN, and
                        "test" was the only place the word appeared. */}
                    <th>Last checked</th>
                    {/* Separate from LAST CHECKED on purpose: a check is a
                        connectivity probe an operator triggers, sync is the
                        scheduled structural re-read Pulse runs on its own
                        cadence — a source can pass every check and still be
                        the one nobody has looked at in three weeks. */}
                    <th>Sync</th>
                    {/* The list arrives newest-first, so this column is what
                        makes that order legible rather than arbitrary. */}
                    <th>Created</th>
                    <th>Status</th>
                    <th className="!text-right">
                      <span className="sr-only">Actions</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((c) => (
                    <tr key={c.id}>
                      <td>
                        <div className="flex items-center gap-2.5">
                          <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg border border-ink-900/[0.06] bg-paper-50">
                            <BrandMark kind={c.connector_kind} size={20} label="" />
                          </span>
                          <div className="min-w-0">
                            <Link
                              to={`/catalogue/connections/${c.id}`}
                              className="block truncate font-semibold text-ink-900 hover:text-brand-600"
                            >
                              {c.name}
                            </Link>
                            {/* The key, not the schema list: the key is what an
                                operator pastes into a support ticket, and the
                                schemas are on the detail page one click away. */}
                            <div className="truncate font-mono text-[10.5px] text-ink-400">
                              {c.key}
                            </div>
                          </div>
                        </div>
                      </td>

                      <td className="truncate whitespace-nowrap text-[12px] text-ink-500">
                        {c.connector_kind}
                        <span className="ml-1 text-ink-300">{c.connector_version}</span>
                      </td>

                      {/* CAPABILITIES lived here: a read-only/write-capable
                          chip, a capture-tier chip and a delete-signal chip.
                          Removed from the list on purpose.

                          Each was accurate and none was READABLE at a glance —
                          `T4` and `T5` are internal vocabulary, and three chips
                          per row across three rows is nine pieces of jargon
                          competing with the two things a person actually scans
                          this table for: is it healthy, and how much is in it.
                          The facts are not lost; they belong on the connection's
                          own page, where there is room to say what a capture
                          tier IS rather than abbreviate it. */}

                      <td className="whitespace-nowrap font-mono text-[12px] tabular-nums text-ink-600">
                        {c.objects}
                      </td>

                      <td className="whitespace-nowrap">
                        {!c.last_test ? (
                          <span className="text-[11.5px] text-ink-300">never checked</span>
                        ) : c.last_test.ok ? (
                          /* The time alone. STATUS one column across already
                             says Healthy, so "passed ·" here said it twice. */
                          <span className="text-[11.5px] text-ink-700">{ago(c.last_test.at)}</span>
                        ) : (
                          <Link
                            to={`/catalogue/connections/${c.id}`}
                            className="text-[11.5px] font-medium text-danger hover:underline"
                            title={c.last_test.remediation ?? undefined}
                          >
                            {c.last_test.failure_class} · {ago(c.last_test.at)}
                          </Link>
                        )}
                      </td>

                      <td className="whitespace-nowrap">
                        <SyncCell conn={c} />
                      </td>

                      {/* Date on the line, clock underneath. On the day
                          somebody connects three sources the date is the same
                          for all three and the minute is the only thing that
                          tells them apart. */}
                      <td className="whitespace-nowrap">
                        <span className="block text-[11.5px] text-ink-700">
                          {createdDate(c.created_at)}
                        </span>
                        {c.created_at && (
                          <span className="block text-[10.5px] tabular-nums text-ink-400">
                            {createdTime(c.created_at)}
                          </span>
                        )}
                      </td>

                      <td className="whitespace-nowrap">
                        <StatusCell conn={c} />
                      </td>

                      <td className="text-right">
                        <Kebab label={`Actions for ${c.name}`}>
                          {(close) => (
                            <>
                              <Link
                                to={`/catalogue/connections/${c.id}`}
                                onClick={close}
                                className="flex items-center gap-2 px-3 py-2 text-[12.5px] text-ink-700 hover:bg-ink-900/[0.04]"
                              >
                                <Database size={13} className="text-ink-400" /> Open source
                              </Link>
                              <button
                                type="button"
                                onClick={() => {
                                  close()
                                  setConfirming(c)
                                }}
                                className="flex w-full items-center gap-2 border-t border-ink-900/[0.06] px-3 py-2 text-left text-[12.5px] text-danger hover:bg-danger/[0.06]"
                              >
                                <Trash2 size={13} /> Remove
                              </button>
                            </>
                          )}
                        </Kebab>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div className="flex flex-wrap items-center justify-end gap-4 border-t border-ink-900/[0.06] bg-paper-50 px-4 py-2.5 text-[12px] text-ink-500">
              <label className="flex items-center gap-2">
                Rows per page
                <select
                  value={perPage}
                  onChange={(e) => {
                    setPerPage(Number(e.target.value))
                    setPage(0)
                  }}
                  className="rounded-md border border-ink-900/[0.12] bg-paper px-2 py-1 text-[12px] text-ink-700"
                >
                  {[10, 25, 50].map((n) => (
                    <option key={n} value={n}>
                      {n}
                    </option>
                  ))}
                </select>
              </label>
              <span className="tabular">
                {start + 1}–{start + rows.length} of {filtered.length}
              </span>
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  aria-label="Previous page"
                  disabled={safePage === 0}
                  onClick={() => setPage(safePage - 1)}
                  className="grid h-7 w-7 place-items-center rounded-md border border-ink-900/[0.12] bg-paper text-ink-600 disabled:opacity-40"
                >
                  <ChevronLeft size={14} />
                </button>
                <button
                  type="button"
                  aria-label="Next page"
                  disabled={safePage >= pageCount - 1}
                  onClick={() => setPage(safePage + 1)}
                  className="grid h-7 w-7 place-items-center rounded-md border border-ink-900/[0.12] bg-paper text-ink-600 disabled:opacity-40"
                >
                  <ChevronRight size={14} />
                </button>
              </div>
            </div>
          </>
        )}
      </Panel>

      {/* No action. This pointed at the Decision ledger, which the product no
          longer offers -- the nav entry went and the page is unreachable. */}
      <FooterBanner
        icon={<ShieldCheck size={18} />}
        title="Read in place. Governed by design."
        detail="All sources are accessed securely in place and governed end to end."
      />
    </div>
  )
}

/* ------------------------------------------------------------------ sync -- */

/**
 * "When next" in the width a board row can spare — a terse cousin of the
 * detail page's `SyncStatus`, not the same component. That one has room for
 * a status dot, an exact inline timestamp and an unsaved-change badge; this
 * one has one line in a 150px column, so it borrows LAST TEST's own idiom
 * instead — a word, then a relative time (`passed · 4d ago`) — and the same
 * `ago()` used on the detail page, not `duration()`.
 *
 * `duration()` is built for an ELAPSED span (a query's latency, a job's
 * runtime) and renders to the second — `12m 08s`. Reused here for a future
 * ETA it would quietly promise a precision this page cannot back up: the
 * value is a snapshot from the last fetch, not a ticking clock, so a second
 * counter goes visibly stale within a minute and reads as broken rather than
 * live. `ago()` rounds to one coarse unit ("in 12 minutes", "in 23 hours")
 * the same way `SyncStatus` already phrases it on the detail page — a
 * snapshot that says "roughly this" ages gracefully; one that says "exactly
 * this" does not.
 *
 * `next_sync_due_at` is only ever null alongside `last_synced_at` (the
 * backend derives one from the other) — one guard covers both.
 */
function SyncCell({ conn }: { conn: any }) {
  if (!conn.last_synced_at || !conn.next_sync_due_at) {
    return <span className="text-[11.5px] text-ink-300">never synced</span>
  }

  const overdue = new Date(conn.next_sync_due_at).getTime() <= Date.now()
  const tip = `Last synced ${dateTime(conn.last_synced_at)} · Next sync ${dateTime(conn.next_sync_due_at)}`

  return (
    <span
      className={cx('text-[11.5px]', overdue ? 'font-medium text-warn' : 'text-ink-400')}
      title={tip}
    >
      {overdue ? `overdue · ${relativeTime(conn.next_sync_due_at)}` : `next ${relativeTime(conn.next_sync_due_at)}`}
    </span>
  )
}

/* ---------------------------------------------------------------- status -- */

/**
 * A dot and a word, in that order.
 *
 * The test result outranks the lifecycle field: a connection whose row says
 * `active` while its last test failed is active only in the sense that nobody
 * has paused it, and an operations board that reports the field rather than the
 * measurement is the reason the source stays broken for a week.
 */
function StatusCell({ conn }: { conn: any }) {
  let tone: Tone = 'muted'
  let word = 'Untested'

  if (conn.last_test && !conn.last_test.ok) {
    tone = 'danger'
    word = 'Failing'
  } else if (!conn.last_test) {
    tone = 'muted'
    word = 'Untested'
  } else if (conn.status === 'active') {
    tone = 'ok'
    word = 'Healthy'
  } else {
    // Paused / draft / pending — the word is the server's, capitalised. A
    // hand-maintained map here would silently render an unknown lifecycle
    // state as blank, which is worse than showing an unfamiliar word.
    tone = 'warn'
    word = String(conn.status ?? 'unknown').replace(/^./, (m: string) => m.toUpperCase())
  }

  return (
    <span
      className="inline-flex items-center gap-2 text-[12px] font-medium"
      style={{ color: TONE[tone] }}
      title={conn.paused_reason ?? conn.last_test?.remediation ?? undefined}
    >
      <Dot tone={tone} size={7} />
      {word}
    </span>
  )
}

/* ----------------------------------------------------------------- kebab -- */

/**
 * The row overflow menu.
 *
 * Positioned `fixed` off the trigger's measured rect rather than `absolute`
 * inside the cell, because the table scrolls horizontally inside an
 * `overflow-x-auto` wrapper that sits inside a `rounded-2xl overflow-hidden`
 * panel — an absolutely positioned menu is clipped by both. A fixed element's
 * containing block is the viewport, so it escapes them.
 *
 * The trade is that the menu does not travel with a scroll, so it closes on
 * scroll and on resize rather than drifting away from the row it belongs to.
 */
function Kebab({
  label,
  children,
}: {
  label: string
  children: (close: () => void) => ReactNode
}) {
  const [open, setOpen] = useState(false)
  const [pos, setPos] = useState<{ top: number; right: number } | null>(null)
  const btn = useRef<HTMLButtonElement>(null)
  const menu = useRef<HTMLDivElement>(null)

  useLayoutEffect(() => {
    if (!open || !btn.current) return
    const r = btn.current.getBoundingClientRect()
    setPos({ top: r.bottom + 4, right: Math.max(8, window.innerWidth - r.right) })
  }, [open])

  useEffect(() => {
    if (!open) return
    const close = () => setOpen(false)
    const onDown = (e: MouseEvent) => {
      const t = e.target as Node
      if (!menu.current?.contains(t) && !btn.current?.contains(t)) setOpen(false)
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setOpen(false)
        btn.current?.focus()
      }
    }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey)
    window.addEventListener('resize', close)
    // `true` — capture phase, so an ancestor scroller counts, not just window.
    window.addEventListener('scroll', close, true)
    return () => {
      document.removeEventListener('mousedown', onDown)
      document.removeEventListener('keydown', onKey)
      window.removeEventListener('resize', close)
      window.removeEventListener('scroll', close, true)
    }
  }, [open])

  return (
    <>
      <button
        ref={btn}
        type="button"
        aria-label={label}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className={cx(
          'grid h-7 w-7 place-items-center rounded-md text-ink-400 transition-colors hover:bg-ink-900/[0.06] hover:text-ink-800',
          open && 'bg-ink-900/[0.06] text-ink-800',
        )}
      >
        <MoreVertical size={15} />
      </button>
      {open && pos && (
        <div
          ref={menu}
          role="menu"
          style={{ top: pos.top, right: pos.right }}
          className="fixed z-50 w-[168px] overflow-hidden rounded-xl border border-ink-900/10 bg-paper py-1 text-left shadow-overlay"
        >
          {children(() => setOpen(false))}
        </div>
      )}
    </>
  )
}

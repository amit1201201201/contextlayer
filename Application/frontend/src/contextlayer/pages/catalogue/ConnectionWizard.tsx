import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  Check,
  Copy,
  Database,
  FileText,
  History,
  Loader2,
  Radio,
  RefreshCw,
  Search,
  ShieldCheck,
  Zap,
} from 'lucide-react'
import { BrandMark, tint } from '../../components/BrandMark'
import { api, useApi, type HelixError } from '../../lib/api'
import { CredentialsStep } from './CredentialsStep'
import { Badge, Chip, ErrorNote, cx } from '../../components/ui'
import { PageHero, Panel, SelectFilter, Stepper } from '../../components/patterns'
import { CONNECTOR_CATALOGUE } from '../../lib/connectorCatalog'
import { CONNECTOR_SVG_ICONS } from '../../lib/connectorIcons'
import {
  CLASSIFICATION_HELP,
  ClassificationStatus,
  ClassificationWhy,
  sharedClassificationReasons,
} from './ClassificationEvidence'

//: SelectFilter is generic over `string`, so "no category selected" needs a
//: real string value rather than `null` to sit in its options list.
const ALL_CATEGORIES = '__all__'

/**
 * The guided connection wizard.
 *
 * **The Test step blocks.** You cannot proceed past it, and a failure does not
 * produce a red toast — it produces a diagnosis: the failure class, the
 * remediation for that specific class, and a copy-ready least-privilege grant
 * script. An auth failure and a permission failure look identical in a toast
 * and need opposite responses, which is exactly why the failure earns a panel
 * of its own rather than a notification that scrolls away.
 *
 * Discovery reads **structure only** — names, types and keys. Row counts and
 * sampled values are `profile`, a separate call at a separate elevation,
 * because a table named `layoff_candidates_2026` is a disclosure with zero rows
 * attached.
 *
 * **On the prose that used to be here.** Every step carried a paragraph
 * justifying its own existence, and the wizard read as an essay somebody had to
 * scroll past four times to connect a database. The justifications were correct
 * and they are preserved — in these comments and in `title=` tooltips on the
 * exact control they defend. What stays on screen is the hero's two lines, one
 * line per panel, and whatever the *server* said, which is the only text on
 * this page a reader cannot get anywhere else.
 */
type Step = 'source' | 'credentials' | 'test' | 'discover' | 'done'

const STEP_IDS: Step[] = ['source', 'credentials', 'test', 'discover']
const STEP_LABELS = ['Source', 'Credentials', 'Test', 'Discover']

/**
 * The sync-mode badge on a connector card.
 *
 * `freshness_label` arrives as `"polled · minutes to hours"` — a phrase, sized
 * for a detail page and far too long for the corner of a card in a three-wide
 * grid. The card takes the *mode* only and hangs the full phrase off a
 * tooltip, because the mode is what a reader compares connectors on and the
 * interval is what they check once they have chosen.
 *
 * The mode's first word is internal vocabulary — "polled" describes HOW the
 * platform reaches the source, not something a reader evaluating connectors
 * needs to know first. `MODES` translates each one to what the reader is
 * actually deciding between (does this update itself, or on a schedule?),
 * same instinct as the pulse-interval field's "Every hour" over "T4".
 *
 * Deliberately no "Live" shortcut for a T5 source: the platform refuses to mint
 * fake live badges, and a UI that rounds "daily snapshot" up to "live" would
 * undo that on the one screen where the choice is actually made.
 */
const MODES: Record<string, { label: string; Icon: typeof Zap }> = {
  live: { label: 'Live', Icon: Zap },
  polled: { label: 'Scheduled sync', Icon: RefreshCw },
  'daily snapshot': { label: 'Daily snapshot', Icon: History },
  'event-driven': { label: 'Event-driven', Icon: Radio },
}

function syncMode(connector: any): { label: string; full: string; Icon: typeof Zap } {
  const full: string = connector?.freshness_label ?? ''
  const head = full.split('·')[0]?.trim().toLowerCase()
  const mode = head ? MODES[head] : undefined
  if (mode) return { ...mode, full }
  if (!head) {
    // `freshness_label` is the primary path and should always be present
    // now that the backend sends it; `capture_tier` is flat on the catalogue
    // entry (never nested under a `.capabilities` key — that path never
    // existed), kept here only as a last-resort fallback so a connector that
    // somehow ships without a label still shows its raw tier code instead of
    // silently reading `undefined` and landing on "Unknown".
    return {
      label: connector?.capture_tier ?? 'Unknown',
      full: full || 'Not declared',
      Icon: RefreshCw,
    }
  }
  return { label: head.charAt(0).toUpperCase() + head.slice(1), full, Icon: RefreshCw }
}

export function ConnectionWizard() {
  const { data: catalogue } = useApi<any>(() => api.connectors(), [])
  const connectors: any[] = catalogue?.connectors ?? []

  const [step, setStep] = useState<Step>('source')
  const [kind, setKind] = useState<string | null>(null)
  const [search, setSearch] = useState('')
  const [activeCategory, setActiveCategory] = useState<string | null>(null)
  const [name, setName] = useState('')
  // Whatever the chosen connector's auth method declares — not a Postgres
  // URL and a schema list, which is what every connector used to be asked for.
  const [values, setValues] = useState<Record<string, any>>({})
  const [method, setMethod] = useState('')

  const [connectionId, setConnectionId] = useState<string | null>(null)
  const [testResult, setTestResult] = useState<any>(null)
  const [discovered, setDiscovered] = useState<any>(null)

  /** Reasons carried by EVERY discovered object.
   *
   * A discovery-level classification status is one fact about the tenant.
   * Printed per object it filled the evidence column with identical paragraphs
   * and buried the rule matches that actually differed between rows. State it
   * once above the table and suppress it inside the rows.
   *
   * Only when there is more than one object: with a single row "shared by all"
   * and "this row's reason" are the same thing, and hoisting it would move the
   * only explanation away from the only object.
   */
  const sharedWhy = useMemo(
    () => sharedClassificationReasons(discovered?.objects),
    [discovered],
  )
  const [error, setError] = useState<HelixError | null>(null)
  const [busy, setBusy] = useState(false)

  const chosen = connectors.find((c) => c.kind === kind)

  // Filtered client-side, over the static catalogue — the same 32-entry list
  // regardless of search, so a search for a connector that will never exist
  // on this deployment still shows it as "Planned" rather than as a false
  // "not found".
  const q = search.trim().toLowerCase()
  const visibleCategories = CONNECTOR_CATALOGUE.map((category) => ({
    ...category,
    connectors: category.connectors.filter(
      (entry) =>
        (!activeCategory || category.title === activeCategory) &&
        (!q || entry.name.toLowerCase().includes(q)),
    ),
  })).filter((category) => category.connectors.length > 0)

  async function createAndTest() {
    setBusy(true)
    setError(null)
    try {
      // The secret fields go to the vault; everything else is configuration.
      // Splitting them HERE, from what the connector declared, is what makes a
      // secretless method (a folder path, a managed identity) store no secret
      // at all rather than an empty envelope.
      const declared: any[] = chosen?.auth_methods?.find((m: any) => m.key === method)?.fields ?? []
      const secretNames = new Set(
        declared.filter((f) => f.type === 'secret').map((f) => f.name),
      )
      const config: Record<string, any> = {}
      const secret: Record<string, any> = {}
      for (const [k, v] of Object.entries(values)) {
        if (v === '' || v === undefined) continue
        ;(secretNames.has(k) ? secret : config)[k] = v
      }

      // A failed test leaves `connectionId` set — the row from the FIRST
      // attempt is still there, `:test` decided nothing about whether it
      // gets to exist. Re-submitting from "Change credentials" must correct
      // THAT row: `POST /connections` refuses a second row under the same
      // name, so calling it again here turned "fix the password" into a
      // name-collision error with no visible connection to fix.
      let id = connectionId
      if (id) {
        await api.updateConnection(id, {
          auth_method: method,
          config,
          ...(Object.keys(secret).length ? { secret } : {}),
        })
      } else {
        const created: any = await api.createConnection({
          name,
          connector_kind: kind!,
          auth_method: method,
          config,
          ...(Object.keys(secret).length ? { secret } : {}),
        } as any)
        id = created.id
        setConnectionId(id)
      }
      setStep('test')
      const t: any = await api.testConnection(id!)
      setTestResult(t)
    } catch (e) {
      setError(e as HelixError)
      setStep('credentials')
    } finally {
      setBusy(false)
    }
  }

  /** Discovery is a SEPARATE elevation from the test — structure, not values. */
  async function runDiscovery() {
    if (!connectionId) return
    setBusy(true)
    setError(null)
    try {
      setStep('discover')
      setDiscovered(await api.discoverConnection(connectionId))
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(false)
    }
  }

  /** Re-run the blocking test after fixing whatever it named. */
  async function retest() {
    if (!connectionId) return
    setBusy(true)
    setError(null)
    try {
      setTestResult(await api.testConnection(connectionId))
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(false)
    }
  }

  // `done` is not a rail position — it is every position passed. Clamping a
  // -1 findIndex to 0 would quietly redraw the rail as if we were back at step
  // one, so the terminal state resolves past the end instead.
  const stepIndex = step === 'done' ? STEP_LABELS.length : STEP_IDS.indexOf(step)

  return (
    <div className="space-y-5 animate-fade-up">
      <PageHero
        eyebrow="Context Connect"
        title="Connect a source"
        sub="Add a source system for Context Helix to read."
        motif="blocks"
        actions={
          <Link to="/catalogue/connections" className="btn btn-light">
            <ArrowLeft size={14} /> All connections
          </Link>
        }
      />

      <Stepper steps={STEP_LABELS} current={stepIndex} />

      {error && <ErrorNote error={error} />}

      {/* ---- 1 · Source ------------------------------------------------- */}
      {step === 'source' && (
        <>
          <Panel
            title="Choose a source type"
            icon={<Database size={15} />}
          >
            {/* Search plus a category FACET, not a category CLOUD. Thirteen
                values as chips is a tag wall — the pattern content sites use
                — and it cost two rows above the fold for what an enterprise
                console (AWS, Azure, Salesforce list views) puts in one
                compact dropdown beside the search box. This is that: a
                single-height toolbar, connectors visible immediately below
                it with no scroll and no wrap. */}
            <div className="mb-4 flex flex-col gap-2.5 sm:flex-row sm:items-center">
              <div className="relative w-full sm:max-w-sm">
                <Search size={14} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ink-300" />
                <input
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="Search connectors…"
                  className="field-input w-full !py-1.5 pl-8 !text-[12.5px]"
                />
              </div>
              <SelectFilter
                label="Category"
                value={activeCategory ?? ALL_CATEGORIES}
                onChange={(v) => setActiveCategory(v === ALL_CATEGORIES ? null : v)}
                options={[
                  { value: ALL_CATEGORIES, label: 'All categories' },
                  ...CONNECTOR_CATALOGUE.map((c) => ({ value: c.title, label: c.title })),
                ]}
              />
            </div>

            <div className="space-y-5">
              {visibleCategories.length === 0 && (
                <div className="rounded-xl border border-dashed border-ink-900/15 bg-paper-50 p-6 text-center text-[12.5px] text-ink-400">
                  No connectors match “{search}”.
                </div>
              )}
              {visibleCategories.map((category) => (
                <div key={category.title}>
                  <div className="mb-2 text-[12px] font-semibold uppercase tracking-wide text-ink-400">
                    {category.title}
                  </div>
                  <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                    {category.connectors.map((entry) => {
                      const live = entry.kind ? connectors.find((c) => c.kind === entry.kind) : undefined
                      if (live) {
                        const sync = syncMode(live)
                        // A registered connector can serve more than one
                        // catalogue tile (SQL Server and Azure SQL are one
                        // `kind`, selected apart only by which auth method a
                        // reader picks next) — `entry`'s own name/icon, not
                        // the shared registry entry's, is what keeps the two
                        // tiles visually distinct instead of both reading
                        // "SQL Server" once either is live.
                        const TileIcon = entry.icon ? CONNECTOR_SVG_ICONS[entry.icon] : undefined
                        return (
                          <button
                            key={entry.name}
                            onClick={() => {
                              // Picking a source tile always starts the
                              // credentials step over for whatever is
                              // clicked — including a DIFFERENT connector
                              // than a previous, since-abandoned attempt. A
                              // stale `connectionId` from that attempt must
                              // not survive the switch, or `createAndTest`
                              // would PATCH the wrong connector's row.
                              setConnectionId(null)
                              setTestResult(null)
                              setError(null)
                              setKind(live.kind)
                              setStep('credentials')
                            }}
                            className="tile tile-warm group flex cursor-pointer flex-col items-start p-4 text-left"
                          >
                            <div className="flex w-full items-start justify-between gap-2">
                              {/* The provider's own mark, on a wash of the
                                  provider's own colour — not a flat white box.
                                  Across a grid of connectors the brand colour
                                  is what the eye sorts by before it reads a
                                  word; a tinted tile carries that colour even
                                  where the mark itself is monochrome. */}
                              <span
                                className="grid h-11 w-11 shrink-0 place-items-center rounded-xl border p-2"
                                style={{
                                  background: tint(entry.color, 0.1),
                                  borderColor: tint(entry.color, 0.22),
                                }}
                              >
                                {TileIcon ? (
                                  <TileIcon
                                    {...({ variant: 'light' } as any)}
                                    width={24}
                                    height={24}
                                    aria-hidden
                                    focusable="false"
                                  />
                                ) : (
                                  <BrandMark kind={live.kind} size={26} variant="bare" label="" />
                                )}
                              </span>
                              <span
                                className="inline-flex shrink-0 items-center gap-1 rounded-full border border-ink-900/[0.08] bg-paper-50 px-2 py-1 text-[10.5px] font-medium text-ink-500"
                                title={sync.full}
                              >
                                <sync.Icon size={11} strokeWidth={2.25} className="text-ink-400" />
                                {sync.label}
                              </span>
                            </div>
                            <span className="mt-3.5 text-[14px] font-semibold text-ink-900">{entry.name}</span>
                            {/* What the SYSTEM is. A grid of sixty-seven marks
                                is only scannable by someone who already knows
                                every logo; the line is for everyone else. */}
                            {entry.blurb && (
                              <span className="mt-1 text-[11.5px] leading-relaxed text-ink-500">
                                {entry.blurb}
                              </span>
                            )}
                            {/* Plain icon + word, not a bordered pill — a card
                                already has one badge; a second row of boxed
                                chips reads as a form, not a feature list. */}
                            <span className="mt-2.5 flex flex-wrap items-center gap-x-3 gap-y-1">
                              {live.capabilities?.incremental && (
                                <span className="inline-flex items-center gap-1 text-[11.5px] text-ink-500">
                                  <Check size={12} className="text-ok" /> Incremental
                                </span>
                              )}
                              {live.capabilities?.pushdown && (
                                <span className="inline-flex items-center gap-1 text-[11.5px] text-ink-500">
                                  <Check size={12} className="text-ok" /> Pushdown
                                </span>
                              )}
                              {live.capabilities?.deletes_detectable === false && (
                                <span
                                  className="inline-flex items-center gap-1 text-[11.5px] text-ink-400"
                                  title="A watermark poll cannot see deletions. Declared honestly rather than discovered later as a lake that only ever grows."
                                >
                                  <AlertTriangle size={12} /> No delete detection
                                </span>
                              )}
                            </span>
                          </button>
                        )
                      }
                      // Not registered on this deployment: a disabled tile,
                      // never a click that leads to a wizard doomed to fail.
                      // Real vendor mark where thesvg has one — a wall of
                      // identical initials is what a "planned" grid looked
                      // like before; the mark is what a reader actually
                      // recognises a source by. A colored initial remains
                      // the fallback for the handful thesvg doesn't carry
                      // (SFTP, Dataverse, NetSuite, ServiceNow, ...).
                      const Icon = entry.icon ? CONNECTOR_SVG_ICONS[entry.icon] : undefined
                      return (
                        <div
                          key={entry.name}
                          aria-disabled="true"
                          title="Not yet available on this deployment"
                          className="flex cursor-not-allowed flex-col items-start rounded-2xl border border-dashed border-ink-900/[0.10] bg-paper-50/60 p-4"
                        >
                          <div className="flex w-full items-start justify-between gap-2">
                            {Icon ? (
                              <span
                                className="grid h-11 w-11 shrink-0 place-items-center rounded-xl border p-2 opacity-50"
                                style={{
                                  background: tint(entry.color, 0.06),
                                  borderColor: tint(entry.color, 0.16),
                                }}
                              >
                                <Icon
                                  {...({ variant: 'light' } as any)}
                                  width={24}
                                  height={24}
                                  aria-hidden
                                  focusable="false"
                                />
                              </span>
                            ) : (
                              <span
                                className="grid h-11 w-11 shrink-0 place-items-center rounded-xl text-[13px] font-semibold text-white opacity-50"
                                style={{ backgroundColor: entry.color }}
                              >
                                {entry.name.charAt(0)}
                              </span>
                            )}
                            <Badge tone="muted">Planned</Badge>
                          </div>
                          <span className="mt-3.5 text-[14px] font-semibold text-ink-500">{entry.name}</span>
                          {/* The planned tile carries the line too. Knowing
                              what a source IS is exactly how somebody decides
                              whether its absence matters to them. */}
                          {entry.blurb && (
                            <span className="mt-1 text-[11.5px] leading-relaxed text-ink-400">
                              {entry.blurb}
                            </span>
                          )}
                        </div>
                      )
                    })}
                  </div>
                </div>
              ))}
            </div>
          </Panel>

          {/* Documents get a card of their own rather than a seventh tile in the
              grid. "Where do my PDFs go?" is the question this page is asked
              most, and the answer is a connector nobody recognises as the
              answer from its name alone. */}
          <div className="flex flex-wrap items-start gap-4 rounded-2xl border border-ink-900/[0.07] bg-paper p-5">
            <span className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-brand-50 text-link">
              <FileText size={17} />
            </span>
            <div className="min-w-[260px] flex-1">
              <div className="text-[13px] font-semibold text-ink-900">
                Documents and unstructured files
              </div>
              <p className="mt-1 text-[12.5px] leading-relaxed text-ink-600">
                Document ingest shares this wizard — choose{' '}
                <strong className="font-semibold text-ink-800">Local Files &amp; Folders</strong>,
                then upload from this machine or name a folder the server already sees.
                <br />
                {/* A mounted share is read in place, so the upload cap does not
                    apply to it — the distinction that decides which of the two
                    routes a reader should take, hence the second line. */}
                A mounted share is read in place: nothing is copied and no upload limit applies.
              </p>
            </div>
          </div>
        </>
      )}

      {/* ---- 2 · Credentials --------------------------------------------- */}
      {step === 'credentials' && chosen && (
        <CredentialsStep
          connector={chosen}
          name={name}
          onName={setName}
          values={values}
          onValues={setValues}
          method={method}
          onMethod={setMethod}
          busy={busy}
          error={error}
          onBack={() => setStep('source')}
          onSubmit={createAndTest}
        />
      )}

      {/* ---- 3 · Test (BLOCKING) ----------------------------------------- */}
      {step === 'test' && (
        <Panel
          title="Connection test"
          icon={<ShieldCheck size={15} />}
          sub="This step blocks. Read-only is measured, not assumed."
        >
          {busy && !testResult && (
            <div className="flex items-center gap-3 py-6 text-[13px] text-ink-500">
              <Loader2 size={16} className="animate-spin text-link" />
              Reaching the source…
            </div>
          )}

          {testResult && testResult.ok && (
            <>
              <div className="flex flex-wrap items-center gap-3 rounded-xl border border-ok/25 bg-ok/[0.05] px-4 py-3">
                <Check size={17} className="text-ok" />
                <span className="text-[13.5px] font-semibold text-ink-900">Connected.</span>
                <span className="font-mono text-[11.5px] text-ink-500">{testResult.detail}</span>
              </div>

              <div className="mt-4 grid gap-3 sm:grid-cols-2">
                {/* Read-only is established by attempting a write inside a
                    transaction that is rolled back, never inferred from the
                    connection string. The measurement is the whole point: a
                    role's GRANT is the only thing that makes a connection
                    read-only, and our intention to issue only SELECTs is not
                    a control. The tile states the verdict; the tooltip carries
                    the method for anyone who doubts it. */}
                <div
                  className={cx(
                    'rounded-xl border p-4',
                    testResult.read_only_verified
                      ? 'border-ok/25 bg-ok/[0.04]'
                      : 'border-warn/30 bg-warn/[0.05]',
                  )}
                  title={
                    testResult.read_only_verified
                      ? 'A write was attempted inside a transaction and the source refused it.'
                      : 'A write was attempted inside a transaction and succeeded. Tighten the GRANT on the technical user using the least-privilege script on the connection page.'
                  }
                >
                  <div className="text-[10.5px] font-semibold uppercase tracking-[0.1em] text-ink-400">
                    Read-only
                  </div>
                  <div className="mt-1 text-[14px] font-semibold text-ink-900">
                    {testResult.read_only_verified ? 'Verified' : 'This connection can write'}
                  </div>
                  <div className="mt-1 text-[11.5px] text-ink-500">
                    {testResult.read_only_verified
                      ? 'A write was attempted and refused.'
                      : 'A write was attempted and succeeded. Tighten the GRANT.'}
                  </div>
                </div>
                <div className="rounded-xl border border-ink-900/[0.07] bg-paper p-4">
                  <div className="text-[10.5px] font-semibold uppercase tracking-[0.1em] text-ink-400">
                    Permitted operations
                  </div>
                  <div className="mt-2 flex flex-wrap gap-1.5">
                    {(testResult.permitted_operations ?? []).map((o: string) => (
                      <Chip key={o} variant={o === 'write' ? 'light' : 'brand'}>
                        {o}
                      </Chip>
                    ))}
                  </div>
                </div>
              </div>

              <div className="mt-5">
                <button className="btn btn-brand" onClick={runDiscovery} disabled={busy}>
                  <Search size={14} /> Discover structure
                </button>
              </div>
            </>
          )}

          {testResult && !testResult.ok && (
            <div className="space-y-4">
              <div className="rounded-xl border border-danger/30 bg-danger/[0.05] p-4">
                <div className="flex items-center gap-2.5">
                  <AlertTriangle size={17} className="text-danger" />
                  <span className="text-[13.5px] font-semibold text-ink-900">
                    Could not connect
                  </span>
                  <Badge tone="danger">{testResult.failure_class}</Badge>
                </div>
                {/* Server prose, kept in full: it is the remediation for THIS
                    failure class and the reason the failure gets a panel
                    instead of a toast. */}
                <p className="mt-2.5 text-[12.5px] leading-relaxed text-ink-700">
                  {testResult.remediation}
                </p>
                {testResult.detail && (
                  <pre className="mt-3 overflow-x-auto rounded-lg bg-ink-900/[0.04] p-3 font-mono text-[11px] leading-relaxed text-ink-600">
                    {testResult.detail}
                  </pre>
                )}
              </div>

              {testResult.grant_script && <GrantScript script={testResult.grant_script} />}

              <div className="flex items-center gap-3">
                <button className="btn btn-light" onClick={() => setStep('credentials')}>
                  <ArrowLeft size={14} /> Change credentials
                </button>
                <button className="btn btn-brand" onClick={retest} disabled={busy}>
                  {busy ? <Loader2 size={14} className="animate-spin" /> : null} Test again
                </button>
              </div>
            </div>
          )}
        </Panel>
      )}

      {/* ---- 4 · Discover ------------------------------------------------ */}
      {step === 'discover' && (
        <Panel
          title="Discovered structure"
          icon={<Search size={15} />}
          sub="Names, types and keys only. Row counts and samples need a separate elevation."
          right={
            discovered ? (
              <div className="flex flex-wrap items-center gap-2">
                {/* `items`, not `discovered`. The latter counts catalogue rows,
                    and for a bucket one row is a FOLDER holding the files — so
                    this badge said "1 object(s)" over a container of six, next
                    to a connections board that (now) says 6. The server counts
                    it once and both surfaces read the same number. */}
                <Badge tone="ok">
                  {discovered.items ?? discovered.discovered} object(s)
                </Badge>
                {discovered.inferred_prefixes?.length > 0 && (
                  <Chip title="Measured: the longest prefix that more than 60% of discovered objects actually carry. Nothing is stripped when no prefix clears the bar.">
                    prefix: {discovered.inferred_prefixes.join(', ')}
                  </Chip>
                )}
              </div>
            ) : undefined
          }
        >
          {busy && (
            <div className="flex items-center gap-3 py-6 text-[13px] text-ink-500">
              <Loader2 size={16} className="animate-spin text-link" />
              Reading information_schema…
            </div>
          )}

          {discovered && (
            <>
              {/* An empty discovery almost always means the technical user lacks
                  metadata grants rather than that the source is empty — which is
                  why this is a warning and not a success message. That sentence
                  used to sit under the warning and doubled its height; it is a
                  diagnosis for the rare reader who needs it, so it hangs off the
                  tooltip and the server's own warning stands alone. */}
              {discovered.warning && (
                <div
                  className="mb-4 rounded-xl border border-warn/30 bg-warn/[0.06] px-4 py-3 text-[12.5px] leading-relaxed text-ink-700"
                  title="An empty discovery almost always means the technical user lacks metadata grants rather than that the source is empty."
                >
                  {discovered.warning}
                </div>
              )}

              <ClassificationStatus reasons={sharedWhy} />
              <div className="overflow-x-auto">
                <table className="tbl">
                  <thead>
                    <tr>
                      <th>Object</th>
                      <th className="!text-right">Fields</th>
                      <th title={CLASSIFICATION_HELP}>Sensitivity suggestion</th>
                      <th title="Matched tenant rule. Hover a value for the full evidence.">Rule match</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(discovered.objects ?? []).map((o: any) => (
                      <tr key={o.id}>
                        <td>
                          <span className="font-medium text-ink-900">{o.name}</span>
                          {o.schema && (
                            <span className="ml-1.5 font-mono text-[10.5px] text-ink-300">
                              {o.schema}
                            </span>
                          )}
                          {/* ONE FILE, READ TWO WAYS — say so, or the catalogue
                              shows 8 rows for 6 files and the honest reading is
                              that something duplicated them. A workbook that has
                              a header row is discovered as a TABLE (queryable,
                              joinable) and as a DOCUMENT (citable), because both
                              are ordinary questions to ask of the same sheet. */}
                          {o.paired_with && (
                            <div className="mt-0.5 text-[10.5px] text-ink-400">
                              {o.kind === 'table' || o.kind === 'view'
                                ? `the table in ${o.paired_with}`
                                : `also catalogued as ${o.paired_with}`}
                            </div>
                          )}
                        </td>
                        {/* A document has no columns. The files connector
                            describes one with a handful of metadata fields, and
                            calling those "columns" on a PDF invites somebody to
                            go looking for a schema that does not exist.

                            A CONTAINER IS THE EXCEPTION, and it was being swept
                            up by that rule: `prefix` and `folder` rows carry the
                            FILES in `columns`, so blanking them printed "—" on
                            the one row whose number the reader actually wanted.
                            Labelled, because 6 under a "Fields" heading would
                            just be the original confusion in a smaller box. */}
                        <td className="text-right font-mono text-[12px] text-ink-600">
                          {o.kind === 'table' || o.kind === 'view' ? (
                            o.columns
                          ) : o.kind === 'prefix' || o.kind === 'folder' ? (
                            <span title="Files inside this container">{o.columns} files</span>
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
                          {/* Grouped by REASON, not listed per column. One rule
                              firing on four fields used to print four
                              near-identical sentences, and the repetition
                              buried the one thing that differed between rows. */}
                          <ClassificationWhy evidence={o.evidence} shared={sharedWhy} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              <div className="mt-5 flex items-center gap-3">
                <Link to="/lakes" className="btn btn-brand">
                  Build a lake from this <ArrowRight size={14} />
                </Link>
                <Link to="/catalogue/connections" className="btn btn-light">
                  Back to connections
                </Link>
              </div>
            </>
          )}
        </Panel>
      )}
    </div>
  )
}

/**
 * The least-privilege grant script.
 *
 * It rides on a *failure* so the fix is one copy away, and it always includes
 * `ALTER DEFAULT PRIVILEGES` — the line teams omit, without which the grant is
 * point-in-time: the role reads today's tables and silently misses every table
 * created afterwards. That surfaces months later as "new tables stopped
 * appearing" and is close to undiagnosable from the symptom.
 */
function GrantScript({ script }: { script: string }) {
  const [copied, setCopied] = useState(false)
  useEffect(() => {
    if (!copied) return
    const t = window.setTimeout(() => setCopied(false), 1800)
    return () => window.clearTimeout(t)
  }, [copied])

  return (
    <div className="overflow-hidden rounded-xl border border-ink-900/[0.10] bg-paper">
      <div className="flex items-center justify-between border-b border-ink-900/[0.07] bg-paper-50 px-4 py-2.5">
        <span className="text-[12px] font-semibold text-ink-900">Least-privilege grant script</span>
        <button
          onClick={() => {
            void navigator.clipboard.writeText(script)
            setCopied(true)
          }}
          className="btn btn-light !px-2.5 !py-1 !text-[11px]"
        >
          {copied ? <Check size={12} /> : <Copy size={12} />}
          {copied ? 'Copied' : 'Copy'}
        </button>
      </div>
      <pre className="max-h-[300px] overflow-auto p-4 font-mono text-[11px] leading-relaxed text-ink-700">
        {script}
      </pre>
    </div>
  )
}

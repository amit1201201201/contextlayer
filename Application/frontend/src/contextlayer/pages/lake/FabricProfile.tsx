import { useEffect, useMemo, useState } from 'react'
import {
  Activity,
  BarChart3,
  Braces,
  CheckCircle2,
  Fingerprint,
  Gauge,
  Hash,
  Key,
  Loader2,
  RefreshCw,
  Rows3,
  Ruler,
  ShieldAlert,
  Sigma,
  Table2,
  Type,
} from 'lucide-react'

import { api } from '../../lib/api'
import { Chip, Empty, Loading, Segmented, cx } from '../../components/ui'
import {
  InsightNote,
  Meter,
  MetricStrip,
  Panel,
  StatTile,
} from '../../components/patterns'
import {
  ChartFrame,
  CompletenessPip,
  Histogram,
  HBars,
  ProportionBar,
  QuantileStrip,
  VIZ,
  compact,
} from '../../components/charts'

/**
 * The Profile lens — what is actually IN the column, not what it is declared as.
 *
 * Discovery answers *what columns exist*. This answers every question a data
 * engineer opens a profiler to ask, from the rows themselves: is it populated,
 * is it unique, what does a value look like, what is the spread, is it a key,
 * is it constant, is it an enumeration somebody forgot to declare.
 *
 * ── Why the findings lead ─────────────────────────────────────────────────
 * A profiler that opens on a grid of forty numbers makes the reader do the
 * analysis. Every statistic here is also evaluated into a **finding** — a
 * candidate key, a constant column, a sparse column, blanks masquerading as
 * nulls, an undeclared enumeration, a pattern with a residue — and the findings
 * are the first thing on the screen. The numbers are underneath, for the reader
 * who wants to check the finding rather than take it.
 *
 * ── Why there is no quality grade ─────────────────────────────────────────
 * There is no "data quality: B+". A letter cannot be acted on, cannot be
 * disputed and cannot be reproduced. Completeness and uniqueness are both
 * counted, both explainable in one sentence, and both name the column
 * responsible.
 */

type ProfileState =
  | { status: 'idle' }
  | { status: 'running' }
  | { status: 'done'; profile: any; cached: boolean; profiledAt: string | null }
  | { status: 'unavailable'; reason: string }
  | { status: 'error'; reason: string }

const FAMILY_ICON: Record<string, typeof Type> = {
  text: Type,
  numeric: Hash,
  temporal: Activity,
  boolean: CheckCircle2,
  opaque: Braces,
  other: Braces,
}

export function ProfileLens({
  object,
  onProfiled,
}: {
  object: {
    id: string
    connection_id: string
    connection_name: string
    name: string
    schema?: string | null
    kind: string
  } | null
  onProfiled?: (objectId: string, profile: any) => void
}) {
  const [state, setState] = useState<ProfileState>({ status: 'idle' })
  const [view, setView] = useState<'columns' | 'rows'>('columns')
  const [q, setQ] = useState('')

  const key = object ? `${object.connection_id}:${object.id}` : ''

  /**
   * On arrival, ask for a CACHED profile only. A page load must not launch a
   * scan of somebody's production table — the run is a button, and the button
   * says what it will do.
   */
  useEffect(() => {
    if (!object) return
    let live = true
    setState({ status: 'idle' })
    api
      .objectProfile(object.connection_id, object.id)
      .then((r: any) => {
        if (!live) return
        if (r?.profile) {
          setState({
            status: 'done',
            profile: r.profile,
            cached: true,
            profiledAt: r.profiled_at ?? null,
          })
          onProfiled?.(object.id, r.profile)
        }
      })
      .catch(() => {})
    return () => {
      live = false
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])

  async function run(refresh = false) {
    if (!object) return
    setState({ status: 'running' })
    try {
      const r: any = await api.profileObject(object.connection_id, object.id, { refresh })
      if (r?.not_applicable) return setState({ status: 'unavailable', reason: r.not_applicable })
      if (r?.error) return setState({ status: 'error', reason: r.error })
      if (!r?.profile) return setState({ status: 'unavailable', reason: 'No profile was produced.' })
      setState({
        status: 'done',
        profile: r.profile,
        cached: !!r.cached,
        profiledAt: r.profiled_at ?? null,
      })
      onProfiled?.(object.id, r.profile)
    } catch (e: any) {
      setState({ status: 'error', reason: e?.message ?? 'The profile run failed.' })
    }
  }

  if (!object) {
    return (
      <Panel title="Profile" icon={<Gauge size={15} />}>
        <Empty title="Pick an object on the Schema lens first." />
      </Panel>
    )
  }

  const profilable = ['table', 'view', 'materialized_view'].includes(object.kind)
  const profile = state.status === 'done' ? state.profile : null
  const columns: any[] = profile?.columns ?? []

  const filtered = useMemo(() => {
    const n = q.trim().toLowerCase()
    return n ? columns.filter((c) => c.name.toLowerCase().includes(n)) : columns
  }, [columns, q])


  return (
    <div className="space-y-4">
      {/* ---- the run bar ------------------------------------------- */}
      <div className="surface-card flex flex-wrap items-center gap-3 px-4 py-3">
        <span className="grad-flare sheen relative grid h-9 w-9 shrink-0 place-items-center rounded-xl text-white">
          <Gauge size={16} />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-[13.5px] font-semibold text-ink-900">
              {object.schema ? `${object.schema}.` : ''}
              {object.name}
            </span>
            <Chip variant="hollow">{object.kind}</Chip>
            {state.status === 'done' && state.cached && (
              <Chip variant="light" title="Served from a profile somebody already paid for.">
                cached
              </Chip>
            )}
          </div>
          <div className="mt-0.5 text-[11.5px] text-ink-500">
            {state.status === 'done'
              ? `${profile.row_count.toLocaleString()} row(s) scanned across ${profile.column_count} column(s) in ${profile.elapsed_ms ?? '—'}ms.`
              : profilable
                ? 'Reads this table’s rows and computes per-column statistics. Ledgered.'
                : 'Column statistics apply to tables and views.'}
          </div>
        </div>
        {profilable && (
          <button
            className="btn btn-brand !px-3.5 !py-2 !text-[12.5px]"
            disabled={state.status === 'running'}
            onClick={() => run(state.status === 'done')}
          >
            {state.status === 'running' ? (
              <Loader2 size={14} className="animate-spin" />
            ) : state.status === 'done' ? (
              <RefreshCw size={14} />
            ) : (
              <Gauge size={14} />
            )}
            {state.status === 'running'
              ? 'Reading rows…'
              : state.status === 'done'
                ? 'Re-profile'
                : 'Profile this table'}
          </button>
        )}
      </div>

      {state.status === 'running' && <Loading rows={4} />}

      {state.status === 'unavailable' && (
        <InsightNote tone="muted" icon={<ShieldAlert size={14} />}>
          {state.reason}
        </InsightNote>
      )}
      {state.status === 'error' && (
        <InsightNote tone="warn" icon={<ShieldAlert size={14} />}>
          The profile run failed and the reason is reported rather than swallowed —{' '}
          <span className="font-mono text-[11.5px]">{state.reason}</span>
        </InsightNote>
      )}

      {state.status === 'idle' && profilable && (
        <Panel title="Not profiled yet" icon={<Gauge size={15} />}>
          <Empty
            icon={<Gauge size={19} />}
            title="This table has never been profiled in this session."
            action={
              <button className="btn btn-brand" onClick={() => run(false)}>
                <Gauge size={14} /> Profile this table
              </button>
            }
          />
        </Panel>
      )}

      {/* ---- the answer -------------------------------------------- */}
      {profile && (
        <>
          <MetricStrip>
            <StatTile
              icon={<Rows3 size={18} />}
              label="Total rows"
              value={profile.row_count.toLocaleString()}
              caption="Counted in full, never sampled"
            />
            {/* COLUMNS AS ITS OWN NUMBER. It was a caption under the row
                count, which made the shape of the table something you read
                rather than something you saw. */}
            <StatTile
              icon={<Table2 size={18} />}
              label="Total columns"
              value={profile.column_count.toLocaleString()}
              caption="Every column in the scan"
            />
            <StatTile
              icon={<CheckCircle2 size={18} />}
              label="Mean completeness"
              value={
                profile.quality?.completeness != null
                  ? `${Math.round(profile.quality.completeness * 100)}%`
                  : '—'
              }
              tone={
                (profile.quality?.completeness ?? 0) >= 0.99
                  ? 'ok'
                  : (profile.quality?.completeness ?? 0) >= 0.8
                    ? 'brand'
                    : 'warn'
              }
              caption="Populated cells over all cells"
            />
          </MetricStrip>

          <div className="surface-card flex flex-wrap items-center gap-3 px-3 py-2.5">
            <input
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder="Filter columns…"
              className="input-search !pl-3 min-w-[180px] flex-1 sm:max-w-[280px]"
              aria-label="Filter columns"
            />
            <Segmented
              className="ml-auto"
              size="sm"
              ariaLabel="Profile view"
              value={view}
              onChange={setView}
              options={[
                { value: 'columns', label: 'Column profiles' },
                { value: 'rows', label: `Sample rows · ${profile.sample_rows?.length ?? 0}` },
              ]}
            />
          </div>

          {view === 'columns' && (
            <div className="grid items-start gap-3 xl:grid-cols-2">
              {filtered.map((c) => (
                <ColumnProfile key={c.name} col={c} rows={profile.row_count} />
              ))}
              {filtered.length === 0 && (
                <Panel title="No column matches">
                  <Empty title="Nothing matches that filter." />
                </Panel>
              )}
            </div>
          )}

          {view === 'rows' && <SampleRows rows={profile.sample_rows ?? []} columns={columns} />}
        </>
      )}
    </div>
  )
}

/* ------------------------------------------------------------- one column -- */

/**
 * One column, as a card that ranks its own facts.
 *
 * The layout is deliberately the same for every family so a reader scanning
 * twenty cards is not re-learning the composition each time: identity and
 * completeness on the top line, the family-specific evidence in the middle
 * (a distribution for numbers, top values for text), and the findings at the
 * foot where they read as conclusions rather than as decoration.
 */
function ColumnProfile({ col: c, rows }: { col: any; rows: number }) {
  const Icon = FAMILY_ICON[c.family] ?? Braces
  const nonnull = rows - (c.null_count ?? 0)
  const uniquePct = c.distinct_fraction != null ? Math.round(c.distinct_fraction * 100) : null

  return (
    <article className="surface-card overflow-hidden">
      <div className="flex items-start gap-3 border-b border-ink-900/[0.06] px-4 py-3">
        <span
          className={cx(
            'grid h-8 w-8 shrink-0 place-items-center rounded-lg ring-1 ring-inset',
            'bg-ink-900/[0.035] text-ink-500 ring-ink-900/[0.05]',
          )}
        >
          <Icon size={14} />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="truncate font-mono text-[13px] font-semibold text-ink-900">
              {c.name}
            </span>
            <span className="font-mono text-[10.5px] text-ink-400">{c.type}</span>
          </div>
          <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-ink-500">
            <span title={`${nonnull.toLocaleString()} of ${rows.toLocaleString()} rows populated`}>
              {c.null_count ? `${c.null_count.toLocaleString()} null` : 'no nulls'}
            </span>
            {c.distinct_count != null && (
              <span title="Distinct values among the populated rows.">
                <strong className="font-semibold text-ink-700">
                  {c.distinct_count.toLocaleString()}
                </strong>{' '}
                distinct{uniquePct != null ? ` · ${uniquePct}%` : ''}
              </span>
            )}
          </div>
        </div>
        <CompletenessPip value={c.completeness ?? 0} />
      </div>

      <div className="space-y-3 px-4 py-3">
        {/* An all-null column has no distribution, no extrema and no values.
            Rendering the family blocks anyway left a card of white space that
            read as a component that had failed to load. */}
        {nonnull === 0 ? (
          <div className="rounded-lg border border-dashed border-ink-900/[0.12] bg-paper-50 px-3.5 py-4 text-center">
            <div className="text-[12px] font-semibold text-ink-700">Nothing to profile</div>
            <p className="mt-1 text-[11.5px] leading-relaxed text-ink-500">
              All {rows.toLocaleString()} row(s) are null, so this column has no distribution,
              no extrema and no values to sample.
            </p>
          </div>
        ) : null}

        {/* ---- numeric: the five-number summary and the shape -------- */}
        {nonnull > 0 && c.family === 'numeric' && c.min != null && (
          <>
            <QuantileStrip
              min={c.min}
              p25={c.p25}
              p50={c.p50}
              p75={c.p75}
              max={c.max}
              mean={c.mean}
            />
            <div className="grid grid-cols-4 gap-2">
              <Figure label="Mean" value={fmtNum(c.mean)} />
              <Figure label="Std dev" value={fmtNum(c.stddev)} />
              <Figure label="Zeros" value={c.zero_count ?? 0} />
              <Figure label="Negative" value={c.negative_count ?? 0} />
            </div>
          </>
        )}

        {nonnull > 0 && c.histogram?.buckets?.length > 0 && (
          <div>
            <div className="mb-1 flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-[0.09em] text-ink-400">
              <BarChart3 size={11} /> Distribution
            </div>
            <Histogram
              buckets={c.histogram.buckets}
              height={70}
              minLabel={c.histogram.min_label}
              maxLabel={c.histogram.max_label}
              format={(n) =>
                c.histogram.family === 'temporal'
                  ? new Date(n * 1000).toLocaleDateString()
                  : compact(n)
              }
            />
          </div>
        )}

        {/* ---- temporal: the span ----------------------------------- */}
        {nonnull > 0 && c.family === 'temporal' && c.min && (
          <div className="grid grid-cols-2 gap-2">
            <Figure label="Earliest" value={String(c.min).slice(0, 19)} mono />
            <Figure label="Latest" value={String(c.max).slice(0, 19)} mono />
          </div>
        )}

        {/* ---- boolean: the split ----------------------------------- */}
        {nonnull > 0 && c.family === 'boolean' && (
          <div>
            <ProportionBar
              height={9}
              parts={[
                { label: 'true', value: c.true_count ?? 0, color: VIZ.accent },
                { label: 'false', value: c.false_count ?? 0, color: VIZ.series[4] },
              ]}
            />
            <div className="mt-1.5 flex items-center justify-between text-[11px] text-ink-500">
              <span>
                <strong className="text-ink-800">{c.true_count ?? 0}</strong> true
              </span>
              <span>
                <strong className="text-ink-800">{c.false_count ?? 0}</strong> false
              </span>
            </div>
          </div>
        )}

        {/* ---- text: lengths and pattern coverage -------------------- */}
        {nonnull > 0 && c.family === 'text' && (
          <div className="grid grid-cols-3 gap-2">
            <Figure label="Min length" value={c.min_length ?? '—'} />
            <Figure label="Avg length" value={fmtNum(c.avg_length)} />
            <Figure label="Max length" value={c.max_length ?? '—'} />
          </div>
        )}

        {nonnull > 0 && c.patterns && Object.keys(c.patterns).length > 0 && (
          <div>
            <div className="mb-1.5 flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-[0.09em] text-ink-400">
              <Fingerprint size={11} /> Pattern coverage
            </div>
            <div className="space-y-1">
              {Object.entries(c.patterns)
                .sort((a: any, b: any) => b[1].fraction - a[1].fraction)
                .slice(0, 4)
                .map(([label, p]: any) => (
                  <Meter
                    key={label}
                    label={label.replace(/_/g, ' ')}
                    right={`${Math.round(p.fraction * 100)}%`}
                    value={p.count}
                    max={Math.max(1, nonnull)}
                    tone={p.fraction >= 0.99 ? 'ok' : 'brand'}
                  />
                ))}
            </div>
          </div>
        )}

        {/* ---- what the values actually are ------------------------- */}
        {nonnull > 0 && c.top_values?.length > 0 && (
          <div>
            <div className="mb-1.5 flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-[0.09em] text-ink-400">
              <Sigma size={11} /> Most frequent values
            </div>
            <HBars
              data={c.top_values.slice(0, 6).map((v: any) => ({
                label: v.value === null || v.value === '' ? '(blank)' : String(v.value),
                value: v.count,
                title: `${v.value} — ${v.count} row(s), ${Math.round((v.count / Math.max(1, nonnull)) * 100)}% of populated`,
              }))}
              labelWidth={132}
              barHeight={16}
              gap={5}
              valueFormat={(n) => `${n}`}
            />
          </div>
        )}

        {nonnull > 0 && c.family === 'opaque' && (
          <div className="text-[11.5px] leading-relaxed text-ink-400">
            A {c.type} column is profiled for completeness only — aggregates over it would
            either refuse or return something that is not a statistic.
          </div>
        )}
      </div>

      {c.flags?.length > 0 && (
        <div className="grad-steel-r flex flex-wrap gap-1.5 border-t border-ink-900/[0.06] px-4 py-2.5">
          {c.flags.map((f: any, i: number) => (
            <span
              key={i}
              title={f.note}
              className={cx(
                'inline-flex items-center gap-1 rounded-md px-1.5 py-[3px] text-[10.5px] font-medium',
                f.tone === 'ok'
                  ? 'bg-ok/10 text-ok'
                  : f.tone === 'danger'
                    ? 'bg-danger/10 text-danger'
                    : f.tone === 'info'
                      ? 'bg-brand-50 text-link'
                      : 'bg-warn/10 text-warn',
              )}
            >
              {f.kind === 'unique' && <Key size={9} />}
              {f.kind === 'enumerated' && <Ruler size={9} />}
              {String(f.kind).replace(/_/g, ' ')}
            </span>
          ))}
        </div>
      )}
    </article>
  )
}

function Figure({ label, value, mono }: { label: string; value: any; mono?: boolean }) {
  return (
    <div className="rounded-lg bg-paper-50 px-2.5 py-2">
      <div className="text-[9.5px] font-semibold uppercase tracking-[0.09em] text-ink-400">
        {label}
      </div>
      <div
        className={cx(
          'mt-0.5 truncate text-[12.5px] font-semibold text-ink-900',
          mono ? 'font-mono text-[11px]' : 'figure',
        )}
      >
        {value ?? '—'}
      </div>
    </div>
  )
}

function fmtNum(v: any): string {
  if (v == null || !isFinite(Number(v))) return '—'
  const n = Number(v)
  if (Math.abs(n) >= 10000) return compact(n)
  return String(Math.round(n * 100) / 100)
}

/* ------------------------------------------------------------ sample rows -- */

/**
 * A page of whole rows.
 *
 * Statistics describe a column; a row is what makes a schema legible. Nulls are
 * drawn as a marked token rather than an empty cell, because an empty cell and
 * an empty string look identical and are not the same defect.
 */
function SampleRows({ rows, columns }: { rows: any[]; columns: any[] }) {
  if (!rows.length)
    return (
      <Panel title="Sample rows" icon={<Table2 size={15} />}>
        <Empty title="No rows were returned." detail="The table is empty, or the page was capped at zero." />
      </Panel>
    )

  const cols = columns.map((c) => c.name)
  return (
    <Panel
      title="Sample rows"
      icon={<Table2 size={15} />}
      sub={`The first ${rows.length} row(s), as the source returned them.`}
      bodyClass="p-0"
    >
      <div className="scroll-x">
        <table className="w-full border-collapse">
          <thead>
            <tr className="grad-steel-r">
              <th className="w-[46px] border-b border-ink-900/[0.08] px-3 py-2.5 text-right text-[10px] font-semibold uppercase tracking-[0.09em] text-ink-400">
                #
              </th>
              {cols.map((c) => (
                <th
                  key={c}
                  className="whitespace-nowrap border-b border-ink-900/[0.08] px-3.5 py-2.5 text-left font-mono text-[11px] font-semibold text-ink-600"
                >
                  {c}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((r, i) => (
              <tr
                key={i}
                className="border-b border-ink-900/[0.04] transition-colors last:border-0 hover:bg-brand-50/40"
              >
                <td className="px-3 py-2 text-right font-mono text-[10.5px] text-ink-300">{i + 1}</td>
                {cols.map((c) => {
                  const v = r[c]
                  return (
                    <td key={c} className="max-w-[280px] px-3.5 py-2">
                      {v === null || v === undefined ? (
                        <span className="rounded bg-ink-900/[0.05] px-1.5 py-0.5 font-mono text-[10px] text-ink-400">
                          null
                        </span>
                      ) : v === '' ? (
                        <span className="rounded bg-warn/10 px-1.5 py-0.5 font-mono text-[10px] text-warn">
                          empty string
                        </span>
                      ) : (
                        <span className="block truncate font-mono text-[11.5px] text-ink-700" title={String(v)}>
                          {String(v)}
                        </span>
                      )}
                    </td>
                  )
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Panel>
  )
}

import { useMemo, useState } from 'react'
import {
  AlertTriangle,
  CheckCheck,
  FileWarning,
  Loader2,
  Radar,
  ShieldQuestion,
  Stamp,
} from 'lucide-react'

import { api, useApi, type HelixError } from '../../lib/api'
import { Badge, Chip, Empty, ErrorNote, Segmented, cx } from '../../components/ui'
import { GlassCard, GlassStat } from '../../components/Glass'
import { ago } from '../areas/Dashboard'

/**
 * Violations — where the rules workbench stops being documentation.
 *
 * A sweep reads the bound sources (plural: the EHR and the formulary are
 * different databases), joins them in process on declared keys, classifies
 * every candidate through the evaluator, and reconciles this list. The screen
 * holds three disciplines the demo depends on:
 *
 * · **Evidence first.** Every breach shows the rows the evaluator read — the
 *   prescription, the agent, the allergy — not a summary of them. The receipt
 *   IS the feature.
 * · **The machine reports; a person dispositions.** Sweeps only ever open or
 *   clear. `real issue`, `data error` and `accepted exception` are human
 *   words, and an accepted exception without a rationale is refused.
 * · **What could NOT be checked is a first-class number.** A patrol that
 *   silently dropped the prescriptions naming discontinued agents would be
 *   lying about coverage. The unevaluable count and its samples render beside
 *   the breaches, at equal visual weight.
 */

export interface Violation {
  id: string
  rule_id: string
  rule_key: string
  rule_title: string
  concept_path: string | null
  dedup_key: string
  inputs: Record<string, unknown>
  evidence: Record<string, unknown>
  matched_tier: number | null
  action: string | null
  severity: string
  explanation: string | null
  status: string
  adjudication_note: string | null
  adjudicated_at: string | null
  first_seen_at: string | null
  last_seen_at: string | null
  cleared_at: string | null
}

const SEVERITY_TONE: Record<string, 'danger' | 'warn' | 'info'> = {
  critical: 'danger',
  attention: 'warn',
  violation: 'info',
}

const STATUS_META: Record<string, { label: string; tone: 'danger' | 'warn' | 'ok' | 'muted' | 'info' }> = {
  open: { label: 'Open', tone: 'danger' },
  real_issue: { label: 'Real issue', tone: 'danger' },
  data_error: { label: 'Data error', tone: 'warn' },
  accepted_exception: { label: 'Accepted exception', tone: 'info' },
  resolved: { label: 'Resolved', tone: 'ok' },
}

//: The four words a human may say about a breach, with the discipline each
//: carries. `accepted_exception` requires the rationale the server enforces.
const DISPOSITIONS: Array<{ key: string; label: string; needsNote: boolean; hint: string }> = [
  { key: 'real_issue', label: 'Real issue', needsNote: false,
    hint: 'The breach is genuine. It stays on the open count until resolved.' },
  { key: 'data_error', label: 'Data error', needsNote: false,
    hint: 'The source data is wrong, not the practice. Cite what to fix.' },
  { key: 'accepted_exception', label: 'Accepted exception', needsNote: true,
    hint: 'The practice is deliberate. A rationale is required — an exception with no note is indistinguishable from looking away.' },
  { key: 'resolved', label: 'Resolved', needsNote: false,
    hint: 'The underlying issue was fixed; the next sweep should clear it.' },
]

export function ViolationsPanel({
  lakeId,
  productId,
  onSwept,
}: {
  lakeId: string
  productId?: string
  onSwept?: () => void
}) {
  const { data, error, loading, reload } = useApi<{
    violations: Violation[]
    facets: { by_status: Record<string, number>; by_rule: Record<string, number> }
  }>(
    () => api.violations(lakeId, { product_id: productId, include_cleared: true }),
    [lakeId, productId],
  )
  const [ruleFilter, setRuleFilter] = useState<string | null>(null)
  const [sweeping, setSweeping] = useState(false)
  const [sweepNote, setSweepNote] = useState<string | null>(null)
  const [sweepError, setSweepError] = useState<HelixError | null>(null)

  const all = data?.violations ?? []
  const current = all.filter((v) => !v.cleared_at)
  const cleared = all.filter((v) => v.cleared_at)
  const shown = ruleFilter ? current.filter((v) => v.rule_key === ruleFilter) : current

  async function sweepAll() {
    setSweeping(true)
    setSweepError(null)
    setSweepNote(null)
    try {
      const { rules } = (await api.rules(lakeId, productId)) as {
        rules: Array<{ id: string; key: string; has_sweep: boolean; state: string }>
      }
      const bound = rules.filter((r) => r.has_sweep && r.state === 'active')
      let found = 0
      let unevaluable = 0
      for (const r of bound) {
        const s = (await api.sweepRule(r.id)) as { violations_found?: number; unevaluable?: number }
        found += s.violations_found ?? 0
        unevaluable += s.unevaluable ?? 0
      }
      setSweepNote(
        `${bound.length} rule(s) patrolled · ${found} breach(es) present · ${unevaluable} row(s) could not be checked`,
      )
      reload()
      onSwept?.()
    } catch (e) {
      setSweepError(e as HelixError)
    } finally {
      setSweeping(false)
    }
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        {/* Facet chips — the by-rule counts, clickable. */}
        {Object.entries(data?.facets.by_rule ?? {}).map(([key, n]) => (
          <button
            key={key}
            type="button"
            onClick={() => setRuleFilter(ruleFilter === key ? null : key)}
            className={cx(
              'chip',
              ruleFilter === key ? 'chip-brand' : 'chip-hollow',
            )}
          >
            {key.replace(/_/g, ' ')} · {n}
          </button>
        ))}
        <span className="flex-1" />
        <button
          type="button"
          onClick={sweepAll}
          disabled={sweeping}
          className="btn-brand rounded-lg px-3.5 py-1.5 text-[12px] font-semibold disabled:opacity-50"
        >
          {sweeping ? (
            <span className="inline-flex items-center gap-1.5">
              <Loader2 size={12} className="animate-spin" /> Patrolling…
            </span>
          ) : (
            <span className="inline-flex items-center gap-1.5">
              <Radar size={12} /> Run all patrols
            </span>
          )}
        </button>
      </div>

      {sweepNote && (
        <p className="text-[11.5px] text-ink-600">
          <CheckCheck size={12} className="mr-1 inline text-ok" />
          {sweepNote}
        </p>
      )}
      {sweepError && <ErrorNote error={sweepError} />}
      {error && <ErrorNote error={error} />}
      {loading && (
        <div className="flex items-center gap-2 px-1 py-6 text-[12.5px] text-ink-500">
          <Loader2 size={14} className="animate-spin" /> Reading violations…
        </div>
      )}

      {data && current.length === 0 && (
        <Empty
          title="No current breaches"
        />
      )}

      {shown.map((v) => (
        <ViolationCard key={v.id} v={v} onChanged={reload} />
      ))}

      {cleared.length > 0 && (
        <details className="panel px-4 py-3">
          <summary className="cursor-pointer text-[12px] font-medium text-ink-600">
            {cleared.length} previously-seen breach(es) no longer present — kept for the record
          </summary>
          <div className="mt-2 space-y-2">
            {cleared.map((v) => (
              <div key={v.id} className="flex flex-wrap items-center gap-2 text-[11.5px] text-ink-500">
                <Badge tone="muted">cleared {ago(v.cleared_at)}</Badge>
                <span className="font-medium text-ink-600">{v.rule_title}</span>
                <span className="font-mono">{v.dedup_key}</span>
              </div>
            ))}
          </div>
        </details>
      )}
    </div>
  )
}

function ViolationCard({ v, onChanged }: { v: Violation; onChanged: () => void }) {
  const [picking, setPicking] = useState(false)
  const [action, setAction] = useState<string | null>(null)
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<HelixError | null>(null)

  const meta = STATUS_META[v.status] ?? STATUS_META.open
  const needsNote = DISPOSITIONS.find((d) => d.key === action)?.needsNote ?? false

  async function submit() {
    if (!action) return
    setBusy(true)
    setError(null)
    try {
      await api.adjudicateViolation(v.id, {
        status: action,
        ...(note.trim() ? { note: note.trim() } : {}),
      })
      setPicking(false)
      setAction(null)
      setNote('')
      onChanged()
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(false)
    }
  }

  return (
    <GlassCard className="p-4" emphasis={v.severity === 'critical' && v.status === 'open' ? 'strong' : 'none'}>
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone={SEVERITY_TONE[v.severity] ?? 'info'} icon={<AlertTriangle size={11} />}>
          {v.severity}
        </Badge>
        <span className="text-[12.5px] font-semibold text-ink-800">{v.rule_title}</span>
        {v.action && <Chip variant="ink">{v.action.replace(/_/g, ' ')}</Chip>}
        <Badge tone={meta.tone}>{meta.label}</Badge>
        <span className="ml-auto text-[10.5px] text-ink-400">
          first seen {ago(v.first_seen_at)} · last sweep {ago(v.last_seen_at)}
        </span>
      </div>

      {v.explanation && (
        <p className="mt-1.5 text-[12px] leading-relaxed text-ink-700">{v.explanation}</p>
      )}

      {/* The rows the evaluator actually read. Stored values, not references —
          the source row will change and this receipt must not. */}
      <div className="mt-2.5 flex flex-wrap gap-1.5">
        {Object.entries(v.evidence).map(([k, val]) => (
          <span
            key={k}
            className="inline-flex items-baseline gap-1 rounded-md border border-ink-900/[0.08] bg-paper px-2 py-0.5"
          >
            <span className="text-[10px] text-ink-400">{k}</span>
            <span className="font-mono text-[11px] text-ink-800">{String(val ?? '—')}</span>
          </span>
        ))}
      </div>

      {v.adjudication_note && (
        <p className="mt-2 rounded-lg border border-ink-900/[0.06] bg-page px-3 py-2 text-[11.5px] leading-snug text-ink-600">
          <Stamp size={11} className="mr-1 inline text-ink-400" />
          {v.adjudication_note}
        </p>
      )}

      {error && (
        <div className="mt-2">
          <ErrorNote error={error} />
        </div>
      )}

      <div className="mt-3 flex flex-wrap items-center gap-2">
        {!picking ? (
          <button
            type="button"
            onClick={() => setPicking(true)}
            className="rounded-lg border border-ink-900/[0.14] px-3 py-1.5 text-[11.5px] font-medium text-ink-700 transition hover:border-brand-500 hover:text-brand-600"
          >
            Disposition…
          </button>
        ) : (
          <>
            {DISPOSITIONS.map((d) => (
              <button
                key={d.key}
                type="button"
                title={d.hint}
                onClick={() => setAction(action === d.key ? null : d.key)}
                className={cx(
                  'rounded-lg border px-3 py-1.5 text-[11.5px] font-medium transition',
                  action === d.key
                    ? 'border-pwc-logo-bright bg-pwc-logo-bright/[0.06] text-brand-600'
                    : 'border-ink-900/[0.14] text-ink-700 hover:border-brand-500',
                )}
              >
                {d.label}
              </button>
            ))}
            <button
              type="button"
              onClick={() => { setPicking(false); setAction(null) }}
              className="text-[11px] text-ink-400 hover:text-ink-600"
            >
              cancel
            </button>
          </>
        )}
        {action && (
          <div className="flex w-full flex-wrap items-center gap-2">
            <input
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder={needsNote
                ? 'Rationale (required for an accepted exception)'
                : 'Note (optional, kept on the record)'}
              className="min-w-[280px] flex-1 rounded-lg border border-ink-900/[0.10] bg-paper px-2.5 py-1.5 text-[12px] outline-none focus:border-brand-500"
            />
            <button
              type="button"
              disabled={busy || (needsNote && !note.trim())}
              onClick={submit}
              className="btn-brand rounded-lg px-3.5 py-1.5 text-[12px] font-semibold disabled:opacity-50"
            >
              {busy ? 'Recording…' : 'Record disposition'}
            </button>
          </div>
        )}
      </div>
    </GlassCard>
  )
}

// --------------------------------------------------------------------------
export function CoveragePanel({ lakeId, productId }: { lakeId: string; productId?: string }) {
  const { data, error, loading } = useApi<{
    rules: Array<{
      id: string; key: string; title: string; state: string; has_sweep: boolean
      last_sweep_at: string | null; last_sweep_outcome: string | null
      last_candidates: number | null; last_unevaluable: number | null
      open_violations: number
    }>
    not_executable: Array<{ path: string; title: string }>
    summary: {
      executable: number; patrolling: number; answer_only: number
      not_executable: number; open_violations: number
    }
  }>(() => api.ruleCoverage(lakeId, productId), [lakeId, productId])

  const s = data?.summary

  return (
    <div className="space-y-3">
      {error && <ErrorNote error={error} />}
      {loading && (
        <div className="flex items-center gap-2 px-1 py-6 text-[12.5px] text-ink-500">
          <Loader2 size={14} className="animate-spin" /> Measuring coverage…
        </div>
      )}
      {s && (
        <>
          <div className="grid gap-3 sm:grid-cols-4">
            <GlassStat label="Patrolling" value={s.patrolling}
              emphasis={s.patrolling > 0 ? 'strong' : 'none'}
              hint="sweep-bound, run against live sources" />
            <GlassStat label="Answer only" value={s.answer_only}
              hint="evaluate on request; no patrol binding yet" />
            <GlassStat label="Not executable" value={s.not_executable}
              hint="Business Rule prose without an evaluator" />
            <GlassStat label="Open breaches" value={s.open_violations}
              emphasis={s.open_violations > 0 ? 'strong' : 'none'}
              hint="open or confirmed real, across patrolling rules" />
          </div>

          <div className="panel divide-y divide-ink-900/[0.06]">
            {(data?.rules ?? []).map((r) => (
              <div key={r.id} className="flex flex-wrap items-center gap-2 px-4 py-2.5">
                <Badge tone={r.state === 'active' ? 'ok' : 'muted'}>{r.state}</Badge>
                <span className="text-[12px] font-medium text-ink-800">{r.title}</span>
                {r.has_sweep ? (
                  <Chip variant="hollow">
                    <Radar size={10} className="mr-1 inline" />
                    patrols
                  </Chip>
                ) : (
                  <Chip variant="hollow">answers only</Chip>
                )}
                <span className="ml-auto flex flex-wrap items-center gap-2 text-[11px] text-ink-500">
                  {r.last_sweep_at ? (
                    <>
                      <span>last patrol {ago(r.last_sweep_at)}</span>
                      <span>· {r.last_candidates ?? 0} checked</span>
                      {(r.last_unevaluable ?? 0) > 0 && (
                        <span className="text-warn">
                          · {r.last_unevaluable} could not be checked
                        </span>
                      )}
                    </>
                  ) : (
                    <span>never patrolled</span>
                  )}
                  {r.open_violations > 0 && (
                    <Badge tone="danger">{r.open_violations} open</Badge>
                  )}
                </span>
              </div>
            ))}
          </div>

          {(data?.not_executable.length ?? 0) > 0 && (
            <div className="panel px-4 py-3">
              <div className="flex items-center gap-2 text-[11px] font-semibold uppercase tracking-wide text-ink-500">
                <FileWarning size={12} />
                Stated in documents, not yet executable
              </div>
              <p className="mt-1 text-[11.5px] leading-snug text-ink-500">
                These Business Rule concepts are prose a consumer must interpret. Giving each a
                trigger and condition bands moves it up the ladder — and saying which obligations
                the data cannot yet prove is part of the product, not an admission.
              </p>
              <div className="mt-2 space-y-1">
                {data!.not_executable.map((c) => (
                  <div key={c.path} className="flex items-center gap-2 text-[12px] text-ink-700">
                    <ShieldQuestion size={12} className="text-ink-400" />
                    {c.title}
                    <span className="font-mono text-[10.5px] text-ink-400">{c.path}</span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </>
      )}
    </div>
  )
}

// --------------------------------------------------------------------------
/** The patrol strip inside a selected rule: run / dry-run, and the last receipt. */
export function RulePatrol({ ruleId, hasSweep, onSwept }: {
  ruleId: string
  hasSweep: boolean
  onSwept?: () => void
}) {
  const [busy, setBusy] = useState<'run' | 'preview' | null>(null)
  const [summary, setSummary] = useState<any>(null)
  const [error, setError] = useState<HelixError | null>(null)

  if (!hasSweep) {
    return (
      <p className="mt-2 text-[11.5px] leading-snug text-ink-500">
        This rule answers when asked but does not patrol — it has no sweep binding naming the
        sources to read and the columns that become its inputs.
      </p>
    )
  }

  async function run(record: boolean) {
    setBusy(record ? 'run' : 'preview')
    setError(null)
    try {
      const s = record ? await api.sweepRule(ruleId) : await api.sweepPreview(ruleId)
      setSummary(s)
      if (record) onSwept?.()
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(null)
    }
  }

  return (
    <div>
      <div className="flex flex-wrap items-center gap-2">
        <Radar size={13} className="text-brand-600" />
        <span className="text-[12px] font-semibold text-ink-800">Patrol</span>
        <button
          type="button"
          onClick={() => run(false)}
          disabled={busy !== null}
          className="rounded-lg border border-ink-900/[0.14] px-3 py-1.5 text-[11.5px] font-medium text-ink-700 transition hover:border-brand-500 hover:text-brand-600 disabled:opacity-50"
        >
          {busy === 'preview' ? 'Patrolling…' : 'Dry run'}
        </button>
        <button
          type="button"
          onClick={() => run(true)}
          disabled={busy !== null}
          className="btn-brand rounded-lg px-3 py-1.5 text-[11.5px] font-semibold disabled:opacity-50"
        >
          {busy === 'run' ? 'Patrolling…' : 'Sweep and record'}
        </button>
        <span className="text-[10.5px] text-ink-400">
          A dry run reads and classifies identically, persists nothing.
        </span>
      </div>
      {error && (
        <div className="mt-2">
          <ErrorNote error={error} />
        </div>
      )}
      {summary && (
        <div className="mt-2 space-y-1.5 text-[11.5px] text-ink-600">
          <p>
            <strong className="text-ink-800">{summary.candidates}</strong> candidate(s) ·{' '}
            <strong className="text-ink-800">{summary.evaluated}</strong> evaluated ·{' '}
            <strong className={summary.violations_found > 0 ? 'text-danger' : 'text-ok'}>
              {summary.violations_found} breach(es)
            </strong>
            {' '}· {summary.matched_ok} matched with an accepted action ·{' '}
            <span className={summary.unevaluable > 0 ? 'text-warn' : ''}>
              {summary.unevaluable} could not be checked
            </span>
            {summary.recorded === false && (
              <span className="ml-1 text-ink-400">(dry run — nothing written)</span>
            )}
          </p>
          {(summary.sources ?? []).map((src: any) => (
            <p key={src.alias} className="font-mono text-[10.5px] text-ink-400">
              {src.alias} ← {src.connection}: {src.rows} rows
            </p>
          ))}
          {(summary.unevaluable_samples ?? []).slice(0, 3).map((u: any, i: number) => (
            <p key={i} className="text-[10.5px] leading-snug text-warn">
              could not check: {u.reason}
            </p>
          ))}
        </div>
      )}
    </div>
  )
}

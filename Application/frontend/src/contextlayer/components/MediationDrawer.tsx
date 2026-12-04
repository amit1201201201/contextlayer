import { useState } from 'react'
import {
  AlertTriangle,
  ArrowLeftRight,
  Check,
  ChevronDown,
  Database,
  Loader2,
  PauseCircle,
  Terminal,
  X,
} from 'lucide-react'

import { api, useApi, type HelixError } from '../lib/api'
import { Chip, ErrorNote, cx } from './ui'

/**
 * The mediation drawer — where a person settles what two systems disagree about.
 *
 * Built once and mounted twice, in the Atlas conflict queue and in the Autopilot
 * thread, because the same decision arrives from two directions and two copies
 * of a decision surface drift the moment either is edited.
 *
 * Four things this has to show, and the order is the argument:
 *
 * · **The measured number, with the query.** "99.4% of CRM phone values appear
 *   in the HIS patient table" is checkable. A confidence score is not, and a
 *   reviewer who cannot check is being asked to rubber-stamp.
 * · **The exceptions.** The 0.6% that did not match is usually where the real
 *   modelling question is — a number change, a duplicate, a second person.
 * · **Both sides, as columns a person can read.** Not two UUIDs.
 * · **Park at equal visual weight.** A steward who cannot say "not yet" will say
 *   something else, and that something else becomes a fact in the graph.
 *
 * `unmeasured` never renders as `0%`. Zero means we looked and they share
 * nothing; unmeasured means we could not look.
 */

interface Side {
  id: string
  title?: string
  namespace?: string
  path?: string
  description?: string | null
  resource?: string | null
  columns?: Array<{ name: string; type: string; nullable: boolean }>
  missing?: boolean
}

interface Decision {
  key: string
  label: string
  detail: string
  weight?: string
}

interface Card {
  id: string
  conflict_type: string
  state: string
  confidence: number | null
  measured_pct: number | null
  measurement_sql: string | null
  measurement_error: string | null
  exceptions: string[]
  proposed_action: string
  left: Side
  right: Side
  decided: boolean
  decision_reason: string | null
  decisions: Decision[]
}

export function MediationDrawer({
  proposalId,
  onClose,
  onDecided,
}: {
  proposalId: string
  onClose: () => void
  onDecided?: () => void
}) {
  const { data, error, loading, reload } = useApi<Card>(
    () => api.reconciliationCard(proposalId),
    [proposalId],
  )
  const [choice, setChoice] = useState<string | null>(null)
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState<HelixError | null>(null)
  const [showSql, setShowSql] = useState(false)

  async function submit() {
    if (!choice) return
    setBusy(true)
    setFailed(null)
    try {
      await api.decideReconciliation(proposalId, { decision: choice, reason: reason || undefined })
      reload()
      onDecided?.()
    } catch (e) {
      setFailed(e as HelixError)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex justify-end" role="dialog" aria-modal="true">
      <button
        type="button"
        aria-label="Close"
        onClick={onClose}
        className="absolute inset-0 bg-ink-900/30 backdrop-blur-[2px]"
      />
      <div className="relative flex h-full w-full max-w-[720px] flex-col overflow-y-auto border-l border-ink-900/[0.10] bg-paper shadow-2xl">
        <header className="sticky top-0 z-10 flex items-center gap-3 border-b border-ink-900/[0.08] bg-paper/95 px-5 py-3.5 backdrop-blur">
          <ArrowLeftRight size={16} className="text-brand-600" />
          <div>
            <div className="text-[13px] font-semibold text-ink-800">Identity question</div>
            <div className="text-[11px] text-ink-500">
              Nothing is written until you decide. Deciding does not merge — applying does.
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="ml-auto rounded-md p-1.5 text-ink-400 transition hover:bg-ink-900/[0.05] hover:text-ink-700"
          >
            <X size={16} />
          </button>
        </header>

        {loading && (
          <div className="flex items-center gap-2 px-5 py-8 text-[12.5px] text-ink-500">
            <Loader2 size={14} className="animate-spin" /> Reading the evidence…
          </div>
        )}
        {error && (
          <div className="p-5">
            <ErrorNote error={error} />
          </div>
        )}

        {data && (
          <div className="flex-1 space-y-5 p-5">
            {/* ---- the evidence, first, because it is what decides ---- */}
            <Evidence card={data} showSql={showSql} onToggleSql={() => setShowSql((v) => !v)} />

            {/* ---- both sides ---- */}
            <div className="grid gap-3 sm:grid-cols-2">
              <SidePanel side={data.left} />
              <SidePanel side={data.right} />
            </div>

            {/* ---- the decision ---- */}
            {data.decided ? (
              <div className="flex items-start gap-2 rounded-xl border border-ok/30 bg-ok/[0.06] p-4">
                <Check size={16} className="mt-0.5 shrink-0 text-ok" />
                <div className="text-[12.5px] leading-relaxed text-ink-700">
                  Decided — <strong>{data.state}</strong>.
                  {data.decision_reason && (
                    <span className="mt-1 block text-ink-600">“{data.decision_reason}”</span>
                  )}
                  <span className="mt-1.5 block text-[11.5px] text-ink-500">
                    Nothing has been merged yet. Approved decisions apply when the lake is
                    unified, and unification refuses while any question here is still open.
                  </span>
                </div>
              </div>
            ) : (
              <section className="space-y-2">
                <div className="text-[11px] font-semibold uppercase tracking-wide text-ink-500">
                  Your decision
                </div>
                <div className="grid gap-2">
                  {data.decisions.map((d) => (
                    <DecisionOption
                      key={d.key}
                      decision={d}
                      selected={choice === d.key}
                      suggested={d.key === data.proposed_action}
                      onSelect={() => setChoice(d.key)}
                    />
                  ))}
                </div>

                <label className="block pt-1">
                  <span className="text-[11px] font-medium text-ink-600">
                    Why (recorded, and shown to whoever asks later)
                  </span>
                  <textarea
                    value={reason}
                    onChange={(e) => setReason(e.target.value)}
                    rows={2}
                    placeholder="e.g. 99.4% phone overlap; the one exception is a known number change."
                    className="mt-1 w-full rounded-lg border border-ink-900/[0.10] bg-paper p-2.5 text-[12px] outline-none placeholder:text-ink-400 focus:border-brand-500"
                  />
                </label>

                {failed && <ErrorNote error={failed} />}

                <div className="flex items-center gap-3 pt-1">
                  <button
                    type="button"
                    disabled={!choice || busy}
                    onClick={submit}
                    className="btn-brand rounded-lg px-4 py-2 text-[12.5px] font-semibold disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    {busy ? (
                      <span className="flex items-center gap-2">
                        <Loader2 size={13} className="animate-spin" /> Recording…
                      </span>
                    ) : (
                      'Record decision'
                    )}
                  </button>
                  <span className="text-[11px] text-ink-500">
                    {choice === 'map'
                      ? 'This is the least reversible decision in the product.'
                      : 'Writes no concepts and no edges.'}
                  </span>
                </div>
              </section>
            )}
          </div>
        )}
      </div>
    </div>
  )
}

// --------------------------------------------------------------------------
function Evidence({
  card,
  showSql,
  onToggleSql,
}: {
  card: Card
  showSql: boolean
  onToggleSql: () => void
}) {
  const measured = card.measured_pct !== null && card.measured_pct !== undefined
  const strong = measured && (card.measured_pct as number) >= 90

  return (
    <section
      className={cx(
        'relative overflow-hidden rounded-xl border p-4',
        strong
          ? 'border-pwc-logo-bright/40 bg-gradient-to-br from-pwc-logo-bright/[0.07] via-paper to-paper'
          : 'border-ink-900/[0.10] bg-paper',
      )}
    >
      {/* A soft brand glow behind a strong measurement — the one place on this
          screen where emphasis is earned by the data rather than chosen. */}
      {strong && (
        <div
          aria-hidden
          className="pointer-events-none absolute -right-16 -top-16 h-44 w-44 rounded-full bg-pwc-logo-bright/20 blur-3xl"
        />
      )}

      <div className="relative flex items-start gap-3">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <Chip variant="ink">{card.conflict_type.replace(/_/g, ' ')}</Chip>
            <Chip variant="hollow">
              proposes <strong>{card.proposed_action.replace(/_/g, ' ')}</strong>
            </Chip>
            {card.confidence !== null && (
              <Chip variant="hollow">confidence {card.confidence.toFixed(2)}</Chip>
            )}
          </div>

          {measured ? (
            <>
              <div className="mt-2 flex items-baseline gap-2">
                <span className="figure-display text-[34px] font-semibold leading-none text-ink-800">
                  {card.measured_pct}%
                </span>
                <span className="text-[12px] text-ink-600">
                  of identifier values appear on both sides
                </span>
              </div>
              <p className="mt-1.5 text-[11.5px] leading-relaxed text-ink-500">
                Counted by SQL against both sources — not estimated by a model. You can re-run
                the query and get the same number.
              </p>
            </>
          ) : (
            <div className="mt-2 flex items-start gap-2 rounded-lg border border-warn/30 bg-warn/[0.06] p-2.5">
              <AlertTriangle size={14} className="mt-0.5 shrink-0 text-warn" />
              <div className="text-[11.5px] leading-relaxed text-ink-600">
                <strong>Unmeasured</strong> — no comparable identifier column was found on both
                sides, so no overlap could be counted.
                {/* Stated explicitly: this is the distinction the whole card
                    turns on, and a reader who conflates them will treat a
                    question we failed to answer as one we refuted. */}
                <span className="mt-1 block text-ink-500">
                  This is not the same as 0%. Zero would mean we looked and they share nothing.
                </span>
                {card.measurement_error && (
                  <span className="mt-1 block font-mono text-[10.5px] text-ink-500">
                    {card.measurement_error}
                  </span>
                )}
              </div>
            </div>
          )}

          {card.exceptions?.length > 0 && (
            <div className="mt-3 rounded-lg border border-ink-900/[0.08] bg-ink-900/[0.02] p-2.5">
              <div className="text-[10px] font-semibold uppercase tracking-wide text-ink-500">
                Did not match ({card.exceptions.length})
              </div>
              <div className="mt-1.5 flex flex-wrap gap-1.5">
                {card.exceptions.slice(0, 10).map((e) => (
                  <code
                    key={e}
                    className="rounded bg-paper px-1.5 py-0.5 font-mono text-[10.5px] text-ink-600"
                  >
                    {e}
                  </code>
                ))}
              </div>
              <p className="mt-1.5 text-[11px] leading-snug text-ink-500">
                The exceptions are usually where the real question is — a changed number, a
                duplicate, or a genuinely different person.
              </p>
            </div>
          )}

          {card.measurement_sql && (
            <div className="mt-3">
              <button
                type="button"
                onClick={onToggleSql}
                className="flex items-center gap-1.5 text-[11.5px] font-medium text-link hover:underline"
              >
                <Terminal size={12} />
                {showSql ? 'Hide' : 'Show'} the query that produced this
                <ChevronDown
                  size={12}
                  className={cx('transition-transform', showSql && 'rotate-180')}
                />
              </button>
              {showSql && (
                <pre className="mt-2 max-h-56 overflow-auto rounded-lg border border-ink-900/[0.08] bg-ink-900/[0.03] p-3 font-mono text-[10.5px] leading-relaxed text-ink-700">
                  {card.measurement_sql}
                </pre>
              )}
            </div>
          )}
        </div>
      </div>
    </section>
  )
}

function SidePanel({ side }: { side: Side }) {
  if (side.missing) {
    return (
      <div className="rounded-xl border border-danger/30 bg-danger/[0.05] p-3 text-[11.5px] text-ink-600">
        This concept no longer exists in the lake.
      </div>
    )
  }
  return (
    <div className="rounded-xl border border-ink-900/[0.08] bg-paper p-3">
      <div className="flex items-center gap-1.5">
        <Database size={13} className="shrink-0 text-ink-400" />
        <span className="truncate text-[11px] text-ink-500">{side.namespace}</span>
      </div>
      <div className="mt-1 text-[13px] font-semibold text-ink-800">{side.title}</div>
      {side.resource && (
        <div className="mt-0.5 truncate font-mono text-[10.5px] text-ink-400">{side.resource}</div>
      )}

      {side.columns && side.columns.length > 0 && (
        <div className="mt-2.5 max-h-52 overflow-y-auto rounded-lg border border-ink-900/[0.06]">
          <table className="w-full text-left text-[10.5px]">
            <tbody>
              {side.columns.map((c) => (
                <tr key={c.name} className="border-b border-ink-900/[0.05] last:border-0">
                  <td className="px-2 py-1 font-mono text-ink-700">{c.name}</td>
                  <td className="px-2 py-1 text-right text-ink-400">{c.type}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

function DecisionOption({
  decision,
  selected,
  suggested,
  onSelect,
}: {
  decision: Decision
  selected: boolean
  suggested: boolean
  onSelect: () => void
}) {
  const isPark = decision.key === 'park'
  return (
    <button
      type="button"
      onClick={onSelect}
      aria-pressed={selected}
      className={cx(
        'flex w-full items-start gap-2.5 rounded-lg border p-2.5 text-left transition',
        selected
          ? 'border-pwc-logo-bright bg-pwc-logo-bright/[0.06] shadow-sm'
          : 'border-ink-900/[0.08] hover:border-ink-900/[0.18]',
      )}
    >
      <span
        className={cx(
          'mt-0.5 flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded-full border',
          selected ? 'border-pwc-logo-bright bg-pwc-logo-bright' : 'border-ink-300',
        )}
      >
        {selected && <span className="h-1.5 w-1.5 rounded-full bg-paper" />}
      </span>
      <span className="min-w-0 flex-1">
        <span className="flex flex-wrap items-center gap-1.5">
          {isPark && <PauseCircle size={12} className="text-ink-400" />}
          <span className="text-[12.5px] font-medium text-ink-800">{decision.label}</span>
          {suggested && <Chip variant="hollow">suggested</Chip>}
        </span>
        <span className="mt-0.5 block text-[11px] leading-snug text-ink-500">
          {decision.detail}
        </span>
        {decision.weight && (
          <span className="mt-1 block text-[11px] font-medium text-link">
            {decision.weight}
          </span>
        )}
      </span>
    </button>
  )
}

import { useMemo, useState } from 'react'
import { useOutletContext } from 'react-router-dom'
import {
  Ban,
  CalendarClock,
  Check,
  CircleSlash,
  Gavel,
  History,
  Loader2,
  Scale,
  ShieldAlert,
} from 'lucide-react'

import { api, useApi, type HelixError } from '../../lib/api'
import { Badge, Chip, Empty, ErrorNote, Segmented, cx } from '../../components/ui'
import { GlassCard, GlassHeading, GlassStat } from '../../components/Glass'
import { CoveragePanel, RulePatrol, ViolationsPanel } from './RuleViolations'

/**
 * Decision rules — asking a Business Rule what it says about *these* values.
 *
 * Retrieval already answers *"what does the room-rent policy say?"*. The caller
 * then does the arithmetic, which in practice means a model does the
 * arithmetic. This screen answers the other question, and the arithmetic
 * happens on the server in Python.
 *
 * Three things the result panel must show, and they are the three an auditor
 * asks for:
 *
 * · **Which band matched**, not just the action. "Proportionate deduction" is
 *   an outcome; "band 2 of 2, because rent exceeded the cap" is a defence.
 * · **Every exception that was checked**, including the ones that did not fire.
 *   A list of only the ones that fired cannot answer "what was considered?".
 * · **Refused and out-of-effect as distinct outcomes.** A missing input is not
 *   a "no", and a rule that was not yet in force is not a rule that declined.
 *   Rendering either as a plain negative is how a wrong decision gets defended
 *   with the platform's own screenshot.
 */

type Ctx = { lakeId: string }

interface Rule {
  id: string
  key: string
  title: string
  description: string | null
  state: string
  effective_from: string
  effective_to: string | null
  tier_count: number
  exception_count: number
  authority: Record<string, string>
  concept_path: string | null
  evaluations: number
  has_sweep: boolean
  open_violations: number
}

interface Result {
  outcome: string
  action: string | null
  matched_tier: number | null
  explanation: string
  exceptions_checked: Array<{ title?: string; key?: string; fired: boolean; reason?: string }>
  authority_chain: Array<{ role: string; who: string }>
  recorded?: boolean
}

const OUTCOME: Record<string, { label: string; tone: string; icon: typeof Check; why: string }> = {
  matched: { label: 'Matched', tone: 'text-ok', icon: Check,
             why: 'A condition band applied and produced an action.' },
  no_match: { label: 'No match', tone: 'text-ink-500', icon: CircleSlash,
              why: 'The rule was in force and none of its bands applied to these values.' },
  overridden: { label: 'Overridden', tone: 'text-warn', icon: ShieldAlert,
                why: 'Another rule takes precedence here, and its action applies instead.' },
  out_of_effect: { label: 'Not in force', tone: 'text-ink-500', icon: CalendarClock,
                   why: 'On this date the rule had not started, or had ended. This is NOT the same as the rule declining.' },
  refused: { label: 'Refused', tone: 'text-danger', icon: Ban,
             why: 'The rule could not be evaluated. Refusing beats assuming a value — a rule answered on a missing input is confidently wrong.' },
}

export default function TabRules() {
  // One component, both doors. The product cockpit puts `lakeId` in the same
  // outlet context, so mounting this on a product route needs nothing beyond
  // reading the id that is already there — and a second copy would be two
  // implementations of one decision.
  const { lakeId, productId } = useOutletContext<Ctx & { productId?: string }>()
  const { data, error, loading, reload } = useApi<{ rules: Rule[]; overlay?: any }>(
    () => api.rules(lakeId, productId),
    [lakeId, productId],
  )
  const [selected, setSelected] = useState<Rule | null>(null)
  const [view, setView] = useState<'rules' | 'violations' | 'coverage'>('rules')

  const rules = data?.rules ?? []
  const active = rules.filter((r) => r.state === 'active').length
  const patrolling = rules.filter((r) => r.has_sweep && r.state === 'active').length
  const openBreaches = rules.reduce((n, r) => n + (r.open_violations ?? 0), 0)

  return (
    <div className="space-y-5">
      <GlassHeading
        title="Rules you can ask — and rules that patrol"
        icon={<Gavel size={15} />}
        sub={
          productId
            ? "This product's own rules, over the ones its lake shares. A sweep-bound rule keeps an adjudicable list of current breaches."
            : 'A Business Rule with an evaluator: trigger, ordered condition bands, typed exceptions and an authority chain. The arithmetic runs here — never in a model. A rule with a sweep binding patrols the sources instead of waiting to be asked.'
        }
      />

      {/* The overlay split, stated rather than inferred. A steward about to
          edit an inherited rule should know they are about to fork the lake. */}
      {productId && data?.overlay && (
        <div className="panel flex flex-wrap items-center gap-2 px-4 py-2.5 text-[12px] text-ink-600">
          <strong className="text-ink-800">{data.overlay.owned}</strong> owned by this product ·{' '}
          <strong className="text-ink-800">{data.overlay.inherited}</strong> inherited from the lake.
          <span className="text-ink-400">
            Editing an inherited rule here creates this product's own version of it.
          </span>
        </div>
      )}

      {error && <ErrorNote error={error} />}
      {loading && (
        <div className="flex items-center gap-2 px-1 py-6 text-[12.5px] text-ink-500">
          <Loader2 size={14} className="animate-spin" /> Reading rules…
        </div>
      )}

      {data && (
        <>
          <div className="grid gap-3 sm:grid-cols-4">
            <GlassStat label="Rules" value={rules.length} hint="made executable" />
            <GlassStat
              label="In force"
              value={active}
              emphasis={active > 0 ? 'strong' : 'none'}
              hint="active and within their effective dates"
            />
            <GlassStat
              label="Patrolling"
              value={patrolling}
              hint="sweep live sources and reconcile breaches"
            />
            <GlassStat
              label="Open breaches"
              value={openBreaches}
              emphasis={openBreaches > 0 ? 'strong' : 'none'}
              hint="awaiting a human disposition"
            />
          </div>

          <Segmented
            ariaLabel="Rules view"
            value={view}
            onChange={(v) => setView(v)}
            options={[
              { value: 'rules', label: 'Rules & evaluate' },
              { value: 'violations', label: `Violations${openBreaches ? ` · ${openBreaches}` : ''}` },
              { value: 'coverage', label: 'Coverage' },
            ]}
          />

          {view === 'violations' && (
            <ViolationsPanel lakeId={lakeId} productId={productId} onSwept={reload} />
          )}
          {view === 'coverage' && <CoveragePanel lakeId={lakeId} productId={productId} />}

          {view === 'rules' && (rules.length === 0 ? (
            <Empty
              title="No executable rules yet"
            />
          ) : (
            <div className="grid gap-3 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.15fr)]">
              <div className="space-y-2">
                {rules.map((r) => (
                  <button
                    key={r.id}
                    type="button"
                    onClick={() => setSelected(r)}
                    className={cx(
                      'w-full rounded-xl border p-3.5 text-left transition',
                      selected?.id === r.id
                        ? 'border-pwc-logo-bright bg-pwc-logo-bright/[0.05]'
                        : 'border-ink-900/[0.08] bg-paper hover:border-ink-900/[0.18]',
                    )}
                  >
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge tone={r.state === 'active' ? 'ok' : 'muted'}>{r.state}</Badge>
                      <span className="text-[12.5px] font-semibold text-ink-800">
                        {r.title}
                      </span>
                      {r.open_violations > 0 && (
                        <Badge tone="danger">{r.open_violations} open</Badge>
                      )}
                    </div>
                    {r.description && (
                      <p className="mt-1 line-clamp-2 text-[11.5px] leading-snug text-ink-500">
                        {r.description}
                      </p>
                    )}
                    <div className="mt-2 flex flex-wrap items-center gap-1.5">
                      <Chip variant="hollow">{r.tier_count} band(s)</Chip>
                      <Chip variant="hollow">{r.exception_count} exception(s)</Chip>
                      {r.has_sweep && <Chip variant="hollow">patrols</Chip>}
                      <span className="text-[10.5px] text-ink-400">
                        from {r.effective_from}
                        {r.effective_to ? ` to ${r.effective_to}` : ' onwards'}
                      </span>
                    </div>
                  </button>
                ))}
              </div>

              {selected ? (
                <div className="space-y-3">
                  <Evaluator rule={selected} />
                  <GlassCard className="p-4">
                    <RulePatrol
                      ruleId={selected.id}
                      hasSweep={selected.has_sweep}
                      onSwept={reload}
                    />
                  </GlassCard>
                </div>
              ) : (
                <GlassCard className="flex items-center justify-center p-8">
                  <p className="max-w-[34ch] text-center text-[12px] leading-relaxed text-ink-500">
                    Pick a rule to evaluate it against real values and see which band
                    applies, what was checked, and who owns the answer.
                  </p>
                </GlassCard>
              )}
            </div>
          ))}
        </>
      )}
    </div>
  )
}

// --------------------------------------------------------------------------
function Evaluator({ rule }: { rule: Rule }) {
  const [raw, setRaw] = useState(
    '{\n  "claim_type": "inpatient",\n  "room_rent_per_day": 9000,\n  "cap": 5000,\n  "ward": "General"\n}',
  )
  const [validAt, setValidAt] = useState('')
  const [result, setResult] = useState<Result | null>(null)
  const [busy, setBusy] = useState<'preview' | 'record' | null>(null)
  const [error, setError] = useState<HelixError | null>(null)
  const [parseError, setParseError] = useState<string | null>(null)

  const parsed = useMemo(() => {
    try {
      const v = JSON.parse(raw)
      return typeof v === 'object' && v !== null ? (v as Record<string, unknown>) : null
    } catch {
      return null
    }
  }, [raw])

  async function run(record: boolean) {
    if (!parsed) {
      setParseError('That is not valid JSON, so there are no values to evaluate against.')
      return
    }
    setParseError(null)
    setBusy(record ? 'record' : 'preview')
    setError(null)
    try {
      const body = { inputs: parsed, ...(validAt ? { valid_at: validAt } : {}) }
      setResult(
        (record
          ? await api.evaluateRule(rule.id, body)
          : await api.previewRule(rule.id, body)) as Result,
      )
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(null)
    }
  }

  const meta = result ? OUTCOME[result.outcome] ?? OUTCOME.no_match : null
  const Icon = meta?.icon ?? Check

  return (
    <GlassCard emphasis={result?.outcome === 'matched' ? 'strong' : 'none'} className="p-4">
      <div className="flex items-center gap-2">
        <Scale size={14} className="text-brand-600" />
        <span className="text-[12.5px] font-semibold text-ink-800">
          Evaluate “{rule.title}”
        </span>
      </div>

      <label className="mt-3 block">
        <span className="text-[11px] font-medium text-ink-600">Values</span>
        <textarea
          value={raw}
          onChange={(e) => setRaw(e.target.value)}
          rows={6}
          spellCheck={false}
          className="mt-1 w-full rounded-lg border border-ink-900/[0.10] bg-paper p-2.5 font-mono text-[11.5px] outline-none focus:border-brand-500"
        />
      </label>

      <label className="mt-2 block">
        <span className="text-[11px] font-medium text-ink-600">
          As at (optional) — evaluates the rule as it stood on that date
        </span>
        <input
          type="date"
          value={validAt}
          onChange={(e) => setValidAt(e.target.value)}
          className="mt-1 rounded-lg border border-ink-900/[0.10] bg-paper px-2.5 py-1.5 text-[12px] outline-none focus:border-brand-500"
        />
      </label>

      {parseError && <p className="mt-1.5 text-[11.5px] text-danger">{parseError}</p>}
      {error && (
        <div className="mt-2">
          <ErrorNote error={error} />
        </div>
      )}

      <div className="mt-3 flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={() => run(false)}
          disabled={busy !== null}
          className="rounded-lg border border-ink-900/[0.14] px-3.5 py-1.5 text-[12px] font-medium text-ink-700 transition hover:border-brand-500 hover:text-brand-600 disabled:opacity-50"
        >
          {busy === 'preview' ? 'Evaluating…' : 'Preview'}
        </button>
        <button
          type="button"
          onClick={() => run(true)}
          disabled={busy !== null}
          className="btn-brand rounded-lg px-3.5 py-1.5 text-[12px] font-semibold disabled:opacity-50"
        >
          {busy === 'record' ? 'Recording…' : 'Evaluate and record'}
        </button>
        {/* Stated, because the difference matters: a builder that recorded a
            receipt per keystroke would bury the real evaluations. */}
        <span className="text-[10.5px] text-ink-400">
          Preview writes nothing. Record keeps the receipt.
        </span>
      </div>

      {result && meta && (
        <div className="mt-4 border-t border-ink-900/[0.08] pt-3">
          <div className="flex items-center gap-2">
            <Icon size={16} className={meta.tone} />
            <span className={cx('text-[13px] font-semibold', meta.tone)}>{meta.label}</span>
            {result.action && <Chip variant="ink">{result.action.replace(/_/g, ' ')}</Chip>}
            {result.matched_tier !== null && (
              <Chip variant="hollow">band {result.matched_tier + 1}</Chip>
            )}
            {result.recorded === false && (
              <span className="ml-auto text-[10.5px] text-ink-400">not recorded</span>
            )}
          </div>

          <p className="mt-1.5 text-[12px] leading-relaxed text-ink-700">
            {result.explanation}
          </p>
          <p className="mt-1 text-[11px] leading-snug text-ink-500">{meta.why}</p>

          {result.exceptions_checked.length > 0 && (
            <div className="mt-3">
              <div className="text-[10px] font-semibold uppercase tracking-wide text-ink-500">
                Exceptions checked ({result.exceptions_checked.length})
              </div>
              <div className="mt-1 space-y-1">
                {result.exceptions_checked.map((e, i) => (
                  <div key={i} className="flex items-center gap-2 text-[11.5px]">
                    <span
                      className={cx(
                        'inline-block h-1.5 w-1.5 rounded-full',
                        e.fired ? 'bg-pwc-logo-bright' : 'bg-ink-300',
                      )}
                    />
                    <span className={e.fired ? 'text-ink-800' : 'text-ink-500'}>
                      {e.title ?? e.key}
                    </span>
                    <span className="text-ink-400">{e.fired ? 'applied' : 'did not apply'}</span>
                  </div>
                ))}
              </div>
              {/* The ones that did NOT fire are shown deliberately: "what was
                  considered?" is the first question an auditor asks, and only
                  the full list answers it. */}
              <p className="mt-1 text-[10.5px] leading-snug text-ink-400">
                Exceptions that did not apply are listed too — “what was considered?” cannot be
                answered by a list of only what fired.
              </p>
            </div>
          )}

          {result.authority_chain.length > 0 && (
            <div className="mt-3 flex flex-wrap items-center gap-1.5">
              <History size={11} className="text-ink-400" />
              {result.authority_chain.map((a) => (
                <Chip key={a.role} variant="hollow">
                  {a.role}: {a.who}
                </Chip>
              ))}
            </div>
          )}
        </div>
      )}
    </GlassCard>
  )
}

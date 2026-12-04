import { useMemo, useState } from 'react'
import { ArrowLeftRight, CircleCheck, Layers, Loader2, PauseCircle, TriangleAlert } from 'lucide-react'

import { api, useApi, type HelixError } from '../../lib/api'
import { Badge, Chip, Empty, ErrorNote, Section, cx } from '../../components/ui'
import { MediationDrawer } from '../../components/MediationDrawer'

/**
 * The conflict queue — every unsettled question about whether two systems are
 * describing the same thing.
 *
 * The headline is deliberately the **state breakdown**, not a ranked list. A
 * queue whose parked pile grows faster than its decided pile is telling you
 * something about the evidence you are giving people, and a list sorted by
 * confidence hides exactly that.
 *
 * `Apply decisions` is separated from deciding, and says why it is refusing
 * when it refuses. Unification will not run while any question is open, and a
 * disabled button with no explanation is how a team concludes the product is
 * broken.
 */

interface Row {
  id: string
  conflict_type: string
  state: string
  confidence: number | null
  measured_pct: number | null
  proposed_action: string
  left_ref: string
  right_ref: string
  decided: boolean
  decision_reason: string | null
  interpreted_as: string | null
  interpretation: string | null
  measurement_error: string | null
}

const STATE_TONE: Record<string, 'brand' | 'ok' | 'warn' | 'muted' | 'danger'> = {
  proposed: 'brand',
  approved: 'ok',
  rejected: 'muted',
  parked: 'warn',
}

/**
 * The mediation surface, mounted on BOTH the lake Atlas and a product Atlas.
 *
 * `productId` selects the layer. Omitted — the lake mount — the server matches
 * the shared layer exactly, so the lake steward keeps the queue they had.
 * Supplied, a product cockpit gets its own questions instead of the lake's.
 *
 * The two mounts are why this component takes the prop rather than reading it
 * from context: `useOutletContext` gives different shapes under the lake and
 * product routes, and a component that guessed which one it was under would
 * silently render an empty queue on the route it guessed wrong.
 */
export function ConflictQueue({ lakeId, productId }: { lakeId: string; productId?: string }) {
  const { data, error, loading, reload } = useApi<{
    proposals: Row[]
    counts: Record<string, number>
    open: number
  }>(() => api.reconciliationQueue(lakeId, undefined, productId), [lakeId, productId])

  const [openId, setOpenId] = useState<string | null>(null)
  const [bulk, setBulk] = useState<string | null>(null)
  const [applying, setApplying] = useState(false)
  const [applyError, setApplyError] = useState<HelixError | null>(null)
  const [applied, setApplied] = useState<{ canonical_entities: number; bridges: number } | null>(
    null,
  )

  async function apply() {
    setApplying(true)
    setApplyError(null)
    try {
      setApplied((await api.unifyLake(lakeId, productId)) as any)
      reload()
    } catch (e) {
      setApplyError(e as HelixError)
    } finally {
      setApplying(false)
    }
  }

  const rows = data?.proposals ?? []
  const counts = data?.counts ?? {}

  /**
   * The open questions, collapsed to the DISTINCT ones.
   *
   * The queue routinely asks the same question more than once — the same pair
   * surfaced by two passes is two rows and one question, and answering it
   * twice is not diligence, it is data entry. So identical questions
   * (same pair, same recommendation) collapse into one card that settles all
   * of its copies in a single call.
   *
   * What is deliberately NOT collapsed: two *different* pairs. "Is `drugs` the
   * same as `Drug`" and "is `vitals` the same as `Vital Sign`" are genuinely
   * two judgments, and the evidence for one says nothing about the other.
   * Each still gets its own answer — but from a list you can read at once,
   * with one click per answer, instead of six drawers.
   */
  const questions = useMemo(() => {
    const open = rows.filter((r) => !r.decided && r.state === 'proposed')
    const m = new Map<string, {
      key: string; action: string; type: string
      left: string; right: string
      confidence: number | null; measured: number | null
      ids: string[]
    }>()
    open.forEach((r) => {
      const key = `${r.proposed_action}|${r.left_ref}|${r.right_ref}`
      const g = m.get(key)
      if (g) g.ids.push(r.id)
      else
        m.set(key, {
          key, action: r.proposed_action, type: r.conflict_type,
          left: r.left_ref, right: r.right_ref,
          confidence: r.confidence, measured: r.measured_pct, ids: [r.id],
        })
    })
    return [...m.values()]
  }, [rows])

  const openCount = rows.filter((r) => !r.decided && r.state === 'proposed').length

  /**
   * Take every open question at its own recommendation.
   *
   * **Not one blanket decision.** A `reference` is recommended `map` and a
   * `synonymy` is recommended `accept_synonym`; sending one verdict for both
   * would approve half of them as something nobody proposed. So the open rows
   * are grouped by their OWN `proposed_action` and settled one call per action.
   *
   * This is the control a scheduled refresh needs. A Pulse rebuild raises these
   * with nobody at Compose, and answering nine of them one at a time to unblock
   * a run is the friction that stops people running the schedule at all.
   *
   * It approves what the reconciler recommended, which is the same thing the
   * per-row brand button does — nine times, in one act, with the reason saying
   * so. Anything a reviewer disagrees with is still decided individually first;
   * this only ever settles what is still open.
   */
  const [approvingAll, setApprovingAll] = useState(false)

  async function approveAll() {
    const open = rows.filter((r) => !r.decided && r.state === 'proposed')
    if (!open.length) return
    setApprovingAll(true)
    setApplyError(null)
    try {
      const byAction = new Map<string, string[]>()
      for (const r of open) {
        const list = byAction.get(r.proposed_action) ?? []
        list.push(r.id)
        byAction.set(r.proposed_action, list)
      }
      for (const [action, ids] of byAction) {
        await api.decideReconciliationMany(lakeId, {
          proposal_ids: ids,
          decision: action,
          reason:
            `Approved all: ${ids.length} question(s) taken at the reconciler's ` +
            `own recommendation (${action.replace(/_/g, ' ')}).`,
        })
      }
      reload()
    } catch (e) {
      setApplyError(e as HelixError)
    } finally {
      setApprovingAll(false)
    }
  }

  async function settle(
    g: { key: string; ids: string[]; left: string; right: string },
    decision: string,
  ) {
    setBulk(g.key + decision)
    setApplyError(null)
    try {
      await api.decideReconciliationMany(lakeId, {
        proposal_ids: g.ids,
        decision,
        reason:
          g.ids.length > 1
            ? `Settled together: the same question (${g.left} ↔ ${g.right}) was raised ${g.ids.length} times.`
            : undefined,
      })
      reload()
    } catch (e) {
      setApplyError(e as HelixError)
    } finally {
      setBulk(null)
    }
  }

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center gap-3 rounded-xl border border-ink-900/[0.08] bg-paper px-4 py-3">
        <ArrowLeftRight size={16} className="text-brand-600" />
        <span className="flex-1 text-[12.5px] leading-relaxed text-ink-600">
          Where two systems might be describing the same thing. Every one carries a number counted
          against the sources — never a model's estimate.
        </span>
        {openCount > 0 && (
          <button
            type="button"
            data-testid="conflicts-approve-all"
            disabled={approvingAll || bulk !== null}
            onClick={approveAll}
            title="Take every open question at the action the reconciler recommended for it"
            className="btn-brand shrink-0 rounded-lg px-3 py-1.5 text-[11.5px] font-semibold disabled:opacity-50"
          >
            {approvingAll ? (
              <Loader2 size={11} className="animate-spin" />
            ) : (
              `Approve all ${openCount}`
            )}
          </button>
        )}
      </div>

      {error && <ErrorNote error={error} />}
      {loading && (
        <div className="flex items-center gap-2 px-1 py-6 text-[12.5px] text-ink-500">
          <Loader2 size={14} className="animate-spin" /> Reading the queue…
        </div>
      )}

      {data && (
        <>
          <div className="grid gap-3 sm:grid-cols-4">
            {(['proposed', 'approved', 'parked', 'rejected'] as const).map((s) => (
              <div
                key={s}
                className={cx(
                  'rounded-xl border p-3',
                  s === 'proposed' && (counts[s] ?? 0) > 0
                    ? 'border-pwc-logo-bright/40 bg-pwc-logo-bright/[0.05]'
                    : 'border-ink-900/[0.08] bg-paper',
                )}
              >
                <div className="figure text-[24px] leading-none text-ink-800">
                  {counts[s] ?? 0}
                </div>
                <div className="mt-1 text-[11px] font-medium capitalize text-ink-600">{s}</div>
                {s === 'parked' && (
                  <div className="mt-0.5 text-[10.5px] leading-snug text-ink-400">
                    blocks nothing
                  </div>
                )}
              </div>
            ))}
          </div>

          {/* ---- answer them from one list, one click each ---- */}
          {questions.length > 0 && (
            <Section
              title="Decide"
              icon={<Layers size={15} />}
              sub={
                questions.length === openCount
                  ? `${openCount} open question(s)`
                  : `${openCount} open, ${questions.length} distinct — duplicates settle together`
              }
            >
              <div className="space-y-2">
                {questions.map((g) => {
                  const weak = g.measured === null && (g.confidence ?? 0) < 0.7
                  return (
                    <div
                      key={g.key}
                      className="rounded-lg border border-ink-900/[0.08] bg-paper px-3 py-2.5"
                    >
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Chip variant="hollow">{g.type.replace(/_/g, ' ')}</Chip>
                        {g.ids.length > 1 && (
                          <Badge tone="muted" title="The same question was raised more than once. One answer settles every copy.">
                            asked {g.ids.length}×
                          </Badge>
                        )}
                        {/* The evidence, stated as what it actually is. A
                            name-similarity score is not a measured overlap,
                            and a bulk control that blurs the two would be
                            selling confidence the platform does not have. */}
                        {g.measured !== null ? (
                          <Chip variant="hollow">{g.measured}% measured overlap</Chip>
                        ) : g.confidence !== null ? (
                          <Chip variant="hollow">
                            name similarity {g.confidence.toFixed(2)}
                            {weak ? ' — weak' : ''}
                          </Chip>
                        ) : (
                          <span className="flex items-center gap-1 text-[11px] text-warn">
                            <TriangleAlert size={11} /> unmeasured
                          </span>
                        )}
                      </div>
                      <div className="mt-1.5 break-all font-mono text-[11.5px] text-ink-700">
                        {g.left} <span className="text-ink-400">↔</span> {g.right}
                      </div>
                      <div className="mt-2 flex flex-wrap items-center gap-1.5">
                        <button
                          type="button"
                          disabled={bulk !== null}
                          onClick={() => settle(g, g.action)}
                          className="btn-brand rounded-lg px-3 py-1.5 text-[11.5px] font-semibold disabled:opacity-50"
                        >
                          {bulk === g.key + g.action ? (
                            <Loader2 size={11} className="animate-spin" />
                          ) : (
                            g.action.replace(/_/g, ' ')
                          )}
                        </button>
                        <button
                          type="button"
                          disabled={bulk !== null}
                          onClick={() => settle(g, 'keep_distinct')}
                          className="rounded-lg border border-ink-900/[0.14] px-3 py-1.5 text-[11.5px] text-ink-700 transition hover:border-ink-900/[0.3] disabled:opacity-50"
                        >
                          keep distinct
                        </button>
                        <button
                          type="button"
                          disabled={bulk !== null}
                          onClick={() => settle(g, 'park')}
                          className="rounded-lg border border-ink-900/[0.14] px-3 py-1.5 text-[11.5px] text-ink-600 transition hover:border-warn hover:text-warn disabled:opacity-50"
                        >
                          park
                        </button>
                        <button
                          type="button"
                          onClick={() => setOpenId(g.ids[0])}
                          className="ml-auto text-[11px] text-ink-500 underline-offset-2 hover:text-ink-900 hover:underline"
                        >
                          See the evidence
                        </button>
                      </div>
                      {weak && (
                        <p className="mt-1.5 text-[10.5px] leading-snug text-ink-500">
                          Low similarity — open the evidence before agreeing. Parking blocks
                          nothing.
                        </p>
                      )}
                    </div>
                  )
                })}
              </div>
            </Section>
          )}

          {rows.length === 0 ? (
            <Empty
              title="No identity questions"
            />
          ) : (
            <Section
              title="Questions"
              icon={<Layers size={15} />}
              sub={`${data.open} still open`}
            >
              <div className="space-y-2">
                {rows.map((r) => (
                  <button
                    key={r.id}
                    type="button"
                    onClick={() => setOpenId(r.id)}
                    className="flex w-full items-center gap-3 rounded-lg border border-ink-900/[0.08] bg-paper p-3 text-left transition hover:border-pwc-logo-bright/50 hover:shadow-sm"
                  >
                    <span className="min-w-0 flex-1">
                      <span className="flex flex-wrap items-center gap-1.5">
                        <Badge tone={STATE_TONE[r.state] ?? 'muted'}>{r.state}</Badge>
                        <Chip variant="hollow">{r.conflict_type.replace(/_/g, ' ')}</Chip>
                        {r.state === 'parked' && (
                          <PauseCircle size={12} className="text-ink-400" />
                        )}
                      </span>
                      <span className="mt-1 block truncate font-mono text-[11px] text-ink-600">
                        {r.left_ref} <span className="text-ink-400">↔</span> {r.right_ref}
                      </span>
                      {r.decision_reason && (
                        <span className="mt-0.5 block truncate text-[11px] italic text-ink-500">
                          “{r.decision_reason}”
                        </span>
                      )}
                      {/* How that sentence was read. Shown NEXT to the words,
                        * never instead of them: a reviewer seeing "ask Priya"
                        * on a parked row has to be able to tell whether a
                        * person parked it or a model read it that way, and to
                        * disagree with the reading without losing the words. */}
                      {r.interpretation && (
                        <span className="mt-0.5 block truncate text-[10.5px] text-ink-400">
                          read as{' '}
                          <span className="font-mono text-ink-500">
                            {r.interpreted_as}
                          </span>{' '}
                          — {r.interpretation}
                        </span>
                      )}
                    </span>
                    <span className="shrink-0 text-right">
                      {r.measured_pct !== null ? (
                        <>
                          <span className="figure text-[18px] leading-none text-ink-800">
                            {r.measured_pct}%
                          </span>
                          <span className="mt-0.5 block text-[10px] text-ink-400">overlap</span>
                        </>
                      ) : (
                        <span className="flex items-center gap-1 text-[11px] text-warn">
                          <TriangleAlert size={11} /> unmeasured
                        </span>
                      )}
                    </span>
                  </button>
                ))}
              </div>
            </Section>
          )}

          {/* ---- applying, kept separate from deciding ---- */}
          {applyError && <ErrorNote error={applyError} />}
          {applied ? (
            <div className="flex items-start gap-2 rounded-xl border border-ok/30 bg-ok/[0.06] p-4">
              <CircleCheck size={16} className="mt-0.5 shrink-0 text-ok" />
              <div className="text-[12.5px] leading-relaxed text-ink-700">
                Applied — <span className="figure">{applied.canonical_entities}</span> canonical
                entities and <span className="figure">{applied.bridges}</span> bridges. The source
                records survive underneath, so “which system said this?” is still answerable.
              </div>
            </div>
          ) : (
            <div className="flex flex-wrap items-center gap-3 rounded-xl border border-ink-900/[0.08] bg-paper px-4 py-3">
              <span className="text-[11.5px] leading-relaxed text-ink-500">
                {/* NOT a required step, and it used to read as one.
                  * Deciding from the generate flow already settles the question
                  * AND resumes the run, so in the ordinary case nothing is left
                  * to apply. This bar exists for the case where the resume was
                  * refused — a missing `compile.run` capability is the common
                  * one — and the run is sitting in `blocked` with the decision
                  * already recorded. Presenting it as a mandatory second click
                  * made every settled question look half-finished. */}
                {data.open > 0
                  ? `${data.open} question${data.open === 1 ? '' : 's'} still open. Applying is refused until every one is decided or parked — an unresolved question must never be guessed past.`
                  : 'Already settled from the generate flow? Nothing to do here. Use this only if that run did not continue on its own — it writes the approved decisions into the graph.'}
              </span>
              <button
                type="button"
                onClick={apply}
                disabled={applying || data.open > 0}
                className="btn-brand ml-auto shrink-0 rounded-lg px-4 py-2 text-[12.5px] font-semibold disabled:cursor-not-allowed disabled:opacity-50"
              >
                {applying ? (
                  <span className="flex items-center gap-2">
                    <Loader2 size={13} className="animate-spin" /> Applying…
                  </span>
                ) : (
                  data.open > 0 ? 'Apply decisions' : 'Finish the blocked run'
                )}
              </button>
            </div>
          )}
        </>
      )}

      {openId && (
        <MediationDrawer
          proposalId={openId}
          onClose={() => setOpenId(null)}
          onDecided={reload}
        />
      )}
    </div>
  )
}

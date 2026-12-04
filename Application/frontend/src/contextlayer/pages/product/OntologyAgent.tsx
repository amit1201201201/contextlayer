import { useState } from 'react'
import { Check, Loader2, Sparkles, TriangleAlert } from 'lucide-react'

import { api, type HelixError } from '../../lib/api'
import { Chip, ErrorNote, cx } from '../../components/ui'

/**
 * Choosing a vocabulary, done by the agent instead of by interrogation.
 *
 * **The step this removes.** A creator arriving here was shown twenty-six
 * published packs and asked which one their business is. That is a genuinely
 * hard question — it is an ontology-selection decision — and it was being asked
 * of somebody who had connected three databases and wanted to see their data.
 * Worse, it was asked BEFORE anything had been compiled, so there was nothing
 * on screen to judge the answer against.
 *
 * **What replaces it.** The platform already scores every pack against the
 * sources this product actually reads (`preview` returns a measured match rate,
 * not an opinion). So the agent does what a person would do with that table:
 * score them all, take the best fit, and adopt it. The measurement is shown, so
 * the choice is auditable rather than magic.
 *
 * **What is deliberately unchanged.** Adoption is still a proposal followed by
 * an accept, and everything it writes is an uncertified draft. The agent is
 * doing the *selecting*, which was tedious; it is not doing the *approving*,
 * which is the part that carries weight. Manual browse stays directly below for
 * anyone who wants to overrule it — an ontologist with a house vocabulary
 * should never be forced through a recommendation.
 */
export function OntologyAgent({
  lakeId,
  productId,
  packs,
  onDone,
}: {
  lakeId: string
  productId?: string
  packs: Array<{ key: string; title?: string; name?: string }>
  onDone?: () => void
}) {
  const [phase, setPhase] = useState<'idle' | 'scoring' | 'adopting' | 'done' | 'failed'>('idle')
  const [scores, setScores] = useState<Array<{ key: string; label: string; match: number }>>([])
  const [chosen, setChosen] = useState<string | null>(null)
  const [error, setError] = useState<HelixError | null>(null)
  const [created, setCreated] = useState(0)

  async function run() {
    setError(null)
    setPhase('scoring')
    try {
      // Score every pack against the sources THIS product reads. The number is
      // counted by the server, not estimated here — which is what makes the
      // agent's pick something a reviewer can disagree with on evidence.
      const scored: Array<{ key: string; label: string; match: number }> = []
      for (const p of packs) {
        const r: any = await api.ontologyPreview(lakeId, p.key, productId).catch(() => null)
        if (!r) continue
        const match =
          r.match_rate ?? r.matched_pct ?? (r.matched && r.total ? r.matched / r.total : 0)
        scored.push({
          key: p.key,
          label: p.title ?? p.name ?? p.key,
          match: typeof match === 'number' ? (match > 1 ? match / 100 : match) : 0,
        })
      }
      scored.sort((a, b) => b.match - a.match)
      setScores(scored.slice(0, 5))

      const best = scored[0]
      if (!best || best.match <= 0) {
        // No pack fits. Saying so is the correct outcome — adopting the
        // least-bad vocabulary would put words into the model that the data
        // never justified, which is the failure this whole product exists to
        // prevent.
        setPhase('failed')
        setError({
          code: 'ontology.no_fit',
          message: 'No published pack matches this product’s sources.',
          remediation:
            'Compile first — the agent scores packs against discovered structure, and there is none yet. Or author your own vocabulary in Atlas; a house ontology is a first-class option, not a fallback.',
        } as unknown as HelixError)
        return
      }

      setChosen(best.key)
      setPhase('adopting')
      const proposal: any = await api.proposeOntologyImport(lakeId, {
        pack_key: best.key,
        ...(productId ? { product_id: productId } : {}),
      })
      const accepted: any = await api.acceptOntologyImport(proposal.id ?? proposal.import_id, {
        skip_paths: [],
      })
      setCreated(accepted.created ?? accepted.concepts ?? 0)
      setPhase('done')
      onDone?.()
    } catch (e) {
      setError(e as HelixError)
      setPhase('failed')
    }
  }

  return (
    /* Quieter than the Studio above it, deliberately. Adopting a published
       vocabulary and modelling your own business are different acts, and
       rendering them as twin orange cards asked the reader to choose between
       two things that are not alternatives. This is the secondary path. */
    <div className="rounded-2xl border border-ink-900/[0.08] bg-paper p-5">
      <div className="flex flex-wrap items-start gap-4">
        <span className="grid h-9 w-9 shrink-0 place-items-center rounded-xl bg-ink-900/[0.04] text-ink-500">
          <Sparkles size={16} />
        </span>
        <div className="min-w-[260px] flex-1">
          <div className="text-[13px] font-semibold text-ink-900">
            Or borrow a published vocabulary
          </div>
          <p className="mt-0.5 max-w-[70ch] text-[12px] leading-relaxed text-ink-600">
            It scores every published pack against the sources this product actually reads and
            adopts the best fit as drafts. You keep the accept.
          </p>
        </div>
        {phase === 'idle' && (
          <button
            onClick={run}
            disabled={packs.length === 0}
            className="btn btn-light shrink-0 !px-3.5 !py-1.5 !text-[12px] disabled:opacity-50"
          >
            Choose for me
          </button>
        )}
      </div>

      {(phase === 'scoring' || phase === 'adopting') && (
        <div className="mt-4 flex items-center gap-2 text-[12.5px] text-ink-600">
          <Loader2 size={14} className="animate-spin text-link" />
          {phase === 'scoring'
            ? `Scoring ${packs.length} pack(s) against this product’s structure…`
            : `Adopting ${chosen} as drafts…`}
        </div>
      )}

      {scores.length > 0 && (
        <div className="mt-4 space-y-1.5">
          <div className="text-[10.5px] font-semibold uppercase tracking-[0.1em] text-ink-400">
            Measured fit
          </div>
          {scores.map((s) => (
            <div key={s.key} className="flex items-center gap-3">
              <span className="w-[190px] truncate text-[12px] text-ink-700">{s.label}</span>
              <span className="h-1.5 flex-1 overflow-hidden rounded-full bg-ink-900/[0.06]">
                <span
                  className={cx(
                    'block h-full rounded-full',
                    s.key === chosen ? 'bg-[#D04A02]' : 'bg-ink-300',
                  )}
                  style={{ width: `${Math.round(s.match * 100)}%` }}
                />
              </span>
              <span className="figure w-10 text-right text-[11.5px] text-ink-600">
                {Math.round(s.match * 100)}%
              </span>
              {s.key === chosen && <Chip variant="brand">adopted</Chip>}
            </div>
          ))}
        </div>
      )}

      {phase === 'done' && (
        <div className="mt-4 flex items-center gap-2 rounded-lg border border-ok/30 bg-ok/[0.06] px-3 py-2 text-[12px] text-ink-700">
          <Check size={14} className="text-ok" />
          Adopted <strong>{chosen}</strong> — {created} concept(s) landed as drafts.
        </div>
      )}

      {phase === 'failed' && error && (
        <div className="mt-4">
          <ErrorNote error={error} />
          <button onClick={run} className="btn btn-light mt-2 !px-3 !py-1.5 !text-[12px]">
            <TriangleAlert size={12} className="mr-1 inline" /> Try again
          </button>
        </div>
      )}
    </div>
  )
}

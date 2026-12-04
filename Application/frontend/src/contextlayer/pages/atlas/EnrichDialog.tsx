import { useEffect, useState } from 'react'
import {
  Boxes,
  FileCode2,
  GitBranch,
  Layers,
  Loader2,
  Pencil,
  ShieldCheck,
  Sparkles,
  Table2,
  X,
} from 'lucide-react'

import { api, useApi, type HelixError } from '../../lib/api'
import { Chip, ErrorNote, cx } from '../../components/ui'

/**
 * Enrich descriptions — the dialog you decide from, not the one you regret.
 *
 * Three things it does that a plain "Generate with AI" button does not, and
 * each of them exists because of a specific way the plain button goes wrong:
 *
 * · **The scope is chosen and priced before anything runs.** A cost shown after
 *   the spend is an invoice. This says how many assets match and how many model
 *   calls that is, and it re-prices the moment you change the scope.
 * · **What the agent reads is listed.** *"AI will write your descriptions"* is a
 *   promise nobody can evaluate. The honest answer to *"will it be any good?"*
 *   is *it depends what it can see* — so what it can see is on the screen.
 * · **House context is an input.** A model that does not know what business
 *   this is writes generically correct sentences nobody recognises.
 *
 * And the thing it deliberately does NOT do: apply anything. Every draft lands
 * as an assist awaiting a steward, because the accept rate is what makes the
 * 50% kill switch a measurement rather than a slogan.
 */

const SCOPES: Array<{ value: 'top_25' | 'top_50' | 'all'; label: string; why: string }> = [
  {
    value: 'top_25',
    label: 'Top 25%',
    why: 'The most connected quarter — the tables everything else joins to.',
  },
  { value: 'top_50', label: 'Top 50%', why: 'Half the estate, most-connected first.' },
  { value: 'all', label: 'Everything', why: 'Every asset in scope, most-connected first.' },
]

const READ_ICON: Record<string, typeof Table2> = {
  schema: Table2,
  lineage: GitBranch,
  relationships: Boxes,
  existing: Layers,
  grain: FileCode2,
}

export function EnrichDialog({
  lakeId,
  productId,
  onClose,
  onDone,
}: {
  lakeId: string
  productId?: string
  onClose: () => void
  onDone: () => void
}) {
  const [scope, setScope] = useState<'top_25' | 'top_50' | 'all'>('top_25')
  const [onlyMissing, setOnlyMissing] = useState(true)
  const [instruction, setInstruction] = useState('')
  const [editingInstruction, setEditingInstruction] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<HelixError | null>(null)
  const [result, setResult] = useState<string | null>(null)

  const preview = useApi<any>(
    () => api.enrichPreview(lakeId, { scope, only_missing: onlyMissing, product_id: productId }),
    [lakeId, scope, onlyMissing, productId],
  )

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  const p = preview.data
  const willEnrich = p?.will_enrich ?? 0

  async function run() {
    setBusy(true)
    setError(null)
    try {
      const r: any = await api.draftDescriptions(lakeId, {
        limit: Math.max(1, Math.min(willEnrich || 1, 40)),
        use_model: true,
        only_missing: onlyMissing,
        instruction: instruction.trim() || undefined,
      })
      setResult(
        r.drafted === 0
          ? 'Nothing was drafted — every asset in scope already has a description, or a draft is already waiting for you.'
          : `${r.drafted} draft(s) ready for review. ${r.model}`,
      )
      onDone()
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="fixed inset-0 z-50 grid place-items-center p-4">
      <div className="absolute inset-0 bg-ink-900/25 backdrop-blur-[2px]" onClick={onClose} />

      <div
        role="dialog"
        aria-modal="true"
        aria-label="Enrich descriptions"
        className="relative flex max-h-[88vh] w-full max-w-[620px] flex-col overflow-hidden rounded-2xl border border-ink-900/10 bg-paper shadow-overlay"
      >
        <header className="flex items-start justify-between gap-3 border-b border-ink-900/[0.07] px-5 py-4">
          <div>
            <h2 className="heading-intro">Enrich descriptions</h2>
            <p className="mt-0.5 text-[11.5px] text-ink-500">
              Drafted by AI. Applied by you — nothing here writes to the graph.
            </p>
          </div>
          <button onClick={onClose} className="btn btn-ghost !p-1.5" aria-label="Close">
            <X size={16} />
          </button>
        </header>

        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
          {/* ---- scope ---- */}
          <section className="rounded-xl border border-ink-900/[0.08] p-3.5">
            <div className="flex flex-wrap items-center gap-3">
              <span className="text-[10.5px] font-semibold uppercase tracking-[0.1em] text-ink-500">
                Scope
              </span>
              <div className="flex flex-wrap gap-1">
                {SCOPES.map((s) => (
                  <button
                    key={s.value}
                    type="button"
                    title={s.why}
                    onClick={() => setScope(s.value)}
                    className={cx(
                      'rounded-lg border px-2.5 py-1 text-[11.5px] transition',
                      scope === s.value
                        ? 'border-pwc-logo-bright bg-pwc-logo-bright/[0.06] font-medium text-link'
                        : 'border-ink-900/[0.12] text-ink-600 hover:border-ink-900/[0.22]',
                    )}
                  >
                    {s.label}
                  </button>
                ))}
              </div>
              <label className="ml-auto flex cursor-pointer items-center gap-1.5 text-[11.5px] text-ink-600">
                <input
                  type="checkbox"
                  checked={onlyMissing}
                  onChange={(e) => setOnlyMissing(e.target.checked)}
                />
                only those without a description
              </label>
            </div>

            <p className="mt-2 text-[11px] leading-relaxed text-ink-500">
              {SCOPES.find((s) => s.value === scope)?.why}{' '}
              <span className="text-ink-400">
                Ranked by how connected each asset is — a table six things join to
                is one people ask about; a table nothing references is not.
              </span>
            </p>
          </section>

          {/* ---- what the model is actually reading ----
              A description that appears with no account of where it came from
              is indistinguishable from a guess, and a steward reviewing thirty
              of them has no basis to trust any. Naming the evidence up front is
              what makes the review a judgement rather than a coin toss — and
              every signal listed is one the platform genuinely has, which is
              why query history is absent and document evidence is present. */}
          <details className="mt-3 rounded-xl border border-ink-900/[0.08] bg-paper p-3.5">
            <summary className="flex cursor-pointer items-center gap-2 text-[12.5px] font-medium text-ink-700">
              <ShieldCheck size={13} className="text-ink-400" />
              How these descriptions are generated
            </summary>
            <ul className="mt-3 space-y-2.5">
              {[
                {
                  t: 'Schema and column names',
                  d: 'Structure, data types, nullability and declared keys.',
                },
                {
                  t: 'Declared relationships',
                  d: 'The foreign keys a table joins through, and what it joins to.',
                },
                {
                  t: 'Document evidence',
                  d: 'Passages from connected policies and specifications, cited.',
                },
                {
                  t: 'Glossary terms',
                  d: 'Business terms already defined in this lake.',
                },
                {
                  t: 'Existing metadata',
                  d: 'Current descriptions, tags and owners — never silently overwritten.',
                },
              ].map((s) => (
                <li key={s.t} className="flex gap-2.5">
                  <span className="mt-[3px] h-1.5 w-1.5 shrink-0 rounded-full bg-[#D04A02]" />
                  <span>
                    <span className="block text-[12px] font-medium text-ink-800">{s.t}</span>
                    <span className="block text-[11.5px] leading-snug text-ink-500">{s.d}</span>
                  </span>
                </li>
              ))}
            </ul>
          </details>

          {/* ---- what matches ---- */}
          <section className="mt-3 rounded-xl border border-ink-900/[0.08] p-3.5">
            {preview.loading && (
              <div className="flex items-center gap-2 text-[12px] text-ink-500">
                <Loader2 size={13} className="animate-spin" /> Counting…
              </div>
            )}
            {preview.error && <ErrorNote error={preview.error} />}
            {p && (
              <>
                <div className="flex flex-wrap items-baseline gap-2">
                  <Sparkles size={14} className="text-brand-600" />
                  <span className="text-[13px] font-semibold text-ink-800">
                    {p.matched} asset{p.matched === 1 ? '' : 's'} match your scope
                  </span>
                  {p.capped && (
                    <Chip variant="hollow">
                      capped at {p.cap} this run
                    </Chip>
                  )}
                </div>
                {p.sample?.length > 0 && (
                  <div className="mt-2 flex flex-wrap gap-1.5">
                    {p.sample.map((s: any) => (
                      <Chip key={s.path} variant="hollow">
                        {s.title}
                      </Chip>
                    ))}
                    {p.matched > p.sample.length && (
                      <span className="self-center text-[11px] text-ink-400">
                        +{p.matched - p.sample.length} more
                      </span>
                    )}
                  </div>
                )}
              </>
            )}
          </section>

          {/* ---- what the agent reads ---- */}
          <section className="mt-3 rounded-xl border border-ink-900/[0.08] bg-paper-50 p-3.5">
            <div className="flex items-center gap-2">
              <ShieldCheck size={14} className="text-ink-400" />
              <span className="text-[12.5px] font-semibold text-ink-800">
                What the agent reads before writing
              </span>
            </div>
            <div className="mt-2.5 space-y-2">
              {(p?.reads_before_writing ?? []).map((r: any) => {
                const Icon = READ_ICON[r.key] ?? Layers
                return (
                  <div key={r.key} className="flex gap-2.5">
                    <span className="mt-0.5 grid h-6 w-6 shrink-0 place-items-center rounded-md border border-ink-900/[0.08] bg-paper">
                      <Icon size={12} className="text-ink-500" />
                    </span>
                    <div className="min-w-0">
                      <div className="text-[12px] font-medium text-ink-800">{r.label}</div>
                      <div className="text-[11px] leading-snug text-ink-500">{r.detail}</div>
                    </div>
                  </div>
                )
              })}
            </div>
            <p className="mt-2.5 border-t border-ink-900/[0.06] pt-2 text-[10.5px] leading-relaxed text-ink-400">
              Grain, tags, the time axis and query patterns are <strong>derived</strong> from
              this — free, deterministic and re-checkable. A model is asked for one thing
              only: the sentence. A sentence that just restates the table name is discarded.
            </p>
          </section>

          {/* ---- house context ---- */}
          <section className="mt-3 rounded-xl border border-ink-900/[0.08] p-3.5">
            <div className="flex items-center gap-2">
              <span className="text-[10.5px] font-semibold uppercase tracking-[0.1em] text-ink-500">
                Custom instruction
              </span>
              <button
                type="button"
                onClick={() => setEditingInstruction((v) => !v)}
                className="ml-auto inline-flex items-center gap-1 text-[11.5px] text-link hover:underline"
              >
                <Pencil size={11} /> {editingInstruction ? 'Done' : 'Edit'}
              </button>
            </div>
            {editingInstruction ? (
              <textarea
                value={instruction}
                onChange={(e) => setInstruction(e.target.value)}
                rows={4}
                maxLength={2000}
                placeholder="What business is this? What do its words mean? e.g. 'MedAssist is a hospital group. A restricted agent is an antibiotic needing sign-off before the first dose.'"
                className="field-input mt-2 w-full text-[12px] leading-relaxed"
              />
            ) : (
              <p className="mt-1.5 text-[11.5px] leading-relaxed text-ink-500">
                {instruction.trim() || (
                  <span className="text-ink-400">
                    None. The agent will use business vocabulary it infers from the schema
                    alone — correct, but generic.
                  </span>
                )}
              </p>
            )}
          </section>

          {error && (
            <div className="mt-3">
              <ErrorNote error={error} />
            </div>
          )}
          {result && (
            <div className="mt-3 rounded-xl border border-ok/25 bg-ok/[0.06] p-3 text-[12px] leading-relaxed text-ink-700">
              {result}
            </div>
          )}
        </div>

        <footer className="flex flex-wrap items-center gap-3 border-t border-ink-900/[0.07] bg-paper-50 px-5 py-3.5">
          <span className="text-[11.5px] text-ink-500">
            {willEnrich > 0 ? (
              <>
                <strong className="text-ink-800">
                  {p?.estimated_model_calls ?? 1} model call
                  {(p?.estimated_model_calls ?? 1) === 1 ? '' : 's'}
                </strong>{' '}
                for {willEnrich} asset{willEnrich === 1 ? '' : 's'} — batched into one
                prompt, because the instructions are the expensive part.
              </>
            ) : (
              'Nothing in scope to enrich.'
            )}
          </span>
          <div className="ml-auto flex items-center gap-2">
            <button className="btn btn-light" onClick={onClose}>
              {result ? 'Close' : 'Cancel'}
            </button>
            <button
              className="btn btn-brand"
              disabled={busy || willEnrich === 0 || Boolean(result)}
              onClick={run}
            >
              {busy ? <Loader2 size={14} className="animate-spin" /> : <Sparkles size={14} />}
              {busy ? 'Drafting…' : 'Enrich now'}
            </button>
          </div>
        </footer>
      </div>
    </div>
  )
}

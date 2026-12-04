import { Calculator, Ban, CalendarClock, Landmark, ShieldAlert } from 'lucide-react'
import { api, useApi } from '../../lib/api'
import { Badge, ErrorNote, Loading, Section, cx } from '../../components/ui'
import { ShelfHeader } from './CatalogueHub'

/**
 * Governed reference tools — **the no-LLM-math law, made operational.**
 *
 * The rule is simple and absolute: deterministic arithmetic belongs in a dated
 * table, never in a model. A model that computes a working-day count, an FX
 * conversion or a tax slab is guessing, and a guess that looks like a
 * calculation is the most expensive kind of wrong — nobody double-checks a
 * number that arrived formatted to two decimal places.
 *
 * Two properties of these tools carry the weight:
 *
 * * **Effective dating.** A tax slab that changed in April must still compute
 *   March correctly. A tool that silently uses today's table for a historical
 *   question produces a confidently wrong answer that no audit can trace back
 *   to a decision, because no decision was made.
 * * **Refusal, not fallback.** A tool with no dataset returns nothing. It does
 *   not quietly ask a model instead — that would reintroduce exactly the
 *   failure the law exists to prevent, at the moment nobody is watching.
 */

const ICONS: Record<string, typeof Calculator> = {
  fx_rate: Landmark,
  fiscal_calendar: CalendarClock,
  tax_table: Calculator,
}

export function ReferenceTools() {
  const { data, error, loading } = useApi<any>(() => api.referenceTools(), [])
  const tools: any[] = data?.tools ?? []

  return (
    <div className="space-y-5 animate-fade-up">
      <ShelfHeader
        icon={<Calculator size={15} />}
        eyebrow="Reference Tools"
        title="Reference tools"
        sub="Manage trusted datasets for deterministic answers."
        right={
          <div className="rounded-xl border border-ink-900/[0.08] bg-paper/80 px-4 py-3 backdrop-blur-sm">
            <div className="text-[10.5px] font-semibold uppercase tracking-[0.14em] text-ink-500">
              Datasets loaded
            </div>
            <div className="mt-1 flex items-baseline gap-2">
              <span className="figure text-[30px] leading-none">{data?.loaded_count ?? 0}</span>
              <span className="text-[12px] text-ink-400">of {tools.length}</span>
            </div>
          </div>
        }
      />

      {loading && <Loading rows={3} />}
      {error && <ErrorNote error={error} />}

      {data && (
        <>
          <div className="flex items-start gap-3 rounded-xl border border-brand-500/25 bg-brand-50/60 px-4 py-3.5">
            <ShieldAlert size={17} className="mt-0.5 shrink-0 text-brand-600" />
            <p className="text-[12.5px] leading-relaxed text-ink-700" title={data.law}>
              {String(data.law).split('. ')[0]}.
            </p>
          </div>

          <div className="stagger grid gap-4 md:grid-cols-3">
            {tools.map((t) => {
              const Icon = ICONS[t.key] ?? Calculator
              return (
                <div key={t.key} className="tile p-5">
                  <div className="flex items-start gap-3">
                    <span
                      className={cx(
                        'flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border',
                        t.has_dataset
                          ? 'border-ok/20 bg-ok/[0.07] text-ok'
                          : 'border-ink-900/[0.08] bg-ink-900/[0.03] text-ink-400',
                      )}
                    >
                      <Icon size={18} />
                    </span>
                    <div className="min-w-0">
                      <div className="font-mono text-[12.5px] font-semibold text-ink-900">
                        {t.key}
                      </div>
                      <p className="mt-0.5 text-[12px] leading-snug text-ink-500">{t.description}</p>
                    </div>
                  </div>

                  <div className="mt-3 flex flex-wrap items-center gap-1.5">
                    <Badge tone={t.has_dataset ? 'ok' : 'muted'}>{t.status}</Badge>
                    {t.effective_dated && (
                      <span
                        className="chip chip-light"
                        title="A tax slab that changed in April must still compute March correctly. Without effective dating, a historical question silently gets today's answer."
                      >
                        effective-dated
                      </span>
                    )}
                  </div>

                  {t.dataset ? (
                    <dl className="mt-3 space-y-1 border-t border-ink-900/[0.06] pt-2.5 text-[11.5px]">
                      <div className="flex justify-between">
                        <dt className="text-ink-500">Rows</dt>
                        <dd className="font-mono text-ink-800">
                          {Number(t.dataset.rows).toLocaleString()}
                        </dd>
                      </div>
                      <div className="flex justify-between">
                        <dt className="text-ink-500">Covers</dt>
                        <dd className="font-mono text-[11px] text-ink-800">
                          {t.dataset.earliest} → {t.dataset.latest}
                        </dd>
                      </div>
                    </dl>
                  ) : (
                    <div className="mt-3 flex items-start gap-2 border-t border-ink-900/[0.06] pt-2.5">
                      <Ban size={12} className="mt-0.5 shrink-0 text-ink-400" />
                      <p className="text-[11px] leading-snug text-ink-500">{t.degrades_to}</p>
                    </div>
                  )}
                </div>
              )
            })}
          </div>

          <Section title="Why this shelf exists at all" icon={<ShieldAlert size={15} />}>
            <div className="grid gap-4 sm:grid-cols-3">
              {[
                [
                  'The parameter-only surface',
                  'An agent supplies values, never computation text. There is no API path from a model to the formula — which is what makes attestation mechanical rather than a judgement call.',
                ],
                [
                  'Refusal beats a plausible number',
                  'A missing dataset returns nothing. A fallback to a model would produce a number in the right format, in the right units, and wrong — the one failure nobody catches downstream.',
                ],
                [
                  'Dated, not current',
                  'Every lookup carries the date it applies to. “What was the rate then?” and “what is it now?” are different questions, and only one of them has a single answer.',
                ],
              ].map(([k, v]) => (
                <div key={k}>
                  <div className="text-[12.5px] font-semibold text-ink-900">{k}</div>
                  <p className="mt-1 text-[12px] leading-relaxed text-ink-500">{v}</p>
                </div>
              ))}
            </div>
          </Section>
        </>
      )}
    </div>
  )
}

import { useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { AlertTriangle, Coins, Cpu, Wallet } from 'lucide-react'
import { api, useApi } from '../../lib/api'
import { Badge, Empty, ErrorNote, Loading, Segmented, cx } from '../../components/ui'
import { MetricStrip, PageHero, SectionHead, StatTile } from '../../components/patterns'
import {
  AreaTrend,
  ChartFrame,
  DonutChart,
  HBars,
  StackedColumns,
  VIZ,
  compact,
} from '../../components/charts'

/**
 * What the estate costs, and what is driving it.
 *
 * `helix_model_calls` has recorded provider, model, product, slot and token
 * counts since models were wired in. Nothing could turn any of it into money,
 * because a price is not a fact about a call — it is a commercial term somebody
 * agreed, it differs per model, and it changes. So the rates live in their own
 * table, dated, and this page is the two halves of that: what was spent, and
 * what a token costs.
 *
 * **AN UNPRICED MODEL IS NEVER SHOWN AS FREE.** Tokens whose model has no rate
 * contribute nothing to the total, and the page says so at the top rather than
 * quietly reporting a number that is too small. A cost report that understates
 * is worse than one that refuses: somebody puts the understated figure in a
 * budget.
 *
 * **Per-consumer figures are an ALLOCATION and are labelled as one.** Spend is
 * measured against a product — the runtime knows a retrieval was for `HR Use
 * Case Product`, and a product's graph is built once and answers everybody. A
 * consumer's share is its share of that product's consumption calls. Presenting
 * that as metered would invite somebody to bill on it.
 */

const WINDOWS = [
  { value: '7d', label: '7 days' },
  { value: '30d', label: '30 days' },
  { value: '90d', label: '90 days' },
  { value: 'all', label: 'All time' },
] as const

function sinceFor(w: string): string | undefined {
  if (w === 'all') return undefined
  const days = w === '7d' ? 7 : w === '30d' ? 30 : 90
  return new Date(Date.now() - days * 86_400_000).toISOString()
}

/** Money, at the precision a per-million rate actually resolves to. */
function money(n: number | null | undefined, currency = 'USD') {
  const v = Number(n ?? 0)
  const sym = currency === 'USD' ? '$' : currency === 'GBP' ? '£' : currency === 'EUR' ? '€' : ''
  // Four places below a dollar: at $0.25 per million tokens a real day of use
  // lands in the cents, and rounding it to 2 shows every product as $0.00.
  return `${sym}${v < 1 ? v.toFixed(4) : v.toLocaleString(undefined, { maximumFractionDigits: 2 })}`
}

export function FinOps() {
  const [params, setParams] = useSearchParams()
  const tab = params.get('tab') === 'rates' ? 'rates' : 'spend'
  const [win, setWin] = useState<string>('30d')

  /* MEMOISED ON THE WINDOW, NOT COMPUTED EACH RENDER.
   *
   * `sinceFor` reads `Date.now()`, so an unmemoised call returns a different
   * ISO string every render — a new dependency, a new fetch, another render.
   * The page never left its loading skeleton and quietly hammered three
   * endpoints; `networkidle` never settled either, which is how it showed up. */
  const since = useMemo(() => sinceFor(win), [win])
  const { data, error, loading } = useApi<any>(
    () => api.finopsSummary({ since }), [since],
  )
  const { data: alloc } = useApi<any>(() => api.finopsConsumers({ since }), [since])
  const { data: prices, reload } = useApi<any>(() => api.finopsPrices(), [])

  const totals = data?.totals ?? {}
  const models: any[] = prices?.models ?? []
  const unpriced = models.filter((m) => !m.priced && m.calls > 0)

  const daily = useMemo(() => {
    const rows: any[] = data?.daily ?? []
    return {
      labels: rows.map((r) => new Date(r.day).toLocaleDateString(undefined, { day: 'numeric', month: 'short' })),
      cost: rows.map((r) => r.cost),
      any: rows.length > 1,
    }
  }, [data])

  const byProduct = useMemo(
    () =>
      (data?.by_product ?? [])
        .filter((p: any) => p.cost > 0 || p.input_tokens > 0)
        .slice(0, 10),
    [data],
  )

  const tokenSplit = useMemo(() => {
    const rows = byProduct.slice(0, 10)
    return {
      labels: rows.map((r: any) => (r.name.length > 14 ? `${r.name.slice(0, 14)}…` : r.name)),
      series: [
        { label: 'Input', color: VIZ.series[1], values: rows.map((r: any) => r.input_tokens) },
        { label: 'Output', color: VIZ.accent, values: rows.map((r: any) => r.output_tokens) },
      ],
      any: rows.length > 0,
    }
  }, [byProduct])

  if (loading) return <Loading rows={6} />
  if (error) return <ErrorNote error={error} />

  return (
    <div className="animate-fade-up" data-testid="finops">
      <PageHero
        title={tab === 'rates' ? 'Model rates' : 'Spend'}
        sub={
          tab === 'rates'
            ? 'Manage the rates used to calculate model costs.'
            : 'Track model costs and the products driving them.'
        }
        actions={
          <Segmented
            size="sm"
            ariaLabel="Section"
            value={tab}
            onChange={(v: string) =>
              setParams(v === 'rates' ? { tab: 'rates' } : {}, { replace: true })
            }
            options={[
              { value: 'spend', label: 'Spend' },
              { value: 'rates', label: 'Model rates' },
            ]}
          />
        }
      />

      {tab === 'spend' ? (
        <>
          {/* SAID FIRST, because it changes what every figure below means. */}
          {unpriced.length > 0 && (
            <div
              className="panel mb-4 overflow-hidden"
              style={{ borderLeft: '3px solid #B26A00' }}
              data-testid="finops-unpriced"
            >
              <div className="flex items-start gap-3 p-4">
                <span
                  className="mt-px flex h-7 w-7 shrink-0 items-center justify-center rounded-[9px]"
                  style={{ background: '#B26A0014', color: '#B26A00' }}
                >
                  <AlertTriangle size={15} />
                </span>
                <div>
                  <p className="font-display text-[13.5px] font-semibold text-ink-900">
                    {unpriced.length} model(s) have no rate, so their tokens cost nothing here.
                  </p>
                  <p className="mt-1 text-[12px] leading-relaxed text-ink-600">
                    {unpriced.map((m) => `${m.provider}/${m.model_name}`).join(', ')} —{' '}
                    {compact(totals.unpriced_tokens ?? 0)} tokens are outside the total below.
                    Set a rate under <b>Model rates</b> and it will be applied back to the first
                    call.
                  </p>
                </div>
              </div>
            </div>
          )}

          <div className="hx-summary-band">
            <MetricStrip cols={5}>
              <StatTile label="Spend" value={money(totals.cost)} tone="brand"
                caption={win === 'all' ? 'All recorded calls' : `Last ${win.replace('d', ' days')}`} />
              <StatTile label="Input tokens" value={compact(totals.input_tokens ?? 0)} tone="muted"
                caption="Prompt and context" />
              <StatTile label="Output tokens" value={compact(totals.output_tokens ?? 0)} tone="muted"
                caption="Completion" />
              <StatTile label="Model calls" value={compact(totals.calls ?? 0)} tone="muted"
                caption={`${byProduct.length} product(s) spending`} />
              <StatTile
                label="Unpriced"
                value={compact(totals.unpriced_tokens ?? 0)}
                tone={(totals.unpriced_tokens ?? 0) > 0 ? 'danger' : 'ok'}
                caption={(totals.unpriced_tokens ?? 0) > 0 ? 'Tokens outside the total' : 'Everything is priced'} />
            </MetricStrip>
          </div>

          <SectionHead
            title="Where the money goes"
            right={
              <Segmented
                size="sm"
                ariaLabel="Window"
                value={win}
                onChange={setWin}
                options={WINDOWS.map((w) => ({ value: w.value, label: w.label }))}
              />
            }
          />

          <div className="grid gap-4 xl:grid-cols-3">
            <ChartFrame
              className="xl:col-span-2"
              title="Spend over time"
              legend={[{ label: 'Cost', color: VIZ.accent }]}
              source="By the day each call was made, at the rate in force then."
            >
              {daily.any ? (
                <AreaTrend
                  labels={daily.labels}
                  series={[{ label: 'Cost', values: daily.cost }]}
                  height={230}
                  // AXIS FORMAT, not table format. `money` gives four decimals
                  // below a dollar — right in a cell, and eight characters wide
                  // on an axis whose gutter fits five, so the currency symbol
                  // was sheared off the left of every label.
                  valueFormat={(n) => (n >= 1 ? `$${n.toFixed(0)}` : `${(n * 100).toFixed(0)}¢`)}
                  ariaLabel="Model spend over time"
                />
              ) : (
                <Empty title="Not enough history to draw a trend" />
              )}
            </ChartFrame>

            {/* WHAT THE SPEND WAS FOR. `slot` is the platform's own word for
                the job a model was doing, and it is the cut that answers "why
                is this product expensive" — induction is not retrieval. */}
            <ChartFrame
              title="By job"
              question="What is the money actually doing?"
              legend={(data?.by_slot ?? []).slice(0, 6).map((s: any, i: number) => ({
                label: s.slot, color: [VIZ.accent, VIZ.series[1], VIZ.series[2], VIZ.series[3], VIZ.series[4], VIZ.series[5]][i],
              }))}
            >
              {(data?.by_slot ?? []).length ? (
                <div className="flex justify-center py-3">
                  <DonutChart
                    data={(data.by_slot ?? []).slice(0, 6).map((s: any, i: number) => ({
                      label: s.slot,
                      value: s.cost,
                      color: [VIZ.accent, VIZ.series[1], VIZ.series[2], VIZ.series[3], VIZ.series[4], VIZ.series[5]][i],
                    }))}
                    size={200}
                    thickness={30}
                    centerValue={money(totals.cost)}
                    centerLabel="spent"
                  />
                </div>
              ) : (
                <Empty title="No spend to break down" />
              )}
            </ChartFrame>
          </div>

          <div className="mt-4">
            <ChartFrame
              title="Tokens by product"
              question="Which products are consuming, and how much of it is output?"
              legend={tokenSplit.series.map((x) => ({ label: x.label, color: x.color! }))}
              source="Output tokens usually cost several times input — the split is where the bill comes from."
            >
              {tokenSplit.any ? (
                <StackedColumns labels={tokenSplit.labels} series={tokenSplit.series} height={240} />
              ) : (
                <Empty title="No model call has been attributed to a product yet" />
              )}
            </ChartFrame>
          </div>

          <div className="mt-4 grid gap-4 xl:grid-cols-2">
            <ChartFrame title="Cost by product" source="At the rate in force when each call was made.">
              {byProduct.length ? (
                <div className="py-2">
                  <HBars
                    data={byProduct.map((p: any) => ({
                      label: p.name.length > 22 ? `${p.name.slice(0, 22)}…` : p.name,
                      value: p.cost,
                      title: `${p.name}: ${money(p.cost)}`,
                    }))}
                    labelWidth={150}
                    barHeight={22}
                    gap={9}
                    valueFormat={(n) => money(n)}
                  />
                </div>
              ) : (
                <Empty title="Nothing spent in this window" />
              )}
            </ChartFrame>

            <ChartFrame title="Cost by model" source="Every model this estate has called.">
              {(data?.by_model ?? []).length ? (
                <div className="overflow-x-auto">
                  <table className="w-full text-[12px]">
                    <thead>
                      <tr className="border-b border-ink-900/10 bg-paper-50 text-left text-[10px] font-semibold uppercase tracking-[0.09em] text-ink-400">
                        <th className="px-4 py-2.5">Model</th>
                        <th className="px-4 py-2.5 text-right">Calls</th>
                        <th className="px-4 py-2.5 text-right">Input</th>
                        <th className="px-4 py-2.5 text-right">Output</th>
                        <th className="px-4 py-2.5 text-right">Cost</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(data.by_model ?? []).map((m: any) => (
                        <tr key={`${m.provider}/${m.model_name}`} className="border-b border-ink-900/[0.05]">
                          <td className="px-4 py-2.5">
                            <span className="font-medium text-ink-900">{m.model_name}</span>
                            <span className="ml-1.5 text-[11px] text-ink-400">{m.provider}</span>
                            {m.has_unpriced && <Badge tone="warn" className="ml-2">unpriced</Badge>}
                          </td>
                          <td className="px-4 py-2.5 text-right tabular text-ink-600">{compact(m.calls)}</td>
                          <td className="px-4 py-2.5 text-right tabular text-ink-600">{compact(m.input_tokens)}</td>
                          <td className="px-4 py-2.5 text-right tabular text-ink-600">{compact(m.output_tokens)}</td>
                          <td className="px-4 py-2.5 text-right tabular font-medium text-ink-900">{money(m.cost)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <Empty title="No model has been called in this window" />
              )}
            </ChartFrame>
          </div>

          <SectionHead title="Who is spending it" />
          <ChartFrame
            title="Cost by consumer"
            question="Which agent's use of which product is worth what?"
            source={alloc?.basis}
          >
            {(alloc?.rows ?? []).length ? (
              <div className="overflow-x-auto">
                <table className="w-full text-[12px]" data-testid="finops-consumers">
                  <thead>
                    <tr className="border-b border-ink-900/10 bg-paper-50 text-left text-[10px] font-semibold uppercase tracking-[0.09em] text-ink-400">
                      <th className="px-4 py-2.5">Consumer</th>
                      <th className="px-4 py-2.5">Context product</th>
                      <th className="px-4 py-2.5 text-right">Calls</th>
                      <th className="px-4 py-2.5 text-right">Share</th>
                      <th className="px-4 py-2.5 text-right">Allocated cost</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(alloc.rows ?? []).map((r: any, i: number) => (
                      <tr key={i} className="border-b border-ink-900/[0.05] hover:bg-paper-50">
                        <td className="px-4 py-2.5 font-medium text-ink-900">{r.consumer}</td>
                        <td className="px-4 py-2.5 text-ink-600">{r.product}</td>
                        <td className="px-4 py-2.5 text-right tabular text-ink-600">{r.calls}</td>
                        <td className="px-4 py-2.5 text-right tabular text-ink-600">
                          {Math.round(r.share * 100)}%
                        </td>
                        <td className="px-4 py-2.5 text-right tabular font-medium text-ink-900">
                          {money(r.allocated_cost)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <Empty
                title="No consumer has called a product yet"
                detail="Allocation needs consumption calls to divide the spend by."
              />
            )}
          </ChartFrame>
        </>
      ) : (
        <Rates models={models} onSaved={reload} />
      )}

      <div className="py-5" />
    </div>
  )
}

// --------------------------------------------------------------------------- //
//  Rates
// --------------------------------------------------------------------------- //

/**
 * What a token costs, per model.
 *
 * The list is every model this estate has CALLED or REGISTERED — both halves.
 * Listing only priced models hides the ones that need a price, which is exactly
 * the list somebody opens this tab to act on; listing only the catalogue hides
 * a model that was called before anybody registered it, and that model is still
 * on the bill.
 */
function Rates({ models, onSaved }: { models: any[]; onSaved: () => void }) {
  const [editing, setEditing] = useState<string | null>(null)
  const [draft, setDraft] = useState<any>({})
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<any>(null)

  async function save(m: any) {
    setBusy(true)
    setErr(null)
    try {
      await api.setModelPrice({
        provider: m.provider,
        model_name: m.model_name,
        model_type: draft.model_type ?? m.model_type,
        input_per_million: Number(draft.input ?? m.input_per_million ?? 0),
        output_per_million:
          (draft.model_type ?? m.model_type) === 'embedding'
            ? null
            : Number(draft.output ?? m.output_per_million ?? 0),
        currency: draft.currency ?? m.currency ?? 'USD',
        note: draft.note ?? undefined,
      })
      setEditing(null)
      setDraft({})
      onSaved()
    } catch (e) {
      setErr(e)
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      {err && <ErrorNote error={err} />}
      <SectionHead title="Model rates" />
      <p className="mb-3 max-w-3xl text-[12px] leading-relaxed text-ink-500">
        Quoted per million tokens, the way providers publish them. A rate applies
        from the moment it is saved — except the <b>first</b> rate for a model,
        which reaches back to that model's first call, because there is no earlier
        rate it could be restating. An embedding model produces no completion, so
        it takes no output rate.
      </p>

      {models.length === 0 ? (
        <Empty title="No model has been registered or called yet" />
      ) : (
        <div className="panel overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-[12px]" data-testid="finops-rates">
              <thead>
                <tr className="border-b border-ink-900/10 bg-paper-50 text-left text-[10px] font-semibold uppercase tracking-[0.09em] text-ink-400">
                  <th className="px-4 py-2.5">Model</th>
                  <th className="px-4 py-2.5">Type</th>
                  <th className="px-4 py-2.5 text-right">Calls</th>
                  <th className="px-4 py-2.5 text-right">Input / M</th>
                  <th className="px-4 py-2.5 text-right">Output / M</th>
                  <th className="px-4 py-2.5">In force from</th>
                  <th className="px-4 py-2.5" />
                </tr>
              </thead>
              <tbody>
                {models.map((m) => {
                  const key = `${m.provider}/${m.model_name}`
                  const open = editing === key
                  const type = open ? (draft.model_type ?? m.model_type) : m.model_type
                  return (
                    <tr key={key} className="border-b border-ink-900/[0.05] align-middle">
                      <td className="px-4 py-2.5">
                        <span className="font-medium text-ink-900">{m.model_name}</span>
                        <span className="ml-1.5 text-[11px] text-ink-400">{m.provider}</span>
                        {!m.registered && (
                          <Badge tone="info" className="ml-2">called, not in catalogue</Badge>
                        )}
                        {!m.priced && m.calls > 0 && (
                          <Badge tone="warn" className="ml-2">no rate</Badge>
                        )}
                      </td>
                      <td className="px-4 py-2.5">
                        {open ? (
                          <select
                            className="rounded-lg border border-ink-900/[0.12] bg-paper px-2 py-1 text-[11.5px]"
                            value={type}
                            onChange={(e) => setDraft({ ...draft, model_type: e.target.value })}
                          >
                            <option value="llm">llm</option>
                            <option value="embedding">embedding</option>
                          </select>
                        ) : (
                          <span className="inline-flex items-center gap-1.5 text-ink-600">
                            {m.model_type === 'embedding' ? <Coins size={12} /> : <Cpu size={12} />}
                            {m.model_type}
                          </span>
                        )}
                      </td>
                      <td className="px-4 py-2.5 text-right tabular text-ink-600">
                        {compact(m.calls)}
                      </td>
                      <td className="px-4 py-2.5 text-right">
                        {open ? (
                          <input
                            type="number"
                            step="0.0001"
                            min="0"
                            autoFocus
                            className="w-24 rounded-lg border border-ink-900/15 bg-paper px-2 py-1 text-right text-[12px] tabular"
                            defaultValue={m.input_per_million ?? ''}
                            onChange={(e) => setDraft({ ...draft, input: e.target.value })}
                          />
                        ) : m.input_per_million != null ? (
                          <span className="tabular text-ink-900">{money(m.input_per_million, m.currency)}</span>
                        ) : (
                          <span className="text-ink-300">—</span>
                        )}
                      </td>
                      <td className="px-4 py-2.5 text-right">
                        {type === 'embedding' ? (
                          <span
                            className="text-[11px] text-ink-400"
                            title="An embedding model produces no completion, so there is no output to charge for."
                          >
                            n/a
                          </span>
                        ) : open ? (
                          <input
                            type="number"
                            step="0.0001"
                            min="0"
                            className="w-24 rounded-lg border border-ink-900/15 bg-paper px-2 py-1 text-right text-[12px] tabular"
                            defaultValue={m.output_per_million ?? ''}
                            onChange={(e) => setDraft({ ...draft, output: e.target.value })}
                          />
                        ) : m.output_per_million != null ? (
                          <span className="tabular text-ink-900">{money(m.output_per_million, m.currency)}</span>
                        ) : (
                          <span className="text-ink-300">—</span>
                        )}
                      </td>
                      <td className="px-4 py-2.5 text-[11.5px] text-ink-500">
                        {m.effective_from ? new Date(m.effective_from).toLocaleDateString() : '—'}
                      </td>
                      <td className="px-4 py-2.5 text-right">
                        {open ? (
                          <span className="flex justify-end gap-1.5">
                            <button
                              type="button"
                              className="rounded-lg border border-ink-900/15 bg-paper px-2.5 py-1 text-[11.5px] font-semibold text-ink-700"
                              onClick={() => {
                                setEditing(null)
                                setDraft({})
                              }}
                            >
                              Cancel
                            </button>
                            <button
                              type="button"
                              disabled={busy}
                              className="btn btn-brand !rounded-lg !px-2.5 !py-1 !text-[11.5px] disabled:opacity-40"
                              onClick={() => save(m)}
                            >
                              Save
                            </button>
                          </span>
                        ) : (
                          <button
                            type="button"
                            className="rounded-lg border border-ink-900/15 bg-paper px-2.5 py-1 text-[11.5px] font-semibold text-ink-700 hover:border-ink-900/30"
                            onClick={() => {
                              setEditing(key)
                              setDraft({ model_type: m.model_type })
                            }}
                          >
                            {m.priced ? 'Change' : 'Set rate'}
                          </button>
                        )}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </>
  )
}

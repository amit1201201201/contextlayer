import { useMemo, useState } from 'react'
import { AlertTriangle, Check, Loader2, Play, Table2 } from 'lucide-react'
import { api } from '../../lib/api'
import { cx } from '../../components/ui'

/**
 * The formula builder.
 *
 * **A metric nobody has executed is a sentence about arithmetic.** So this
 * control does two things a text input cannot: it autocompletes over the
 * columns of the tables the concept is actually grounded in — you cannot
 * reference a column that is not there — and it runs the formula against the
 * live source *before* you save, read-only and bounded.
 *
 * The returned number is the fastest review there is. *"Average tenure in
 * months"* stops being something that sounds right and becomes `41.3 over
 * 12,400 rows`, which is either obviously correct or obviously not.
 *
 * When it fails, the **engine's own message** is shown verbatim. Rewriting
 * `column "tenure_months" does not exist` into "something went wrong" removes
 * the one clue the author needed.
 */
export function FormulaField({
  value,
  onChange,
  lakeId,
  tables,
  fromGroundingEdges,
  note,
}: {
  value: any
  onChange: (v: string) => void
  lakeId: string
  tables: any[]
  fromGroundingEdges?: boolean
  note?: string
}) {
  const [table, setTable] = useState<string>(tables[0]?.qualified ?? '')
  const [where, setWhere] = useState('')
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<any>(null)

  const active = useMemo(() => tables.find((t) => t.qualified === table), [tables, table])
  const connectionId = active?.connection_id

  async function run() {
    if (!connectionId || !table || !String(value ?? '').trim()) return
    setBusy(true)
    setResult(null)
    try {
      setResult(
        await api.previewMetric(lakeId, {
          connection_id: connectionId,
          table,
          expression: String(value),
          where: where.trim() || undefined,
        }),
      )
    } catch (e: any) {
      // A typed refusal (the read-only guard) arrives as a thrown HelixError;
      // it is a result to show, not a crash.
      setResult({ ok: false, detail: e?.message ?? 'Preview failed.', code: e?.code })
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-1.5">
        <Table2 size={13} className="text-ink-400" />
        <select
          value={table}
          onChange={(e) => setTable(e.target.value)}
          className="field-input !w-auto !py-1 font-mono !text-[12px]"
        >
          {tables.length === 0 && <option value="">no grounded tables</option>}
          {tables.map((t) => (
            <option key={t.qualified} value={t.qualified}>
              {t.qualified}
            </option>
          ))}
        </select>
        {!fromGroundingEdges && tables.length > 0 && (
          <span
            className="chip chip-hollow"
            title={note}
          >
            not yet grounded
          </span>
        )}
        <span className="ml-auto text-[11px] text-ink-400">
          {active ? `${active.columns.length} columns available` : ''}
        </span>
      </div>

      <div className="overflow-hidden rounded-lg border border-ink-900/[0.12] bg-paper">
        <div className="flex items-stretch">
          <span className="flex items-center border-r border-ink-900/[0.08] bg-paper px-2.5 font-mono text-[11px] text-ink-400">
            SELECT
          </span>
          <input
            list="grounded-columns"
            value={value ?? ''}
            onChange={(e) => onChange(e.target.value)}
            placeholder="avg(principal_amount)"
            className="min-w-0 flex-1 border-0 bg-transparent px-3 py-2 font-mono text-[13px] outline-none placeholder:text-ink-300"
          />
        </div>
        <div className="flex items-stretch border-t border-ink-900/[0.06]">
          <span className="flex items-center border-r border-ink-900/[0.08] bg-paper px-2.5 font-mono text-[11px] text-ink-400">
            WHERE
          </span>
          <input
            list="grounded-columns"
            value={where}
            onChange={(e) => setWhere(e.target.value)}
            placeholder="optional filter — status = 'live'"
            className="min-w-0 flex-1 border-0 bg-transparent px-3 py-2 font-mono text-[12.5px] outline-none placeholder:text-ink-300"
          />
        </div>
      </div>

      <datalist id="grounded-columns">
        {(active?.columns ?? []).map((c: any) => (
          <option key={c.name} value={c.name}>
            {c.type}
          </option>
        ))}
      </datalist>

      <div className="flex flex-wrap items-center gap-2">
        <button
          className="btn btn-light !text-[12px]"
          onClick={run}
          disabled={busy || !connectionId || !String(value ?? '').trim()}
          title="Runs read-only against the source, with a hard timeout. The executed SQL is recorded in the ledger."
        >
          {busy ? <Loader2 size={12} className="animate-spin" /> : <Play size={12} />}
          Run against the source
        </button>
        <span className="text-[11px] text-ink-400">
          Read-only and bounded. A metric nobody has executed is a sentence about arithmetic.
        </span>
      </div>

      {result && (
        <div
          className={cx(
            'rounded-lg border px-3.5 py-3',
            result.ok ? 'border-ok/30 bg-ok/[0.05]' : 'border-danger/30 bg-danger/[0.05]',
          )}
        >
          {result.ok ? (
            <>
              <div className="flex flex-wrap items-baseline gap-2">
                <Check size={14} className="translate-y-0.5 text-ok" />
                {/* `.figure-display`, not raw `font-serif`: this is a computed
                    value, not a heading — the same numeral treatment as every
                    other evidence figure in the product (see `.figure` in
                    `design/pwc.css`). */}
                <span className="figure-display text-[26px] leading-none">
                  {result.value === null || result.value === undefined ? '—' : String(result.value)}
                </span>
                {result.row_count != null && (
                  <span className="text-[12px] text-ink-500">
                    over {Number(result.row_count).toLocaleString()} rows
                  </span>
                )}
              </div>
              {result.value === null && (
                <p className="mt-1.5 text-[11.5px] text-ink-600">
                  The query ran and returned nothing. That is a result, not an error — usually an
                  empty table or a filter that matches no rows.
                </p>
              )}
            </>
          ) : (
            <div className="flex gap-2">
              <AlertTriangle size={14} className="mt-0.5 shrink-0 text-danger" />
              <div className="min-w-0">
                {/* Verbatim. The engine names the column it could not find; a
                    friendlier message would delete the only useful part. */}
                <div className="break-words font-mono text-[11.5px] leading-relaxed text-ink-800">
                  {result.detail}
                </div>
                {result.remediation && (
                  <div className="mt-1 text-[11.5px] text-ink-600">{result.remediation}</div>
                )}
              </div>
            </div>
          )}
          {result.executed_sql && (
            <div className="mt-2 border-t border-ink-900/[0.07] pt-2">
              <div className="text-[10.5px] font-semibold uppercase tracking-[0.1em] text-ink-400">
                What actually ran
              </div>
              <code className="mt-0.5 block break-all font-mono text-[11px] text-ink-600">
                {result.executed_sql}
              </code>
            </div>
          )}
        </div>
      )}
    </div>
  )
}

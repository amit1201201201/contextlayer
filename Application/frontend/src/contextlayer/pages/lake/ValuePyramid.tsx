import { VIZ } from '../../components/charts'
import { cx } from '../../components/ui'

/**
 * The refinement chain — how many sources became how many concepts became how
 * many products.
 *
 * WHAT THIS REPLACED, AND WHY. It used to be a clip-path pyramid: three
 * trapezoids in a peach-to-rust vertical gradient, each tier a fixed step
 * narrower than the one below regardless of its value. Two problems, and the
 * second is the fatal one:
 *
 * · The colours were a gradient nobody else on the page used, and the rust at
 *   the base is not in the brand set at all.
 * · **The width meant nothing.** It encoded position in the chain, not
 *   magnitude — so a lake with 11 sources and 286 concepts drew the concepts
 *   tier NARROWER than the sources tier. A chart whose only visual variable is
 *   decorative is worse than a list, because it invites a reading that is
 *   false.
 *
 * Now it is a plain horizontal bar per tier, width proportional to the actual
 * count on a shared scale, shaded down the same six brand stops the rest of
 * the product uses — and the ratio between consecutive tiers is printed,
 * because that ratio is the only thing the shape was ever trying to say.
 */
export function RefinementChain({
  tiers,
  className,
}: {
  /** Top of the chain first — the narrowest tier leads the array. */
  tiers: Array<{ label: string; value: number | string; caption?: string }>
  className?: string
}) {
  // Draw bottom-up: the chain stands on its sources.
  const rows = [...tiers].reverse()
  const nums = rows.map((t) => (typeof t.value === 'number' ? t.value : Number(t.value) || 0))
  const max = Math.max(1, ...nums)

  return (
    <div className={cx('flex flex-col', className)}>
      {rows.map((t, i) => {
        const v = nums[i]
        const pct = Math.max(v > 0 ? 4 : 0, (v / max) * 100)
        // Bottom tier is the strongest orange; each step up gets paler, which
        // is the same direction of travel as the ranked ramp.
        const fill = VIZ.ramp[Math.min(VIZ.ramp.length - 1, i * 2)]
        const prev = i > 0 ? nums[i - 1] : null
        const ratio =
          prev !== null && v > 0 && prev > 0
            ? prev >= v
              ? `${(prev / v).toFixed(prev / v >= 10 ? 0 : 1)}× per ${singular(rows[i].label)}`
              : `${(v / prev).toFixed(v / prev >= 10 ? 0 : 1)}× fewer`
            : null

        return (
          <div key={t.label} className="border-b border-ink-900/[0.07] py-2.5 last:border-0">
            <div className="flex items-baseline justify-between gap-3">
              <span className="text-[11px] font-bold uppercase tracking-[0.085em] text-ink-500">
                {t.label}
              </span>
              <span className="figure text-[19px] font-light leading-none text-ink-900">
                {typeof t.value === 'number' ? t.value.toLocaleString() : t.value}
              </span>
            </div>
            <div className="mt-2 h-[10px] w-full bg-ink-900/[0.05]">
              <div className="h-full" style={{ width: `${pct}%`, background: fill }} />
            </div>
            {(t.caption || ratio) && (
              <div className="mt-1.5 flex items-baseline justify-between gap-3 text-[11.5px] text-ink-500">
                <span>{t.caption}</span>
                {ratio && <span className="shrink-0 text-ink-400">{ratio}</span>}
              </div>
            )}
          </div>
        )
      })}
    </div>
  )
}

/** "Curated concepts" -> "concept", so the ratio line reads as English. */
function singular(label: string): string {
  const last = label.trim().split(/\s+/).pop() ?? label
  return last.toLowerCase().replace(/s$/, '')
}

/** @deprecated The pyramid is gone; this keeps older imports compiling. */
export const ValuePyramid = RefinementChain

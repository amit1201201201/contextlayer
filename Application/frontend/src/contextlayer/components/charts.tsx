import { useEffect, useId, useMemo, useState, type ReactNode } from 'react'
import { cx } from './ui'

/**
 * The Helix data-visualisation kit — PwC publication charts, drawn in SVG.
 *
 * Every chart in PwC's own published work (the Global CEO Survey, the
 * Semiconductor outlook, Marketing in the AI era) shares one grammar, and this
 * file is that grammar expressed as components rather than as a house style
 * nobody can enforce:
 *
 * · **Orange carries the series that matters; grey carries context.** In the
 *   CEO Survey the 12-month line is `#FF5100` and the three-year band behind it
 *   is grey. Not two oranges, not orange and blue — one accent, one neutral.
 * · **Magnitude reads left-to-right along one hue.** The "share of revenue
 *   from new sectors" columns go pale peach → bright orange as the value rises,
 *   so the ramp itself is the second encoding of the number.
 * · **The value is printed on the mark.** PwC labels the bar, then keeps the
 *   axis thin. A reader should never have to measure against a gridline.
 * · **Gridlines are hairlines and the frame is open.** No chart junk, no box,
 *   no drop shadows on data.
 * · **Source lines sit under the plot, in grey, at 10–11px.** A chart without
 *   a stated source is an assertion.
 *
 * There is no charting dependency. Recharts/nivo would each add ~100kB to a
 * bundle that currently ships none, and would still need this much wrapping to
 * look like PwC — so the marks are drawn directly. Everything is pure SVG with
 * a viewBox, which means it scales to its container and stays crisp.
 *
 * **Never invent a number.** Every component renders an explicit empty state
 * rather than a plausible-looking zero line — the same rule the rest of the kit
 * follows, and it matters more here, because a fabricated chart is believed.
 */

// ---------------------------------------------------------------------------
//  Palette
// ---------------------------------------------------------------------------

/**
 * The chart palette. Sampled from the PwC decks, not invented:
 * `#FF5100` is the mark orange used for large fills (never text), `#D04A02` is
 * the AA-safe tangerine that carries any label sitting on white, and the greys
 * are the stacked-column neutrals from the semiconductor outlook.
 */
export const VIZ = {
  /* The chart palette IS the brand ramp.
   *
   * It used to be #FF5100 with a hand-picked ramp, which is a near-miss on
   * #FD5108 — close enough to look like a mistake beside a real brand element
   * and far enough to be visible. These are the same six stops the ranked ramp
   * on the Lakes page descends through, so a donut, a bar and the distribution
   * band all read as one system.
   */
  /** The one accent. Large fills and lines only — 3.3:1, never text. */
  accent: '#FD5108',
  /** The AA-safe orange for any text or thin mark that must stay legible. */
  accentText: '#C52B09',
  /** Ordered magnitude — bright to pale. Use when the categories are a scale. */
  ramp: ['#FD5108', '#FF7A33', '#FF9E63', '#FFBC90', '#FFD5BB', '#FFE8D4'],
  /** Distinct categories — orange first, then the neutrals. Six before it stops reading. */
  series: ['#FD5108', '#FF9E63', '#FFD5BB', '#787E8A', '#CBD1D6', '#4C5056'],
  grid: 'rgba(20,23,28,0.07)',
  axis: 'rgba(20,23,28,0.16)',
  label: '#697079',
  labelDim: '#969ca5',
  ink: '#14171c',
  area: ['rgba(253,81,8,0.30)', 'rgba(253,81,8,0.02)'],
  band: 'rgba(20,23,28,0.08)',
} as const


/* ==========================================================================
   Entrance animation.
   --------------------------------------------------------------------------
   WHY IT IS A HOOK AND NOT A CSS KEYFRAME. Every one of these charts animates
   a value the browser cannot know in advance — an arc length, a bar width, a
   path's own length. A keyframe would need the end state hard-coded; a mount
   flag lets each chart render its zero state on the first frame and its real
   state on the second, and the CSS transition already on the element does the
   rest. That also means one place decides the timing for all four.

   WHY NOT A CHART LIBRARY. Plotly and friends bring their own visual grammar,
   3MB of bundle, and a theming layer that would have to be fought back into
   the PwC palette. These are five-category donuts and eight-row bars — SVG
   draws them exactly, and animating SVG costs nothing.

   Reduced motion is honoured by skipping straight to the end state, not by
   animating faster.
   ========================================================================== */
function useReveal(delay = 0): boolean {
  const [on, setOn] = useState(false)
  useEffect(() => {
    if (typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches) {
      setOn(true)
      return
    }
    // Two frames: one to paint the zero state, one to start the transition.
    // A single rAF lands in the same paint and the transition never runs.
    let t: ReturnType<typeof setTimeout>
    const f1 = requestAnimationFrame(() => {
      const f2 = requestAnimationFrame(() => {
        t = setTimeout(() => setOn(true), delay)
      })
      void f2
    })
    return () => {
      cancelAnimationFrame(f1)
      clearTimeout(t)
    }
  }, [delay])
  return on
}

export interface Series {
  label: string
  /** Defaults to the palette position. */
  color?: string
  values: number[]
}

// ---------------------------------------------------------------------------
//  Timeline — durations, which no count can show
// ---------------------------------------------------------------------------

export interface TimelineRow {
  label: string
  /** ISO date the row begins. */
  start: string
  /** ISO date it ends, or null for "still running". */
  end?: string | null
  /** Points along the row: `{ at, label, color }`. */
  marks?: Array<{ at: string; label: string; color?: string }>
  href?: string
  title?: string
}

/**
 * One bar per row across a shared date axis, with milestones marked on it.
 *
 * **A count cannot express a duration.** "Three products are at UAT" says
 * nothing about when they got there or how long each waited first — and on a
 * release track that is most of what somebody wants to know.
 *
 * An open row runs to *today* and is drawn hollow, so "still going" is visibly
 * different from "ended today". Filling it would assert an end that has not
 * happened, which is the kind of small lie a chart tells silently.
 */
export function Timeline({
  rows,
  height = 26,
  gap = 8,
  labelWidth = 150,
  className,
}: {
  rows: TimelineRow[]
  height?: number
  gap?: number
  labelWidth?: number
  className?: string
}) {
  const parsed = rows
    .map((r) => ({ ...r, s: Date.parse(r.start), e: r.end ? Date.parse(r.end) : Date.now() }))
    .filter((r) => Number.isFinite(r.s))
  if (!parsed.length) return <NoData h={140} />

  const min = Math.min(...parsed.map((r) => r.s))
  const max = Math.max(...parsed.map((r) => r.e))
  // A single instant would divide by zero; give it a day of width so the row
  // renders as a tick rather than vanishing.
  const span = Math.max(max - min, 86_400_000)
  const at = (t: number) => ((t - min) / span) * 100

  const ticks = 4
  const axis = Array.from({ length: ticks + 1 }, (_, i) => min + (span * i) / ticks)
  const day = (t: number) =>
    new Date(t).toLocaleDateString(undefined, { day: 'numeric', month: 'short' })

  return (
    <div className={cx('min-w-0', className)}>
      {/* The axis, once, above the rows. */}
      <div className="flex items-end" style={{ paddingLeft: labelWidth }}>
        <div className="relative h-4 min-w-0 flex-1">
          {/* The end labels ANCHOR rather than centre. Centred, the last one
              sits half outside the track and wraps onto two lines against the
              panel edge — which is where "26 Aug" became "26" over "Aug". */}
          {axis.map((t, i) => {
            const first = i === 0
            const last = i === ticks
            return (
              <span
                key={i}
                className={cx(
                  'absolute whitespace-nowrap text-[10px] text-ink-400',
                  !first && !last && '-translate-x-1/2',
                  last && '-translate-x-full',
                )}
                style={{ left: `${(i / ticks) * 100}%` }}
              >
                {day(t)}
              </span>
            )
          })}
        </div>
      </div>

      <div className="space-y-[var(--gap)]" style={{ ['--gap' as any]: `${gap}px` }}>
        {parsed.map((r, i) => {
          const open = !r.end
          return (
            <div key={r.label + i} className="group flex items-center gap-3">
              <div
                className="shrink-0 truncate text-right text-[12px] leading-tight text-ink-600 transition-colors group-hover:text-ink-900"
                style={{ width: labelWidth }}
              >
                {r.label}
              </div>
              <div className="relative min-w-0 flex-1" style={{ height }}>
                {/* the ground the row sits on */}
                <div className="absolute inset-y-0 left-0 right-0 rounded-[3px] bg-ink-900/[0.03]" />
                {axis.slice(1, -1).map((t, k) => (
                  <span
                    key={k}
                    className="absolute inset-y-0 w-px bg-ink-900/[0.05]"
                    style={{ left: `${at(t)}%` }}
                  />
                ))}
                <div
                  title={r.title ?? `${r.label}: ${day(r.s)} → ${r.end ? day(r.e) : 'now'}`}
                  className={cx(
                    'absolute inset-y-[5px] rounded-[4px] transition-[width] duration-700 ease-swift',
                    // OPEN ROWS ARE HOLLOW. A filled bar to today's date says
                    // the thing finished today, which is a different claim.
                    open && 'border border-dashed',
                  )}
                  style={{
                    left: `${at(r.s)}%`,
                    width: `${Math.max(at(r.e) - at(r.s), 0.6)}%`,
                    background: open ? 'transparent' : barWash(VIZ.ramp[2]),
                    borderColor: open ? VIZ.accent : undefined,
                  }}
                />
                {(r.marks ?? []).map((m, k) => {
                  const t = Date.parse(m.at)
                  if (!Number.isFinite(t)) return null
                  return (
                    <span
                      key={k}
                      title={`${m.label}: ${day(t)}`}
                      className="absolute top-1/2 h-2.5 w-2.5 -translate-x-1/2 -translate-y-1/2 rotate-45 rounded-[2px] ring-2 ring-white"
                      style={{ left: `${at(t)}%`, background: m.color ?? VIZ.accentText }}
                    />
                  )
                })}
              </div>
            </div>
          )
        })}
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------
//  Fills
// ---------------------------------------------------------------------------

/**
 * A vertical (or horizontal) wash of one colour, light end first.
 *
 * Bars were flat fills at full saturation, which reads as a block of colour
 * rather than a quantity — and a page of them has no light in it. Two stops of
 * the SAME colour keep this honest: nothing is tinted toward a second hue that
 * would imply a second meaning, and a palette change stays a palette change.
 */
export function BarGradients({ id, colors, horizontal = false }: {
  id: string
  colors: string[]
  horizontal?: boolean
}) {
  return (
    <defs>
      {colors.map((c, i) => (
        <linearGradient
          key={i}
          id={`${id}${i}`}
          x1="0" y1={horizontal ? '0' : '1'}
          x2={horizontal ? '1' : '0'} y2="0"
        >
          <stop offset="0%" stopColor={c} stopOpacity={0.62} />
          <stop offset="100%" stopColor={c} stopOpacity={1} />
        </linearGradient>
      ))}
    </defs>
  )
}

/** The CSS equivalent, for the bars drawn as elements rather than SVG. */
export function barWash(color: string, deg = 90) {
  return `linear-gradient(${deg}deg, color-mix(in srgb, ${color} 62%, transparent), ${color})`
}

// ---------------------------------------------------------------------------
//  Scale helpers
// ---------------------------------------------------------------------------

/** Ticks a human would have chosen: 0, 25, 50 — never 0, 23.4, 46.8. */
export function niceTicks(max: number, count = 4): { ticks: number[]; top: number } {
  if (!isFinite(max) || max <= 0) return { ticks: [0, 1], top: 1 }
  const raw = max / count
  const mag = Math.pow(10, Math.floor(Math.log10(raw)))
  const norm = raw / mag
  const step = (norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 2.5 ? 2.5 : norm <= 5 ? 5 : 10) * mag
  const top = Math.ceil(max / step) * step
  const ticks: number[] = []
  for (let t = 0; t <= top + 1e-9; t += step) ticks.push(Number(t.toFixed(6)))
  return { ticks, top }
}

/** 4657 → "4.7k". Axis labels have no room for thousands separators. */
export function compact(n: number): string {
  const a = Math.abs(n)
  if (a >= 1_000_000) return `${(n / 1_000_000).toFixed(a >= 10_000_000 ? 0 : 1)}M`
  if (a >= 1_000) return `${(n / 1_000).toFixed(a >= 10_000 ? 0 : 1)}k`
  return `${Math.round(n)}`
}

/** Cardinal-ish smoothing. Monotone would be better; this is close and cheap. */
function smoothPath(pts: Array<readonly [number, number]>, tension = 0.34): string {
  if (pts.length < 2) return ''
  if (pts.length === 2) return `M${pts[0][0]},${pts[0][1]} L${pts[1][0]},${pts[1][1]}`
  let d = `M${pts[0][0]},${pts[0][1]}`
  for (let i = 0; i < pts.length - 1; i++) {
    const p0 = pts[i - 1] ?? pts[i]
    const p1 = pts[i]
    const p2 = pts[i + 1]
    const p3 = pts[i + 2] ?? p2
    const c1x = p1[0] + ((p2[0] - p0[0]) / 6) * tension * 2
    const c1y = p1[1] + ((p2[1] - p0[1]) / 6) * tension * 2
    const c2x = p2[0] - ((p3[0] - p1[0]) / 6) * tension * 2
    const c2y = p2[1] - ((p3[1] - p1[1]) / 6) * tension * 2
    d += ` C${c1x.toFixed(2)},${c1y.toFixed(2)} ${c2x.toFixed(2)},${c2y.toFixed(2)} ${p2[0].toFixed(2)},${p2[1].toFixed(2)}`
  }
  return d
}

// ---------------------------------------------------------------------------
//  Frame · legend · empty
// ---------------------------------------------------------------------------

export function Legend({
  items,
  className,
}: {
  items: Array<{ label: string; color: string; muted?: boolean }>
  className?: string
}) {
  return (
    <div className={cx('flex flex-wrap items-center gap-x-4 gap-y-1.5', className)}>
      {items.map((it) => (
        <span key={it.label} className="inline-flex items-center gap-1.5">
          <span
            aria-hidden
            className="h-[9px] w-[14px] shrink-0 rounded-[2px]"
            style={{ background: it.color, opacity: it.muted ? 0.55 : 1 }}
          />
          <span className="text-[11.5px] leading-none text-ink-500">{it.label}</span>
        </span>
      ))}
    </div>
  )
}

/**
 * The chart container. Title above, legend under it, source line below the
 * plot — exactly the stacking PwC uses, so a chart lifted into a deck already
 * has its furniture.
 */
export function ChartFrame({
  title,
  question,
  legend,
  source,
  right,
  children,
  className,
  bare,
}: {
  title?: ReactNode
  /** The survey-style question line, set bold above the plot. */
  question?: ReactNode
  legend?: Array<{ label: string; color: string; muted?: boolean }>
  source?: ReactNode
  right?: ReactNode
  children: ReactNode
  className?: string
  /** Drop the card chrome — for a chart already inside a Panel. */
  bare?: boolean
}) {
  return (
    <figure
      className={cx(
        'hx-chart-frame min-w-0',
        !bare && 'rounded-2xl border border-ink-900/[0.07] bg-paper p-5 shadow-card-soft',
        className,
      )}
    >
      {(title || right) && (
        <div className="mb-1 flex items-start justify-between gap-3">
          <div className="min-w-0">
            {title && (
              <figcaption className="hx-chart-title text-[13.5px] font-semibold tracking-tight text-ink-900">
                {title}
              </figcaption>
            )}
            {question && (
              <div className="hx-chart-question mt-1 text-[12px] leading-snug text-ink-500">{question}</div>
            )}
          </div>
          {right && <div className="shrink-0">{right}</div>}
        </div>
      )}
      {legend && legend.length > 0 && <Legend items={legend} className="mb-3 mt-2.5" />}
      <div className="min-w-0">{children}</div>
      {source && (
        <div className="hx-chart-source mt-3 border-t border-ink-900/[0.05] pt-2 text-[10.5px] leading-snug text-ink-400">
          {source}
        </div>
      )}
    </figure>
  )
}

function NoData({ h = 160, note = 'Nothing recorded yet.' }: { h?: number; note?: string }) {
  return (
    <div
      className="flex items-center justify-center rounded-xl border border-ink-900/[0.08] bg-paper-50 text-[12px] text-ink-400"
      style={{ height: h }}
    >
      {note}
    </div>
  )
}

// ---------------------------------------------------------------------------
//  Area trend — the CEO Survey chart
// ---------------------------------------------------------------------------

/**
 * One or two series over an ordered axis, the first drawn as a filled orange
 * area and any second as a grey context band behind it.
 *
 * This is the single most useful shape in the product: "how much of X happened
 * per day" answers most of what a steward opens the dashboard to find out.
 */
export function AreaTrend({
  labels,
  series,
  height = 210,
  valueFormat = compact,
  yTicks = 4,
  showDots,
  className,
  ariaLabel,
}: {
  labels: string[]
  series: Series[]
  height?: number
  valueFormat?: (n: number) => string
  yTicks?: number
  showDots?: boolean
  className?: string
  ariaLabel?: string
}) {
  const uid = useId().replace(/[^a-zA-Z0-9]/g, '')
  const [hover, setHover] = useState<number | null>(null)

  const W = 720
  const H = height
  const padL = 40
  const padR = 12
  const padT = 12
  const padB = 26

  const flat = series.flatMap((s) => s.values).filter((n) => isFinite(n))
  const { ticks, top } = niceTicks(Math.max(...(flat.length ? flat : [0])), yTicks)

  // Above the guard on purpose: a hook that only runs when there is data runs
  // a different number of times on the render where the data arrives.
  const shown = useReveal(40)

  if (!labels.length || !series.length || !flat.length || Math.max(...flat) === 0) {
    return <NoData h={height} />
  }

  const iw = W - padL - padR
  const ih = H - padT - padB
  const stepX = labels.length > 1 ? iw / (labels.length - 1) : 0
  const x = (i: number) => padL + (labels.length > 1 ? i * stepX : iw / 2)
  const y = (v: number) => padT + (1 - v / top) * ih

  // Labels thin out rather than overlap — a rotated axis of 40 dates is noise.
  const every = Math.max(1, Math.ceil(labels.length / 9))

  return (
    <div className={cx('relative min-w-0', className)}>
      <svg
        viewBox={`0 0 ${W} ${H}`}
        className="h-auto w-full"
        style={{ maxHeight: height * 1.25 }}
        role="img"
        aria-label={ariaLabel ?? `Trend of ${series.map((s) => s.label).join(' and ')}`}
        onMouseLeave={() => setHover(null)}
        onMouseMove={(e) => {
          const box = e.currentTarget.getBoundingClientRect()
          const px = ((e.clientX - box.left) / box.width) * W
          const i = Math.round((px - padL) / (stepX || 1))
          setHover(i >= 0 && i < labels.length ? i : null)
        }}
      >
        <defs>
          {series.map((s, si) => (
            <linearGradient key={si} id={`ar${uid}${si}`} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor={s.color ?? VIZ.series[si]} stopOpacity={si === 0 ? 0.36 : 0.16} />
              <stop offset="100%" stopColor={s.color ?? VIZ.series[si]} stopOpacity={0.02} />
            </linearGradient>
          ))}
        </defs>

        {/* Gridlines and the y scale. */}
        {ticks.map((t) => (
          <g key={t}>
            <line x1={padL} x2={W - padR} y1={y(t)} y2={y(t)} stroke={VIZ.grid} strokeWidth={1} />
            <text
              x={padL - 7}
              y={y(t) + 3.5}
              textAnchor="end"
              fontSize={10}
              fill={VIZ.labelDim}
              className="tabular"
            >
              {valueFormat(t)}
            </text>
          </g>
        ))}

        {/* Context series first so the accent sits on top of it. */}
        {[...series].reverse().map((s, ri) => {
          const si = series.length - 1 - ri
          const color = s.color ?? VIZ.series[si]
          const pts = s.values.map((v, i) => [x(i), y(v)] as const)
          const line = smoothPath(pts)
          const area = `${line} L${x(s.values.length - 1)},${padT + ih} L${x(0)},${padT + ih} Z`
          return (
            <g key={s.label}>
              <path
                d={area}
                fill={`url(#ar${uid}${si})`}
                style={{
                  opacity: shown ? 1 : 0,
                  transition: `opacity 700ms ease ${520 + si * 90}ms`,
                }}
              />
              <path
                d={line}
                fill="none"
                stroke={color}
                strokeWidth={si === 0 ? 2.4 : 1.6}
                strokeLinecap="round"
                strokeLinejoin="round"
                opacity={si === 0 ? 1 : 0.75}
                pathLength={1}
                strokeDasharray={1}
                strokeDashoffset={shown ? 0 : 1}
                style={{ transition: `stroke-dashoffset 1100ms cubic-bezier(0.22,1,0.36,1) ${si * 90}ms` }}
              />
              {showDots &&
                pts.map(([px, py], i) => <circle key={i} cx={px} cy={py} r={2.4} fill={color} />)}
            </g>
          )
        })}

        {/* Baseline. */}
        <line x1={padL} x2={W - padR} y1={padT + ih} y2={padT + ih} stroke={VIZ.axis} strokeWidth={1} />

        {/* x labels. */}
        {labels.map((l, i) =>
          i % every === 0 || i === labels.length - 1 ? (
            <text
              key={i}
              x={x(i)}
              y={H - 8}
              textAnchor="middle"
              fontSize={10}
              fill={VIZ.labelDim}
            >
              {l}
            </text>
          ) : null,
        )}

        {/* Crosshair. */}
        {hover !== null && (
          <g pointerEvents="none">
            <line
              x1={x(hover)}
              x2={x(hover)}
              y1={padT}
              y2={padT + ih}
              stroke={VIZ.accentText}
              strokeWidth={1}
              strokeDasharray="3 3"
              opacity={0.55}
            />
            {series.map((s, si) =>
              s.values[hover] == null ? null : (
                <circle
                  key={si}
                  cx={x(hover)}
                  cy={y(s.values[hover])}
                  r={4}
                  fill="#fff"
                  stroke={s.color ?? VIZ.series[si]}
                  strokeWidth={2.2}
                />
              ),
            )}
          </g>
        )}
      </svg>

      {hover !== null && (
        <div
          className="pointer-events-none absolute top-1 z-10 -translate-x-1/2 rounded-lg border border-ink-900/[0.09] bg-paper/95 px-2.5 py-1.5 shadow-overlay backdrop-blur"
          style={{ left: `${((x(hover) / W) * 100).toFixed(2)}%` }}
        >
          <div className="text-[10.5px] font-semibold uppercase tracking-[0.08em] text-ink-400">
            {labels[hover]}
          </div>
          {series.map((s, si) => (
            <div key={si} className="mt-0.5 flex items-center gap-2 whitespace-nowrap">
              <span
                className="h-[8px] w-[8px] rounded-[2px]"
                style={{ background: s.color ?? VIZ.series[si] }}
              />
              <span className="text-[11px] text-ink-500">{s.label}</span>
              <span className="figure ml-auto text-[12px] font-semibold text-ink-900">
                {valueFormat(s.values[hover] ?? 0)}
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

// ---------------------------------------------------------------------------
//  Columns — the "share of revenue from new sectors" chart
// ---------------------------------------------------------------------------

export function ColumnChart({
  data,
  height = 200,
  valueFormat = compact,
  ramp = true,
  axisTitle,
  className,
}: {
  data: Array<{ label: string; value: number; color?: string; title?: string }>
  height?: number
  valueFormat?: (n: number) => string
  /** Pale→bright across the categories, PwC's ordered-magnitude treatment. */
  ramp?: boolean
  axisTitle?: string
  className?: string
}) {
  const max = Math.max(0, ...data.map((d) => d.value))
  const shown = useReveal(80)
  if (!data.length || max === 0) return <NoData h={height} />

  const { top } = niceTicks(max, 4)
  const W = 720
  const H = height
  const padT = 22
  const padB = axisTitle ? 42 : 26
  const ih = H - padT - padB
  const slot = W / data.length
  const bw = Math.min(84, slot * 0.56)
  const uid = useId().replace(/[^a-zA-Z0-9]/g, '')
  // One def per BAR, because `ramp` gives each its own colour.
  const fills = data.map(
    (d, i) =>
      d.color ??
      (ramp
        ? VIZ.ramp[Math.min(VIZ.ramp.length - 1, Math.round((i / Math.max(1, data.length - 1)) * (VIZ.ramp.length - 2)) + 1)]
        : VIZ.accent),
  )

  return (
    <svg
      viewBox={`0 0 ${W} ${H}`}
      className={cx('h-auto w-full', className)}
      style={{ maxHeight: height * 1.3 }}
      role="img"
      aria-label={data.map((d) => `${d.label} ${d.value}`).join(', ')}
    >
      <BarGradients id={`cg${uid}`} colors={fills} />
      {data.map((d, i) => {
        const h = (d.value / top) * ih
        const cx0 = i * slot + slot / 2
        const yTop = padT + ih - h
        const fill = `url(#cg${uid}${i})`
        return (
          <g key={d.label + i}>
            <title>{d.title ?? `${d.label}: ${valueFormat(d.value)}`}</title>
            <rect
              x={cx0 - bw / 2}
              y={yTop}
              width={bw}
              height={Math.max(h, d.value > 0 ? 2 : 0)}
              fill={fill}
              rx={2}
              style={{
                transformBox: 'fill-box',
                transformOrigin: 'bottom',
                transform: shown ? 'scaleY(1)' : 'scaleY(0)',
                transition: `transform 700ms cubic-bezier(0.16,1,0.3,1) ${i * 70}ms`,
              }}
            />
            <text
              x={cx0}
              y={yTop - 8}
              textAnchor="middle"
              fontSize={12.5}
              fontWeight={400}
              fill={VIZ.ink}
              className="tabular"
              style={{
                opacity: shown ? 1 : 0,
                transition: `opacity 420ms ease ${i * 70 + 320}ms`,
              }}
            >
              {valueFormat(d.value)}
            </text>
            <text x={cx0} y={padT + ih + 15} textAnchor="middle" fontSize={10.5} fill={VIZ.label}>
              {d.label.length > 16
                ? `${d.label.slice(0, 8)}…${d.label.slice(-7)}`
                : d.label}
            </text>
          </g>
        )
      })}
      <line x1={0} x2={W} y1={padT + ih} y2={padT + ih} stroke={VIZ.axis} strokeWidth={1} />
      {axisTitle && (
        <text x={W / 2} y={H - 6} textAnchor="middle" fontSize={11} fill={VIZ.label}>
          {axisTitle}
        </text>
      )}
    </svg>
  )
}

// ---------------------------------------------------------------------------
//  Stacked columns — the semiconductor end-market chart
// ---------------------------------------------------------------------------

export function StackedColumns({
  labels,
  series,
  height = 220,
  valueFormat = compact,
  showTotals = true,
  className,
}: {
  labels: string[]
  series: Series[]
  height?: number
  valueFormat?: (n: number) => string
  showTotals?: boolean
  className?: string
}) {
  const totals = labels.map((_, i) => series.reduce((a, s) => a + (s.values[i] ?? 0), 0))
  const max = Math.max(0, ...totals)
  if (!labels.length || max === 0) return <NoData h={height} />

  const { top, ticks } = niceTicks(max, 4)
  const W = 720
  // Long category names are rotated rather than truncated. PwC's own survey
  // charts set the year axis at -45°; truncating to "ProveCompil…" on an axis
  // where four lakes share a prefix produces four identical labels, which is
  // worse than no label at all.
  const rotate = labels.some((l) => l.length > 9)
  const padB = rotate ? 58 : 26
  const H = height + (rotate ? 30 : 0)
  // A rotated label runs down-and-LEFT from its anchor, so the first column's
  // label needs room outside the plot or it is clipped at the viewBox edge.
  const padL = rotate ? 74 : 38
  const padT = 20
  const iw = W - padL - 8
  const ih = H - padT - padB
  const slot = iw / labels.length
  const bw = Math.min(64, slot * 0.58)
  const uid = useId().replace(/[^a-zA-Z0-9]/g, '')

  return (
    <svg
      viewBox={`0 0 ${W} ${H}`}
      className={cx('h-auto w-full', className)}
      style={{ maxHeight: height * 1.3 }}
      role="img"
      aria-label={`Stacked composition across ${labels.length} groups`}
    >
      <BarGradients
        id={`sg${uid}`}
        colors={series.map((x, i) => x.color ?? VIZ.series[i])}
      />
      {ticks.map((t) => (
        <g key={t}>
          <line
            x1={padL}
            x2={W - 8}
            y1={padT + (1 - t / top) * ih}
            y2={padT + (1 - t / top) * ih}
            stroke={VIZ.grid}
          />
          <text
            x={padL - 7}
            y={padT + (1 - t / top) * ih + 3.5}
            textAnchor="end"
            fontSize={10}
            fill={VIZ.labelDim}
            className="tabular"
          >
            {valueFormat(t)}
          </text>
        </g>
      ))}

      {labels.map((l, i) => {
        const cx0 = padL + i * slot + slot / 2
        let acc = 0
        return (
          <g key={l + i}>
            {series.map((s, si) => {
              const v = s.values[i] ?? 0
              if (v <= 0) return null
              const h = (v / top) * ih
              const yTop = padT + ih - ((acc + v) / top) * ih
              acc += v
              return (
                <rect
                  key={si}
                  x={cx0 - bw / 2}
                  y={yTop}
                  width={bw}
                  height={h}
                  fill={`url(#sg${uid}${si})`}
                >
                  <title>{`${l} · ${s.label}: ${valueFormat(v)}`}</title>
                </rect>
              )
            })}
            {showTotals && totals[i] > 0 && (
              <text
                x={cx0}
                y={padT + ih - (totals[i] / top) * ih - 6}
                textAnchor="middle"
                fontSize={10.5}
                fontWeight={600}
                fill={VIZ.ink}
                className="tabular"
              >
                {valueFormat(totals[i])}
              </text>
            )}
            <text
              x={cx0}
              y={padT + ih + (rotate ? 13 : 15)}
              textAnchor={rotate ? 'end' : 'middle'}
              fontSize={10}
              fill={VIZ.label}
              transform={rotate ? `rotate(-32 ${cx0} ${padT + ih + 13})` : undefined}
            >
              {l.length > 16 ? `${l.slice(0, 15)}…` : l}
              <title>{l}</title>
            </text>
          </g>
        )
      })}
      <line x1={padL} x2={W - 8} y1={padT + ih} y2={padT + ih} stroke={VIZ.axis} />
    </svg>
  )
}

// ---------------------------------------------------------------------------
//  Horizontal bars — the "approach to innovation" chart
// ---------------------------------------------------------------------------

/**
 * Ranked horizontal bars, optionally split into two stacked parts (PwC's "to a
 * large extent / to a very large extent" treatment). Labels sit to the left,
 * values inside the mark.
 */
export function HBars({
  data,
  max: maxOverride,
  valueFormat = compact,
  labelWidth = 200,
  barHeight = 22,
  gap = 10,
  className,
  onSelect,
}: {
  data: Array<{
    label: string
    value: number
    /** Optional second segment, drawn in the deeper orange beside the first. */
    value2?: number
    color?: string
    color2?: string
    href?: string
    title?: string
  }>
  max?: number
  valueFormat?: (n: number) => string
  labelWidth?: number
  barHeight?: number
  gap?: number
  className?: string
  onSelect?: (label: string) => void
}) {
  const max = maxOverride ?? Math.max(0, ...data.map((d) => d.value + (d.value2 ?? 0)))
  const shown = useReveal(90)
  if (!data.length || max === 0) return <NoData h={data.length * (barHeight + gap) + 20} />

  return (
    <div className={cx('min-w-0 space-y-[var(--gap)]', className)} style={{ ['--gap' as any]: `${gap}px` }}>
      {data.map((d, i) => {
        const total = d.value + (d.value2 ?? 0)
        const w1 = shown ? (d.value / max) * 100 : 0
        const w2 = shown ? ((d.value2 ?? 0) / max) * 100 : 0
        return (
          <div
            key={d.label}
            className={cx('group flex items-center gap-3', onSelect && 'cursor-pointer')}
            onClick={onSelect ? () => onSelect(d.label) : undefined}
            title={d.title ?? `${d.label}: ${valueFormat(total)}`}
          >
            <div
              className="shrink-0 truncate text-right text-[12px] leading-tight text-ink-600 transition-colors group-hover:text-ink-900"
              style={{ width: labelWidth }}
            >
              {d.label}
            </div>
            <div className="relative min-w-0 flex-1" style={{ height: barHeight }}>
              <div className="absolute inset-0 rounded-[3px] bg-ink-900/[0.035]" />
              <div
                className="absolute inset-y-0 left-0 flex"
                style={{
                  width: `${w1 + w2}%`,
                  transition: `width 720ms cubic-bezier(0.16,1,0.3,1) ${i * 55}ms`,
                }}
              >
                <div
                  className="relative h-full rounded-l-[3px] transition-[width] duration-500 ease-swift"
                  style={{
                    width: `${(w1 / (w1 + w2 || 1)) * 100}%`,
                    // The same light-to-solid wash the SVG bars take, so a horizontal
                    // bar and a column on the same page read as one system.
                    background: barWash(d.color ?? VIZ.ramp[2]),
                  }}
                >
                  {w1 > 7 && (
                    <span className="absolute right-2 top-1/2 -translate-y-1/2 text-[11px] font-semibold text-ink-900">
                      {valueFormat(d.value)}
                    </span>
                  )}
                </div>
                {(d.value2 ?? 0) > 0 && (
                  <div
                    className="relative h-full rounded-r-[3px]"
                    style={{
                      width: `${(w2 / (w1 + w2 || 1)) * 100}%`,
                      background: d.color2 ?? VIZ.accent,
                    }}
                  >
                    {w2 > 6 && (
                      <span className="absolute right-2 top-1/2 -translate-y-1/2 text-[11px] font-semibold text-white">
                        {valueFormat(d.value2!)}
                      </span>
                    )}
                  </div>
                )}
              </div>
              {w1 + w2 <= 7 && (
                <span
                  className="absolute top-1/2 -translate-y-1/2 text-[11px] font-semibold text-ink-500"
                  style={{ left: `calc(${w1 + w2}% + 8px)` }}
                >
                  {valueFormat(total)}
                </span>
              )}
            </div>
          </div>
        )
      })}
    </div>
  )
}

// ---------------------------------------------------------------------------
//  Donut — the EDA market ring
// ---------------------------------------------------------------------------

export function DonutChart({
  data,
  size = 210,
  thickness = 30,
  centerValue,
  centerLabel,
  className,
}: {
  data: Array<{ label: string; value: number; color?: string }>
  size?: number
  thickness?: number
  centerValue?: ReactNode
  centerLabel?: ReactNode
  className?: string
}) {
  const total = data.reduce((a, d) => a + d.value, 0)
  const r = (size - thickness) / 2
  const c = 2 * Math.PI * r
  const shown = useReveal(60)

  if (total <= 0) return <NoData h={size} note="No composition yet." />

  let acc = 0
  return (
    <div
      className={cx('relative inline-flex shrink-0 items-center justify-center', className)}
      style={{ width: size, height: size }}
    >
      <svg width={size} height={size} className="-rotate-90" role="img" aria-label="Composition">
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="rgba(20,23,28,0.05)" strokeWidth={thickness} />
        {data.map((d, i) => {
          const frac = d.value / total
          const dash = frac * c
          const el = (
            <circle
              key={d.label}
              cx={size / 2}
              cy={size / 2}
              r={r}
              fill="none"
              stroke={d.color ?? VIZ.series[i]}
              strokeWidth={thickness}
              strokeLinecap="butt"
              strokeDasharray={shown ? `${dash} ${c - dash}` : `0 ${c}`}
              strokeDashoffset={-acc * c}
              style={{
                // Each wedge starts where the previous one ended, so staggering
                // the delays makes the ring draw itself round once rather than
                // all five wedges inflating at the same time.
                transition: `stroke-dasharray 780ms cubic-bezier(0.16,1,0.3,1) ${i * 110}ms`,
              }}
            >
              <title>{`${d.label}: ${d.value} (${Math.round(frac * 100)}%)`}</title>
            </circle>
          )
          acc += frac
          return el
        })}
      </svg>
      <div className="absolute inset-0 flex flex-col items-center justify-center text-center">
        {centerValue !== undefined && (
          <div className="figure text-[30px] font-light leading-none text-ink-900">{centerValue}</div>
        )}
        {centerLabel && (
          <div className="mt-1 max-w-[72%] text-[10px] font-semibold uppercase tracking-[0.1em] text-ink-400">
            {centerLabel}
          </div>
        )}
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------
//  Radial gauge — one ratio, read at a glance
// ---------------------------------------------------------------------------

export function RadialGauge({
  value,
  max = 100,
  size = 132,
  thickness = 11,
  label,
  caption,
  color = VIZ.accent,
  className,
}: {
  value: number
  max?: number
  size?: number
  thickness?: number
  label?: ReactNode
  caption?: ReactNode
  color?: string
  className?: string
}) {
  const pct = max > 0 ? Math.max(0, Math.min(1, value / max)) : 0
  const r = (size - thickness) / 2
  // A 270° sweep, so the gap at the bottom reads as a gauge rather than a pie.
  const sweep = 0.75
  const c = 2 * Math.PI * r
  return (
    <div
      className={cx('relative inline-flex items-center justify-center', className)}
      style={{ width: size, height: size }}
      role="img"
      aria-label={`${Math.round(pct * 100)} percent`}
    >
      <svg width={size} height={size} style={{ transform: 'rotate(135deg)' }}>
        <circle
          cx={size / 2}
          cy={size / 2}
          r={r}
          fill="none"
          stroke="rgba(20,23,28,0.07)"
          strokeWidth={thickness}
          strokeLinecap="round"
          strokeDasharray={`${c * sweep} ${c}`}
        />
        <circle
          cx={size / 2}
          cy={size / 2}
          r={r}
          fill="none"
          stroke={color}
          strokeWidth={thickness}
          strokeLinecap="round"
          strokeDasharray={`${c * sweep * pct} ${c}`}
          style={{ transition: 'stroke-dasharray 800ms cubic-bezier(0.16,1,0.3,1)' }}
        />
      </svg>
      <div className="absolute inset-0 flex flex-col items-center justify-center text-center">
        <div className="figure text-[22px] font-semibold leading-none text-ink-900">{label}</div>
        {caption && (
          <div className="mt-1 text-[10px] font-semibold uppercase tracking-[0.09em] text-ink-400">
            {caption}
          </div>
        )}
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------
//  Spark bars — a 30-day rhythm inside a KPI tile
// ---------------------------------------------------------------------------

export function SparkBars({
  data,
  width = 120,
  height = 30,
  color = VIZ.accent,
  className,
  /** Stretch to the container instead of taking a fixed pixel width. */
  fluid,
}: {
  data: number[]
  width?: number
  height?: number
  color?: string
  className?: string
  fluid?: boolean
}) {
  const max = Math.max(0, ...data)
  if (!data.length || max === 0) return null
  const gap = data.length > 40 ? 0.5 : 1.4
  const bw = (width - gap * (data.length - 1)) / data.length
  return (
    <svg
      {...(fluid
        ? { viewBox: `0 0 ${width} ${height}`, preserveAspectRatio: 'none', className: cx('h-full w-full', className) }
        : { width, height, className: cx('shrink-0', className) })}
      aria-hidden="true"
    >
      {data.map((v, i) => {
        const h = Math.max(v > 0 ? 1.5 : 0, (v / max) * height)
        return (
          <rect
            key={i}
            x={i * (bw + gap)}
            y={height - h}
            width={bw}
            height={h}
            rx={bw > 3 ? 1 : 0}
            fill={color}
            opacity={0.32 + 0.68 * (v / max)}
          />
        )
      })}
    </svg>
  )
}

// ---------------------------------------------------------------------------
//  Proportion bar — one row, many parts. For a composition inside a table cell.
// ---------------------------------------------------------------------------

export function ProportionBar({
  parts,
  height = 8,
  className,
  rounded = true,
}: {
  parts: Array<{ label: string; value: number; color?: string }>
  height?: number
  className?: string
  rounded?: boolean
}) {
  const total = parts.reduce((a, p) => a + p.value, 0)
  if (total <= 0)
    return <div className={cx('w-full bg-ink-900/[0.05]', className)} style={{ height, borderRadius: rounded ? 999 : 0 }} />
  return (
    <div
      className={cx('flex w-full overflow-hidden', className)}
      style={{ height, borderRadius: rounded ? 999 : 0 }}
    >
      {parts.map((p, i) =>
        p.value <= 0 ? null : (
          <div
            key={p.label}
            style={{ width: `${(p.value / total) * 100}%`, background: p.color ?? VIZ.series[i] }}
            title={`${p.label}: ${p.value} (${Math.round((p.value / total) * 100)}%)`}
          />
        ),
      )}
    </div>
  )
}

// ---------------------------------------------------------------------------
//  Histogram — a measured distribution, not a trend
// ---------------------------------------------------------------------------

/**
 * Equal-width buckets, drawn as adjacent columns with no gap.
 *
 * A histogram is not a bar chart and must not look like one: bars separated by
 * whitespace read as *categories*, which invites comparing bucket 3 with bucket
 * 7 as though they were different things rather than adjacent slices of one
 * continuum. Touching columns and a labelled axis at both extremes are what
 * make it read as a distribution.
 */
export function Histogram({
  buckets,
  height = 92,
  minLabel,
  maxLabel,
  format = compact,
  className,
}: {
  buckets: Array<{ from: number; to: number; count: number }>
  height?: number
  minLabel?: string
  maxLabel?: string
  format?: (n: number) => string
  className?: string
}) {
  const max = Math.max(0, ...buckets.map((b) => b.count))
  if (!buckets.length || max === 0) return null

  const W = 320
  const H = height
  const bw = W / buckets.length

  return (
    <div className={cx('min-w-0', className)}>
      <svg viewBox={`0 0 ${W} ${H}`} className="h-auto w-full" preserveAspectRatio="none"
        style={{ maxHeight: height }} role="img" aria-label="Value distribution">
        {buckets.map((b, i) => {
          const h = (b.count / max) * (H - 2)
          return (
            <rect
              key={i}
              x={i * bw}
              y={H - h}
              width={Math.max(1, bw - 0.5)}
              height={h}
              fill={VIZ.accent}
              opacity={0.35 + 0.65 * (b.count / max)}
            >
              <title>{`${format(b.from)} – ${format(b.to)}: ${b.count} row(s)`}</title>
            </rect>
          )
        })}
      </svg>
      {(minLabel || maxLabel) && (
        <div className="mt-1 flex items-center justify-between font-mono text-[9.5px] text-ink-400">
          <span className="truncate">{minLabel}</span>
          <span className="truncate text-right">{maxLabel}</span>
        </div>
      )}
    </div>
  )
}

// ---------------------------------------------------------------------------
//  Quantile strip — the five-number summary, drawn
// ---------------------------------------------------------------------------

/**
 * min · p25 · median · p75 · max as a box plot on one line.
 *
 * The mean alone is the number that gets quoted in the wrong meeting. A box
 * shows skew, and skew is the whole reason a mean and a median disagree — so
 * the median is a solid rule inside the box and the mean, when it lands
 * somewhere else, is a separate mark you can see it differ from.
 */
export function QuantileStrip({
  min,
  p25,
  p50,
  p75,
  max,
  mean,
  format = (n: number) => (Math.abs(n) >= 1000 ? compact(n) : String(Math.round(n * 100) / 100)),
  className,
}: {
  min: number
  p25?: number | null
  p50?: number | null
  p75?: number | null
  max: number
  mean?: number | null
  format?: (n: number) => string
  className?: string
}) {
  const span = max - min
  if (!isFinite(span) || span <= 0) return null
  const at = (v: number) => ((v - min) / span) * 100

  const lo = p25 ?? min
  const hi = p75 ?? max

  return (
    <div className={cx('min-w-0', className)}>
      <div className="relative h-[26px]">
        {/* The whisker. */}
        <div className="absolute left-0 right-0 top-1/2 h-px -translate-y-1/2 bg-ink-900/[0.18]" />
        {/* The interquartile box — where half the rows are. */}
        <div
          className="absolute top-1/2 h-[15px] -translate-y-1/2 rounded-[3px]"
          style={{
            left: `${at(lo)}%`,
            width: `${Math.max(0.6, at(hi) - at(lo))}%`,
            background: 'rgba(255,81,0,0.22)',
            border: '1px solid rgba(255,81,0,0.55)',
          }}
          title={`Half of all values fall between ${format(lo)} and ${format(hi)}`}
        />
        {p50 != null && (
          <div
            className="absolute top-1/2 h-[19px] w-[2px] -translate-x-1/2 -translate-y-1/2 rounded-full"
            style={{ left: `${at(p50)}%`, background: VIZ.accent }}
            title={`Median ${format(p50)}`}
          />
        )}
        {mean != null && isFinite(mean) && (
          <div
            className="absolute top-1/2 h-[9px] w-[9px] -translate-x-1/2 -translate-y-1/2 rotate-45 border border-white"
            style={{ left: `${at(mean)}%`, background: VIZ.series[3] }}
            title={`Mean ${format(mean)}`}
          />
        )}
        {[min, max].map((v, i) => (
          <div
            key={i}
            className="absolute top-1/2 h-[11px] w-[1.5px] -translate-y-1/2 bg-ink-900/30"
            style={{ left: i === 0 ? 0 : 'calc(100% - 1.5px)' }}
          />
        ))}
      </div>
      <div className="flex items-center justify-between font-mono text-[9.5px] text-ink-400">
        <span>{format(min)}</span>
        {p50 != null && <span className="font-semibold text-ink-600">med {format(p50)}</span>}
        <span>{format(max)}</span>
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------
//  Completeness pip — one column's populated share, at row height
// ---------------------------------------------------------------------------

export function CompletenessPip({
  value,
  size = 26,
  className,
}: {
  /** 0–1. */
  value: number
  size?: number
  className?: string
}) {
  const pct = Math.max(0, Math.min(1, value))
  const r = (size - 3) / 2
  const c = 2 * Math.PI * r
  const tone = pct >= 0.99 ? '#1F7A6C' : pct >= 0.9 ? VIZ.accent : pct >= 0.5 ? '#B26A00' : '#C42618'
  return (
    <span
      className={cx('relative inline-grid shrink-0 place-items-center', className)}
      style={{ width: size, height: size }}
      title={`${Math.round(pct * 100)}% populated`}
    >
      <svg width={size} height={size} className="-rotate-90">
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="rgba(20,23,28,0.08)" strokeWidth={3} />
        <circle
          cx={size / 2}
          cy={size / 2}
          r={r}
          fill="none"
          stroke={tone}
          strokeWidth={3}
          strokeLinecap="round"
          strokeDasharray={`${c * pct} ${c}`}
        />
      </svg>
      <span className="absolute text-[8px] font-semibold text-ink-600">
        {Math.round(pct * 100)}
      </span>
    </span>
  )
}

// ---------------------------------------------------------------------------
//  Bucketing — turn a list of timestamped events into a daily series
// ---------------------------------------------------------------------------

/**
 * Bucket timestamped records into the last `days` days, ending today.
 *
 * Returned labels are short ("12 Aug") and the counts array is dense — a day
 * with nothing in it is a zero, not a gap, because a trend line that skips
 * quiet days misrepresents the rhythm it is drawn to show.
 */
export function bucketByDay<T>(
  rows: T[],
  at: (row: T) => string | null | undefined,
  days = 14,
): { labels: string[]; counts: number[]; keys: string[] } {
  const now = new Date()
  const keys: string[] = []
  const labels: string[] = []
  const index = new Map<string, number>()
  for (let i = days - 1; i >= 0; i--) {
    const d = new Date(now)
    d.setDate(now.getDate() - i)
    const key = d.toISOString().slice(0, 10)
    index.set(key, keys.length)
    keys.push(key)
    labels.push(d.toLocaleDateString(undefined, { day: 'numeric', month: 'short' }))
  }
  const counts = new Array(days).fill(0)
  for (const r of rows) {
    const raw = at(r)
    if (!raw) continue
    const key = raw.slice(0, 10)
    const i = index.get(key)
    if (i !== undefined) counts[i] += 1
  }
  return { labels, counts, keys }
}

/**
 * Bucket a page of records over the span they actually cover, choosing the unit
 * from that span.
 *
 * `bucketByDay` asks for a fixed window and fills the rest with zeros, which is
 * right when the source is complete and wrong when it is a page. The ledger
 * endpoint caps at 500 entries — on a busy workspace that is two days — so
 * drawing a 14-day axis from it puts twelve honest-looking zeros next to two
 * real days and claims nothing happened in a fortnight.
 *
 * This buckets between the oldest and newest record present, and **drops the
 * oldest bucket**, which is the only one the page truncates. What remains is
 * complete. `covered` reports the span so the caller can say what it is showing
 * rather than implying it is everything.
 */
export function bucketSpan<T>(
  rows: T[],
  at: (row: T) => string | null | undefined,
  opts: { maxBuckets?: number } = {},
): { labels: string[]; counts: number[]; unit: 'hour' | 'day'; covered: string | null } {
  const times = rows
    .map((r) => at(r))
    .filter((s): s is string => !!s)
    .map((s) => Date.parse(s))
    .filter((n) => isFinite(n))
    .sort((a, b) => a - b)

  if (times.length < 2) return { labels: [], counts: [], unit: 'day', covered: null }

  const first = times[0]
  const last = times[times.length - 1]
  const spanHours = (last - first) / 3_600_000
  const unit: 'hour' | 'day' = spanHours <= 72 ? 'hour' : 'day'
  const step = unit === 'hour' ? 3_600_000 : 86_400_000
  const maxBuckets = opts.maxBuckets ?? (unit === 'hour' ? 48 : 30)

  const floor = (t: number) => {
    const d = new Date(t)
    if (unit === 'hour') d.setMinutes(0, 0, 0)
    else d.setHours(0, 0, 0, 0)
    return d.getTime()
  }

  const start = floor(first)
  const end = floor(last)
  const slots: number[] = []
  for (let t = start; t <= end && slots.length <= maxBuckets + 2; t += step) slots.push(t)
  // The oldest slot is the only truncated one — a page of N ends mid-bucket.
  const kept = slots.length > 1 ? slots.slice(1) : slots
  const trimmed = kept.length > maxBuckets ? kept.slice(kept.length - maxBuckets) : kept

  const index = new Map(trimmed.map((t, i) => [t, i]))
  const counts = new Array(trimmed.length).fill(0)
  for (const t of times) {
    const i = index.get(floor(t))
    if (i !== undefined) counts[i] += 1
  }

  const labels = trimmed.map((t) => {
    const d = new Date(t)
    return unit === 'hour'
      ? d.toLocaleTimeString(undefined, { hour: 'numeric', hour12: true })
      : d.toLocaleDateString(undefined, { day: 'numeric', month: 'short' })
  })

  const fmt = (t: number) =>
    new Date(t).toLocaleDateString(undefined, { day: 'numeric', month: 'short' })
  const covered = trimmed.length
    ? unit === 'hour'
      ? `${labels[0]} – ${labels[labels.length - 1]} on ${fmt(last)}`
      : `${fmt(trimmed[0])} – ${fmt(trimmed[trimmed.length - 1])}`
    : null

  return { labels, counts, unit, covered }
}

/** Count by a key, ranked descending. The input to every bar chart here. */
export function countBy<T>(rows: T[], key: (row: T) => string | null | undefined) {
  const m = new Map<string, number>()
  for (const r of rows) {
    const k = key(r)
    if (!k) continue
    m.set(k, (m.get(k) ?? 0) + 1)
  }
  return [...m.entries()]
    .map(([label, value]) => ({ label, value }))
    .sort((a, b) => b.value - a.value)
}

/** Memo-friendly wrapper so a page can bucket inside render without churn. */
export function useDailySeries<T>(rows: T[] | undefined, at: (row: T) => string | null | undefined, days = 14) {
  return useMemo(() => bucketByDay(rows ?? [], at, days), [rows, days, at])
}

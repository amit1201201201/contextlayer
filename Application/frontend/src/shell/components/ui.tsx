import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
} from 'react'

/**
 * The Helix component kit.
 *
 * Every screen is built from these, so a change to the product's visual voice
 * is a change here rather than a sweep through 40 files. The set is
 * deliberately small — the User Journey document's standard is that *the same
 * idea never gets four different treatments*.
 *
 * Three rules govern everything in this file:
 *
 * · **Colour comes from a token.** `TONE`, `STAGE`, `GRADIENT` and `SURFACE`
 *   below are the only places a hex literal is allowed to appear. A component
 *   that writes `#D04A02` inline has quietly forked the brand.
 * · **Sizes are px.** rem scales with a browser font setting the enterprise
 *   desktop does not control, which is how a dense table becomes a broken one
 *   on somebody else's machine.
 * · **Never invent a number.** An empty collection renders an explicit
 *   nothing-yet state. A governance product that fabricates a figure has
 *   falsified its own claim on the first demo where somebody asks where it
 *   came from.
 *
 * The heavier primitives live in their own modules and are re-exported from the
 * bottom of this file, so `import { Button, DataTable } from '../components/ui'`
 * and `import { Button } from '../components/Button'` both work.
 */

export function cx(...parts: Array<string | number | false | null | undefined>) {
  return parts.filter(Boolean).join(' ')
}

// ---------------------------------------------------------------------------
//  Tone — the semantic status palette
// ---------------------------------------------------------------------------
export type Tone = 'brand' | 'ok' | 'warn' | 'danger' | 'info' | 'muted'

export const TONE: Record<Tone, string> = {
  brand: '#D04A02',
  ok: '#1F7A6C',
  warn: '#B26A00',
  danger: '#C42618',
  info: '#5B6472',
  muted: '#7D7D7D',
}

/**
 * The link / small-text brand. `#D04A02` clears AA at 4.50:1 by four
 * thousandths, which is not a margin to rely on at 12px under an underline.
 */
export const BRAND_TEXT = '#B03E02'

/** Dev · Test · Prod. Deep blue is a placeholder — no PwC blue exists. */
export const STAGE: Record<'dev' | 'test' | 'prod', string> = {
  dev: '#7D7D7D',
  test: '#B26A00',
  prod: '#1F3A5F',
}

/**
 * The ink ramp, mirrored from the Tailwind theme.
 *
 * It exists because SVG strokes, canvas fills and inline gradients cannot take
 * a utility class, and the alternative — a `#bdc2c9` typed into a component —
 * is how a palette forks. This file is the only place in the frontend where a
 * hex literal is allowed to appear.
 */
export const INK: Record<200 | 300 | 400 | 500 | 600 | 700 | 800 | 900, string> = {
  200: '#dcdfe3',
  300: '#bdc2c9',
  400: '#969ca5',
  500: '#697079',
  600: '#4d5560',
  700: '#383f48',
  800: '#23272e',
  900: '#14171c',
}

/** Narration colours — legible on the ink-900 console, unlike the TONE ramp. */
export const CONSOLE_TONE = {
  info: INK[300],
  ok: '#5FD3B2',
  warn: '#FFC46B',
  error: '#FF9A8F',
} as const

/** The two brand gradients, and the blooms the page header is built from. */
export const GRADIENT = {
  pwcCover: 'linear-gradient(115deg,#FEDBE0 0%,#FEAA87 45%,#FFFFFF 100%)',
  brandSheen: 'linear-gradient(115deg,#D04A02 0%,#EB8C00 55%,#FFB600 100%)',
  bloomRose: 'radial-gradient(circle,#FEDBE0 0%,transparent 64%)',
  bloomPeach: 'radial-gradient(circle,#FEAA87 0%,transparent 66%)',
} as const

/** Hairlines, as rgba, matching the ladder declared in index.css. */
export const SURFACE = {
  hairStructural: 'rgba(20,23,28,0.06)',
  hairPanel: 'rgba(20,23,28,0.07)',
  hairInteractive: 'rgba(20,23,28,0.10)',
  track: 'rgba(20,23,28,0.07)',
} as const

/** `tint('#D04A02', 0.08)` → `'#D04A0214'`. Keeps alpha maths out of markup. */
export function tint(hex: string, alpha: number): string {
  const a = Math.round(Math.max(0, Math.min(1, alpha)) * 255)
  return `${hex}${a.toString(16).padStart(2, '0')}`
}

/** The three surfaces a toned element needs, derived from one token. */
export function toneStyle(tone: Tone, opts: { fill?: number; edge?: number } = {}): CSSProperties {
  const hex = TONE[tone]
  return {
    background: tint(hex, opts.fill ?? 0.08),
    color: hex,
    border: `1px solid ${tint(hex, opts.edge ?? 0.19)}`,
  }
}

// ---------------------------------------------------------------------------
//  Eyebrow — the small-caps kicker above every display line in PwC print
// ---------------------------------------------------------------------------
export function Eyebrow({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <div className={cx('text-[11px] font-semibold uppercase tracking-[0.14em] text-brand-600', className)}>
      {children}
    </div>
  )
}

// ---------------------------------------------------------------------------
//  Page header — eyebrow, serif display title, optional actions
// ---------------------------------------------------------------------------
/**
 * The signature header. ITC Charter does every display line in PwC print, so
 * the title is serif and the eyebrow is the small-caps kicker that sits above
 * every section title in both publications.
 */
export function PageHeader({
  eyebrow,
  title,
  sub,
  right,
  className,
  breadcrumb,
  below,
  dense,
}: {
  eyebrow: string
  title: ReactNode
  sub?: ReactNode
  right?: ReactNode
  className?: string
  /** Rendered as a monospace scope path above the eyebrow. */
  breadcrumb?: ReactNode
  /** Tab strips, filter rows — anything that belongs to the header block. */
  below?: ReactNode
  dense?: boolean
}) {
  return (
    <div
      className={cx(
        'relative overflow-hidden rounded-2xl border border-ink-900/[0.07] bg-paper shadow-card-soft',
        className,
      )}
    >
      <div className="pointer-events-none absolute inset-0 bg-dots opacity-60" />
      {/* The PwC cover gradient, measured from the India playbook. */}
      <div
        className="pointer-events-none absolute -right-24 -top-32 h-80 w-80 rounded-full blur-3xl"
        style={{ background: GRADIENT.bloomRose }}
      />
      <div
        className="pointer-events-none absolute -bottom-32 left-24 h-64 w-64 rounded-full opacity-70 blur-3xl"
        style={{ background: GRADIENT.bloomPeach }}
      />
      <div
        className={cx(
          'relative flex flex-wrap items-end justify-between gap-x-6 gap-y-4 px-6 sm:px-8',
          dense ? 'py-5' : 'py-6 sm:py-7',
        )}
      >
        <div className="max-w-3xl">
          {breadcrumb && (
            <div className="mb-2 font-mono text-[11px] leading-none text-ink-400">{breadcrumb}</div>
          )}
          <div className="text-[11px] font-semibold uppercase tracking-[0.2em] text-brand-600">{eyebrow}</div>
          <h1
            className={cx(
              'mt-2.5 font-serif font-normal leading-[1.06] tracking-[-0.012em] text-ink-900',
              dense ? 'text-[22px] sm:text-[26px]' : 'text-[27px] sm:text-[34px]',
            )}
          >
            {title}
          </h1>
          {sub && <p className="mt-3 max-w-2xl text-[13.5px] leading-relaxed text-ink-500">{sub}</p>}
        </div>
        {right && <div className="relative flex flex-wrap items-center gap-2">{right}</div>}
      </div>
      {below && <div className="relative border-t border-ink-900/[0.06] px-6 sm:px-8">{below}</div>}
    </div>
  )
}

// ---------------------------------------------------------------------------
//  Section — a titled panel
// ---------------------------------------------------------------------------
export function Section({
  title,
  icon,
  right,
  sub,
  children,
  className,
  bodyClass,
  footer,
  tone,
}: {
  title: ReactNode
  icon?: ReactNode
  right?: ReactNode
  sub?: ReactNode
  children?: ReactNode
  className?: string
  bodyClass?: string
  footer?: ReactNode
  /** Tints the icon well — used to mark a panel that carries a status. */
  tone?: Tone
}) {
  return (
    <section className={cx('panel group/section relative overflow-hidden', className)}>
      {/* A brand hairline that resolves on hover. Permanent, it would put an
          orange line on every panel on the page and mean nothing. */}
      <span
        aria-hidden
        className="pointer-events-none absolute inset-x-0 top-0 h-px opacity-0 transition-opacity duration-200 ease-swift group-hover/section:opacity-100"
        style={{ background: 'linear-gradient(90deg,transparent,rgba(208,74,2,0.45),transparent)' }}
      />
      <div className="flex items-start justify-between gap-3 border-b border-ink-900/[0.06] px-5 py-3.5">
        <div className="flex min-w-0 items-start gap-2.5">
          {icon && (
            <span
              className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-[9px] text-ink-500 ring-1 ring-inset ring-ink-900/[0.04]"
              style={
                tone
                  ? { background: tint(TONE[tone], 0.09), color: TONE[tone] }
                  : { background: 'rgba(20,23,28,0.045)' }
              }
            >
              {icon}
            </span>
          )}
          <div className="min-w-0">
            <h3 className="font-display text-[14.5px] font-semibold tracking-tight text-ink-900">
              {title}
            </h3>
            {sub && <p className="mt-0.5 text-[12px] leading-snug text-ink-400">{sub}</p>}
          </div>
        </div>
        {right && <div className="shrink-0">{right}</div>}
      </div>
      <div className={bodyClass ?? 'p-5'}>{children}</div>
      {footer && (
        <div className="border-t border-ink-900/[0.06] bg-paper-50 px-5 py-3 text-[12px] text-ink-500">
          {footer}
        </div>
      )}
    </section>
  )
}

/** A row of controls above a collection — search, facets, bulk actions. */
export function Toolbar({
  left,
  right,
  className,
}: {
  left?: ReactNode
  right?: ReactNode
  className?: string
}) {
  return (
    <div
      className={cx(
        'flex flex-wrap items-center justify-between gap-x-4 gap-y-2 border-b border-ink-900/[0.06] px-4 py-2.5',
        className,
      )}
    >
      <div className="flex min-w-0 flex-wrap items-center gap-2">{left}</div>
      <div className="flex shrink-0 flex-wrap items-center gap-2">{right}</div>
    </div>
  )
}

// ---------------------------------------------------------------------------
//  Chip / Badge / Dot
// ---------------------------------------------------------------------------
export type ChipVariant = 'dark' | 'light' | 'brand' | 'ink' | 'hollow'

export function Chip({
  children,
  icon,
  variant = 'dark',
  className,
  title,
  struck,
}: {
  children: ReactNode
  icon?: ReactNode
  variant?: ChipVariant
  className?: string
  title?: string
  /** Struck-through — reserved for a thing that has been withdrawn. */
  struck?: boolean
}) {
  return (
    <span className={cx('chip', `chip-${variant}`, struck && 'chip-struck', className)} title={title}>
      {icon && <span className="-ml-0.5 opacity-80">{icon}</span>}
      {children}
    </span>
  )
}

export function Badge({
  children,
  tone = 'muted',
  className,
  title,
  icon,
}: {
  children: ReactNode
  tone?: Tone
  className?: string
  title?: string
  icon?: ReactNode
}) {
  return (
    <span
      className={cx('inline-flex items-center gap-1.5 rounded-md px-2 py-1 text-[11px] font-semibold', className)}
      style={toneStyle(tone)}
      title={title}
    >
      {icon}
      {children}
    </span>
  )
}

export function Dot({
  tone = 'muted',
  pulse,
  size = 8,
  title,
}: {
  tone?: Tone
  pulse?: boolean
  size?: number
  title?: string
}) {
  return (
    <span className="relative inline-flex shrink-0" style={{ width: size, height: size }} title={title}>
      {pulse && (
        <span className="absolute inset-0 animate-ping rounded-full opacity-60" style={{ background: TONE[tone] }} />
      )}
      <span
        className="relative inline-block rounded-full"
        style={{ width: size, height: size, background: TONE[tone] }}
      />
    </span>
  )
}

// ---------------------------------------------------------------------------
//  Tooltip — the carrier for every deny reason in the product
// ---------------------------------------------------------------------------
/**
 * Hover *and* focus, because the control this most often wraps is a disabled
 * button whose reason a keyboard user has exactly as much right to read.
 *
 * `id` is exposed so the trigger can point `aria-describedby` at it: a tooltip
 * that only exists on hover is decoration, not an explanation.
 */
export function Tooltip({
  label,
  children,
  side = 'top',
  className,
  id,
}: {
  label: ReactNode
  children: ReactNode
  side?: 'top' | 'bottom' | 'left' | 'right'
  className?: string
  id?: string
}) {
  const [open, setOpen] = useState(false)
  const auto = useId()
  const tipId = id ?? `tip-${auto}`

  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open])

  if (!label) return <>{children}</>

  const pos =
    side === 'top'
      ? 'bottom-full left-1/2 -translate-x-1/2 mb-2'
      : side === 'bottom'
        ? 'top-full left-1/2 -translate-x-1/2 mt-2'
        : side === 'left'
          ? 'right-full top-1/2 -translate-y-1/2 mr-2'
          : 'left-full top-1/2 -translate-y-1/2 ml-2'

  return (
    <span
      className={cx('relative inline-flex', className)}
      onMouseEnter={() => setOpen(true)}
      onMouseLeave={() => setOpen(false)}
      onFocusCapture={() => setOpen(true)}
      onBlurCapture={() => setOpen(false)}
    >
      {children}
      <span
        role="tooltip"
        id={tipId}
        className={cx(
          'pointer-events-none absolute z-tooltip w-max max-w-[280px] rounded-lg bg-ink-900 px-2.5 py-1.5 text-[11.5px] font-medium leading-snug text-paper shadow-overlay transition-opacity duration-150 ease-swift',
          pos,
          open ? 'opacity-100' : 'opacity-0',
        )}
      >
        {label}
      </span>
    </span>
  )
}

// ---------------------------------------------------------------------------
//  Metric card · KPI tile
// ---------------------------------------------------------------------------
export function Metric({
  icon,
  label,
  value,
  hint,
  tone = 'brand',
  className,
}: {
  icon?: ReactNode
  label: string
  value: ReactNode
  hint?: ReactNode
  tone?: Tone
  className?: string
}) {
  const hex = TONE[tone]
  return (
    <div className={cx('tile group flex items-start gap-4 p-4', className)}>
      {icon && (
        <span
          className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl transition-transform duration-200 ease-swift group-hover:scale-105"
          style={{ background: tint(hex, 0.07), color: hex, border: `1px solid ${tint(hex, 0.15)}` }}
        >
          {icon}
        </span>
      )}
      <div className="min-w-0">
        <div className="text-[10.5px] font-semibold uppercase tracking-[0.1em] text-ink-400">{label}</div>
        {/* `.figure`, not `.figure-display` — this is a grid KPI tile like
            every other `Metric`, not a lone hero number; see `.figure`'s own
            comment in `design/pwc.css`. */}
        <div className="figure mt-1 text-[30px] leading-none">{value}</div>
        {hint && <div className="mt-1.5 text-[11.5px] leading-snug text-ink-400">{hint}</div>}
      </div>
    </div>
  )
}

export type ThresholdState = 'ok' | 'watch' | 'breach' | 'unknown'

const THRESHOLD_TONE: Record<ThresholdState, Tone> = {
  ok: 'ok',
  watch: 'warn',
  breach: 'danger',
  unknown: 'muted',
}

/**
 * A KPI with a threshold, a trend and somewhere to go. A number a person
 * cannot click through to is a claim they cannot check.
 */
export function KpiTile({
  label,
  value,
  unit,
  trend,
  threshold = 'unknown',
  thresholdNote,
  spark,
  href,
  onClick,
  className,
}: {
  label: string
  /** `null` means *not measured*, and renders as such. It never renders 0. */
  value: number | string | null | undefined
  unit?: string
  trend?: { dir: 'up' | 'down' | 'flat'; label: string; good?: boolean }
  threshold?: ThresholdState
  thresholdNote?: string
  spark?: number[]
  href?: string
  onClick?: () => void
  className?: string
}) {
  const tone = THRESHOLD_TONE[threshold]
  const hex = TONE[tone]
  const measured = value !== null && value !== undefined && value !== ''
  const interactive = Boolean(href || onClick)

  const body = (
    <>
      <div className="flex items-start justify-between gap-3">
        <div className="text-[10.5px] font-semibold uppercase tracking-[0.1em] text-ink-400">{label}</div>
        <span
          className="mt-px h-2 w-2 shrink-0 rounded-full"
          style={{ background: hex }}
          title={thresholdNote ?? `Threshold: ${threshold}`}
        />
      </div>
      <div className="mt-2 flex items-end gap-1.5">
        {measured ? (
          <>
            <span className="font-display text-[27px] font-bold leading-none tracking-tightest text-ink-900 tabular">
              {value}
            </span>
            {unit && <span className="pb-[3px] text-[12px] font-medium text-ink-400">{unit}</span>}
          </>
        ) : (
          <span className="pb-1 text-[13px] font-medium text-ink-300">not measured</span>
        )}
      </div>
      <div className="mt-2.5 flex items-end justify-between gap-3">
        <div className="min-w-0">
          {trend && (
            <div
              className="truncate text-[11.5px] font-medium"
              style={{ color: trend.good === undefined ? TONE.muted : TONE[trend.good ? 'ok' : 'danger'] }}
            >
              {trend.dir === 'up' ? '▲' : trend.dir === 'down' ? '▼' : '—'} {trend.label}
            </div>
          )}
          {thresholdNote && <div className="mt-0.5 truncate text-[11px] text-ink-400">{thresholdNote}</div>}
        </div>
        {spark && spark.length > 1 && <Sparkline data={spark} tone={tone} width={78} height={26} />}
      </div>
    </>
  )

  const shell = cx(
    'block w-full rounded-2xl border border-ink-900/[0.07] bg-paper p-4 text-left shadow-card-flat',
    interactive && 'transition-all duration-200 ease-swift hover:-translate-y-0.5 hover:border-ink-900/[0.12] hover:shadow-card-light',
    className,
  )

  if (href) {
    return (
      <a href={href} className={shell}>
        {body}
      </a>
    )
  }
  if (onClick) {
    return (
      <button type="button" onClick={onClick} className={shell}>
        {body}
      </button>
    )
  }
  return <div className={shell}>{body}</div>
}

// ---------------------------------------------------------------------------
//  Attention card — the queue item on a safety surface
// ---------------------------------------------------------------------------
export type SlaState = 'fresh' | 'due' | 'breached'

/**
 * One sentence, the object it is about, how old it is, and exactly one button.
 *
 * Deliberately motionless. An attention band that animates trains people to
 * dismiss it, and this is the surface where that costs the most.
 */
export function AttentionCard({
  sentence,
  object,
  age,
  sla = 'fresh',
  action,
  meta,
  className,
}: {
  sentence: ReactNode
  object?: { label: string; href?: string }
  age?: string
  sla?: SlaState
  /** Exactly one. A queue item with three buttons is a screen, not a card. */
  action?: ReactNode
  meta?: ReactNode
  className?: string
}) {
  const tone: Tone = sla === 'breached' ? 'danger' : sla === 'due' ? 'warn' : 'muted'
  const slaLabel = sla === 'breached' ? 'past SLA' : sla === 'due' ? 'due' : 'within SLA'
  return (
    <div
      className={cx(
        'flex flex-wrap items-center justify-between gap-x-4 gap-y-2 rounded-xl border bg-paper px-4 py-3',
        className,
      )}
      style={{ borderColor: sla === 'fresh' ? SURFACE.hairPanel : tint(TONE[tone], 0.28) }}
    >
      <div className="flex min-w-0 items-start gap-3">
        <span className="mt-[5px] h-2 w-2 shrink-0 rounded-full" style={{ background: TONE[tone] }} />
        <div className="min-w-0">
          <div className="text-[13.5px] leading-snug text-ink-800">{sentence}</div>
          <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11.5px] text-ink-400">
            {object &&
              (object.href ? (
                <a href={object.href} className="font-mono font-medium text-brand-600 hover:underline">
                  {object.label}
                </a>
              ) : (
                <span className="font-mono font-medium text-ink-600">{object.label}</span>
              ))}
            {age && (
              <>
                <span className="text-ink-200">·</span>
                <span style={{ color: sla === 'fresh' ? undefined : TONE[tone] }}>
                  {age} · {slaLabel}
                </span>
              </>
            )}
            {meta && (
              <>
                <span className="text-ink-200">·</span>
                {meta}
              </>
            )}
          </div>
        </div>
      </div>
      {action && <div className="shrink-0">{action}</div>}
    </div>
  )
}

// ---------------------------------------------------------------------------
//  Empty states
// ---------------------------------------------------------------------------
/**
 * Empty states carry product meaning. A queue with nothing in it says
 * "Queue clear" plus the week's throughput — a safety surface reporting
 * success, not a blank panel that reads as a broken screen.
 */
export function Empty({
  icon,
  title,
  detail,
  tone = 'muted',
  action,
}: {
  icon?: ReactNode
  title: string
  detail?: ReactNode
  tone?: Tone
  action?: ReactNode
}) {
  const hex = TONE[tone]
  return (
    <div className="flex flex-col items-center justify-center gap-2 px-6 py-12 text-center">
      {icon && (
        <span
          className="mb-1 flex h-11 w-11 items-center justify-center rounded-xl"
          style={{ background: tint(hex, 0.07), color: hex, border: `1px solid ${tint(hex, 0.15)}` }}
        >
          {icon}
        </span>
      )}
      <div className="text-[14px] font-semibold text-ink-800">{title}</div>
      {detail && <div className="max-w-md text-[12.5px] leading-relaxed text-ink-400">{detail}</div>}
      {action && <div className="mt-3">{action}</div>}
    </div>
  )
}

/**
 * The quiet variant. One line, no icon, no celebration — for inline slots and
 * for safety surfaces, where "All clear! 🎉" is the wrong register entirely.
 */
export function EmptyState({
  line,
  action,
  className,
}: {
  line: ReactNode
  action?: ReactNode
  className?: string
}) {
  return (
    <div className={cx('flex flex-wrap items-center justify-between gap-3 px-4 py-6', className)}>
      <p className="text-[12.5px] leading-relaxed text-ink-400">{line}</p>
      {action}
    </div>
  )
}

// ---------------------------------------------------------------------------
//  The not-yet-built marker
// ---------------------------------------------------------------------------
/**
 * Honesty surface. A screen specified in the architecture pack whose backend
 * does not exist yet renders THIS rather than plausible mock data.
 *
 * Fabricated numbers in a governance product are worse than an empty panel:
 * the whole claim is that every figure is traceable, and a screen full of
 * invented ones quietly falsifies that on the first demo where somebody asks
 * where a number came from.
 */
export function NotBuilt({ what, detail }: { what: string; detail?: string }) {
  return (
    <div className="flex flex-col items-center justify-center gap-2 rounded-xl border border-dashed border-ink-900/[0.14] bg-paper-50 px-6 py-10 text-center">
      <div className="chip chip-dark">specified · not yet built</div>
      <div className="mt-1 text-[13.5px] font-semibold text-ink-700">{what}</div>
      <p className="max-w-lg text-[12px] leading-relaxed text-ink-400">
        {detail ??
          'This surface is specified in the architecture pack. It is shown empty rather than populated with sample data, because a governance product that invents numbers has falsified its own claim.'}
      </p>
    </div>
  )
}

// ---------------------------------------------------------------------------
//  Error envelope renderer
// ---------------------------------------------------------------------------
export interface HelixErrorShape {
  code: string
  message: string
  remediation?: string
  reason_code?: string
  reasonCode?: string
  correlation_id?: string
  correlationId?: string
  details?: any
}

/**
 * Every refusal in the product carries a `remediation`. Rendering only the
 * message would tell someone what broke and not what to do about it — which is
 * the difference between a control people learn and one they route around.
 *
 * The correlation id is rendered because the next thing that happens after a
 * failure is a support conversation, and "it said something went wrong" is not
 * a thing anyone can look up.
 */
export function ErrorNote({
  error,
  onRetry,
  className,
}: {
  error: HelixErrorShape | null
  onRetry?: () => void
  className?: string
}) {
  if (!error) return null
  const reason = error.reason_code ?? error.reasonCode
  const corr = error.correlation_id ?? error.correlationId
  return (
    <div className={cx('rounded-xl border border-warn/30 bg-warn/[0.06] p-4', className)} role="alert">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono text-[11px] uppercase tracking-wide text-warn">{error.code}</span>
        {reason && <span className="chip chip-dark">{reason}</span>}
      </div>
      <div className="mt-1 text-[13.5px] font-semibold text-ink-900">{error.message}</div>
      {error.remediation && <p className="mt-1.5 text-[12.5px] leading-relaxed text-ink-600">{error.remediation}</p>}
      <div className="mt-2.5 flex flex-wrap items-center gap-3">
        {onRetry && (
          <button type="button" onClick={onRetry} className="btn btn-light btn-sm">
            Try again
          </button>
        )}
        {corr && (
          <span className="font-mono text-[10.5px] text-ink-400" title="Quote this when you raise it with support.">
            correlation {corr}
          </span>
        )}
      </div>
    </div>
  )
}

/**
 * Access denied, rendered as an explanation rather than a wall. It names the
 * binding you would need, the scope it must sit at, and where to ask for it.
 */
export function DenyNotice({
  action,
  reason,
  reasonCode,
  requiredBinding,
  requiredScope,
  requestAccessRoute,
  correlationId,
  className,
}: {
  action?: string
  reason?: string
  reasonCode?: string
  requiredBinding?: string
  requiredScope?: string
  requestAccessRoute?: string
  correlationId?: string
  className?: string
}) {
  return (
    <div className={cx('surface-quiet p-5', className)} role="note">
      <Eyebrow>Access denied</Eyebrow>
      <p className="mt-2 max-w-reading text-[13.5px] leading-relaxed text-ink-700">
        {reason ?? 'Your acting binding does not carry this capability at this scope.'}
      </p>
      <dl className="mt-3 grid gap-x-6 gap-y-2 text-[12px] sm:grid-cols-2">
        {action && <DefRow label="Action" value={<span className="font-mono">{action}</span>} />}
        {requiredBinding && (
          <DefRow label="Required binding" value={<span className="font-mono">{requiredBinding}</span>} />
        )}
        {requiredScope && <DefRow label="At scope" value={<span className="font-mono">{requiredScope}</span>} />}
        {reasonCode && <DefRow label="Reason" value={<span className="font-mono">{reasonCode}</span>} />}
      </dl>
      <div className="mt-4 flex flex-wrap items-center gap-3">
        {requestAccessRoute && (
          <a href={requestAccessRoute} className="btn btn-brand btn-sm">
            Request access
          </a>
        )}
        {correlationId && (
          <span className="font-mono text-[10.5px] text-ink-400">correlation {correlationId}</span>
        )}
      </div>
    </div>
  )
}

function DefRow({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div className="flex flex-wrap items-baseline gap-2">
      <dt className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-400">{label}</dt>
      <dd className="min-w-0 text-ink-700">{value}</dd>
    </div>
  )
}

// ---------------------------------------------------------------------------
//  Segmented control
// ---------------------------------------------------------------------------
/**
 * Roving-tabindex radio group: one tab stop for the whole control, arrows to
 * move between options. A five-option filter that costs five tab presses to
 * skip is how keyboard users learn to stop using the keyboard.
 */
export function Segmented<T extends string>({
  options,
  value,
  onChange,
  size = 'md',
  className,
  ariaLabel,
}: {
  options: { value: T; label: ReactNode; title?: string; disabled?: boolean }[]
  value: T
  onChange: (v: T) => void
  size?: 'sm' | 'md'
  className?: string
  ariaLabel?: string
}) {
  const move = (dir: 1 | -1) => {
    const usable = options.filter((o) => !o.disabled)
    if (!usable.length) return
    const at = usable.findIndex((o) => o.value === value)
    const next = usable[(at + dir + usable.length) % usable.length]
    onChange(next.value)
  }

  return (
    <div
      role="radiogroup"
      aria-label={ariaLabel}
      className={cx(
        'inline-flex items-center gap-0.5 rounded-lg border border-ink-900/[0.08] bg-paper-100/80 p-0.5',
        className,
      )}
      onKeyDown={(e) => {
        if (e.key === 'ArrowRight' || e.key === 'ArrowDown') {
          e.preventDefault()
          move(1)
        } else if (e.key === 'ArrowLeft' || e.key === 'ArrowUp') {
          e.preventDefault()
          move(-1)
        }
      }}
    >
      {options.map((o) => {
        const active = o.value === value
        return (
          <button
            key={o.value}
            type="button"
            role="radio"
            aria-checked={active}
            tabIndex={active ? 0 : -1}
            disabled={o.disabled}
            title={o.title}
            onClick={() => onChange(o.value)}
            className={cx(
              'rounded-md font-semibold tracking-tight transition-all duration-150 ease-swift disabled:cursor-not-allowed disabled:opacity-40',
              size === 'sm' ? 'px-2.5 py-1 text-[11px]' : 'px-3 py-1.5 text-[12px]',
              // PwC orange rather than near-black for the active segment.
              // `brand-500` (#D04A02, 4.50:1) and not the bright mark `#FF5100`
              // (3.30:1) — this label is 11–12px, so it needs a colour that
              // actually clears AA behind white text.
              active
                ? 'bg-brand-500 text-white shadow-[0_1px_2px_rgba(208,74,2,0.30)]'
                : 'text-ink-500 hover:bg-ink-900/[0.05] hover:text-ink-900',
            )}
          >
            {o.label}
          </button>
        )
      })}
    </div>
  )
}

// ---------------------------------------------------------------------------
//  Facets — checkbox groups with counts
// ---------------------------------------------------------------------------
export interface FacetGroup {
  key: string
  label: string
  options: { value: string; label: string; count?: number }[]
}

export function Facets({
  groups,
  selected,
  onChange,
  className,
}: {
  groups: FacetGroup[]
  selected: Record<string, string[]>
  onChange: (next: Record<string, string[]>) => void
  className?: string
}) {
  const toggle = (group: string, value: string) => {
    const cur = selected[group] ?? []
    const next = cur.includes(value) ? cur.filter((v) => v !== value) : [...cur, value]
    onChange({ ...selected, [group]: next })
  }

  return (
    <div className={cx('space-y-5', className)}>
      {groups.map((g) => (
        <fieldset key={g.key} className="min-w-0">
          <legend className="mb-2 text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-400">
            {g.label}
          </legend>
          {g.options.length === 0 ? (
            <p className="text-[12px] text-ink-300">Nothing to filter by yet.</p>
          ) : (
            <div className="space-y-0.5">
              {g.options.map((o) => {
                const on = (selected[g.key] ?? []).includes(o.value)
                return (
                  <label
                    key={o.value}
                    className="flex cursor-pointer items-center gap-2.5 rounded-md px-1.5 py-1 transition-colors duration-150 hover:bg-ink-900/[0.035]"
                  >
                    <input
                      type="checkbox"
                      checked={on}
                      onChange={() => toggle(g.key, o.value)}
                      className="h-[14px] w-[14px] shrink-0 rounded border-ink-900/25 text-brand-500 focus:ring-brand-500/40"
                    />
                    <span className={cx('min-w-0 flex-1 truncate text-[12.5px]', on ? 'font-medium text-ink-900' : 'text-ink-600')}>
                      {o.label}
                    </span>
                    {o.count !== undefined && (
                      <span className="shrink-0 font-mono text-[11px] text-ink-400 tabular">{o.count}</span>
                    )}
                  </label>
                )
              })}
            </div>
          )}
        </fieldset>
      ))}
    </div>
  )
}

// ---------------------------------------------------------------------------
//  Donut · Sparkline
// ---------------------------------------------------------------------------
export function Donut({
  value,
  size = 92,
  stroke = 9,
  tone = 'brand',
  center,
  className,
}: {
  value: number
  size?: number
  stroke?: number
  tone?: Tone
  center?: ReactNode
  className?: string
}) {
  const r = (size - stroke) / 2
  const c = 2 * Math.PI * r
  const pct = Math.max(0, Math.min(100, value))
  const off = c * (1 - pct / 100)
  return (
    <div
      className={cx('relative inline-flex items-center justify-center', className)}
      style={{ width: size, height: size }}
      role="img"
      aria-label={`${Math.round(pct)} percent`}
    >
      <svg width={size} height={size} className="-rotate-90">
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke={SURFACE.track} strokeWidth={stroke} />
        <circle
          cx={size / 2}
          cy={size / 2}
          r={r}
          fill="none"
          stroke={TONE[tone]}
          strokeWidth={stroke}
          strokeLinecap="round"
          strokeDasharray={c}
          strokeDashoffset={off}
          style={{ transition: 'stroke-dashoffset 900ms cubic-bezier(0.4,0,0.2,1)' }}
        />
      </svg>
      {center && <div className="absolute inset-0 flex flex-col items-center justify-center text-center">{center}</div>}
    </div>
  )
}

export function Sparkline({
  data,
  tone = 'brand',
  width = 104,
  height = 30,
  className,
}: {
  data: number[]
  tone?: Tone
  width?: number
  height?: number
  className?: string
}) {
  // useId, not a template of the props: two sparklines with the same tone and
  // width were previously sharing one gradient definition.
  const gid = `sk${useId().replace(/[^a-zA-Z0-9]/g, '')}`
  if (data.length < 2) return null
  const min = Math.min(...data)
  const max = Math.max(...data)
  const span = max - min || 1
  const pad = 2
  const stepX = (width - pad * 2) / (data.length - 1)
  const pts = data.map((d, i) => [pad + i * stepX, pad + (1 - (d - min) / span) * (height - pad * 2)] as const)
  const line = pts.map(([x, y], i) => `${i === 0 ? 'M' : 'L'}${x.toFixed(1)},${y.toFixed(1)}`).join(' ')
  const area = `${line} L${pts[pts.length - 1][0].toFixed(1)},${height} L${pts[0][0].toFixed(1)},${height} Z`
  return (
    <svg width={width} height={height} className={className} preserveAspectRatio="none" aria-hidden="true">
      <defs>
        <linearGradient id={gid} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor={TONE[tone]} stopOpacity={0.22} />
          <stop offset="100%" stopColor={TONE[tone]} stopOpacity={0} />
        </linearGradient>
      </defs>
      <path d={area} fill={`url(#${gid})`} />
      <path d={line} fill="none" stroke={TONE[tone]} strokeWidth={1.75} strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  )
}

// ---------------------------------------------------------------------------
//  Skeletons
// ---------------------------------------------------------------------------
export function Skeleton({ w, h = 12, className, rounded = 6 }: { w?: number | string; h?: number; className?: string; rounded?: number }) {
  return <div className={cx('skeleton', className)} style={{ width: w ?? '100%', height: h, borderRadius: rounded }} />
}

/** Ragged line lengths, because a stack of identical bars reads as a table. */
export function SkeletonText({ lines = 3, className }: { lines?: number; className?: string }) {
  const widths = ['100%', '92%', '78%', '96%', '64%']
  return (
    <div className={cx('space-y-2', className)} aria-hidden="true">
      {Array.from({ length: lines }).map((_, i) => (
        <Skeleton key={i} w={widths[i % widths.length]} h={10} />
      ))}
    </div>
  )
}

export function Loading({ rows = 3, className }: { rows?: number; className?: string }) {
  return (
    <div className={cx('space-y-2 p-5', className)} role="status" aria-busy="true" aria-live="polite">
      <span className="sr-only-abs">Loading</span>
      {Array.from({ length: rows }).map((_, i) => (
        <div key={i} className="skeleton h-9 w-full" />
      ))}
    </div>
  )
}

// ---------------------------------------------------------------------------
//  Code block — grant scripts, digests, payloads
// ---------------------------------------------------------------------------
export function CodeBlock({
  code,
  language,
  caption,
  lineNumbers,
  maxHeight = 320,
  className,
}: {
  code: string
  language?: string
  caption?: ReactNode
  lineNumbers?: boolean
  maxHeight?: number
  className?: string
}) {
  const [copied, setCopied] = useState(false)
  const lines = code.replace(/\n$/, '').split('\n')

  const copy = useCallback(async () => {
    try {
      await navigator.clipboard.writeText(code)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1600)
    } catch {
      /* a clipboard a browser refuses is not worth an error dialog */
    }
  }, [code])

  return (
    <figure className={cx('overflow-hidden rounded-xl border border-ink-900/[0.07] bg-ink-900', className)}>
      <div className="flex items-center justify-between gap-3 border-b border-white/[0.07] px-3 py-1.5">
        <span className="font-mono text-[10.5px] uppercase tracking-[0.12em] text-ink-400">
          {language ?? 'text'}
        </span>
        <button
          type="button"
          onClick={copy}
          className="rounded-md px-2 py-1 text-[11px] font-semibold text-ink-300 transition-colors duration-150 hover:bg-paper/10 hover:text-white"
        >
          {copied ? 'Copied' : 'Copy'}
        </button>
      </div>
      <div className="scroll-x overflow-y-auto" style={{ maxHeight }}>
        <pre className="p-3 font-mono text-[12px] leading-[1.6] text-ink-200">
          <code>
            {lines.map((l, i) => (
              <div key={i} className="flex">
                {lineNumbers && (
                  <span className="mr-3 w-7 shrink-0 select-none text-right text-ink-500 tabular">{i + 1}</span>
                )}
                <span className="whitespace-pre">{l || ' '}</span>
              </div>
            ))}
          </code>
        </pre>
      </div>
      {caption && (
        <figcaption className="border-t border-white/[0.07] px-3 py-2 text-[11.5px] leading-snug text-ink-400">
          {caption}
        </figcaption>
      )}
    </figure>
  )
}

// ---------------------------------------------------------------------------
//  Timeline — version and event history
// ---------------------------------------------------------------------------
export interface TimelineEntry {
  id: string
  at: string
  title: ReactNode
  /** Pass an <Attribution/>. Every entry names who, and via what. */
  actor?: ReactNode
  detail?: ReactNode
  tone?: Tone
  href?: string
}

export function Timeline({ entries, className }: { entries: TimelineEntry[]; className?: string }) {
  if (!entries.length) {
    return <EmptyState line="No history recorded against this object yet." className={className} />
  }
  return (
    <ol className={cx('relative', className)}>
      <span className="absolute bottom-3 left-[7px] top-3 w-px bg-ink-900/[0.08]" aria-hidden="true" />
      {entries.map((e) => (
        <li key={e.id} className="relative flex gap-3 py-2.5 pl-0">
          <span
            className="relative z-[1] mt-[6px] h-[15px] w-[15px] shrink-0 rounded-full border-[3px] border-white"
            style={{ background: TONE[e.tone ?? 'muted'] }}
          />
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5">
              <div className="min-w-0 text-[13px] font-medium text-ink-800">
                {e.href ? (
                  <a href={e.href} className="hover:text-brand-600 hover:underline">
                    {e.title}
                  </a>
                ) : (
                  e.title
                )}
              </div>
              <time className="shrink-0 font-mono text-[11px] text-ink-400">{e.at}</time>
            </div>
            {e.actor && <div className="mt-0.5 text-[11.5px] text-ink-500">{e.actor}</div>}
            {e.detail && <div className="mt-1 text-[12px] leading-snug text-ink-500">{e.detail}</div>}
          </div>
        </li>
      ))}
    </ol>
  )
}

// ---------------------------------------------------------------------------
//  Evidence · provenance · citations
// ---------------------------------------------------------------------------
/**
 * A proposal is only as good as what was measured to produce it. `n` is
 * required, because a claim without a sample size is an opinion with a
 * percentage attached.
 */
export function EvidenceBlock({
  claim,
  n,
  method,
  measuredAt,
  children,
  className,
}: {
  claim: ReactNode
  n: number
  method?: string
  measuredAt?: string
  children?: ReactNode
  className?: string
}) {
  return (
    <div className={cx('surface-quiet p-4', className)}>
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <div className="text-[13px] font-medium leading-snug text-ink-800">{claim}</div>
        <span className="chip chip-light shrink-0" title="Sample size behind this claim">
          n = {n.toLocaleString()}
        </span>
      </div>
      {(method || measuredAt) && (
        <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11.5px] text-ink-400">
          {method && <span>{method}</span>}
          {method && measuredAt && <span className="text-ink-200">·</span>}
          {measuredAt && <span className="font-mono">measured {measuredAt}</span>}
        </div>
      )}
      {children && <div className="mt-3">{children}</div>}
    </div>
  )
}

export function ProvenanceRow({
  system,
  object,
  locator,
  capturedAt,
  className,
}: {
  system: string
  object: string
  /** Column, page, cell, offset — whatever locates it inside the object. */
  locator?: string
  capturedAt?: string
  className?: string
}) {
  return (
    <div
      className={cx(
        'flex flex-wrap items-center gap-x-2 gap-y-1 border-b border-ink-900/[0.05] py-2 font-mono text-[11.5px] last:border-0',
        className,
      )}
    >
      <span className="font-semibold text-ink-700">{system}</span>
      <span className="text-ink-300">/</span>
      <span className="text-ink-600">{object}</span>
      {locator && (
        <>
          <span className="text-ink-300">/</span>
          <span className="text-ink-500">{locator}</span>
        </>
      )}
      {capturedAt && <span className="ml-auto text-ink-400">captured {capturedAt}</span>}
    </div>
  )
}

export interface Citation {
  id: string
  label: string
  href?: string
  snippet?: string
}

export function CitationList({ citations, className }: { citations: Citation[]; className?: string }) {
  if (!citations.length) {
    return <EmptyState line="This answer cites nothing. Treat it as unsupported." className={className} />
  }
  return (
    <ol className={cx('space-y-1.5', className)}>
      {citations.map((c, i) => (
        <li key={c.id} className="flex gap-2.5 text-[12.5px]">
          <span className="mt-px shrink-0 font-mono text-[11px] text-ink-300 tabular">[{i + 1}]</span>
          <div className="min-w-0">
            {c.href ? (
              <a href={c.href} className="font-medium text-brand-600 hover:underline">
                {c.label}
              </a>
            ) : (
              <span className="font-medium text-ink-700">{c.label}</span>
            )}
            {c.snippet && <p className="mt-0.5 line-clamp-2 text-[11.5px] leading-snug text-ink-400">{c.snippet}</p>}
          </div>
        </li>
      ))}
    </ol>
  )
}

// ---------------------------------------------------------------------------
//  Token meter
// ---------------------------------------------------------------------------
/**
 * The briefing pack a model actually reads, with the framing line that says
 * what the number means. The framing text is a prop — nothing in this kit
 * knows what any customer's context is about.
 */
export function TokenMeter({
  used,
  budget,
  framing,
  className,
}: {
  used: number
  budget: number
  framing?: ReactNode
  className?: string
}) {
  const pct = budget > 0 ? Math.min(100, (used / budget) * 100) : 0
  const tone: Tone = pct >= 100 ? 'danger' : pct >= 85 ? 'warn' : 'ok'
  return (
    <div className={cx('min-w-0', className)}>
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5">
        <span className="font-mono text-[12.5px] font-semibold text-ink-800 tabular">
          {used.toLocaleString()} <span className="font-normal text-ink-400">of {budget.toLocaleString()} tokens</span>
        </span>
        <span className="text-[11.5px] font-medium tabular" style={{ color: TONE[tone] }}>
          {Math.round(pct)}%
        </span>
      </div>
      <div
        className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full"
        style={{ background: SURFACE.track }}
        role="progressbar"
        aria-valuenow={Math.round(pct)}
        aria-valuemin={0}
        aria-valuemax={100}
      >
        <div
          className="h-full rounded-full transition-[width] duration-500 ease-swift"
          style={{ width: `${pct}%`, background: TONE[tone] }}
        />
      </div>
      {framing && <p className="mt-1.5 text-[11.5px] leading-snug text-ink-400">{framing}</p>}
    </div>
  )
}

// ---------------------------------------------------------------------------
//  SSE console — live narration
// ---------------------------------------------------------------------------
export interface SseLine {
  id?: string
  phase?: string
  at?: string
  text: string
  level?: 'info' | 'ok' | 'warn' | 'error'
}

const SSE_LEVEL: Record<NonNullable<SseLine['level']>, string> = CONSOLE_TONE

/**
 * Monospace narration grouped by phase, pinned to the bottom while you are at
 * the bottom and left alone the moment you scroll up to read something.
 */
export function SseConsole({
  lines,
  height = 240,
  emptyLine = 'Waiting for the first event…',
  className,
}: {
  lines: SseLine[]
  height?: number
  emptyLine?: string
  className?: string
}) {
  const ref = useRef<HTMLDivElement>(null)
  const stick = useRef(true)

  const onScroll = () => {
    const el = ref.current
    if (!el) return
    stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24
  }

  useLayoutEffect(() => {
    const el = ref.current
    if (el && stick.current) el.scrollTop = el.scrollHeight
  }, [lines.length])

  let lastPhase: string | undefined

  return (
    <div
      ref={ref}
      onScroll={onScroll}
      className={cx('console', className)}
      style={{ height }}
      role="log"
      aria-live="polite"
      aria-relevant="additions"
    >
      {lines.length === 0 ? (
        <div className="text-ink-500">{emptyLine}</div>
      ) : (
        lines.map((l, i) => {
          const showPhase = l.phase && l.phase !== lastPhase
          lastPhase = l.phase ?? lastPhase
          return (
            <div key={l.id ?? i}>
              {showPhase && <div className="console-phase">{l.phase}</div>}
              <div className="flex gap-2">
                {l.at && <span className="shrink-0 text-ink-500 tabular">{l.at}</span>}
                <span className="min-w-0 whitespace-pre-wrap break-words" style={{ color: SSE_LEVEL[l.level ?? 'info'] }}>
                  {l.text}
                </span>
              </div>
            </div>
          )
        })
      )}
    </div>
  )
}

// ---------------------------------------------------------------------------
//  Re-exports removed when this file was copied into platform/frontend.
//
//  Upstream, ui.tsx re-exported ten heavier primitives from sibling modules
//  (./Button, ./Gate, ./Field, ./DataTable, ...). Those siblings are not part
//  of this app: it is a landing page and a sign-in screen, and the only thing
//  any of them imports from here is `cx`. Gate alone would have pulled in
//  lib/capabilities -> lib/api.ts, i.e. ~190 endpoints of a backend that does
//  not exist in this repo.
//
//  The primitives DEFINED in this file are untouched and still exported above,
//  so the design system is intact if a screen ever needs them.
// ---------------------------------------------------------------------------

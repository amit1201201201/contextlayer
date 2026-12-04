import { useMemo, useState, type CSSProperties, type ReactNode } from 'react'
import {
  ArrowDownRight,
  ArrowRight,
  ArrowUpRight,
  Boxes,
  ChevronRight,
  FileText,
  Info,
  Layers,
  Minus,
  Search,
  TriangleAlert,
} from 'lucide-react'

import { cx, PageHeader } from './ui'
import { SparkBars, VIZ } from './charts'

/**
 * The page grammar — the shapes every screen in the product is built from.
 *
 * This file exists because the product had no page grammar at all: each screen
 * invented its own header, its own way of stating a number, its own idea of how
 * much prose belongs above the content. The result read as a series of
 * documents rather than as one application, and the single most common note was
 * that it felt heavy — which is what happens when every surface explains itself
 * in full instead of showing its content.
 *
 * The rules, taken from the reference designs and PwC's own publication style:
 *
 * · **One hero per page, and it is the only place prose is allowed to run.**
 *   Eyebrow, one headline, at most two lines under it. Everything below is
 *   content, not narration.
 * · **A number is a number.** Stat tiles carry a label, a figure and at most
 *   one line of caption — and, where the data supports one, a 14-day shape so
 *   the figure has a direction as well as a value.
 * · **Cards state what they are and how much of it there is** — a title, a
 *   short line, and a count. The reader chooses; the card does not persuade.
 * · **Three planes, tinted warm.** Page, content, summary. Depth ranks the
 *   screen; it is not decoration. See the elevation layer in `index.css`.
 * · **Orange is the accent, grey is the structure.** Fills and geometry take
 *   `#FF5100`; anything carrying text takes `#D04A02`, which is the only PwC
 *   orange that clears AA on white.
 */

/* ------------------------------------------------------------------ hero -- */

/**
 * The isometric motif from the PwC publication cover — a flat parallelogram
 * lattice, drawn rather than imported so it stays crisp at any size and takes
 * the brand orange directly.
 *
 * `#FF5100` is used here and nowhere near text: it fails AA at 3.30:1, and the
 * brand book permits it exactly like this — as a large decorative shape.
 */
function HeroMotif({ variant = 'lattice' }: { variant?: 'lattice' | 'blocks' | 'grid' | 'helix' }) {
  if (variant === 'grid') {
    return (
      <svg viewBox="0 0 320 200" className="h-full w-full" aria-hidden focusable="false">
        <defs>
          <pattern id="hx-dots" width="9" height="9" patternUnits="userSpaceOnUse">
            <circle cx="1.4" cy="1.4" r="1.4" fill="#FF5100" opacity="0.22" />
          </pattern>
          <linearGradient id="hx-grid-f" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stopColor="#FF7A33" />
            <stop offset="100%" stopColor="#D04A02" />
          </linearGradient>
        </defs>
        <rect x="4" y="20" width="150" height="150" fill="url(#hx-dots)" />
        <rect x="120" y="52" width="96" height="72" fill="#fff" stroke="#FFB58F" strokeWidth="1.5" />
        <rect x="196" y="74" width="46" height="42" fill="url(#hx-grid-f)" />
        <rect x="150" y="26" width="62" height="34" fill="none" stroke="#FFCDA8" strokeWidth="1.5" />
      </svg>
    )
  }
  if (variant === 'blocks') {
    return (
      <svg viewBox="0 0 340 200" className="h-full w-full" aria-hidden focusable="false">
        <defs>
          <linearGradient id="hx-blk" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stopColor="#FF7A33" />
            <stop offset="100%" stopColor="#D04A02" />
          </linearGradient>
        </defs>
        <g opacity="0.9">
          <path d="M40 150 L120 104 L120 60 L40 106 Z" fill="#FF5100" opacity="0.14" />
          <path d="M120 104 L200 150 L200 106 L120 60 Z" fill="#FF5100" opacity="0.26" />
          <path d="M140 92 L220 46 L300 92 L220 138 Z" fill="#FF5100" opacity="0.5" />
          <path d="M220 138 L300 92 L300 136 L220 182 Z" fill="url(#hx-blk)" />
          <path d="M140 92 L220 138 L220 182 L140 136 Z" fill="#FF5100" opacity="0.32" />
        </g>
        <path d="M62 60 L142 14 L222 60" fill="none" stroke="#FFCDA8" strokeWidth="1.5" />
      </svg>
    )
  }
  if (variant === 'helix') {
    // Two counter-rotating strands with rungs between them — the product's
    // own mark, at the weight of a watermark rather than a logo.
    const rungs = Array.from({ length: 13 }, (_, i) => i)
    return (
      <svg viewBox="0 0 340 200" className="h-full w-full" aria-hidden focusable="false">
        <defs>
          <linearGradient id="hx-strand" x1="0" y1="0" x2="1" y2="0">
            <stop offset="0%" stopColor="#FFCDA8" />
            <stop offset="55%" stopColor="#FF5100" />
            <stop offset="100%" stopColor="#D04A02" />
          </linearGradient>
        </defs>
        {rungs.map((i) => {
          const x = 22 + i * 24
          const a = 100 + Math.sin((i / 12) * Math.PI * 2.2) * 44
          const b = 100 - Math.sin((i / 12) * Math.PI * 2.2) * 44
          return (
            <line
              key={i}
              x1={x}
              y1={a}
              x2={x}
              y2={b}
              stroke="#FF5100"
              strokeWidth={1.4}
              opacity={0.18 + 0.34 * Math.abs(Math.cos((i / 12) * Math.PI * 2.2))}
            />
          )
        })}
        <path
          d="M22 144 C 70 40, 118 40, 166 144 S 262 248, 310 144"
          fill="none"
          stroke="url(#hx-strand)"
          strokeWidth={2.6}
          strokeLinecap="round"
        />
        <path
          d="M22 56 C 70 160, 118 160, 166 56 S 262 -48, 310 56"
          fill="none"
          stroke="#FFB58F"
          strokeWidth={2}
          strokeLinecap="round"
          opacity={0.75}
        />
      </svg>
    )
  }
  return (
    <svg viewBox="0 0 340 210" className="h-full w-full" aria-hidden focusable="false">
      <defs>
        <linearGradient id="hx-lat" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0%" stopColor="#FF7A33" />
          <stop offset="100%" stopColor="#D04A02" />
        </linearGradient>
      </defs>
      {/* The parallelogram pair from the playbook cover, echoed at low weight. */}
      <path d="M120 74 L214 32 L300 74 L206 116 Z" fill="none" stroke="#FFCDA8" strokeWidth="1.6" />
      <path d="M120 74 L206 116 L206 168 L120 126 Z" fill="#FF5100" opacity="0.16" />
      <path d="M206 116 L300 74 L300 126 L206 168 Z" fill="#FF5100" opacity="0.34" />
      <path d="M168 96 L214 74 L258 96 L212 118 Z" fill="url(#hx-lat)" />
      <path d="M44 150 L118 114" stroke="#FF5100" strokeWidth="1.6" opacity="0.5" />
      <circle cx="42" cy="151" r="3.4" fill="#FF5100" />
    </svg>
  )
}

export function PageHero({
  eyebrow,
  title,
  sub,
  actions,
  metrics,
  className,
}: {
  eyebrow?: string
  title: ReactNode
  /** One sentence. Two at the absolute most — this is the only prose on the page. */
  sub?: ReactNode
  actions?: ReactNode
  /** Ignored. Kept so the 40-odd existing call sites still typecheck. */
  motif?: 'lattice' | 'blocks' | 'grid' | 'helix' | 'none'
  compact?: boolean
  metrics?: Array<{ label: string; value: ReactNode; tone?: 'brand' | 'warn' | 'danger' | 'ok' }>
  variant?: 'wash' | 'graphite'
  /** Accepted and ignored — photography moved to `BrandBand`, which has room. */
  art?: string
  className?: string
}) {
  /**
   * The page header, after the revamp.
   *
   * WHAT WENT. The isometric motif, the corner bloom, the 3px flare rule and
   * the rounded, shadowed card this all used to sit in. None of it carried
   * information, and together they cost roughly 210px above the fold on every
   * screen in the product. No enterprise console opens with a marketing hero;
   * Foundry, Copilot Studio and the AWS console all open with the object's
   * name and the primary action.
   *
   * WHAT REPLACED IT. One fixed-height warm masthead containing a serif title,
   * one factual line and the actions. Optional figures sit in the separate
   * follow-up band so they never change the header height. `motif`, `compact`
   * and `variant` remain accepted for call-site compatibility.
   */
  return (
    <PageHeader
      eyebrow={eyebrow}
      title={title}
      sub={sub}
      right={actions}
      className={className}
      below={metrics && metrics.length > 0 ? (
        <div
          className="hx-figs"
          style={{ ['--hx-cols' as string]: String(Math.min(5, Math.max(2, metrics.length))) }}
        >
          {metrics.map((m) => (
            <div
              key={m.label}
              className={cx('hx-fig', m.tone === 'danger' && 'is-alert', m.tone === 'warn' && 'is-warn')}
            >
              <span className="k">{m.label}</span>
              <span className="v">{m.value}</span>
            </div>
          ))}
        </div>
      ) : undefined}
    />
  )
}

/* ------------------------------------------------------------------ stat -- */

const STAT_TONES: Record<string, { well: string; wash: string; figure?: string }> = {
  brand: { well: 'text-link', wash: 'rgba(255,81,0,0.30)' },
  ok: { well: 'text-ok', wash: 'rgba(31,122,108,0.24)' },
  warn: { well: 'text-warn', wash: 'rgba(178,106,0,0.26)', figure: 'text-warn' },
  danger: { well: 'text-danger', wash: 'rgba(196,38,24,0.26)', figure: 'text-danger' },
  muted: { well: 'text-ink-500', wash: 'rgba(20,23,28,0.10)' },
}

/**
 * A figure, its name, and — where the data supports it — its 14-day shape.
 *
 * The sparkline is not ornament: a count with no direction is the commonest way
 * a dashboard manages to be busy and uninformative at the same time. When there
 * is no honest series to draw, nothing is drawn. A fabricated trend on a
 * governance surface is a fabricated number.
 */
export function StatTile({
  label,
  value,
  caption,
  tone = 'brand',
  spark,
  delta,
  onClick,
  className,
}: {
  icon?: ReactNode
  label: string
  value: ReactNode
  caption?: string
  tone?: 'brand' | 'ok' | 'warn' | 'danger' | 'muted'
  /** A dense daily series. Rendered as bars bled to the cell's own edges. */
  spark?: number[]
  /** Signed change against the previous comparable window. */
  delta?: { value: number; suffix?: string; title?: string }
  onClick?: () => void
  className?: string
}) {
  /**
   * A figure in the summary row.
   *
   * It is no longer a tile. The five-sector band on pwc.in divides its figures
   * with VERTICAL RULES and boxes none of them, and that is the treatment
   * here: no card, no icon well, no rounded corner, no shadow. Dropping the
   * 40px icon well alone bought the caption the width it needed to stop
   * truncating, which is most of why a figure was ever hard to read.
   *
   * `icon` is still accepted and ignored so the existing call sites compile.
   */
  /* Only `danger` earns the tinted block. See helix.css — a row with three
     peach cells has no signal left to give. */
  const alert = tone === 'danger'
  const warn = tone === 'warn'
  const Tag = onClick ? 'button' : 'div'
  const hasSpark = !!spark && spark.length > 3 && spark.filter((n) => n > 0).length >= 3
  return (
    <Tag
      type={onClick ? 'button' : undefined}
      onClick={onClick}
      className={cx('hx-fig', alert && 'is-alert', warn && 'is-warn', hasSpark && 'pb-7', className)}
    >
      <span className="k">{label}</span>
      <span className="v">
        {value}
        {delta && <Delta {...delta} />}
      </span>
      {caption && <span className="c">{caption}</span>}

      {hasSpark && (
        <span
          aria-hidden
          className="pointer-events-none absolute inset-x-0 bottom-0 block h-[24px] opacity-40"
        >
          <SparkBars
            data={spark!}
            fluid
            height={24}
            width={Math.max(60, spark!.length * 4)}
            color={tone === 'muted' ? '#BFC6CC' : VIZ.accent}
          />
        </span>
      )}
    </Tag>
  )
}

function Delta({ value, suffix = '', title }: { value: number; suffix?: string; title?: string }) {
  const flat = value === 0
  const up = value > 0
  return (
    <span
      title={title}
      className={cx(
        'ml-2 inline-flex translate-y-[-3px] items-center gap-0.5 border px-1.5 py-px align-middle text-[11px] font-bold',
        flat
          ? 'border-ink-900/10 bg-paper-50 text-ink-500'
          : up
            ? 'border-ok/25 bg-ok/[0.08] text-ok'
            : 'border-danger/25 bg-danger/[0.08] text-danger',
      )}
    >
      {flat ? <Minus size={11} /> : up ? <ArrowUpRight size={11} /> : <ArrowDownRight size={11} />}
      {Math.abs(value)}
      {suffix}
    </span>
  )
}

/**
 * The summary row: figures divided by vertical rules, not a grid of cards.
 *
 * The old version was `gap-3` between rounded tiles, which reads as five
 * separate objects. On pwc.in the equivalent band is one object with rules
 * through it, and the difference is most of why that page looks composed.
 */
/** `cols` is a grid width, and six is a real one: the Dashboard's top strip
 *  reports six things an administrator is asked about, and five would have
 *  meant dropping one of them to fit the type rather than the question. */
export function MetricStrip({ children, cols = 4 }: { children: ReactNode; cols?: 3 | 4 | 5 | 6 | 7 }) {
  return (
    <div className="hx-figs" style={{ ['--hx-cols' as string]: String(cols) }}>
      {children}
    </div>
  )
}


/* ====================================================== the PwC devices ====
   The three components the mock proved out, now shared so any page can use
   them. All three carry real data — none of them is decoration.
   ========================================================================= */

/** The six brand stops the ranked ramp descends through. */
const RAMP_STOPS = ['#FD5108', '#FF7A33', '#FF9E63', '#FFBC90', '#FFD5BB', '#FFE8D4']

/**
 * Spread the six stops across however many ranked items there are, so the
 * descent stays smooth whether the estate holds 6 items or 60. Clamping at the
 * sixth stop instead leaves everything past sixth place in one flat tint.
 * Grey is never produced here — it is reserved for "holds nothing".
 */
function rampColour(i: number, count: number): string {
  if (count < 2) return RAMP_STOPS[0]
  const t = (i / (count - 1)) * (RAMP_STOPS.length - 1)
  const a = RAMP_STOPS[Math.floor(t)]
  const b = RAMP_STOPS[Math.min(RAMP_STOPS.length - 1, Math.ceil(t))]
  const k = t - Math.floor(t)
  const ch = (hex: string, o: number) => parseInt(hex.substr(1 + o * 2, 2), 16)
  let out = '#'
  for (let c = 0; c < 3; c++) {
    const v = Math.round(ch(a, c) + (ch(b, c) - ch(a, c)) * k)
    out += ('0' + v.toString(16)).slice(-2)
  }
  return out
}

/**
 * The ranked ramp — Value in Motion's "Domains 2035" column, applied to
 * whatever a page ranks.
 *
 * One band per item, width by share, shaded down the brand ramp by rank, with
 * a grey stub for the items holding nothing. It answers a question no column
 * of numbers answers — is the estate concentrated or spread? — and every band
 * is a filter.
 */
export function Ramp({
  items,
  emptyCount = 0,
  emptyLabel = 'hold nothing yet',
  unit = '',
  onPick,
  onPickEmpty,
  lede,
  right,
}: {
  items: Array<{ id: string; label: string; value: number }>
  emptyCount?: number
  emptyLabel?: string
  unit?: string
  onPick?: (id: string) => void
  onPickEmpty?: () => void
  lede?: ReactNode
  right?: ReactNode
}) {
  const ranked = useMemo(
    () => items.filter((i) => i.value > 0).sort((a, b) => b.value - a.value),
    [items],
  )
  const total = ranked.reduce((a, i) => a + i.value, 0)
  const [hover, setHover] = useState<string | null>(null)
  if (!ranked.length) return null

  const hovered = hover === '__empty' ? null : ranked.find((r) => r.id === hover)
  const hoveredIdx = hovered ? ranked.indexOf(hovered) : -1

  return (
    <div className="hx-ramp-wrap">
      <div className="hx-ramp-top">
        <p className="lede">{lede}</p>
        {right && <p className="lede">{right}</p>}
      </div>
      <div className="hx-ramp" role="group" aria-label="Distribution by rank">
        {ranked.map((r, i) => {
          const pct = (r.value / total) * 100
          return (
            <button
              key={r.id}
              type="button"
              style={{ flex: `${r.value} 1 0`, background: rampColour(i, ranked.length) }}
              title={`${r.label} — ${r.value.toLocaleString()}${unit ? ' ' + unit : ''} (${pct.toFixed(1)}%)`}
              aria-label={`${r.label}, ${r.value.toLocaleString()} ${unit}`}
              onMouseEnter={() => setHover(r.id)}
              onMouseLeave={() => setHover(null)}
              onFocus={() => setHover(r.id)}
              onBlur={() => setHover(null)}
              onClick={onPick ? () => onPick(r.id) : undefined}
            >
              {pct > 9 && <span>{Math.round(pct)}%</span>}
            </button>
          )
        })}
        {emptyCount > 0 && (
          <button
            type="button"
            style={{ flex: `0 0 ${Math.min(60, emptyCount * 10)}px` }}
            title={`${emptyCount} ${emptyLabel}`}
            aria-label={`${emptyCount} ${emptyLabel}`}
            onMouseEnter={() => setHover('__empty')}
            onMouseLeave={() => setHover(null)}
            onClick={onPickEmpty}
          />
        )}
      </div>
      <p className="hx-ramp-legend">
        {hover === '__empty' ? (
          <>
            <span className="sw" style={{ background: 'var(--g-200)' }} />
            <span className="nm">{emptyCount}</span> {emptyLabel}
          </>
        ) : hovered ? (
          <>
            <span
              className="sw"
              style={{ background: rampColour(hoveredIdx, ranked.length) }}
            />
            <span className="nm">{hovered.label}</span> · {hovered.value.toLocaleString()} {unit} ·{' '}
            {((hovered.value / total) * 100).toFixed(1)}% of the estate · rank {hoveredIdx + 1} of{' '}
            {ranked.length}
          </>
        ) : (
          <>
            <span className="sw" style={{ background: 'var(--g-200)' }} />
            Hover a band to name it.{onPick ? ' Click to filter the list.' : ''}
          </>
        )}
      </p>
    </div>
  )
}

/**
 * The action band — pwc.in/services/global-capability-centre-gcc.
 *
 * A full-bleed orange band, a bordered icon square, a small label over a large
 * bold title, an arrow at the end. It is the one loud object on a page and it
 * is the only one that carries a verb. Black on the glaze measures 5.2–8.9:1;
 * white bottoms out at 2.34:1 at the light end, which is why it is not used.
 */
export function ActionBand({
  icon,
  label,
  title,
  onClick,
}: {
  icon?: ReactNode
  label: string
  title: ReactNode
  onClick?: () => void
}) {
  return (
    <button type="button" className="hx-band" onClick={onClick}>
      <span className="sq">{icon ?? <TriangleAlert size={18} />}</span>
      <span className="txt">
        <span className="lbl">{label}</span>
        <span className="hd">{title}</span>
      </span>
      <ArrowRight size={22} className="go" />
    </button>
  )
}

/**
 * The flat selectable block — Value in Motion's scenario bars.
 *
 * No border weight, no shadow, a solid tint, a small label and an enormous
 * Helvetica Light figure. The first is peach because it is first in a sorted
 * list, not as an arbitrary highlight.
 */
export function BlockRow({ children, cols = 4 }: { children: ReactNode; cols?: 2 | 3 | 4 }) {
  return (
    <div className="hx-blocks hx-rise" style={{ ['--hx-bcols' as string]: String(cols) }}>
      {children}
    </div>
  )
}

/**
 * A lake, and what is actually in it.
 *
 * **Names, not counts.** This carried a large figure — the product count — over
 * the unit, the concept tally and the `org.pwc.…` scope path. On a list of
 * recently created lakes every one of those read `1`, so the biggest thing on
 * four cards was the one thing identical across them, while the name that tells
 * them apart was the smallest. The scope path is a machine identifier and was
 * the widest line on the card.
 *
 * So the card now answers the two questions somebody actually has here: what is
 * this lake called, and what is in it. A description is shown WHEN THERE IS ONE
 * — most rows have none, and a card that reserves space for absent prose is a
 * card full of holes.
 */
export interface BlockItem {
  id: string
  name: string
}

export function Block({
  name,
  note,
  items = [],
  count,
  createdAt,
  onClick,
  owner,
}: {
  name: string
  /** Typed when the lake was created. Usually absent. */
  note?: string | null
  /** The products inside. At most three are drawn; the rest become "+N". */
  items?: BlockItem[]
  /** The server's own count. Falls back to `items.length`. */
  count?: number
  createdAt?: string | null
  onClick?: () => void
  /**
   * WHOSE IT IS — "You", or the person and the role they hold. `mine` is
   * decided by the SERVER, against the principal the request was made by: a
   * screen comparing an id it holds locally is one stale session away from
   * labelling somebody else's lake "You".
   */
  owner?: {
    mine?: boolean
    email?: string | null
    name?: string | null
    role?: string | null
  } | null
}) {
  const [info, setInfo] = useState(false)
  const total = count ?? items.length
  const shown = items.slice(0, 3)
  const more = Math.max(0, total - shown.length)

  return (
    // A DIV CARRYING THE CARD, not a <button>.
    //
    // It was a button, which is why the (i) had to be a sibling outside it —
    // a button inside a button is invalid markup — and a sibling positioned
    // against the GRID CELL rather than the card, so it rendered in the gutter
    // beside it. The click target is now an overlay inside the card instead,
    // which puts every control back within the card's own box.
    <div className="hx-block relative">
      <span className="head">
        <span className="mark" aria-hidden>
          <Layers size={16} strokeWidth={1.9} />
        </span>
        <span className="nm">{name}</span>
      </span>

      {/* WHO OWNS IT, and how much is inside — the line AgentCore's project
          cards carry. An owner nobody recorded prints nothing rather than
          "unknown": a lake created before ownership existed is not ownerless,
          it is unrecorded. */}
      <span className="mt-1 flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-[11.5px] leading-tight text-ink-400">
        {owner?.mine ? (
          <span className="font-semibold text-brand-600">You</span>
        ) : owner?.name || owner?.email ? (
          <span className="truncate" title={owner.email ?? undefined}>
            {owner.name || owner.email}
          </span>
        ) : null}
        {owner?.role && (
          <>
            <span aria-hidden>·</span>
            <span>{owner.role.replace(/_/g, ' ')}</span>
          </>
        )}
        {(owner?.mine || owner?.name || owner?.email) && <span aria-hidden>·</span>}
        <span>{total} product{total === 1 ? '' : 's'}</span>
      </span>

      {/* THREE, THEN "+N". Every product used to print its name, description
          and source logos, so a lake with five made a card three times the
          height of a lake with one — and the row is a grid, so the tallest
          card set the height of all of them. Three names is enough to
          recognise the lake; the rest is a number. */}
      {shown.length > 0 && (
        <span className="mt-3 flex flex-col gap-1 border-t border-ink-900/[0.06] pt-2.5">
          {shown.map((it) => (
            <span
              key={it.id}
              className="flex items-center gap-2 rounded-md px-1.5 py-1 text-[12px] leading-tight text-ink-700"
            >
              {/* A MARK, not a bullet. The lake's own icon is `Layers`; a
                  product's is `Boxes` everywhere else in the product, so the
                  card reads as "a lake, containing products" rather than as an
                  indented list of strings. Brand-tinted at chip weight — the
                  names are content, not links, and a full-strength orange
                  would compete with the lake name above them. */}
              <span className="grid h-[18px] w-[18px] shrink-0 place-items-center rounded-md bg-brand-50 text-brand-600">
                <Boxes size={11} strokeWidth={2.1} />
              </span>
              <span className="truncate">{it.name}</span>
            </span>
          ))}
          {more > 0 && (
            <span className="mt-0.5 pl-1.5 text-[11.5px] font-semibold leading-tight text-brand-600">
              +{more} more
            </span>
          )}
        </span>
      )}

      {/* THE CLICK TARGET, as an overlay rather than as the card element.
          Above the text so anywhere lands on it, below the (i) so that keeps
          working. A card that opens on click gives up text selection; that is
          the trade every clickable card makes. */}
      {onClick && (
        <button
          type="button"
          aria-label={`Open ${name}`}
          onClick={onClick}
          className="absolute inset-0 z-10 cursor-pointer rounded-[inherit]"
        />
      )}

      <button
        type="button"
        aria-label={`About ${name}`}
        aria-expanded={info}
        title="Details"
        onClick={() => setInfo((v) => !v)}
        className="absolute right-2.5 top-2.5 z-20 grid h-6 w-6 place-items-center rounded-full text-ink-300 transition-colors hover:bg-ink-900/[0.06] hover:text-brand-600"
      >
        <Info size={14} />
      </button>

      {info && (
        <>
          <span className="fixed inset-0 z-30" onClick={() => setInfo(false)} />
          <span className="absolute right-2 top-9 z-40 block w-[240px] rounded-xl border border-ink-900/[0.10] bg-paper p-3 text-left shadow-[0_10px_28px_rgba(20,23,28,0.14)]">
            <span className="block text-[10.5px] font-semibold uppercase tracking-[0.1em] text-ink-400">
              Description
            </span>
            <span className="mt-0.5 block text-[12px] leading-snug text-ink-700">
              {note || 'No description'}
            </span>

            <span className="mt-2.5 grid grid-cols-2 gap-2">
              <span className="block">
                <span className="block text-[10.5px] font-semibold uppercase tracking-[0.1em] text-ink-400">
                  Products
                </span>
                <span className="mt-0.5 block text-[12.5px] font-semibold text-ink-900">
                  {total}
                </span>
              </span>
              <span className="block">
                <span className="block text-[10.5px] font-semibold uppercase tracking-[0.1em] text-ink-400">
                  Created
                </span>
                <span className="mt-0.5 block text-[12.5px] text-ink-800">
                  {createdAt
                    ? new Date(createdAt).toLocaleDateString(undefined, {
                        day: 'numeric', month: 'short', year: 'numeric',
                      })
                    : '—'}
                </span>
              </span>
            </span>

            <span className="mt-2.5 block">
              <span className="block text-[10.5px] font-semibold uppercase tracking-[0.1em] text-ink-400">
                Created by
              </span>
              <span
                className="mt-0.5 block truncate text-[12px] text-ink-800"
                title={owner?.email ?? undefined}
              >
                {owner?.email || owner?.name || 'Not recorded'}
              </span>
            </span>
          </span>
        </>
      )}
    </div>
  )
}


/**
 * The brand band — pwc.in's section pattern at full size.
 *
 * Copy on a pale panel to the left, photography to the right, PwC's own orange
 * parallelogram slabs laid across the image and bleeding off the frame. Both
 * `hero-loop.jpg` and `pwc-com-banner-3.jpg` — their assets, already in this
 * repo — carry exactly that treatment.
 *
 * It carries a real call to action, not a strapline. On the Lakes index that
 * is the queue of decisions waiting on a person; a band this size that says
 * nothing actionable is a brochure sitting in the middle of a console.
 */
export function BrandBand({
  title,
  body,
  actions,
  art,
}: {
  /** Accepted and ignored — see PageHero. */
  kicker?: string
  title: ReactNode
  body?: ReactNode
  actions?: ReactNode
  art: string
}) {
  return (
    <section className="hx-brandband">
      <div className="copy">
        <h2>{title}</h2>
        {body && <p>{body}</p>}
        {actions && <div className="row">{actions}</div>}
      </div>
      <div className="art">
        <img src={art} alt="" />
      </div>
    </section>
  )
}

/** The numbered pictogram cards that sit under the band. */
export function StepCards({ steps }: { steps: Array<{ n: string; pict: string; title: string; body: string; to?: string }> }) {
  return (
    <div className="hx-steps">
      {steps.map((s) =>
        s.to ? (
          <a key={s.n} className="hx-step" href={s.to}>
            <img src={s.pict} alt="" />
            <i>{s.n}</i>
            <b>{s.title}</b>
            <span>{s.body}</span>
          </a>
        ) : (
          <div key={s.n}>
            <img src={s.pict} alt="" />
            <i>{s.n}</i>
            <b>{s.title}</b>
            <span>{s.body}</span>
          </div>
        ),
      )}
    </div>
  )
}

/* ------------------------------------------------------------------ tile -- */

/** A destination. Icon, name, one line, and how much is inside it. */
export function NavTile({
  icon,
  title,
  detail,
  count,
  countLabel,
  onClick,
  disabled,
}: {
  icon: ReactNode
  title: string
  detail: string
  count?: number | string
  countLabel?: string
  onClick?: () => void
  disabled?: boolean
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      className={cx(
        'surface-card group flex w-full flex-col overflow-hidden p-5 text-left',
        disabled ? 'cursor-not-allowed opacity-55' : 'surface-card-hover',
      )}
    >
      <span className="grad-ember relative grid h-12 w-12 place-items-center  text-link ring-1 ring-inset ring-white/60 transition-transform duration-200 ease-swift group-hover:scale-[1.06]">
        {icon}
      </span>
      <span className="mt-4 flex items-center gap-2">
        <span className="text-[14.5px] font-semibold text-ink-900">{title}</span>
        <ChevronRight
          size={15}
          className="ml-auto shrink-0 text-ink-300 transition group-hover:translate-x-0.5 group-hover:text-link"
        />
      </span>
      <span className="mt-1.5 text-[12.5px] leading-relaxed text-ink-600">{detail}</span>
      {count !== undefined && (
        <span className="mt-4 flex items-center gap-1.5 border-t border-ink-900/[0.05] pt-3 text-[12px] text-ink-500">
          <Layers size={13} className="text-ink-300" />
          <strong className="figure text-[13px] font-semibold text-link">{count}</strong>
          {countLabel}
        </span>
      )}
    </button>
  )
}

/* --------------------------------------------------------------- stepper -- */

export function Stepper({
  steps,
  current,
}: {
  steps: string[]
  /** Zero-based. Everything before it reads as done. */
  current: number
}) {
  return (
    <div className="surface-card flex flex-wrap items-center gap-1 px-5 py-3.5">
      {steps.map((s, i) => (
        <div key={s} className="flex items-center gap-1">
          <span className="flex items-center gap-2 px-1">
            <span
              className={cx(
                'grid h-[22px] w-[22px] place-items-center rounded-full text-[11px] font-semibold',
                i < current
                  ? 'bg-ok/15 text-ok'
                  : i === current
                    ? 'grad-flare text-white shadow-[0_2px_6px_-2px_rgba(208,74,2,0.6)]'
                    : 'bg-ink-900/[0.05] text-ink-400',
              )}
            >
              {i + 1}
            </span>
            <span
              className={cx(
                'text-[12.5px]',
                i === current ? 'font-semibold text-ink-900' : 'text-ink-500',
              )}
            >
              {s}
            </span>
          </span>
          {i < steps.length - 1 && <span className="mx-2 h-px w-8 bg-ink-900/[0.12]" />}
        </div>
      ))}
    </div>
  )
}

/* ---------------------------------------------------------------- banner -- */

/** The closing strip. One claim, one route to the evidence for it. */
export function FooterBanner({
  icon,
  title,
  detail,
  action,
}: {
  icon: ReactNode
  title: string
  detail: string
  action?: ReactNode
}) {
  return (
    <div className="grad-steel-r relative flex flex-wrap items-center gap-4 overflow-hidden rounded-2xl border border-ink-900/[0.07] px-5 py-4">
      <span className="hx-pgram h-10 w-10">
        {icon}
      </span>
      <div className="min-w-[240px] flex-1">
        <div className="text-[13px] font-semibold text-ink-900">{title}</div>
        <div className="mt-0.5 text-[12px] text-ink-500">{detail}</div>
      </div>
      {action}
    </div>
  )
}

/* ------------------------------------------------------------------ card -- */

/** A content container. Title, optional one-liner, optional right-side tools. */
export function Panel({
  title,
  icon,
  sub,
  right,
  children,
  bodyClass,
  className,
  /** Tints the header so a panel can carry a status without a badge. */
  tone,
  footer,
}: {
  title?: ReactNode
  icon?: ReactNode
  sub?: ReactNode
  right?: ReactNode
  children: ReactNode
  bodyClass?: string
  className?: string
  tone?: 'brand' | 'warn' | 'danger' | 'ok'
  footer?: ReactNode
}) {
  const wells: Record<string, string> = {
    brand: 'bg-brand-50 text-link ring-brand-200/60',
    warn: 'bg-warn/10 text-warn ring-warn/20',
    danger: 'bg-danger/10 text-danger ring-danger/20',
    ok: 'bg-ok/10 text-ok ring-ok/20',
  }
  return (
    <section className={cx('surface-card overflow-hidden', className)}>
      {(title || right) && (
        <header className="flex flex-wrap items-center gap-3 border-b border-ink-900/[0.06] px-5 py-3.5">
          {icon && (
            /* The panel's icon well is the most-repeated decorative square in
               the product — every section header on every page carries one.
               Making it the parallelogram carries the mark into all of them
               for the cost of one class. */
            <span className="hx-pgram h-9 w-9">{icon}</span>
          )}
          <div className="min-w-0 flex-1">
            <div className="text-[13.5px] font-semibold text-ink-900">{title}</div>
            {sub && <div className="mt-0.5 text-[12px] leading-snug text-ink-500">{sub}</div>}
          </div>
          {right && <div className="flex shrink-0 items-center gap-2">{right}</div>}
        </header>
      )}
      <div className={bodyClass ?? 'p-5'}>{children}</div>
      {footer && (
        <div className="border-t border-ink-900/[0.06] bg-paper-50/70 px-5 py-3 text-[12px] text-ink-500">
          {footer}
        </div>
      )}
    </section>
  )
}

/* -------------------------------------------------------------- toolbars -- */

/**
 * The collection toolbar: search on the left, filters and view controls on the
 * right. Every list surface in the product uses this one, so "where do I filter
 * this" has a single answer across the whole application.
 */
export function FilterBar({
  search,
  onSearch,
  placeholder = 'Search…',
  children,
  right,
  className,
}: {
  search?: string
  onSearch?: (v: string) => void
  placeholder?: string
  children?: ReactNode
  right?: ReactNode
  className?: string
}) {
  return (
    <div className={cx('hx-toolbar', className)}>
      {onSearch && (
        <div className="grow relative">
          <Search
            size={14}
            className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-ink-400"
          />
          <input
            value={search ?? ''}
            onChange={(e) => onSearch(e.target.value)}
            placeholder={placeholder}
            className="input-search w-full"
            aria-label={placeholder}
          />
        </div>
      )}
      {children}
      {right && <div className="ml-auto flex flex-wrap items-center gap-2">{right}</div>}
    </div>
  )
}

/** A labelled `<select>` styled to match the search box beside it. */
export function SelectFilter<T extends string>({
  label,
  value,
  options,
  onChange,
  className,
}: {
  label: string
  value: T
  options: Array<{ value: T; label: string }>
  onChange: (v: T) => void
  className?: string
}) {
  return (
    <label className={cx('inline-flex items-center gap-1.5', className)}>
      <span className="text-[10.5px] font-semibold uppercase tracking-[0.09em] text-ink-400">
        {label}
      </span>
      <select
        value={value}
        onChange={(e) => onChange(e.target.value as T)}
        className="select-quiet"
        aria-label={label}
      >
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
    </label>
  )
}

/* ---------------------------------------------------------- section head -- */

/** A heading between two blocks of content. Not a panel — a rule with a name. */
export function SectionHead({
  title,
  sub,
  right,
  className,
}: {
  title: ReactNode
  sub?: ReactNode
  right?: ReactNode
  className?: string
}) {
  /**
   * Editorial, not a caps label. PwC's own section openers are set in Charter
   * with a short orange rule beside them; a 16px semibold sans heading is a
   * generic-SaaS convention that happened to be the default here.
   *
   * `sub` still renders when a caller supplies one, but most of the ones in
   * this product were explaining the section's own sort order, and those were
   * deleted at the call sites rather than styled.
   */
  /* NO ORANGE RULE. The Dashboard had already suppressed it in CSS
     (`.hx-dashboard .hx-sect .bar { display: none }`), so the device was
     already inconsistent — present on two screens, hidden on a third. The serif
     heading is the section opener on its own. The `.bar` CSS is left in place:
     it costs nothing, and putting the span back restores it. */
  return (
    <div className={cx('hx-sect', className)}>
      <div className="min-w-0">
        <h2>{title}</h2>
        {sub && <p className="mt-0.5 text-[12.5px] text-ink-500">{sub}</p>}
      </div>
      {right ? <div className="rest flex shrink-0 items-center gap-2">{right}</div> : null}
    </div>
  )
}

/* ------------------------------------------------------------ data cells -- */

/**
 * A figure inside a card's footer strip — the four-across row under a lake or
 * product card. Small, aligned, and tinted only when it needs attention.
 */
export function CellFigure({
  icon,
  label,
  value,
  tone,
  className,
}: {
  icon?: ReactNode
  label: string
  value: ReactNode
  tone?: 'warn' | 'danger' | 'ok'
  className?: string
}) {
  return (
    <div className={cx('px-4 py-3', className)}>
      <div className="flex items-center gap-1.5 text-ink-400">
        {icon}
        <span className="truncate text-[10px] font-semibold uppercase tracking-[0.09em]">
          {label}
        </span>
      </div>
      <div
        className={cx(
          'figure mt-1 text-[19px] font-semibold leading-none',
          tone === 'warn'
            ? 'text-warn'
            : tone === 'danger'
              ? 'text-danger'
              : tone === 'ok'
                ? 'text-ok'
                : 'text-ink-900',
        )}
      >
        {value}
      </div>
    </div>
  )
}

/* --------------------------------------------------------------- ranking -- */

/** The parallelogram numeral on a featured card. */
export function RankMark({ n, className }: { n: number; className?: string }) {
  /** Retired. Order conveys rank; a badge on top of it is noise. Kept as a
   *  no-op so the call sites that still pass one do not have to change. */
  void n
  void className
  return null
}

export function InsightNote({
  icon,
  children,
  tone = 'brand',
  className,
}: {
  icon?: ReactNode
  children: ReactNode
  tone?: 'brand' | 'warn' | 'ok' | 'muted'
  className?: string
}) {
  const tones: Record<string, string> = {
    brand: 'border-brand-200/70 bg-brand-50/70 text-ink-700',
    warn: 'border-warn/25 bg-warn/[0.07] text-ink-700',
    ok: 'border-ok/25 bg-ok/[0.06] text-ink-700',
    muted: 'border-ink-900/[0.08] bg-paper-50 text-ink-600',
  }
  return (
    <div
      className={cx(
        'flex items-start gap-2.5 rounded-xl border px-3.5 py-2.5 text-[12.5px] leading-relaxed',
        tones[tone],
        className,
      )}
    >
      {icon && <span className="mt-px shrink-0 text-link">{icon}</span>}
      <div className="min-w-0">{children}</div>
    </div>
  )
}

/* ------------------------------------------------------------ mini-table -- */

/**
 * The compact table under a set of feature cards — "the top five are above,
 * here is everything else". Deliberately not the windowed `DataTable`: this
 * shape is for tens of rows, already in memory, and it has to sit inside a
 * card rather than own a scroll viewport.
 */
export interface MiniColumn<T> {
  key: string
  header: ReactNode
  align?: 'left' | 'right' | 'center'
  width?: string
  sortValue?: (row: T) => string | number
  cell: (row: T) => ReactNode
}

export function MiniTable<T>({
  rows,
  columns,
  rowKey,
  onRowClick,
  sort,
  onSortChange,
  empty,
  className,
  minWidth,
  equalColumns,
  renderExpanded,
  expandLabel,
}: {
  rows: T[]
  columns: MiniColumn<T>[]
  /** Smallest the table may be before the container scrolls instead of
   *  squeezing. 560px suits four columns; a wider table needs to say so, or
   *  every header wraps onto three lines at the width it actually gets. */
  minWidth?: number
  /** Give every column the same share instead of sizing by content.
   *
   *  Auto layout hands the widest cell the most room, which is why a Product
   *  column of long names sat next to acres of gap while a Version column of
   *  "0.2.0" was squeezed. It also means the columns MOVE when the tab changes
   *  the row set — the same table appearing to redraw itself for no reason. */
  equalColumns?: boolean
  rowKey: (row: T) => string
  onRowClick?: (row: T) => void
  sort?: { key: string; dir: 'asc' | 'desc' }
  onSortChange?: (next: { key: string; dir: 'asc' | 'desc' }) => void
  empty?: ReactNode
  className?: string
  /** Draw a panel BENEATH a row, spanning every column.
   *
   *  Returning `null` for a row means it does not open, and no chevron is
   *  drawn for it -- a disclosure that opens onto nothing is worse than none.
   *
   *  Expansion is the table's own state, not the caller's: every consumer that
   *  wanted this was about to keep a `Set` of open ids and a toggle beside it,
   *  which is the same eight lines written once per table. */
  renderExpanded?: (row: T) => ReactNode
  /** Column header for the chevron. Empty by default -- the affordance is the
   *  caret itself, and a header over it labels nothing. */
  expandLabel?: string
}) {
  const [open, setOpen] = useState<Set<string>>(() => new Set())
  const sorted = useMemo(() => {
    if (!sort) return rows
    const col = columns.find((c) => c.key === sort.key)
    if (!col?.sortValue) return rows
    const dir = sort.dir === 'asc' ? 1 : -1
    return [...rows].sort((a, b) => {
      const av = col.sortValue!(a)
      const bv = col.sortValue!(b)
      if (typeof av === 'number' && typeof bv === 'number') return (av - bv) * dir
      return String(av).localeCompare(String(bv)) * dir
    })
  }, [rows, columns, sort])

  // THE HEADER STAYS. Returning the empty state alone replaced the whole
  // table, so a tab with nothing in it showed a sentence floating where a
  // table had been — the reader could not see what the columns WOULD be, and
  // switching tabs made the layout jump. The empty message goes in the body
  // instead, spanning every column, which is how the Agent Control Panel reads.
  const isEmpty = rows.length === 0 && !!empty

  return (
    <div className={cx('scroll-x', className)}>
      <table
        className={cx('w-full border-collapse', equalColumns && 'table-fixed')}
        style={{ minWidth: minWidth ?? 560 }}
      >
        <thead>
          <tr className="grad-steel-r">
            {columns.map((c) => {
              const active = sort?.key === c.key
              const sortable = !!c.sortValue && !!onSortChange
              return (
                <th
                  key={c.key}
                  style={{ width: c.width }}
                  className={cx(
                    'whitespace-nowrap border-b border-ink-900/[0.08] px-3.5 py-2.5 text-[10.5px] font-semibold uppercase tracking-[0.09em] text-ink-500',
                    c.align === 'right' ? 'text-right' : c.align === 'center' ? 'text-center' : 'text-left',
                  )}
                >
                  {sortable ? (
                    <button
                      type="button"
                      onClick={() =>
                        onSortChange!({
                          key: c.key,
                          dir: active && sort!.dir === 'desc' ? 'asc' : 'desc',
                        })
                      }
                      className={cx(
                        'inline-flex items-center gap-1 transition-colors hover:text-ink-900',
                        active && 'text-link',
                      )}
                    >
                      {c.header}
                      {/* ONLY WHERE IT MEANS SOMETHING. A caret on every header
                          is eight arrows saying "sortable", which the reader
                          learns once; the one that says which column the table
                          is ORDERED BY is the one worth drawing. */}
                      {active && (
                        <span className="text-[9px]">
                          {sort!.dir === 'asc' ? '▲' : '▼'}
                        </span>
                      )}
                    </button>
                  ) : (
                    c.header
                  )}
                </th>
              )
            })}
            {renderExpanded && (
              <th className="w-8 px-2 py-2 text-left text-[11px] font-semibold uppercase tracking-wide text-ink-400">
                {expandLabel ?? ''}
              </th>
            )}
          </tr>
        </thead>
        <tbody>
          {isEmpty && (
            <tr>
              <td
                colSpan={columns.length + (renderExpanded ? 1 : 0)}
                className="px-3.5 py-14 text-center"
              >
                {empty}
              </td>
            </tr>
          )}
          {sorted.flatMap((r) => [
            /* A row that opens on click must open on Enter too. Every list in
               this product is built on this component, so the whole of Helix
               was mouse-only until the row carried a tabindex and a key
               handler. Space is included because a control that behaves like a
               button is expected to answer to it. */
            <tr
              key={rowKey(r)}
              onClick={onRowClick ? () => onRowClick(r) : undefined}
              tabIndex={onRowClick ? 0 : undefined}
              role={onRowClick ? 'link' : undefined}
              onKeyDown={
                onRowClick
                  ? (e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault()
                        onRowClick(r)
                      }
                    }
                  : undefined
              }
              className={cx(
                'border-b border-ink-900/[0.05] transition-colors duration-150 last:border-0',
                onRowClick &&
                  'cursor-pointer hover:bg-paper-50 focus:outline-none focus-visible:bg-paper-50 focus-visible:[outline:2px_solid_var(--o-ink)] focus-visible:[outline-offset:-2px]',
              )}
            >
              {columns.map((c) => (
                <td
                  key={c.key}
                  className={cx(
                    'px-3.5 py-2.5 text-[12.5px] text-ink-700',
                    c.align === 'right'
                      ? 'text-right'
                      : c.align === 'center'
                        ? 'text-center'
                        : 'text-left',
                  )}
                >
                  {c.cell(r)}
                </td>
              ))}
              {renderExpanded && (
                <td className="px-2 py-2.5 text-right">
                  {renderExpanded(r) != null && (
                    <button
                      type="button"
                      aria-expanded={open.has(rowKey(r))}
                      aria-label={open.has(rowKey(r)) ? 'Collapse' : 'Expand'}
                      // STOPS THE CLICK. The row itself may navigate, and a
                      // disclosure that also opened the product would make the
                      // caret unusable on any table that has both.
                      onClick={(e) => {
                        e.stopPropagation()
                        setOpen((prev) => {
                          const next = new Set(prev)
                          const key = rowKey(r)
                          next.has(key) ? next.delete(key) : next.add(key)
                          return next
                        })
                      }}
                      className="rounded p-0.5 text-ink-400 transition-colors hover:bg-ink-900/[0.06] hover:text-ink-900"
                    >
                      <ChevronRight
                        size={13}
                        className={cx(
                          'transition-transform',
                          open.has(rowKey(r)) && 'rotate-90',
                        )}
                      />
                    </button>
                  )}
                </td>
              )}
            </tr>,
            renderExpanded && open.has(rowKey(r)) && renderExpanded(r) != null ? (
              /* SPANS EVERY COLUMN, including the chevron's. A panel one cell
                 short leaves a gap the width of the caret and the whole table
                 looks misaligned wherever a row is open. */
              <tr key={`${rowKey(r)}:open`} className="border-b border-ink-900/[0.05]">
                <td
                  colSpan={columns.length + 1}
                  className="bg-paper-50/60 px-3.5 py-3"
                >
                  {renderExpanded(r)}
                </td>
              </tr>
            ) : null,
          ])}
        </tbody>
      </table>
    </div>
  )
}

/* ------------------------------------------------------------------ misc -- */

/** A thin labelled progress track. Used for coverage and completeness. */
export function Meter({
  value,
  max = 100,
  label,
  right,
  tone = 'brand',
  className,
}: {
  value: number
  max?: number
  label?: ReactNode
  right?: ReactNode
  tone?: 'brand' | 'ok' | 'warn' | 'danger'
  className?: string
}) {
  const pct = max > 0 ? Math.max(0, Math.min(100, (value / max) * 100)) : 0
  const fills: Record<string, CSSProperties> = {
    brand: { backgroundImage: 'linear-gradient(90deg,#FF7A33,#FF5100)' },
    ok: { background: '#1F7A6C' },
    warn: { background: '#B26A00' },
    danger: { background: '#C42618' },
  }
  return (
    <div className={cx('min-w-0', className)}>
      {(label || right) && (
        <div className="mb-1.5 flex items-baseline justify-between gap-2">
          <span className="truncate text-[12px] text-ink-600">{label}</span>
          <span className="figure shrink-0 text-[12px] font-semibold text-ink-900">{right}</span>
        </div>
      )}
      <div className="h-[7px] w-full overflow-hidden rounded-full bg-ink-900/[0.06]">
        <div
          className="h-full rounded-full transition-[width] duration-700 ease-swift"
          style={{ width: `${pct}%`, ...fills[tone] }}
        />
      </div>
    </div>
  )
}

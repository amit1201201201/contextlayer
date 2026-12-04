import type { CSSProperties, ReactNode } from 'react'

import { cx } from './ui'

/**
 * The premium surface primitives — glass, glow, and the PwC parallelogram.
 *
 * One place, not thirty. Every screen that wants a "featured" card reaches for
 * the same component, so the treatment is consistent and a change to it is a
 * change everywhere rather than a change in the last file somebody touched.
 *
 * **Where `#FF5100` may appear.** PwC's bright orange is 3.30:1 against white —
 * below AA for text. So it is used here on geometry and fills only: rules,
 * glows, chips, the parallelogram, and buttons at button size. Text that has to
 * be read uses `#D04A02` (4.50:1) or `#B03E02` (5.94:1). That is not a stylistic
 * preference; it is the difference between a brand colour and an accessibility
 * finding in a PwC delivery review.
 *
 * **Restraint is the design.** A glow on every card is a glow on nothing. These
 * components take an `emphasis` so a screen can mark the one thing that earned
 * attention — usually because the data said so, not because a designer did.
 */

export type Emphasis = 'none' | 'soft' | 'strong'

const PWC_BRIGHT = '#FF5100'

/**
 * A card with an optional brand glow.
 *
 * The glow is a blurred radial behind the content rather than a box-shadow:
 * a shadow on a light surface reads as elevation, and elevation on everything
 * flattens the hierarchy it was meant to create.
 */
export function GlassCard({
  children,
  emphasis = 'none',
  className,
  style,
  as: Tag = 'div',
}: {
  children: ReactNode
  emphasis?: Emphasis
  className?: string
  style?: CSSProperties
  as?: 'div' | 'section' | 'article'
}) {
  return (
    <Tag
      style={style}
      className={cx(
        'relative overflow-hidden rounded-xl border transition',
        // `backdrop-blur` needs something behind it to blur. On an opaque page
        // it costs a compositing layer and buys nothing, so the translucency is
        // real: the card sits at 72% over whatever the page background is.
        'border-ink-900/[0.08] bg-paper/[0.72] backdrop-blur-[10px]',
        emphasis === 'strong' && 'border-pwc-logo-bright/40 shadow-[0_1px_24px_-12px_rgba(255,81,0,0.55)]',
        emphasis === 'soft' && 'border-ink-900/[0.12]',
        className,
      )}
    >
      {emphasis === 'strong' && (
        <span
          aria-hidden
          className="pointer-events-none absolute -right-20 -top-20 h-56 w-56 rounded-full blur-3xl"
          style={{ background: `${PWC_BRIGHT}26` }}
        />
      )}
      <span className="relative block">{children}</span>
    </Tag>
  )
}

/**
 * The PwC parallelogram, as a decorative accent.
 *
 * `aria-hidden` throughout: it carries no information, and a screen reader
 * announcing a shape is noise between the reader and the content.
 */
export function Parallelogram({
  className,
  tone = PWC_BRIGHT,
}: {
  className?: string
  tone?: string
}) {
  return (
    <span
      aria-hidden
      className={cx('inline-block h-3 w-6', className)}
      style={{
        background: tone,
        clipPath: 'polygon(20% 0%, 100% 0%, 80% 100%, 0% 100%)',
      }}
    />
  )
}

/**
 * A statistic with the parallelogram rule beneath it.
 *
 * `tabular-nums` on the figure so a column of these does not jitter as values
 * change — a dashboard whose numbers shift horizontally reads as unstable even
 * when the data is fine.
 */
export function GlassStat({
  label,
  value,
  hint,
  emphasis = 'none',
  tone,
}: {
  label: string
  value: ReactNode
  hint?: ReactNode
  emphasis?: Emphasis
  tone?: string
}) {
  return (
    <GlassCard emphasis={emphasis} className="p-3.5">
      <div className="flex items-center gap-1.5">
        <Parallelogram className="h-2 w-4" tone={tone ?? PWC_BRIGHT} />
        <span className="text-[10.5px] font-medium uppercase tracking-wide text-ink-500">
          {label}
        </span>
      </div>
      <div
        className="mt-1.5 text-[26px] font-semibold leading-none text-ink-800"
        style={{ fontVariantNumeric: 'tabular-nums' }}
      >
        {value}
      </div>
      {hint && <div className="mt-1 text-[11px] leading-snug text-ink-500">{hint}</div>}
    </GlassCard>
  )
}

/**
 * A section heading with the brand rule — used where a page needs structure
 * without another bordered box inside a bordered box.
 */
export function GlassHeading({
  title,
  sub,
  icon,
  right,
}: {
  title: string
  sub?: ReactNode
  icon?: ReactNode
  right?: ReactNode
}) {
  return (
    <div className="flex flex-wrap items-start gap-3 pb-2">
      <span className="mt-0.5 shrink-0 text-brand-600">{icon}</span>
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          <h2 className="text-[13.5px] font-semibold text-ink-800">{title}</h2>
          <span
            aria-hidden
            className="h-px flex-1"
            style={{
              background: `linear-gradient(90deg, ${PWC_BRIGHT}59, transparent)`,
            }}
          />
        </div>
        {sub && <p className="mt-0.5 text-[11.5px] leading-relaxed text-ink-500">{sub}</p>}
      </div>
      {right && <div className="shrink-0">{right}</div>}
    </div>
  )
}

/**
 * A proportional bar drawn to scale.
 *
 * To scale rather than as labelled blocks, because the shape is the point: a
 * lake that is 90% uncertified is not governed, whatever the badge on any single
 * concept says, and only a scaled bar shows that at a glance.
 */
export function GlassBar({
  segments,
}: {
  segments: Array<{ label: string; value: number; color: string }>
}) {
  const total = segments.reduce((n, s) => n + s.value, 0) || 1
  return (
    <div>
      <div className="flex h-2 overflow-hidden rounded-full bg-ink-900/[0.06]">
        {segments.map((s) => (
          <div
            key={s.label}
            title={`${s.label}: ${s.value}`}
            style={{ width: `${(s.value / total) * 100}%`, background: s.color }}
          />
        ))}
      </div>
      <div className="mt-1.5 flex flex-wrap gap-x-3 gap-y-1">
        {segments.map((s) => (
          <span key={s.label} className="flex items-center gap-1 text-[10.5px] text-ink-500">
            <span
              aria-hidden
              className="h-2 w-2 rounded-full"
              style={{ background: s.color }}
            />
            {s.label}{' '}
            <span className="text-ink-700" style={{ fontVariantNumeric: 'tabular-nums' }}>
              {s.value}
            </span>
          </span>
        ))}
      </div>
    </div>
  )
}

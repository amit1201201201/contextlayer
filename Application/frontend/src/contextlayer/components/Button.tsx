import { forwardRef, useId, type ButtonHTMLAttributes, type ReactNode } from 'react'
import { cx, Tooltip } from './ui'
import { isDenied, useCapability } from './Gate'

/**
 * Button — variant × size × loading × disabled-with-reason.
 *
 * The fourth axis is the one that matters. Every disabled button in this
 * product owes the person an explanation, so `reason` (or `action`, which
 * looks the reason up from `/me/capabilities`) is what turns a dead control
 * into a readable rule. A button disabled with no reason is a bug report
 * waiting to be filed.
 *
 * A button with a reason keeps `aria-disabled` rather than the native
 * `disabled` attribute, because a natively disabled button cannot be focused
 * and its explanation therefore cannot be read by anyone on a keyboard.
 */

export type ButtonVariant = 'brand' | 'ink' | 'light' | 'ghost' | 'danger' | 'danger-solid' | 'link'
export type ButtonSize = 'xs' | 'sm' | 'md' | 'lg'

const SIZE_CLASS: Record<ButtonSize, string> = {
  xs: 'btn-xs',
  sm: 'btn-sm',
  md: '',
  lg: 'btn-lg',
}

const ICON_PX: Record<ButtonSize, number> = { xs: 12, sm: 13, md: 15, lg: 16 }

export interface ButtonProps extends Omit<ButtonHTMLAttributes<HTMLButtonElement>, 'children'> {
  variant?: ButtonVariant
  size?: ButtonSize
  loading?: boolean
  /** Announced while loading. Defaults to the button's own label. */
  loadingLabel?: string
  icon?: ReactNode
  iconRight?: ReactNode
  block?: boolean
  /** Why this control is unavailable. Renders in a tooltip and as a description. */
  reason?: string
  /** Capability key. Denied → disabled, with the server's reason attached. */
  action?: string
  /** Renders an anchor styled identically. Use for real navigation only. */
  href?: string
  children?: ReactNode
}

function Spinner({ size }: { size: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 16 16"
      className="animate-spin"
      aria-hidden="true"
      style={{ animationDuration: '620ms' }}
    >
      <circle cx="8" cy="8" r="6.5" fill="none" stroke="currentColor" strokeOpacity="0.25" strokeWidth="2" />
      <path d="M8 1.5A6.5 6.5 0 0 1 14.5 8" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
    </svg>
  )
}

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(function Button(
  {
    variant = 'light',
    size = 'md',
    loading,
    loadingLabel,
    icon,
    iconRight,
    block,
    reason,
    action,
    href,
    className,
    children,
    disabled,
    type = 'button',
    onClick,
    ...rest
  },
  ref,
) {
  const verdict = useCapability(action ?? null)
  const denied = isDenied(verdict)
  const autoId = useId()
  const reasonId = `why-${autoId}`

  // A capability still in flight is not a denial: the control stays live and
  // the server re-checks anyway. Greying every button on first paint would
  // teach people the product is broken.
  const denyReason = reason ?? (denied ? (verdict.explanation ?? undefined) : undefined)
  const denyCode = denied ? (verdict.reason ?? undefined) : undefined
  // A reason means "explain, stay reachable". A plain `disabled` means the
  // control is inert for a reason the screen already makes obvious.
  const softDisabled = Boolean(denyReason) || Boolean(loading)
  const inert = softDisabled || Boolean(disabled)

  const classes = cx(
    'btn',
    `btn-${variant}`,
    SIZE_CLASS[size],
    block && 'w-full',
    softDisabled && 'cursor-not-allowed opacity-45',
    className,
  )

  const content = (
    <>
      {loading ? <Spinner size={ICON_PX[size]} /> : icon}
      {children}
      {!loading && iconRight}
    </>
  )

  const node =
    href && !inert ? (
      <a href={href} className={classes} aria-describedby={denyReason ? reasonId : undefined}>
        {content}
      </a>
    ) : (
      <button
        ref={ref}
        type={type}
        // Native `disabled` only where there is nothing to read. Otherwise the
        // control stays in the tab order so the reason can be reached.
        disabled={disabled && !denyReason}
        aria-disabled={inert || undefined}
        aria-busy={loading || undefined}
        aria-describedby={denyReason ? reasonId : undefined}
        aria-label={loading ? loadingLabel : undefined}
        onClick={(e) => {
          if (inert) {
            e.preventDefault()
            e.stopPropagation()
            return
          }
          onClick?.(e)
        }}
        className={classes}
        {...rest}
      >
        {content}
      </button>
    )

  if (!denyReason) return node

  return (
    <Tooltip
      id={reasonId}
      label={
        <span>
          {denyReason}
          {denyCode && <span className="mt-1 block font-mono text-[10.5px] text-ink-300">{denyCode}</span>}
        </span>
      }
    >
      {node}
    </Tooltip>
  )
})

/**
 * A square button carrying only an icon. `label` is required — an icon-only
 * control with no accessible name is a control only its author can use.
 */
export const IconButton = forwardRef<
  HTMLButtonElement,
  Omit<ButtonProps, 'children' | 'block' | 'iconRight'> & { label: string }
>(function IconButton({ label, icon, size = 'md', className, ...rest }, ref) {
  const box = size === 'xs' ? 'h-6 w-6' : size === 'sm' ? 'h-7 w-7' : size === 'lg' ? 'h-10 w-10' : 'h-8 w-8'
  return (
    <Button
      ref={ref}
      size={size}
      title={label}
      aria-label={label}
      icon={icon}
      className={cx('!px-0 !py-0', box, className)}
      {...rest}
    />
  )
})

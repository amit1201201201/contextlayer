import { cloneElement, isValidElement, useId, type ReactElement, type ReactNode } from 'react'
import { cx, DenyNotice, Tooltip } from './ui'
import { useCapability, useCapabilities } from '../lib/capabilities'
import type { CapabilityVerdict } from '../lib/types'

/**
 * Gate — the load-bearing access primitive.
 *
 * The rule it exists to hold is the product's central one: **the interface
 * never enforces, it reflects.** A control you may not use renders DISABLED
 * with its machine-readable deny reason attached — never hidden. A missing
 * button reads as a broken product; a disabled one teaches the rule, and a
 * person who can see what they would need is a person who can go and ask for
 * it.
 *
 * Three consequences follow, and all three are deliberate:
 *
 * · **Gate never returns null.** There is no prop that makes it hide a child.
 *   Hiding a control is presentation, not access control, and it spends the
 *   only chance you had to explain the rule.
 * · **A denied control stays focusable.** It carries `aria-disabled` and an
 *   `aria-describedby` pointing at its reason rather than the native `disabled`
 *   attribute, because a natively disabled button is unreachable by keyboard
 *   and its explanation is therefore unreadable to exactly the people most
 *   likely to be navigating a governance console by keyboard. Pass
 *   `hardDisable` where a native attribute is genuinely required.
 * · **While capabilities are still loading, nothing is greyed.** The verdict
 *   carries `loading`, and a "not yet known" answer is not a "no". Greying the
 *   whole application out for the length of one request teaches nobody
 *   anything, and the server re-checks every route regardless.
 *
 * The verdict comes from `lib/capabilities`, which is the single source: one
 * matrix, fetched once per identity, cached on `cap_epoch`. Enforcement lives
 * in the backend — this component is the reflection of that check, never a
 * substitute for it.
 */

export type { CapabilityVerdict }
export { useCapability, useCapabilities }

export interface GateProps {
  /** The permission key, e.g. `product.publish`. One name per thing. */
  action?: string
  /**
   * `disable` (default) renders the child disabled with its reason attached.
   * `note` renders a DenyNotice in its place — for a whole route or panel,
   * where there is no single control to grey out.
   */
  mode?: 'disable' | 'note'
  /** Overrides the sentence. The machine-readable code is still shown. */
  reason?: string
  /** Apply the native `disabled` attribute too. Costs keyboard reachability. */
  hardDisable?: boolean
  side?: 'top' | 'bottom' | 'left' | 'right'
  className?: string
  children: ReactNode | ((verdict: CapabilityVerdict) => ReactNode)
}

/**
 * True when the answer is genuinely "no", rather than "not back from the
 * server yet". The distinction is the difference between a control that
 * teaches a rule and one that flickers grey on every page load.
 */
export function isDenied(verdict: CapabilityVerdict): boolean {
  return !verdict.allowed && !verdict.loading
}

export function Gate({
  action,
  mode = 'disable',
  reason,
  hardDisable,
  side = 'top',
  className,
  children,
}: GateProps) {
  const verdict = useCapability(action ?? null)
  const autoId = useId()
  const reasonId = `deny-${autoId}`

  const body = typeof children === 'function' ? children(verdict) : children

  if (!isDenied(verdict)) return <>{body}</>

  const sentence = reason ?? verdict.explanation ?? 'You do not have permission for this action.'

  if (mode === 'note') {
    return (
      <DenyNotice
        action={action}
        reason={sentence}
        reasonCode={verdict.reason ?? undefined}
        requiredBinding={verdict.requiredBinding ?? undefined}
        requestAccessRoute={verdict.requestAccessRoute ?? undefined}
        className={className}
      />
    )
  }

  // The tooltip node *is* the description: one string, rendered once, read by
  // both the pointer and the screen reader.
  const label = (
    <span>
      {sentence}
      {verdict.reason && (
        <span className="mt-1 block font-mono text-[10.5px] text-ink-300">{verdict.reason}</span>
      )}
    </span>
  )

  const deniedProps: Record<string, unknown> = {
    'aria-disabled': true,
    'aria-describedby': reasonId,
    'data-denied': verdict.reason ?? '',
  }
  if (hardDisable) deniedProps.disabled = true

  const deniedClass = 'pointer-events-none opacity-45 grayscale-[0.35]'

  let child: ReactNode
  if (isValidElement(body)) {
    const el = body as ReactElement<any>
    child = cloneElement(el, {
      ...deniedProps,
      // pointer-events-none stops the click without stopping the focus, which
      // is the whole point: you can still tab to it and read why.
      className: cx(el.props?.className, deniedClass),
    })
  } else {
    child = (
      <span {...deniedProps} className={deniedClass}>
        {body}
      </span>
    )
  }

  return (
    <Tooltip label={label} side={side} id={reasonId} className={cx('cursor-not-allowed', className)}>
      {child}
    </Tooltip>
  )
}

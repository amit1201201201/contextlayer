import { useMemo, type ReactNode } from 'react'
import { cx, ErrorNote, Eyebrow, type HelixErrorShape } from './ui'
import { Button } from './Button'

/**
 * Wizard — numbered steps with real blocking.
 *
 * A wizard whose steps can all be clicked in any order is a tab strip wearing
 * numbers. The point of this one is the **blocking step**: a step that must be
 * satisfied before anything after it is reachable, because the later steps
 * genuinely cannot be answered without it — you cannot choose what to include
 * from a source you have not successfully connected to.
 *
 * Reachability is computed, not stored: walk the steps from the first, and stop
 * at the first blocking step that is not yet valid. Everything up to and
 * including that step is reachable; everything after it is not, and its rail
 * entry says why rather than simply going dead. Non-blocking steps never trap
 * anyone — you can move past an incomplete optional step and come back.
 */

export interface WizardStep {
  key: string
  title: string
  description?: string
  /** Nothing after this step is reachable until `valid` is true. */
  blocking?: boolean
  valid?: boolean
  /** Shown on the disabled control. `'Invalid'` explains nothing; a sentence does. */
  invalidReason?: string
  optional?: boolean
  content: ReactNode
}

export function Wizard({
  steps,
  current,
  onCurrentChange,
  onFinish,
  onCancel,
  finishLabel = 'Finish',
  busy,
  error,
  eyebrow,
  title,
  className,
}: {
  steps: WizardStep[]
  current: number
  onCurrentChange: (next: number) => void
  onFinish: () => void
  onCancel?: () => void
  finishLabel?: string
  busy?: boolean
  error?: HelixErrorShape | null
  eyebrow?: string
  title?: ReactNode
  className?: string
}) {
  /** The last index a person may move to, given the blocking steps before it. */
  const furthest = useMemo(() => {
    for (let i = 0; i < steps.length; i++) {
      const s = steps[i]
      if (s.blocking && !s.valid) return i
    }
    return steps.length - 1
  }, [steps])

  const at = Math.max(0, Math.min(steps.length - 1, current))
  const step = steps[at]
  const isLast = at === steps.length - 1
  const blockedHere = Boolean(step?.blocking && !step.valid)
  const blockReason =
    step?.invalidReason ?? 'Complete this step before continuing — later steps depend on it.'

  const go = (i: number) => {
    if (i < 0 || i > steps.length - 1) return
    if (i > furthest) return
    onCurrentChange(i)
  }

  return (
    <div className={cx('panel overflow-hidden', className)}>
      {(eyebrow || title) && (
        <div className="border-b border-ink-900/[0.06] px-5 py-4">
          {eyebrow && <Eyebrow className="mb-1">{eyebrow}</Eyebrow>}
          {title && <h2 className="text-[16px] font-semibold tracking-tight text-ink-900">{title}</h2>}
        </div>
      )}

      <div className="grid gap-0 md:grid-cols-[minmax(0,248px)_minmax(0,1fr)]">
        {/* ---- the rail ---- */}
        <ol className="border-b border-ink-900/[0.06] bg-paper-50 p-3 md:border-b-0 md:border-r">
          {steps.map((s, i) => {
            const active = i === at
            const complete = i < at && (!s.blocking || s.valid)
            const reachable = i <= furthest
            const gate = !reachable
              ? `Step ${furthest + 1} must be completed first.`
              : undefined
            return (
              <li key={s.key}>
                <button
                  type="button"
                  onClick={() => go(i)}
                  aria-current={active ? 'step' : undefined}
                  aria-disabled={!reachable || undefined}
                  title={gate}
                  className={cx(
                    'flex w-full items-start gap-3 rounded-lg px-2.5 py-2 text-left transition-colors duration-150',
                    active ? 'bg-paper shadow-card-flat' : reachable ? 'hover:bg-ink-900/[0.04]' : 'cursor-not-allowed',
                    !reachable && 'opacity-45',
                  )}
                >
                  <span
                    className={cx(
                      'mt-px flex h-[22px] w-[22px] shrink-0 items-center justify-center rounded-full text-[11px] font-bold',
                      active
                        ? 'bg-brand-500 text-white'
                        : complete
                          ? 'bg-ok/[0.12] text-ok'
                          : 'bg-ink-900/[0.06] text-ink-400',
                    )}
                  >
                    {complete && !active ? (
                      <svg viewBox="0 0 12 12" fill="none" className="h-3 w-3" aria-hidden="true">
                        <path d="M2.8 6.2 4.9 8.4 9.2 3.8" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
                      </svg>
                    ) : (
                      i + 1
                    )}
                  </span>
                  <span className="min-w-0">
                    <span
                      className={cx(
                        'block text-[12.5px] leading-snug',
                        active ? 'font-semibold text-ink-900' : 'text-ink-600',
                      )}
                    >
                      {s.title}
                      {s.optional && <span className="ml-1.5 font-normal text-ink-400">optional</span>}
                    </span>
                    {s.blocking && !s.valid && (
                      <span className="mt-0.5 block text-[11px] leading-snug text-warn">must be completed</span>
                    )}
                  </span>
                </button>
              </li>
            )
          })}
        </ol>

        {/* ---- the step ---- */}
        <div className="min-w-0">
          <div className="px-5 py-5">
            <div className="mb-4">
              <div className="text-[11px] font-semibold uppercase tracking-[0.14em] text-ink-400">
                Step {at + 1} of {steps.length}
              </div>
              <h3 className="mt-1 text-[16px] font-semibold tracking-tight text-ink-900">{step?.title}</h3>
              {step?.description && (
                <p className="mt-1.5 max-w-reading text-[12.5px] leading-relaxed text-ink-500">{step.description}</p>
              )}
            </div>
            {step?.content}
            {error && <ErrorNote error={error} className="mt-4" />}
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-ink-900/[0.06] bg-paper-50 px-5 py-3">
            <div>
              {onCancel && (
                <Button variant="ghost" size="sm" onClick={onCancel} disabled={busy}>
                  Cancel
                </Button>
              )}
            </div>
            <div className="flex items-center gap-2">
              <Button variant="light" size="sm" onClick={() => go(at - 1)} disabled={at === 0 || busy}>
                Back
              </Button>
              {isLast ? (
                <Button
                  variant="brand"
                  size="sm"
                  loading={busy}
                  reason={blockedHere ? blockReason : undefined}
                  onClick={onFinish}
                >
                  {finishLabel}
                </Button>
              ) : (
                <Button
                  variant="brand"
                  size="sm"
                  disabled={busy}
                  reason={blockedHere ? blockReason : undefined}
                  onClick={() => go(at + 1)}
                >
                  Next
                </Button>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}

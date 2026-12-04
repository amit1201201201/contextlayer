import { useId, useRef, type ReactNode } from 'react'
import { AnimatePresence, motion, useReducedMotion } from 'framer-motion'
import { cx, ErrorNote, Eyebrow, INK, SseConsole, TONE, type HelixErrorShape, type SseLine } from './ui'
import { Button } from './Button'
import { Portal, useOverlay } from './Drawer'

/**
 * JobModal — a long-running job, narrated while it runs.
 *
 * The one sentence this component exists to say is the constant below. A person
 * watching a twelve-minute compile has no way of knowing whether the browser
 * tab is the job or merely a window onto it, and the safe assumption — "I had
 * better not touch anything" — costs them the rest of their afternoon. Saying
 * it plainly, every time, is worth more than any spinner.
 *
 * Two supporting decisions follow from the same honesty:
 *
 * · The step checklist shows what is *actually* known: pending, running, done,
 *   failed, skipped. There is no percentage, because there is no honest one —
 *   a progress bar interpolated from a step count is a fabricated number.
 * · Closing is never blocked. The dialog is a view onto the job, so refusing to
 *   let it close would be pretending otherwise.
 */

export const JOB_CONTINUES_LINE = 'This continues if you close this page.'

export type JobStepState = 'pending' | 'running' | 'done' | 'failed' | 'skipped'

export interface JobStep {
  key: string
  label: string
  state: JobStepState
  detail?: string
  /** When it finished. Blank while pending — never a guess. */
  at?: string
}

/**
 * Resolved at call time, not at module scope. `ui.tsx` re-exports this module,
 * so reading a `const` out of it while it is still evaluating would be a
 * temporal-dead-zone crash on first import — the kind that only shows up in the
 * built bundle.
 */
function stepColor(state: JobStepState): string {
  switch (state) {
    case 'running':
      return TONE.brand
    case 'done':
      return TONE.ok
    case 'failed':
      return TONE.danger
    case 'skipped':
      return INK[400]
    default:
      return INK[300]
  }
}

function StepIcon({ state }: { state: JobStepState }) {
  const color = stepColor(state)
  if (state === 'done') {
    return (
      <svg viewBox="0 0 16 16" fill="none" className="h-4 w-4" aria-hidden="true">
        <circle cx="8" cy="8" r="7" fill={color} fillOpacity="0.12" stroke={color} strokeWidth="1.4" />
        <path d="M4.8 8.2 7 10.4l4.2-4.6" stroke={color} strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    )
  }
  if (state === 'failed') {
    return (
      <svg viewBox="0 0 16 16" fill="none" className="h-4 w-4" aria-hidden="true">
        <circle cx="8" cy="8" r="7" fill={color} fillOpacity="0.12" stroke={color} strokeWidth="1.4" />
        <path d="M5.6 5.6l4.8 4.8M10.4 5.6l-4.8 4.8" stroke={color} strokeWidth="1.7" strokeLinecap="round" />
      </svg>
    )
  }
  if (state === 'running') {
    return (
      <svg viewBox="0 0 16 16" fill="none" className="h-4 w-4 motion-safe:animate-spin" style={{ animationDuration: '900ms' }} aria-hidden="true">
        <circle cx="8" cy="8" r="6.4" stroke={color} strokeOpacity="0.22" strokeWidth="1.6" />
        <path d="M8 1.6A6.4 6.4 0 0 1 14.4 8" stroke={color} strokeWidth="1.6" strokeLinecap="round" />
      </svg>
    )
  }
  if (state === 'skipped') {
    return (
      <svg viewBox="0 0 16 16" fill="none" className="h-4 w-4" aria-hidden="true">
        <circle cx="8" cy="8" r="6.4" stroke={color} strokeWidth="1.4" strokeDasharray="2.6 2.4" />
      </svg>
    )
  }
  return (
    <svg viewBox="0 0 16 16" fill="none" className="h-4 w-4" aria-hidden="true">
      <circle cx="8" cy="8" r="6.4" stroke={color} strokeWidth="1.4" />
    </svg>
  )
}

export function JobModal({
  open,
  onClose,
  title,
  eyebrow = 'Job',
  jobId,
  status,
  steps,
  lines,
  error,
  onCancel,
  footer,
  jobRoute,
}: {
  open: boolean
  onClose: () => void
  title: ReactNode
  eyebrow?: string
  /** The job's id, so the run can be found again after the tab is closed. */
  jobId?: string
  status: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled'
  steps: JobStep[]
  lines: SseLine[]
  error?: HelixErrorShape | null
  onCancel?: () => void
  footer?: ReactNode
  /** The route this run lives at. Every run is a page, not only a modal. */
  jobRoute?: string
}) {
  const panel = useRef<HTMLDivElement>(null)
  const auto = useId()
  const titleId = `jm${auto}-t`
  const reduce = useReducedMotion()
  useOverlay(open, panel, onClose)

  const done = steps.filter((s) => s.state === 'done').length
  const running = status === 'queued' || status === 'running'

  const statusTone =
    status === 'failed' ? TONE.danger : status === 'succeeded' ? TONE.ok : status === 'cancelled' ? TONE.muted : TONE.brand

  return (
    <Portal>
      <AnimatePresence>
        {open && (
          <motion.div
            className="fixed inset-0 z-dialog flex items-end justify-center p-4 sm:items-center"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: reduce ? 0 : 0.15 }}
          >
            <div className="scrim" onClick={onClose} aria-hidden="true" />
            <motion.div
              ref={panel}
              role="dialog"
              aria-modal="true"
              aria-labelledby={titleId}
              tabIndex={-1}
              initial={{ opacity: 0, y: 10, scale: 0.985 }}
              animate={{ opacity: 1, y: 0, scale: 1 }}
              exit={{ opacity: 0, y: 6, scale: 0.99 }}
              transition={{ duration: reduce ? 0 : 0.2, ease: [0.16, 1, 0.3, 1] }}
              className="overlay-card relative flex max-h-[88vh] w-full max-w-[820px] flex-col outline-none"
            >
              <header className="flex items-start justify-between gap-4 border-b border-ink-900/[0.06] px-5 py-4">
                <div className="min-w-0">
                  <Eyebrow className="mb-1">{eyebrow}</Eyebrow>
                  <h2 id={titleId} className="text-[16px] font-semibold leading-tight tracking-tight text-ink-900">
                    {title}
                  </h2>
                  <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11.5px]">
                    <span className="font-semibold" style={{ color: statusTone }}>
                      {status}
                    </span>
                    <span className="text-ink-200">·</span>
                    <span className="text-ink-500 tabular">
                      {done} of {steps.length} steps complete
                    </span>
                    {jobId && (
                      <>
                        <span className="text-ink-200">·</span>
                        <span className="font-mono text-ink-400">{jobId}</span>
                      </>
                    )}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={onClose}
                  aria-label="Close"
                  className="-mr-1 -mt-1 shrink-0 rounded-lg p-1.5 text-ink-400 transition-colors duration-150 hover:bg-ink-900/[0.05] hover:text-ink-900"
                >
                  <svg viewBox="0 0 16 16" fill="none" className="h-4 w-4" aria-hidden="true">
                    <path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" />
                  </svg>
                </button>
              </header>

              <div className="grid min-h-0 flex-1 gap-0 overflow-hidden sm:grid-cols-[minmax(0,260px)_minmax(0,1fr)]">
                {/* ---- the checklist ---- */}
                <ol className="min-h-0 overflow-y-auto border-b border-ink-900/[0.06] px-4 py-3 sm:border-b-0 sm:border-r">
                  {steps.map((s) => (
                    <li key={s.key} className="flex gap-2.5 py-1.5">
                      <span className="mt-px shrink-0">
                        <StepIcon state={s.state} />
                      </span>
                      <div className="min-w-0 flex-1">
                        <div
                          className={cx(
                            'text-[12.5px] leading-snug',
                            s.state === 'pending'
                              ? 'text-ink-400'
                              : s.state === 'running'
                                ? 'font-semibold text-ink-900'
                                : s.state === 'skipped'
                                  ? 'text-ink-400 line-through'
                                  : 'text-ink-700',
                          )}
                        >
                          {s.label}
                        </div>
                        {s.detail && <div className="mt-0.5 text-[11px] leading-snug text-ink-400">{s.detail}</div>}
                      </div>
                      {s.at && <span className="shrink-0 font-mono text-[10.5px] text-ink-300 tabular">{s.at}</span>}
                    </li>
                  ))}
                </ol>

                {/* ---- the narration ---- */}
                <div className="flex min-h-0 flex-col p-4">
                  <SseConsole lines={lines} height={260} className="flex-1" />
                  {error && <ErrorNote error={error} className="mt-3" />}
                </div>
              </div>

              <footer className="flex flex-wrap items-center justify-between gap-3 border-t border-ink-900/[0.06] bg-paper-50 px-5 py-3">
                {/* The literal line. It is the point of this component. */}
                <p className="text-[12.5px] font-medium text-ink-600">{JOB_CONTINUES_LINE}</p>
                <div className="flex flex-wrap items-center gap-2">
                  {footer}
                  {jobRoute && (
                    <Button variant="ghost" size="sm" href={jobRoute}>
                      Open the run
                    </Button>
                  )}
                  {running && onCancel && (
                    <Button variant="danger" size="sm" onClick={onCancel}>
                      Cancel job
                    </Button>
                  )}
                  <Button variant="light" size="sm" onClick={onClose}>
                    Close
                  </Button>
                </div>
              </footer>
            </motion.div>
          </motion.div>
        )}
      </AnimatePresence>
    </Portal>
  )
}

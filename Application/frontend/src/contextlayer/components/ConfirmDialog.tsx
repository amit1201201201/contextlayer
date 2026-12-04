import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { AnimatePresence, motion, useReducedMotion } from 'framer-motion'
import { cx, ErrorNote, type HelixErrorShape } from './ui'
import { Button } from './Button'
import { Portal, useOverlay } from './Drawer'

/**
 * ConfirmDialog — the only dialog in the product.
 *
 * Everything else that wants to be a modal is a route. This one earns its
 * existence because a confirmation is genuinely modal in intent: it is a
 * question whose answer must arrive before anything else happens, it has no
 * URL worth sharing, and it holds no state you could navigate back to. The
 * moment a dialog wants tabs, a wizard, or a second screen, it was always a
 * page — see the note on Drawer.
 *
 * The mandatory-reason variant is the load-bearing one. A destructive action on
 * a governed object writes a ledger entry, and a ledger entry whose `reason` is
 * empty is a record that answers *what* and *who* while silently dropping
 * *why* — which is the field anybody reading it six months later actually came
 * for. So the reason is collected before the action, not requested after it,
 * and the confirm button says exactly why it is disabled until it is there.
 */

export interface ConfirmDialogProps {
  open: boolean
  onCancel: () => void
  /** Handed the reason when `requireReason` is set. */
  onConfirm: (reason?: string) => void
  title: ReactNode
  body?: ReactNode
  /** What will actually happen, in plain sentences. One per consequence. */
  consequences?: ReactNode[]
  tone?: 'default' | 'danger'
  confirmLabel?: string
  cancelLabel?: string
  /** Collects a reason and refuses to confirm without one. */
  requireReason?: boolean
  reasonLabel?: string
  reasonPlaceholder?: string
  minReasonLength?: number
  /** Type-to-confirm. Use for the irreversible ones only, or it becomes noise. */
  confirmPhrase?: string
  /** Why confirming is not possible yet, for a condition that lives in `body` (nothing selected, say). */
  blocked?: string
  busy?: boolean
  error?: HelixErrorShape | null
}

export function ConfirmDialog({
  open,
  onCancel,
  onConfirm,
  title,
  body,
  consequences,
  tone = 'default',
  confirmLabel = 'Confirm',
  cancelLabel = 'Cancel',
  requireReason,
  reasonLabel = 'Reason',
  reasonPlaceholder = 'Why is this being done?',
  minReasonLength = 12,
  confirmPhrase,
  blocked,
  busy,
  error,
}: ConfirmDialogProps) {
  const panel = useRef<HTMLDivElement>(null)
  const auto = useId()
  const titleId = `cd${auto}-t`
  const reasonId = `cd${auto}-r`
  const phraseId = `cd${auto}-p`
  const reduce = useReducedMotion()
  const [reason, setReason] = useState('')
  const [phrase, setPhrase] = useState('')

  useOverlay(open, panel, busy ? undefined : onCancel)

  useEffect(() => {
    if (open) {
      setReason('')
      setPhrase('')
    }
  }, [open])

  const reasonShort = requireReason && reason.trim().length < minReasonLength
  const phraseWrong = Boolean(confirmPhrase) && phrase.trim() !== confirmPhrase
  const blockedBecause = blocked
    ? blocked
    : reasonShort
    ? `Enter at least ${minReasonLength} characters. This reason is recorded on the ledger entry.`
    : phraseWrong
      ? `Type “${confirmPhrase}” to confirm.`
      : undefined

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
            <div className="scrim" onClick={() => !busy && onCancel()} aria-hidden="true" />
            <motion.div
              ref={panel}
              role={tone === 'danger' ? 'alertdialog' : 'dialog'}
              aria-modal="true"
              aria-labelledby={titleId}
              tabIndex={-1}
              initial={{ opacity: 0, y: 10, scale: 0.985 }}
              animate={{ opacity: 1, y: 0, scale: 1 }}
              exit={{ opacity: 0, y: 6, scale: 0.99 }}
              transition={{ duration: reduce ? 0 : 0.2, ease: [0.16, 1, 0.3, 1] }}
              className="overlay-card relative w-full max-w-[480px] outline-none"
            >
              <div className="px-5 pb-4 pt-5">
                <div className="flex items-start gap-3">
                  {tone === 'danger' && (
                    <span
                      className="mt-px flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-danger/[0.08] text-danger"
                      aria-hidden="true"
                    >
                      <svg viewBox="0 0 20 20" fill="none" className="h-4 w-4">
                        <path d="M10 3.2 18 17H2z" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round" />
                        <path d="M10 8v3.4" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
                        <circle cx="10" cy="14" r="0.9" fill="currentColor" />
                      </svg>
                    </span>
                  )}
                  <div className="min-w-0">
                    <h2 id={titleId} className="text-[15.5px] font-semibold leading-snug tracking-tight text-ink-900">
                      {title}
                    </h2>
                    {body && <div className="mt-1.5 text-[13px] leading-relaxed text-ink-600">{body}</div>}
                  </div>
                </div>

                {consequences && consequences.length > 0 && (
                  <ul className="mt-3.5 space-y-1.5 rounded-xl border border-ink-900/[0.07] bg-paper-50 px-3.5 py-3">
                    {consequences.map((c, i) => (
                      <li key={i} className="flex gap-2 text-[12.5px] leading-snug text-ink-600">
                        <span className="mt-[7px] h-1 w-1 shrink-0 rounded-full bg-ink-300" aria-hidden="true" />
                        <span className="min-w-0">{c}</span>
                      </li>
                    ))}
                  </ul>
                )}

                {requireReason && (
                  <div className="mt-4">
                    <label htmlFor={reasonId} className="field-label">
                      {reasonLabel} <span className="text-brand-600">*</span>
                    </label>
                    <textarea
                      id={reasonId}
                      rows={3}
                      value={reason}
                      onChange={(e) => setReason(e.target.value)}
                      placeholder={reasonPlaceholder}
                      aria-describedby={`${reasonId}-h`}
                      aria-invalid={reasonShort && reason.length > 0 ? true : undefined}
                      className="field-input mt-1.5 resize-y"
                    />
                    <p id={`${reasonId}-h`} className="field-hint mt-1.5">
                      Recorded verbatim on the ledger entry for this action.
                    </p>
                  </div>
                )}

                {confirmPhrase && (
                  <div className="mt-4">
                    <label htmlFor={phraseId} className="field-label">
                      Type <span className="font-mono text-ink-900">{confirmPhrase}</span> to confirm
                    </label>
                    <input
                      id={phraseId}
                      value={phrase}
                      onChange={(e) => setPhrase(e.target.value)}
                      autoComplete="off"
                      spellCheck={false}
                      className="field-input mt-1.5 font-mono"
                    />
                  </div>
                )}

                {error && <ErrorNote error={error} className="mt-4" />}
              </div>

              <div
                className={cx(
                  'flex flex-wrap items-center justify-end gap-2 rounded-b-2xl border-t border-ink-900/[0.06] px-5 py-3',
                  tone === 'danger' ? 'bg-danger/[0.04]' : 'bg-paper-50',
                )}
              >
                <Button variant="ghost" size="sm" onClick={onCancel} disabled={busy}>
                  {cancelLabel}
                </Button>
                <Button
                  variant={tone === 'danger' ? 'danger-solid' : 'brand'}
                  size="sm"
                  loading={busy}
                  reason={blockedBecause}
                  onClick={() => onConfirm(requireReason ? reason.trim() : undefined)}
                >
                  {confirmLabel}
                </Button>
              </div>
            </motion.div>
          </motion.div>
        )}
      </AnimatePresence>
    </Portal>
  )
}

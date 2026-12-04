import { useEffect, useState } from 'react'
import { Check, X } from 'lucide-react'

/**
 * A transient confirmation, bottom-left.
 *
 * THIS CODEBASE HAS DELIBERATELY AVOIDED TOASTS, and the reasoning is worth
 * keeping: a failure belongs on the row it refused, with its cause and its
 * remedy, not in a red banner that vanishes before it can be read. Every other
 * mention of "toast" in this tree is a comment explaining that choice.
 *
 * NOTHING HERE OVERTURNS THAT. This is for SUCCESS ONLY — "the thing you asked
 * for happened" — where there is no diagnosis to show and the alternative is
 * silence. Creating a lake navigated straight into an empty cockpit with no
 * acknowledgement that anything had been created at all.
 *
 * So: no error variant, on purpose. An error routed through here would be an
 * error nobody could act on.
 *
 * It disappears on its own because a confirmation that must be dismissed is a
 * dialog, and it is dismissible because four seconds is the wrong length for
 * somebody who was reading something else.
 */
export function Toast({
  message,
  onDone,
  ms = 4000,
}: {
  message: string
  onDone?: () => void
  ms?: number
}) {
  const [leaving, setLeaving] = useState(false)

  useEffect(() => {
    // Two timers: one to start the fade, one to unmount after it. Unmounting
    // straight from the visible state makes the thing blink out, which reads as
    // a glitch rather than a dismissal.
    const fade = setTimeout(() => setLeaving(true), ms)
    const gone = setTimeout(() => onDone?.(), ms + 220)
    return () => {
      clearTimeout(fade)
      clearTimeout(gone)
    }
  }, [ms, onDone])

  return (
    <div
      // `polite`, not `assertive`: this is a confirmation, and interrupting a
      // screen reader mid-sentence to announce a success is the audible version
      // of a banner that steals focus.
      role="status"
      aria-live="polite"
      className={[
        'fixed bottom-5 left-5 z-[90] flex items-center gap-2.5',
        'border border-ink-900/[0.12] bg-paper px-3.5 py-2.5 shadow-overlay',
        'transition-all duration-200',
        leaving ? 'translate-y-1 opacity-0' : 'translate-y-0 opacity-100',
      ].join(' ')}
    >
      <span className="grid h-5 w-5 shrink-0 place-items-center rounded-full bg-brand-600/[0.12] text-brand-600">
        <Check size={12} strokeWidth={2.6} />
      </span>
      <span className="text-[12.5px] leading-none text-ink-900">{message}</span>
      <button
        onClick={() => onDone?.()}
        aria-label="Dismiss"
        className="ml-1.5 -mr-1 rounded p-1 text-ink-400 transition-colors hover:text-ink-900"
      >
        <X size={13} />
      </button>
    </div>
  )
}

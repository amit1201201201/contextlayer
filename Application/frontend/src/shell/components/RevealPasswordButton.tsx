import { useEffect, useRef, useState } from 'react'
import { Eye, EyeOff } from 'lucide-react'

/**
 * The eye that turns a password field into plain text, and puts it back.
 *
 * WHY IT UNDOES ITSELF. A reveal that stays on is a password left on screen
 * for whoever walks past next -- and on a sign-in page the person is usually
 * about to look away, at a phone for a code or at whoever just came in. So the
 * reveal is a glance, not a mode: it re-masks after eight seconds, when focus
 * leaves the field, and whenever the form is submitted.
 *
 * WHY THIS IS A COMPONENT AND NOT THREE COPIES. There are three password
 * fields across sign-in and sign-up, and the timer, the cleanup and the
 * accessible name have to behave identically in all of them. Copying the state
 * into each is how one of them ends up without the timer.
 *
 * THE TIMER IS CLEARED ON UNMOUNT, which matters here: signing in navigates
 * away while the timeout is still pending, and a setState after that is a React
 * warning and a leak.
 */
export function useRevealPassword(seconds = 8) {
  const [revealed, setRevealed] = useState(false)
  const timer = useRef<number | null>(null)

  const clear = () => {
    if (timer.current !== null) {
      window.clearTimeout(timer.current)
      timer.current = null
    }
  }

  useEffect(() => clear, [])

  const hide = () => {
    clear()
    setRevealed(false)
  }

  const toggle = () => {
    clear()
    setRevealed((was) => {
      if (was) return false
      timer.current = window.setTimeout(() => setRevealed(false), seconds * 1000)
      return true
    })
  }

  return { revealed, toggle, hide, inputType: revealed ? 'text' : 'password' }
}

export function RevealPasswordButton({
  revealed,
  onToggle,
  label = 'password',
}: {
  revealed: boolean
  onToggle: () => void
  label?: string
}) {
  return (
    <button
      type="button"
      onClick={onToggle}
      // `tabIndex={-1}` deliberately NOT set: someone using the keyboard has
      // the same reason to check what they typed as anyone else.
      aria-pressed={revealed}
      aria-label={revealed ? `Hide ${label}` : `Show ${label}`}
      title={revealed ? `Hide ${label}` : `Show ${label}`}
      className="shrink-0 rounded p-0.5 text-ink-400 transition-colors hover:text-ink-700 focus:outline-none focus-visible:ring-2 focus-visible:ring-pwc-logo-bright/50"
    >
      {revealed ? <EyeOff size={15} /> : <Eye size={15} />}
    </button>
  )
}

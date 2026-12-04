import { useEffect, useState } from 'react'

/**
 * Reveal a finished answer as though it were arriving.
 *
 * **This is a reveal, not a stream, and the distinction matters.** `POST
 * /playground:ask` is a single request that returns one JSON body once the
 * gateway has retrieved, planned SQL, executed it and synthesised — there is no
 * token channel to subscribe to. What this does is take the completed text and
 * uncover it at a readable rate, which is what makes a chat feel alive rather
 * than what makes it fast. Real streaming would need an SSE route and a
 * completer that yields tokens; until that exists, pretending the plumbing is
 * there would be the dishonest option, and revealing nothing at all would throw
 * away the one part of the effect that is genuinely about readability.
 *
 * Two things it gets right that a naive `slice()` does not:
 *
 * · **Reduced motion is honoured.** Someone who has asked the OS to stop moving
 *   things gets the whole answer immediately.
 * · **A half-revealed fence is closed.** Markdown mid-reveal is invalid
 *   markdown: stop inside a ``` block and every remaining paragraph renders as
 *   code until the closing fence appears. Counting the fences and adding the
 *   missing one keeps the partial render honest.
 */
export function useStreamedText(full: string, enabled: boolean): string {
  const [n, setN] = useState(() => (enabled ? 0 : full.length))

  useEffect(() => {
    if (!enabled) {
      setN(full.length)
      return
    }
    if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) {
      setN(full.length)
      return
    }

    setN(0)
    let raf = 0
    let start = 0
    // Fast enough not to make anybody wait for prose they can already read,
    // slow enough that the motion registers. Roughly a brisk read-aloud pace.
    const CPS = 1100
    const step = (t: number) => {
      if (!start) start = t
      const chars = Math.floor(((t - start) / 1000) * CPS)
      if (chars >= full.length) {
        setN(full.length)
        return
      }
      setN(chars)
      raf = requestAnimationFrame(step)
    }
    raf = requestAnimationFrame(step)
    return () => cancelAnimationFrame(raf)
  }, [full, enabled])

  if (n >= full.length) return full

  const partial = full.slice(0, n)
  const fences = (partial.match(/```/g) || []).length
  return fences % 2 === 1 ? partial + '\n```' : partial
}

import { useEffect } from 'react'

/**
 * Reveal-on-scroll, via one IntersectionObserver for the whole page.
 *
 * Every element carrying `.reveal` fades and rises as it enters the viewport.
 * Three decisions worth naming:
 *
 * · **One observer, not one per element.** A page with forty revealing blocks
 *   would otherwise create forty observers, each with its own callback queue.
 * · **`unobserve` after firing.** The animation is a one-shot; leaving the
 *   element observed means it re-fires on every scroll reversal, which reads
 *   as flicker.
 * · **It fails OPEN.** If the observer never runs — no support, a JS error
 *   upstream, a test environment — the fallback marks everything visible.
 *   Content that needs JavaScript to become readable is content that is
 *   sometimes unreadable, which is not a trade a marketing page should make.
 *
 * `prefers-reduced-motion` is handled in CSS rather than here, so the class is
 * still applied and the layout is identical either way.
 */
export function useReveal(deps: unknown[] = []) {
  useEffect(() => {
    const nodes = Array.from(document.querySelectorAll<HTMLElement>('.reveal'))
    if (!nodes.length) return

    if (typeof IntersectionObserver === 'undefined') {
      nodes.forEach((n) => n.classList.add('in-view'))
      return
    }

    const io = new IntersectionObserver(
      (entries) => {
        for (const e of entries) {
          if (!e.isIntersecting) continue
          e.target.classList.add('in-view')
          io.unobserve(e.target)
        }
      },
      // Fire a little before the element is fully on screen, so the motion has
      // finished by the time it is centred and being read.
      { rootMargin: '0px 0px -12% 0px', threshold: 0.12 },
    )

    nodes.forEach((n) => io.observe(n))

    // A safety net for anything already past the fold on load — an observer
    // does report those, but only after a frame, and a blank first paint on a
    // deep link is worse than an un-animated one.
    const t = setTimeout(() => {
      nodes.forEach((n) => {
        if (n.getBoundingClientRect().top < window.innerHeight) n.classList.add('in-view')
      })
    }, 400)

    return () => {
      clearTimeout(t)
      io.disconnect()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps)
}

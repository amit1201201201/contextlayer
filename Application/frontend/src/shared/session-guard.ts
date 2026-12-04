/**
 * Stop the browser showing a signed-out person a signed-in page.
 *
 * THE BUG THIS EXISTS FOR. Sign out, then press Forward (or Back): the
 * dashboard appears, fully rendered, with no sign-in. Nothing was actually
 * authorised -- every API call behind it answers 401, and the cookies really
 * are gone -- but the person is looking at an application they have been
 * signed out of, which is indistinguishable from a broken sign-out.
 *
 * WHY THE ROUTE GUARDS DO NOT CATCH IT. They are React effects, and on a
 * back/forward cache restore React never remounts. The browser freezes the
 * whole page -- DOM, JavaScript heap, component state -- and thaws it exactly
 * as it was. No effect re-runs, no router transition happens, no request is
 * made. The guard is not bypassed so much as never asked.
 *
 * `pageshow` is the only event that fires in both cases, and
 * `event.persisted` is what distinguishes a bfcache restore from a normal
 * load. It is the same mechanism `ConnectorsCatalogue` already uses to reset
 * OAuth state after a back-navigation; this applies it to the session.
 *
 * WHY IT CHECKS A COOKIE RATHER THAN THE STORE. The store is part of the
 * frozen heap, so on restore it still says "authenticated" -- asking it would
 * get the stale answer that caused the problem. `ag_session_exp` is set by the
 * control plane as a deliberately readable marker ("the SPA needs it to know a
 * session exists"; the tokens themselves stay HttpOnly), and logout clears it
 * with the rest. Its ABSENCE is therefore an honest, synchronous signal that
 * survives the freeze, because cookies live outside the page.
 *
 * A reload rather than a redirect: it throws away the stale heap and lets each
 * application's own bootstrap decide where an anonymous visitor belongs. This
 * file then needs to know nothing about anyone's routes.
 */

/** The control plane's readable session marker. See `SESSION_MARKER_COOKIE`. */
const SESSION_MARKER = 'ag_session_exp'

/**
 * Is there a session marker in the cookie jar?
 *
 * Exported because the stores need the same answer at BOOT that this guard
 * needs on a bfcache restore, and two copies of that test would drift.
 */
export function hasSession(): boolean {
  if (typeof document === 'undefined') return true
  return document.cookie
    .split(';')
    .some((c) => c.trim().startsWith(`${SESSION_MARKER}=`))
}

/**
 * Install the guard. Call once, from an application's entry point, before it
 * renders.
 *
 * Safe to call in an app that has no session yet: an anonymous visitor being
 * "reloaded" on a bfcache restore lands on the same public page they were
 * already looking at.
 */
export function installSessionGuard(): void {
  if (typeof window === 'undefined') return

  window.addEventListener('pageshow', (event) => {
    // A normal load already ran the app's bootstrap; only a restore skipped it.
    if (!(event as PageTransitionEvent).persisted) return
    if (hasSession()) return
    // Signed out while this page sat in the cache. Rebuild from scratch.
    window.location.reload()
  })
}

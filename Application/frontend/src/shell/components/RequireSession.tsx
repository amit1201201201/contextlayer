import type { ReactNode } from 'react'
import { Navigate, useLocation } from 'react-router-dom'
import { useSession } from '../lib/session'
import { RETURN_PARAM, safeReturnTo } from '../../shared/return-to'

/**
 * The console is not reachable without a session.
 *
 * THERE WAS NO GUARD HERE AT ALL. `ConsoleLayout` read `role` to decide what
 * to render in the account menu, which looks like a check and is not one:
 * typing `/#/console/users` opened User Management for anyone. The screen was
 * empty, because every request behind it 401'd -- but "empty" is what an
 * organisation with no users also looks like, so the page reported an
 * authorisation failure as data. The control plane was never fooled; the
 * person in front of the browser was.
 *
 * WHAT THIS DOES AND DOES NOT PROMISE. It is a redirect, not a permission.
 * Anyone can edit a store in devtools and render whatever they like; nobody
 * can forge a signature, and `require_operator` on the control plane is what
 * actually decides. This exists so an honest visitor is sent somewhere useful
 * instead of being shown a shell full of failed requests.
 *
 * WHILE THE SESSION IS STILL BOOTING, NOTHING IS DECIDED. The store starts at
 * `booting` and only becomes `authenticated` once the cookie has been checked.
 * Redirecting during that window would bounce every signed-in person to
 * sign-in on a hard refresh -- the bug that makes people believe a deep link
 * "does not work". So `booting` and `authenticating` render nothing and wait.
 */
export function RequireSession({ children }: { children: ReactNode }) {
  const status = useSession((s) => s.status)
  const location = useLocation()

  if (status === 'booting' || status === 'authenticating') return null

  if (status !== 'authenticated') {
    // Where they were going, so signing in finishes the journey rather than
    // dropping them on a dashboard. Validated on the way out as well as on the
    // way in: this value is about to become a URL.
    const intended = safeReturnTo(`${location.pathname}${location.search}`)
    const to = intended
      ? `/signin?${RETURN_PARAM}=${encodeURIComponent(intended)}`
      : '/signin'
    // `replace`, so the page they could not open is not in history behind them.
    return <Navigate to={to} replace />
  }

  return <>{children}</>
}

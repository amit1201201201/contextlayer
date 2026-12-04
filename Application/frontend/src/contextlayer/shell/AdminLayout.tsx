/**
 * The chrome for pages that sit OUTSIDE the rail.
 *
 * Administration is reached from the account menu, not the navigation, the way
 * AgentFabric's Admin Page is. Administering people is not one of the places
 * you work — it is somewhere you step out to, do a thing, and come back from.
 * Rendering it inside the rail put a settings screen on the same footing as
 * the Dashboard and the Catalogue.
 *
 * THE SESSION GUARD IS THE SHELL'S, NOT A SIMPLER ONE. Leaving the rail is a
 * layout decision and must never be an authorisation one, so this repeats the
 * shell's guard exactly — including the part the shell's own comment once
 * promised and did not do: returning null rather than merely *starting* a
 * navigation. A browser navigation is not instant, and rendering children in
 * the meantime flashes the authenticated page with no session behind it, so
 * every panel on it fires a 401.
 */
import { useEffect } from 'react'
import { Outlet, useNavigate } from 'react-router-dom'
import { ArrowLeft } from 'lucide-react'

import { CONSOLE_SIGNIN_URL, useSession } from '../lib/session'
import { PlatformState } from '../pages/states/PlatformStates'
import { currentLocation, signInUrlWithReturn } from '../../shared/return-to'

export function AdminLayout() {
  const navigate = useNavigate()
  const status = useSession((s) => s.status)

  useEffect(() => {
    if (status !== 'anonymous' && status !== 'expired') return
    window.location.replace(signInUrlWithReturn(CONSOLE_SIGNIN_URL, currentLocation()))
  }, [status])

  // A plain hold rather than the rail skeleton: there is no rail to sketch
  // here, and a skeleton of furniture this page does not have would be a lie
  // about what is loading.
  if (status === 'booting') return <div className="min-h-screen bg-page" />
  // SIGNED IN, BUT NOT ENTITLED HERE. Rendered, not redirected.
  //
  // Sending this person to sign-in is the loop: they are already signed in, so
  // they authenticate successfully and come straight back. Only an operator
  // adding them to an organisation changes anything, and the page says so.
  if (status === 'no_access') {
    return (
      // `PlatformState` routes on the error's own status: a 403 renders
      // <AccessDenied />, which already knows how to explain a refusal. No
      // second copy of that page, and no `kind` for the caller to get wrong.
      <PlatformState error={useSession.getState().error ?? undefined} />
    )
  }
  if (status === 'anonymous' || status === 'expired') return null

  return (
    <div className="min-h-screen bg-page text-ink-700">
      {/* A thin bar rather than the full header: the one thing this page owes
          somebody who arrived from a menu is the way back. AgentFabric's admin
          page keeps its brand bar for the same reason — a page with no route
          out is a dead end you close the tab on. */}
      <header className="sticky top-0 z-30 flex h-14 items-center gap-3 border-b border-ink-900/[0.08] bg-paper px-4">
        <button
          type="button"
          onClick={() => navigate(-1)}
          className="flex items-center gap-1.5 rounded-md px-2 py-1.5 text-[13px] text-ink-600 transition-colors hover:bg-ink-900/[0.04]"
        >
          <ArrowLeft size={15} className="text-ink-400" />
          Back
        </button>
        <span className="h-5 w-px bg-ink-900/[0.1]" />
        <span className="text-[13px] font-semibold text-ink-900">Administration</span>
      </header>
      <main className="mx-auto w-full max-w-[1400px] px-4 py-6">
        <Outlet />
      </main>
    </div>
  )
}

import React from 'react'
import ReactDOM from 'react-dom/client'
import { MsalProvider } from '@azure/msal-react'
import { App } from './App'
import { installSessionGuard } from '../shared/session-guard'
import { msalInstance } from './lib/authConfig'

/**
 * One design system, three route trees. `pwc.css` is the same file
 * `src/agentfabric/index.tsx` and `src/contextlayer/main.tsx` import — the
 * component layer, the type scale and the PwC palette live in exactly one
 * place, so the shell cannot drift from the products it hands off to.
 *
 * It pulls in `console.css` (the `--c-*` token set the operator console
 * renders from) itself, so there is one import here rather than two files
 * that could be loaded in the wrong order.
 */
import '../design/pwc.css'


/* Signing out must not leave a signed-in page reachable by Back or Forward.
 * The browser can restore this whole document from its back/forward cache
 * without remounting React, so the route guards never re-run. See the
 * module for why it reads a cookie rather than the session store. */
installSessionGuard()

/**
 * THIS WINDOW IS THE MSAL POPUP COMPLETING SIGN-IN, NOT A VISIT.
 *
 * `AZURE_REDIRECT_URI` is this app's own origin (deliberately -- see
 * authConfig.ts), so when Entra sends the popup back here after
 * authenticating, it is loading THE SAME `index.html` a normal visit would.
 * Left alone, that boots the full shell -- HashRouter, the sign-in page,
 * a SECOND `PublicClientApplication` -- inside the popup. That second
 * instance's own `initialize()` can consume the auth response from the URL
 * before the OPENER window's `loginPopup()` ever polls it, and nothing in
 * the app tells a popup to close itself. The visible symptom was exactly
 * that: sign in, and the popup sits there showing the sign-in/landing page
 * instead of closing.
 *
 * The fix is not to process the response here -- the opener's MSAL
 * instance already does that, by design, from `loginPopup`'s own polling.
 * It is to render NOTHING here, so there is no second instance to race it.
 * Detected by the same signal every MSAL sample uses for this: a same-tab
 * `opener` (only true for a popup MSAL itself opened) plus an OAuth
 * response in the URL (`code`/`error`/`state`/`client_info`, in the query
 * OR the hash, since either response mode is possible).
 */
function isMsalPopupCompletion(): boolean {
  if (typeof window === 'undefined' || !window.opener || window.opener === window) return false
  // `[?&#]`, not `[?&]` -- MSAL's fragment response mode lands as
  // `#code=...&state=...`, the FIRST param directly after `#` with no `&`
  // or `?` before it. A leading-separator-only pattern never matched that
  // shape, so this check silently returned false for the exact response
  // mode MSAL uses by default and the popup booted the full app anyway.
  const authParams = /[?&#](code|error|state|client_info)=/
  return authParams.test(window.location.search) || authParams.test(window.location.hash)
}

if (isMsalPopupCompletion()) {
  document.body.innerHTML =
    '<p style="font-family:system-ui,sans-serif;padding:2rem;color:#666">Signing you in…</p>'
} else {
  /* MSAL v3's PublicClientApplication reads its own token cache from browser
   * storage asynchronously, so `initialize()` must resolve before anything
   * calls `loginPopup` -- and before `MsalProvider` mounts, or a popup opened
   * during that window throws `uninitialized_public_client_application`. The
   * render is held on it rather than started optimistically, since the delay
   * is one microtask on every browser that already has the cache warm. */
  void msalInstance.initialize().then(() => {
    ReactDOM.createRoot(document.getElementById('root')!).render(
      <React.StrictMode>
        <MsalProvider instance={msalInstance}>
          <App />
        </MsalProvider>
      </React.StrictMode>,
    )
  })
}

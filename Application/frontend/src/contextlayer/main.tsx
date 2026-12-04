import React from 'react'
import ReactDOM from 'react-dom/client'
import { App } from './App'
import { installSessionGuard } from '../shared/session-guard'
import { applyTheme, readTheme } from './lib/theme'
/**
 * i18n is initialised for its SIDE EFFECT, before React mounts. It is the same
 * instance AgentFabric uses -- one bundle, one locale preference, so a person
 * who picks a language in one product finds the other already speaking it.
 */
import '../agentfabric/i18n'

/**
 * The design system this product defined, now shared. It moved from
 * `src/contextlayer/index.css` to `src/design/pwc.css` unchanged — the shell
 * and AgentFabric import the same file, which is what makes one PwC look and
 * feel a property of the build rather than a convention three teams remember.
 */
import '../design/pwc.css'
/**
 * The theme tokens. Imported AFTER the design system so its `:root` block wins
 * where the two define the same name -- the point of this file is to replace
 * fixed colours with variables, and losing that race would leave the product
 * light-only with a control that appears to do nothing.
 */
import '../design/theme.css'

/**
 * The Helix surface, scoped. `pwc.css` above is shared with AgentFabric, which
 * is in production for Motherson against their own requirements — repainting
 * it as a side effect of this revamp would be a regression nobody asked for.
 * So the stamp below is what `helix.css` keys every one of its rules to.
 */
import '../design/helix.css'

document.documentElement.dataset.product = 'helix'


/* Signing out must not leave a signed-in page reachable by Back or Forward.
 * The browser can restore this whole document from its back/forward cache
 * without remounting React, so the route guards never re-run. See the
 * module for why it reads a cookie rather than the session store. */
installSessionGuard()

/**
 * BEFORE THE FIRST PAINT, not in an effect. A theme applied after mount shows
 * the light palette for a frame and then swaps, which is the flash every
 * dark-mode implementation gets wrong once.
 */
applyTheme(readTheme())

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
)

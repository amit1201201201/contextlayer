/**
 * Light, dark, or whatever the machine says — persisted per browser.
 *
 * THREE STATES, NOT A BOOLEAN. "System" is a real choice and the default:
 * somebody whose laptop flips at sunset expects the product to follow. It is
 * represented by stamping NOTHING on <html>, so the `prefers-color-scheme`
 * media query in `theme.css` decides. An explicit Light or Dark stamps
 * `data-theme`, which beats the media query in both directions.
 *
 * A boolean would have collapsed "I want light" and "my system is light" into
 * one value, and the first person to change their OS at dusk would find the
 * product had silently disagreed with them.
 *
 * THE KEY IS SHARED WITH AGENTFABRIC on purpose. One person moving between
 * the two products in the same browser should not have to set this twice —
 * it is a property of the reader, not of the product.
 */
export type ThemePreference = 'light' | 'dark' | 'system'

const KEY = 'pwc.theme'

export function readTheme(): ThemePreference {
  try {
    const raw = localStorage.getItem(KEY)
    return raw === 'light' || raw === 'dark' ? raw : 'system'
  } catch {
    // Private windows and blocked site-data throw on ACCESS, not just on
    // write. Falling back to "system" keeps the product rendering rather than
    // failing to boot over a preference.
    return 'system'
  }
}

/**
 * Apply a preference to the document. **Called before React mounts**, so the
 * first paint is already in the right theme — setting this in an effect
 * flashes the light palette on every load for somebody who chose dark.
 */
export function applyTheme(pref: ThemePreference): void {
  const root = document.documentElement
  if (pref === 'system') root.removeAttribute('data-theme')
  else root.setAttribute('data-theme', pref)
}

export function writeTheme(pref: ThemePreference): void {
  try {
    if (pref === 'system') localStorage.removeItem(KEY)
    else localStorage.setItem(KEY, pref)
  } catch {
    // A preference that cannot be stored is still worth applying for this
    // session. Refusing to change the theme because we could not remember it
    // would be the wrong trade.
  }
  applyTheme(pref)
}

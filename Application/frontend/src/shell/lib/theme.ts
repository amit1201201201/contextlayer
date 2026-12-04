import { create } from 'zustand'

/**
 * light | dark | system — the same three the AgentCore root menu offers.
 *
 * `system` is a PREFERENCE, not a third appearance. It resolves to light or
 * dark and writes that class on <html>; nothing downstream ever has to style
 * a "system" state, which is the mistake that makes theming twice the work it
 * needs to be.
 */
export type ThemePreference = 'light' | 'dark' | 'system'
export type ResolvedTheme = 'light' | 'dark'

const STORAGE_KEY = 'helix.theme'

function media(): MediaQueryList | null {
  return typeof window !== 'undefined' && window.matchMedia
    ? window.matchMedia('(prefers-color-scheme: dark)')
    : null
}

function systemTheme(): ResolvedTheme {
  return media()?.matches ? 'dark' : 'light'
}

function readStored(): ThemePreference {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (raw === 'light' || raw === 'dark' || raw === 'system') return raw
  } catch {
    // Private browsing throws on localStorage. A theme is not worth a crash.
  }
  return 'system'
}

/**
 * Apply to the document.
 *
 * `color-scheme` is set as well as the class, and it is not decorative: it is
 * what makes the browser's own chrome -- scrollbars, form controls, the
 * autofill background -- follow the theme. Without it a dark table sits under
 * a white scrollbar.
 */
function apply(resolved: ResolvedTheme): void {
  if (typeof document === 'undefined') return
  const root = document.documentElement
  root.classList.toggle('dark', resolved === 'dark')
  root.style.colorScheme = resolved
}

interface ThemeState {
  preference: ThemePreference
  resolved: ResolvedTheme
  setTheme: (next: ThemePreference) => void
}

const initialPreference = readStored()
const initialResolved =
  initialPreference === 'system' ? systemTheme() : initialPreference

/**
 * Turn the console theme on and off.
 *
 * NOT applied at module load. The class is the CONSOLE's, not the document's:
 * the public landing and sign-in keep their PwC light branding whatever the
 * operator prefers, so ConsoleLayout adds this on mount and drops it on
 * unmount. Applying it globally would drag the front door dark for anyone
 * whose OS is in dark mode.
 */
export function enableConsoleTheme(): void {
  apply(useTheme.getState().resolved)
}

export function disableConsoleTheme(): void {
  if (typeof document === 'undefined') return
  document.documentElement.classList.remove('dark')
  document.documentElement.style.colorScheme = ''
}

export const useTheme = create<ThemeState>((set) => ({
  preference: initialPreference,
  resolved: initialResolved,

  setTheme(next) {
    const resolved = next === 'system' ? systemTheme() : next
    try {
      localStorage.setItem(STORAGE_KEY, next)
    } catch {
      // See readStored.
    }
    apply(resolved)
    set({ preference: next, resolved })
  },
}))

// Follow the OS while the preference is `system`. Registered once at module
// load rather than in a component: a listener attached in an effect stops
// working the moment that component unmounts, and the theme would then be
// stuck on whatever the OS was doing when the console last rendered.
media()?.addEventListener?.('change', () => {
  const { preference, setTheme } = useTheme.getState()
  if (preference === 'system') setTheme('system')
})

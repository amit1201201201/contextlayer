/**
 * The landing page's language switcher — infrastructure only, for now.
 *
 * SCOPED DELIBERATELY SMALL. Full-page translation (Hero, Engines, Trust,
 * Architecture, ValueFlow's SVG diagram — every string on both public Landing
 * copies) is real, separate work with its own risks — the ValueFlow diagram
 * in particular positions labels at fixed pixel coordinates, and longer
 * translated strings can overflow a block sized for English. That work is
 * deliberately NOT done here.
 *
 * What IS here is the real thing for its scope: a working dropdown that
 * opens, lists languages, persists the choice (`localStorage`, survives a
 * reload), and closes on selection or an outside click — plus a translated
 * set of chrome strings (nav labels, Sign In) proving the switch actually
 * does something today rather than sitting there as a promise. Add a locale
 * to `NAV_LABELS` and the rest of the page's content follows the same
 * pattern: extend `LandingContent`-shaped dictionaries, read them through
 * `useLandingLocale()`, no restructuring needed.
 *
 * `agentfabric/i18n` is the platform's other, much larger localisation setup
 * (i18next, dozens of locale files, lazy-loaded). This is intentionally not
 * that — a signed-in product surface and a static marketing page have
 * different translation loads, and pulling in i18next for two nav labels
 * would be infrastructure with nothing to carry.
 */
import { createContext, useContext, useEffect, useState } from 'react'
import type { ReactNode } from 'react'

export type Locale = 'en' | 'hi'

export const LOCALES: { code: Locale; label: string; nativeLabel: string }[] = [
  { code: 'en', label: 'English', nativeLabel: 'English' },
  { code: 'hi', label: 'Hindi', nativeLabel: 'हिन्दी' },
]

export interface NavLabels {
  platform: string
  helix: string
  agents: string
  trust: string
  architecture: string
  signIn: string
  languageSwitcherLabel: string
}

/** The only content actually translated today. Everything else on the page
 *  stays in English regardless of `locale` until it's extended the same way. */
export const NAV_LABELS: Record<Locale, NavLabels> = {
  en: {
    platform: 'Platform',
    helix: 'Context Helix',
    agents: 'Agent Fabric',
    trust: 'Trust',
    architecture: 'Architecture',
    signIn: 'Sign In',
    languageSwitcherLabel: 'Language',
  },
  hi: {
    platform: 'प्लेटफ़ॉर्म',
    helix: 'Context Helix',
    agents: 'Agent Fabric',
    trust: 'विश्वास',
    architecture: 'आर्किटेक्चर',
    signIn: 'साइन इन',
    languageSwitcherLabel: 'भाषा',
  },
}

const STORAGE_KEY = 'landing-locale'

function readStoredLocale(): Locale {
  if (typeof window === 'undefined') return 'en'
  const stored = window.localStorage.getItem(STORAGE_KEY)
  return stored === 'hi' ? 'hi' : 'en'
}

const LandingLocaleContext = createContext<{
  locale: Locale
  setLocale: (l: Locale) => void
} | null>(null)

export function LandingLocaleProvider({ children }: { children: ReactNode }) {
  const [locale, setLocaleState] = useState<Locale>(readStoredLocale)

  useEffect(() => {
    window.localStorage.setItem(STORAGE_KEY, locale)
    document.documentElement.setAttribute('lang', locale)
  }, [locale])

  return (
    <LandingLocaleContext.Provider value={{ locale, setLocale: setLocaleState }}>
      {children}
    </LandingLocaleContext.Provider>
  )
}

/** Throws outside `LandingLocaleProvider` — a missing provider is a wiring
 *  bug, not a state a screen should silently fall back from. */
export function useLandingLocale() {
  const ctx = useContext(LandingLocaleContext)
  if (!ctx) throw new Error('useLandingLocale must be used within LandingLocaleProvider')
  return ctx
}

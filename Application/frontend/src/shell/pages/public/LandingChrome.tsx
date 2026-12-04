import { useEffect, useRef, useState } from 'react'
import type { MouseEvent } from 'react'
import { Link } from 'react-router-dom'
import { ArrowDown, Check, ChevronDown, Globe } from 'lucide-react'
import { ASSETS } from '../../../design/assets'
import { ProductBrand } from '../../../design/ProductBrand'
import { LOCALES, NAV_LABELS, useLandingLocale } from '../../../design/landingLocale'
import { cx } from '../../components/ui'

/**
 * The landing chrome, in the pwc.in idiom.
 *
 * pwc.in is a **light** property, and that is the whole character of it: white
 * paper, near-black serif display type set very large, one warm peach band, and
 * the orange used almost exclusively as *geometry* rather than as colour on
 * text. The previous dark treatment read as a generic enterprise SaaS page with
 * an orange accent; this reads as PwC because the surface itself is the brand.
 *
 * Three rules carried from the live site:
 *
 * · **The masthead is white and quiet.** Logo left, links centred, sign-in
 *   right. No dark bar, no heavy shadow — a hairline and nothing more. The
 *   reference's territory switch and search box are gone: this platform
 *   serves one territory and this page has no content corpus to search, so
 *   both were dead controls rather than chrome. Gone with them is the
 *   utility bar they sat in — its only other content was a "Trust &
 *   Governance" link that duplicates the main nav's "Trust" item exactly.
 * · **Display type is serif and enormous.** 56–76px, near-black, tight leading.
 *   pwc.in never sets a headline in the sans face.
 * · **The orange is geometry, never type.** `#FF5100` draws the swoosh, the
 *   nav underline and the drifting blades — it carries no text anywhere,
 *   because at 3.30:1 it cannot. Every button and link uses `#D04A02`
 *   (4.50:1), which reads as the same orange and is legible.
 */

// ---------------------------------------------------------------------------
/**
 * Same-page anchors inside a `HashRouter`.
 *
 * A plain `href="#platform"` changes `location.hash`, and `HashRouter` reads
 * every hash change as a route request — there is no `/platform` route, so
 * `App.tsx`'s catch-all (`<Route path="*" element={<Navigate to="/" />} />`)
 * fired on every click and bounced the visitor straight back to `/`. The nav,
 * the floating section dock and both engine cards all hit this — none of
 * them ever reached a scroll, they reset the page. This intercepts the click
 * before the hash reaches the router and scrolls to the element directly
 * instead, respecting `scroll-padding-top` (`design/pwc.css`) so the target
 * lands clear of the sticky header.
 */
export function scrollToSection(e: MouseEvent<HTMLAnchorElement>, id: string) {
  e.preventDefault()
  document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

// ---------------------------------------------------------------------------
/**
 * The masthead lockup.
 *
 * ProductBrand owns the protected PwC wordmark, product symbol, clear space,
 * divider and typography so this header cannot drift from either console.
 */
export function BrandLockup() {
  return (
    <Link to="/" className="group flex shrink-0 items-center" aria-label="AgentHelix home">
      <ProductBrand product="agenthelix" size="standard" />
    </Link>
  )
}

// ---------------------------------------------------------------------------
/**
 * The language switcher.
 *
 * Real infrastructure, deliberately small scope — see `design/landingLocale`
 * for the full reasoning. This dropdown itself is the genuine thing: opens,
 * lists languages, shows a check on the active one, closes on selection or a
 * click outside, persists the choice. What it currently switches is limited
 * to this nav's own labels and the Sign In button — the rest of the page's
 * translation is separate work, tracked there.
 */
function LanguageSelector() {
  const { locale, setLocale } = useLandingLocale()
  const [open, setOpen] = useState(false)
  const rootRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    function onPointerDown(e: PointerEvent) {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) setOpen(false)
    }
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === 'Escape') setOpen(false)
    }
    document.addEventListener('pointerdown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('pointerdown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [open])

  const current = LOCALES.find((l) => l.code === locale) ?? LOCALES[0]

  return (
    <div ref={rootRef} className="relative hidden sm:block">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={NAV_LABELS[locale].languageSwitcherLabel}
        className="flex items-center gap-1.5 text-[13px] text-black transition-colors hover:text-brand-600"
      >
        <Globe size={14} />
        {current.nativeLabel}
        <ChevronDown
          size={13}
          className={`text-ink-500 transition-transform duration-200 ${open ? 'rotate-180' : ''}`}
        />
      </button>
      {open && (
        <div
          role="listbox"
          aria-label={NAV_LABELS[locale].languageSwitcherLabel}
          className="absolute right-0 top-[calc(100%+10px)] z-50 min-w-[150px] rounded-lg border border-ink-900/[0.10] bg-white py-1.5 shadow-[0_12px_32px_rgba(0,0,0,0.14)]"
        >
          {LOCALES.map((l) => (
            <button
              key={l.code}
              type="button"
              role="option"
              aria-selected={l.code === locale}
              onClick={() => {
                setLocale(l.code)
                setOpen(false)
              }}
              className={`flex w-full items-center justify-between gap-3 px-4 py-2 text-left text-[13px] transition-colors hover:bg-pwc-mist ${
                l.code === locale ? 'font-semibold text-brand-600' : 'text-ink-800'
              }`}
            >
              {l.nativeLabel}
              {l.code === locale && <Check size={14} className="shrink-0 text-brand-600" />}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}

// ---------------------------------------------------------------------------
export function LandingNav({ links }: { links: { label: string; href: string }[] }) {
  // Enterprise masthead scale — Microsoft/Google set theirs at 13-14px medium
  // inside a ~64px bar. The earlier 17-18px-in-86px was measured off pwc.com's
  // editorial site; on a product's front door it read as zoomed.
  const { locale } = useLandingLocale()
  return (
    <header className="sticky top-0 z-50 border-b border-ink-900/[0.07] bg-white/95 backdrop-blur-xl">
      <div className="flex h-[64px] w-full items-center gap-8 px-6 lg:px-10 xl:px-16 2xl:px-24">
        <BrandLockup />

        <nav className="hidden flex-1 items-center justify-center gap-8 text-[14px] font-medium text-black lg:flex">
          {links.map((n) => (
            <a
              key={n.label}
              href={n.href}
              onClick={(e) => scrollToSection(e, n.href.slice(1))}
              className="group relative py-1 transition-colors hover:text-brand-600"
            >
              {n.label}
              <span
                aria-hidden
                className="absolute -bottom-0.5 left-0 h-[2.5px] w-0 bg-pwc-logo-bright transition-[width] duration-300 ease-swift group-hover:w-full"
                style={{ clipPath: 'polygon(14% 0%, 100% 0%, 86% 100%, 0% 100%)' }}
              />
            </a>
          ))}
        </nav>

        <div className="ml-auto flex items-center gap-5 lg:ml-0">
          {/* NO TERRITORY SWITCH, NO SEARCH. Both were carried over from the
              pwc.in reference verbatim — a country picker and a site search —
              and neither has anything real behind it here: this platform
              serves one territory, and a static marketing page has no content
              corpus to search. A dropdown with one permanent option and a
              search box that searches nothing are not chrome, they are dead
              controls that look interactive and are not — worse than not
              having them. Removed rather than faked. A REAL language
              selector took the same slot — see `LanguageSelector` above. */}
          <LanguageSelector />
          {/* SIGN IN up here, LAUNCH STUDIO in the hero. Both went to the same
              route and both said "Launch Studio", so the page offered its
              primary action twice on one screen and the header competed with
              the thing it sits above. The header is where a returning user
              looks for a way back in; the hero is where a new one is asked to
              start. Same destination, two different questions. */}
          <Link
            to="/signin"
            className="rounded-lg bg-pwc-logo-bright px-5 py-2.5 text-[13px] font-semibold text-white shadow-card-light transition-all duration-200 ease-swift hover:bg-brand-500 hover:shadow-glow"
          >
            {NAV_LABELS[locale].signIn}
          </Link>
        </div>
      </div>
    </header>
  )
}

// ---------------------------------------------------------------------------
/** pwc.in's scroll cue: the word, then a thin orange arrow that nudges. */
export function ScrollCue({ href }: { href: string }) {
  return (
    <a
      href={href}
      onClick={(e) => scrollToSection(e, href.slice(1))}
      className="group inline-flex flex-col gap-2 text-[13px] text-ink-500"
    >
      Scroll
      <ArrowDown
        size={18}
        className="animate-nudge text-pwc-logo-bright transition-transform duration-300 group-hover:translate-y-1"
      />
    </a>
  )
}

// ---------------------------------------------------------------------------
/**
 * The helix backdrop — the "filling down screen" band, on a light surface.
 *
 * On light, the artwork cannot simply be dropped to low opacity: it greys out
 * and reads as a smudge. So it is tinted to the brand orange with a CSS filter
 * and kept faint, which keeps it reading as brand geometry rather than as a
 * washed-out photograph.
 *
 * It drifts on an 18-second cycle — a transform animation, not a scroll
 * listener, so it costs nothing on the main thread and cannot jank.
 * `prefers-reduced-motion` neutralises it along with everything else.
 */
export function HelixBackdrop({
  className,
  opacity = 0.2,
}: {
  className?: string
  opacity?: number
}) {
  return (
    <div
      aria-hidden
      className={cx('pointer-events-none absolute inset-0 overflow-hidden', className)}
    >
      <img
        src={ASSETS.helixArt.src}
        alt=""
        className="absolute left-1/2 top-1/2 w-[min(1400px,145%)] max-w-none -translate-x-1/2 -translate-y-1/2 animate-float-slow object-contain"
        style={{
          opacity,
          // Sepia first gives the tint something warm to rotate. Without it a
          // near-greyscale source stays grey whatever the hue-rotate does.
          filter: 'sepia(1) saturate(3.2) hue-rotate(-14deg)',
        }}
      />
    </div>
  )
}

// ---------------------------------------------------------------------------
/**
 * The parallelogram field — a slow-drifting backdrop of blades.
 *
 * Very faint on light surfaces. At 26–35 seconds per cycle it reads as depth
 * rather than as motion, which is the only way a moving background is
 * acceptable behind copy somebody is trying to read.
 */
export function ParallelogramField({ className }: { className?: string }) {
  const blades = [
    { top: '10%', left: '3%', w: 240, o: 0.1, d: '0s', dur: '26s' },
    { top: '58%', left: '16%', w: 170, o: 0.07, d: '-6s', dur: '32s' },
    { top: '26%', left: '66%', w: 300, o: 0.08, d: '-12s', dur: '28s' },
    { top: '74%', left: '78%', w: 200, o: 0.06, d: '-3s', dur: '35s' },
  ]
  return (
    <div
      aria-hidden
      className={cx('pointer-events-none absolute inset-0 overflow-hidden', className)}
    >
      {blades.map((b, i) => (
        <span
          key={i}
          className="absolute block animate-drift bg-pwc-logo-bright"
          style={{
            top: b.top,
            left: b.left,
            width: b.w,
            height: 9,
            opacity: b.o,
            animationDelay: b.d,
            animationDuration: b.dur,
            clipPath: 'polygon(20% 0%, 100% 0%, 80% 100%, 0% 100%)',
          }}
        />
      ))}
    </div>
  )
}

// ---------------------------------------------------------------------------
/** A thin animated rule that reads as the swoosh crossing the page. */
export function SwooshRule({ className }: { className?: string }) {
  return (
    <div aria-hidden className={cx('relative h-[3px] w-full overflow-hidden', className)}>
      <div
        className="absolute inset-y-0 left-0 w-1/3 animate-sweep bg-gradient-to-r from-transparent via-pwc-logo-bright to-transparent"
        style={{ clipPath: 'polygon(12% 0%, 100% 0%, 88% 100%, 0% 100%)' }}
      />
    </div>
  )
}

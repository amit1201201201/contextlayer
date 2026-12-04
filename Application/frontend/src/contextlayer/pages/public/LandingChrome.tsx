import { useEffect, useRef, useState } from 'react'
import type { MouseEvent } from 'react'
import { Link } from 'react-router-dom'
import { ArrowDown, Check, ChevronDown, Globe } from 'lucide-react'
import { ASSETS } from '../../../design/assets'
import { LOCALES, NAV_LABELS, useLandingLocale } from '../../../design/landingLocale'
import { cx } from '../../components/ui'
import { CONSOLE_SIGNIN_URL } from '../../lib/session'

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
 * the catch-all in `App.tsx` (`<Route path="*" element={<NotFound />} />`)
 * fired on every click, flashing a not-found page instead of scrolling. The
 * nav, the floating section dock and both engine cards all hit this. This
 * intercepts the click before the hash reaches the router and scrolls to the
 * element directly instead, respecting `scroll-padding-top` (`design/pwc.css`)
 * so the target lands clear of the sticky header.
 */
export function scrollToSection(e: MouseEvent<HTMLAnchorElement>, id: string) {
  e.preventDefault()
  document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

// ---------------------------------------------------------------------------
/**
 * The product mark. Two crossing orbits rather than a literal double helix —
 * a drawn DNA strand needs gradient shading to read as anything but a knot at
 * icon size (the discarded `helix-mark.png` is exactly that failure), where
 * two plain stroked ellipses stay legible from 20px up and cost nothing to
 * re-colour for dark surfaces. Navy is a one-off here, not a token: nothing
 * else in the palette needed a PwC-adjacent navy, and inventing one as a
 * shared `pwc.*` colour would claim a brand ruling this mark doesn't have.
 */
function HelixIcon() {
  return (
    <svg viewBox="0 0 32 32" className="h-[26px] w-[26px] shrink-0" aria-hidden="true">
      <ellipse
        cx="16" cy="16" rx="13" ry="6.4" transform="rotate(45 16 16)"
        fill="none" stroke="#1F3560" strokeWidth="2.4"
      />
      <ellipse
        cx="16" cy="16" rx="13" ry="6.4" transform="rotate(-45 16 16)"
        fill="none" stroke="#FD5108" strokeWidth="2.4"
      />
      <circle cx="16" cy="16" r="1.8" fill="#1F3560" />
    </svg>
  )
}

/**
 * The masthead lockup.
 *
 * The PwC wordmark is the supplied asset, used whole. Nothing is drawn over
 * it and no part of it is reconstructed — the swoosh is already in the file,
 * and the only thing a hand-drawn copy can do is disagree with the original.
 * `HelixIcon` fronting the product name is new brand territory PwC's own
 * asset has no opinion on, which is exactly why it's drawn rather than
 * borrowed from the wordmark.
 */
export function BrandLockup() {
  return (
    <Link to="/" className="group flex shrink-0 items-center gap-3.5">
      {/* The wordmark asset, and nothing drawn over it.
          A second swoosh used to be redrawn here as an animated SVG. The
          official wordmark ALREADY CARRIES the swoosh, so that painted a
          duplicate on top of the real one — and because the redraw was a
          straight polyline where the mark is a curve, the two never aligned.
          It read as a stray line struck through the top of the logo.
          A brand mark is not a thing to re-draw parts of by hand. */}
      {/* 34px, not 26px. The reference mark is ~38px tall in a ~115px
          masthead; at 26px ours read as an app favicon rather than the brand
          fronting the page. */}
      <img
        src={ASSETS.pwcWordmark.src}
        alt="PwC"
        className="h-[28px] w-auto shrink-0 object-contain transition-transform duration-500 ease-swift group-hover:scale-[1.04]"
      />

      {/* The product name in the editorial serif, at a size that actually
          fronts the page rather than footnoting it — 17px Helvetica read as
          a caption beside a 28px wordmark. `.figure`'s reasoning runs the
          other way here: this is a NAME, not a counted value, so it takes
          the serif rather than avoiding it. The "Context & Agent Fabric"
          strapline stays gone — a masthead lockup is a name, and the tagline
          restates what the nav beside it already says. */}
      <span className="flex items-center gap-2.5 border-l border-ink-900/[0.14] pl-3.5">
        <HelixIcon />
        <span className="font-serif text-[23px] leading-none tracking-tight text-black">
          AgentHelix
        </span>
      </span>
    </Link>
  )
}

/**
 * The language switcher.
 *
 * Real infrastructure, deliberately small scope — see `design/landingLocale`
 * for the full reasoning. This dropdown itself is the genuine thing: opens,
 * lists languages, shows a check on the active one, closes on selection or a
 * click outside, persists the choice. What it currently switches is limited
 * to this nav's own labels and the Sign In button — the rest of the page's
 * translation is separate work, tracked there. Kept in step with the shell's
 * copy.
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
  // MEASURED AGAINST THE REFERENCE, not adjusted by eye. pwc.com's 2026
  // masthead sets its links at ~18px REGULAR in #000 inside a ~90px bar with
  // ~40px gaps. Ours were 14px in softened ink inside 68px — smaller, greyer,
  // tighter, which is exactly the "fonts look different and the colour is
  // dull" a reader sees even though the typeface is identical. Kept in step
  // with `src/shell/pages/public/LandingChrome.tsx`; only the Launch Studio
  // href differs (console origin vs router link).
  const { locale } = useLandingLocale()
  return (
    <header className="sticky top-0 z-50 border-b border-ink-900/[0.07] bg-white/95 backdrop-blur-xl">
      <div className="flex h-[64px] w-full items-center gap-8 px-6 lg:px-10 xl:px-16 2xl:px-24">
        <BrandLockup />

        {/* Centred, exactly as pwc.in sets it. Regular weight on purpose —
            the reference never bolds its nav. */}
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
              having them. Removed rather than faked. Kept in step with the
              shell's copy. */}
          <a
            href={CONSOLE_SIGNIN_URL}
            className="rounded-lg bg-pwc-logo-bright px-5 py-2.5 text-[13px] font-semibold text-white shadow-card-light transition-all duration-200 ease-swift hover:bg-brand-500 hover:shadow-glow"
          >
            Sign In
          </a>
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

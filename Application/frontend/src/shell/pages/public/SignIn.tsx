import { useEffect, useState, type FormEvent } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { AlertCircle, ArrowRight, Check, Loader2, Lock, Mail } from 'lucide-react'
import { useMsal } from '@azure/msal-react'
import { ASSETS } from '../../../design/assets'
import { Button } from '../../components/Button'
import { RevealPasswordButton, useRevealPassword } from '../../components/RevealPasswordButton'
import { ProductBrand } from '../../../design/ProductBrand'
import { cx } from '../../components/ui'
import { useReveal } from '../../lib/reveal'
import { useSession } from '../../lib/session'
import { azureSsoConfigured, loginRequest } from '../../lib/authConfig'
import { HelixError } from '../../lib/http'
import { RETURN_PARAM, safeReturnTo } from '../../../shared/return-to'

/**
 * Sign-in.
 *
 * Two panels: the brand half carries the product claim, the form half carries
 * the work. The split exists because a full-bleed marketing background behind a
 * login form makes the form harder to read for no gain.
 *
 * The identity chooser below the form appears **only when the platform reports
 * dev mode** from `GET /auth/config`. It is not a demo affordance — it is the
 * access model made operable: switching identity redraws the entire navigation,
 * because what a persona cannot do is absent from their sidebar rather than
 * greyed.
 */
/**
 * Where Agent Fabric lives, if this deployment has one.
 *
 * AgentHelix is two products behind one door, but they are separately
 * deployable and Agent Fabric is not part of this bundle — it has no route
 * here. So its destination is deployment configuration, and when it is absent
 * the card says so plainly rather than offering a click that goes nowhere. A
 * disabled card with a reason is honest; a dead link is not.
 */
/**
 * BOTH PRODUCTS ARE NOW PATHS ON THIS ORIGIN, NOT PORTS.
 *
 * The shell, AgentFabric and ContextLayer are three route trees in ONE
 * frontend service, so the hand-off is `/agent/` and `/helix/` rather than a
 * jump to :3000 or :3200. That deletes the entire class of bug the previous
 * version of this comment existed to explain: the session cookie is host-only
 * (`COOKIE_DOMAIN` unset) and cookie hosts are matched as STRINGS, so signing
 * in at `127.0.0.1` and redirecting to a hardcoded `localhost` left the cookie
 * invisible and the sign-in looked as though it had silently failed. One
 * origin means there is no host to get wrong.
 *
 * A relative path also survives every deployment shape unchanged — laptop,
 * `docker compose`, and `https://coreplatform.pwc.com` behind the Front Door
 * all serve these two paths from the same nginx.
 *
 * The env vars still win where they are set, for a deployment that genuinely
 * splits the products across origins. A null value renders the card disabled
 * with a reason, which stays the honest answer for a product this deployment
 * does not have.
 */
const AGENT_BUILDER_URL =
  (import.meta.env.VITE_AGENT_BUILDER_URL as string | undefined) || '/agent/'

// `#/dashboard`, NOT `/helix/`. ContextLayer is a HashRouter whose `/` route is
// the public marketing Landing page, so handing off to the bare path dropped a
// person who had just signed in onto a "Sign in" call to action. AgentFabric
// has no equivalent because its router is a BrowserRouter mounted at the
// basename, so `/agent/` already IS its dashboard.
const CONTEXT_HELIX_URL =
  (import.meta.env.VITE_CONTEXT_HELIX_URL as string | undefined) || '/helix/#/dashboard'

/**
 * Both destinations, in one place, so sign-in and sign-up cannot drift apart
 * about where a product lives.
 */
export const PRODUCT_TARGETS: Record<'agents' | 'helix', string | null> = {
  agents: AGENT_BUILDER_URL,
  helix: CONTEXT_HELIX_URL,
}

type ProductKey = 'helix' | 'agents'

/**
 * Which product a remembered destination belongs to, or `null` for one that
 * belongs to neither -- `/console/...`, which is the platform itself.
 *
 * Matched on the entry-point prefix rather than the full URL because that is
 * what actually separates the two applications: everything under `/agent/` is
 * Agent Fabric and everything under `/helix/` is Context Helix, whatever the
 * route after it happens to be.
 */
function productOf(path: string | null): ProductKey | null {
  if (!path) return null
  if (path === '/agent' || path.startsWith('/agent/')) return 'agents'
  if (path === '/helix' || path.startsWith('/helix/')) return 'helix'
  return null
}

/**
 * What to tell someone whose sign-in did not work.
 *
 * Three cases worth separating, because they need three different actions and
 * a single "Sign-in failed" tells the user which of them applies: none.
 */
function messageFor(err: HelixError): string {
  // Deliberately not echoing the backend's wording. A credential prompt should
  // say one thing whether the username or the password was wrong -- naming
  // which one is a user-enumeration oracle.
  // A deactivated or removed account is said plainly: the platform answers this only after the password was right,
  // so it tells somebody guessing nothing.
  if (err.reasonCode === 'account_disabled') return err.message
  if (err.status === 401) return 'That username or password is not right.'

  if (err.status === 429) {
    // /api/login is limited to 10/minute. slowapi is constructed without
    // headers_enabled, so there is no Retry-After and no retry_after_seconds --
    // the countdown branch is here for the day that changes. Inventing a
    // number would be worse than not stating one.
    return err.retryAfterSeconds != null
      ? `Too many sign-in attempts. Try again in ${err.retryAfterSeconds}s.`
      : 'Too many sign-in attempts. Wait a minute and try again.'
  }

  // status 0 is "never reached the server" -- almost always AgentCore not
  // running, or the dev proxy pointing somewhere else. The remediation on the
  // error says which, so show it.
  if (err.status === 0) return [err.message, err.remediation].filter(Boolean).join(' ')

  return err.remediation ? `${err.message} ${err.remediation}` : (err.message || 'Sign-in failed.')
}

export function SignIn() {
  // Without this the `.reveal` blocks on this page stay at opacity 0 forever:
  // the class only becomes visible when the IntersectionObserver adds
  // `.in-view`, and the observer lives in this hook. Landing calls it; this
  // page did not, which made the section opener invisible.
  useReveal()
  const signIn = useSession((s) => s.signIn)
  const ssoAzure = useSession((s) => s.ssoAzure)
  const status = useSession((s) => s.status)
  const role = useSession((s) => s.role)
  const navigate = useNavigate()
  const [params] = useSearchParams()
  const { instance: msalInstance } = useMsal()

  // WHERE THEY WERE GOING BEFORE THEY WERE SENT HERE.
  //
  // `RequireSession` and Agent Fabric's guard both attach it, so a deep link
  // survives the round trip instead of dumping the person on a dashboard.
  //
  // Validated the moment it is read, not at the moment it is used. This value
  // came from the URL bar: unchecked, `?next=https://evil.example` turns a
  // genuine sign-in on the genuine domain into a handoff to a page the
  // attacker controls. `safeReturnTo` reduces it to a same-origin path or to
  // null, and null means "use the normal destination" -- never "go anyway".
  const returnTo = safeReturnTo(params.get(RETURN_PARAM))

  // AN AUTHENTICATED VISITOR IS NEVER SHOWN THIS FORM.
  //
  // `replace` on the way out removes this page from history, but that alone
  // does not hold: the browser can restore it from the back/forward cache, and
  // history from BEFORE the sign-in still points here. Either way a signed-in
  // user sees a password prompt and reasonably concludes they were logged out.
  //
  // So the check lives on the route rather than in the navigation. It runs on
  // mount and whenever the session changes, which covers Back, bfcache restore,
  // a bookmark, and a second tab that signed in meanwhile.
  useEffect(() => {
    if (status !== 'authenticated') return
    if (returnTo) {
      // A path on this origin, but not necessarily a route of THIS router --
      // `/helix/...` and `/agent/...` are separate entry points, so leave via
      // the document rather than the router.
      if (returnTo.startsWith('/console')) navigate(returnTo, { replace: true })
      else window.location.replace(returnTo)
      return
    }
    navigate(role === 'root' ? '/console' : '/', { replace: true })
  }, [status, role, returnTo, navigate])

  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [capsLockOn, setCapsLockOn] = useState(false)
  const pw = useRevealPassword()
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  // WHICH CARD STARTS SELECTED.
  //
  // Where they were thrown out of, when that is known. Signing out of Context
  // Helix and being shown a form with "Agent Fabric" pre-selected is the card
  // disagreeing with the destination -- and since the destination used to win
  // regardless, the person watched themselves land somewhere the form had not
  // offered. Agent Fabric stays the default for a cold visit.
  const returnProduct = productOf(returnTo)
  const [product, setProduct] = useState<ProductKey>(returnProduct ?? 'agents')

  /**
   * One sign-in, two destinations.
   *
   * The session is identical either way -- same credential, same role, same
   * permissions. Only where the browser lands differs, which is what makes
   * this a chooser and not two products with two logins.
   *
   * A full page navigation, not a router push: the destination is a different
   * application on a different port. Nothing is passed with it, because
   * nothing needs to be -- the cookie AgentCore set during login is already
   * visible there.
   */
  function enter() {
    const target = product === 'agents' ? AGENT_BUILDER_URL : CONTEXT_HELIX_URL
    // `replace`, not `assign`: BACK MUST NOT RETURN TO THE SIGN-IN FORM.
    //
    // `assign` pushes a history entry, so the signed-in user could press Back
    // and land on a login page they had just completed -- which reads as
    // "I have been signed out" and invites them to enter a password that is
    // no longer needed. `replace` drops this page from history instead.
    if (target) window.location.replace(target)
    // No else: a card with no destination is rendered disabled, so this is
    // unreachable. If that ever changes, doing nothing beats a dead redirect.
  }

  // The platform operator is not going INTO a product -- they administer
  // the platform that contains both. The "Open in" choice is meaningless
  // for them, so the console wins over whichever card is selected.
  //
  // A REMEMBERED DESTINATION IS HONOURED ONLY WHERE THE PERSON IS GOING.
  //
  // It used to win outright, and that made the chooser a decoration on the
  // one path people actually reach this form by. Sign out of Agent Fabric
  // and the guard sends you here with `?next=/agent/agents`; pick Context
  // Helix, sign in, and `returnTo` was truthy so you landed back in Agent
  // Builder -- the card you had just clicked ignored. It looked like a
  // stale session because the destination was correct for the PREVIOUS
  // one. Reaching the form from the landing page worked, because there is
  // no `next` there and the chooser was consulted.
  //
  // Choosing a card is a later and more specific instruction than the URL
  // that brought you here, so it wins. A remembered page inside the chosen
  // product still applies -- switching cards discards the other product's
  // deep link, not your own.
  //
  // Shared by the password form and Azure SSO below -- signing in is one
  // event with two ways to trigger it, and the destination logic must not
  // fork along with the credential.
  function goAfterSignIn(isRoot: boolean) {
    const returnMatchesProduct = returnProduct === null || returnProduct === product
    if (returnTo && returnMatchesProduct) {
      if (returnTo.startsWith('/console')) navigate(returnTo, { replace: true })
      else window.location.replace(returnTo)
    } else if (isRoot) navigate('/console', { replace: true })
    else enter()
  }

  async function submit(e: FormEvent) {
    e.preventDefault()
    setError(null)
    setBusy(true)
    try {
      const res = await signIn(username, password)
      goAfterSignIn(res.is_root)
    } catch (err) {
      setError(messageFor(err as HelixError))
    } finally {
      setBusy(false)
    }
  }

  const [ssoBusy, setSsoBusy] = useState(false)

  /**
   * MSAL runs entirely in the browser: a popup collects the credential and
   * hands back an id_token Entra signed, which `ssoAzure` then posts to
   * `POST /auth/sso/azure` for the control plane to verify and turn into a
   * session. No redirect flow here -- the popup keeps the person on this
   * page throughout, matching the password form beside it.
   */
  async function signInWithAzure() {
    setError(null)
    setSsoBusy(true)
    try {
      let response
      try {
        response = await msalInstance.loginPopup(loginRequest)
      } catch (popupErr) {
        const code = (popupErr as { errorCode?: string })?.errorCode
        if (code === 'popup_window_error' || code === 'empty_window_error') {
          await msalInstance.loginRedirect(loginRequest)
          return // navigating away; nothing left to do in this tab
        }
        throw popupErr
      }
      const res = await ssoAzure(response.idToken)
      goAfterSignIn(res.is_root)
    } catch (err) {
      // A HelixError came from `POST /auth/sso/azure` -- the control plane
      // rejected the token, or SSO is not configured server-side -- and
      // `messageFor` already knows how to word those. Anything else is MSAL
      // itself: the popup, not the backend.
      setError(err instanceof HelixError ? messageFor(err) : 'Microsoft sign-in failed. Please try again.')
    } finally {
      setSsoBusy(false)
    }
  }

  return (
    <div className="auth-ui flex min-h-[100dvh] bg-white lg:h-[100dvh] lg:overflow-hidden">
      <BrandPanel />

      <main className="auth-form-panel flex min-h-[100dvh] flex-1 overflow-y-auto px-6 py-6 lg:h-[100dvh] lg:min-h-0 lg:px-10">
        <div className="auth-card m-auto w-full max-w-[540px]">
          <Link to="/" className="mb-7 flex items-center lg:hidden">
            <ProductBrand product="agenthelix" size="compact" />
          </Link>

          {/* The PwC section opener: keyline, then eyebrow, then the Charter
              headline. Rule 5 of the redesign contract (docs/REDESIGN-PLAN.md).
              The rule and the heading share one `.reveal`, so the keyline draws
              itself as the headline arrives rather than as a second event. */}
          <div className="reveal">
            <span className="brand-rule mb-3" />
            <h1 className="font-serif text-[40px] leading-[1.08] tracking-[-0.02em] text-black">Sign in</h1>
          </div>
          <p className="mt-2.5 max-w-[54ch] text-[14px] leading-relaxed text-ink-500">
            Sign in to access governed context and agent workflows for your organization.
          </p>

          <ProductChooser value={product} onChange={setProduct} />

          {/* Both options, always visible — not a toggle. Azure SSO renders
              only when the deployment has it configured (`authConfig.ts`
              reads three env vars at build time); a deployment without them
              falls straight through to the password form, unchanged. */}
          {azureSsoConfigured && (
            <div className="mt-5">
              <Button
                variant="outline"
                onClick={signInWithAzure}
                disabled={ssoBusy || busy || status === 'authenticating'}
                className="min-h-12 rounded-lg"
              >
                {ssoBusy ? (
                  <Loader2 size={15} className="animate-spin" />
                ) : (
                  <svg width="16" height="16" viewBox="0 0 23 23" aria-hidden="true" className="shrink-0">
                    <path fill="#f25022" d="M1 1h10v10H1z" />
                    <path fill="#7fba00" d="M12 1h10v10H12z" />
                    <path fill="#00a4ef" d="M1 12h10v10H1z" />
                    <path fill="#ffb900" d="M12 12h10v10H12z" />
                  </svg>
                )}
                {ssoBusy ? 'Signing in…' : 'Sign in with Microsoft'}
              </Button>

              <div className="mt-4 flex items-center gap-3 text-ink-400">
                <div className="h-px flex-1 bg-ink-900/12" />
                <span className="text-[11px] font-medium">Or sign in with your work account</span>
                <div className="h-px flex-1 bg-ink-900/12" />
              </div>
            </div>
          )}

          {/* UNDERLINE FIELDS, NOT BOXES. pwc.com's own forms draw a field as a
              baseline rule that thickens and turns orange on focus — a box
              with a 1px grey border is the generic-SaaS version of the same
              control. Behaviour identical; only the drawing changed. */}
          <form onSubmit={submit} className={cx(azureSsoConfigured ? 'mt-4' : 'mt-6', 'space-y-4')}>
            <label className="block" htmlFor="signin-username">
              <span className="text-[11px] font-semibold uppercase tracking-[0.12em] text-ink-500">
                Work email or username
              </span>
              <div className="mt-1 flex items-center gap-3 border-b-2 border-ink-900/20 pb-2.5 pt-1.5 transition-colors focus-within:border-pwc-logo-bright">
                <Mail size={16} className="shrink-0 text-ink-400" />
                <input
                  id="signin-username"
                  type="text"
                  inputMode="email"
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  placeholder="you@company.com or username"
                  autoComplete="username"
                  required
                  aria-invalid={Boolean(error)}
                  aria-describedby={error ? 'signin-error' : undefined}
                  className="min-w-0 flex-1 bg-transparent text-[14px] text-black placeholder:text-ink-300 focus:outline-none"
                />
              </div>
            </label>

            <label className="block" htmlFor="signin-password">
              <span className="flex items-center justify-between gap-4">
                <span className="text-[11px] font-semibold uppercase tracking-[0.12em] text-ink-500">
                  Password
                </span>
                <a
                  href="/agent/forgot-password"
                  className="text-[12px] font-semibold text-pwc-logo-bright hover:underline"
                >
                  Forgot password?
                </a>
              </span>
              <div className="mt-1 flex items-center gap-3 border-b-2 border-ink-900/20 pb-2.5 pt-1.5 transition-colors focus-within:border-pwc-logo-bright">
                <Lock size={16} className="shrink-0 text-ink-400" />
                <input
                  id="signin-password"
                  type={pw.inputType}
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  // Re-mask when focus leaves the field, unless it left BECAUSE
                  // the eye was clicked -- otherwise the toggle would undo
                  // itself on the very click that turned it on.
                  onBlur={(e) => {
                    if (!e.relatedTarget?.closest('[aria-pressed]')) pw.hide()
                    setCapsLockOn(false)
                  }}
                  onKeyDown={(e) => setCapsLockOn(e.getModifierState('CapsLock'))}
                  onKeyUp={(e) => setCapsLockOn(e.getModifierState('CapsLock'))}
                  placeholder="••••••••"
                  autoComplete="current-password"
                  required
                  aria-invalid={Boolean(error)}
                  aria-describedby={cx(capsLockOn && 'signin-caps-lock', error && 'signin-error') || undefined}
                  className="min-w-0 flex-1 bg-transparent text-[14px] text-black placeholder:text-ink-300 focus:outline-none"
                />
                <RevealPasswordButton revealed={pw.revealed} onToggle={pw.toggle} />
              </div>
              {capsLockOn && (
                <span id="signin-caps-lock" className="mt-1.5 block text-[11px] text-ink-500">
                  Caps Lock is on.
                </span>
              )}
            </label>

            {error && (
              <div
                id="signin-error"
                role="alert"
                aria-live="assertive"
                className="flex items-start gap-2.5 border-l-2 border-danger bg-danger/[0.06] px-3.5 py-3"
              >
                <AlertCircle size={15} className="mt-px shrink-0 text-danger" />
                <p className="text-[12.5px] leading-relaxed text-ink-700">{error}</p>
              </div>
            )}

            <Button type="submit" disabled={busy || status === 'authenticating'} className="group">
              {busy ? <Loader2 size={15} className="animate-spin" /> : null}
              {busy
                ? 'Signing in…'
                : `Sign in to ${product === 'agents' ? 'Agent Fabric' : 'Context Helix'}`}
              {!busy && <ArrowRight size={15} className="transition-transform group-hover:translate-x-0.5" />}
            </Button>

          </form>

          <p className="mt-4 text-[12.5px] text-ink-500">
            No account yet?{' '}
            <Link to="/signup" className="font-semibold text-pwc-logo-bright hover:underline">
              Create one
            </Link>
          </p>

          <p className="mt-4 text-[11px] leading-relaxed text-ink-400">
            © 2026 PwC. Strictly Private &amp; Confidential. Access to this platform is logged.
          </p>
        </div>
      </main>
    </div>
  )
}

// ---------------------------------------------------------------------------
/**
 * Which product to open after signing in.
 *
 * This is a destination, **not an authorisation**. The credential, the role
 * binding and the scope are identical whichever card is chosen — AgentHelix has
 * one RBAC across both engines, and picking a card cannot grant anything. The
 * copy says so, because a chooser at a login screen otherwise reads as "pick
 * your access level", which would be exactly wrong.
 *
 * Radios, not buttons: this is a single choice among a fixed set, and arrow
 * keys should move between them.
 */
function ProductChooser({
  value,
  onChange,
}: {
  value: ProductKey
  onChange: (v: ProductKey) => void
}) {
  const OPTIONS = [
    {
      key: 'helix' as const,
      name: 'Context Helix',
      blurb: 'Build governed context graphs, connections and data products.',
      available: CONTEXT_HELIX_URL !== null,
    },
    {
      key: 'agents' as const,
      name: 'Agent Fabric',
      blurb: 'Build, deploy and govern AI agents and workflows.',
      available: AGENT_BUILDER_URL !== null,
    },
  ]

  return (
    <fieldset className="mt-5">
      <legend className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-500">
        Start in
      </legend>
      <div className="mt-2 grid grid-cols-2 gap-2.5">
        {OPTIONS.map((o) => {
          const selected = value === o.key
          return (
            // The selected card speaks the platform's tab language — a solid
            // orange bar on the bottom edge, the same mark the domain tabs
            // and the dock carry — instead of the tinted box with an inset
            // ring, which read as a validation state rather than a choice.
            <label
              key={o.key}
              className={cx(
                'auth-product-option relative flex min-h-[100px] cursor-pointer flex-col rounded-lg border p-3.5 transition-all duration-200',
                !o.available && 'cursor-not-allowed opacity-55',
                selected
                  ? 'border-pwc-logo-bright bg-[#fdf3ee] ring-1 ring-pwc-logo-bright'
                  : 'border-ink-900/12 bg-white hover:border-ink-900/30',
              )}
            >
              <input
                type="radio"
                name="product"
                value={o.key}
                checked={selected}
                disabled={!o.available}
                onChange={() => onChange(o.key)}
                className="sr-only"
              />
              <span className="flex items-center gap-1.5">
                <span className="text-[13.5px] font-semibold text-black">{o.name}</span>
                {selected && <Check size={13} className="shrink-0 text-brand-600" />}
              </span>
              <span className="mt-1 text-[11px] leading-snug text-ink-500">{o.blurb}</span>
              {!o.available && (
                <span className="mt-1.5 text-[10.5px] font-medium leading-snug text-ink-400">
                  Not provisioned in this deployment
                </span>
              )}
            </label>
          )
        })}
      </div>
      <p className="mt-2 text-[11.5px] leading-relaxed text-ink-500">
        Your access and permissions remain unchanged. This selection only sets your starting product.
      </p>
    </fieldset>
  )
}

// ---------------------------------------------------------------------------
/**
 * The representation half — the *Value in motion* frame, matching the landing
 * hero it hands off to.
 *
 * This panel has now been three things. Near-black with an inverted wordmark
 * (read as a generic developer tool); then peach with the helix form (safe,
 * but a different genre from the landing page beside it). It is now the same
 * cinematic treatment as the hero: the campaign photograph full-bleed, white
 * Charter set on it, and the white PwC mark — which is the version of the
 * logo the brand supplies FOR photography, so this is the sanctioned use
 * rather than the inversion the old black panel was guilty of.
 *
 * One frame across landing and auth on purpose: the person who clicked
 * "Sign in" on the hero should feel the same page continue, not a scene
 * change.
 */
export function BrandPanel() {
  return (
    <aside className="relative hidden h-[100dvh] w-[40%] shrink-0 overflow-hidden bg-[#151210] lg:block">
      {/* The orange corridor — the one PORTRAIT frame in the brand pool, so it
          fills this tall panel natively instead of upscaling a landscape shot.
          It also stops the auth page repeating the landing hero's image, which
          made the two pages read as one screenshot reused. */}
      <img
        src={ASSETS.photo2.src}
        alt=""
        aria-hidden
        className="absolute inset-0 h-full w-full object-cover object-[45%_center]"
      />
      {/* Heavier scrim than the auditorium needed: this photograph is bright —
          white ceiling, lit doors — and white Charter on a bright field is no
          text at all. Top weighted for the mark, bottom for the stats. */}
      <div
        aria-hidden
        className="absolute inset-0 bg-gradient-to-b from-black/75 via-black/45 to-black/85"
      />

      <div className="relative z-10 flex h-full flex-col justify-between p-10">
        <Link to="/" className="inline-flex w-fit items-center" aria-label="AgentHelix home">
          <ProductBrand product="agenthelix" size="standard" tone="inverse" />
        </Link>

        <div className="reveal max-w-sm">
          <span className="brand-rule mb-6" />
          {/* NOT italic. The campaign hero can afford a display flourish;
              a sign-in screen is where a security reviewer is reading, and
              italic display type is the one thing that reads as "brochure"
              rather than "platform" at this size. Same weight, same accent
              colour, upright. */}
          <h2 className="font-serif text-[30px] leading-[1.12] text-white sm:text-[34px]">
            <span className="display-reveal">
              <span>One platform.</span>
            </span>
            <span className="display-reveal">
              <span className="text-pwc-logo-bright">Two engines.</span>
            </span>
          </h2>
          <p className="mt-5 text-[14px] leading-relaxed text-white/85">
            Context Helix turns enterprise data into governed, traceable context. Agent Fabric uses
            that context to build and run AI agents and workflows. One identity and one audit trail
            across both products.
          </p>
        </div>

      </div>

      {/* The brand edge — the parallelogram the reference signs its bands with. */}
      <div
        className="pointer-events-none absolute bottom-0 right-0 h-8 w-3/4 translate-x-12 translate-y-2 bg-pwc-logo-bright"
        style={{ clipPath: 'polygon(20% 0%, 100% 0%, 80% 100%, 0% 100%)' }}
      />
    </aside>
  )
}

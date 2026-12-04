import { useState, type FormEvent } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { AlertCircle, ArrowRight, Check, Loader2, Lock, Mail, User, X } from 'lucide-react'
import { ProductBrand } from '../../../design/ProductBrand'
import { Button } from '../../components/Button'
import { RevealPasswordButton, useRevealPassword } from '../../components/RevealPasswordButton'
import { useReveal } from '../../lib/reveal'
import { useSession } from '../../lib/session'
import { BrandPanel, PRODUCT_TARGETS } from './SignIn'
import type { HelixError } from '../../lib/http'

/**
 * Create an account.
 *
 * Deliberately NOT a copy of AgentCore's admin user form. That one requires
 * `view_admin_page` and derives org and department from the CREATOR's role;
 * there is no creator here, so there is nothing to derive from and the fields
 * do not appear. An operator assigns the org afterwards, in the console.
 *
 * What role you get is decided by ONE setting, server-side, and is not
 * negotiable from this form:
 *
 *   email === PLATFORM_ROOT_EMAIL  ->  root      (the platform operator)
 *   anything else                   ->  consumer  (orchestration + dashboard)
 *
 * There is no role picker on purpose. A self-service form that lets the
 * applicant choose their own privileges is not an access model.
 */
function messageFor(err: HelixError): string {
  if (err.status === 409) {
    return 'An account with that email already exists. Sign in instead.'
  }
  if (err.status === 400) {
    // The backend's 400s are specific and safe to show: they are about the
    // shape of what was typed, not about who exists.
    return err.message || 'Check the email and password and try again.'
  }
  if (err.status === 202) {
    return 'Account created. An administrator has to activate it before you can sign in.'
  }
  if (err.status === 429) {
    return err.retryAfterSeconds != null
      ? `Too many attempts. Try again in ${err.retryAfterSeconds}s.`
      : 'Too many attempts. Wait a minute and try again.'
  }
  if (err.status === 0) return [err.message, err.remediation].filter(Boolean).join(' ')
  return err.remediation ? `${err.message} ${err.remediation}` : (err.message || 'Sign-up failed.')
}

export function SignUp() {
  // The observer that turns `.reveal` visible — without it the section opener
  // and the brand panel's masked headline never appear. Same fix as SignIn.
  useReveal()
  const signUp = useSession((s) => s.signUp)
  const signOut = useSession((s) => s.signOut)
  const status = useSession((s) => s.status)
  const navigate = useNavigate()

  const [email, setEmail] = useState('')
  const [firstName, setFirstName] = useState('')
  const [lastName, setLastName] = useState('')
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  // Two independent reveals: checking the one you chose is a
  // different act from checking you retyped it correctly.
  const pw = useRevealPassword()
  const pwConfirm = useRevealPassword()
  const [error, setError] = useState<string | null>(null)
  const [created, setCreated] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  // WHAT THE SERVER ACTUALLY REQUIRES, AND NOTHING MORE.
  //
  // app/api/auth.py asks for eight characters. It does not require an
  // uppercase letter, a digit or a symbol, so a checklist demanding those
  // would be telling people a rule that is not real -- and anyone calling the
  // API directly would sail past it. These two lines are the whole policy, and
  // they are the policy the server enforces.
  const longEnough = password.length >= 8
  const matches = confirm.length > 0 && password === confirm
  // Only complain about a mismatch once there is something to compare. Turning
  // the field red on the first keystroke of the confirmation is noise: of
  // course it does not match yet.
  const mismatch = confirm.length > 0 && password !== confirm
  const complete =
    firstName.trim() !== '' &&
    lastName.trim() !== '' &&
    email.trim() !== '' &&
    longEnough &&
    matches

  async function submit(e: FormEvent) {
    e.preventDefault()
    setError(null)
    // Never leave a password on screen once it has been sent.
    pw.hide()
    pwConfirm.hide()
    // The button is disabled until `complete`, so this is the belt to that
    // braces -- a form can still be submitted by pressing Enter in a field.
    if (!firstName.trim() || !lastName.trim()) {
      setError('First and last name are both required.')
      return
    }
    if (password.length < 8) {
      setError('Use at least 8 characters.')
      return
    }
    if (password !== confirm) {
      // Checked here rather than server-side because the server is never sent
      // the confirmation: it is a typing check, not a security control.
      setError('The two passwords do not match.')
      return
    }
    setBusy(true)
    try {
      const res = await signUp(email, password, firstName.trim(), lastName.trim())
      // SIGN UP, THEN SIGN IN — not straight through. Signing up used to drop
      // the person into the product with a session they never asked for, so
      // they never saw that the account existed and never typed the password
      // they had just chosen. Confirming it and sending them to sign in makes
      // the account real to them, and proves the password works.
      //
      // The server has already set session cookies, so they are cleared here:
      // offering "sign in" while silently signed in is the kind of half-state
      // that produces a login form nobody can get past.
      await signOut().catch(() => undefined)
      setCreated(res.email ?? email)
    } catch (err) {
      setError(messageFor(err as HelixError))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="auth-ui flex min-h-[100dvh] bg-white lg:h-[100dvh] lg:overflow-hidden">
      <BrandPanel />

      <main className="auth-form-panel flex min-h-[100dvh] flex-1 overflow-y-auto px-6 py-6 lg:h-[100dvh] lg:min-h-0 lg:px-10">
        <div className="auth-card m-auto w-full max-w-[620px]">
          <Link to="/" className="mb-7 flex items-center lg:hidden">
            <ProductBrand product="agenthelix" size="compact" />
          </Link>

          {/* Section opener, matching SignIn so the two halves of the auth
              flow read as one screen. Contract rule 5. */}
          <div className="reveal">
            <span className="brand-rule mb-3" />
            <h1 className="font-serif text-[40px] leading-[1.08] tracking-[-0.02em] text-black">Create an account</h1>
          </div>
          <p className="mt-2 text-[13.5px] leading-relaxed text-ink-500">
            {/* KEPT, BUT MADE TRUE FOR BOTH PRODUCTS. It named AgentCore's
                surfaces on a page that signs you into either one, and it is
                now wrong for Helix as well: a new account lands at the
                consumer floor, in no organisation, until somebody places it.
                The INTENT both sides wanted -- you start small, more is
                granted -- is what survives. */}
            You start with read-only access. Everything beyond that is granted by an
            administrator, as a role binding at an organisation.
          </p>

          {created ? (
            <div className="mt-8 rounded-md border border-emerald-500/40 bg-emerald-500/[0.07] p-5">
              <p className="text-[15px] font-semibold text-pwc-ink">
                Account created
              </p>
              <p className="mt-1 text-[13px] leading-relaxed text-ink-600">
                <strong className="font-medium">{created}</strong> is ready. Sign
                in with the password you just chose.
              </p>
              <button
                type="button"
                onClick={() => navigate('/signin')}
                className="mt-4 inline-flex items-center gap-1.5 bg-pwc-logo-bright px-4 py-2 text-[13px] font-bold text-black hover:brightness-105"
              >
                Click here to sign in
              </button>
            </div>
          ) : (
          <form onSubmit={submit} className="mt-6 space-y-4">
            <label className="block">
              <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-500">
                Work email <span className="text-danger">*</span>
              </span>
              <div className="mt-1 flex items-center gap-3 border-b-2 border-ink-900/20 pb-2.5 pt-1.5 transition-colors focus-within:border-pwc-logo-bright">
                <Mail size={15} className="shrink-0 text-ink-400" />
                <input
                  type="email"
                  inputMode="email"
                  required
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="you@company.com"
                  autoComplete="email"
                  className="min-w-0 flex-1 bg-transparent text-[14px] text-black placeholder:text-ink-300 focus:outline-none"
                />
              </div>
            </label>

            {/* TWO FIELDS, BOTH REQUIRED. One "Full name" box cannot be
                divided later without guessing where the family name starts,
                and marking it optional let people arrive with no name at all.
                Side by side because they are one thought and each is short. */}
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <label className="block">
                <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-500">
                  First name <span className="text-danger">*</span>
                </span>
                <div className="mt-1 flex items-center gap-3 border-b-2 border-ink-900/20 pb-2.5 pt-1.5 transition-colors focus-within:border-pwc-logo-bright">
                  <User size={15} className="shrink-0 text-ink-400" />
                  <input
                    type="text"
                    required
                    value={firstName}
                    onChange={(e) => setFirstName(e.target.value)}
                    placeholder="Ada"
                    autoComplete="given-name"
                    className="min-w-0 flex-1 bg-transparent text-[14px] text-black placeholder:text-ink-300 focus:outline-none"
                  />
                </div>
              </label>

              <label className="block">
                <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-500">
                  Last name <span className="text-danger">*</span>
                </span>
                <div className="mt-1 flex items-center gap-3 border-b-2 border-ink-900/20 pb-2.5 pt-1.5 transition-colors focus-within:border-pwc-logo-bright">
                  <input
                    type="text"
                    required
                    value={lastName}
                    onChange={(e) => setLastName(e.target.value)}
                    placeholder="Lovelace"
                    autoComplete="family-name"
                    className="min-w-0 flex-1 bg-transparent text-[14px] text-black placeholder:text-ink-300 focus:outline-none"
                  />
                </div>
              </label>
            </div>

            <label className="block">
              <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-500">
                Password <span className="text-danger">*</span>
              </span>
              <div className="mt-1 flex items-center gap-3 border-b-2 border-ink-900/20 pb-2.5 pt-1.5 transition-colors focus-within:border-pwc-logo-bright">
                <Lock size={15} className="shrink-0 text-ink-400" />
                <input
                  type={pw.inputType}
                  required
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  onBlur={(e) => {
                    if (!e.relatedTarget?.closest('[aria-pressed]')) pw.hide()
                  }}
                  placeholder="At least 8 characters"
                  autoComplete="new-password"
                  className="min-w-0 flex-1 bg-transparent text-[14px] text-black placeholder:text-ink-300 focus:outline-none"
                />
                <RevealPasswordButton revealed={pw.revealed} onToggle={pw.toggle} />
              </div>
              {/* The one rule the server actually has. Silent until they start
                  typing: an untouched field is not a mistake yet. */}
              {password.length > 0 && (
                <p className={`mt-1.5 flex items-center gap-1.5 text-[12px] ${longEnough ? "text-ok" : "text-danger"}`}>
                  {longEnough ? <Check size={13} /> : <X size={13} />}
                  At least 8 characters
                </p>
              )}
            </label>

            <label className="block">
              <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-500">
                Confirm password <span className="text-danger">*</span>
              </span>
              <div className={`mt-1 flex items-center gap-3 border-b-2 pb-2.5 pt-1.5 transition-colors ${matches ? "border-ok" : mismatch ? "border-danger" : "border-ink-900/20 focus-within:border-pwc-logo-bright"}`}>
                <Lock size={15} className="shrink-0 text-ink-400" />
                <input
                  type={pwConfirm.inputType}
                  required
                  value={confirm}
                  onChange={(e) => setConfirm(e.target.value)}
                  onBlur={(e) => {
                    if (!e.relatedTarget?.closest('[aria-pressed]')) pwConfirm.hide()
                  }}
                  placeholder="••••••••"
                  autoComplete="new-password"
                  className="min-w-0 flex-1 bg-transparent text-[14px] text-black placeholder:text-ink-300 focus:outline-none"
                />
                <RevealPasswordButton revealed={pwConfirm.revealed} onToggle={pwConfirm.toggle} label="confirmation" />
                {matches && <Check size={15} className="shrink-0 text-ok" />}
              </div>
              {confirm.length > 0 && (
                <p className={`mt-1.5 flex items-center gap-1.5 text-[12px] ${matches ? "text-ok" : "text-danger"}`}>
                  {matches ? <Check size={13} /> : <X size={13} />}
                  {matches ? "Passwords match" : "Passwords do not match"}
                </p>
              )}
            </label>

            {error && (
              <div className="flex items-start gap-2.5 border border-danger/25 bg-danger/[0.06] px-3 py-2.5">
                <AlertCircle size={15} className="mt-px shrink-0 text-danger" />
                <p className="text-[12.5px] leading-relaxed text-ink-700">{error}</p>
              </div>
            )}

            <Button
              type="submit"
              // `!complete` is OURS and stays: it is the password-strength gate,
              // not styling. Without it the form submits a password the server
              // will reject, and the person learns that from a 422.
              disabled={busy || status === 'authenticating' || !complete}
              className="group"
            >
              {busy ? <Loader2 size={15} className="animate-spin" /> : null}
              {busy ? 'Creating your account…' : 'Create account'}
              {!busy && <ArrowRight size={15} className="transition-transform group-hover:translate-x-0.5" />}
            </Button>
          </form>
          )}

          <p className="mt-4 text-[12.5px] text-ink-500">
            Already have an account?{' '}
            <Link to="/signin" className="font-semibold text-pwc-logo-bright hover:underline">
              Sign in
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

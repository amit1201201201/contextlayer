import { useEffect, useMemo, useState } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { ArrowLeft, Clock, KeyRound, RefreshCw, SearchX, ShieldAlert, Waves } from 'lucide-react'
import { ASSETS } from '../../../design/assets'
import { cx } from '../../components/ui'
import type { HelixError } from '../../lib/http'

/**
 * The four states a page can be in that are not "here is your data".
 *
 * Denied, over quota, degraded, missing. Each is a *different* answer to "why
 * am I not seeing what I asked for", and collapsing them into one apologetic
 * page is how a platform teaches people that all failures are the same and none
 * are worth reading.
 *
 * Every screen here obeys three rules:
 *
 * · **Say which of the four this is, in the first line.** "Something went
 *   wrong" is not one of the four.
 * · **Name the next action, and make it a control.** Ask for the binding,
 *   wait for the reset, retry, go back — the difference between a state screen
 *   and a dead end is whether there is something to press.
 * · **Carry the correlation id.** It is the only thing that connects what the
 *   person saw to what support can look up.
 *
 * They are also the reason the router's catch-all no longer redirects to the
 * marketing page: bouncing a bad deep link to the front door destroys the URL
 * that would have explained what went wrong.
 */

type Tone = 'deny' | 'wait' | 'degraded' | 'missing'

const TONE: Record<Tone, { ring: string; chip: string; icon: string }> = {
  // Amber rather than red throughout. None of these four is an error the person
  // reading it caused, and a red page implies otherwise.
  deny: { ring: 'border-brand-500/30', chip: 'bg-brand-500/10 text-brand-600', icon: 'text-brand-600' },
  wait: { ring: 'border-warn/30', chip: 'bg-warn/10 text-warn', icon: 'text-warn' },
  degraded: { ring: 'border-warn/30', chip: 'bg-warn/10 text-warn', icon: 'text-warn' },
  missing: { ring: 'border-ink-900/12', chip: 'bg-ink-900/[0.05] text-ink-500', icon: 'text-ink-400' },
}

function StateFrame({
  tone,
  icon: Icon,
  kicker,
  title,
  lead,
  children,
  actions,
  correlationId,
}: {
  tone: Tone
  icon: typeof ShieldAlert
  kicker: string
  title: string
  lead: string
  children?: React.ReactNode
  actions?: React.ReactNode
  correlationId?: string | null
}) {
  const t = TONE[tone]
  return (
    <div className="relative flex min-h-[calc(100vh-140px)] items-center justify-center overflow-hidden px-4 py-12">
      {/* The helix, faint, so the page is a surface rather than a void. */}
      <img
        src={ASSETS.helixArt.src}
        alt=""
        aria-hidden
        className="pointer-events-none absolute -right-32 -top-24 w-[560px] max-w-none opacity-[0.07] mix-blend-multiply"
      />
      <div
        aria-hidden
        className="pointer-events-none absolute -left-24 bottom-16 h-20 w-[420px] bg-pwc-logo-bright/[0.07]"
        style={{ clipPath: 'polygon(20% 0%, 100% 0%, 80% 100%, 0% 100%)' }}
      />

      <div className={cx('relative w-full max-w-[600px] border bg-paper p-8 sm:p-10', t.ring)}>
        <div className="flex items-center gap-3">
          <span className={cx('flex h-10 w-10 shrink-0 items-center justify-center', t.chip)}>
            <Icon size={19} className={t.icon} strokeWidth={2} />
          </span>
          <span className="text-[10.5px] font-bold uppercase tracking-[0.16em] text-ink-400">
            {kicker}
          </span>
        </div>

        <h1 className="mt-6 font-serif text-[30px] leading-[1.14] text-pwc-ink sm:text-[34px]">
          {title}
        </h1>
        <p className="mt-3.5 text-[14.5px] leading-relaxed text-ink-600">{lead}</p>

        {children}

        {actions && <div className="mt-7 flex flex-wrap items-center gap-3">{actions}</div>}

        {correlationId && (
          <p
            className="mt-7 border-t border-ink-900/[0.07] pt-4 font-mono text-[10.5px] text-ink-400"
            title="Quote this when you raise it with support — it is the only thing that ties what you saw to what they can look up."
          >
            correlation {correlationId}
          </p>
        )}
      </div>
    </div>
  )
}

/** A labelled fact row. Absent values render nothing rather than "unknown". */
function Facts({ rows }: { rows: [string, React.ReactNode][] }) {
  const shown = rows.filter(([, v]) => v !== null && v !== undefined && v !== '')
  if (!shown.length) return null
  return (
    <dl className="mt-6 divide-y divide-ink-900/[0.06] border-y border-ink-900/[0.06]">
      {shown.map(([k, v]) => (
        <div key={k} className="flex flex-wrap items-baseline gap-x-4 gap-y-1 py-2.5">
          <dt className="w-[150px] shrink-0 text-[11px] font-semibold uppercase tracking-[0.08em] text-ink-400">
            {k}
          </dt>
          <dd className="min-w-0 flex-1 text-[13px] text-ink-800">{v}</dd>
        </div>
      ))}
    </dl>
  )
}

// ---------------------------------------------------------------------------
/**
 * 403 — the thing exists and you may not have it.
 *
 * The whole value of this screen is the binding it names. "Access denied" with
 * no further detail forces a support ticket to discover a fact the platform
 * already knew at the moment it refused.
 */
export function AccessDenied({ error, action }: { error?: HelixError | null; action?: string }) {
  const what = action ?? error?.details?.action ?? error?.code
  return (
    <StateFrame
      tone="deny"
      icon={ShieldAlert}
      kicker="Access denied"
      title="Your binding does not reach this."
      lead={
        error?.message ??
        'You are signed in, and the role binding you are acting under does not carry this capability at this scope.'
      }
      correlationId={error?.correlationId}
      actions={
        <>
          {error?.requestAccessRoute && (
            <Link to={error.requestAccessRoute} className="btn btn-brand">
              <KeyRound size={15} />
              Request access
            </Link>
          )}
          <Link to="/dashboard" className="btn btn-light">
            <ArrowLeft size={15} />
            Back to dashboard
          </Link>
        </>
      }
    >
      <Facts
        rows={[
          ['Action', what ? <code className="font-mono text-[12px]">{what}</code> : null],
          [
            'Needs binding',
            error?.requiredBinding ? (
              <code className="font-mono text-[12px]">{error.requiredBinding}</code>
            ) : null,
          ],
          [
            'At scope',
            error?.requiredScope ? (
              <code className="font-mono text-[12px]">{error.requiredScope}</code>
            ) : null,
          ],
          ['Reason', error?.reasonCode ?? null],
        ]}
      />
      {error?.remediation && (
        <p className="mt-5 text-[13px] leading-relaxed text-ink-600">{error.remediation}</p>
      )}
      <p className="mt-5 text-[12px] leading-relaxed text-ink-400">
        Nothing was changed, and this refusal is in the ledger. Granting a binding is an approval, so
        whoever holds it will see the request rather than a message.
      </p>
    </StateFrame>
  )
}

// ---------------------------------------------------------------------------
/**
 * 429 — allowed, but not now.
 *
 * The countdown is live because a static "try again in 90 seconds" is wrong the
 * moment it is rendered, and a person who waits and retries too early learns to
 * distrust the number.
 */
export function QuotaExceeded({ error, onRetry }: { error?: HelixError | null; onRetry?: () => void }) {
  const initial = error?.retryAfterSeconds ?? null
  const [left, setLeft] = useState<number | null>(initial)

  useEffect(() => {
    setLeft(initial)
    if (initial === null) return
    const id = window.setInterval(() => {
      setLeft((s) => (s === null || s <= 0 ? 0 : s - 1))
    }, 1000)
    return () => window.clearInterval(id)
  }, [initial])

  const d = error?.details ?? {}
  const ready = left !== null && left <= 0

  return (
    <StateFrame
      tone="wait"
      icon={Clock}
      kicker="Quota exceeded"
      title="You have hit a limit, not a wall."
      lead={
        error?.message ??
        'This workspace has reached its allowance for this operation. Nothing has been lost and nothing is broken — the request simply has to wait.'
      }
      correlationId={error?.correlationId}
      actions={
        <>
          {onRetry && (
            <button
              type="button"
              onClick={onRetry}
              // Disabled while the platform has told us to wait. Offering a
              // button that is guaranteed to fail is worse than offering none.
              disabled={left !== null && left > 0}
              className="btn btn-brand disabled:cursor-not-allowed disabled:opacity-45"
            >
              <RefreshCw size={15} />
              {left !== null && left > 0 ? `Retry in ${formatWait(left)}` : 'Retry now'}
            </button>
          )}
          <Link to="/dashboard" className="btn btn-light">
            <ArrowLeft size={15} />
            Back to dashboard
          </Link>
        </>
      }
    >
      <Facts
        rows={[
          ['Limit', d.quota_name ?? d.limit_name ?? null],
          [
            'Allowance',
            d.limit !== undefined && d.limit !== null
              ? `${d.used ?? '—'} of ${d.limit}${d.window ? ` per ${d.window}` : ''}`
              : null,
          ],
          [
            'Retry after',
            initial === null ? (
              // Never invent a countdown the platform did not state.
              <span className="text-ink-400">not stated by the platform</span>
            ) : ready ? (
              'now'
            ) : (
              formatWait(left ?? 0)
            ),
          ],
          ['Reason', error?.reasonCode ?? null],
        ]}
      />
      {error?.remediation && (
        <p className="mt-5 text-[13px] leading-relaxed text-ink-600">{error.remediation}</p>
      )}
      <p className="mt-5 text-[12px] leading-relaxed text-ink-400">
        Reading and browsing are unaffected — the limit applies to this operation only. A permanent
        increase is an entitlement change, requested through Administration.
      </p>
    </StateFrame>
  )
}

function formatWait(seconds: number): string {
  if (seconds <= 0) return 'now'
  if (seconds < 60) return `${seconds}s`
  const m = Math.floor(seconds / 60)
  const s = seconds % 60
  return s ? `${m}m ${s}s` : `${m}m`
}

// ---------------------------------------------------------------------------
/**
 * 502/503/504 — the platform is up and something beneath it is not.
 *
 * This screen retries on its own, because the single most likely resolution is
 * that the dependency comes back and nobody needs to do anything. It says that
 * it is retrying, so the wait is legible rather than a spinner.
 */
export function Degraded({ error, onRetry }: { error?: HelixError | null; onRetry?: () => void }) {
  useEffect(() => {
    if (!onRetry) return
    // A fixed 15s beat rather than exponential backoff: this screen is in front
    // of a person who is watching, and a backoff that stretches to minutes reads
    // as abandonment.
    //
    // Deliberately NOT an attempt counter. Retrying re-mounts the page, which
    // re-mounts this screen when it fails again — so any count kept here resets
    // every cycle and would permanently read zero. A number that is always
    // wrong is worse than no number.
    const id = window.setInterval(onRetry, 15000)
    return () => window.clearInterval(id)
  }, [onRetry])

  return (
    <StateFrame
      tone="degraded"
      icon={Waves}
      kicker="Service degraded"
      title="A dependency is not answering."
      lead={
        error?.message ??
        'Helix is running, but something it relies on is not responding. This is usually brief and usually resolves without anyone doing anything.'
      }
      correlationId={error?.correlationId}
      actions={
        <>
          {onRetry && (
            <button type="button" onClick={onRetry} className="btn btn-brand">
              <RefreshCw size={15} />
              Retry now
            </button>
          )}
          <Link to="/dashboard" className="btn btn-light">
            <ArrowLeft size={15} />
            Back to dashboard
          </Link>
        </>
      }
    >
      <Facts
        rows={[
          ['Component', error?.details?.component ?? error?.details?.dependency ?? null],
          ['Reason', error?.reasonCode ?? null],
          ['Status', error?.status ? `HTTP ${error.status}` : null],
          [
            'Retrying',
            onRetry ? (
              <span className="flex items-center gap-2">
                <span className="live-dot" aria-hidden />
                automatically, every 15 seconds
              </span>
            ) : null,
          ],
        ]}
      />
      {error?.remediation && (
        <p className="mt-5 text-[13px] leading-relaxed text-ink-600">{error.remediation}</p>
      )}
      <p className="mt-5 text-[12px] leading-relaxed text-ink-400">
        No work has been lost. Anything already recorded in the ledger stays recorded — this affects
        what can be read and written now, not what is already there.
      </p>
    </StateFrame>
  )
}

// ---------------------------------------------------------------------------
/**
 * 404 — nothing here, and the URL is preserved so it can be read.
 *
 * This replaces a catch-all `<Navigate to="/" />`, which answered every mistyped
 * or stale deep link by silently dropping the person on the marketing page with
 * the evidence destroyed.
 */
export function NotFound() {
  const location = useLocation()
  const path = useMemo(
    () => `${location.pathname}${location.search}`,
    [location.pathname, location.search],
  )
  return (
    <StateFrame
      tone="missing"
      icon={SearchX}
      kicker="Not found"
      title="There is nothing at this address."
      lead="Stale, retired, mistyped — or outside your scope, which is deliberately indistinguishable from missing."
    >
      <Facts rows={[['Address', <code className="break-all font-mono text-[12px]">{path}</code>]]} />
      <div className="mt-7 flex flex-wrap items-center gap-3">
        <Link to="/dashboard" className="btn btn-brand">
          <ArrowLeft size={15} />
          Back to dashboard
        </Link>
        <Link to="/lakes" className="btn btn-light">
          Browse lakes
        </Link>
      </div>
    </StateFrame>
  )
}

// ---------------------------------------------------------------------------
/**
 * Pick the screen from the error.
 *
 * One call site rather than four `if`s repeated on every page. Anything that is
 * not one of the four falls through to `null`, so a caller still renders its own
 * inline `<ErrorNote>` for ordinary failures — a full-page takeover is for
 * states that make the whole page meaningless, not for a failed sub-request.
 */
export function PlatformState({
  error,
  onRetry,
}: {
  error: HelixError | null | undefined
  onRetry?: () => void
}) {
  if (!error) return null
  if (error.isDenied) return <AccessDenied error={error} />
  if (error.isQuota) return <QuotaExceeded error={error} onRetry={onRetry} />
  if (error.isDegraded) return <Degraded error={error} onRetry={onRetry} />
  return null
}

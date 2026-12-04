import { useState } from 'react'
import { AlertTriangle, Ban, Check, CircleAlert, Loader2, Package, Rocket, Zap } from 'lucide-react'
import { api, type HelixError } from '../../lib/api'
import { Badge, Chip, ErrorNote, Section, cx } from '../../components/ui'

/**
 * The Dev release — HITL gate 4.
 *
 * Three states, and the third is the one people collapse into the second:
 *
 * · **pass** — the check ran and was satisfied.
 * · **fail** — the check ran and refused. A quality verdict.
 * · **errored** — the check *could not run*. A platform fault, not a quality
 *   verdict, and it renders visually distinct because letting an outage read
 *   as a failed gate is how teams learn to click through gates.
 *
 * **Blocking checks have no acknowledgement control at all** — not a disabled
 * one, none. A blocking gate that can be waved through is a suggestion, and
 * people work out which gates are real within about a week. Advisories can be
 * accepted, but only with a reason that lands verbatim on the ledger entry.
 */
export function DevRelease({
  productId,
  productName,
  onPublished,
}: {
  productId: string
  productName: string
  onPublished?: () => void
}) {
  const [pack, setPack] = useState<any>(null)
  const [error, setError] = useState<HelixError | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [reason, setReason] = useState('')
  const [acked, setAcked] = useState<string[]>([])
  const [published, setPublished] = useState<any>(null)

  async function compile() {
    setBusy('compile')
    setError(null)
    try {
      const r: any = await api.compileDevPackFor(productId)
      setPack(r)
      setAcked([])
      setPublished(null)
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(null)
    }
  }

  async function publish() {
    setBusy('publish')
    setError(null)
    try {
      setPublished(await api.devPublishProduct(productId, { reason, acknowledged: acked }))
      onPublished?.()
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(null)
    }
  }

  const readiness = pack?.readiness
  const checks: any[] = readiness?.checks ?? []
  const advisories = checks.filter((c) => c.state === 'advisory')
  const allAcked = advisories.every((a) => acked.includes(a.key))
  const canPublish = readiness?.can_publish && allAcked && reason.trim().length >= 8

  return (
    <Section
      title="Dev release"
      icon={<Rocket size={15} />}
      sub="Compile the briefing pack, read the checks, and publish it for evaluation. Dev is the Lake — no version is frozen here."
      right={
        <button
          className="btn btn-light !px-3 !py-1.5 !text-[12px]"
          onClick={compile}
          disabled={busy === 'compile'}
        >
          {busy === 'compile' ? <Loader2 size={13} className="animate-spin" /> : <Package size={13} />}
          {busy === 'compile' ? 'Compiling…' : pack ? 'Recompile' : 'Compile Dev pack'}
        </button>
      }
    >
      {error && <ErrorNote error={error} />}

      {!pack && !error && (
        <p className="text-[12.5px] leading-relaxed text-ink-500">
          Nothing compiled yet. The pack resolves this product's selector against the lake's live
          meaning and hashes the result into a manifest digest — so what an agent reads is always
          identifiable, even though Dev is never frozen.
        </p>
      )}

      {pack && (
        <div className="space-y-4">
          <div className="grid gap-3 sm:grid-cols-4">
            <Tile label="Concepts in pack" value={pack.concept_count} />
            <Tile label="Token estimate" value={pack.token_estimate} hint="A few thousand tokens of approved meaning, not the whole database" />
            <Tile label="Manifest digest" value={pack.manifest_digest?.slice(0, 10)} mono />
            <Tile
              label="Excluded"
              value={(pack.excluded_by_sensitivity ?? []).length}
              hint="Confidential and PII concepts"
              tone={(pack.excluded_by_sensitivity ?? []).length ? 'warn' : undefined}
            />
          </div>

          {(pack.excluded_by_sensitivity ?? []).length > 0 && (
            <div className="rounded-xl border border-ink-900/[0.08] bg-paper-50 p-3.5">
              <div className="text-[12px] font-semibold text-ink-900">
                Excluded by sensitivity
              </div>
              <ul className="mt-1.5 space-y-0.5">
                {pack.excluded_by_sensitivity.map((p: string) => (
                  <li key={p} className="font-mono text-[11px] text-ink-600">
                    {p}
                  </li>
                ))}
              </ul>
              <p className="mt-2 text-[11px] leading-relaxed text-ink-400">
                Confidential material is <strong>excluded</strong> rather than masked into the pack.
                A briefing pack is a file that gets copied, and masking travels less reliably than
                exclusion does.
              </p>
            </div>
          )}

          <div>
            <div className="mb-2 text-[11px] font-semibold uppercase tracking-[0.12em] text-ink-500">
              Readiness
            </div>
            <ul className="space-y-1.5">
              {checks.map((c) => (
                <CheckRow
                  key={c.key}
                  check={c}
                  acked={acked.includes(c.key)}
                  onAck={(on) =>
                    setAcked((prev) => (on ? [...prev, c.key] : prev.filter((k) => k !== c.key)))
                  }
                />
              ))}
            </ul>
          </div>

          {published ? (
            <div className="flex flex-wrap items-center gap-3 rounded-xl border border-ok/25 bg-ok/[0.05] px-4 py-3">
              <Check size={16} className="text-ok" />
              <span className="text-[13px] font-semibold text-ink-900">
                {productName} published to Dev.
              </span>
              <span className="text-[11.5px] text-ink-500">{published.next}</span>
            </div>
          ) : (
            <div className="border-t border-ink-900/[0.07] pt-4">
              <label className="block">
                <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-500">
                  Why are you publishing this?
                </span>
                <textarea
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                  rows={2}
                  placeholder="Recorded verbatim on the ledger entry."
                  className="field-input mt-1.5 w-full text-[13px]"
                />
                <span className="mt-1 block text-[11px] text-ink-400">
                  Mandatory, and at least a sentence. An acknowledgement with no reason is a click
                  rather than a decision, and months later nobody can tell which it was.
                </span>
              </label>

              <div className="mt-3 flex flex-wrap items-center gap-3">
                <button className="btn btn-brand" onClick={publish} disabled={!canPublish || busy === 'publish'}>
                  {busy === 'publish' ? <Loader2 size={14} className="animate-spin" /> : <Rocket size={14} />}
                  {busy === 'publish' ? 'Publishing…' : 'Publish to Dev'}
                </button>
                {!readiness?.can_publish && (
                  <span className="text-[11.5px] font-medium text-danger">
                    A blocking check has not passed. This cannot be acknowledged away.
                  </span>
                )}
                {readiness?.can_publish && !allAcked && (
                  <span className="text-[11.5px] text-warn">
                    Acknowledge each advisory above first.
                  </span>
                )}
                {readiness?.can_publish && allAcked && reason.trim().length < 8 && (
                  <span className="text-[11.5px] text-ink-400">Give a reason to continue.</span>
                )}
              </div>
            </div>
          )}
        </div>
      )}
    </Section>
  )
}

function CheckRow({
  check,
  acked,
  onAck,
}: {
  check: any
  acked: boolean
  onAck: (on: boolean) => void
}) {
  const s = check.state as 'pass' | 'fail' | 'advisory' | 'errored'
  const tone =
    s === 'pass'
      ? 'border-ok/25 bg-ok/[0.04]'
      : s === 'fail'
        ? 'border-danger/30 bg-danger/[0.05]'
        : s === 'errored'
          ? 'border-ink-900/25 bg-ink-900/[0.05]'
          : 'border-warn/30 bg-warn/[0.05]'

  return (
    <li className={cx('rounded-xl border p-3.5', tone)}>
      <div className="flex flex-wrap items-center gap-2">
        <StateIcon state={s} />
        <span className="text-[13px] font-semibold text-ink-900">{check.label}</span>
        {check.blocking ? (
          <Chip title="Blocking checks cannot be acknowledged away. A gate that can be waved through is a suggestion.">
            blocking
          </Chip>
        ) : (
          <Chip variant="light">advisory</Chip>
        )}
        {s === 'errored' && (
          <Badge tone="muted" title="The check could not run. That is a platform fault, not a quality verdict — but an unknown is not a pass, so it still blocks.">
            could not run
          </Badge>
        )}
      </div>

      <div className="mt-1 text-[12px] leading-relaxed text-ink-600">{check.detail}</div>
      {(s === 'fail' || s === 'advisory' || s === 'errored') && check.remediation && (
        <div className="mt-1 text-[11.5px] leading-relaxed text-ink-500">{check.remediation}</div>
      )}

      {/* Only advisories get a control. Blocking ones have none at all — not a
          disabled one, because a disabled control still implies a path. */}
      {s === 'advisory' && (
        <label className="mt-2.5 flex cursor-pointer items-center gap-2 text-[12px] text-ink-700">
          <input type="checkbox" checked={acked} onChange={(e) => onAck(e.target.checked)} />
          I have read this and accept it for a Dev release.
        </label>
      )}
    </li>
  )
}

function StateIcon({ state }: { state: string }) {
  if (state === 'pass') return <Check size={15} className="text-ok" />
  if (state === 'fail') return <Ban size={15} className="text-danger" />
  if (state === 'errored') return <Zap size={15} className="text-ink-700" />
  return <AlertTriangle size={15} className="text-warn" />
}

function Tile({
  label,
  value,
  hint,
  mono,
  tone,
}: {
  label: string
  value: any
  hint?: string
  mono?: boolean
  tone?: 'warn'
}) {
  return (
    <div
      className={cx(
        'rounded-xl border p-3.5',
        tone === 'warn' ? 'border-warn/25 bg-warn/[0.05]' : 'border-ink-900/[0.07] bg-paper',
      )}
    >
      <div className="text-[10px] font-semibold uppercase tracking-[0.1em] text-ink-400">{label}</div>
      <div
        className={cx(
          'mt-1 font-bold leading-none text-ink-900',
          mono ? 'font-mono text-[13px]' : 'font-display text-[21px]',
        )}
      >
        {value ?? '—'}
      </div>
      {hint && <div className="mt-1 text-[10.5px] leading-snug text-ink-400">{hint}</div>}
    </div>
  )
}

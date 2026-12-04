import { useState } from 'react'
import { BadgeCheck, Braces, FileWarning, Link2Off, Loader2, ShieldCheck } from 'lucide-react'

import { API_BASE, api, useApi } from '../../lib/api'
import { Chip, ErrorNote, cx } from '../../components/ui'
import { GlassCard, GlassHeading } from '../../components/Glass'

/**
 * OKF conformance and health.
 *
 * **Two verdicts, never merged into one score.** Conformance is the three rules
 * of OKF §11 — parseable frontmatter, a non-empty `type`, well-formed reserved
 * files. Health is everything §11 explicitly forbids rejecting a bundle for:
 * broken links, orphans, missing descriptions, staleness.
 *
 * Merging them would tell a steward that a broken link makes their bundle
 * illegal. The spec says the opposite in as many words — a link whose target
 * does not exist "may simply represent not-yet-written knowledge" — and a
 * screen that contradicts the spec it claims to implement is worse than none.
 */

const SIGNALS: Array<{ key: string; label: string; why: string }> = [
  {
    key: 'broken_links',
    label: 'Broken links',
    why: 'The target does not exist yet. Not malformed — possibly just unwritten.',
  },
  {
    key: 'orphans',
    label: 'Orphans',
    why: 'Nothing links here, so a reader walking relationships never arrives.',
  },
  {
    key: 'missing_descriptions',
    label: 'No description',
    why: 'Index entries, search snippets and previews all read it.',
  },
  { key: 'stale', label: 'Stale', why: 'Past the expiry its own author declared.' },
  {
    key: 'aging',
    label: 'Aging',
    why: 'Untouched for over a year, with no expiry declared.',
  },
  {
    key: 'undated',
    label: 'Undated',
    why: 'No generated.at, so nothing can be said about whether it is current.',
  },
  {
    key: 'unverified',
    label: 'Unverified',
    why: 'Nobody has confirmed it. Advisory — never withheld from an answer.',
  },
  {
    key: 'deprecated',
    label: 'Deprecated',
    why: 'Kept for links and history; no longer current.',
  },
  {
    key: 'untyped',
    label: 'Untyped',
    why: 'Also a conformance error — the one always-required key.',
  },
]

export function OkfPanel({ lakeId, productId }: { lakeId: string; productId?: string }) {
  const { data, error, loading } = useApi<any>(
    () => api.okfHealth(lakeId, undefined, productId),
    [lakeId, productId],
  )
  const schemas = useApi<any>(() => api.okfSchemas(), [])
  const [open, setOpen] = useState<string | null>(null)

  const c = data?.conformance
  const h = data?.health

  return (
    <div className="space-y-4">
      <GlassHeading
        title="Open Knowledge Format"
        icon={<BadgeCheck size={15} />}
        sub="What this lake would export as an OKF v0.2 bundle — checked before you export it, not after somebody else opens it."
      />

      {error && <ErrorNote error={error} />}
      {loading && (
        <div className="flex items-center gap-2 px-1 py-6 text-[12.5px] text-ink-500">
          <Loader2 size={14} className="animate-spin" /> Assembling the bundle…
        </div>
      )}

      {c && h && (
        <>
          <GlassCard emphasis={c.conformant ? 'strong' : 'none'} className="p-4">
            <div className="flex items-start gap-2.5">
              {c.conformant ? (
                <ShieldCheck size={17} className="mt-0.5 shrink-0 text-ok" />
              ) : (
                <FileWarning size={17} className="mt-0.5 shrink-0 text-danger" />
              )}
              <div className="min-w-0 flex-1">
                <div className="text-[13px] font-semibold text-ink-800">
                  {c.conformant
                    ? `Conformant with OKF v${c.checked_version}`
                    : `${c.errors.length} conformance error(s)`}
                </div>
                <p className="mt-1 text-[11.5px] leading-relaxed text-ink-500">
                  {c.concepts} concepts.{' '}
                  {c.conformant
                    ? 'Every file parses, every one carries a type, and reserved files are well-formed. Those are the only three rules.'
                    : 'Only three things can fail: an unparseable frontmatter block, a missing type, or a malformed index.md / log.md.'}
                </p>
                {c.errors.map((e: any, i: number) => (
                  <div
                    key={i}
                    className="mt-2 rounded-md border border-danger/25 bg-danger/[0.05] p-2"
                  >
                    <div className="text-[11.5px] font-medium text-ink-800">
                      {e.concept} — {e.message}
                    </div>
                    <div className="text-[11px] text-ink-500">{e.detail}</div>
                  </div>
                ))}
                {c.warnings.map((w: any, i: number) => (
                  <div key={i} className="mt-2 text-[11px] text-ink-500">
                    {w.message} <span className="text-ink-400">{w.detail}</span>
                  </div>
                ))}
              </div>
            </div>
          </GlassCard>

          <div>
            <div className="pb-2 text-[11px] font-semibold uppercase tracking-wide text-ink-500">
              Health — none of this is a conformance failure
            </div>
            <div className="grid gap-2 sm:grid-cols-3">
              {SIGNALS.filter((s) => (h.counts?.[s.key] ?? 0) > 0).map((s) => (
                <button
                  key={s.key}
                  type="button"
                  onClick={() => setOpen(open === s.key ? null : s.key)}
                  className={cx(
                    'rounded-xl border p-3 text-left transition',
                    open === s.key
                      ? 'border-pwc-logo-bright bg-pwc-logo-bright/[0.05]'
                      : 'border-ink-900/[0.08] bg-paper hover:border-ink-900/[0.18]',
                  )}
                >
                  <div className="flex items-baseline gap-2">
                    <span
                      className="text-[20px] font-semibold leading-none text-ink-800"
                      style={{ fontVariantNumeric: 'tabular-nums' }}
                    >
                      {h.counts[s.key]}
                    </span>
                    <span className="text-[11.5px] font-medium text-ink-700">{s.label}</span>
                  </div>
                  <p className="mt-1 text-[10.5px] leading-snug text-ink-500">{s.why}</p>
                </button>
              ))}
              {Object.values(h.counts ?? {}).every((n) => !n) && (
                <div className="rounded-xl border border-ok/30 bg-ok/[0.06] p-3 text-[12px] text-ink-700 sm:col-span-3">
                  Nothing to report. Every concept is typed, described, linked and current.
                </div>
              )}
            </div>

            {open && (
              <div className="mt-2 max-h-64 overflow-y-auto rounded-lg border border-ink-900/[0.08]">
                {(h[open] ?? []).map((f: any, i: number) => (
                  <div
                    key={i}
                    className="border-b border-ink-900/[0.05] px-3 py-1.5 last:border-0"
                  >
                    <div className="flex items-center gap-2">
                      <Link2Off size={11} className="shrink-0 text-ink-400" />
                      <code className="font-mono text-[10.5px] text-ink-600">{f.concept}</code>
                    </div>
                    <div className="mt-0.5 pl-[19px] text-[11px] text-ink-600">{f.message}</div>
                  </div>
                ))}
              </div>
            )}
          </div>

          <GlassCard className="p-3.5">
            <div className="flex flex-wrap items-center gap-2">
              <Braces size={14} className="shrink-0 text-brand-600" />
              <span className="text-[12.5px] font-semibold text-ink-800">
                Schemas travel with the export
              </span>
              <Chip variant="hollow">{schemas.data?.count ?? '…'} files</Chip>
              <a
                href={`${API_BASE}/okf/schemas`}
                className="ml-auto text-[11.5px] text-link hover:underline"
              >
                View _schema/
              </a>
            </div>
            <p className="mt-1.5 text-[11.5px] leading-relaxed text-ink-500">
              One JSON Schema per node type, generated from the registry and the shapes that
              already govern every concept on the way in — so the contract in the bundle is the
              one the editor enforced, not a description of it. Every schema allows additional
              properties, because OKF §4.1 requires that and a closed schema would make our own
              export non-conformant.
            </p>
          </GlassCard>
        </>
      )}
    </div>
  )
}

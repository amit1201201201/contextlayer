import { useMemo, useState } from 'react'
import { ShieldCheck, UserRound } from 'lucide-react'

import { api, useApi, useAsync } from '../lib/api'
import { useSession } from '../lib/session'
import { Badge, Chip, Donut, ErrorNote, Tooltip, cx } from './ui'
import { initials } from '../lib/format'

/**
 * Trust, composed — and ownership, with a face.
 *
 * The five-second decision a stranger makes on a product card needs parts a
 * steward can defend: certified share, rules passing, named stewardship,
 * freshness. The score never renders without its breakdown one click away,
 * and an unmeasured part says "not yet measured" rather than pretending to
 * be a zero or a hundred.
 *
 * Identity resolution is honest about its provenance: in dev mode the label
 * comes from the backend's identity roster; in prod it will come from the
 * IdP directory. A raw UUID renders as its short form rather than being
 * hidden — an owner nobody can identify is a defect worth seeing.
 */

export interface TrustData {
  score: number | null
  parts: Array<{
    key: string
    label: string
    value: number | null
    weight: number
    detail: string
    measured: boolean
  }>
  signals: {
    owner_user_id: string | null
    steward_user_id: string | null
    consumers: number
    calls_7d: number
    open_violations: number
    patrolling_rules: number
    live_version: string | null
    concepts: number
  }
}

export function useIdentityLabel() {
  const config = useSession((s) => s.authConfig)
  return useMemo(() => {
    const byId = new Map<string, { label: string; title?: string }>()
    for (const i of config?.identities ?? []) {
      const uid = (i as { user_id?: string | null }).user_id
      if (uid) {
        byId.set(uid, {
          label: i.label ?? uid.slice(0, 8),
          title: (i as { title?: string }).title,
        })
      }
    }
    return (userId: string | null | undefined): string | null => {
      if (!userId) return null
      return byId.get(userId)?.label ?? userId.slice(0, 8)
    }
  }, [config])
}

export function OwnerBadge({
  userId,
  role,
  size = 'md',
}: {
  userId: string | null | undefined
  role: 'owner' | 'steward'
  size?: 'sm' | 'md'
}) {
  const label = useIdentityLabel()(userId)
  if (!label) {
    return (
      <span
        className={cx(
          'inline-flex items-center gap-1 text-ink-400',
          size === 'sm' ? 'text-[10.5px]' : 'text-[11.5px]',
        )}
      >
        <UserRound size={size === 'sm' ? 11 : 13} />
        no {role}
      </span>
    )
  }
  return (
    <span
      className={cx(
        'inline-flex items-center gap-1.5',
        size === 'sm' ? 'text-[10.5px]' : 'text-[11.5px]',
      )}
      title={`${role}: ${label}`}
    >
      <span
        className={cx(
          'grid place-items-center rounded-full bg-gradient-to-br from-brand-500 to-pwc-rose font-semibold text-white',
          size === 'sm' ? 'h-[18px] w-[18px] text-[8px]' : 'h-[22px] w-[22px] text-[9px]',
        )}
      >
        {initials(label)}
      </span>
      <span className="text-ink-700">{label}</span>
      <span className="text-[9px] uppercase tracking-wide text-ink-400">{role}</span>
    </span>
  )
}

const PART_TONE = (v: number | null) =>
  v === null ? 'muted' : v >= 80 ? 'ok' : v >= 40 ? 'warn' : 'danger'

/** The full trust surface: dial + decomposition + signals. */
export function TrustPanel({ productId }: { productId: string }) {
  const { data, error, loading } = useApi<TrustData>(
    () => api.productTrust(productId),
    [productId],
  )

  if (error) return <ErrorNote error={error} />
  if (loading || !data) return <div className="skeleton h-[120px] rounded-xl" />

  const s = data.signals
  return (
    <div className="flex flex-wrap items-start gap-5">
      <div className="flex items-center gap-4">
        <Donut
          value={data.score ?? 0}
          size={96}
          tone={data.score === null ? 'muted' : data.score >= 70 ? 'ok' : data.score >= 40 ? 'warn' : 'danger'}
          center={
            <div className="text-center">
              <div className="figure text-[22px] font-semibold text-ink-900">
                {data.score ?? '—'}
              </div>
              <div className="text-[8.5px] uppercase tracking-wide text-ink-400">trust</div>
            </div>
          }
        />
        <div className="space-y-1">
          {data.parts.map((p) => (
            <Tooltip key={p.key} label={p.detail}>
              <div className="flex items-center gap-2 text-[11.5px]">
                <span
                  className="inline-block h-1.5 w-1.5 rounded-full"
                  style={{
                    background:
                      p.value === null ? '#c4c8cd'
                      : p.value >= 80 ? '#1F7A6C'
                      : p.value >= 40 ? '#B26A00' : '#C42618',
                  }}
                />
                <span className="w-[140px] text-ink-600">{p.label}</span>
                <Badge tone={PART_TONE(p.value) as never}>
                  {p.value === null ? 'not measured' : `${p.value}%`}
                </Badge>
              </div>
            </Tooltip>
          ))}
        </div>
      </div>

      <div className="min-w-[220px] space-y-2">
        <div className="flex flex-col gap-1.5">
          <OwnerBadge userId={s.owner_user_id} role="owner" />
          <OwnerBadge userId={s.steward_user_id} role="steward" />
        </div>
        <div className="flex flex-wrap gap-1.5 pt-1">
          <Chip variant="hollow">{s.concepts} concepts</Chip>
          <Chip variant="hollow">{s.patrolling_rules} rules patrolling</Chip>
          {s.open_violations > 0 ? (
            <Badge tone="danger">{s.open_violations} open breach(es)</Badge>
          ) : (
            <Badge tone="ok" icon={<ShieldCheck size={11} />}>no open breaches</Badge>
          )}
          <Chip variant="hollow">{s.consumers} consumer grant(s)</Chip>
          <Chip variant="hollow">{s.calls_7d} calls · 7d</Chip>
          {s.live_version && <Chip variant="ink">live v{s.live_version}</Chip>}
        </div>
      </div>
    </div>
  )
}

/** Compact dial + owner for cards. One number, breakdown on the page behind. */
export function TrustDial({ productId }: { productId: string }) {
  const { data } = useApi<TrustData>(() => api.productTrust(productId), [productId])
  // A dial-shaped placeholder, not a grey square. The trust read is a separate
  // request per card, so on a list of products this state is on screen for a
  // second or two — long enough that a filled rectangle beside a product name
  // reads as a broken image rather than as a number still arriving.
  if (!data)
    return (
      <div
        className="grid h-[44px] w-[44px] place-items-center rounded-full ring-[5px] ring-inset ring-ink-900/[0.06]"
        title="Reading the trust score…"
      >
        <span className="text-[11px] font-semibold text-ink-300">···</span>
      </div>
    )
  return (
    <div className="flex items-center gap-2.5">
      <Donut
        value={data.score ?? 0}
        size={44}
        stroke={5}
        tone={data.score === null ? 'muted' : data.score >= 70 ? 'ok' : data.score >= 40 ? 'warn' : 'danger'}
        center={
          <span className="figure text-[12px] font-semibold text-ink-900">
            {data.score ?? '—'}
          </span>
        }
      />
      {/* NO OWNER BADGE. It rendered a raw principal id — `ca508bb3` — beside
          the word OWNER, which named nobody: the id is not a person's name and
          the card is not where you go to find out whose product this is. The
          full attribution, with a resolved display name, is on the product's
          own Trust panel, which `OwnerBadge` still serves.
          A BREACH COUNT IS DIFFERENT and stays: it is a number that changes and
          that somebody has to act on. */}
      {data.signals.open_violations > 0 && (
        <span className="text-[10px] font-medium text-danger">
          {data.signals.open_violations} open breach(es)
        </span>
      )}
    </div>
  )
}

/** The settings section: put a face on the asset. */
export function StewardshipEditor({
  productId,
  ownerUserId,
  stewardUserId,
  onSaved,
  saveVia,
}: {
  productId: string
  ownerUserId: string | null
  stewardUserId: string | null
  onSaved?: () => void
  /** Override the write path — the lake settings reuse this editor verbatim. */
  saveVia?: (body: { owner_user_id: string | null; steward_user_id: string | null }) => Promise<unknown>
}) {
  const config = useSession((s) => s.authConfig)
  const identities = (config?.identities ?? []) as Array<{
    user_id?: string
    label: string
    title?: string
  }>
  const [owner, setOwner] = useState(ownerUserId ?? '')
  const [steward, setSteward] = useState(stewardUserId ?? '')
  const save = useAsync(async () => {
    const body = { owner_user_id: owner || null, steward_user_id: steward || null }
    if (saveVia) await saveVia(body)
    else await api.updateProduct(productId, body as never)
    onSaved?.()
  })

  const Select = ({
    value,
    onChange,
    exclude,
  }: {
    value: string
    onChange: (v: string) => void
    exclude?: string
  }) => (
    <select
      value={value}
      onChange={(e) => onChange(e.target.value)}
      className="w-full rounded-lg border border-ink-900/[0.12] bg-paper px-2.5 py-1.5 text-[12.5px] outline-none focus:border-brand-500"
    >
      <option value="">— unassigned —</option>
      {identities
        .filter((i) => i.user_id)
        .map((i) => (
          <option key={i.user_id} value={i.user_id} disabled={i.user_id === exclude}>
            {i.label}
            {i.title ? ` · ${i.title}` : ''}
          </option>
        ))}
    </select>
  )

  return (
    <div className="space-y-3">
      <p className="text-[11.5px] leading-relaxed text-ink-500">
        A name, not a department. The owner answers for the meaning; the steward maintains it.
            </p>
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="block">
          <span className="text-[11px] font-semibold uppercase tracking-wide text-ink-500">
            Owner
          </span>
          <div className="mt-1">
            <Select value={owner} onChange={setOwner} />
          </div>
        </label>
        <label className="block">
          <span className="text-[11px] font-semibold uppercase tracking-wide text-ink-500">
            Steward
          </span>
          <div className="mt-1">
            <Select value={steward} onChange={setSteward} />
          </div>
        </label>
      </div>
      {owner && steward && owner === steward && (
        <p className="text-[11px] text-warn">
          Owner and steward are the same person — allowed, but maker-checker gates
          elsewhere will require a second pair of hands.
        </p>
      )}
      {save.error && <ErrorNote error={save.error} />}
      <button
        type="button"
        onClick={() => save.run()}
        disabled={save.loading}
        className="btn-brand rounded-lg px-3.5 py-1.5 text-[12px] font-semibold disabled:opacity-50"
      >
        {save.loading ? 'Recording…' : 'Save stewardship'}
      </button>
    </div>
  )
}

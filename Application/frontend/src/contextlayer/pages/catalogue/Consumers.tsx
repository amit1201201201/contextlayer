import { useState } from 'react'
import {
  Activity,
  Ban,
  Bot,
  CheckCircle2,
  Clock,
  Copy,
  KeyRound,
  Loader2,
  Plug,
  Plus,
  RefreshCw,
  Shield,
  ShieldAlert,
  Terminal,
  TriangleAlert,
  X,
} from 'lucide-react'

import { api, useApi, type HelixError } from '../../lib/api'
import { Badge, Chip, Empty, ErrorNote, cx } from '../../components/ui'
import { GlassCard, GlassHeading, GlassStat } from '../../components/Glass'

/**
 * The estate of robots — every agent, copilot and workflow that reads a product.
 *
 * The consumer-facing door is `/v2`. This is the other side of it: registering
 * an agent, approving it, issuing a grant, revoking either in one click.
 *
 * **Publish is not share, and the screen says so.** Publishing changes content
 * state; sharing changes audience. A team that conflates them ends up believing
 * a published product is already readable by the agent that needs it, then
 * debugging a 403 for an afternoon.
 *
 * **The secret is shown once, and the screen is emphatic about it.** There is no
 * endpoint that reads it back, because no plaintext is stored — so the copy
 * button and the warning are the entire user experience of that fact.
 */

interface Consumer {
  id: string
  client_id: string
  name: string
  description: string | null
  kind: string
  status: string
  approved: boolean
  secret_hint: string | null
  grants: number
  live_tokens: number
  calls_7d: number
  disabled_reason: string | null
  last_seen_at: string | null
}

const STATUS: Record<string, { tone: 'ok' | 'warn' | 'danger' | 'muted'; label: string; why: string }> = {
  active: { tone: 'ok', label: 'Active', why: 'Approved and able to obtain tokens.' },
  pending_approval: {
    tone: 'warn', label: 'Awaiting approval',
    why: 'Registered but cannot obtain a token. The estate of robots is a governed list, so somebody other than the owner must approve it.',
  },
  suspended: { tone: 'warn', label: 'Suspended', why: 'Temporarily unable to authenticate.' },
  revoked: { tone: 'danger', label: 'Revoked', why: 'Dead, along with every token it held.' },
}

export function Consumers() {
  const { data, error, loading, reload } = useApi<{ consumers: Consumer[] }>(
    () => api.consumers(),
    [],
  )
  const [creating, setCreating] = useState(false)
  const [selected, setSelected] = useState<Consumer | null>(null)
  const [minted, setMinted] = useState<{ client_id: string; client_secret: string } | null>(null)

  const consumers = data?.consumers ?? []
  const active = consumers.filter((c) => c.status === 'active').length
  const pending = consumers.filter((c) => c.status === 'pending_approval').length

  return (
    <div className="space-y-5">
      <GlassHeading
        title="Who reads your context"
        icon={<Bot size={15} />}
        sub="Every agent, copilot and workflow that consumes a product — with what it may reach, and how to switch it off."
        right={
          <button
            type="button"
            onClick={() => setCreating(true)}
            className="btn-brand inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-[12px] font-semibold"
          >
            <Plus size={13} /> Register an agent
          </button>
        }
      />

      {error && <ErrorNote error={error} />}
      {loading && (
        <div className="flex items-center gap-2 px-1 py-6 text-[12.5px] text-ink-500">
          <Loader2 size={14} className="animate-spin" /> Reading the registry…
        </div>
      )}

      {data && (
        <>
          <div className="grid gap-3 sm:grid-cols-4">
            <GlassStat label="Consumers" value={consumers.length} hint="registered agents" />
            <GlassStat label="Active" value={active} emphasis={active ? 'strong' : 'none'} />
            <GlassStat
              label="Awaiting approval"
              value={pending}
              hint={pending ? 'cannot obtain a token yet' : undefined}
            />
            <GlassStat
              label="Calls, 7 days"
              value={consumers.reduce((n, c) => n + c.calls_7d, 0)}
              hint="every one identified and ledgered"
            />
          </div>

          {consumers.length === 0 ? (
            <Empty
              title="No agents registered"
            />
          ) : (
            <div className="space-y-2">
              {consumers.map((c) => (
                <ConsumerRow key={c.id} consumer={c} onOpen={() => setSelected(c)} />
              ))}
            </div>
          )}
        </>
      )}

      {creating && (
        <RegisterDialog
          onClose={() => setCreating(false)}
          onCreated={(m) => {
            setMinted(m)
            setCreating(false)
            reload()
          }}
        />
      )}
      {minted && <SecretDialog minted={minted} onClose={() => setMinted(null)} />}
      {selected && (
        <ConsumerDrawer
          consumer={selected}
          onClose={() => setSelected(null)}
          onChanged={reload}
        />
      )}
    </div>
  )
}

// --------------------------------------------------------------------------
function ConsumerRow({ consumer, onOpen }: { consumer: Consumer; onOpen: () => void }) {
  const s = STATUS[consumer.status] ?? STATUS.suspended
  return (
    <button
      type="button"
      onClick={onOpen}
      className="w-full rounded-xl border border-ink-900/[0.08] bg-paper p-3.5 text-left transition hover:border-pwc-logo-bright/50 hover:shadow-sm"
    >
      <div className="flex flex-wrap items-center gap-2">
        <Bot size={14} className="shrink-0 text-brand-600" />
        <span className="text-[12.5px] font-semibold text-ink-800">{consumer.name}</span>
        <Badge tone={s.tone}>{s.label}</Badge>
        <Chip variant="hollow">{consumer.kind.replace(/_/g, ' ')}</Chip>
        <span className="ml-auto flex items-center gap-3 text-[11px] text-ink-500">
          <span>{consumer.grants} grant{consumer.grants === 1 ? '' : 's'}</span>
          <span className={cx(consumer.live_tokens > 0 && 'text-ok')}>
            {consumer.live_tokens} live token{consumer.live_tokens === 1 ? '' : 's'}
          </span>
          <span>{consumer.calls_7d} calls / 7d</span>
        </span>
      </div>
      {consumer.description && (
        <p className="mt-1 line-clamp-1 text-[11.5px] text-ink-500">{consumer.description}</p>
      )}
      <div className="mt-1.5 flex flex-wrap items-center gap-2 text-[10.5px] text-ink-400">
        <code className="font-mono">{consumer.client_id}</code>
        {consumer.secret_hint && <span>secret {consumer.secret_hint}</span>}
        {consumer.status === 'pending_approval' && (
          <span className="text-warn">{s.why}</span>
        )}
        {consumer.disabled_reason && (
          <span className="text-danger">{consumer.disabled_reason}</span>
        )}
      </div>
    </button>
  )
}

// --------------------------------------------------------------------------
function RegisterDialog({
  onClose,
  onCreated,
}: {
  onClose: () => void
  onCreated: (m: { client_id: string; client_secret: string }) => void
}) {
  const [name, setName] = useState('')
  const [kind, setKind] = useState('agent')
  const [description, setDescription] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<HelixError | null>(null)

  async function submit() {
    setBusy(true)
    setError(null)
    try {
      onCreated((await api.registerConsumer({ name, kind, description })) as any)
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal title="Register an agent" onClose={onClose}>
      <p className="text-[11.5px] leading-relaxed text-ink-500">
        An ID card for a robot: client id and secret, created here rather than in a cloud
        portal. The agent needs one thing — outbound HTTPS to the Gateway — so it runs the same
        on a VM, on-prem, or a laptop.
      </p>

      <label className="mt-3 block">
        <span className="text-[11px] font-medium text-ink-600">Name</span>
        <input
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="invoice-workflow-agent"
          className="mt-1 w-full rounded-lg border border-ink-900/[0.10] bg-paper px-2.5 py-1.5 text-[12.5px] outline-none focus:border-brand-500"
        />
      </label>

      <label className="mt-2 block">
        <span className="text-[11px] font-medium text-ink-600">Kind</span>
        <select
          value={kind}
          onChange={(e) => setKind(e.target.value)}
          className="mt-1 w-full rounded-lg border border-ink-900/[0.10] bg-paper px-2.5 py-1.5 text-[12.5px] outline-none focus:border-brand-500"
        >
          {['agent', 'copilot', 'workflow', 'ide', 'bi_tool', 'service'].map((k) => (
            <option key={k} value={k}>
              {k.replace(/_/g, ' ')}
            </option>
          ))}
        </select>
      </label>

      <label className="mt-2 block">
        <span className="text-[11px] font-medium text-ink-600">
          What is it for? (read by whoever approves it)
        </span>
        <textarea
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          rows={2}
          placeholder="LangGraph invoice workflow. Needs approval limits and grades, never pay figures."
          className="mt-1 w-full rounded-lg border border-ink-900/[0.10] bg-paper p-2.5 text-[12px] outline-none focus:border-brand-500"
        />
      </label>

      {error && (
        <div className="mt-2">
          <ErrorNote error={error} />
        </div>
      )}

      <div className="mt-3 flex items-center gap-3">
        <button
          type="button"
          disabled={!name.trim() || busy}
          onClick={submit}
          className="btn-brand rounded-lg px-4 py-2 text-[12.5px] font-semibold disabled:opacity-50"
        >
          {busy ? 'Registering…' : 'Register'}
        </button>
        <span className="text-[11px] text-ink-500">
          Lands awaiting approval. Somebody other than you must approve it.
        </span>
      </div>
    </Modal>
  )
}

/** Shown once. There is no way back to this screen, and it says so. */
function SecretDialog({
  minted,
  onClose,
}: {
  minted: { client_id: string; client_secret: string }
  onClose: () => void
}) {
  const [copied, setCopied] = useState<string | null>(null)

  function copy(label: string, value: string) {
    navigator.clipboard?.writeText(value)
    setCopied(label)
    setTimeout(() => setCopied(null), 1600)
  }

  return (
    <Modal title="Store this secret now" onClose={onClose}>
      <div className="flex items-start gap-2 rounded-lg border border-[#B03E02]/30 bg-pwc-logo-bright/[0.06] p-3">
        <ShieldAlert size={15} className="mt-0.5 shrink-0 text-link" />
        <p className="text-[11.5px] leading-relaxed text-ink-700">
          This is the only time the secret is shown. It is stored as a hash, so there is no
          endpoint that can read it back — if it is lost, the only remedy is rotation.
        </p>
      </div>

      {[
        ['Client ID', minted.client_id],
        ['Client secret', minted.client_secret],
      ].map(([label, value]) => (
        <div key={label} className="mt-3">
          <div className="flex items-center justify-between">
            <span className="text-[11px] font-medium text-ink-600">{label}</span>
            <button
              type="button"
              onClick={() => copy(label, value)}
              className="flex items-center gap-1 text-[11px] text-link hover:underline"
            >
              {copied === label ? <CheckCircle2 size={11} /> : <Copy size={11} />}
              {copied === label ? 'Copied' : 'Copy'}
            </button>
          </div>
          <code className="mt-1 block break-all rounded-lg border border-ink-900/[0.10] bg-ink-900/[0.03] p-2.5 font-mono text-[11px] text-ink-700">
            {value}
          </code>
        </div>
      ))}

      <button
        type="button"
        onClick={onClose}
        className="btn-brand mt-4 w-full rounded-lg px-4 py-2 text-[12.5px] font-semibold"
      >
        I have stored the secret
      </button>
    </Modal>
  )
}

/** The Model Registry's chip, so the two catalogue pages read as one product.
 *
 * Pill-shaped and tinted, never solid. The scopes here used to be `chip-ink`
 * -- white on near-black, the strongest emphasis this palette has -- so seven
 * of them on one card outshouted the product name and the state beside them,
 * and "what it may do" visually outranked "is it even switched on". */
const GRANT_CHIP =
  'inline-flex whitespace-nowrap rounded-full px-2 py-0.5 text-[11px] font-medium'

//: The stored stage vocabulary is `dev | test | prod`; UAT is what the rest of
//: the product calls the middle one -- Operations, the release console, and
//: `connect/mcp_registry.py`, which has hard-coded "deployment_env": "UAT" all
//: along. A grant issued against a product the console calls UAT must not read
//: `test` here, or the two screens describe the same thing differently.
//:
//: Labelled, not renamed: a real domain value would reach the stage CHECK, the
//: grant-stage regex, the PEP's stage matching and the promotion guard.
const STAGE_LABEL: Record<string, string> = { dev: 'Dev', test: 'UAT', prod: 'Prod' }

/** Green for a grant that is live, amber for one still waiting on a person,
 *  grey for one that has been withdrawn or has run out. */
function grantStateClass(g: { state?: string }): string {
  const state = (g.state ?? '').toLowerCase()
  if (state === 'active') return 'bg-emerald-50 text-emerald-700 border border-emerald-200'
  if (state === 'pending_approval') return 'bg-amber-50 text-amber-700 border border-amber-200'
  return 'bg-gray-100 text-gray-600 border border-gray-200'
}

/** One field style, so the three inputs in the grant form line up. Three
 *  hand-written class strings drift by a pixel and the row looks broken. */
const FIELD =
  'w-full rounded-lg border border-ink-900/[0.12] bg-paper px-2.5 py-2 text-[12.5px] ' +
  'text-ink-800 outline-none transition focus:border-pwc-logo-bright/50 ' +
  'focus:ring-2 focus:ring-pwc-logo-bright/15'

// --------------------------------------------------------------------------
function ConsumerDrawer({
  consumer,
  onClose,
  onChanged,
}: {
  consumer: Consumer
  onClose: () => void
  onChanged: () => void
}) {
  const grants = useApi<any>(() => api.consumerGrants(consumer.id), [consumer.id])
  const usage = useApi<any>(() => api.consumerUsage(consumer.id), [consumer.id])
  // The vocabulary comes from the SERVER, deliberately. A list held here drifts
  // from the one the door enforces, and the drift shows up as a grant that
  // saves cleanly and is refused at call time.
  const vocab = useApi<any>(() => api.consumerScopes(), [])
  // `/operations/products`, not `/products` -- the latter is not a route. The
  // client carried a `productList` helper pointing at it that nothing had ever
  // called, so it 404'd the first time anything did.
  const products = useApi<any>(() => api.products(), [])
  const [draft, setDraft] = useState<{
    product_id: string
    stage: string
    scopes: string[]
    ttl_days: string
  }>({ product_id: '', stage: 'test', scopes: ['answer:read', 'search:read'], ttl_days: '' })
  const [justCreated, setJustCreated] =
    useState<{ product: string; state: string } | null>(null)
  // Which products this consumer can already read. Shown in the dropdown so
  // raising a second grant for the same product is a deliberate act rather
  // than an accident nobody notices until two grants disagree.
  const granted = new Set<string>(
    (grants.data?.grants ?? [])
      .filter((g: any) => g.state === 'active' || g.state === 'pending_approval')
      .map((g: any) => g.product_id),
  )
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<HelixError | null>(null)

  async function act(what: string, fn: () => Promise<unknown>) {
    setBusy(what)
    setError(null)
    try {
      await fn()
      grants.reload()
      onChanged()
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(null)
    }
  }

  const s = STATUS[consumer.status] ?? STATUS.suspended

  return (
    <div className="fixed inset-0 z-50 flex justify-end" role="dialog" aria-modal="true">
      <button aria-label="Close" onClick={onClose}
              className="absolute inset-0 bg-ink-900/30 backdrop-blur-[2px]" />
      <div className="relative flex h-full w-full max-w-[700px] flex-col overflow-y-auto border-l border-ink-900/[0.10] bg-paper shadow-2xl">
        <header className="sticky top-0 z-10 flex items-center gap-3 border-b border-ink-900/[0.08] bg-paper/95 px-5 py-3.5 backdrop-blur">
          <Bot size={16} className="text-brand-600" />
          <div>
            <div className="text-[13px] font-semibold text-ink-800">{consumer.name}</div>
            <div className="font-mono text-[10.5px] text-ink-400">{consumer.client_id}</div>
          </div>
          <Badge tone={s.tone} className="ml-auto">{s.label}</Badge>
          <button onClick={onClose}
                  className="rounded-md p-1.5 text-ink-400 hover:bg-ink-900/[0.05]">
            <X size={16} />
          </button>
        </header>

        <div className="space-y-5 p-5">
          <p className="text-[11.5px] leading-relaxed text-ink-500">{s.why}</p>
          {error && <ErrorNote error={error} />}

          <div className="flex flex-wrap gap-2">
            {consumer.status === 'pending_approval' && (
              <button
                type="button"
                onClick={() => act('approve', () => api.approveConsumer(consumer.id))}
                disabled={busy !== null}
                className="btn-brand rounded-lg px-3.5 py-1.5 text-[12px] font-semibold disabled:opacity-50"
              >
                {busy === 'approve' ? 'Approving…' : 'Approve'}
              </button>
            )}
            <button
              type="button"
              onClick={() => act('rotate', () => api.rotateConsumerSecret(consumer.id))}
              disabled={busy !== null || consumer.status === 'revoked'}
              className="inline-flex items-center gap-1.5 rounded-lg border border-ink-900/[0.14] px-3 py-1.5 text-[12px] font-medium text-ink-700 transition hover:border-brand-500 disabled:opacity-50"
            >
              <RefreshCw size={12} /> Rotate secret
            </button>
            {consumer.status !== 'revoked' && (
              <button
                type="button"
                onClick={() =>
                  act('revoke', () =>
                    api.revokeConsumer(consumer.id, { reason: 'Revoked from the console' }),
                  )
                }
                disabled={busy !== null}
                className="inline-flex items-center gap-1.5 rounded-lg border border-danger/30 px-3 py-1.5 text-[12px] font-medium text-danger transition hover:bg-danger/[0.06] disabled:opacity-50"
              >
                <Ban size={12} /> Revoke
              </button>
            )}
          </div>
          {/* Said before the click, not after. */}
          <p className="-mt-3 text-[10.5px] leading-snug text-ink-400">
            Rotating issues a new secret and leaves live tokens working until they expire —
            it is hygiene. Revoking kills the account <em>and</em> every live token in the same
            transaction.
          </p>

          {/* ---- grants ---- */}
          <section>
            <GlassHeading
              title="What it may read"
              icon={<Shield size={14} />}
              sub="Publishing put a product on the shelf. A grant is what lets this consumer read it."
            />
            {grants.error && <ErrorNote error={grants.error} />}
            {(grants.data?.grants ?? []).length === 0 ? (
              <p className="text-[12px] text-ink-500">
                No grants. With none, this consumer cannot obtain a token that carries any
                scope at all.
              </p>
            ) : (
              <div className="space-y-2">
                {grants.data.grants.map((g: any) => (
                  <div
                    key={g.id}
                    className="rounded-xl border border-ink-900/[0.08] bg-paper p-3.5 shadow-card-soft"
                  >
                    <div className="flex flex-wrap items-center gap-2">
                      <span className={`${GRANT_CHIP} ${grantStateClass(g)}`}>
                        {(g.state ?? '').replace(/_/g, ' ')}
                      </span>
                      <span className="text-[13px] font-medium text-ink-800">
                        {g.product_name ?? g.product_id}
                      </span>
                      <span className={`${GRANT_CHIP} bg-blue-50 uppercase text-blue-700`}>
                        {STAGE_LABEL[g.stage] ?? g.stage}
                      </span>
                      {g.quota_per_day && (
                        <span className={`${GRANT_CHIP} bg-gray-100 text-gray-600`}>
                          {g.quota_per_day}/day
                        </span>
                      )}
                      {g.qps_cap && (
                        <span className={`${GRANT_CHIP} bg-gray-100 text-gray-600`}>
                          {g.qps_cap}/s burst
                        </span>
                      )}
                    </div>

                    {/* Scopes read as data, not as a warning. They were solid
                      * black chips, which in this palette is the strongest
                      * emphasis available -- so seven of them shouted louder
                      * than the product name and the state beside them, and
                      * "what it may do" outranked "is it even on". */}
                    <div className="mt-2 flex flex-wrap gap-1">
                      {(g.scopes ?? []).map((sc: string) => (
                        <span
                          key={sc}
                          className={`${GRANT_CHIP} bg-gray-100 font-mono text-gray-700`}
                        >
                          {sc}
                        </span>
                      ))}
                    </div>

                    {Object.keys(g.masking_policy ?? {}).length > 0 && (
                      <p className="mt-2 text-[11px] text-ink-500">
                        Policy: reads up to{' '}
                        <strong>{g.masking_policy.max_sensitivity ?? 'internal'}</strong>
                        {g.masking_policy.fields &&
                          `, ${Object.keys(g.masking_policy.fields).length} field rule(s)`}
                      </p>
                    )}
                    {(g.row_filters ?? []).length > 0 && (
                      <p className="mt-0.5 text-[11px] text-ink-500">
                        Rows limited to{' '}
                        {g.row_filters
                          .map((f: any) => `${f.field} ${f.op ?? '='} ${f.value}`)
                          .join(', ')}
                      </p>
                    )}

                    <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-ink-900/[0.06] pt-2.5">
                      {g.state === 'pending_approval' && (
                        <button
                          type="button"
                          onClick={() => act(`ga-${g.id}`, () => api.approveGrant(g.id))}
                          className="rounded-lg bg-pwc-logo-bright px-3 py-1.5 text-[11.5px] font-semibold text-white transition hover:opacity-90"
                        >
                          {busy === `ga-${g.id}` ? 'Approving…' : 'Approve grant'}
                        </button>
                      )}
                      {g.state === 'active' && (
                        <button
                          type="button"
                          onClick={() =>
                            act(`gr-${g.id}`, () =>
                              api.revokeGrant(g.id, { reason: 'Revoked from the console' }),
                            )
                          }
                          className="rounded-lg border border-danger/25 px-3 py-1.5 text-[11.5px] font-medium text-danger transition hover:bg-danger/[0.06]"
                        >
                          {busy === `gr-${g.id}` ? 'Revoking…' : 'Revoke'}
                        </button>
                      )}
                      {g.expires_at && (
                        <span className="ml-auto flex items-center gap-1 text-[11px] text-ink-400">
                          <Clock size={11} /> expires {g.expires_at.slice(0, 10)}
                        </span>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            )}

            {/* ---- issue a grant ----
              * The step that had no UI. The route existed, the scope
              * vocabulary was published "so the grant form offers exactly what
              * the door enforces", and Approve/Revoke were both built -- so a
              * grant could be approved and revoked from this console and never
              * created in it. The only way to reach a working consumer was an
              * HTTP call by hand, which is not a flow, and the page said "No
              * grants" without saying how to fix that. */}
            <div className="mt-3 rounded-xl border border-ink-900/[0.08] bg-ink-900/[0.02] p-3.5">
              <p className="mb-2.5 text-[12.5px] font-medium text-ink-800">Issue a grant</p>
              {products.error && <ErrorNote error={products.error} />}

              <div className="grid gap-2.5 sm:grid-cols-2">
                <label className="block">
                  <span className="mb-1 block text-[11px] font-medium text-ink-500">
                    Product
                  </span>
                  <select
                    value={draft.product_id}
                    onChange={(e) => setDraft({ ...draft, product_id: e.target.value })}
                    className={FIELD}
                  >
                    <option value="">Select a context product…</option>
                    {/* RELEASED PRODUCTS ONLY — stage uat or prod.
                      *
                      * A Draft or Dev product has no frozen version: Dev is the
                      * Lake curated in place, so its meaning moves under the
                      * consumer between two calls, there is nothing to roll back
                      * to and nothing a certificate could attest to. Listing them
                      * offered a grant that the stage picker (UAT/Prod) could not
                      * legally complete, so the form could only be filled in and
                      * refused. Release the product first; the Playground is how
                      * it is exercised before that. */}
                    {(products.data?.products ?? [])
                      .filter((pr: any) => pr.stage === 'uat' || pr.stage === 'prod')
                      .map((pr: any) => (
                        <option key={pr.id} value={pr.id}>
                          {pr.name}
                          {pr.lake ? ` · ${pr.lake}` : ''}
                          {pr.stage_label ? ` · ${pr.stage_label}` : ''}
                          {granted.has(pr.id) ? ' — already granted' : ''}
                        </option>
                      ))}
                  </select>
                </label>
                <label className="block">
                  <span className="mb-1 block text-[11px] font-medium text-ink-500">
                    Stage
                  </span>
                  <select
                    value={draft.stage}
                    onChange={(e) => setDraft({ ...draft, stage: e.target.value })}
                    className={FIELD}
                  >
                    {/* UAT and Prod only. Dev is the Lake curated in place --
                        nothing is frozen there, so a Dev grant points at meaning
                        that can change under the consumer between two calls. The
                        server refuses it too; offering it here only produced a
                        422 after the form was filled in. */}
                    {['test', 'prod'].map((st) => (
                      <option key={st} value={st}>
                        {STAGE_LABEL[st] ?? st}
                        {vocab.data?.default_ttl_days?.[st]
                          ? ` — expires in ${vocab.data.default_ttl_days[st]} days by default`
                          : ''}
                      </option>
                    ))}
                  </select>
                </label>
              </div>

              <div className="mt-2.5">
                <div className="mb-1.5 flex items-center justify-between gap-2">
                  <span className="text-[11px] font-medium text-ink-500">
                    Scopes — what it may do, not merely which product it may touch
                  </span>
                  {/* FULL ACCESS SELECTS EVERY SCOPE. It does not leave them empty.
                    *
                    * The Playground's grant writes no scopes at all and still
                    * works, because the Playground asks server-side through
                    * `as_consumer_id` and never mints a token. A token's scopes
                    * are the UNION of its grants' scopes, so a scope-less grant
                    * contributes nothing and the consumer is refused everything
                    * over MCP. Copying that shape here would look like "no
                    * restrictions" and be the exact opposite.
                    *
                    * Every scope named explicitly also means the grant reads as
                    * what it is, months later, to somebody auditing it. */}
                  <button
                    type="button"
                    onClick={() =>
                      setDraft({
                        ...draft,
                        scopes:
                          draft.scopes.length === (vocab.data?.scopes ?? []).length
                            ? []
                            : (vocab.data?.scopes ?? []).map((sc: any) => sc.key),
                      })
                    }
                    className="shrink-0 rounded-full border border-ink-900/[0.12] bg-paper px-2.5 py-1 text-[11px] font-medium text-ink-600 transition hover:border-ink-900/25"
                  >
                    {draft.scopes.length === (vocab.data?.scopes ?? []).length
                      ? 'Clear all'
                      : 'Full access'}
                  </button>
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {(vocab.data?.scopes ?? []).map((sc: any) => {
                    const on = draft.scopes.includes(sc.key)
                    return (
                      <button
                        key={sc.key}
                        type="button"
                        title={sc.detail}
                        onClick={() =>
                          setDraft({
                            ...draft,
                            scopes: on
                              ? draft.scopes.filter((k) => k !== sc.key)
                              : [...draft.scopes, sc.key],
                          })
                        }
                        className={cx(
                          'rounded-full border px-2.5 py-1 text-[11px] font-medium transition',
                          on
                            ? 'border-pwc-logo-bright/35 bg-pwc-logo-bright/10 text-pwc-logo-bright'
                            : 'border-ink-900/[0.12] bg-paper text-ink-500 hover:border-ink-900/25',
                        )}
                      >
                        {sc.label}
                      </button>
                    )
                  })}
                </div>
              </div>

              <div className="mt-2.5 flex flex-wrap items-end gap-2.5">
                <label className="block sm:w-52">
                  <span className="mb-1 block text-[11px] font-medium text-ink-500">
                    Expires in (days)
                  </span>
                  <input
                    type="number"
                    min={1}
                    placeholder="stage default"
                    value={draft.ttl_days}
                    onChange={(e) => setDraft({ ...draft, ttl_days: e.target.value })}
                    className={FIELD}
                  />
                </label>
                <button
                  type="button"
                  disabled={
                    !draft.product_id || draft.scopes.length === 0 || busy === 'new-grant'
                  }
                  onClick={() =>
                    act('new-grant', async () => {
                      const created = await api.requestConsumerGrant(consumer.id, {
                        product_id: draft.product_id,
                        stage: draft.stage,
                        scopes: draft.scopes,
                        ttl_days: draft.ttl_days ? Number(draft.ttl_days) : null,
                      })
                      // THE SELECTION IS KEPT, deliberately. Clearing it read as
                      // "nothing was saved" to somebody who had just watched a
                      // grant appear -- the form emptying itself is the only
                      // feedback they got, and it is the same thing a failed
                      // submit would look like. The dropdown now marks what is
                      // already granted instead, which says more and destroys
                      // nothing.
                      setJustCreated({
                        product:
                          (products.data?.products ?? []).find(
                            (p: any) => p.id === draft.product_id,
                          )?.name ?? 'the product',
                        state: created?.state ?? 'pending_approval',
                      })
                    })
                  }
                  className="rounded-lg bg-pwc-logo-bright px-3.5 py-2 text-[11.5px] font-semibold text-white transition hover:opacity-90 disabled:opacity-40"
                >
                  {busy === 'new-grant' ? 'Raising…' : 'Raise grant'}
                </button>
              </div>

              {/* The server decides, and this only reports it. Hard-coding
                * "it lands pending approval" was already a promise the backend
                * no longer keeps for a super administrator, and a form that
                * mis-describes what its own button did is worse than one that
                * says nothing. */}
              {justCreated ? (
                <p className="mt-2.5 rounded-lg border border-emerald-200 bg-emerald-50 px-2.5 py-2 text-[11.5px] text-emerald-800">
                  {justCreated.state === 'active' ? (
                    <>
                      <strong>{justCreated.product}</strong> is granted and{' '}
                      <strong>active</strong> — raised under super-administrator authority
                      and recorded in the ledger as raised and approved by you. It is listed
                      above.
                    </>
                  ) : (
                    <>
                      <strong>{justCreated.product}</strong> is raised and{' '}
                      <strong>pending approval</strong>. Approve it above to make it live.
                    </>
                  )}
                </p>
              ) : (
                <p className="mt-2.5 text-[11px] text-ink-500">
                  Sharing is its own gate. Between two administrators a grant lands{' '}
                  <strong>pending approval</strong> and the second one approves it above; a
                  super administrator's own is active on arrival.
                </p>
              )}
            </div>
          </section>

          {/* ---- usage ---- */}
          <section>
            <GlassHeading
              title="What it actually did"
              icon={<Activity size={14} />}
              sub="Every call identified, scoped and metered — so usage, anomalies and billing need no new instrumentation."
            />
            {(usage.data?.summary ?? []).length === 0 ? (
              <p className="text-[12px] text-ink-500">No calls in the window.</p>
            ) : (
              <div className="overflow-x-auto rounded-lg border border-ink-900/[0.08]">
                <table className="w-full text-left text-[11.5px]">
                  <thead className="bg-ink-900/[0.03] text-ink-500">
                    <tr>
                      <th className="px-3 py-1.5 font-medium">Operation</th>
                      <th className="px-3 py-1.5 font-medium">Outcome</th>
                      <th className="px-3 py-1.5 text-right font-medium">Calls</th>
                      <th className="px-3 py-1.5 text-right font-medium">p50 ms</th>
                      <th className="px-3 py-1.5 text-right font-medium">Votes</th>
                    </tr>
                  </thead>
                  <tbody>
                    {usage.data.summary.map((r: any, i: number) => (
                      <tr key={i} className="border-t border-ink-900/[0.06]">
                        <td className="px-3 py-1.5 text-ink-700">{r.operation}</td>
                        <td className="px-3 py-1.5">
                          <Chip variant={r.outcome === 'answer' ? 'ink' : 'hollow'}>
                            {r.outcome.replace(/_/g, ' ')}
                          </Chip>
                        </td>
                        <td className="px-3 py-1.5 text-right tabular-nums text-ink-700">
                          {r.count}
                        </td>
                        <td className="px-3 py-1.5 text-right tabular-nums text-ink-500">
                          {r.avg_latency_ms ?? '—'}
                        </td>
                        <td className="px-3 py-1.5 text-right text-ink-500">
                          {r.up || r.down ? `${r.up}↑ ${r.down}↓` : '—'}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </div>
      </div>
    </div>
  )
}

function Modal({
  title,
  children,
  onClose,
}: {
  title: string
  children: React.ReactNode
  onClose: () => void
}) {
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4" role="dialog" aria-modal="true">
      <button aria-label="Close" onClick={onClose}
              className="absolute inset-0 bg-ink-900/40 backdrop-blur-[2px]" />
      <div className="relative w-full max-w-[520px] rounded-xl border border-ink-900/[0.10] bg-paper p-5 shadow-2xl">
        <div className="flex items-center gap-2 pb-1">
          <KeyRound size={15} className="text-brand-600" />
          <h2 className="text-[13.5px] font-semibold text-ink-800">{title}</h2>
          <button onClick={onClose}
                  className="ml-auto rounded-md p-1 text-ink-400 hover:bg-ink-900/[0.05]">
            <X size={15} />
          </button>
        </div>
        {children}
      </div>
    </div>
  )
}

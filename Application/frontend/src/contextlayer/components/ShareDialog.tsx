/**
 * Share a Context Product over MCP, from the product's own row.
 *
 * **The secret exists here and nowhere else.** It is returned once by the
 * create call, stored only as a hash, and no endpoint can read it back — so
 * this dialog is the one moment it can be copied. Everything else on this
 * screen is recoverable; that field is not, and it says so.
 *
 * **It also says the credential does not work yet.** A share is inert until
 * somebody other than the person who raised it approves it. Handing over
 * working-looking credentials without that sentence guarantees a first failed
 * call that reads as a platform bug rather than a gate doing its job.
 *
 * The connection block is NOT assembled here. It comes from the server, from
 * the same generator the consumer-facing `/client-config` uses — a second copy
 * would drift, and the drift surfaces as an integration pointed at the wrong
 * endpoint rather than as anything that looks like a bug.
 */
import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { Check, Copy, KeyRound, RefreshCw, Share2, ShieldAlert, Trash2 } from 'lucide-react'

import { api } from '../lib/api'
import { Badge, Loading, cx, type HelixErrorShape } from './ui'

/** The lifetimes the server allows, from the share list (`grant_expiry` enforces them). */
type TtlLimits = { default: Record<string, number>; max: Record<string, number> } | null
/** `choice` is "default", a number of days, "custom" (then `days`) or "never". */
type ExpiryChoice = { choice: string; days: string }
const DEFAULT_EXPIRY: ExpiryChoice = { choice: 'default', days: '' }

function limits(ttl: TtlLimits, stage: string) {
  return {
    dflt: ttl?.default?.[stage] ?? (stage === 'prod' ? 365 : 14),
    max: ttl?.max?.[stage] ?? (stage === 'prod' ? 730 : 365),
  }
}

/** What the API takes for a choice, or null while a custom number is not a whole number within the limit. */
function expiryBody(c: ExpiryChoice, max: number): { ttl_days?: number; never_expires?: boolean } | null {
  if (c.choice === 'default') return {}
  if (c.choice === 'never') return { never_expires: true }
  const n = Number(c.choice === 'custom' ? c.days : c.choice)
  return Number.isInteger(n) && n >= 1 && n <= max ? { ttl_days: n } : null
}

const fmtDate = (iso: string) =>
  new Date(iso).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' })

/** How long the credential works: the stage's default, a preset, a number of days, or never. */
function ExpiryPicker({
  stage, ttl, value, onChange,
}: { stage: string; ttl: TtlLimits; value: ExpiryChoice; onChange: (v: ExpiryChoice) => void }) {
  const { dflt, max } = limits(ttl, stage)
  const presets = [7, 30, 90, 180, 365, 730].filter((d) => d <= max && d !== dflt)
  return (
    <div className="flex flex-col gap-1">
      <label className="text-[11.5px] font-medium text-ink-600">Expires</label>
      <div className="flex gap-2">
        <select
          value={value.choice}
          onChange={(e) => onChange({ ...value, choice: e.target.value })}
          className="field-input !py-1.5 text-[12.5px]"
        >
          <option value="default">{dflt} days from now (default)</option>
          {presets.map((d) => (
            <option key={d} value={String(d)}>{d} days from now</option>
          ))}
          <option value="custom">Custom number of days…</option>
          <option value="never">Never expires</option>
        </select>
        {value.choice === 'custom' && (
          <input
            type="number"
            min={1}
            max={max}
            value={value.days}
            onChange={(e) => onChange({ ...value, days: e.target.value })}
            placeholder={`1–${max}`}
            className="field-input !py-1.5 w-24 text-[12.5px]"
          />
        )}
      </div>
      {value.choice === 'never' && (
        <span className="text-[11px] text-warn-700">Works until someone revokes it.</span>
      )}
    </div>
  )
}

function CopyField({ label, value, mono = true }: { label: string; value: string; mono?: boolean }) {
  const [done, setDone] = useState(false)
  return (
    <div>
      <div className="text-[10.5px] font-semibold uppercase tracking-[0.1em] text-ink-500">
        {label}
      </div>
      <div className="mt-1 flex items-center gap-2">
        <code
          className={cx(
            'min-w-0 flex-1 truncate rounded-lg bg-ink-900/[0.04] px-2.5 py-1.5 text-[11.5px] text-ink-800',
            mono && 'font-mono',
          )}
        >
          {value}
        </code>
        <button
          type="button"
          onClick={() => {
            void navigator.clipboard?.writeText(value)
            setDone(true)
            setTimeout(() => setDone(false), 1400)
          }}
          className="shrink-0 rounded-lg border border-ink-900/[0.12] p-1.5 text-ink-600 hover:bg-ink-900/[0.04]"
          title={`Copy ${label.toLowerCase()}`}
        >
          {done ? <Check size={13} className="text-emerald-600" /> : <Copy size={13} />}
        </button>
      </div>
    </div>
  )
}

type Created = {
  share_id: string
  client_id: string
  client_secret: string
  name: string
  state: string
  /** ISO-8601. The date the dialog prints beside the credential — and the
   *  reason the server no longer sends a sentence about expiry. Null: never expires. */
  expires_at: string | null
  warning: string
  connection: any
}

export function ShareDialog({
  productId,
  productName,
  stage,
  version,
  onClose,
}: {
  productId: string
  productName: string
  stage: 'uat' | 'prod'
  version?: string | null
  onClose: () => void
}) {
  const [shares, setShares] = useState<any[] | null>(null)
  // THE SERVER'S ERROR, not a string made from it. Helix errors carry a code
  // and a remediation, and `ErrorNote` renders both — flattening to
  // `e.message` throws away the sentence that says what to do next.
  const [err, setErr] = useState<HelixErrorShape | null>(null)
  const [busy, setBusy] = useState(false)
  const [created, setCreated] = useState<Created | null>(null)
  const [tab, setTab] = useState<'agentcore' | 'claude' | 'curl'>('agentcore')
  // NAMED, because two credentials for one product used to arrive spelled
  // identically. Blank means "let the server number one"; a name that is
  // already taken comes back 409 and lands on this field.
  const [name, setName] = useState('')
  const [nameErr, setNameErr] = useState<string | null>(null)
  const [ttl, setTtl] = useState<TtlLimits>(null)
  const [expiry, setExpiry] = useState<ExpiryChoice>(DEFAULT_EXPIRY)
  // The share being renewed, and the expiry picked for it.
  const [renewing, setRenewing] = useState<string | null>(null)
  const [renewExpiry, setRenewExpiry] = useState<ExpiryChoice>(DEFAULT_EXPIRY)

  async function load() {
    try {
      const r = await api.shares(productId, stage)
      setShares(r.shares ?? [])
      setTtl(r.ttl_days ?? null)
    } catch (e: any) {
      setErr(e)
      setShares([])
    }
  }
  useEffect(() => {
    void load()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [productId, stage])

  function badDays(s: string) {
    setErr({ code: 'consumption.bad_expiry', message: `Enter a whole number of days from 1 to ${limits(ttl, s).max}.` })
  }

  async function create() {
    const lifetime = expiryBody(expiry, limits(ttl, stage).max)
    if (!lifetime) return badDays(stage)
    setBusy(true)
    setErr(null)
    try {
      // NO SCOPES. The server grants the whole governed surface -- a field that
      // asked an operator to decide something the product already answers.
      const r = await api.createShare(productId, {
        stage, ...lifetime, ...(name.trim() ? { name: name.trim() } : {}),
      })
      setCreated(r)
      await load()
    } catch (e: any) {
      // A NAME CLASH BELONGS ON THE NAME FIELD, not in the dialog's error
      // banner -- the banner says what went wrong without saying where, and
      // this form has exactly one thing the operator can change.
      const code = e?.error?.code ?? e?.code
      if (code === 'consumption.name_taken' || e?.status === 409) {
        setNameErr(e?.error?.message ?? e?.message ?? 'That name is already taken.')
      } else {
        setErr(e)
      }
    } finally {
      setBusy(false)
    }
  }

  async function revoke(id: string) {
    setBusy(true)
    try {
      await api.revokeShare(id)
      await load()
    } catch (e: any) {
      setErr(e)
    } finally {
      setBusy(false)
    }
  }

  async function renew(id: string, shareStage: string) {
    const lifetime = expiryBody(renewExpiry, limits(ttl, shareStage).max)
    if (!lifetime) return badDays(shareStage)
    setBusy(true)
    setErr(null)
    try {
      await api.renewShare(id, lifetime)
      setRenewing(null)
      await load()
    } catch (e: any) {
      setErr(e)
    } finally {
      setBusy(false)
    }
  }

  // ESCAPE CLOSES, like the backdrop. Both were once held while a fresh secret
  // was still uncopied, with a line beside Done explaining why; the line is
  // gone and the hold went with it. A dialog that silently refuses to close is
  // a bug report, not a safeguard — and the warning banner above already
  // carries the point, where somebody about to lose the secret is looking.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  const conn = created?.connection
  const base: string | undefined = conn?.claude_code?.config?.mcpServers?.helix?.url
  const gateway = base ? base.replace(/\/v2\/mcp\/.*$/, '') : ''

  // A PORTAL TO <body>, not just `position: fixed`.
  //
  // `fixed` is contained by any ancestor carrying a transform, filter or
  // will-change — the shell's animation utilities supply one — so the overlay
  // positioned against the scrolled CONTENT rather than the viewport. On a
  // short Prod list nobody noticed; on a long one the dialog opened with its
  // header above the top of the screen, and the secret with it.
  //
  // Rendering into <body> removes every ancestor from the question, so the card
  // centres on the viewport at any scroll position.
  return createPortal(
    <div
      // `onMouseDown`, not `onClick`: selecting text inside the card and
      // releasing outside it fires a click on the backdrop, which would
      // close the dialog the moment somebody tried to highlight a secret.
      onMouseDown={() => onClose()}
      className="fixed inset-0 z-50 flex items-center justify-center bg-ink-900/40 p-4"
    >
      {/* A COLUMN, NOT A SCROLLING BLOCK. The card scrolled as one piece, so a
          long snippet pushed the one thing that cannot be recovered — the
          secret — off the top of the screen. Now the header is fixed and only
          the middle moves. */}
      <div
        onMouseDown={(e) => e.stopPropagation()}
        className="flex max-h-[82vh] w-full max-w-lg flex-col rounded-2xl bg-paper shadow-xl"
      >
        <div className="flex items-start gap-2 border-b border-ink-900/[0.07] px-4 py-3">
          <Share2 size={16} className="mt-0.5 shrink-0 text-ink-500" />
          <div className="min-w-0 flex-1">
            <div className="text-[14px] font-semibold text-ink-900">
              Share “{productName}” over MCP
            </div>

          </div>
          <Badge tone={stage === 'prod' ? 'info' : 'warn'}>{stage.toUpperCase()}</Badge>
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto px-4 py-3">
        {/* THE SENTENCE, NOT THE ENUM. `ErrorNote` leads with
            RECONCILIATION.INVALID_ACTION and its reason code — the same string
            shouted twice — above the line that actually says what to do. In a
            dialog this small that is most of the box, and none of it is for the
            reader. The correlation id is kept as a title so support can still
            ask for it. */}
        {err && (
          <div
            title={(err as any)?.correlation_id ?? undefined}
            className="mb-3 rounded-xl border border-danger/25 bg-danger/[0.05] px-3 py-2"
          >
            <div className="text-[12px] font-medium text-ink-900">
              {(err as any)?.message ?? 'That did not work.'}
            </div>
            {(err as any)?.remediation && (
              <div className="mt-0.5 text-[11.5px] leading-relaxed text-ink-600">
                {(err as any).remediation}
              </div>
            )}
          </div>
        )}

        {/* ------------------------------------------------------------------
            THE CREDENTIAL, once. Rendered instead of the form rather than
            beneath it: a secret shown next to a "create another" button is a
            secret somebody scrolls past.
        ------------------------------------------------------------------- */}
        {created ? (
          <div className="mt-4 space-y-3">
            <div className="rounded-xl border border-amber-500/30 bg-amber-500/[0.06] p-3">
              <div className="flex items-start gap-2">
                <ShieldAlert size={14} className="mt-0.5 shrink-0 text-amber-700" />
                {/* ONE LINE. The expiry moved to the credential block below,
                    where it sits next to the thing it expires; the rest --
                    rotate-if-lost, works-immediately, revoke-to-disable -- is
                    either assumable now or discoverable later, and none of it
                    was worth pushing the secret itself off the screen. */}
                <div className="min-w-0 text-[11.5px] font-semibold leading-relaxed text-ink-900">
                  {created.warning}
                </div>
              </div>
            </div>

            <div className="space-y-2.5 rounded-xl border border-ink-900/[0.08] p-3">
              {/* THE GATEWAY URL IS NOT SHOWN FOR AGENT BUILDER. It knows where
                  Helix is — one deployment, one address, set once as
                  MCP_SERVICE_HELIX_GATEWAY_URL — so printing it here would ask
                  an operator to carry a value the destination already has, and
                  it is the one field they cannot verify: a wrong host comes
                  back as "those credentials are invalid". An external client
                  genuinely does need it, so the other two tabs still show it. */}
              {tab !== 'agentcore' && <CopyField label="Gateway URL" value={gateway} />}
              <CopyField label="Client ID" value={created.client_id} />
              <CopyField label="Client secret" value={created.client_secret} />
              {/* THE TWO FACTS A PERSON CANNOT GUESS, as metadata rather than
                  as sentences: when this stops working, and what it reads. */}
              <div className="pt-0.5 text-[11px] text-ink-500">
                {created.expires_at ? <>Expires {fmtDate(created.expires_at)}</> : <>Never expires</>}
                {conn?.binding?.product_version && (
                  <> · reads {conn.binding.product_version}</>
                )}
              </div>
            </div>

            <div className="flex gap-1.5">
              {([
                ['agentcore', 'Agent Fabric'],
                ['claude', 'Claude Code'],
                ['curl', 'cURL'],
              ] as const).map(([k, label]) => (
                <button
                  key={k}
                  type="button"
                  onClick={() => setTab(k)}
                  className={cx(
                    'rounded-lg px-2.5 py-1 text-[11.5px] font-medium',
                    tab === k
                      ? 'bg-ink-900 text-white'
                      : 'border border-ink-900/[0.12] text-ink-600 hover:bg-ink-900/[0.04]',
                  )}
                >
                  {label}
                </button>
              ))}
            </div>

            {/* AGENT FABRIC IS THE POINT OF THIS DIALOG. Its Register MCP
                Server form already has a "Helix Context Product" transport
                that asks for exactly these values and derives the gateway, the
                URL, the name and the tool list from them — so the instruction
                is "paste these", not a config blob to hand-edit.

                STEPS, NOT A PARAGRAPH: the same three actions, but countable,
                so somebody following them can see where they are. The closing
                sentence — "the gateway, the endpoint, the server name and the
                tool list are all resolved there; nothing else is typed" — is
                gone, because a form with no such fields demonstrates that
                better than a sentence claiming it does. */}
            {tab === 'agentcore' && (
              <ol className="list-decimal space-y-1 rounded-xl border border-ink-900/[0.08] bg-ink-900/[0.02] py-2.5 pl-7 pr-3 text-[11.5px] leading-relaxed text-ink-700">
                <li>Open <b>Register MCP server</b></li>
                <li>Transport: <b>Helix Context Product</b></li>
                <li>Paste both values, then pick “{productName}”</li>
              </ol>
            )}
            {tab === 'claude' && (
              <div className="space-y-2">
                {/* THE CLIENT AUTHENTICATES ITSELF. Helix answers a 401 with
                    `WWW-Authenticate: … resource_metadata=…`, so a standards-
                    aware client finds the token endpoint, runs
                    client_credentials and keeps the token in the OS keychain.
                    The config carries no token because it should not. */}
                <p className="text-[11.5px] leading-relaxed text-ink-600">
                  {conn?.claude_code?.note}
                </p>
                <pre className="max-h-44 overflow-auto rounded-xl border border-ink-900/[0.07] bg-paper-50 p-2.5 font-mono text-[10.5px] leading-relaxed text-ink-700">
                  {JSON.stringify(conn?.claude_code?.config ?? {}, null, 2)}
                </pre>
                {/* AND THE MANUAL WAY, because somebody's client will not do
                    OAuth — and if we leave that undocumented they invent it,
                    usually by putting the token in the file. */}
                {conn?.claude_code?.manual_token && (
                  <details className="rounded-xl border border-ink-900/[0.07] px-2.5 py-1.5">
                    <summary className="cursor-pointer text-[11.5px] text-ink-600">
                      Generate bearer token
                    </summary>
                    <p className="mt-1.5 text-[11px] leading-relaxed text-ink-500">
                      {conn.claude_code.manual_note}
                    </p>
                    <pre className="mt-1.5 max-h-32 overflow-auto rounded-lg bg-paper-50 p-2 font-mono text-[10.5px] leading-relaxed text-ink-700">
                      {conn.claude_code.manual_token}
                    </pre>
                  </details>
                )}
              </div>
            )}
            {tab === 'curl' && (
              <pre className="max-h-44 overflow-auto rounded-xl border border-ink-900/[0.07] bg-paper-50 p-2.5 font-mono text-[10.5px] leading-relaxed text-ink-700">
                {conn?.curl?.snippet ?? ''}
              </pre>
            )}

            {/* SHOWN ONLY WHEN IT WARNS. This note has two forms. Pinned, it
                says "answers come from v1, frozen" — which the stage badge and
                the `reads v1` line above already state twice. Unpinned, it says
                the grant follows whatever is released and its answers WILL
                change, which is the one thing a reader must not miss. Hiding it
                wholesale would have deleted a real caution along with the
                reassurance. */}
            {conn?.binding?.note && !conn?.binding?.pinned && (
              <p className="text-[11px] leading-relaxed text-warn-700">{conn.binding.note}</p>
            )}

            <div className="flex items-center justify-end gap-3 pt-1">
              <button
                type="button"
                onClick={() => setCreated(null)}
                className="btn btn-brand !px-3 !py-1.5 !text-[12px]"
              >
                Done
              </button>
            </div>
          </div>
        ) : (
          <div className="mt-4 space-y-3">
            <p className="text-[12px] leading-relaxed text-ink-600">
              An agent reads this product through a credential you issue here.
              <br />
              It&rsquo;s locked to{' '}
              {version ? (
                <>
                  <b>{version}</b>, the version now serving <b>{stage.toUpperCase()}</b>
                </>
              ) : (
                <>the version now serving <b>{stage.toUpperCase()}</b></>
              )}
              ; later releases don&rsquo;t move it.
            </p>
            {/* THE ACTION LEADS, the way out follows. Cancel sat first, which
                puts the button nobody came for where the eye lands.

                NAMED FOR WHAT IT PRODUCES: "Create share" described a record;
                what comes back is a client id and a secret the reader has one
                chance to copy. Brand colour via the house `btn-brand`, not a
                hand-rolled orange. */}
            <div className="mb-3 flex flex-col gap-1">
              <label className="text-[11.5px] font-medium text-ink-600">
                Credential name
              </label>
              <input
                value={name}
                onChange={(e) => { setName(e.target.value); setNameErr(null) }}
                placeholder="Leave blank to number one automatically"
                className={cx(
                  'field-input !py-1.5 text-[12.5px]',
                  nameErr && '!border-danger',
                )}
              />
              {nameErr && (
                <span className="text-[11.5px] font-medium text-danger">{nameErr}</span>
              )}
            </div>
            <div className="mb-3">
              <ExpiryPicker stage={stage} ttl={ttl} value={expiry} onChange={setExpiry} />
            </div>

            <div className="flex justify-end gap-2">
              <button
                type="button"
                disabled={busy}
                onClick={() => void create()}
                className="btn btn-brand !px-3 !py-1.5 !text-[12px] disabled:opacity-50"
              >
                <KeyRound size={13} /> Generate credential
              </button>
              <button
                type="button"
                onClick={onClose}
                className="btn btn-ink !px-3 !py-1.5 !text-[12px]"
              >
                Cancel
              </button>
            </div>
          </div>
        )}

        {/* ------------------------------------------------------------------
            WHAT IS ALREADY SHARED. "Have I already done this?" is the question
            an owner arrives with, and without it they raise a second
            credential for the same job.

            HIDDEN WHILE A NEW SECRET IS ON SCREEN. It doubles the height of the
            one view where height matters, directly under the one value that
            cannot be fetched again.
        ------------------------------------------------------------------- */}
        <div className={cx('mt-5 border-t border-ink-900/[0.08] pt-3', created && 'hidden')}>
          <div className="text-[10.5px] font-semibold uppercase tracking-[0.1em] text-ink-500">
            Existing {stage.toUpperCase()} shares
          </div>
          {shares === null ? (
            <Loading />
          ) : shares.length === 0 ? (
            <p className="mt-1.5 text-[11.5px] text-ink-400">
              Nothing reads this product over MCP yet.
            </p>
          ) : (
            // ITS OWN SCROLL, so the dialog stops growing with the estate. A
            // product accumulates shares — most of them revoked, which is the
            // point of keeping them — and each one added ~50px to a modal that
            // was already at its height cap, pushing Create share off the top.
            // Four rows is enough to see there is history and to reach the
            // newest, which is the one anybody came here to act on.
            <div className="mt-1.5 max-h-48 space-y-1.5 overflow-y-auto pr-1">
              {shares.map((s) => {
                // AN ACTIVE GRANT PAST ITS DATE IS EXPIRED, whatever the column says: the gateway
                // refuses it, so calling it "live" sends somebody looking for the wrong fault.
                const expired = s.state === 'active' && s.expires_at && new Date(s.expires_at) < new Date()
                const renewable = s.state === 'active' || s.state === 'expired'
                return (
                <div key={s.id} className="rounded-lg border border-ink-900/[0.08] px-2.5 py-1.5">
                <div className="flex items-center gap-2">
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-[12px] font-medium text-ink-800">{s.name}</div>
                    {/* WHO ISSUED IT, AND AS WHAT. Sharing is restricted to
                        `grant.manage`, so every one of these was an admin or a
                        reviewer — "which of them, and when" is the question
                        asked when a credential turns up nobody remembers. */}
                    {(s.owner || s.created_at) && (
                      <div className="truncate text-[10.5px] text-ink-400">
                        {s.owner}
                        {s.owner_role && ` · ${String(s.owner_role).replace(/_/g, ' ')}`}
                        {s.created_at && ` · ${s.created_at.slice(0, 10)}`}
                      </div>
                    )}
                    {s.state !== 'revoked' && (
                      <div className={cx('truncate text-[10.5px]', expired ? 'text-danger' : 'text-ink-400')}>
                        {!s.expires_at
                          ? 'Never expires'
                          : `${expired ? 'Expired' : 'Expires'} ${fmtDate(s.expires_at)}`}
                      </div>
                    )}
                  </div>
                  {/* WHICH VERSION IT READS. Two shares of one product are
                      otherwise indistinguishable after a release, and "which
                      version answered?" is the question an auditor opens with. */}
                  {s.version && (
                    <span className="shrink-0 font-mono text-[10.5px] text-ink-500">
                      {s.version}
                    </span>
                  )}
                  <Badge tone={s.stage === 'prod' ? 'info' : 'warn'}>
                    {String(s.stage).toUpperCase()}
                  </Badge>
                  {/* THE STATE IN THE OWNER'S WORDS. "pending_approval" is a
                      column value; "waiting on approval" is what it means to
                      somebody wondering why their agent gets a 401. */}
                  <Badge
                    tone={
                      expired ? 'warn' : s.state === 'active' ? 'ok' : s.state === 'revoked' ? 'danger' : 'warn'
                    }
                  >
                    {expired
                      ? 'expired'
                      : s.state === 'pending_approval'
                        ? 'waiting on approval'
                        : s.state === 'active'
                          ? 'live'
                          : s.state}
                  </Badge>
                  {renewable && (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => {
                        setRenewing(renewing === s.id ? null : s.id)
                        setRenewExpiry(DEFAULT_EXPIRY)
                      }}
                      title="Renew: set a new expiry. The same client id and secret keep working."
                      className="shrink-0 rounded-lg border border-ink-900/[0.12] p-1.5 text-ink-500 hover:bg-ink-900/[0.04] disabled:opacity-50"
                    >
                      <RefreshCw size={13} />
                    </button>
                  )}
                  {s.state !== 'revoked' && (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void revoke(s.id)}
                      title="Revoke this share. The credential stops working immediately."
                      className="shrink-0 rounded-lg border border-ink-900/[0.12] p-1.5 text-ink-500 hover:bg-red-600/[0.06] hover:text-red-700 disabled:opacity-50"
                    >
                      <Trash2 size={13} />
                    </button>
                  )}
                </div>
                {renewing === s.id && (
                  <div className="mt-2 flex items-end gap-2 border-t border-ink-900/[0.06] pt-2">
                    <div className="min-w-0 flex-1">
                      <ExpiryPicker stage={s.stage} ttl={ttl} value={renewExpiry} onChange={setRenewExpiry} />
                    </div>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void renew(s.id, s.stage)}
                      className="btn btn-brand !px-3 !py-1.5 !text-[12px] disabled:opacity-50"
                    >
                      Renew
                    </button>
                    <button
                      type="button"
                      onClick={() => setRenewing(null)}
                      className="btn btn-ink !px-3 !py-1.5 !text-[12px]"
                    >
                      Cancel
                    </button>
                  </div>
                )}
                </div>
                )
              })}
            </div>
          )}
        </div>
        </div>
      </div>
    </div>,
    document.body,
  )
}

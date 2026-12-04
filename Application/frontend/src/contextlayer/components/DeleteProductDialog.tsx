import { useEffect, useState } from 'react'
import { api, type HelixError, type ProductDeletion, type ProductDeletionResult, type ProductDeletionVersion } from '../lib/api'
import { useCapabilities, useCapability } from '../lib/capabilities'
import { useMe } from '../lib/session'
import { ConfirmDialog } from './ConfirmDialog'
import { Badge, ErrorNote } from './ui'

/** Whether to OFFER Delete: `product.delete` and the owner or an admin. The server decides scope and Prod. */
export function useMayDeleteProduct(): (ownerUserId?: string | null) => boolean {
  const verdict = useCapability('product.delete')
  const { role } = useCapabilities()
  const me = useMe()
  return (ownerUserId) =>
    verdict.allowed &&
    (role === 'super_admin' || role === 'workspace_admin' || (!!me?.user_id && ownerUserId === me.user_id))
}

/**
 * Deleting a product, or some of its versions (docs/agent-product-deletion-plan.md, D2) -- the Helix twin of
 * Agent Fabric's DeleteAgentModal.
 *
 * Two questions, both ConfirmDialogs: WHAT (tick versions, or Select all for the product itself; the product's name
 * typed when Prod is involved; an owner's reason, since their Prod part goes to an admin), then ARE YOU SURE. Who
 * may and what takes over are the server's answers (`GET /products/{id}/deletion`); this only draws them.
 */
export function DeleteProductDialog({
  productId,
  productName,
  onClose,
  onDone,
}: {
  productId: string
  productName?: string
  onClose: () => void
  onDone: (message: string, result: ProductDeletionResult) => void
}) {
  const [data, setData] = useState<ProductDeletion | null>(null)
  const [loadError, setLoadError] = useState<HelixError | null>(null)
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [step, setStep] = useState<'choose' | 'sure'>('choose')
  const [reason, setReason] = useState<string | undefined>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<HelixError | null>(null)

  useEffect(() => {
    api.productDeletion(productId).then(setData, (e) => setLoadError(e as HelixError))
  }, [productId])

  const name = data?.product.name ?? productName ?? 'this product'
  const versions = data?.versions ?? []
  const rights = data?.rights
  const allSelected = versions.length > 0 && selected.size === versions.length
  const complete = versions.length === 0 || allSelected
  const chosen = complete ? versions : versions.filter((v) => selected.has(v.id))
  const prod = chosen.filter((v) => v.stage === 'prod')
  const ownerAsks = Boolean(rights?.can_delete && !rights.prod_direct && prod.length)
  const approver = data?.approver?.name ?? 'a workspace admin'

  const blocked = loadError
    ? 'This product could not be loaded.'
    : !data
      ? 'Loading…'
      : !rights?.can_delete
        ? rights?.reason ?? 'You cannot delete this product.'
        : !complete && selected.size === 0
          ? 'Tick the versions to delete, or Select all.'
          : ownerAsks && data.pending_request
            ? 'A request to delete its Prod versions is already waiting for approval.'
            : undefined

  const takeover = after(versions, new Set(chosen.map((v) => v.id)))
  const consequences = [
    ...Object.entries(takeover).map(([stage, v]) =>
      v ? `${stage.toUpperCase()} falls back to ${v}.` : `${stage.toUpperCase()} will have nothing live.`,
    ),
    ...(complete && data?.live_readers
      ? [`${data.live_readers} consumer grant${data.live_readers === 1 ? '' : 's'} reading this product ${data.live_readers === 1 ? 'is' : 'are'} revoked.`]
      : []),
    ...(ownerAsks ? [`${label(prod)} is deleted once ${approver} approves; the rest goes now.`] : []),
  ]

  function toggle(id: string) {
    setSelected((s) => {
      const n = new Set(s)
      if (n.has(id)) n.delete(id)
      else n.add(id)
      return n
    })
  }

  async function submit() {
    setBusy(true)
    setError(null)
    try {
      const res = await api.deleteProductVersions(productId, {
        version_ids: complete ? [] : [...selected],
        delete_product: complete,
        confirm_name: prod.length ? name : undefined,
        reason,
      })
      onDone(resultMessage(name, res), res)
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(false)
    }
  }

  const sureText = complete
    ? `This permanently deletes the product “${name}”${versions.length ? ` and all its versions (${label(versions)})` : ''}.`
    : `This permanently deletes ${label(chosen)} of “${name}”.`

  return (
    <>
      <ConfirmDialog
        open={step === 'choose'}
        onCancel={onClose}
        onConfirm={(r) => {
          setReason(r)
          setStep('sure')
        }}
        tone="danger"
        title={`Delete “${name}”`}
        body={
          <div className="space-y-3">
            <p>
              Deleting is permanent. A deleted version stops serving, and every grant and share on it is revoked.
              Its concepts, history and ledger entries are kept.
            </p>
            {loadError && <ErrorNote error={loadError} />}
            {data && versions.length === 0 && <p>It has no released versions, so only the product goes.</p>}
            {versions.length > 0 && (
              <div className="rounded-xl border border-ink-900/[0.08]">
                <label className="flex cursor-pointer items-center gap-2.5 border-b border-ink-900/[0.06] px-3 py-2 font-semibold text-ink-800">
                  <input
                    type="checkbox"
                    checked={allSelected}
                    ref={(el) => {
                      if (el) el.indeterminate = selected.size > 0 && !allSelected
                    }}
                    onChange={() => setSelected(allSelected ? new Set() : new Set(versions.map((v) => v.id)))}
                    className="h-[14px] w-[14px] rounded border-ink-900/25 text-brand-500 focus:ring-brand-500/40"
                  />
                  Select all (deletes the product itself)
                </label>
                {versions.map((v) => (
                  <label key={v.id} className="flex cursor-pointer items-center gap-2.5 px-3 py-2">
                    <input
                      type="checkbox"
                      checked={selected.has(v.id)}
                      onChange={() => toggle(v.id)}
                      className="h-[14px] w-[14px] rounded border-ink-900/25 text-brand-500 focus:ring-brand-500/40"
                    />
                    <span className="font-mono text-[12px] text-ink-900">
                      {v.stage.toUpperCase()} {v.version}
                    </span>
                    {v.live && <Badge tone="ok">Live</Badge>}
                    {v.stopped && <Badge tone="warn">Stopped</Badge>}
                    {v.candidate && <Badge>Candidate</Badge>}
                    {(v.grants > 0 || v.shares > 0) && (
                      <span className="ml-auto text-[11.5px] text-ink-500">
                        {[plural(v.grants, 'grant'), plural(v.shares, 'share')].filter(Boolean).join(' · ')}
                      </span>
                    )}
                  </label>
                ))}
              </div>
            )}
            {data?.pending_request && (
              <p className="text-[12px] text-ink-500">
                Waiting for approval: deleting {data.pending_request.versions.map((v) => `PROD ${v.version}`).join(', ')}
                {data.pending_request.delete_product ? ' and the product' : ''}.
              </p>
            )}
          </div>
        }
        consequences={consequences}
        confirmPhrase={prod.length ? name : undefined}
        requireReason={ownerAsks}
        reasonLabel="Reason (sent with the approval request)"
        minReasonLength={8}
        blocked={blocked}
        confirmLabel="Delete"
      />
      <ConfirmDialog
        open={step === 'sure'}
        onCancel={onClose}
        onConfirm={submit}
        tone="danger"
        title="Are you sure?"
        body={
          <>
            <p>{sureText}</p>
            {ownerAsks && <p className="mt-1">{label(prod)} waits for {approver} to approve.</p>}
          </>
        }
        confirmLabel="Delete"
        busy={busy}
        error={error}
      />
    </>
  )
}

/** The version each affected stage falls back to -- the server's `after()`, so the dialog can say it before asking. */
function after(rows: ProductDeletionVersion[], removed: Set<string>): Record<string, string | null> {
  const out: Record<string, string | null> = {}
  for (const stage of ['prod', 'uat']) {
    const live = rows.find((v) => v.stage === stage && v.live)
    if (live && removed.has(live.id)) {
      const left = rows
        .filter((v) => v.stage === stage && v.released && !removed.has(v.id))
        .sort((a, b) => (b.released_at ?? '').localeCompare(a.released_at ?? ''))
      out[stage] = left[0]?.version ?? null
    }
  }
  return out
}

function label(rows: { stage: string; version: string }[]) {
  return rows.map((v) => `${v.stage.toUpperCase()} ${v.version}`).join(', ')
}

function plural(n: number, word: string) {
  return n ? `${n} ${word}${n === 1 ? '' : 's'}` : ''
}

export function resultMessage(name: string, r: ProductDeletionResult) {
  if (r.product_deleted) return `Deleted “${name}” and all its versions.`
  const parts: string[] = []
  if (r.removed.length) parts.push(`Deleted ${label(r.removed)}.`)
  if (r.requested)
    parts.push(
      `Deleting ${label(r.requested.versions)}${r.requested.delete_product ? ' and the product' : ''} is waiting for ` +
        `${r.requested.approver_name ?? 'an admin'} to approve.`,
    )
  return parts.join(' ')
}

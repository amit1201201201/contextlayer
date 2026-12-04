import { useEffect, useState } from 'react'
import { api, type HelixError, type LakeDeletion, type LakeDeletionResult } from '../lib/api'
import { useCapabilities, useCapability } from '../lib/capabilities'
import { useMe } from '../lib/session'
import { ConfirmDialog } from './ConfirmDialog'
import { Badge, ErrorNote } from './ui'

/** Whether to OFFER Delete on a lake: `lake.delete` and the owner or an admin. The server decides scope and Prod. */
export function useMayDeleteLake(): (ownerUserId?: string | null) => boolean {
  const verdict = useCapability('lake.delete')
  const { role } = useCapabilities()
  const me = useMe()
  return (ownerUserId) =>
    verdict.allowed &&
    (role === 'super_admin' || role === 'workspace_admin' || (!!me?.user_id && ownerUserId === me.user_id))
}

/**
 * Deleting a lake with every product in it (docs/agent-product-deletion-plan.md, D4). All or nothing: the dialog
 * lists the products and where each one serves -- no ticking -- and the lake goes with all of them. A single product
 * or version is deleted from the product's own dialog.
 *
 * Two questions, both ConfirmDialogs: WHAT (the lake's name typed when a product is in Prod; an owner's reason, since
 * their deletion then waits for an admin), then ARE YOU SURE.
 */
export function DeleteLakeDialog({
  lakeId,
  lakeName,
  onClose,
  onDone,
}: {
  lakeId: string
  lakeName?: string
  onClose: () => void
  onDone: (message: string, result: LakeDeletionResult) => void
}) {
  const [data, setData] = useState<LakeDeletion | null>(null)
  const [loadError, setLoadError] = useState<HelixError | null>(null)
  const [step, setStep] = useState<'choose' | 'sure'>('choose')
  const [reason, setReason] = useState<string | undefined>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<HelixError | null>(null)

  useEffect(() => {
    api.lakeDeletion(lakeId).then(setData, (e) => setLoadError(e as HelixError))
  }, [lakeId])

  const name = data?.lake.name ?? lakeName ?? 'this lake'
  const products = data?.products ?? []
  const inProd = (data?.prod.length ?? 0) > 0
  const waits = !!data?.needs_approval
  const approver = data?.approver?.name ?? 'a workspace admin'

  const stoppedBy = loadError
    ? 'This lake could not be loaded.'
    : !data
      ? 'Loading…'
      : !data.rights.can_delete
        ? data.rights.reason ?? 'You cannot delete this lake.'
        : data.blocked.length
          ? 'These products keep the lake from being deleted. Ask their owner or an admin.'
          : waits && data.pending_request
            ? 'A request to delete this lake is already waiting for approval.'
            : undefined

  async function submit() {
    setBusy(true)
    setError(null)
    try {
      const res = await api.deleteLakeCompletely(lakeId, { confirm_name: inProd ? name : undefined, reason })
      onDone(
        res.lake_deleted
          ? `Deleted “${name}”` + (res.products_deleted ? ` with its ${plural(res.products_deleted, 'product')}.` : '.')
          : `Deleting “${name}” is waiting for ${res.requested?.approver_name ?? 'an admin'} to approve.`,
        res,
      )
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(false)
    }
  }

  const prodLabel = (data?.prod ?? [])
    .map((p) => `${p.name} (${p.versions.map((v) => `PROD ${v.version}`).join(', ')})`)
    .join(', ')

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
        title={`Delete the lake “${name}”`}
        body={
          <div className="space-y-3">
            <p>
              Deleting is permanent. The lake goes with every product in it: each version stops serving and every
              grant and share is revoked. Its concepts, history and ledger entries are kept, and its connections stay
              with the workspace.
            </p>
            {loadError && <ErrorNote error={loadError} />}
            {data && products.length === 0 && <p>It has no products, so only the lake goes.</p>}
            {products.length > 0 && (
              <div className="rounded-xl border border-ink-900/[0.08]">
                <div className="border-b border-ink-900/[0.06] px-3 py-2 text-[11px] font-semibold uppercase tracking-[0.08em] text-ink-500">
                  {plural(products.length, 'product')} {data?.blocked.length ? 'in this lake' : 'will be deleted'}
                </div>
                {products.map((p) => (
                  <div key={p.id} className="px-3 py-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="text-[12.5px] font-semibold text-ink-900">{p.name}</span>
                      {p.versions.length ? (
                        p.versions.map((v) => (
                          <Badge key={v.id} tone={v.live ? 'ok' : 'muted'}>
                            {v.stage.toUpperCase()} {v.version}
                            {v.live ? ' · Live' : v.candidate ? ' · Candidate' : ''}
                          </Badge>
                        ))
                      ) : (
                        <Badge>not released</Badge>
                      )}
                    </div>
                    {!p.may_delete ? (
                      <div className="text-[11.5px] text-danger">{p.reason}</div>
                    ) : p.owner_name ? (
                      <div className="text-[11.5px] text-ink-500">Owner: {p.owner_name}</div>
                    ) : null}
                  </div>
                ))}
              </div>
            )}
            {data && stoppedBy && data.rights.can_delete && (
              <p className="rounded-lg bg-danger/[0.06] px-3 py-2 text-[12px] text-danger">{stoppedBy}</p>
            )}
            {!stoppedBy && waits && (
              <p className="rounded-lg bg-paper-50 px-3 py-2 text-[12px] text-ink-600">
                Products in Prod ({prodLabel}) mean this needs approval: the whole deletion is sent to {approver}, and
                nothing is deleted until they approve.
              </p>
            )}
          </div>
        }
        confirmPhrase={!stoppedBy && inProd ? name : undefined}
        requireReason={!stoppedBy && waits}
        reasonLabel="Reason (sent with the approval request)"
        minReasonLength={8}
        blocked={stoppedBy}
        confirmLabel="Delete"
      />
      <ConfirmDialog
        open={step === 'sure'}
        onCancel={onClose}
        onConfirm={submit}
        tone="danger"
        title="Are you sure?"
        body={
          waits ? (
            <p>
              This will send deleting the lake “{name}” to {approver} for approval. Once they approve, the lake and its{' '}
              {plural(products.length, 'product')} are deleted permanently.
            </p>
          ) : (
            <p>
              This permanently deletes the lake “{name}”
              {products.length ? ` and its ${plural(products.length, 'product')} (${products.map((p) => p.name).join(', ')})` : ''}.
            </p>
          )
        }
        confirmLabel={waits ? 'Send for approval' : 'Delete'}
        busy={busy}
        error={error}
      />
    </>
  )
}

function plural(n: number, word: string) {
  return `${n} ${word}${n === 1 ? '' : 's'}`
}

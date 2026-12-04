import { useEffect, useState } from 'react'
import { api, type HelixError, type PersonRemoval, type RemovalBody, type RemovalGroup } from '../lib/api'
import { ConfirmDialog } from './ConfirmDialog'
import { Badge, ErrorNote } from './ui'

/**
 * Deleting a person (docs/agent-product-deletion-plan.md, U1). The admin picks the products to delete them from and
 * whether their work goes to a NEW OWNER (one per workspace / department, from the people who can own it there) or is
 * DELETED WITH THEM. Each product does its own part -- Helix here, Agent Fabric through its own API on the same
 * session -- and the person is signed out everywhere once no product role is left.
 *
 * Two questions, both ConfirmDialogs: WHAT (products, their work, new owners; their email typed when deleting
 * something in Prod), then ARE YOU SURE.
 */
type Product = 'helix' | 'agentcore'
const PRODUCT: Record<Product, string> = { helix: 'Context Helix', agentcore: 'Agent Fabric' }
const KIND: Record<string, string> = {
  lakes: 'Lake', products: 'Context product', shares: 'Share', consumers: 'Consumer', threads: 'Autopilot thread',
  concepts: 'concepts', views: 'saved views', agents: 'Agent', projects: 'Project', mcp_servers: 'MCP server',
  connectors: 'Connector', knowledge_bases: 'Knowledge base', guardrails: 'Guardrail', models: 'Model',
  vector_dbs: 'Vector DB', datasets: 'Dataset',
}
const role = (r: string) => r.replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase())

/** Agent Fabric's part, through its own API -- it accepts the same principal id and the same session cookie. */
async function agentFabric<T>(principalId: string, body?: RemovalBody, what = 'removal'): Promise<T> {
  const res = await fetch(`/api/users/${principalId}/${what}`, {
    method: body ? 'POST' : 'GET',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: body ? JSON.stringify(body) : undefined,
  })
  const json = await res.json().catch(() => null)
  if (!res.ok) throw new Error(typeof json?.detail === 'string' ? json.detail : `Agent Fabric answered ${res.status}.`)
  return json as T
}

function Group({
  g, mode, owner, setOwner,
}: { g: RemovalGroup; mode: RemovalBody['mode']; owner?: string; setOwner: (id: string) => void }) {
  const counted = Object.entries(g.counts ?? {}).filter(([k]) => k === 'concepts' || k === 'views')
  const kept = g.items.some((i) => i.on_delete === 'keep') || counted.length > 0
  return (
    <div className="px-3 py-2">
      <div className="text-[12.5px] font-semibold text-ink-900">{g.name}</div>
      {g.items.map((i) => (
        <div key={i.id} className="flex flex-wrap items-center gap-1.5 text-[12.5px]">
          <span className="text-ink-500">{KIND[i.kind] ?? i.kind}</span>
          <span className="text-ink-900">{i.name}</span>
          {i.uat && <Badge tone="muted">UAT</Badge>}
          {i.prod && <Badge tone="ok">PROD</Badge>}
          {mode === 'delete' && <Badge tone={i.on_delete === 'delete' ? 'danger' : 'muted'}>
            {i.on_delete === 'delete' ? 'deleted' : 'kept'}</Badge>}
        </div>
      ))}
      {counted.map(([k, n]) => <div key={k} className="text-[12px] text-ink-500">{n} {KIND[k]}</div>)}
      {mode === 'handover' ? (
        g.candidates.length ? (
          <label className="mt-1.5 flex items-center gap-2 text-[12.5px]">
            New owner
            <select className="rounded-md border border-ink-900/[0.12] px-2 py-1" value={owner ?? ''}
                    onChange={(e) => setOwner(e.target.value)}>
              <option value="" disabled>Choose someone</option>
              {g.candidates.map((c) => <option key={c.id} value={c.id}>{c.name} ({role(c.role)})</option>)}
            </select>
          </label>
        ) : (
          <div className="mt-1 text-[12px] text-danger">Nobody here can own it. Give someone a role here first, or delete it.</div>
        )
      ) : kept ? (
        <div className="mt-1 text-[11.5px] text-ink-500">Kept, because others use it: it goes to you.</div>
      ) : null}
    </div>
  )
}

export function DeletePersonDialog({
  principalId, personName, onClose, onDone, deactivate = false,
}: {
  principalId: string
  personName?: string
  onClose: () => void
  onDone: (message: string) => void
  /** Deactivate instead: the same choice for their work, their roles kept, switched off until activated. */
  deactivate?: boolean
}) {
  const [hx, setHx] = useState<PersonRemoval | null>(null)
  const [af, setAf] = useState<PersonRemoval | null>(null)   // the same shape, near enough: groups and has_prod
  const [loadError, setLoadError] = useState<HelixError | null>(null)
  const [afError, setAfError] = useState<string | null>(null)
  const [products, setProducts] = useState<Record<Product, boolean>>({ helix: true, agentcore: false })
  const [mode, setMode] = useState<RemovalBody['mode']>('handover')
  const [owners, setOwners] = useState<Record<Product, Record<string, string>>>({ helix: {}, agentcore: {} })
  const [step, setStep] = useState<'choose' | 'sure'>('choose')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<HelixError | null>(null)

  const defaults = (gs?: RemovalGroup[]) =>
    Object.fromEntries((gs ?? []).filter((g) => g.default_owner).map((g) => [g.key, g.default_owner as string]))

  useEffect(() => {
    api.personRemoval(principalId).then((d) => {
      setHx(d)
      setOwners((o) => ({ ...o, helix: defaults(d.groups) }))
      setProducts((p) => ({ ...p, helix: d.in_products.helix }))
      // Asked always: Agent Fabric knows whether they have an account there, role or not ("User not found" = no).
      agentFabric<any>(principalId).then((a) => {
        setAf(a)
        setProducts((p) => ({ ...p, agentcore: true }))
        setOwners((o) => ({ ...o, agentcore: defaults(a.groups) }))
      }, (e) => !/not found/i.test(e.message) && setAfError(e.message))
    }, (e) => setLoadError(e as HelixError))
  }, [principalId])

  const name = hx?.person.name ?? personName ?? 'this person'
  const email = hx?.person.email ?? ''
  const data: Record<Product, PersonRemoval | null> = { helix: hx, agentcore: af }
  const chosen = (['helix', 'agentcore'] as Product[]).filter((p) => products[p] && data[p])
  const inProd = mode === 'delete' && chosen.some((p) => data[p]?.has_prod)
  const missing = mode === 'handover' && chosen.some((p) => data[p]!.groups.some((g) => !owners[p][g.key]))
  const verb = deactivate ? 'Deactivate' : 'Delete'
  const everywhere = !!hx && chosen.length > 0 &&
    (['helix', 'agentcore'] as Product[]).every((p) => products[p] || !(p === 'helix' ? hx.in_products.helix : af))
  const stoppedBy = loadError ? undefined : !hx ? 'Loading…' : !chosen.length
    ? 'Choose at least one product.' : missing ? 'Choose a new owner for each workspace.' : undefined

  async function submit() {
    setBusy(true)
    setError(null)
    const body = (p: Product): RemovalBody => ({ mode, owners: owners[p], confirm: inProd ? email : undefined })
    const done: string[] = []
    try {
      if (products.helix) {
        await (deactivate ? api.deactivatePerson : api.removePerson)(principalId, body('helix'))
        done.push(PRODUCT.helix)
      }
      if (products.agentcore && af) {
        await agentFabric(principalId, body('agentcore'), deactivate ? 'deactivation' : 'removal')
        done.push(PRODUCT.agentcore)
      }
      onDone(deactivate ? `${name} was deactivated.` : `${name} was deleted from ${done.join(' and ')}.`)
    } catch (e: any) {
      const err = e instanceof Error && !(e as HelixError).code
        ? ({ message: (done.length ? `Done in ${done.join(' and ')}, but not the rest: ` : '') + e.message } as HelixError)
        : (e as HelixError)
      setError(err)
      setStep('choose')
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <ConfirmDialog
        open={step === 'choose'}
        onCancel={onClose}
        onConfirm={() => setStep('sure')}
        tone="danger"
        title={`${verb} ${name}`}
        confirmLabel={verb}
        confirmPhrase={inProd ? email : undefined}
        blocked={stoppedBy}
        error={error}
        body={
          <div className="space-y-3">
            <p>
              {deactivate
                ? "They keep their roles but can't sign in to any product until someone activates them. Choose " +
                  'what happens to their work: it stays with its new owner when they come back.'
                : 'Choose the products to delete them from, and what happens to their work. Their name stays on history.'}
            </p>
            {loadError && <ErrorNote error={loadError} />}
            {hx && (
              <>
                <div className={deactivate ? 'hidden' : 'flex flex-wrap gap-4 text-[12.5px]'}>
                  {(['helix', 'agentcore'] as Product[]).filter((p) => (p === 'helix' ? hx.in_products.helix : !!af)).map((p) => (
                    <label key={p} className="flex items-center gap-2">
                      <input type="checkbox" checked={products[p]} disabled={p === 'agentcore' && !af}
                             onChange={(e) => setProducts((s) => ({ ...s, [p]: e.target.checked }))} />
                      {PRODUCT[p]}
                    </label>
                  ))}
                </div>
                {afError && <p className="text-[12px] text-danger">Agent Fabric: {afError}</p>}
                <div className="space-y-1 text-[12.5px]">
                  <label className="flex items-center gap-2">
                    <input type="radio" checked={mode === 'handover'} onChange={() => setMode('handover')} />
                    Give their work to a new owner (Prod keeps serving)
                  </label>
                  <label className="flex items-center gap-2">
                    <input type="radio" checked={mode === 'delete'} onChange={() => setMode('delete')} />
                    Delete it with them
                  </label>
                </div>
                {chosen.map((p) => (
                  <div key={p} className="rounded-xl border border-ink-900/[0.08]">
                    <div className="border-b border-ink-900/[0.06] px-3 py-2 text-[11px] font-semibold uppercase tracking-[0.08em] text-ink-500">
                      {PRODUCT[p]}
                    </div>
                    {data[p]!.groups.length ? data[p]!.groups.map((g) => (
                      <Group key={g.key} g={g} mode={mode} owner={owners[p][g.key]}
                             setOwner={(id) => setOwners((o) => ({ ...o, [p]: { ...o[p], [g.key]: id } }))} />
                    )) : <p className="px-3 py-2 text-[12.5px] text-ink-500">They own nothing here.</p>}
                  </div>
                ))}
                {(hx.waiting_on_them > 0 || hx.claimed > 0) && (
                  <p className="text-[12px] text-ink-500">
                    Approvals waiting on them go back to the workspace admins; review items they claimed are released.
                  </p>
                )}
                {(deactivate || everywhere) && (
                  <p className="text-[12.5px]">
                    {deactivate
                      ? "They will be signed out and can't sign in until someone activates them."
                      : "They will be signed out and can't sign in again."}
                  </p>
                )}
                {inProd && <p className="text-[12.5px]">Something of theirs is in Prod: type their email to confirm.</p>}
              </>
            )}
          </div>
        }
      />
      <ConfirmDialog
        open={step === 'sure'}
        onCancel={() => setStep('choose')}
        onConfirm={() => submit()}
        tone="danger"
        busy={busy}
        error={error}
        title="Are you sure?"
        confirmLabel={verb}
        body={
          <p>
            {deactivate
              ? `This will deactivate ${name}: they are signed out and can't sign in. `
              : `This will delete ${name} from ${chosen.map((p) => PRODUCT[p]).join(' and ')}. `}
            {mode === 'handover'
              ? 'Their work goes to the new owners you chose.'
              : 'Their lakes, products, agents and projects are deleted; anything others use is kept and goes to you.'}{' '}
            {deactivate ? 'Their roles are kept; activate them here to let them back in.' : "This can't be undone."}
          </p>
        }
      />
    </>
  )
}

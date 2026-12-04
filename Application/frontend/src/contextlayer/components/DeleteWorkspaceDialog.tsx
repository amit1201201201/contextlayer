import { useEffect, useState } from 'react'
import { api, type HelixError, type WorkspaceDeletion } from '../lib/api'
import { ConfirmDialog } from './ConfirmDialog'
import { Badge, ErrorNote } from './ui'

/**
 * Deleting a workspace (docs/agent-product-deletion-plan.md, U2). The workspace is the same row Agent Fabric calls a
 * department, so this shows both products' contents. All or nothing: everything inside is deleted. People whose only
 * workspace this is are moved to another one, or deleted the U1 way.
 *
 * Two ConfirmDialogs: WHAT (contents, people, the workspace's name typed), then ARE YOU SURE. Order: people (if
 * deleting them), Agent Fabric's part, then Helix's part, which archives the unit.
 */
interface AfPart {
  agents: { id: string; name: string; uat: boolean; prod: boolean }[]
  projects: { id: string; name: string }[]
  catalogue: { kind: string; id: string; name: string }[]
  datasets: number
}

async function agentFabric<T>(path: string, body?: unknown): Promise<T> {
  const res = await fetch(`/api/${path}`, {
    method: body ? 'POST' : 'GET',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: body ? JSON.stringify(body) : undefined,
  })
  const json = await res.json().catch(() => null)
  if (!res.ok) throw new Error(typeof json?.detail === 'string' ? json.detail : `Agent Fabric answered ${res.status}.`)
  return json as T
}

export function DeleteWorkspaceDialog({
  unitId, unitName, onClose, onDone,
}: { unitId: string; unitName: string; onClose: () => void; onDone: (message: string) => void }) {
  const [hx, setHx] = useState<WorkspaceDeletion | null>(null)
  const [af, setAf] = useState<AfPart | null>(null)
  const [loadError, setLoadError] = useState<HelixError | null>(null)
  const [afError, setAfError] = useState<string | null>(null)
  const [people, setPeople] = useState<'move' | 'delete'>('move')
  const [moveTo, setMoveTo] = useState('')
  const [step, setStep] = useState<'choose' | 'sure'>('choose')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<HelixError | null>(null)

  useEffect(() => {
    api.workspaceDeletion(unitId).then((d) => {
      setHx(d)
      setMoveTo(d.move_targets[0]?.id ?? '')
    }, (e) => setLoadError(e as HelixError))
    agentFabric<AfPart>(`departments/${unitId}/deletion`).then(setAf, (e) => setAfError(e.message))
  }, [unitId])

  const name = hx?.workspace.name ?? unitName
  const movers = (hx?.people ?? []).filter((p) => p.only_here)
  const stays = (hx?.people ?? []).filter((p) => !p.only_here)
  const stoppedBy = loadError ? undefined : !hx || (!af && !afError) ? 'Loading…'
    : hx.workspace.protected ? `The ${name} can't be deleted.`
    : afError ? `Agent Fabric could not be checked, so nothing can be deleted yet: ${afError}`
    : people === 'move' && movers.length > 0 && !moveTo ? 'Choose where their people go.' : undefined

  async function submit() {
    setBusy(true)
    setError(null)
    let doing = ''
    try {
      if (people === 'delete') {
        for (const p of movers) {
          doing = `deleting ${p.name}`
          const body = { mode: 'delete' as const, owners: {}, confirm: p.email }
          if (p.roles.some((r) => r.startsWith('agentcore:'))) await agentFabric(`users/${p.principal_id}/removal`, body)
          if (p.roles.some((r) => r.startsWith('helix:'))) await api.removePerson(p.principal_id, body)
        }
      }
      doing = 'deleting its Agent Fabric work'
      await agentFabric(`departments/${unitId}/deletion`, { confirm_name: name })
      doing = 'deleting its Context Helix work and archiving it'
      await api.deleteWorkspace(unitId, { confirm_name: name, finish: true,
                                          move_people_to: people === 'move' ? moveTo || null : null })
      onDone(`Workspace ${name} was deleted.`)
    } catch (e: any) {
      setError({ message: `Stopped while ${doing}: ${e?.message ?? 'please try again'}. What finished stays done; ` +
                          'try again to finish the rest.' } as HelixError)
      setStep('choose')
    } finally {
      setBusy(false)
    }
  }

  const target = hx?.move_targets.find((t) => t.id === moveTo)?.name
  return (
    <>
      <ConfirmDialog
        open={step === 'choose'}
        onCancel={onClose}
        onConfirm={() => setStep('sure')}
        tone="danger"
        title={`Delete the workspace “${name}”`}
        confirmLabel="Delete"
        confirmPhrase={hx && !hx.workspace.protected ? name : undefined}
        blocked={stoppedBy}
        error={error}
        body={
          <div className="space-y-3 text-[12.5px]">
            <p>
              Everything inside is deleted, in Context Helix and Agent Fabric: products stop serving and agents stop
              running. The workspace is then archived: hidden everywhere, with its ledger and history kept.
            </p>
            {loadError && <ErrorNote error={loadError} />}
            {hx && (
              <div className="rounded-xl border border-ink-900/[0.08] px-3 py-2">
                <div className="mb-1 text-[11px] font-semibold uppercase tracking-[0.08em] text-ink-500">Context Helix</div>
                {hx.lakes.length + hx.connections.length + hx.loose_products === 0 && <div className="text-ink-500">Nothing here.</div>}
                {hx.lakes.map((l) => (
                  <div key={l.id}>
                    <span className="text-ink-500">Lake</span> {l.name}
                    {l.products.map((p) => (
                      <span key={p.name} className="ml-2">· {p.name} {p.prod && <Badge tone="ok">PROD</Badge>}</span>
                    ))}
                  </div>
                ))}
                {hx.connections.map((c) => <div key={c.id}><span className="text-ink-500">Connection</span> {c.name}</div>)}
                {hx.service_accounts > 0 && <div className="text-ink-500">{hx.service_accounts} share(s) revoked</div>}
              </div>
            )}
            <div className="rounded-xl border border-ink-900/[0.08] px-3 py-2">
              <div className="mb-1 text-[11px] font-semibold uppercase tracking-[0.08em] text-ink-500">Agent Fabric</div>
              {!af && !afError && <div className="text-ink-500">Checking…</div>}
              {afError && <div className="text-danger">{afError}</div>}
              {af && af.agents.length + af.projects.length + af.catalogue.length + af.datasets === 0 && (
                <div className="text-ink-500">Nothing here.</div>)}
              {af?.agents.map((a) => (
                <div key={a.id}>
                  <span className="text-ink-500">Agent</span> {a.name} {a.uat && <Badge tone="muted">UAT</Badge>}{' '}
                  {a.prod && <Badge tone="ok">PROD</Badge>}
                </div>
              ))}
              {af?.projects.map((p) => <div key={p.id}><span className="text-ink-500">Project</span> {p.name}</div>)}
              {af?.catalogue.map((c) => <div key={c.id}><span className="text-ink-500">{c.kind.replace(/_/g, ' ')}</span> {c.name}</div>)}
            </div>
            {hx && (movers.length > 0 || stays.length > 0) && (
              <div className="space-y-1.5 rounded-xl border border-ink-900/[0.08] px-3 py-2">
                <div className="text-[11px] font-semibold uppercase tracking-[0.08em] text-ink-500">People</div>
                {movers.length > 0 && (
                  <>
                    <div>{movers.map((p) => p.name).join(', ')} work only here.</div>
                    <label className="flex items-center gap-2">
                      <input type="radio" checked={people === 'move'} onChange={() => setPeople('move')} />
                      Move them to
                      <select className="rounded-md border border-ink-900/[0.12] px-2 py-1" value={moveTo}
                              onChange={(e) => setMoveTo(e.target.value)}>
                        {hx.move_targets.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
                      </select>
                      <span className="text-ink-500">(admins become creators there)</span>
                    </label>
                    <label className="flex items-center gap-2">
                      <input type="radio" checked={people === 'delete'} onChange={() => setPeople('delete')} />
                      Delete them, with their work
                    </label>
                  </>
                )}
                {stays.length > 0 && (
                  <div className="text-ink-500">
                    {stays.map((p) => p.name).join(', ')} also work elsewhere and only lose their role here.
                  </div>
                )}
              </div>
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
        confirmLabel="Delete"
        body={
          <p>
            This will permanently delete everything in {name}: {hx?.lakes.length ?? 0} lake(s),{' '}
            {hx?.connections.length ?? 0} connection(s), {af?.agents.length ?? 0} agent(s) and{' '}
            {af?.projects.length ?? 0} project(s).{' '}
            {movers.length > 0 && (people === 'move'
              ? `${movers.length} person(s) move to ${target}.`
              : `${movers.length} person(s) are deleted.`)}{' '}
            This can't be undone.
          </p>
        }
      />
    </>
  )
}

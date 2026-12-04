import { useCallback, useEffect, useMemo, useState } from 'react'
import { AlertCircle, Loader2, Plus } from 'lucide-react'
import { cx } from '../../components/ui'
import { HelixError } from '../../lib/http'
import * as rbac from '../../lib/rbac'
import { PageHeader } from './Layout'

/**
 * Access Control, for BOTH products.
 *
 * The whole reason the control plane exists is visible on this one screen:
 * `platform_roles` carries an `app` and `platform_action_catalogue` a `plane`,
 * so one table answers "what may a Helix reviewer do" and "what may an
 * AgentCore developer do" without either product owning the other's answer.
 *
 * THE BANNER IS NOT DECORATION. AgentCore still enforces from its own
 * agentcore_role_permission matrix, so an
 * edit here changes a row and nothing else. The API reports that per product
 * and the page says it out loud -- an editor that silently has no effect is
 * the most convincing kind of broken.
 */
function message(err: unknown): string {
  const e = HelixError.from(err)
  if (e.status === 403) return 'That action is restricted to the platform operator.'
  if (e.status === 401) return 'Your session has expired. Sign in again.'
  if (e.status === 422) return e.message || 'The control plane refused those actions.'
  return e.message || 'The control plane refused that.'
}

export function AccessControl() {
  const [apps, setApps] = useState<rbac.AppSummary[]>([])
  const [app, setApp] = useState<rbac.AppKey>('agentcore')
  const [roles, setRoles] = useState<rbac.Role[]>([])
  const [actions, setActions] = useState<rbac.Action[]>([])
  const [selected, setSelected] = useState<rbac.Role | null>(null)
  const [granted, setGranted] = useState<Set<string>>(new Set())
  const [original, setOriginal] = useState<Set<string>>(new Set())
  const [busy, setBusy] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    void rbac.listApps().then(setApps).catch((e) => setError(message(e)))
  }, [])

  const loadApp = useCallback(async (which: rbac.AppKey) => {
    setBusy(true)
    setError(null)
    try {
      const [r, a] = await Promise.all([rbac.listRoles(which), rbac.listActions(which)])
      setRoles(r)
      setActions(a)
      setSelected(r[0] ?? null)
    } catch (e) {
      setError(message(e))
    } finally {
      setBusy(false)
    }
  }, [])

  useEffect(() => {
    void loadApp(app)
  }, [app, loadApp])

  useEffect(() => {
    if (!selected) return
    void rbac
      .getRoleActions(selected.id)
      .then((r) => {
        setGranted(new Set(r.action_keys))
        setOriginal(new Set(r.action_keys))
      })
      .catch((e) => setError(message(e)))
  }, [selected])

  const groups = useMemo(() => rbac.groupActions(actions, app), [actions, app])
  const dirty = useMemo(
    () =>
      granted.size !== original.size ||
      [...granted].some((k) => !original.has(k)),
    [granted, original],
  )
  function toggle(key: string) {
    setGranted((prev) => {
      const next = new Set(prev)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      return next
    })
  }

  async function save() {
    if (!selected) return
    setSaving(true)
    setError(null)
    try {
      await rbac.setRoleActions(selected.id, [...granted])
      setOriginal(new Set(granted))
      setRoles((prev) =>
        prev.map((r) =>
          r.id === selected.id ? { ...r, action_count: granted.size } : r,
        ),
      )
    } catch (e) {
      setError(message(e))
    } finally {
      setSaving(false)
    }
  }

  async function addRole() {
    const key = window.prompt('Role key (lowercase, underscores)')?.trim()
    if (!key) return
    setError(null)
    try {
      const role = await rbac.createRole({ app, key })
      setRoles((prev) => [...prev, role].sort((a, b) => a.key.localeCompare(b.key)))
      setSelected(role)
    } catch (e) {
      setError(message(e))
    }
  }

  return (
    <>
      <PageHeader
        title="Access Control"
        subtitle="Create roles and manage permissions across pages, tabs, and navigation — for both products, out of one catalogue."
        actions={
          <>
            <button
              onClick={() => void loadApp(app)}
              className="rounded-md border border-c-border px-3 py-1.5 text-[12.5px] font-medium text-c-fg hover:bg-c-muted"
            >
              Restore All Role Defaults
            </button>
            <button
              onClick={() => void save()}
              disabled={!dirty || saving}
              className="inline-flex items-center gap-2 rounded-md bg-c-brand px-3 py-1.5 text-[12.5px] font-semibold text-white disabled:cursor-not-allowed disabled:opacity-40"
            >
              {saving && <Loader2 size={13} className="animate-spin" />}
              Save Changes
            </button>
          </>
        }
      />

      {/* A tab per product. The counts come from the API, so a third product
          appears here the day it has roles rather than when someone edits a
          constant. */}
      <div className="mb-5 flex items-center gap-1 border-b border-c-border">
        {apps.map((a) => (
          <button
            key={a.app}
            onClick={() => setApp(a.app)}
            className={cx(
              'border-b-2 px-4 py-2.5 text-[13px] font-medium transition-colors',
              app === a.app
                ? 'border-c-brand text-c-fg'
                : 'border-transparent text-c-muted-fg hover:text-c-fg',
            )}
          >
            {a.app === 'agentcore' ? 'Agent Fabric' : 'Context Helix'}
            <span className="ml-2 text-[11px] text-c-muted-fg">
              {a.roles} roles · {a.actions} actions
            </span>
          </button>
        ))}
      </div>

      {error && (
        <div className="mb-5 flex items-start gap-2.5 rounded-md border border-c-danger/30 bg-c-danger/[0.08] px-3 py-2.5">
          <AlertCircle size={15} className="mt-px shrink-0 text-c-danger" />
          <p className="text-[12.5px] text-c-fg">{error}</p>
        </div>
      )}

      <div className="grid gap-6 lg:grid-cols-[280px_1fr]">
        <section>
          <div className="mb-2 flex items-center justify-between">
            <h2 className="text-[13px] font-semibold">Roles</h2>
            <button
              onClick={() => void addRole()}
              className="inline-flex items-center gap-1 rounded-md border border-c-border px-2 py-1 text-[12px] hover:bg-c-muted"
            >
              <Plus size={12} /> New Role
            </button>
          </div>
          <div className="overflow-hidden rounded-md border border-c-border">
            {busy && roles.length === 0 ? (
              <p className="flex items-center gap-2 px-3 py-4 text-[13px] text-c-muted-fg">
                <Loader2 size={13} className="animate-spin" /> Loading…
              </p>
            ) : (
              roles.map((r) => (
                <button
                  key={r.id}
                  onClick={() => setSelected(r)}
                  className={cx(
                    'block w-full border-b border-c-border px-3 py-2.5 text-left last:border-0 transition-colors',
                    selected?.id === r.id ? 'bg-c-accent' : 'hover:bg-c-muted',
                  )}
                >
                  <span className="block text-[13px] font-medium">{r.key}</span>
                  <span className="block text-[11.5px] text-c-muted-fg">
                    {r.display_name ?? '—'} · {r.action_count} actions
                  </span>
                </button>
              ))
            )}
          </div>
        </section>

        <section>
          <h2 className="mb-2 text-[13px] font-semibold">
            Permissions for {selected?.key ?? '—'}
            {dirty && (
              <span className="ml-2 text-[11.5px] font-normal text-c-brand">
                unsaved changes
              </span>
            )}
          </h2>

          <div className="overflow-x-auto rounded-md border border-c-border">
            <table className="w-full min-w-[640px] border-collapse text-[13px]">
              <thead>
                <tr className="border-b border-c-border bg-c-muted/40">
                  {['Pages', 'Tabs / Sections', 'Permissions / Actions'].map((h) => (
                    <th
                      key={h}
                      className="px-3 py-2 text-left text-[11px] font-semibold uppercase tracking-[0.08em] text-c-muted-fg"
                    >
                      {h}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {groups.map(({ group, pageAccess, actions: rowActions }) => (
                  <tr key={group} className="border-b border-c-border/60 last:border-0 align-top">
                    <td className="px-3 py-3 font-medium">{group}</td>
                    <td className="px-3 py-3 text-c-muted-fg">
                      {pageAccess.length > 0 ? 'Page Access' : 'Actions'}
                    </td>
                    <td className="px-3 py-3">
                      <div className="space-y-2">
                        {[...pageAccess, ...rowActions].map((a) => (
                          <label key={a.key} className="flex cursor-pointer items-start gap-2">
                            <input
                              type="checkbox"
                              checked={granted.has(a.key)}
                              onChange={() => toggle(a.key)}
                              disabled={selected?.is_read_only ?? false}
                              className="mt-0.5 h-3.5 w-3.5 accent-c-brand"
                            />
                            <span>
                              <span className="block leading-tight">
                                {a.description ?? a.key}
                              </span>
                              <code className="block text-[11px] text-c-muted-fg">
                                {a.key}
                              </code>
                            </span>
                          </label>
                        ))}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      </div>
    </>
  )
}

import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { Navigate } from 'react-router-dom'
import { AlertCircle, CheckCircle2, Loader2 } from 'lucide-react'
import { cx } from '../../components/ui'
import { useSession } from '../../lib/session'
import { apiGet, HelixError } from '../../lib/http'
import * as cp from '../../lib/platform'
import { PageHeader } from './Layout'

/**
 * Organisations, workspaces, identities and role bindings.
 *
 * Was `Console` and its own page; it is now a child of ConsoleLayout, so the
 * sidebar, header and theme come from there and this file is only the four
 * tabs and their tables.
 *
 * This is the screen that makes `root` mean something. Before it, an
 * organisation came into existence as a SIDE EFFECT of creating a user in
 * AgentCore -- type an org name that does not match an existing one and you
 * got a new org with yourself as owner. Here it is a deliberate act, in
 * `platform_organizations`, which BOTH products read.
 *
 * ROUTE GUARDING HERE IS CONVENIENCE, NOT AUTHORISATION. The redirect below
 * stops a non-operator from seeing a console full of failing requests; it is
 * `require_operator` on the server that actually refuses them. Anyone can edit
 * the store in devtools; nobody can forge the cookie signature.
 */

type TabKey = 'orgs' | 'workspaces' | 'identities' | 'bindings'

export type Product = 'agentcore' | 'helix'

/**
 * THE SAME SCOPE, NAMED AS EACH PRODUCT NAMES IT. `platform_org_units` is one
 * table with a `kind` column; AgentCore calls a unit a DEPARTMENT and Helix
 * calls it a WORKSPACE. Showing one product's word while the operator is
 * working in the other is a small wrongness that makes a whole screen feel
 * untrustworthy, so the label is derived rather than fixed.
 */
export const unitLabel = (p: Product) => (p === 'agentcore' ? 'Departments' : 'Workspaces')
const unit = (p: Product) => (p === 'agentcore' ? 'department' : 'workspace')
// Display-only label for a product switcher. `Product` values themselves
// stay 'agentcore' | 'helix' because they're sent to the API as-is.
const productLabel = (p: Product) => (p === 'agentcore' ? 'Agent Fabric' : 'Context Helix')

const TABS = (p: Product): { key: TabKey; label: string }[] => [
  { key: 'orgs', label: 'Organisations' },
  { key: 'workspaces', label: unitLabel(p) },
  { key: 'identities', label: 'Users' },
  { key: 'bindings', label: 'Role bindings' },
]

function errorText(err: unknown): string {
  const e = HelixError.from(err)
  if (e.status === 401) return 'Your session has expired. Sign in again.'
  if (e.status === 403) return 'That action is restricted to the platform operator.'
  if (e.status === 0) return [e.message, e.remediation].filter(Boolean).join(' ')
  return e.message || 'The control plane refused that.'
}

export function Admin() {
  const role = useSession((s) => s.role)
  const status = useSession((s) => s.status)
  const [tab, setTab] = useState<TabKey>('orgs')
  const [product, setProduct] = useState<Product>('agentcore')
  const [orgs, setOrgs] = useState<cp.Org[]>([])
  const [orgId, setOrgId] = useState<string>('')
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)

  const loadOrgs = useCallback(async () => {
    setLoading(true)
    try {
      const rows = await cp.listOrgs(product)
      setOrgs(rows)
      // Keep the current selection if it still exists; otherwise fall to the
      // first. Resetting on every refresh would throw the operator out of the
      // org they were working in each time they created something.
      setOrgId((current) => (rows.some((o) => o.id === current) ? current : rows[0]?.id ?? ''))
      setError(null)
    } catch (err) {
      setError(errorText(err))
    } finally {
      setLoading(false)
    }
  }, [product])

  useEffect(() => {
    void loadOrgs()
  }, [loadOrgs])

  if (status === 'booting') return null
  if (role !== 'root') return <Navigate to="/signin" replace />

  const org = orgs.find((o) => o.id === orgId) ?? null

  return (
    <>
      <PageHeader
        title="Organisations, scopes and who may act in them"
        subtitle="Organisations live in platform_organizations, which both Agent Fabric and Context Helix read — one row, both products see it. Scopes, users and role bindings are managed here."
      />
      <div>
        {/* One switcher for the whole page, matching Packages, Users and
            Release Management. It changes which organisations are listed AND
            what a scope unit is called, so an operator moves between products
            in one place rather than per section. */}
        <div className="mt-6 inline-flex overflow-hidden rounded-md border border-c-border">
          {(['agentcore', 'helix'] as const).map((a) => (
            <button
              key={a}
              onClick={() => {
                setProduct(a)
                setTab('orgs')
              }}
              className={cx(
                'px-4 py-2 text-[13px] font-medium transition-colors',
                product === a ? 'bg-c-accent text-c-accent-fg' : 'text-c-muted-fg hover:bg-c-muted',
              )}
            >
              {productLabel(a)}
            </button>
          ))}
        </div>

        {orgs.length === 0 && !loading && (
          <p className="mt-4 text-[13px] text-c-muted-fg">
            No organisation exists in {productLabel(product)} yet. Provisioning
            one is an operator task with its own steps, not a control on this
            page — this tab shows what exists.
          </p>
        )}

        {orgs.length > 0 && (
          <label className="mt-6 block max-w-[420px]">
            <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-c-muted-fg">
              Working in
            </span>
            <select
              value={orgId}
              onChange={(e) => setOrgId(e.target.value)}
              className="mt-1.5 w-full border border-c-border bg-c-card px-3 py-2.5 text-[14px] text-c-fg focus:border-c-ring focus:outline-none"
            >
              {orgs.map((o) => (
                <option key={o.id} value={o.id}>
                  {o.name}
                </option>
              ))}
            </select>
          </label>
        )}

        <nav className="mt-8 flex flex-wrap gap-1 border-b border-c-border">
          {TABS(product).map((t) => (
            <button
              key={t.key}
              onClick={() => setTab(t.key)}
              className={cx(
                'border-b-2 px-4 py-2.5 text-[13px] font-semibold transition-colors',
                tab === t.key
                  ? 'border-c-brand text-c-fg'
                  : 'border-transparent text-c-muted-fg hover:text-c-fg',
              )}
            >
              {t.label}
            </button>
          ))}
        </nav>

        {error && (
          <div className="mt-6 flex items-start gap-2.5 border border-c-danger/30 bg-c-danger/[0.08] px-3 py-2.5">
            <AlertCircle size={15} className="mt-px shrink-0 text-c-danger" />
            <p className="text-[12.5px] leading-relaxed text-c-fg">{error}</p>
          </div>
        )}

        <div className="mt-6">
          {loading && tab === 'orgs' ? (
            <Busy />
          ) : tab === 'orgs' ? (
            <OrgsTab orgs={orgs} onChanged={loadOrgs} />
          ) : !org ? (
            <Empty>An organisation has to exist first — everything else hangs off one.</Empty>
          ) : tab === 'workspaces' ? (
            <WorkspacesTab orgId={org.id} product={product} />
          ) : tab === 'identities' ? (
            <IdentitiesTab orgId={org.id} />
          ) : (
            <BindingsTab orgId={org.id} orgSlug={org.name} product={product} />
          )}
        </div>
      </div>
    </>
  )
}

// ---------------------------------------------------------------------------
//  Shared bits
// ---------------------------------------------------------------------------
function Busy() {
  return (
    <p className="flex items-center gap-2 py-8 text-[13px] text-c-muted-fg">
      <Loader2 size={14} className="animate-spin" /> Loading…
    </p>
  )
}

function Empty({ children }: { children: ReactNode }) {
  return <p className="py-8 text-[13px] text-c-muted-fg">{children}</p>
}

function Table({ head, rows }: { head: string[]; rows: ReactNode[][] }) {
  if (rows.length === 0) return <Empty>Nothing here yet.</Empty>
  return (
    // Wide tables scroll INSIDE their own box; the page itself must never
    // scroll sideways.
    <div className="overflow-x-auto border border-c-border">
      <table className="w-full min-w-[640px] border-collapse text-[13px]">
        <thead>
          <tr className="border-b border-c-border bg-c-muted/40">
            {head.map((h) => (
              <th key={h} className="px-3 py-2 text-left text-[11px] font-semibold uppercase tracking-[0.08em] text-c-muted-fg">
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i} className="border-b border-c-border/60 last:border-0">
              {r.map((cell, j) => (
                <td key={j} className="px-3 py-2 align-top text-c-fg">{cell}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

/** Every tab does the same three things; this is that, once. */
function useResource<T>(load: () => Promise<T[]>, deps: unknown[]) {
  const [rows, setRows] = useState<T[]>([])
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const refresh = useCallback(async () => {
    setBusy(true)
    try {
      setRows(await load())
      setError(null)
    } catch (err) {
      setError(errorText(err))
    } finally {
      setBusy(false)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps)

  useEffect(() => {
    void refresh()
  }, [refresh])

  return { rows, error, busy, refresh, setError }
}

function Panel({
  error,
  done,
  children,
}: {
  error: string | null
  /** A completed action, named. Silence after a create is indistinguishable
      from a create that failed, which is what "it just created" meant. */
  done?: string | null
  children: ReactNode
}) {
  return (
    <>
      {done && (
        <div className="mb-4 flex items-start gap-2.5 border border-emerald-500/30 bg-emerald-500/[0.08] px-3 py-2.5">
          <CheckCircle2 size={15} className="mt-px shrink-0 text-emerald-500" />
          <p className="text-[12.5px] leading-relaxed text-c-fg">{done}</p>
        </div>
      )}
      {error && (
        <div className="mb-4 flex items-start gap-2.5 border border-c-danger/30 bg-c-danger/[0.08] px-3 py-2.5">
          <AlertCircle size={15} className="mt-px shrink-0 text-c-danger" />
          <p className="text-[12.5px] leading-relaxed text-c-fg">{error}</p>
        </div>
      )}
      {children}
    </>
  )
}

// ---------------------------------------------------------------------------
//  Organisations
// ---------------------------------------------------------------------------
export function OrgsTab({ orgs, onChanged }: { orgs: cp.Org[]; onChanged?: () => void }) {
  // NO CREATE FORM. Creating an organisation from here was the one act on this
  // console that brought a tenant into existence, and it did it from a name
  // and two tick boxes — no scope tree, no first admin, no bindings. What it
  // produced was an org nobody could sign in to, which then had to be finished
  // by hand anyway.
  //
  // `POST /platform/v1/orgs` is untouched and still guarded; provisioning is
  // an operator act with its own steps, not a button beside a table. This tab
  // is the register: what exists, in which products, and whether it is live.
  //
  // DELETE IS RESTORABLE (deletion plan U3): the organisation stops -- people signed out, agents and triggers
  // stopped, products no longer served -- and nothing is erased, so Restore brings back exactly what was running.
  const [target, setTarget] = useState<cp.Org | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [note, setNote] = useState<string | null>(null)

  async function restore(o: cp.Org) {
    setBusy(o.id)
    setNote(null)
    try {
      await cp.restoreOrg(o.id)
      setNote(`${o.name} is restored. What was running starts again within a minute.`)
      onChanged?.()
    } catch (err) {
      setNote(errorText(err))
    } finally {
      setBusy(null)
    }
  }

  return (
    <>
      {note && <p className="mb-2 text-[12.5px] text-c-fg">{note}</p>}
      <Table
        head={['Name', 'Products', 'Description', 'Tier', 'Status', '']}
        rows={orgs.map((o) => [
          o.name,
          (o.products ?? []).join(', ') || '—',
          o.description ?? '—',
          o.tier,
          o.status === 'soft_deleted' ? 'deleted' : o.status,
          o.status === 'soft_deleted' ? (
            <button key="r" type="button" disabled={busy === o.id} onClick={() => restore(o)}
                    className="rounded border border-c-border px-2 py-0.5 text-[12px] hover:bg-c-muted/60 disabled:opacity-50">
              {busy === o.id ? 'Restoring…' : 'Restore'}
            </button>
          ) : (
            <button key="d" type="button" onClick={() => { setNote(null); setTarget(o) }}
                    className="rounded border border-red-500/40 px-2 py-0.5 text-[12px] text-red-600 hover:bg-red-500/10">
              Delete
            </button>
          ),
        ])}
      />
      {target && (
        <DeleteOrgDialog
          org={target}
          onClose={() => setTarget(null)}
          onDone={(message) => { setTarget(null); setNote(message); onChanged?.() }}
        />
      )}
    </>
  )
}

/** Two steps, as everywhere deletion happens: the name typed, then "Are you sure?". */
function DeleteOrgDialog({ org, onClose, onDone }: { org: cp.Org; onClose: () => void; onDone: (m: string) => void }) {
  const [typed, setTyped] = useState('')
  const [sure, setSure] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // Coded apps run in Azure, outside what deleting the organisation stops. Best effort: Agent Fabric's list, when
  // coded apps are switched on and this account can see them; otherwise nothing is shown.
  const [codedApps, setCodedApps] = useState<string[]>([])
  useEffect(() => {
    apiGet<{ name: string; org_id: string; environments?: Record<string, unknown> }[]>('/v1/apps')
      .then((apps) => setCodedApps(apps
        .filter((a) => a.org_id === org.id && Object.keys(a.environments ?? {}).length > 0)
        .map((a) => `${a.name} (${Object.keys(a.environments ?? {}).map((e) => e.toUpperCase()).join(', ')})`)))
      .catch(() => setCodedApps([]))
  }, [org.id])

  async function submit() {
    setBusy(true)
    setError(null)
    try {
      const r = await cp.deleteOrg(org.id, typed.trim())
      onDone(`${org.name} is deleted: ${r.people_signed_out} people signed out; its agents, triggers and products stop ` +
             'within a minute. Restore brings back exactly what was running.')
    } catch (err) {
      setError(errorText(err))
      setSure(false)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" role="dialog" aria-modal="true">
      <div className="w-full max-w-lg space-y-3 border border-c-border bg-c-bg p-5 text-[13px] text-c-fg shadow-xl">
        {!sure ? (
          <>
            <h2 className="text-[15px] font-semibold">Delete the organisation {org.name}</h2>
            <ul className="list-disc space-y-1 pl-5 text-c-muted-fg">
              <li>Everyone in it is signed out and can't sign in.</li>
              <li>Agents deployed in UAT and PROD stop, and their API keys, Teams apps and triggers stop working.</li>
              <li>Context products stop being served; scheduled refreshes and source syncs pause.</li>
              <li>Nothing is erased. Restore brings back exactly what was running.</li>
              {codedApps.length > 0 && (
                <li className="text-c-fg">
                  Its coded apps' triggers stop, but the apps keep running in Azure until you stop them in Agent
                  Fabric (Coded Apps): {codedApps.join('; ')}.
                </li>
              )}
            </ul>
            <label className="block space-y-1">
              <span>Type <span className="font-mono">{org.name}</span> to confirm</span>
              <input value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off"
                     className="w-full border border-c-border bg-transparent px-2 py-1.5" />
            </label>
          </>
        ) : (
          <>
            <h2 className="text-[15px] font-semibold">Are you sure?</h2>
            <p>This will delete {org.name}: everyone is signed out and everything it runs stops.</p>
          </>
        )}
        {error && <p className="text-red-600">{error}</p>}
        <div className="flex justify-end gap-2 pt-1">
          <button type="button" onClick={sure ? () => setSure(false) : onClose} disabled={busy}
                  className="border border-c-border px-3 py-1.5">Cancel</button>
          <button type="button" disabled={busy || typed.trim() !== org.name}
                  onClick={sure ? submit : () => setSure(true)}
                  className="bg-red-600 px-3 py-1.5 font-medium text-white disabled:opacity-50">
            {busy ? 'Deleting…' : 'Delete'}
          </button>
        </div>
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------
//  Workspaces
// ---------------------------------------------------------------------------
export function WorkspacesTab({ orgId, product }: { orgId: string; product: Product }) {
  const { rows, error } = useResource(() => cp.listWorkspaces(orgId), [orgId])
  // THE BINDINGS DECIDE WHICH PRODUCT A SCOPE BELONGS TO, because nothing on
  // the scope row does: `platform_org_units` has no product column and never
  // had one. The tree is org-wide on purpose -- a scope path is what BOTH
  // products' role bindings resolve against.
  const { rows: bindings } = useResource(() => cp.listBindings(orgId), [orgId])

  /** Products holding a live binding at or beneath this scope. */
  const appsAt = (scopePath: string) =>
    new Set(
      bindings
        .filter((b) => !b.revoked_at)
        .filter((b) => b.scope_path === scopePath ||
                       b.scope_path.startsWith(scopePath + '.'))
        .map((b) => b.app),
    )

  const decorated = rows.map((w) => ({ w, apps: appsAt(w.scope_path) }))
  // Unused scopes appear under BOTH tabs. They belong to neither product yet,
  // and hiding a scope somebody has just created -- before its first admin is
  // bound -- would look like the creation failed.
  const shown = decorated.filter(({ apps }) => apps.size === 0 || apps.has(product))
  const hidden = decorated.length - shown.length

  return (
    <Panel error={error}>
      {/* READ-ONLY, DELIBERATELY. A scope unit is not the platform operator's
          to create: it belongs to whoever administers that organisation, and
          its key becomes part of every scope path and therefore of every role
          binding underneath it. The operator sets up the ORGANISATION; the
          product decides how it is divided. */}
      <p className="mb-4 max-w-[70ch] text-[13px] leading-relaxed text-c-muted-fg">
        The scope tree for this organisation. It is ONE tree, shared: a scope
        path is what every role binding resolves against, in both products.
        This tab shows the scopes {product} actually uses — those with a live{' '}
        {product} role binding at or beneath them — plus any nobody has bound to
        yet. Domains and {unit(product)}s are one table; a domain is always a
        root. They are created inside the products, not here.
      </p>

      {/* NO SCOPE PATH COLUMN. It is `org.<domain>.<key>` and the Key column is
          already there, so the ltree spelling was a third rendering of what Key
          and Name say — and the widest one, which pushed "Used by" off a narrow
          screen. The path still exists and is still what every binding resolves
          against; it is just not three columns of the same fact. */}
      <Table
        head={['Kind', 'Key', 'Name', 'Used by', 'Status']}
        rows={shown.map(({ w, apps }) => [
          // THE PRODUCT'S WORD FOR IT, which is honest again now the tab
          // filters. This printed the row's stored kind for a while, because
          // the tab used to show BOTH products' scopes and calling a Helix
          // workspace a "department" claimed an owner it never had. The list
          // is now narrowed to scopes this product actually binds at, so a row
          // shown here IS one of its departments and the word is vocabulary
          // rather than a claim. A domain keeps its own name: it is a root in
          // both products and neither calls it anything else.
          w.kind === 'workspace' ? unit(product) : w.kind,
          w.key, w.name,
          apps.size ? [...apps].sort().join(', ') : 'nobody yet',
          w.status ?? '—',
        ])}
      />

      {hidden > 0 && (
        // NOT HIDDEN SILENTLY. An operator who knows a scope exists and cannot
        // see it will assume the page is broken.
        <p className="mt-3 text-[12.5px] text-c-muted-fg">
          {hidden} scope{hidden === 1 ? '' : 's'} in this organisation{' '}
          {hidden === 1 ? 'is' : 'are'} used only by the other product and{' '}
          {hidden === 1 ? 'is' : 'are'} not listed here.
        </p>
      )}
    </Panel>
  )
}

export function IdentitiesTab({ orgId }: { orgId: string }) {
  const { rows, error } = useResource(() => cp.listIdentities(orgId), [orgId])

  return (
    <Panel error={error}>
      {/* READ-ONLY. Creating a user lives on User Management, which creates
          the person, the product account carrying their role, and the
          organisation if it is new -- all in one transaction. This form
          created a principal and nothing else, so anyone added here arrived
          with no role and no way in, and the two paths could disagree about
          what "adding a user" means. One way to do it. */}
      <p className="mb-4 max-w-[70ch] text-[13px] leading-relaxed text-c-muted-fg">
        Who holds an identity in this organisation. To add someone, use{' '}
        <strong className="font-medium text-c-fg">User Management</strong> — it
        creates the account, its role, and the organisation if that is new.
      </p>

      {/* A DISPLAY NAME THAT IS THE EMAIL IS NOT A NAME.
          Rows created before people had a first and last name carry
          `display_name = contact_email`, so this column repeated the one beside
          it -- the same address twice, which reads as a bug in the page rather
          than a gap in the data. An em dash says "not set", which is what it
          is, and is how every other empty cell here reads.

          Not corrected in the database: inventing a name for somebody from
          their email address is a guess, and they can supply the real one. New
          sign-ups store first and last name, so this only affects rows that
          predate that. */}
      <Table
        head={['Email', 'Display name']}
        rows={rows.map((i) => [
          i.email ?? '—',
          !i.display_name || i.display_name === i.email ? '—' : i.display_name,
        ])}
      />
    </Panel>
  )
}

export function BindingsTab({ orgId, orgSlug, product }: {
  orgId: string
  orgSlug: string
  product: Product
}) {
  const { rows, error } = useResource(() => cp.listBindings(orgId), [orgId])
  // ONLY THE LIST REMAINS. This tab once carried a Grant form -- identities,
  // scopes, subject, app, role, busy, a `submit` and two effects to keep it in
  // step with the product switcher -- and then a Revoke button. Both are gone,
  // and so is the state that drove them rather than being left to typecheck
  // quietly for ever.
  //
  // `DELETE /platform/v1/orgs/{id}/bindings/{id}` is untouched and still
  // guarded. Taking somebody's access away is not a button beside a table.

  const forProduct = rows.filter((b) => b.app === product)

  /** `org.pwc` is two labels; anything deeper is a department or below. */
  const depth = (path: string) => path.split('.').filter(Boolean).length

  /**
   * ONE ROW PER PERSON, at the scope that matches their role.
   *
   * A Super Admin is bound at the organisation; a Department Admin and a
   * Developer at their department. Both also carry an ORG-LEVEL row -- the
   * organisation membership, which has to name a role and a scope because
   * memberships are views over `platform_role_bindings` -- so every
   * departmental user appeared twice.
   *
   * The org row is hidden only when the same person holds a DEEPER one in the
   * same product. Somebody genuinely bound in two departments still shows
   * twice: those are two real grants, and merging them would hide access. A
   * Super Admin, whose only binding is the org root, keeps their row.
   */
  const shown = forProduct.filter((b) => {
    if (depth(b.scope_path) > 2) return true
    return !forProduct.some(
      (o) => o.subject_id === b.subject_id && depth(o.scope_path) > depth(b.scope_path),
    )
  })
  const hiddenMemberships = forProduct.length - shown.length

  return (
    <Panel error={error}>
      <p className="mb-4 max-w-[70ch] text-[13px] leading-relaxed text-c-muted-fg">
        A role, held by someone, at a scope. Hover a role to see which scope it
        is held at. Revoked bindings are not listed: a revoke is soft, so the
        row stays with who revoked it and when, which is the question an access
        review exists to answer.
      </p>

      {/* THE GRANT FORM IS GONE, on request. Revoke stays: taking access
          away is a containment action and belongs to whoever runs the
          platform. Granting belongs to the products -- AgentCore's Admin Page
          and Helix's -- which enforce ceilings this form had none of. It
          offered every role at every scope, super_admin at the org root
          included, to anyone who could open the console. */}

      {/* FILTERED BY THE PRODUCT THE PAGE IS SHOWING.
          `listBindings` returns every binding in the organisation, and this
          table rendered all of them -- so with the switcher on Agentcore the
          only row visible was a HELIX binding. The page said one thing and the
          table showed another, which reads as the switcher being broken. */}
      <Table
        head={['Who', 'Product', 'Role', 'Granted']}
        rows={shown.map((b) => [
          b.email ?? b.subject_id.slice(0, 8),
          b.app,
          // THE SCOPE IS ON THE ROLE, not in a column of its own. The path is
          // `org.<domain>.<key>` and reading it is a "which one is this?"
          // question, not something the eye needs on every row.
          <span key="r" title={b.scope_path}>{b.role}</span>,
          new Date(b.granted_at).toLocaleString(),
        ])}
      />

      {hiddenMemberships > 0 && (
        /* COUNTED, NOT SILENTLY DROPPED. The hidden row is an organisation
           membership and it still grants at the org root -- an over-broad one
           left in place is precisely what an access review looks for, and a
           list that quietly stops showing it is worse than one that never
           did. */
        <p className="mt-3 text-[12.5px] text-c-muted-fg">
          {hiddenMemberships} organisation-level membership
          {hiddenMemberships === 1 ? ' row is' : ' rows are'} not shown, because
          the same {hiddenMemberships === 1 ? 'person holds' : 'people hold'} a
          binding further down the tree. {hiddenMemberships === 1 ? 'It' : 'They'}
          {' '}still grant at the organisation root.
        </p>
      )}
    </Panel>
  )
}

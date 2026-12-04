import { useRef, useState } from 'react'
import { Download, RotateCcw, Search, ShieldCheck, UserPlus, X } from 'lucide-react'
import { api, useApi } from '../../lib/api'
import { Portal, useOverlay } from '../../components/Drawer'
import type { HelixPerson } from '../../lib/types'
import { describeAreaGap, useAreaGap } from '../../lib/capabilities'

import { Badge, Chip, cx, ErrorNote, Loading } from '../../components/ui'
import { DeletePersonDialog } from '../../components/DeletePersonDialog'
import { DeleteWorkspaceDialog } from '../../components/DeleteWorkspaceDialog'

export function Administration() {
  return (
    <div className="space-y-5 animate-fade-up">
      {/* THE DIRECTORY, AND NOTHING ELSE.
          Five panels used to sit beneath it — the four floors, the persona
          cards, the action matrix, Identities and Secrets — so the table this
          page exists for was one screenful in six. They described the access
          MODEL; this page OPERATES it. The catalogue is still served by
          `GET /admin/matrix` for whatever renders it next. */}
      <RoleBindings />
    </div>
  )
}

/**
 * The admin table's columns, matching AgentCore's Admin Page.
 *
 * ONE OBJECT, not a header row plus a `<col>` list plus a sort enum plus a CSV
 * header. AgentCore keeps four parallel copies of this and they can disagree;
 * here a column added in one place appears in the header, the colgroup, the
 * sort menu and the export together.
 *
 * `grantedBy` and `expiresAt` are the two that needed backend work rather than
 * markup -- `platform_role_bindings.granted_by` and `valid_to` existed but were
 * never selected. Rendering those cells empty would have been the shortcut, and
 * `granted_by` is the column an access review actually reads.
 */
const COLUMNS = [
  { key: 'username', label: 'Username', w: 220 },
  { key: 'organization', label: 'Organization', w: 150 },
  // KEY STAYS `department`, LABEL BECOMES `Workspace`. The key is what
  // persisted column widths and the sort comparator are stored against, so
  // renaming it would silently reset every administrator's saved layout. The
  // label is the only part a reader sees.
  { key: 'department', label: 'Workspace', w: 170 },
  { key: 'role', label: 'Role', w: 150 },
  { key: 'grantedBy', label: 'Created By', w: 180 },
  { key: 'active', label: 'Active', w: 90 },
  { key: 'grantedAt', label: 'Created At', w: 120 },
  { key: 'updatedAt', label: 'Updated At', w: 120 },
  { key: 'expiresAt', label: 'Expires At', w: 120 },
  { key: 'actions', label: '', w: 110 },
] as const

type ColumnKey = (typeof COLUMNS)[number]['key']

const DEFAULT_WIDTHS = Object.fromEntries(
  COLUMNS.map((c) => [c.key, c.w]),
) as Record<ColumnKey, number>

const MIN_WIDTH = 80
const PAGE_SIZE = 25

/**
 * HELIX'S OWN WORDS, NOW THE SAME WORDS AS AGENT FABRIC'S. API role keys
 * are unchanged -- `workspace_admin` and `creator` still are the `key`,
 * `platform_role_actions` still grants exactly what it granted before.
 * Only the label a person reads moved.
 *
 * `workspace_admin` and `department_admin` are one job -- runs one org
 * unit -- under two names; same for `creator` and `developer`. Ticking
 * "also create in Agent Fabric" for a Developer used to hand back a
 * "Creator" on this page, same person, same access, unexplained word
 * change. These two overrides are that fix.
 *
 * `reviewer` and `consumer` are not overridden: the generic branch already
 * produces their correct, already-shared words. `reviewer` has no
 * override because it has no Agent Fabric twin to borrow a word from --
 * see `AGENTCORE_TWIN` below.
 */
const ROLE_LABEL_OVERRIDE: Record<string, string> = {
  workspace_admin: 'Department Admin',
  creator: 'Developer',
}
function roleLabel(role: string): string {
  return ROLE_LABEL_OVERRIDE[role]
    ?? role.replace(/_/g, ' ').replace(/\b\w/g, (letter) => letter.toUpperCase())
}

/** `org.pwc.hr` -> `pwc`. The organisation is the first label of the path. */
function orgOf(scopePath: string | null | undefined): string {
  return (scopePath ?? '').split('.')[1] ?? ''
}

/**
 * `org.pwc.hr` -> `hr`; `org.pwc` -> `` (the whole organisation).
 *
 * AgentCore calls this the department and Helix calls it the workspace. It is
 * the same `platform_org_units` row -- `kind` is what separates the two
 * vocabularies -- so the column is populated from the scope path rather than
 * from a second lookup that could disagree with the binding.
 */
function deptOf(scopePath: string | null | undefined): string {
  const parts = (scopePath ?? '').split('.').filter(Boolean)
  return parts.length > 2 ? parts.slice(2).join('.') : ''
}


function RoleBindings() {
  // THE PAGE'S ONE ACTION, MADE POSSIBLE.
  //
  // This panel was built on `/admin/bindings`, which answers "who holds a
  // role". Granting one therefore meant typing a PRINCIPAL UUID into a
  // free-text box -- nobody knows a UUID by heart, so the single thing this
  // page exists to do was effectively unusable. Worse, a person holding no
  // Helix role was invisible: not listed anywhere, and the one you are most
  // likely looking for.
  //
  // `/admin/people` lists everyone the caller may grant to, unbound people
  // included, narrowed server-side to the caller's scope. AgentCore's admin
  // page has listed people since it shipped; this is the same idea in Helix's
  // vocabulary.
  const [refresh, setRefresh] = useState(0)
  const { data, error, loading } = useApi<{
    people: HelixPerson[]
    total: number
    /** What THIS caller may grant -- not every role that exists. */
    roles: string[]
    /** Their own role, so the panel can say why that list is short. */
    acting_role?: string | null
    all_roles?: string[]
    scope_paths: string[]
  }>(() => api.helixPeople(), [refresh])

  // The toolbar's state. Search and filter are LOCAL: the directory is already
  // scope-narrowed by the server, so re-fetching on every keystroke would cost
  // a round trip to filter a list the page is holding.
  // The Department dropdown's options, scope-narrowed by the server. Fetched
  // with the directory rather than when the dialog opens: a select that
  // populates a beat after it appears looks broken, and this is two rows.
  const { data: wsData } = useApi<{
    workspaces: { id: string; key: string; name: string; kind: string; scope_path: string }[]
  }>(() => api.helixWorkspaces(), [refresh])
  const departments = wsData?.workspaces ?? []

  const [query, setQuery] = useState('')
  const [roleFilter, setRoleFilter] = useState('')

  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<string | null>(null)
  // Deleting a person (plan U1): their work goes to a new owner or is deleted with them.
  // Deactivating uses the same dialog: their work handed over or deleted, their roles kept, switched off.
  const [removing, setRemoving] = useState<{ id: string; name: string; deactivate?: boolean } | null>(null)
  // Deleting a workspace (plan U2): super admins only, from the Workspaces panel.
  const [showWorkspaces, setShowWorkspaces] = useState(false)
  const [deletingWs, setDeletingWs] = useState<{ id: string; name: string } | null>(null)
  // Adding a person is a DIFFERENT act from granting to one who already
  // exists, so it gets its own form rather than a mode toggle on the grant
  // form. Two fields would have to mean different things depending on a
  // checkbox, which is how a form starts granting the wrong thing.
  const [adding, setAdding] = useState(false)
  // Escape to close, focus moved into the dialog and restored on exit, and the
  // page behind it locked from scrolling. All of that lives in `useOverlay`
  // already; reimplementing it here is how a modal ends up trapping nothing.
  const dialogRef = useRef<HTMLFormElement>(null)
  useOverlay(adding, dialogRef, () => setAdding(false))
  // Declared here rather than with the other table state: the overlay hook
  // below reads it, and a `const` used above its declaration is a TDZ error
  // rather than a lint nit.
  const [showFilters, setShowFilters] = useState(false)
  const filtersRef = useRef<HTMLDivElement>(null)
  useOverlay(showFilters, filtersRef, () => setShowFilters(false))
  const [invite, setInvite] = useState({
    // PLURAL. The dialog accepts many emails at once, because adding a
    // department's people one modal at a time is the tedium the bulk field
    // exists to remove.
    emails: '',
    role: 'consumer',
    scope_path: '',
    expires_at: '',
    active: true,
    // Only used when the role is workspace_admin: the workspace to CREATE.
    workspace_name: '',
    // "Also create in Agent Fabric" — the workspace and the department are
    // one org-unit row; ticked, the person is also bound as its Department
    // Admin there. Default ticked by product decision; honoured server-side
    // only for a Super Admin.
    also_agentcore: true,
  })
  /** Per-email outcome of the last submit. Empty until one has run. */
  const [results, setResults] = useState<{ email: string; ok: boolean; msg: string }[]>([])

  // WHY THIS IS GREYED, IN THE SERVER'S WORDS -- HELIX-RBAC-PLAN Phase 2 item 6.
  // Disabling here is not the enforcement; `/admin/bindings` re-checks and
  // always will. It is the difference between a product that teaches the rule
  // and one that wastes your time. The action name comes from `area_actions`,
  // served by the same resolver that decided this area is visible -- a string
  // typed here would be a second copy of the permission model.
  const gap = useAreaGap('administration')
  const cannotGrant = describeAreaGap(gap, 'role.grant')

  const people = data?.people ?? []
  // NO LOCAL FALLBACK LIST ANY MORE. It used to default to all five roles,
  // which meant that whenever the request had not resolved the page offered
  // `super_admin` to everybody -- and the write path had no role ceiling to
  // disagree with it. An empty list disables the control instead of guessing.
  const roles = data?.roles ?? []

  /**
   * The rows actually shown.
   *
   * Matching on name AND email because an administrator looking for somebody
   * has one or the other, rarely both. The role filter reads the bindings a
   * person HOLDS, so filtering by `creator` answers "who are my creators" --
   * which is the question, rather than "whose name contains creator".
   */
  const visible = people.filter((x) => {
    const q = query.trim().toLowerCase()
    const hit =
      !q ||
      (x.display_name ?? '').toLowerCase().includes(q) ||
      (x.email ?? '').toLowerCase().includes(q)
    const holds =
      !roleFilter || (x.bindings ?? []).some((b) => b.role === roleFilter)
    return hit && holds
  })

  /**
   * Export what is on screen, not what came back.
   *
   * Downloading the unfiltered directory after narrowing it is the classic
   * surprise: the file disagrees with the table it was exported from.
   */
  function downloadCsv() {
    const esc = (v: unknown) => `"${String(v ?? '').replace(/"/g, '""')}"`
    const rows = [
      ['person', 'email', 'role', 'scope', 'granted'],
      ...visible.flatMap((x) =>
        (x.bindings ?? []).length
          ? (x.bindings ?? []).map((b) => [
              x.display_name ?? '', x.email ?? '', b.role,
              b.scope_path, (b.granted_at ?? '').slice(0, 10),
            ])
          : [[x.display_name ?? '', x.email ?? '', '', '', '']],
      ),
    ]
    const blob = new Blob([rows.map((r) => r.map(esc).join(',')).join('\n')], {
      type: 'text/csv;charset=utf-8',
    })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `helix-people-${new Date().toISOString().slice(0, 10)}.csv`
    a.click()
    // Revoked immediately: an object URL held open pins the whole blob in
    // memory for the life of the document.
    URL.revokeObjectURL(url)
  }

  // A role the caller may not grant must never be submitted -- the API refuses
  // it, and a form that can only fail is worse than one that cannot express
  // the request. Derived rather than corrected in an effect, so there is no
  // frame where the select shows one thing and the state holds another.
  /**
   * The roles the FILTER offers.
   *
   * `all_roles` when the server sends it, otherwise whatever the people on
   * screen actually hold. Not `roles`: that is the grantable list, and a
   * department admin must still be able to filter for a Super Admin they can
   * see but could not appoint. The fallback matters because an older server
   * omits `all_roles` entirely, and a filter with one empty option reads as a
   * broken control rather than a missing field.
   */
  const filterableRoles =
    data?.all_roles ??
    [...new Set(people.flatMap((x) => (x.bindings ?? []).map((b) => b.role)))].sort()

  const inviteRole = roles.includes(invite.role) ? invite.role : (roles[0] ?? '')

  /**
   * Split the Usernames box into addresses.
   *
   * Comma OR newline, because the placeholder promises both and somebody
   * pasting a column out of a spreadsheet gets newlines. Blanks are dropped
   * and duplicates collapsed -- pasting a list with a repeat should not
   * produce a "already in this organisation" line the person did not cause.
   */
  function parseEmails(raw: string): string[] {
    return [...new Set(
      raw.split(/[,\n;]/).map((x) => x.trim()).filter(Boolean),
    )]
  }

  /**
   * Appointing a Department Admin creates the department they will run.
   *
   * The mirror of AgentCore, which swaps its Department dropdown for a free
   * "Department Name" the moment the role is Department Admin: a department
   * comes into existence with the person who runs it, and so does a
   * workspace. For every other role the workspace must already exist, so the
   * dropdown is the right control and picking from it is the right act.
   */
  const creatingWorkspace = inviteRole === 'workspace_admin'
  /* Which roles have an Agent Fabric twin, mirroring AGENTCORE_EQUIVALENT on
   * the server. `reviewer` is absent on purpose — Agent Fabric has no
   * reviewer, so there is nothing honest to map it to. `consumer` maps to
   * Agent Fabric's own `consumer` — not `business_user`, which is a
   * differently-permissioned role this checkbox no longer mixes it with. */
  const AGENTCORE_TWIN: Record<string, string> = {
    workspace_admin: 'Department Admin',
    creator: 'Developer',
    consumer: 'Consumer',
  }
  const twin = AGENTCORE_TWIN[inviteRole]
  /* Appointing the workspace's ADMIN in both products is a Super Admin's act;
   * staffing your own workspace is the Workspace Admin's. The server applies
   * the same split. */
  const mayMirror =
    !!twin && (inviteRole !== 'workspace_admin' || data?.acting_role === 'super_admin')

  async function addPerson(e: React.FormEvent) {
    e.preventDefault()
    const emails = parseEmails(invite.emails)
    if (!emails.length) {
      setResults([{ email: '', ok: false, msg: 'Enter at least one email address.' }])
      return
    }
    setBusy(true)
    setNote(null)
    setResults([])

    // THE WORKSPACE IS CREATED ONCE, not once per email. Three new Workspace
    // Admins named in one submit run the SAME workspace; creating it inside
    // the per-email loop would make the second and third collide with the
    // first and report a conflict the operator did not cause.
    let scope = invite.scope_path
    if (creatingWorkspace) {
      try {
        const ws = await api.createHelixWorkspace({ name: invite.workspace_name.trim() })
        scope = ws.scope_path
      } catch (err: any) {
        // Nothing was added. Saying so matters: a failure here that read like
        // a per-email failure would leave the operator wondering which of the
        // addresses landed.
        setResults([{
          email: invite.workspace_name.trim(),
          ok: false,
          msg: err?.message ?? 'the workspace could not be created — nobody was added',
        }])
        setBusy(false)
        return
      }
    }

    // ONE CALL PER EMAIL, SEQUENTIALLY, and each result kept.
    //
    // `POST /admin/people` adds one person; there is no bulk endpoint, and
    // inventing one to serve a textarea would put the partial-failure problem
    // in the database instead of on the screen. Sequential rather than
    // parallel so the control plane sees the same order the operator typed,
    // and so a rate limit refuses the tail rather than a random half.
    //
    // A FAILURE DOES NOT ABORT THE REST. Adding six people and stopping at the
    // second leaves four unexplained; every address gets an answer.
    const out: { email: string; ok: boolean; msg: string }[] = []
    for (const email of emails) {
      try {
        const r = await api.addHelixPerson({
          email,
          role: invite.role,
          scope_path: scope,
          expires_at: invite.expires_at ? new Date(invite.expires_at).toISOString() : null,
          active: invite.active,
          // Sent only when it means something: a Super Admin appointing a
          // Workspace Admin. The server enforces the same rule.
          ...(mayMirror
            ? { products: invite.also_agentcore ? ['helix', 'agentcore'] : ['helix'] }
            : {}),
        })
        out.push({
          email,
          ok: true,
          msg: r.created
            ? `added as ${roleLabel(invite.role)}`
            : 'already in this organisation — the role was granted',
        })
      } catch (err: any) {
        out.push({ email, ok: false, msg: err?.message ?? 'could not be added' })
      }
    }
    setResults(out)
    setBusy(false)
    setRefresh((n) => n + 1)

    const failed = out.filter((r) => !r.ok).length
    if (!failed) {
      setNote(`${out.length} ${out.length === 1 ? 'user' : 'users'} added.`)
      setInvite({ emails: '', role: 'consumer', scope_path: '', expires_at: '',
                  active: true, workspace_name: '', also_agentcore: true })
      setAdding(false)
      setResults([])
    }
    // Some failed: the dialog STAYS OPEN with the per-email list, so the
    // addresses that did not land are still in the box to correct.
  }

  // Activate: Helix gives back its roles and switches the account on; Agent Fabric then gives back its own (same
  // session, same principal id). Somebody with no Agent Fabric account is simply not found there.
  async function activate(id: string, name: string) {
    setBusy(true)
    setNote(null)
    try {
      const hx = await api.activatePerson(id)
      const res = await fetch(`/api/users/${id}/activation`, { method: 'POST', credentials: 'include' })
      const af = await res.json().catch(() => null)
      const given = [...hx.given_back, ...(res.ok ? af?.given_back ?? [] : [])]
        .filter((g: { role: string }) => g.role !== 'consumer')
        .map((g: { role: string; scope: string }) => `${roleLabel(g.role)} (${g.scope})`)
      setNote(`${name} can sign in again.` + (given.length ? ` Roles given back: ${given.join(', ')}.` : '') +
              (res.ok || res.status === 404 ? '' : ` Agent Fabric: ${typeof af?.detail === 'string' ? af.detail : res.status}`))
      setRefresh((n) => n + 1)
    } catch (err: any) {
      setNote(err?.message ?? 'Activating was refused.')
    } finally {
      setBusy(false)
    }
  }

  async function revoke(id: string) {
    setBusy(true)
    setNote(null)
    try {
      await api.revokeHelixRole(id)
      setNote('Revoked. The record of it having been held is kept.')
      setRefresh((n) => n + 1)
    } catch (err: any) {
      setNote(err?.message ?? 'The revocation was refused.')
    } finally {
      setBusy(false)
    }
  }

  // ---- the table's own state ---------------------------------------------
  // Column widths, sort and paging are AgentCore's Admin Page affordances, and
  // they are what the page was missing: a directory you cannot sort, page or
  // widen stops being usable at roughly one screen of people.
  const [widths, setWidths] = useState<Record<ColumnKey, number>>(DEFAULT_WIDTHS)
  const [sortBy, setSortBy] = useState<ColumnKey>('username')
  const [sortAsc, setSortAsc] = useState(true)
  const [page, setPage] = useState(0)
  const [filterTab, setFilterTab] = useState<'role' | 'scope' | 'sort'>('role')
  const [scopeFilter, setScopeFilter] = useState('')

  /**
   * Drag a column edge.
   *
   * Listeners go on `window`, not the handle: the pointer leaves a 2px strip
   * immediately once you start moving, and a handler bound to the strip stops
   * receiving events the moment it does — which reads as the drag "sticking".
   */
  function startResize(e: React.MouseEvent, key: ColumnKey) {
    e.preventDefault()
    const startX = e.clientX
    const startW = widths[key]
    const onMove = (ev: MouseEvent) => {
      const next = Math.max(MIN_WIDTH, startW + ev.clientX - startX)
      setWidths((w) => ({ ...w, [key]: next }))
    }
    const onUp = () => {
      window.removeEventListener('mousemove', onMove)
      window.removeEventListener('mouseup', onUp)
    }
    window.addEventListener('mousemove', onMove)
    window.addEventListener('mouseup', onUp)
  }

  /** One ROW PER BINDING, plus a row for somebody who holds nothing.
   *
   *  A person with two bindings genuinely occupies two rows here — that is what
   *  the Role and Department columns are describing. Collapsing them into one
   *  row would need those two cells to hold lists, and the answer to "who is a
   *  Creator in HR" would stop being a row you can point at.
   *
   *  The unbound person keeps a row with empty role cells. They are invisible
   *  to `/admin/bindings` by definition and are exactly who an administrator
   *  opened this page to find.
   */
  const rows = visible.flatMap((p) =>
    (p.bindings ?? []).length
      ? (p.bindings ?? []).map((b) => ({ person: p, binding: b }))
      : [{ person: p, binding: null as (typeof p.bindings)[number] | null }],
  )

  const scoped = scopeFilter
    ? rows.filter((r) => (r.binding?.scope_path ?? '') === scopeFilter)
    : rows

  const cell = (r: (typeof rows)[number], key: ColumnKey): string => {
    const { person: p, binding: b } = r
    switch (key) {
      case 'username': return p.email ?? p.display_name ?? p.id
      case 'organization': return orgOf(b?.scope_path)
      case 'department': return deptOf(b?.scope_path)
      case 'role': return b?.role ?? ''
      case 'grantedBy': return b?.granted_by_name ?? b?.granted_by ?? ''
      case 'active': return p.status === 'active' ? 'Yes' : p.status === 'deprovisioned' ? 'Removed' : 'No'
      case 'grantedAt': return (b?.granted_at ?? p.created_at ?? '').slice(0, 10)
      case 'updatedAt': return (p.updated_at ?? '').slice(0, 10)
      case 'expiresAt': return b?.expires_at ? b.expires_at.slice(0, 10) : 'Never'
      default: return ''
    }
  }

  const sorted = [...scoped].sort((a, b) => {
    const cmp = cell(a, sortBy).localeCompare(cell(b, sortBy))
    return sortAsc ? cmp : -cmp
  })

  const pageCount = Math.max(1, Math.ceil(sorted.length / PAGE_SIZE))
  const pageIndex = Math.min(page, pageCount - 1)
  const shown = sorted.slice(pageIndex * PAGE_SIZE, pageIndex * PAGE_SIZE + PAGE_SIZE)

  const scopesPresent = [...new Set(
    rows.map((r) => r.binding?.scope_path).filter(Boolean) as string[],
  )].sort()

  return (
    <section className="rounded-2xl border border-ink-900/[0.07] bg-paper">
      {deletingWs && (
        <DeleteWorkspaceDialog
          unitId={deletingWs.id}
          unitName={deletingWs.name}
          onClose={() => setDeletingWs(null)}
          onDone={(message) => {
            setDeletingWs(null)
            setNote(message)
            setRefresh((n) => n + 1)
          }}
        />
      )}
      {showWorkspaces && (
        <div className="border-b border-ink-900/[0.07] px-5 py-3">
          <div className="mb-2 text-[11px] font-semibold uppercase tracking-[0.08em] text-ink-500">
            Workspaces · in Agent Fabric these are the departments
          </div>
          <div className="divide-y divide-ink-900/[0.06] rounded-xl border border-ink-900/[0.08]">
            {departments.filter((w) => w.kind === 'workspace').map((w) => (
              <div key={w.id} className="flex items-center justify-between px-3 py-2 text-[13px] text-ink-900">
                {w.name}
                <button
                  type="button"
                  onClick={() => setDeletingWs({ id: w.id, name: w.name })}
                  className="rounded-md border border-danger/30 px-2.5 py-1 text-[12px] font-medium text-danger hover:bg-danger/[0.06]"
                >
                  Delete
                </button>
              </div>
            ))}
          </div>
        </div>
      )}
      {removing && (
        <DeletePersonDialog
          principalId={removing.id}
          personName={removing.name}
          deactivate={removing.deactivate}
          onClose={() => setRemoving(null)}
          onDone={(message) => {
            setRemoving(null)
            setNote(message)
            setRefresh((n) => n + 1)
          }}
        />
      )}
      {/* THE HEADER — AgentCore's Admin Page, in Helix's type. Shield, title,
          one sentence saying what the page is for. */}
      <div className="border-b border-ink-900/[0.07] px-5 py-4">
        <div className="flex items-center gap-2">
          <ShieldCheck size={17} className="text-ink-900" />
          <h2 className="text-[19px] font-semibold text-ink-900">Admin Page</h2>
        </div>
        <p className="mt-1 text-[13px] text-ink-500">
          Navigate through this section to efficiently oversee all application users. From here,
          you can seamlessly manage user accounts.
        </p>
      </div>

      {note && (
        <div className="border-b border-ink-900/[0.07] bg-paper-50 px-5 py-2 text-[13px] text-ink-700">
          {note}
        </div>
      )}

      {/* THE TOOLBAR */}
      <div className="flex flex-wrap items-center justify-between gap-3 px-5 py-4">
        <div className="flex flex-wrap items-center gap-3">
          <div className="relative">
            <input
              value={query}
              onChange={(e) => { setQuery(e.target.value); setPage(0) }}
              placeholder="Search Username"
              aria-label="Search Username"
              className="h-9 w-80 rounded-md border border-ink-900/[0.12] bg-paper pl-3 pr-9 text-[13px]"
            />
            <button
              type="button"
              onClick={() => query && setQuery('')}
              aria-label={query ? 'Clear search' : 'Search'}
              className="absolute right-2 top-1/2 -translate-y-1/2 text-ink-400 hover:text-ink-700"
            >
              {query ? <X size={15} /> : <Search size={15} />}
            </button>
          </div>
          <button
            type="button"
            onClick={() => { setShowFilters(true); setFilterTab('role') }}
            className="h-9 rounded-md border border-ink-900/[0.12] px-3 text-[13px] font-medium text-ink-700 hover:bg-ink-900/[0.04]"
          >
            Filters
          </button>
          <span className="text-[12px] text-ink-500">
            {data ? `${sorted.length} of ${rows.length} shown` : ' '}
          </span>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => setWidths(DEFAULT_WIDTHS)}
            className="flex h-9 items-center gap-1.5 rounded-md border border-ink-900/[0.12] px-3 text-[13px] font-medium text-ink-700 hover:bg-ink-900/[0.04]"
          >
            <RotateCcw size={14} />
            Reset Widths
          </button>
          <button
            type="button"
            onClick={downloadCsv}
            disabled={!sorted.length}
            className="flex h-9 items-center gap-1.5 rounded-md border border-ink-900/[0.12] px-3 text-[13px] font-medium text-ink-700 hover:bg-ink-900/[0.04] disabled:opacity-50"
          >
            <Download size={14} />
            Download CSV
          </button>
          {data?.acting_role === 'super_admin' && (
            <button
              type="button"
              onClick={() => setShowWorkspaces((v) => !v)}
              className="flex h-9 items-center gap-1.5 rounded-md border border-ink-900/[0.12] px-3 text-[13px] font-medium text-ink-700 hover:bg-ink-900/[0.04]"
            >
              Workspaces
            </button>
          )}
          <button
            type="button"
            disabled={Boolean(cannotGrant)}
            title={cannotGrant ?? undefined}
            onClick={() => setAdding(true)}
            className="h-9 rounded-md bg-brand-500 px-3 text-[13px] font-medium text-white hover:bg-brand-600 disabled:opacity-50"
          >
            New User
          </button>
        </div>
      </div>

      {/* THE FILTER FLYOUT — Role, Scope and Sort, the three axes this
          directory actually has. AgentCore's are Organization, Department and
          Sort; Helix's organisation is implied by the session, and its
          department IS the scope path. */}
      {showFilters && (
        <Portal>
          <div className="fixed inset-0 z-50 flex justify-end">
            <div className="fixed inset-0 bg-ink-900/40" onClick={() => setShowFilters(false)} />
            <div
              ref={filtersRef}
              role="dialog"
              aria-modal="true"
              aria-label="Filters"
              tabIndex={-1}
              className="relative flex h-full w-[440px] flex-col bg-paper shadow-xl"
            >
              <div className="flex items-center justify-between border-b border-ink-900/[0.07] px-5 py-4">
                <h3 className="text-[15px] font-medium text-ink-900">Filters</h3>
                <div className="flex items-center gap-3">
                  <button
                    type="button"
                    onClick={() => {
                      setRoleFilter(''); setScopeFilter('')
                      setSortBy('username'); setSortAsc(true); setPage(0)
                    }}
                    className="text-[13px] text-brand-600 hover:underline"
                  >
                    Clear Filters
                  </button>
                  <button type="button" onClick={() => setShowFilters(false)} aria-label="Close">
                    <X size={16} className="text-ink-400 hover:text-ink-700" />
                  </button>
                </div>
              </div>
              <div className="flex flex-1 overflow-hidden">
                <div className="w-36 border-r border-ink-900/[0.07] bg-paper-50 p-3">
                  <div className="flex flex-col gap-1">
                    {(['role', 'scope', 'sort'] as const).map((tab) => (
                      <button
                        key={tab}
                        type="button"
                        onClick={() => setFilterTab(tab)}
                        className={cx(
                          'rounded-md px-3 py-2 text-left text-[13px] capitalize',
                          filterTab === tab
                            ? 'bg-paper font-semibold text-ink-900 shadow-sm'
                            : 'text-ink-500',
                        )}
                      >
                        {tab}
                      </button>
                    ))}
                  </div>
                </div>
                <div className="flex-1 space-y-3 overflow-auto p-5">
                  {filterTab === 'role' && (
                    <>
                      <h4 className="text-[13px] font-semibold text-ink-900">Role</h4>
                      <select
                        value={roleFilter}
                        onChange={(e) => { setRoleFilter(e.target.value); setPage(0) }}
                        className="h-10 w-full rounded-md border border-ink-900/[0.12] bg-paper px-3 text-[13px]"
                      >
                        <option value="">All Roles</option>
                        {filterableRoles.map((r) => (
                          <option key={r} value={r}>{roleLabel(r)}</option>
                        ))}
                      </select>
                    </>
                  )}
                  {filterTab === 'scope' && (
                    <>
                      <h4 className="text-[13px] font-semibold text-ink-900">Scope</h4>
                      <select
                        value={scopeFilter}
                        onChange={(e) => { setScopeFilter(e.target.value); setPage(0) }}
                        className="h-10 w-full rounded-md border border-ink-900/[0.12] bg-paper px-3 font-mono text-[12px]"
                      >
                        <option value="">All Scopes</option>
                        {scopesPresent.map((sp) => (
                          <option key={sp} value={sp}>{sp}</option>
                        ))}
                      </select>
                      <p className="text-[11.5px] text-ink-500">
                        Agent Fabric calls this the department. It is the same row — the scope a
                        binding sits at is what decides breadth.
                      </p>
                    </>
                  )}
                  {filterTab === 'sort' && (
                    <>
                      <h4 className="text-[13px] font-semibold text-ink-900">Sort</h4>
                      <select
                        value={sortBy}
                        onChange={(e) => setSortBy(e.target.value as ColumnKey)}
                        className="h-10 w-full rounded-md border border-ink-900/[0.12] bg-paper px-3 text-[13px]"
                      >
                        {COLUMNS.filter((c) => c.key !== 'actions').map((c) => (
                          <option key={c.key} value={c.key}>{c.label}</option>
                        ))}
                      </select>
                      <select
                        value={sortAsc ? 'asc' : 'desc'}
                        onChange={(e) => setSortAsc(e.target.value === 'asc')}
                        className="h-10 w-full rounded-md border border-ink-900/[0.12] bg-paper px-3 text-[13px]"
                      >
                        <option value="asc">Ascending</option>
                        <option value="desc">Descending</option>
                      </select>
                    </>
                  )}
                </div>
              </div>
            </div>
          </div>
        </Portal>
      )}

      {/* NEW USER — AgentCore's dialog: Username, Role, Scope, Cancel/Save.
          A modal rather than an inline row, because this form and the
          Grant-role form below both carry Role and Scope; sharing a surface
          with them is how somebody grants one thing believing they added
          another. `Portal` + `useOverlay` give it Escape, focus capture and
          the body scroll lock from the same implementation the drawer uses. */}
      {adding && (
        <Portal>
          <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto p-6">
            <div className="fixed inset-0 bg-ink-900/40" onClick={() => setAdding(false)} />
            <form
              ref={dialogRef}
              role="dialog"
              aria-modal="true"
              aria-label="Add a new user"
              tabIndex={-1}
              onSubmit={addPerson}
              className="relative mt-12 flex w-full max-w-lg flex-col gap-3 rounded-xl border border-ink-900/[0.1] bg-paper p-5 shadow-xl"
            >
              <div className="flex items-start justify-between gap-4">
                <div>
                  <div className="flex items-center gap-2">
                    <h2 className="text-[16px] text-ink-900">New User</h2>
                    <UserPlus size={16} className="text-ink-700" />
                  </div>
                  <p className="mt-0.5 text-[13px] text-ink-500">Add a new user</p>
                </div>
                <button
                  type="button"
                  onClick={() => setAdding(false)}
                  aria-label="Close"
                  className="text-ink-400 hover:text-ink-700"
                >
                  <X size={16} />
                </button>
              </div>

              {/* USERNAMES — plural, and a textarea.
                  A department is added as a group far more often than one
                  person at a time, and the alternative is reopening this modal
                  once per colleague. Comma OR newline because a pasted
                  spreadsheet column arrives as newlines. */}
              <label className="flex flex-col gap-1.5">
                <span className="text-[14px] text-ink-900">
                  Usernames <span className="text-danger">*</span>
                </span>
                <textarea
                  required
                  name="emails"
                  rows={4}
                  value={invite.emails}
                  onChange={(e) => setInvite({ ...invite, emails: e.target.value })}
                  placeholder="Enter multiple emails separated by comma or new line"
                  className="w-full resize-y rounded-md border border-ink-900/[0.15] px-3 py-2 text-[13px]"
                />
                <span className="text-[12px] text-ink-500">
                  Add multiple user emails at once for this workspace role.
                </span>
              </label>

              <div className="flex items-start gap-8">
                <label className="flex items-center gap-2">
                  <span className="text-[14px] text-ink-900">Active</span>
                  <input
                    type="checkbox"
                    name="active"
                    checked={invite.active}
                    onChange={(e) => setInvite({ ...invite, active: e.target.checked })}
                    className="h-4 w-4 accent-brand-500"
                  />
                </label>
                <label className="flex flex-col gap-1.5">
                  <span className="text-[14px] text-ink-900">
                    Role <span className="text-danger">*</span>
                  </span>
                  <select
                    required
                    name="role"
                    value={inviteRole}
                    onChange={(e) => setInvite({ ...invite, role: e.target.value })}
                    className="h-10 min-w-[10rem] rounded-md border border-ink-900/[0.15] px-3 text-[13px]"
                  >
                    {roles.map((r) => (
                      <option key={r} value={r}>{roleLabel(r)}</option>
                    ))}
                  </select>
                </label>
              </div>

              {/* EXPIRY — optional, and it now REACHES something. `valid_to`
                  has always existed on the binding and neither write path
                  accepted it, so a date collected here would have been
                  discarded in transit. */}
              <label className="flex flex-col gap-1.5">
                <span className="text-[14px] text-ink-900">
                  Expiry Date <span className="text-[12px] text-ink-400">(optional)</span>
                </span>
                <input
                  type="date"
                  name="expires_at"
                  value={invite.expires_at}
                  onChange={(e) => setInvite({ ...invite, expires_at: e.target.value })}
                  className="h-10 w-full rounded-md border border-ink-900/[0.15] px-3 text-[13px]"
                />
                <span className="text-[12px] text-ink-500">
                  {invite.expires_at
                    ? `The role lapses on ${invite.expires_at}.`
                    : 'No expiry set — user will not expire.'}
                </span>
              </label>

              {creatingWorkspace ? (
                /* WORKSPACE NAME — a box, not a list, because this workspace
                   does not exist yet. AgentCore does exactly this for a
                   Department Admin, and for the same reason: you are not
                   placing somebody into a department, you are standing one up
                   and putting them in charge of it. */
                <label className="flex flex-col gap-1.5">
                  <span className="text-[14px] text-ink-900">
                    Workspace Name <span className="text-danger">*</span>
                  </span>
                  <input
                    required
                    name="workspace_name"
                    value={invite.workspace_name}
                    onChange={(e) => setInvite({ ...invite, workspace_name: e.target.value })}
                    placeholder="Workspace name"
                    className="h-10 w-full rounded-md border border-ink-900/[0.15] px-3 text-[13px]"
                  />
                  <span className="text-[12px] text-ink-500">
                    The workspace is created and they are made its admin. It is created once,
                    however many people you name above.
                  </span>
                </label>
              ) : null}
              {creatingWorkspace ? null : (
                /* DEPARTMENT — a list, not an ltree path typed by hand.
                   `org.acme.hr` is a machine key, and a typo in it fails with
                   a message about a scope path rather than about a
                   department. The options are scope-narrowed server-side, so
                   every one is a placement this caller may actually make. */
                <label className="flex flex-col gap-1.5">
                  <span className="text-[14px] text-ink-900">
                    Workspace <span className="text-danger">*</span>
                  </span>
                  <select
                    required
                    name="scope_path"
                    value={invite.scope_path}
                    onChange={(e) => setInvite({ ...invite, scope_path: e.target.value })}
                    className="h-10 w-full rounded-md border border-ink-900/[0.15] px-3 text-[13px]"
                  >
                    <option value="">Select workspace</option>
                    {departments.map((d) => (
                      <option key={d.id} value={d.scope_path}>
                        {d.name}
                        {d.kind === 'domain' ? ' — the whole organisation' : ''}
                      </option>
                    ))}
                  </select>
                  {!departments.length && (
                    <span className="text-[12px] text-ink-500">
                      No department is listed for your scope yet.
                    </span>
                  )}
                </label>
              )}

              {mayMirror && (
                <label className="flex items-start gap-2 text-[13px] text-ink-900">
                  <input
                    type="checkbox"
                    className="mt-0.5"
                    checked={invite.also_agentcore}
                    onChange={(e) =>
                      setInvite({ ...invite, also_agentcore: e.target.checked })
                    }
                  />
                  <span>
                    Also add in Agent Fabric
                    <span className="block text-[12px] text-ink-500">
                      The same department is available in Agent Fabric; this person is added
                      there as {twin}.
                    </span>
                  </span>
                </label>
              )}

              {/* PER-EMAIL OUTCOMES. Six addresses can fail in six ways, and a
                  single "some failed" leaves the operator to work out which.
                  The dialog stays open while any line is red, so the addresses
                  that did not land are still in the box above. */}
              {results.length > 0 && (
                <ul className="flex flex-col gap-1 rounded-md border border-ink-900/[0.1] bg-paper-50 p-2.5">
                  {results.map((r) => (
                    <li key={r.email} className="text-[12px]">
                      <span className={r.ok ? 'text-ink-700' : 'text-status-danger'}>
                        {r.email || 'input'}
                      </span>
                      <span className="text-ink-500"> — {r.msg}</span>
                    </li>
                  ))}
                </ul>
              )}

              <p className="text-[12px] text-ink-500">
                No password is set here. They sign in through the usual route, which adopts the
                account by email — an administrator typing somebody's first password is how shared
                credentials start.
              </p>
              <div className="mt-1 flex justify-end gap-2 border-t border-ink-900/[0.07] pt-3">
                <button
                  type="button"
                  onClick={() => setAdding(false)}
                  className="h-9 rounded-md border border-ink-900/[0.12] px-3 text-[13px] font-medium text-ink-700 hover:bg-ink-900/[0.04]"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={busy}
                  className="h-9 rounded-md bg-brand-500 px-3 text-[13px] font-medium text-white hover:bg-brand-600 disabled:opacity-50"
                >
                  Save
                </button>
              </div>
            </form>
          </div>
        </Portal>
      )}

      {loading && <div className="px-5 pb-5"><Loading /></div>}
      {error && <div className="px-5 pb-5"><ErrorNote error={error} /></div>}

      {data && (
        <>
          {rows.length === 0 ? (
            <p className="px-5 pb-5 text-[13px] text-ink-500">No users registered.</p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full table-fixed border-collapse">
                <colgroup>
                  {COLUMNS.map((c) => (
                    <col key={c.key} style={{ width: widths[c.key] }} />
                  ))}
                </colgroup>
                <thead className="bg-paper-50">
                  <tr>
                    {COLUMNS.map((c) => (
                      <th
                        key={c.key}
                        onClick={() => {
                          if (c.key === 'actions') return
                          if (sortBy === c.key) setSortAsc((v) => !v)
                          else { setSortBy(c.key); setSortAsc(true) }
                        }}
                        className={cx(
                          'relative h-10 border-b border-ink-900/[0.07] px-3 text-left text-[11px] font-semibold uppercase tracking-wide text-ink-500',
                          c.key !== 'actions' && 'cursor-pointer select-none hover:text-ink-700',
                        )}
                      >
                        {c.label}
                        {sortBy === c.key && c.key !== 'actions' && (
                          <span className="ml-1 text-ink-400">{sortAsc ? '▲' : '▼'}</span>
                        )}
                        {/* The drag strip. `stopPropagation` so grabbing an
                            edge does not also sort the column you grabbed. */}
                        <div
                          onMouseDown={(e) => { e.stopPropagation(); startResize(e, c.key) }}
                          className="absolute right-0 top-0 h-full w-2 cursor-col-resize"
                        />
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {shown.map((r, i) => (
                    <tr
                      key={`${r.person.id}:${r.binding?.id ?? 'none'}:${i}`}
                      className="border-b border-ink-900/[0.05] hover:bg-ink-900/[0.02]"
                    >
                      <td className="truncate px-3 py-2.5 text-[13px] text-ink-900">
                        <div className="truncate font-medium">{r.person.display_name ?? '—'}</div>
                        <div className="truncate text-[11.5px] text-ink-500">{r.person.email}</div>
                      </td>
                      <td className="truncate px-3 py-2.5 text-[13px] text-ink-700">
                        {cell(r, 'organization') || '—'}
                      </td>
                      <td className="truncate px-3 py-2.5 font-mono text-[12px] text-ink-700">
                        {cell(r, 'department') || '—'}
                      </td>
                      <td className="px-3 py-2.5">
                        {r.binding
                          ? <Chip>{roleLabel(r.binding.role)}</Chip>
                          : <span className="text-[12px] text-ink-400">no role yet</span>}
                      </td>
                      <td className="truncate px-3 py-2.5 text-[13px] text-ink-700">
                        {cell(r, 'grantedBy') || '—'}
                      </td>
                      <td className="px-3 py-2.5">
                        {/* THE SWITCH. Yes -> Deactivate (their work handed over or deleted, roles kept); No or
                            Removed -> Activate (a removed person gets their roles back). */}
                        {r.person.status === 'active' ? (
                          <button
                            type="button"
                            disabled={busy || Boolean(cannotGrant)}
                            onClick={() => setRemoving({ id: r.person.id, name: r.person.display_name || r.person.email || 'this person', deactivate: true })}
                            title={cannotGrant ?? 'Deactivate: hand over their work and switch them off. Their roles stay.'}
                            className="disabled:cursor-default"
                          >
                            <Badge tone="ok">Yes</Badge>
                          </button>
                        ) : (
                          <span className="flex items-center gap-1.5">
                            <Badge tone="muted">{r.person.status === 'deprovisioned' ? 'Removed' : 'No'}</Badge>
                            {!cannotGrant && (
                              <button
                                type="button"
                                disabled={busy}
                                onClick={() => activate(r.person.id, r.person.display_name || r.person.email || 'This person')}
                                title="Activate: they can sign in again, with their roles"
                                className="rounded-md border border-ink-900/[0.12] px-2 py-0.5 text-[11.5px] font-medium text-ink-700 hover:bg-ink-900/[0.04] disabled:opacity-50"
                              >
                                Activate
                              </button>
                            )}
                          </span>
                        )}
                      </td>
                      <td className="px-3 py-2.5 text-[12.5px] tabular-nums text-ink-600">
                        {cell(r, 'grantedAt') || '—'}
                      </td>
                      <td className="px-3 py-2.5 text-[12.5px] tabular-nums text-ink-600">
                        {cell(r, 'updatedAt') || '—'}
                      </td>
                      <td className="px-3 py-2.5 text-[12.5px] tabular-nums text-ink-600">
                        {cell(r, 'expiresAt')}
                      </td>
                      <td className="px-3 py-2.5 text-right">
                        {r.binding && (
                          <button
                            type="button"
                            onClick={() => revoke(r.binding!.id)}
                            disabled={busy || Boolean(cannotGrant)}
                            title={cannotGrant ?? `Revoke ${roleLabel(r.binding.role)} at ${r.binding.scope_path}`}
                            className="rounded-md border border-ink-900/[0.12] px-2.5 py-1 text-[12px] font-medium text-ink-700 hover:bg-ink-900/[0.04] disabled:opacity-50"
                          >
                            Revoke
                          </button>
                        )}
                        {!cannotGrant && (
                          <button
                            type="button"
                            onClick={() => setRemoving({ id: r.person.id, name: r.person.display_name || r.person.email || 'this person' })}
                            disabled={busy}
                            title="Delete this person: hand their work to someone else, or delete it with them"
                            className="ml-1.5 rounded-md border border-danger/30 px-2.5 py-1 text-[12px] font-medium text-danger hover:bg-danger/[0.06] disabled:opacity-50"
                          >
                            Delete
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {/* PAGINATION */}
          {sorted.length > PAGE_SIZE && (
            <div className="flex items-center justify-between border-t border-ink-900/[0.07] px-5 py-3">
              <span className="text-[12px] text-ink-500">
                {pageIndex * PAGE_SIZE + 1}–{Math.min((pageIndex + 1) * PAGE_SIZE, sorted.length)} of{' '}
                {sorted.length}
              </span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setPage((p) => Math.max(0, p - 1))}
                  disabled={pageIndex === 0}
                  className="rounded-md border border-ink-900/[0.12] px-2.5 py-1 text-[12px] text-ink-700 disabled:opacity-40"
                >
                  Previous
                </button>
                <span className="text-[12px] text-ink-500">
                  Page {pageIndex + 1} of {pageCount}
                </span>
                <button
                  type="button"
                  onClick={() => setPage((p) => Math.min(pageCount - 1, p + 1))}
                  disabled={pageIndex >= pageCount - 1}
                  className="rounded-md border border-ink-900/[0.12] px-2.5 py-1 text-[12px] text-ink-700 disabled:opacity-40"
                >
                  Next
                </button>
              </div>
            </div>
          )}

          {/* The grant form, the four floors, the persona cards and the
              action matrix all used to sit here, and are gone: this page is
              the directory. A role is given when the user is added and taken
              back with Revoke in the row.

              WHAT WENT WITH THEM, so it is not found as a surprise: granting a
              role to somebody who ALREADY exists — including somebody outside
              your scope whose principal id you were handed — has no control on
              this page any more. `POST /admin/bindings` is untouched and still
              enforces both ceilings; it simply has no button. It belongs as a
              row action rather than a second form under the table. */}
          {cannotGrant && (
            <p className="px-5 pb-4 text-[12px] text-ink-500">{cannotGrant}</p>
          )}
        </>
      )}
    </section>
  )
}

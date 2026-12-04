import { useCallback, useEffect, useMemo, useState } from 'react'
import * as Dialog from '@radix-ui/react-dialog'
import {
  AlertCircle, Download, Info, Loader2, Plus, Search, ShieldCheck, X,
} from 'lucide-react'
import { cx } from '../../components/ui'
import { apiBlob, apiGet, apiPost, HelixError } from '../../lib/http'
import { PageHeader } from './Layout'
// THE CONSOLE'S FOUR TABS, rendered here rather than reimplemented. They are
// the same data with the same queries; a second copy would drift the first
// time one of them changed.
import { OrgsTab, WorkspacesTab, unitLabel } from './Console'
import * as cp from '../../lib/platform'

/**
 * User Management, in the shape of AgentCore's admin page.
 *
 * The columns are AgentCore's and so is the CSV, so a spreadsheet built
 * against the existing export keeps working when pointed here.
 *
 * WHERE EACH COLUMN COMES FROM, because it explains the blanks. Identity moved
 * to the control plane; authorisation did not. Email, display name, active and
 * last-login are the control plane's own records. Role, department, created-by
 * and expiry are still AgentCore's `agentcore_user` columns, joined on email --
 * so a person who has signed up here but has never been given a product
 * account has a real row with those columns empty. That is the true state of
 * the system, not a failed query, and the banner says so rather than leaving
 * an operator to guess.
 */

const BASE = '/platform/v1/identities'

interface Row {
  /** NULL when the account exists only in a product and has no person row. */
  person_id: string | null
  /** Always present. Identifies the ROW; `person_id` identifies a person. */
  row_key: string
  email: string | null
  display_name: string | null
  credential_active: boolean | null
  product_active: boolean | null
  last_login_at: string | null
  created_at: string | null
  updated_at: string | null
  username: string | null
  role: string | null
  department_name: string | null
  created_by: string | null
  expires_at: string | null
  country: string | null
  organisation: string | null
  is_platform_operator: boolean
}

function message(err: unknown): string {
  const e = HelixError.from(err)
  if (e.status === 401) return 'Your session has expired. Sign in again.'
  if (e.status === 403) return 'That action is restricted to the platform operator.'
  return e.message || 'The control plane refused that.'
}

const day = (s: string | null) => (s ? s.slice(0, 10) : '—')

// The same column, named as each product names it. AgentCore groups people
// into DEPARTMENTS; Helix groups them into WORKSPACES. Showing one product's
// word on the other's tab is the kind of small wrongness that makes an
// operator distrust the whole screen.
/**
 * The two products. `everyone` USED TO BE A THIRD TAB and was removed on
 * request.
 *
 * It is worth knowing what left with it. Signup creates a PERSON and nothing
 * else -- no organisation, no principal, no product account -- which is
 * deliberate: placing somebody in an organisation is the operator's act, in
 * this console. But both tabs below filter to people who already HAVE a
 * product account, so somebody who has just signed up shows under neither and
 * the operator cannot see the person they are meant to place.
 *
 * The API still answers it -- omitting `app` returns every person -- so
 * restoring the tab is a UI change alone if that blind spot ever bites.
 */
type Tab = 'agentcore' | 'helix'

const grouping = (p: Tab) =>
  p === 'helix' ? 'Workspace' : 'Department'
// Display-only label for a product tab. `Tab` values themselves stay
// 'agentcore' | 'helix' because they're sent to the API as the `app` param.
const displayName = (p: Tab) => (p === 'helix' ? 'Context Helix' : 'Agent Fabric')
const isActive = (r: Row) =>
  r.credential_active ?? r.product_active ?? true

export function Users() {
  const [rows, setRows] = useState<Row[]>([])
  const [roles, setRoles] = useState<{ role: string; people: number }[]>([])
  const [query, setQuery] = useState('')
  const [role, setRole] = useState('')
  const [status, setStatus] = useState<'' | 'active' | 'inactive'>('')
  const [loading, setLoading] = useState(true)
  const [downloading, setDownloading] = useState(false)
  const [creating, setCreating] = useState(false)
  const [product, setProduct] = useState<Tab>('agentcore')
  //: TYPED AS THE FULL ORG, because that is what `/orgs` returns — the same
  //: endpoint `cp.listOrgs` calls. It was narrowed to `{id, name}` when this
  //: page only needed a dropdown; the Organisations tab below reads tier,
  //: status and products, and a cast would have rendered four empty columns
  //: from data that was there all along.
  const [orgs, setOrgs] = useState<cp.Org[]>([])
  const [orgsTick, setOrgsTick] = useState(0)     // reload after an org is deleted or restored
  //: WHICH VIEW. `people` is the table this page has always been; the rest are
  //: the Organisations console's own tabs, moved here so one screen answers
  //: "who is in this platform and what may they do" instead of two.
  //: NO `identities` OR `bindings`. Identities was this table with two columns
  //: — a strict subset — and Role bindings is one row per GRANT rather than per
  //: person. Both still exist on the Organisations console; what is gone is the
  //: second place to find them.
  const [view, setView] = useState<'people' | 'orgs' | 'scopes'>('people')
  //: The console tabs are per-ORGANISATION. One org needs no picker; the
  //: selector below appears only when there is a choice to make.
  const [orgId, setOrgId] = useState('')
  const [error, setError] = useState<string | null>(null)

  const params = useMemo(() => {
    const p: Record<string, string> = {}
    if (query.trim()) p.q = query.trim()
    if (role) p.role = role
    if (status) p.active = String(status === 'active')
    // Always sent now: every remaining tab IS a product.
    p.app = product
    return p
  }, [query, role, status, product])

  const load = useCallback(async () => {
    setLoading(true)
    try {
      setRows(await apiGet<Row[]>('', params, { base: BASE }))
      setError(null)
    } catch (e) {
      setError(message(e))
    } finally {
      setLoading(false)
    }
  }, [params])

  // Debounced, because this fires on every keystroke in the search box and
  // each one is a database query across every person on the platform.
  useEffect(() => {
    const t = setTimeout(() => void load(), 250)
    return () => clearTimeout(t)
  }, [load])

  useEffect(() => {
    apiGet<{ role: string; people: number }[]>('/roles', undefined, { base: BASE })
      .then(setRoles)
      .catch(() => setRoles([]))
  }, [])

  // THE ORGANISATIONS THEMSELVES, not the ones mentioned by user rows. The
  // dialog used to derive its list from `r.organisation`, and since only a
  // person with a product account has one, 125 organisations rendered as
  // "none exist yet".
  useEffect(() => {
    apiGet<cp.Org[]>('/orgs', { app: product }, { base: '/platform/v1' })
      .then((rows) => {
        setOrgs(rows)
        // Keep the current selection if it survives the product switch;
        // otherwise fall to the first. Resetting every time would throw the
        // operator out of the org they were working in.
        setOrgId((cur) => (rows.some((o) => o.id === cur) ? cur : rows[0]?.id ?? ''))
      })
      .catch(() => setOrgs([]))
  }, [product, orgsTick])

  async function download() {
    setDownloading(true)
    try {
      // Sends the SAME params the table is showing. An export that quietly
      // ignores the active filter hands someone a file that disagrees with
      // their screen, and they find out downstream.
      const blob = await apiBlob('/export-csv', params, { base: BASE })
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = 'users_export.csv'
      a.click()
      URL.revokeObjectURL(url)
    } catch (e) {
      setError(message(e))
    } finally {
      setDownloading(false)
    }
  }

  const unlinked = rows.filter((r) => !r.role).length

  return (
    <>
      <PageHeader
        title="User Management"
        subtitle="People holding a role in each product, with the account they are matched to."
        actions={
          <>
            <button
              onClick={() => setCreating(true)}
              className="inline-flex items-center gap-1.5 rounded-md bg-c-brand px-3 py-2 text-[13px] font-semibold text-white hover:opacity-90"
            >
              <Plus size={14} /> New User
            </button>
            <button
              onClick={download}
              disabled={downloading || rows.length === 0}
              className="inline-flex items-center gap-1.5 rounded-md border border-c-border px-3 py-2 text-[13px] hover:bg-c-muted disabled:opacity-50"
            >
              {downloading ? (
                <Loader2 size={14} className="animate-spin" />
              ) : (
                <Download size={14} />
              )}
              Download CSV
            </button>
          </>
        }
      />

      {error && (
        <div className="mb-5 flex items-start gap-2.5 rounded-md border border-c-danger/30 bg-c-danger/[0.08] px-3 py-2.5">
          <AlertCircle size={15} className="mt-px shrink-0 text-c-danger" />
          <p className="text-[12.5px] text-c-fg">{error}</p>
        </div>
      )}

      <div className="mb-4 inline-flex overflow-hidden rounded-md border border-c-border">
        {(['agentcore', 'helix'] as const).map((a) => (
          <button
            key={a}
            onClick={() => {
              setProduct(a)
              setRole('')
            }}
            className={cx(
              'px-4 py-2 text-[13px] font-medium transition-colors',
              product === a ? 'bg-c-accent text-c-accent-fg' : 'text-c-muted-fg hover:bg-c-muted',
            )}
          >
            {displayName(a)}
          </button>
        ))}
      </div>

      {/* WORKING IN — only when there is a choice. The console tabs below are
          per-organisation; a select with one option is a control that cannot
          do anything, and this deployment has one org. */}
      {orgs.length > 1 && view !== 'people' && (
        <label className="mb-4 block max-w-[380px]">
          <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-c-muted-fg">
            Working in
          </span>
          <select
            value={orgId}
            onChange={(e) => setOrgId(e.target.value)}
            className="mt-1.5 w-full rounded-md border border-c-border bg-c-card px-3 py-2.5 text-[14px] text-c-fg focus:border-c-ring focus:outline-none"
          >
            {orgs.map((o) => (
              <option key={o.id} value={o.id}>{o.name}</option>
            ))}
          </select>
        </label>
      )}

      {/* ONE SCREEN FOR PEOPLE AND ACCESS. These four were the Organisations
          console, a second page reached from the rail that answered the same
          question from a different angle — and its own Users tab was this
          table with seven fewer columns and no filters. Moved here so the
          answer is in one place. */}
      <nav className="mb-4 flex flex-wrap gap-1 border-b border-c-border">
        {([
          ['people', 'Users'],
          ['scopes', unitLabel(product)],
          ['orgs', 'Organisations'],
        ] as const).map(([k, label]) => (
          <button
            key={k}
            onClick={() => setView(k)}
            className={cx(
              'border-b-2 px-4 py-2.5 text-[13px] font-semibold transition-colors',
              view === k
                ? 'border-c-brand text-c-fg'
                : 'border-transparent text-c-muted-fg hover:text-c-fg',
            )}
          >
            {label}
          </button>
        ))}
      </nav>

      {view !== 'people' && (
        !orgId ? (
          <p className="py-8 text-[13px] text-c-muted-fg">
            No organisation in {displayName(product)} yet.
          </p>
        ) : view === 'orgs' ? (
          <OrgsTab orgs={orgs} onChanged={() => setOrgsTick((n) => n + 1)} />
        ) : (
          <WorkspacesTab orgId={orgId} product={product} />
        )
      )}

      {view === 'people' && (
        <>
        <div className="mb-4 flex flex-wrap items-center gap-2.5">
          <label className="relative">
            <Search
              size={14}
              className="absolute left-2.5 top-1/2 -translate-y-1/2 text-c-muted-fg"
            />
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search email, name or username…"
              className="w-[280px] rounded-md border border-c-border bg-c-card py-2 pl-8 pr-3 text-[13px] text-c-fg placeholder:text-c-placeholder focus:border-c-ring focus:outline-none"
            />
          </label>

          <select
            value={role}
            onChange={(e) => setRole(e.target.value)}
            className="rounded-md border border-c-border bg-c-card px-3 py-2 text-[13px] text-c-fg focus:border-c-ring focus:outline-none"
          >
            <option value="">All roles</option>
            {roles.map((r) => (
              <option key={r.role} value={r.role}>
                {r.role} ({r.people})
              </option>
            ))}
          </select>

          <select
            value={status}
            onChange={(e) => setStatus(e.target.value as typeof status)}
            className="rounded-md border border-c-border bg-c-card px-3 py-2 text-[13px] text-c-fg focus:border-c-ring focus:outline-none"
          >
            <option value="">Any status</option>
            <option value="active">Active</option>
            <option value="inactive">Inactive</option>
          </select>

          <span className="ml-auto text-[12.5px] text-c-muted-fg">
            {loading ? 'Loading…' : `${rows.length} user${rows.length === 1 ? '' : 's'}`}
          </span>
        </div>

        <div className="overflow-x-auto rounded-md border border-c-border">
          <table className="w-full min-w-[1000px] border-collapse text-[13px]">
            <thead>
              <tr className="border-b border-c-border bg-c-muted/40">
                {['User', 'Organisation', grouping(product), 'Role', 'Active',
                  'Created By', 'Created', 'Updated', 'Expires'].map((h) => (
                  <th
                    key={h}
                    className="whitespace-nowrap px-3 py-2 text-left text-[11px] font-semibold uppercase tracking-[0.08em] text-c-muted-fg"
                  >
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {loading ? (
                <tr>
                  <td colSpan={9} className="px-3 py-6 text-c-muted-fg">
                    <span className="flex items-center gap-2">
                      <Loader2 size={13} className="animate-spin" /> Loading…
                    </span>
                  </td>
                </tr>
              ) : rows.length === 0 ? (
                <tr>
                  <td colSpan={9} className="px-3 py-8 text-center text-c-muted-fg">
                    {`No ${product} user matches those filters.`}
                  </td>
                </tr>
              ) : (
                rows.map((r) => (
                  <tr
                    key={r.row_key}
                    className="border-b border-c-border/60 last:border-0"
                  >
                    <td className="px-3 py-2.5">
                      <div className="flex items-center gap-1.5">
                        <span className="font-medium">
                          {r.display_name || r.username || '—'}
                        </span>
                        {r.is_platform_operator && (
                          <span
                            title="Platform operator"
                            className="inline-flex items-center gap-1 rounded-full border border-c-accent/40 px-1.5 py-0.5 text-[10.5px] text-c-accent"
                          >
                            <ShieldCheck size={10} /> operator
                          </span>
                        )}
                      </div>
                      <div className="text-[11.5px] text-c-muted-fg">{r.email}</div>
                    </td>
                    <td className="px-3 py-2.5 text-c-muted-fg">{r.organisation || '—'}</td>
                    <td className="px-3 py-2.5 text-c-muted-fg">
                      {r.department_name || '—'}
                    </td>
                    <td className="px-3 py-2.5">
                      {r.role ? (
                        <span className="rounded-full bg-c-muted px-2 py-0.5 text-[11.5px]">
                          {r.role}
                        </span>
                      ) : (
                        <span className="text-c-muted-fg">—</span>
                      )}
                    </td>
                    <td className="px-3 py-2.5">
                      <span
                        className={cx(
                          'rounded-full border px-2 py-0.5 text-[11.5px]',
                          isActive(r)
                            ? 'border-emerald-500/40 text-emerald-500'
                            : 'border-c-danger/40 text-c-danger',
                        )}
                      >
                        {isActive(r) ? 'Active' : 'Inactive'}
                      </span>
                    </td>
                    <td className="max-w-[180px] truncate px-3 py-2.5 text-c-muted-fg">
                      {r.created_by || '—'}
                    </td>
                    <td className="whitespace-nowrap px-3 py-2.5 text-c-muted-fg">
                      {day(r.created_at)}
                    </td>
                    <td className="whitespace-nowrap px-3 py-2.5 text-c-muted-fg">
                      {day(r.updated_at)}
                    </td>
                    <td className="whitespace-nowrap px-3 py-2.5 text-c-muted-fg">
                      {day(r.expires_at)}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
        </>
      )}

      {creating && (
        <NewUser
          existingOrgs={orgs.map((x) => x.name).sort()}
          product={product}
          onClose={() => setCreating(false)}
          onDone={() => {
            setCreating(false)
            void load()
          }}
        />
      )}

      {!loading && rows.length === 0 && (
        // A PRODUCT TAB BEING EMPTY IS NOT THE SAME AS NOBODY BEING HERE, and
        // this note used to send the reader to the Everyone tab. That tab is
        // gone, so it says the true thing instead: somebody who has signed up
        // and is in no organisation holds no product role and appears on
        // neither tab.
        <div className="mb-4 rounded-md border border-c-border bg-c-muted/40 px-3 py-2.5 text-[12.5px] text-c-muted-fg">
          Nobody holds a {displayName(product)} role yet. Somebody who has signed up but is
          not in an organisation holds no product role and is not listed on
          either tab — add them to an organisation and they gain the {displayName(product)}
          floor.
        </div>
      )}

      {!loading && product === 'agentcore' && unlinked > 0 && (
        <div className="mt-4 flex items-start gap-2.5 rounded-md border border-blue-500/25 bg-blue-500/[0.07] px-3 py-2.5">
          <Info size={15} className="mt-px shrink-0 text-blue-400" />
          <p className="text-[12.5px] leading-relaxed text-c-fg">
            {unlinked} of {rows.length} {unlinked === 1 ? 'person has' : 'people have'}{' '}
            no product account, so Organisation, Department, Role, Created By and
            Expires are blank for {unlinked === 1 ? 'them' : 'those rows'}. Those
            five columns still belong to Agent Fabric and are matched on email —
            authentication moved to the control plane, authorisation has not.
          </p>
        </div>
      )}
    </>
  )
}

// --------------------------------------------------------------------------

//: THE ONLY ROLE THIS DIALOG GRANTS.
//:
//: The list was the whole vocabulary — root, department_admin, developer,
//: business_user, consumer, leader_executive — and offering it here was
//: offering the wrong job. This console belongs to the platform operator, and
//: what they do is stand an organisation up with somebody who can then run it.
//: Everything below Super Admin is granted INSIDE the product, by the person
//: who administers that department or workspace and knows who should hold it.
//:
//: `root` was the most wrong of them: an operator could mint a second platform
//: operator from a form whose stated purpose is adding a user to an
//: organisation.
const GRANTED_ROLE = 'super_admin'

/**
 * Add somebody to an organisation and give them a role.
 *
 * NOT "create a user". The person already exists -- they signed up, which is
 * the only place an account and its name are created. This dialog answers the
 * question signup deliberately leaves open: WHICH ORGANISATION, and with what
 * role. That is why there are no name fields on it.
 *
 * THE ORGANISATION IS PART OF THIS FORM, not a prerequisite. On a fresh
 * deployment there are no organisations at all, and a New User dialog that
 * makes you pick one is a dead end — the operator has to go elsewhere and
 * create one first, which is the step that makes a console feel like a
 * database. So the field is a free-text name with the existing ones offered as
 * suggestions, and the backend creates it when the name is new.
 *
 * The form says WHICH of the two is about to happen, because "created a second
 * organisation by accident" is the failure this design invites. It decides that
 * the way the backend decides it — on the derived scope label, not the raw
 * string — so the preview cannot claim "joins the existing" for a name the
 * server will treat as new.
 */
function NewUser({
  existingOrgs,
  product,
  onClose,
  onDone,
}: {
  existingOrgs: string[]
  product: 'agentcore' | 'helix'
  onClose: () => void
  onDone: () => void
}) {
  const [username, setUsername] = useState('')
  const [isActive, setIsActive] = useState(true)
  const [expiresAt, setExpiresAt] = useState('')
  // Default to the first existing organisation. Opening on 'create a new
  // one' when 125 already exist is how duplicates get made.
  const [makeNew, setMakeNew] = useState(existingOrgs.length === 0)
  const [orgName, setOrgName] = useState(existingOrgs[0] ?? '')
  const [orgDescription, setOrgDescription] = useState('')
  // BOTH, because an organisation is a tenant of the PLATFORM and the common
  // case is that it uses both products. Defaulting to agentcore alone meant a
  // Context Helix operator creating an org from this dialog silently produced
  // one Helix could not see, and the tick that would have fixed it only
  // appeared after they typed a name.
  const [orgProducts, setOrgProducts] = useState<string[]>(['agentcore', 'helix'])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const label = (v: string) =>
    v.trim().toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '')
  // Even in "create" mode a name may collide with one that exists — compared
  // on the derived scope label, the way the backend compares it, so the form
  // cannot promise a new organisation the server will merge into an old one.
  const collides =
    makeNew && existingOrgs.some((o) => label(o) === label(orgName))
  const willCreateOrg = makeNew && orgName.trim().length > 0 && !collides

  //: WHAT TO SHOW, which is not the same question as what will happen.
  //:
  //: The product ticks were rendered on `willCreateOrg`, so they appeared only
  //: after a name had been typed — the fields moved under the operator's
  //: cursor mid-form, and until then the dialog gave no hint that "which
  //: products" was even a question it would ask.
  //:
  //: Ticking "create a new organisation" is the moment the answer becomes
  //: relevant, so that is when they appear. A COLLIDING name still hides them,
  //: because then nothing is created and the user joins the existing
  //: organisation — offering to choose products for an org that already has
  //: them would be a control with no effect.
  const askingAboutANewOrg = makeNew && !collides

  async function submit() {
    setBusy(true)
    setError(null)
    try {
      await apiPost(
        '',
        {
          username: username.trim(),
          // first_name / last_name are NOT sent. The server treats them as
          // optional and only fills blanks, so omitting them leaves whatever
          // the person set at signup untouched -- which is the point.
          role: GRANTED_ROLE,
          is_active: isActive,
          expires_at: expiresAt || null,
          organisation_name: orgName.trim(),
          organisation_description: orgDescription.trim() || null,
          organisation_products: orgProducts,
        },
        { base: BASE },
      )
      onDone()
    } catch (e) {
      setError(message(e))
    } finally {
      setBusy(false)
    }
  }

  const ready =
    username.trim().length > 2 &&
    orgName.trim().length > 0 &&
    (!willCreateOrg || orgProducts.length > 0)

  return (
    <Dialog.Root open onOpenChange={(o) => !o && onClose()}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-40 bg-black/50" />
        <Dialog.Content data-console-dialog className="fixed left-1/2 top-1/2 z-50 max-h-[88vh] w-[92vw] max-w-[560px] -translate-x-1/2 -translate-y-1/2 overflow-y-auto rounded-2xl border border-c-border bg-c-card p-6 shadow-xl">
          <div className="mb-1 flex items-start justify-between gap-4">
            <Dialog.Title className="text-[16px] font-semibold">New User</Dialog.Title>
            <Dialog.Close className="rounded p-1 text-c-muted-fg hover:bg-c-muted">
              <X size={16} />
            </Dialog.Close>
          </div>
          <p className="mb-4 text-[12.5px] text-c-muted-fg">
            Creates the account and, if the organisation is new, the organisation
            with it.
          </p>

          {error && (
            <div className="mb-4 flex items-start gap-2.5 rounded-md border border-c-danger/30 bg-c-danger/[0.08] px-3 py-2.5">
              <AlertCircle size={15} className="mt-px shrink-0 text-c-danger" />
              <p className="text-[12.5px]">{error}</p>
            </div>
          )}

          <label className="mb-1.5 block text-[12px] font-medium">
            Username <span className="text-c-danger">*</span>
          </label>
          <input
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            placeholder="person@company.com"
            className="mb-4 w-full rounded-md border border-c-border bg-c-bg px-3 py-2 text-[13px] text-c-fg placeholder:text-c-placeholder focus:border-c-ring focus:outline-none"
          />

          {/* NO NAME FIELDS, DELIBERATELY.
              This dialog places somebody in an ORGANISATION and gives them a
              role. It does not create the person -- signup does that, and
              signup is where they type their own name.

              Asking for it here offered an operator a second place to spell
              somebody's name, which is one place too many: whichever was typed
              last would win, and a colleague's own spelling would be
              overwritten by a guess made from their email address. The address
              is the identity; the name belongs to the person. */}
          <div className="mb-4 flex flex-wrap items-end gap-4">
            <label className="flex items-center gap-2 text-[13px]">
              <input
                type="checkbox"
                checked={isActive}
                onChange={(e) => setIsActive(e.target.checked)}
              />
              Active
            </label>
            {/* STATED, NOT CHOSEN. A select with one option is a control that
                cannot do anything — it invites a click and answers with the
                value already showing. The field still appears because the role
                is part of what this form does and hiding it would leave the
                operator guessing what the account comes out as. */}
            <div className="min-w-[190px] flex-1">
              <label className="mb-1.5 block text-[12px] font-medium">Role</label>
              <div className="w-full rounded-md border border-c-border bg-c-muted px-3 py-2 text-[13px] text-c-fg">
                super admin
              </div>
              <p className="mt-1 text-[11.5px] text-c-muted-fg">
                This console grants one role. Department and developer roles are
                given inside the product, by whoever administers that scope.
              </p>
            </div>
          </div>

          <label className="mb-1.5 block text-[12px] font-medium">
            Expiry date <span className="text-c-muted-fg">(optional)</span>
          </label>
          <input
            type="date"
            value={expiresAt}
            onChange={(e) => setExpiresAt(e.target.value)}
            className="mb-1 w-full rounded-md border border-c-border bg-c-bg px-3 py-2 text-[13px] text-c-fg focus:border-c-ring focus:outline-none"
          />
          <p className="mb-4 text-[11.5px] text-c-muted-fg">
            {expiresAt
              ? 'Access ends ' + expiresAt + '.'
              : 'No expiry — the account will not expire.'}
          </p>

          <label className="mb-1.5 block text-[12px] font-medium">
            Organisation <span className="text-c-danger">*</span>
          </label>

          {existingOrgs.length > 0 && (
            <label className="mb-2 flex items-center gap-2 text-[12.5px]">
              <input
                type="checkbox"
                checked={makeNew}
                onChange={(e) => {
                  setMakeNew(e.target.checked)
                  setOrgName(e.target.checked ? '' : (existingOrgs[0] ?? ''))
                }}
              />
              Create a new organisation instead of choosing one
            </label>
          )}

          {makeNew ? (
            <input
              value={orgName}
              onChange={(e) => setOrgName(e.target.value)}
              placeholder="Organization name"
              className="w-full rounded-md border border-c-border bg-c-bg px-3 py-2 text-[13px] text-c-fg placeholder:text-c-placeholder focus:border-c-ring focus:outline-none"
            />
          ) : (
            <select
              value={orgName}
              onChange={(e) => setOrgName(e.target.value)}
              className="w-full rounded-md border border-c-border bg-c-bg px-3 py-2 text-[13px] text-c-fg focus:border-c-ring focus:outline-none"
            >
              {existingOrgs.map((o) => (
                <option key={o} value={o}>
                  {o}
                </option>
              ))}
            </select>
          )}

          <p className="mb-4 mt-1 text-[11.5px] text-c-muted-fg">
            {existingOrgs.length === 0
              ? 'No organisation exists in ' + displayName(product) + ' yet — this will create the first one.'
              : collides
                ? '"' + orgName.trim() + '" already exists — the user will join it rather than a new one being created.'
                : makeNew
                  ? orgName.trim()
                    ? '"' + orgName.trim() + '" will be created.'
                    : 'Type a name for the new organisation.'
                  : existingOrgs.length + ' organisation(s) in ' + displayName(product) + '. The user joins the one selected.'}
          </p>

          {askingAboutANewOrg && (
            <>
              <label className="mb-1.5 block text-[12px] font-medium">
                Which products is it for? <span className="text-c-danger">*</span>
              </label>
              <div className="mb-4 flex gap-4">
                {(['agentcore', 'helix'] as const).map((a) => (
                  <label key={a} className="flex items-center gap-2 text-[13px]">
                    <input
                      type="checkbox"
                      checked={orgProducts.includes(a)}
                      onChange={(e) =>
                        setOrgProducts((prev) =>
                          e.target.checked
                            ? [...prev, a]
                            : prev.filter((x) => x !== a),
                        )
                      }
                    />
                    {displayName(a)}
                  </label>
                ))}
              </div>
              <label className="mb-1.5 block text-[12px] font-medium">
                Organisation description <span className="text-c-muted-fg">(optional)</span>
              </label>
              <input
                value={orgDescription}
                onChange={(e) => setOrgDescription(e.target.value)}
                placeholder="What this organisation is"
                className="mb-4 w-full rounded-md border border-c-border bg-c-bg px-3 py-2 text-[13px] text-c-fg placeholder:text-c-placeholder focus:border-c-ring focus:outline-none"
              />
            </>
          )}

          <div className="flex justify-end gap-2">
            <button
              onClick={onClose}
              className="rounded-md border border-c-border px-3 py-2 text-[13px] hover:bg-c-muted"
            >
              Cancel
            </button>
            <button
              onClick={submit}
              disabled={!ready || busy}
              className="inline-flex items-center gap-1.5 rounded-md bg-c-brand px-3 py-2 text-[13px] font-semibold text-white hover:opacity-90 disabled:opacity-50"
            >
              {busy && <Loader2 size={13} className="animate-spin" />} Save
            </button>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  )
}

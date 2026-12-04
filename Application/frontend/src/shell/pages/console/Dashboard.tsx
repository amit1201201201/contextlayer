import { useEffect, useState } from 'react'
import { AlertCircle, Building2, Loader2, Network, Package } from 'lucide-react'
import { cx } from '../../components/ui'
import { apiGet, HelixError } from '../../lib/http'
import { PageHeader } from './Layout'

/**
 * The console dashboard: what exists, and whether it is working.
 *
 * DELIBERATELY NOT AgentCore's root dashboard. That one reports % of agents
 * with guardrails, RAG and HITL — product facts the control plane does not own
 * and could only guess at. What it owns is tenancy, identity, access, the
 * dependency inventory, releases and its own schema, and those are what is
 * here.
 *
 * NOTHING IS ESTIMATED. Every figure is a COUNT(*) the operator can go and
 * verify on the page it links to — the moment a dashboard number and its list
 * disagree, both stop being believed. That is also why a zero is rendered as a
 * zero with an explanation rather than hidden: "helix has never reported"
 * is a fact worth showing, and an empty panel would read as a broken query.
 */

interface Overview {
  organisations: {
    total: number
    agentcore: number
    helix: number
    both: number
    not_active: number
  }
  people: {
    total: number
    with_account: number
    with_credential: number
    operators: number
  }
  by_app: Record<
    string,
    {
      roles: number
      grants: number
      actions: number
      packages: number
      services: number
      last_reported: string | null
      releases: number
      current_version: string | null
    }
  >
  scoped: {
    scope_units: number
    scope_agentcore: number
    scope_helix: number
    role_bindings: number
    active_sessions: number
  }
  health: { revision: string | null; degrades_when_impaired: string[] }
}

function since(iso: string | null): string {
  if (!iso) return 'never'
  const mins = Math.floor((Date.now() - new Date(iso).getTime()) / 60000)
  if (mins < 1) return 'just now'
  if (mins < 60) return `${mins}m ago`
  const hours = Math.floor(mins / 60)
  if (hours < 24) return `${hours}h ago`
  return `${Math.floor(hours / 24)}d ago`
}

export function Dashboard() {
  const [data, setData] = useState<Overview | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    apiGet<Overview>('', undefined, { base: '/platform/v1/overview' })
      .then(setData)
      .catch((e) => setError(HelixError.from(e).message))
  }, [])

  if (error) {
    return (
      <>
        <PageHeader title="Dashboard" />
        <div className="flex items-start gap-2.5 rounded-md border border-c-danger/30 bg-c-danger/[0.08] px-3 py-2.5">
          <AlertCircle size={15} className="mt-px shrink-0 text-c-danger" />
          <p className="text-[12.5px] text-c-fg">{error}</p>
        </div>
      </>
    )
  }

  if (!data) {
    return (
      <>
        <PageHeader title="Dashboard" />
        <span className="flex items-center gap-2 text-[13px] text-c-muted-fg">
          <Loader2 size={13} className="animate-spin" /> Loading…
        </span>
      </>
    )
  }

  const { organisations: o, people: u, by_app: apps, scoped: sc } = data

  return (
    <>
      <PageHeader
        title="Dashboard"
        subtitle="What this platform holds, and whether anything has gone quiet. Every figure is counted, not sampled."
      />

      <Section
        icon={Building2}
        title="Tenancy and identity"
        detail="Who the platform knows and which organisations they belong to. Both products read these same records."
        chip="3 KPIs"
      >
        <div className="grid gap-4 sm:grid-cols-3">
          <Kpi n={1} label="Organisations" value={o.total}>
            {o.agentcore} Agent Fabric · {o.helix} Context Helix
            {o.both > 0 && ` · ${o.both} in both`}
            {o.not_active > 0 && (
              <span className="text-c-danger"> · {o.not_active} not active</span>
            )}
          </Kpi>
          <Kpi n={2} label="People" value={u.total}>
            {u.with_account} with a product account · {u.total - u.with_account}{' '}
            identity only
          </Kpi>
          <Kpi n={3} label="Platform operators" value={u.operators}>
            {u.operators === 1
              ? 'one account can administer this platform'
              : 'accounts that can administer this platform'}
          </Kpi>
        </div>
      </Section>

      <Section
        icon={Network}
        title="Scope and access"
        detail="How each organisation is divided, and who may act inside it. Counted through a database function because these tables are tenant-protected — see migration 0011."
        chip="3 KPIs"
      >
        <div className="grid gap-4 sm:grid-cols-3">
          <Kpi n={1} label="Departments / workspaces" value={sc.scope_units}>
            {sc.scope_agentcore} in Agent Fabric organisations ·{' '}
            {sc.scope_helix} in Context Helix. Agent Fabric calls them departments; Context Helix
            calls them workspaces — one table, two vocabularies.
          </Kpi>
          <Kpi n={2} label="Role bindings" value={sc.role_bindings}>
            live grants only — revoked and expired bindings are excluded,
            because they permit nothing
          </Kpi>
          {/* No approvals KPI: the platform approval engine and its five
              tables were removed in 0015. Approvals belong to AgentCore and
              Helix, and the control plane no longer has a number to show. */}
          <Kpi n={3} label="Active sessions" value={sc.active_sessions}>
            unexpired and not revoked — people signed in right now
          </Kpi>
        </div>
      </Section>

      <Section
        icon={Package}
        title="By product"
        detail="What each product has set up and whether its services are still reporting. Every figure is a live count; nothing here is sampled or cached."
        chip="7 columns"
      >
      <div className="overflow-x-auto rounded-md border border-c-border">
        <table className="w-full min-w-[720px] border-collapse text-[13px]">
          <thead>
            <tr className="border-b border-c-border bg-c-muted/40">
              {['Product', 'Roles', 'Actions', 'Grants', 'Packages',
                'Services', 'Last report', 'Release'].map((h) => (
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
            {(['agentcore', 'helix'] as const).map((a) => {
              const x = apps[a]
              return (
                <tr key={a} className="border-b border-c-border/60 last:border-0">
                  <td className="px-3 py-2.5 font-medium">{a === 'helix' ? 'Context Helix' : 'Agent Fabric'}</td>
                  <td className="px-3 py-2.5">{x.roles}</td>
                  <td className="px-3 py-2.5">{x.actions}</td>
                  <td className="px-3 py-2.5">{x.grants}</td>
                  <td className="px-3 py-2.5">{x.packages}</td>
                  <td className="px-3 py-2.5">{x.services}</td>
                  <td
                    className={cx(
                      'px-3 py-2.5',
                      x.last_reported ? 'text-c-muted-fg' : 'text-c-danger',
                    )}
                  >
                    {since(x.last_reported)}
                  </td>
                  <td className="px-3 py-2.5">
                    {x.current_version ? `v${x.current_version}` : (
                      <span className="text-c-muted-fg">never shipped</span>
                    )}
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>

      {/* WHAT THE COLUMNS MEAN. "Grants: 221" is meaningless to anyone who has
          not read the schema, and a dashboard figure nobody can interpret is
          decoration. One line each, in the table's own order. */}
      <dl className="mt-4 grid gap-x-8 gap-y-2 sm:grid-cols-2">
        {COLUMN_HELP.map(([term, meaning]) => (
          <div key={term} className="flex gap-2 text-[12px] leading-relaxed">
            <dt className="shrink-0 font-medium text-c-fg">{term}</dt>
            <dd className="text-c-muted-fg">— {meaning}</dd>
          </div>
        ))}
      </dl>
      </Section>

    </>
  )
}


/**
 * A titled group of KPIs — the shape of AgentCore's root dashboard: an accent
 * rail down the left, an icon tile, a one-line explanation of what the group
 * is for, and a count chip. Ported because an operator who knows that screen
 * should not have to learn a second one.
 */
function Section({
  icon: Icon,
  title,
  detail,
  chip,
  children,
}: {
  icon: typeof Building2
  title: string
  detail: string
  chip?: string
  children: React.ReactNode
}) {
  return (
    <section className="mb-6 overflow-hidden rounded-md border border-c-border border-l-[3px] border-l-c-brand bg-c-card">
      <div className="flex items-start gap-3 border-b border-c-border px-4 py-3.5">
        <span className="grid h-9 w-9 shrink-0 place-items-center rounded-md bg-c-muted text-c-brand">
          <Icon size={17} />
        </span>
        <div className="min-w-0 flex-1">
          <p className="text-[14.5px] font-semibold leading-tight">{title}</p>
          <p className="mt-0.5 text-[12.5px] leading-relaxed text-c-muted-fg">
            {detail}
          </p>
        </div>
        {chip && (
          <span className="shrink-0 rounded-full border border-c-border px-2.5 py-1 text-[11px] font-medium text-c-muted-fg">
            {chip}
          </span>
        )}
      </div>
      <div className="p-4">{children}</div>
    </section>
  )
}

/** A numbered KPI, as in the source: the ordinal, the label, then the figure. */
function Kpi({
  n,
  label,
  value,
  children,
}: {
  n: number
  label: string
  value: string | number
  children?: React.ReactNode
}) {
  return (
    <div className="rounded-md border border-c-border p-4">
      <div className="mb-2.5 flex items-center gap-2">
        <span className="grid h-5 w-5 place-items-center rounded-full bg-c-brand text-[11px] font-semibold text-white">
          {n}
        </span>
        <span className="text-[11px] font-semibold uppercase tracking-[0.08em] text-c-muted-fg">
          {label}
        </span>
      </div>
      <p className="text-[26px] font-semibold leading-none tracking-tight">
        {value}
      </p>
      {children && (
        <p className="mt-2 text-[12px] leading-relaxed text-c-muted-fg">
          {children}
        </p>
      )}
    </div>
  )
}

/** What each By-product column counts, in one line each. */
const COLUMN_HELP: [string, string][] = [
  ['Roles', 'named job titles this product can grant, e.g. developer, department admin'],
  ['Actions', 'distinct things the product can be asked to permit, e.g. publish_release'],
  ['Grants', 'role→action pairs — how many of those actions the roles actually allow'],
  ['Packages', 'libraries its services reported having installed'],
  ['Services', 'how many services have ever reported; 0 means none has started'],
  ['Last report', 'when a service last sent its inventory — a stale time means it stopped'],
  ['Release', 'the version currently live for that product'],
]

import { useCallback, useEffect, useMemo, useState } from 'react'
import { AlertCircle, Info, Loader2, Search } from 'lucide-react'
import { cx } from '../../components/ui'
import { apiGet, HelixError } from '../../lib/http'
import { PageHeader } from './Layout'

/**
 * Package Management, for both products.
 *
 * Reads `platform_packages`, which each service REPORTS into rather than
 * writing directly. That is the difference from AgentCore's version of this
 * page: there, every service inserted into one shared table with no contract,
 * so a second product could not participate at all.
 *
 * Managed vs transitive is the distinction the tabs carry: a managed package is
 * one a service's manifest names, a transitive one arrives because something
 * else needed it. Declared-vs-resolved is the interesting column pair -- the
 * manifest asks for `>=9.4.0,<10.0.0` and the lock settles on `9.6.1`.
 */

const BASE = '/platform/v1/packages'

type Product = 'agentcore' | 'helix' | 'platform'

const LABEL: Record<Product, string> = { agentcore: 'Agent Fabric', helix: 'Context Helix', platform: 'Platform' }

// Every service that should report (app/package_report.py at start-up; the frontend from its pipeline), so one that
// never has is flagged instead of silently missing. Langfuse is third-party and does not report.
const EXPECTED: Record<Product, string[]> = {
  agentcore: ['backend', 'guardrails-service', 'graph-rag-service', 'mcp-service', 'model-service',
    'pinecone-service', 'region-gateway'],
  helix: ['core'],
  platform: ['control-plane', 'frontend'],
}

interface Pkg {
  name: string
  app: string
  service_name: string
  version: string
  version_spec: string | null
  package_type: 'managed' | 'transitive'
  snapshot_id: string | null
  reported_at: string | null
}

interface Summary {
  services: {
    app: string
    service_name: string
    managed: number
    transitive: number
    last_reported: string | null
  }[]
  totals: { managed: number; transitive: number }
}

function message(err: unknown): string {
  const e = HelixError.from(err)
  if (e.status === 401) return 'Your session has expired. Sign in again.'
  if (e.status === 403) return 'That action is restricted to the platform operator.'
  return e.message || 'The control plane refused that.'
}

export function Packages() {
  const [rows, setRows] = useState<Pkg[]>([])
  const [summary, setSummary] = useState<Summary | null>(null)
  const [tab, setTab] = useState<'managed' | 'transitive'>('managed')
  const [product, setProduct] = useState<Product>('agentcore')
  const [service, setService] = useState<string>('')
  const [query, setQuery] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const [pkgs, sum] = await Promise.all([
        apiGet<Pkg[]>('', undefined, { base: BASE }),
        apiGet<Summary>('/summary', undefined, { base: BASE }),
      ])
      setRows(pkgs)
      setSummary(sum)
      setError(null)
    } catch (e) {
      setError(message(e))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  const services = useMemo(
    () =>
      [...new Set([
        ...EXPECTED[product],
        ...rows.filter((r) => r.app === product).map((r) => r.service_name),
      ])].sort(),
    [rows, product],
  )

  const visible = useMemo(() => {
    const q = query.trim().toLowerCase()
    return rows.filter(
      (r) =>
        r.app === product &&
        r.package_type === tab &&
        (!service || r.service_name === service) &&
        (!q || r.name.toLowerCase().includes(q)),
    )
  }, [rows, product, tab, service, query])

  // Counts are per PRODUCT, so the tab badges describe what the tab will
  // actually show. Reading them from the /summary totals would count both
  // products and make "Managed 126" sit above a table of 0 rows.
  const countFor = (t: 'managed' | 'transitive') =>
    rows.filter((r) => r.app === product && r.package_type === t).length

  return (
    <>
      <PageHeader
        title="Package Management"
        subtitle="View, request, and manage packages used across platform services — reported by every service of both products and the platform."
      />

      {error && (
        <div className="mb-5 flex items-start gap-2.5 rounded-md border border-c-danger/30 bg-c-danger/[0.08] px-3 py-2.5">
          <AlertCircle size={15} className="mt-px shrink-0 text-c-danger" />
          <p className="text-[12.5px] text-c-fg">{error}</p>
        </div>
      )}

      <div className="mb-4 inline-flex overflow-hidden rounded-md border border-c-border">
        {(['agentcore', 'helix', 'platform'] as const).map((a) => (
          <button
            key={a}
            onClick={() => {
              setProduct(a)
              setService('')
            }}
            className={cx(
              'px-4 py-2 text-[13px] font-medium transition-colors',
              product === a ? 'bg-c-accent text-c-accent-fg' : 'text-c-muted-fg hover:bg-c-muted',
            )}
          >
            {LABEL[a]}
            <span className="ml-2 rounded-full bg-c-muted px-1.5 py-0.5 text-[11px]">
              {rows.filter((r) => r.app === a).length}
            </span>
          </button>
        ))}
      </div>

      <div className="mb-4 flex flex-wrap items-center gap-3">
        <div className="inline-flex overflow-hidden rounded-md border border-c-border">
          {(['managed', 'transitive'] as const).map((t) => (
            <button
              key={t}
              onClick={() => setTab(t)}
              className={cx(
                'px-4 py-2 text-[13px] font-medium capitalize transition-colors',
                tab === t ? 'bg-c-accent text-c-accent-fg' : 'text-c-muted-fg hover:bg-c-muted',
              )}
            >
              {t}
              <span className="ml-2 rounded-full bg-c-muted px-1.5 py-0.5 text-[11px]">
                {countFor(t)}
              </span>
            </button>
          ))}
        </div>

        <label className="relative ml-auto">
          <Search size={14} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-c-muted-fg" />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder={`Search ${tab} packages…`}
            className="w-[260px] rounded-md border border-c-border bg-c-card py-2 pl-8 pr-3 text-[13px] text-c-fg placeholder:text-c-placeholder focus:border-c-ring focus:outline-none"
          />
        </label>

        <select
          value={service}
          onChange={(e) => setService(e.target.value)}
          className="rounded-md border border-c-border bg-c-card px-3 py-2 text-[13px] text-c-fg focus:border-c-ring focus:outline-none"
        >
          <option value="">All Services</option>
          {services.map((s) => (
            <option key={s} value={s}>
              {s}
            </option>
          ))}
        </select>
      </div>

      <div className="overflow-x-auto rounded-md border border-c-border">
        <table className="w-full min-w-[720px] border-collapse text-[13px]">
          <thead>
            <tr className="border-b border-c-border bg-c-muted/40">
              {['Package', 'Product', 'Service', 'Declared', 'Resolved'].map((h) => (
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
            {loading ? (
              <tr>
                <td colSpan={5} className="px-3 py-6 text-c-muted-fg">
                  <span className="flex items-center gap-2">
                    <Loader2 size={13} className="animate-spin" /> Loading…
                  </span>
                </td>
              </tr>
            ) : visible.length === 0 ? (
              <tr>
                <td colSpan={5} className="px-3 py-8 text-center text-c-muted-fg">
                  {rows.filter((r) => r.app === product).length === 0
                    ? `No ${LABEL[product]} service has reported yet. Services report at start-up.`
                    : 'Nothing matches that filter.'}
                </td>
              </tr>
            ) : (
              visible.map((p) => (
                <tr
                  key={`${p.app}-${p.service_name}-${p.name}`}
                  className="border-b border-c-border/60 last:border-0"
                >
                  <td className="px-3 py-2.5">
                    <code className="text-[12.5px]">{p.name}</code>
                  </td>
                  <td className="px-3 py-2.5">
                    <span className="rounded-full bg-c-muted px-2 py-0.5 text-[11.5px]">
                      {p.app}
                    </span>
                  </td>
                  <td className="px-3 py-2.5">
                    <span className="rounded-full bg-c-muted px-2 py-0.5 text-[11.5px]">
                      {p.service_name}
                    </span>
                  </td>
                  <td className="px-3 py-2.5 text-c-muted-fg">{p.version_spec ?? '*'}</td>
                  <td className="px-3 py-2.5">
                    <span className="rounded-full border border-c-border px-2 py-0.5 text-[11.5px]">
                      {p.version}
                    </span>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      <p className="mt-3 text-[12px] text-c-muted-fg">
        Showing {visible.length} of {countFor(tab)}{' '}
        {tab} packages for {LABEL[product]}
      </p>

      {summary && (
        <div className="mt-5 flex items-start gap-2.5 rounded-md border border-blue-500/25 bg-blue-500/[0.07] px-3 py-2.5">
          <Info size={15} className="mt-px shrink-0 text-blue-400" />
          <div className="text-[12.5px] leading-relaxed text-c-fg">
            <p className="mb-1.5">
              {LABEL[product]} services. Each reports what it has installed when it starts; the frontend reports
              from its build pipeline.
            </p>
            <div className="flex flex-wrap gap-1.5">
              {services.map((name) => {
                const s = summary.services.find((x) => x.app === product && x.service_name === name)
                return (
                  <span
                    key={name}
                    title={s?.last_reported ? `Last reported ${new Date(s.last_reported).toLocaleString()}` : undefined}
                    className={cx(
                      'rounded-full border px-2 py-0.5 text-[11.5px]',
                      s ? 'border-c-border' : 'border-amber-500/40 text-amber-500',
                    )}
                  >
                    {name} · {s ? s.managed + s.transitive : 'not reported yet'}
                  </span>
                )
              })}
            </div>
          </div>
        </div>
      )}
    </>
  )
}

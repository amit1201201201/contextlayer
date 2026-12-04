import { useMemo, useState } from 'react'
import { Link, useOutletContext, useParams } from 'react-router-dom'
import {
  Activity,
  BookOpen,
  Gavel,
  History,
  Loader2,
  Radar,
  Ruler,
  ScrollText,
  Share2,
  Table2,
  Waves,
} from 'lucide-react'

import { api, useApi, type HelixError } from '../../lib/api'
import { Badge, Chip, Empty, ErrorNote, cx } from '../../components/ui'
import { StateChip } from '../../components/StateChip'
import { ObjectMark } from '../../components/BrandMark'
import { Markdown } from '../../components/Markdown'
import { phrase } from '../../components/canvas/BusinessGraph'
import { PassagePanel } from './PassagePanel'
import { GlossaryText } from '../../components/GlossaryText'
import { ago } from '../areas/Dashboard'

/**
 * The concept's home page — where meaning becomes visible.
 *
 * The Atlas list says a concept exists; the drawer summarises it. This page is
 * its permanent address: the plain-English description, its relationships as
 * readable sentences, the metrics that measure it, the rules that make it
 * executable (with their live breach counts), the sources it derives from with
 * their OKF credibility signals, who owns it, and whether anyone actually uses
 * it. Every mention of a concept anywhere in the product should end here.
 *
 * Three disciplines:
 *
 * · **Sentences, not arrows.** "A Prescription references exactly one Drug" is
 *   readable by a clinician; an unlabelled edge is not. The phrasing comes
 *   from the same verb map the Business Graph uses, so the page and the canvas
 *   never disagree about what a relationship means.
 * · **The layer is stated.** A product reading a forked concept sees
 *   `product layer`; the lake's shared version says so too. Which version you
 *   are reading is never implicit.
 * · **Absence renders honestly.** No owner is "unassigned", not a hidden row.
 *   No utilization is "not yet measured", never zero.
 */

type Ctx = { lakeId: string; productId?: string }

interface Profile {
  id: string
  path: string
  title: string
  type: string
  description: string | null
  summary: string | null
  body: string | null
  namespace: string | null
  lifecycle: string
  sensitivity: string
  stale_after: string | null
  okf_status: string | null
  via_autopilot: boolean
  owner_user_id: string | null
  steward_user_id: string | null
  layer: 'product' | 'lake'
  not: string[]
  trust: { tier?: string; generated_by?: string | null; generated_at?: string | null; verified?: Array<{ by: string; at: string }> } | Record<string, unknown>
  frontmatter: Record<string, unknown>
  valid_from: string | null
  edges: Array<{
    edge_type: string
    family: string
    direction: 'in' | 'out'
    other_path: string
    other_title: string
    other_type: string
    other_description: string | null
    provenance: string | null
    state: string | null
  }>
  metrics: Array<{
    path: string; title: string
    description: string | null; formula: string | null; unit: string | null
    grain: string | null
  }>
  rules: Array<{
    id: string; key: string; title: string; state: string
    has_sweep: boolean; open_violations: number
  }>
  sources: Array<{
    source_key: string | null; resource: string; title: string | null
    author: string | null; usage_count: number | null; last_modified: string | null
  }>
  utilization: {
    retrieved_count: number; cited_count: number
    cited_ratio: number | null; window_end: string | null
  } | null
  revisions: Array<{
    revision_no: number; content_hash: string; via_autopilot: boolean
    at: string | null
  }>
}

export default function ConceptProfile() {
  const { lakeId, productId } = useOutletContext<Ctx>()
  const params = useParams()
  const path = params['*'] ?? ''

  const { data, error, loading } = useApi<Profile>(
    () => api.conceptProfile(lakeId, path, productId),
    [lakeId, productId, path],
  )

  if (loading) {
    return (
      <div className="flex items-center gap-2 px-1 py-10 text-[12.5px] text-ink-500">
        <Loader2 size={14} className="animate-spin" /> Reading {path}…
      </div>
    )
  }
  if (error) return <ErrorNote error={error} />
  if (!data) return null

  const conceptHref = (p: string) =>
    productId ? `/products/${productId}/concepts/${p}` : `/lakes/${lakeId}/concepts/${p}`

  return (
    <div className="space-y-5">
      <Header data={data} />

      <div className="grid gap-4 lg:grid-cols-[minmax(0,1.65fr)_minmax(0,1fr)]">
        <div className="space-y-4">
          <DescriptionCard data={data} />
          {/* Above Properties on purpose. These three answer the questions a
              reader opens a concept to ask — what is this made of, how is this
              number defined, what must be true — and burying them in a generic
              key/value table rendered them as JSON nobody reads. */}
          <ContractCard data={data} />
          <MappingCard data={data} />
          <PropertiesCard data={data} />
          <RelationshipsCard data={data} conceptHref={conceptHref} />
          <MetricsCard data={data} conceptHref={conceptHref} />
          <RulesCard data={data} productId={productId} lakeId={lakeId} />
          {data.body && (
            <section className="panel p-4">
              <SectionTitle icon={<ScrollText size={13} />} title="The concept, as written" />
              <div className="prose-helix mt-2">
                <Markdown source={data.body} />
              </div>
            </section>
          )}
        </div>

        <div className="space-y-4">
          <TrustCard data={data} />
          <SourcesCard data={data} />
          {/* The documents that define it, with the exact cited passage —
              page, section, and the sentence a steward can check. */}
          <section className="panel p-4">
            <SectionTitle icon={<BookOpen size={13} />} title="Document evidence" />
            <div className="mt-2">
              <PassagePanel lakeId={lakeId} conceptId={data.id} />
            </div>
          </section>
          <BlastRadiusCard data={data} lakeId={lakeId} />
          <RevisionsCard data={data} />
        </div>
      </div>
    </div>
  )
}

function SectionTitle({ icon, title, count }: { icon: React.ReactNode; title: string; count?: number }) {
  return (
    <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide text-ink-500">
      {icon}
      {title}
      {typeof count === 'number' && <span className="text-ink-400">· {count}</span>}
    </div>
  )
}

// ---------------------------------------------------------------------------
function Header({ data }: { data: Profile }) {
  return (
    <header className="space-y-2">
      <div className="flex items-center gap-2 text-[11px] text-ink-500">
        <ObjectMark kind={data.type} size={16} />
        <span className="font-medium uppercase tracking-wide">{data.type}</span>
        <span className="font-mono text-ink-400">{data.path}</span>
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="heading-page">{data.title}</h1>
        <div className="flex flex-wrap items-center gap-1.5">
          <StateChip state={data.lifecycle as never} />
          {data.sensitivity !== 'internal' && (
            <Chip variant="ink">{data.sensitivity}</Chip>
          )}
          <Chip variant="hollow">
            {data.layer === 'product' ? 'product layer' : 'shared layer'}
          </Chip>
          {data.via_autopilot && <Chip variant="hollow">via Autopilot</Chip>}
        </div>
      </div>
      {data.summary && data.summary !== data.description && (
        <p className="max-w-reading text-[12.5px] leading-relaxed text-ink-500">
          {data.summary}
        </p>
      )}
    </header>
  )
}

// ---------------------------------------------------------------------------
function DescriptionCard({ data }: { data: Profile }) {
  return (
    <section className="panel p-4">
      <SectionTitle icon={<BookOpen size={13} />} title="What it means" />
      {data.description ? (
        <p className="mt-2 max-w-reading text-[13.5px] leading-relaxed text-ink-800">
          {/* Defined terms in the prose become chips — the glossary woven in,
              not shelved. Hover for the definition; click for the term page. */}
          <GlossaryText text={data.description} />
        </p>
      ) : (
        <p className="mt-2 text-[12.5px] text-ink-400">
          No plain-English description yet — the fastest single improvement a
          steward can make to this concept.
        </p>
      )}
      {data.not.length > 0 && (
        <div className="mt-3 border-t border-ink-900/[0.06] pt-2.5">
          {/* The anti-definition travels with the concept, always. "Attrition
              is not turnover" is exactly what similarity search discards. */}
          <div className="text-[10.5px] font-semibold uppercase tracking-wide text-ink-500">
            What it is NOT
          </div>
          <ul className="mt-1 space-y-0.5">
            {data.not.map((n, i) => (
              <li key={i} className="text-[12.5px] leading-snug text-ink-700">
                · {n}
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  )
}

// ---------------------------------------------------------------------------
/** Frontmatter keys that have a card of their own — see `PropertiesCard`. */
const PROMOTED_KEYS = new Set([
  'attributes', 'unit', 'grain', 'dimensions', 'numerator', 'denominator',
  'computable', 'missing_attributes', 'applies_to', 'condition', 'severity',
  'effective_from',
])

/**
 * The mapping layer: business attribute → the column it actually lives in.
 *
 * The single most-requested thing a semantic layer is for, and until now it was
 * a JSON array inside a properties table. `filter` is shown as its own column
 * because a mapping with a condition is a *derivation* — "base pay is the line
 * where component = 'Base salary'" — and flattening that to a column reference
 * would state something untrue about where the number comes from.
 */
function MappingCard({ data }: { data: Profile }) {
  const attrs = (data.frontmatter?.attributes ?? []) as any[]
  if (!Array.isArray(attrs) || attrs.length === 0) return null
  return (
    <section className="panel p-4">
      <SectionTitle icon={<Table2 size={13} />} title="Attributes & mapping" count={attrs.length} />
      <div className="mt-2 overflow-x-auto">
        <table className="w-full text-left text-[12px]">
          <thead>
            <tr className="border-b border-ink-900/[0.07] text-[10px] uppercase tracking-[0.08em] text-ink-400">
              <th className="py-1.5 pr-3 font-semibold">Business name</th>
              <th className="py-1.5 pr-3 font-semibold">Role</th>
              <th className="py-1.5 pr-3 font-semibold">Physical column</th>
              <th className="py-1.5 font-semibold">Selected by</th>
            </tr>
          </thead>
          <tbody>
            {attrs.map((a, i) => (
              <tr key={`${a?.name}-${i}`} className="border-b border-ink-900/[0.04] last:border-0">
                <td className="py-1.5 pr-3 align-top font-medium text-ink-800">{a?.name}</td>
                <td className="py-1.5 pr-3 align-top">
                  {a?.semantic_role && <Chip variant="hollow">{a.semantic_role}</Chip>}
                </td>
                <td className="py-1.5 pr-3 align-top font-mono text-[10.5px] text-ink-600">
                  {a?.maps_to}
                </td>
                <td className="py-1.5 align-top font-mono text-[10.5px] text-ink-500">
                  {a?.filter ? `where ${a.filter}` : <span className="text-ink-300">—</span>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="mt-2 border-t border-ink-900/[0.06] pt-2 text-[10.5px] leading-snug text-ink-400">
        The role says what a value <em>is</em> — two monetary columns are both money and are not
        the same number. Every column here was checked against the connected sources.
      </p>
    </section>
  )
}

/**
 * The semantic contract — a metric's definition, or a rule's obligation.
 *
 * `NOT COMPUTABLE` is the part that earns this card. A metric the business
 * tracks and the estate cannot produce is a finding, and it belongs at the top
 * of the concept rather than as a `false` in a properties table: a consumer who
 * does not see it will read an empty result as a zero.
 */
function ContractCard({ data }: { data: Profile }) {
  const fm = (data.frontmatter ?? {}) as Record<string, any>
  const isMetric = data.type === 'Metric'
  const isRule = data.type === 'Business Rule'
  if (!isMetric && !isRule) return null

  const rows: Array<[string, React.ReactNode]> = []
  if (isMetric) {
    if (fm.unit) rows.push(['Unit', fm.unit])
    if (fm.grain) rows.push(['Grain', <span key="g">one value per {fm.grain}</span>])
    if (fm.numerator) rows.push(['Numerator', fm.numerator])
    if (fm.denominator) rows.push(['Denominator', fm.denominator])
    if (Array.isArray(fm.dimensions) && fm.dimensions.length > 0)
      rows.push([
        'Sliceable by',
        <span key="d" className="flex flex-wrap gap-1">
          {fm.dimensions.map((d: string) => <Chip key={d} variant="hollow">{d}</Chip>)}
        </span>,
      ])
  } else {
    if (fm.applies_to) rows.push(['Applies to', fm.applies_to])
    if (fm.condition) rows.push(['Must hold', fm.condition])
    if (fm.severity) rows.push(['Severity', <Chip key="s" variant="hollow">{fm.severity}</Chip>])
    if (fm.effective_from) rows.push(['In force from', fm.effective_from])
  }
  const blocked = isMetric && fm.computable === false
  if (rows.length === 0 && !blocked) return null

  return (
    <section className="panel p-4">
      <SectionTitle
        icon={isMetric ? <Ruler size={13} /> : <Gavel size={13} />}
        title={isMetric ? 'Metric contract' : 'Rule contract'}
      />
      {blocked && (
        <div className="mt-2 rounded-lg border border-warn/40 bg-warn/[0.08] px-3 py-2">
          <div className="text-[12px] font-semibold text-ink-900">
            This number cannot be computed from the connected sources.
          </div>
          <p className="mt-0.5 text-[11.5px] leading-snug text-ink-600">
            {Array.isArray(fm.missing_attributes) && fm.missing_attributes.length > 0 ? (
              <>
                It needs{' '}
                {fm.missing_attributes.map((m: string, i: number) => (
                  <span key={m}>
                    {i > 0 && ', '}
                    <code className="font-mono text-[11px] text-link">{m}</code>
                  </span>
                ))}
                , which the estate does not have. The definition is kept so the gap is visible —
                connect the source that carries it, or amend the definition.
              </>
            ) : (
              <>A required attribute is missing from the connected sources.</>
            )}
          </p>
        </div>
      )}
      {rows.length > 0 && (
        <table className="mt-2 w-full text-left text-[12px]">
          <tbody>
            {rows.map(([k, v]) => (
              <tr key={k} className="border-b border-ink-900/[0.04] last:border-0">
                <td className="w-[140px] py-1.5 pr-3 align-top text-[11px] text-ink-500">{k}</td>
                <td className="py-1.5 align-top text-ink-800">{v}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  )
}

function PropertiesCard({ data }: { data: Profile }) {
  // The typed frontmatter, rendered as a table — the OpenMetadata/Atlan
  // "Properties" section. These keys are governed by the JSON schema the
  // platform generates per node type from the Type Registry + SHACL shapes
  // (OKF `_schema/`), so what renders here is what a consumer can validate.
  //
  // Keys with a dedicated card above are excluded rather than repeated. An
  // attribute list rendered twice — once readably, once as `[object Object]` —
  // teaches a reader that this table is noise.
  const entries = Object.entries(data.frontmatter ?? {}).filter(
    ([k, v]) => !PROMOTED_KEYS.has(k) && v !== null && v !== undefined && v !== '' &&
      !(Array.isArray(v) && v.length === 0),
  )
  if (entries.length === 0) return null

  const render = (v: unknown): React.ReactNode => {
    if (Array.isArray(v)) {
      return (
        <span className="flex flex-wrap gap-1">
          {v.map((x, i) => (
            <Chip key={i} variant="hollow">{typeof x === 'object' ? JSON.stringify(x) : String(x)}</Chip>
          ))}
        </span>
      )
    }
    if (typeof v === 'object') {
      return (
        <code className="block max-w-full overflow-x-auto font-mono text-[10.5px] text-ink-600">
          {JSON.stringify(v)}
        </code>
      )
    }
    if (typeof v === 'boolean') return <Chip variant="hollow">{String(v)}</Chip>
    return <span className="text-ink-800">{String(v)}</span>
  }

  return (
    <section className="panel p-4">
      <SectionTitle icon={<ScrollText size={13} />} title="Properties" count={entries.length} />
      <div className="mt-2 overflow-x-auto">
        <table className="w-full text-left text-[12px]">
          <tbody>
            {entries.map(([k, v]) => (
              <tr key={k} className="border-b border-ink-900/[0.04] last:border-0">
                <td className="w-[160px] py-1.5 pr-3 align-top font-mono text-[11px] text-ink-500">
                  {k}
                </td>
                <td className="py-1.5 align-top">{render(v)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="mt-2 border-t border-ink-900/[0.06] pt-2 text-[10.5px] leading-snug text-ink-400">
        Governed by the generated <code className="font-mono">_schema/</code> JSON schema for{' '}
        {data.type} — producer-defined keys are preserved on round-trip, per OKF §4.1.
      </p>
    </section>
  )
}

// ---------------------------------------------------------------------------
function RelationshipsCard({
  data,
  conceptHref,
}: {
  data: Profile
  conceptHref: (p: string) => string
}) {
  // Grouped by phrased predicate so forty edges read as six sentences.
  const groups = useMemo(() => {
    const g = new Map<string, Profile['edges']>()
    for (const e of data.edges) {
      const key = phrase(e.edge_type, e.direction === 'out')
      const arr = g.get(key) ?? []
      arr.push(e)
      g.set(key, arr)
    }
    return [...g.entries()].sort((a, b) => b[1].length - a[1].length)
  }, [data.edges])

  return (
    <section className="panel p-4">
      <SectionTitle icon={<Share2 size={13} />} title="Relationships" count={data.edges.length} />
      {groups.length === 0 ? (
        <p className="mt-2 text-[12.5px] text-ink-400">
          Nothing connects here yet. Relationships are authored in the Atlas or
          proposed by a compile — never invented by this page.
        </p>
      ) : (
        <div className="mt-2 space-y-3">
          {groups.map(([verb, edges]) => (
            <div key={verb}>
              <div className="text-[12px] text-ink-500">
                <span className="font-medium text-ink-800">{data.title}</span>{' '}
                <span className="italic">{verb}</span>
                {edges.length > 1 && (
                  <span className="text-ink-400"> · {edges.length}</span>
                )}
              </div>
              <div className="mt-1 flex flex-wrap gap-1.5">
                {edges.map((e) => (
                  <Link
                    key={`${e.direction}-${e.other_path}-${e.edge_type}`}
                    to={conceptHref(e.other_path)}
                    title={e.other_description ?? undefined}
                    className={cx(
                      'inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-[12px] transition',
                      e.state === 'proposed'
                        ? 'border-dashed border-ink-900/[0.2] text-ink-500'
                        : 'border-ink-900/[0.1] text-ink-800 hover:border-brand-500 hover:text-brand-600',
                    )}
                  >
                    <ObjectMark kind={e.other_type} size={13} />
                    {e.other_title}
                    {e.state === 'proposed' && (
                      <span className="text-[9.5px] uppercase text-ink-400">proposed</span>
                    )}
                  </Link>
                ))}
              </div>
            </div>
          ))}
        </div>
      )}
    </section>
  )
}

// ---------------------------------------------------------------------------
function MetricsCard({
  data,
  conceptHref,
}: {
  data: Profile
  conceptHref: (p: string) => string
}) {
  if (data.metrics.length === 0 && data.type !== 'Entity') return null
  return (
    <section className="panel p-4">
      <SectionTitle icon={<Ruler size={13} />} title="Key metrics" count={data.metrics.length} />
      {data.metrics.length === 0 ? (
        <p className="mt-2 text-[12.5px] text-ink-400">
          No metric measures this yet. A Metric with a formula and a `measures`
          edge to this concept will appear here — and in the product's metrics
          registry.
        </p>
      ) : (
        <div className="mt-2 overflow-x-auto">
          <table className="w-full text-left text-[12px]">
            <thead>
              <tr className="border-b border-ink-900/[0.08] text-[10.5px] uppercase tracking-wide text-ink-400">
                <th className="py-1.5 pr-3 font-semibold">Metric</th>
                <th className="py-1.5 pr-3 font-semibold">Recipe</th>
              </tr>
            </thead>
            <tbody>
              {data.metrics.map((m) => (
                <tr key={m.path} className="border-b border-ink-900/[0.04] last:border-0">
                  <td className="py-2 pr-3 align-top">
                    <Link to={conceptHref(m.path)} className="font-medium text-ink-800 hover:text-brand-600">
                      {m.title}
                    </Link>
                    {m.description && (
                      <p className="mt-0.5 max-w-[36ch] text-[11px] leading-snug text-ink-500">
                        {m.description}
                      </p>
                    )}
                  </td>
                  <td className="py-2 pr-3 align-top">
                    {m.formula ? (
                      <code className="font-mono text-[11px] text-ink-700">{m.formula}</code>
                    ) : (
                      <span className="text-ink-400">no formula yet</span>
                    )}
                    {m.unit && <span className="ml-1 text-[10.5px] text-ink-400">{m.unit}</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}

// ---------------------------------------------------------------------------
function RulesCard({
  data,
  lakeId,
  productId,
}: {
  data: Profile
  lakeId: string
  productId?: string
}) {
  if (data.rules.length === 0) return null
  const rulesHref = productId ? `/products/${productId}/rules` : `/lakes/${lakeId}/rules`
  return (
    <section className="panel p-4">
      <SectionTitle icon={<Gavel size={13} />} title="Executable rules" count={data.rules.length} />
      <div className="mt-2 space-y-1.5">
        {data.rules.map((r) => (
          <Link
            key={r.id}
            to={rulesHref}
            className="flex flex-wrap items-center gap-2 rounded-lg border border-ink-900/[0.08] px-3 py-2 transition hover:border-brand-500"
          >
            <Badge tone={r.state === 'active' ? 'ok' : 'muted'}>{r.state}</Badge>
            <span className="text-[12px] font-medium text-ink-800">{r.title}</span>
            {r.has_sweep && (
              <Chip variant="hollow">
                <Radar size={10} className="mr-1 inline" />
                patrols
              </Chip>
            )}
            {r.open_violations > 0 && (
              <Badge tone="danger">{r.open_violations} open breach(es)</Badge>
            )}
          </Link>
        ))}
      </div>
    </section>
  )
}

// ---------------------------------------------------------------------------
function TrustCard({ data }: { data: Profile }) {
  const trust = (data.trust ?? {}) as {
    tier?: string
    generated_by?: string | null
    generated_at?: string | null
    verified?: Array<{ by: string; at: string }>
  }
  const tierTone =
    trust.tier === 'human-reviewed' ? 'ok' : trust.tier === 'machine-confirmed' ? 'info' : 'muted'
  return (
    <section className="panel p-4">
      <SectionTitle icon={<Activity size={13} />} title="Trust & lifecycle" />
      <dl className="mt-2 space-y-2 text-[12px]">
        <Row label="Trust tier">
          <Badge tone={tierTone as never}>{trust.tier ?? 'unverified'}</Badge>
        </Row>
        <Row label="Owner">
          {data.owner_user_id ? (
            <span className="font-mono text-[11px] text-ink-700">
              {data.owner_user_id.slice(0, 8)}
            </span>
          ) : (
            <span className="text-ink-400">unassigned — governance without a name rots</span>
          )}
        </Row>
        <Row label="Steward">
          {data.steward_user_id ? (
            <span className="font-mono text-[11px] text-ink-700">
              {data.steward_user_id.slice(0, 8)}
            </span>
          ) : (
            <span className="text-ink-400">unassigned</span>
          )}
        </Row>
        {trust.generated_by && (
          <Row label="Generated">
            <span className="text-ink-700">
              {trust.generated_by}
              {trust.generated_at && (
                <span className="text-ink-400"> · {ago(trust.generated_at)}</span>
              )}
            </span>
          </Row>
        )}
        {(trust.verified ?? []).map((v, i) => (
          <Row key={i} label={i === 0 ? 'Verified' : ''}>
            <span className="text-ink-700">
              {v.by} <span className="text-ink-400">· {ago(v.at)}</span>
            </span>
          </Row>
        ))}
        {data.stale_after && (
          <Row label="Stale after">
            <span className="text-ink-700">{data.stale_after}</span>
          </Row>
        )}
        <Row label="Usage">
          {data.utilization ? (
            <span className="text-ink-700">
              retrieved {data.utilization.retrieved_count} · cited{' '}
              {data.utilization.cited_count}
              {data.utilization.cited_ratio !== null &&
                ` (${Math.round((data.utilization.cited_ratio ?? 0) * 100)}%)`}
            </span>
          ) : (
            <span className="text-ink-400">not yet measured</span>
          )}
        </Row>
      </dl>
    </section>
  )
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-baseline gap-2">
      <dt className="w-[86px] shrink-0 text-[10.5px] font-semibold uppercase tracking-wide text-ink-400">
        {label}
      </dt>
      <dd className="flex flex-wrap items-center gap-1.5">{children}</dd>
    </div>
  )
}

// ---------------------------------------------------------------------------
function SourcesCard({ data }: { data: Profile }) {
  if (data.sources.length === 0) return null
  return (
    <section className="panel p-4">
      <SectionTitle icon={<BookOpen size={13} />} title="Sources" count={data.sources.length} />
      {/* OKF §5.1 verbatim: per-source credibility signals, never a stored
          score. The reader judges; the page only reports. */}
      <div className="mt-2 space-y-2">
        {data.sources.map((s, i) => (
          <div key={i} className="rounded-lg border border-ink-900/[0.06] px-3 py-2">
            <div className="text-[12px] font-medium text-ink-800">
              {s.title ?? s.resource}
            </div>
            <div className="mt-0.5 flex flex-wrap gap-x-3 gap-y-0.5 text-[10.5px] text-ink-500">
              {s.author && <span>by {s.author}</span>}
              {s.usage_count !== null && <span>exercised {s.usage_count}×</span>}
              {s.last_modified && <span>changed {s.last_modified}</span>}
            </div>
          </div>
        ))}
      </div>
    </section>
  )
}

// ---------------------------------------------------------------------------
function BlastRadiusCard({ data, lakeId }: { data: Profile; lakeId: string }) {
  const [result, setResult] = useState<{ impacted?: Array<{ path: string; title?: string }> } | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<HelixError | null>(null)

  async function run() {
    setBusy(true)
    setError(null)
    try {
      setResult((await api.impact(lakeId, [data.id])) as never)
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(false)
    }
  }

  const impacted = (result as never as { impacted?: Array<{ path: string; title?: string }> })?.impacted

  return (
    <section className="panel p-4">
      <SectionTitle icon={<Waves size={13} />} title="Blast radius" />
      <p className="mt-1.5 text-[11.5px] leading-snug text-ink-500">
        Everything that changes meaning if this concept does. Deliberately
        unbounded — a blast radius with a depth cap is a reassurance, not an
        answer.
      </p>
      <button
        type="button"
        onClick={run}
        disabled={busy}
        className={cx(
          'mt-2 rounded-lg border border-ink-900/[0.14] px-3 py-1.5 text-[11.5px] font-medium text-ink-700 transition hover:border-brand-500 hover:text-brand-600 disabled:opacity-50',
          busy && 'blast-ripple',
        )}
      >
        {busy ? 'Tracing…' : 'Trace it'}
      </button>
      {error && (
        <div className="mt-2">
          <ErrorNote error={error} />
        </div>
      )}
      {impacted && (
        <div className="mt-2 space-y-1">
          {impacted.length === 0 ? (
            <p className="text-[11.5px] text-ink-500">
              Nothing downstream depends on it yet.
            </p>
          ) : (
            impacted.slice(0, 12).map((c) => (
              <div key={c.path} className="text-[11.5px] text-ink-700">
                {c.title ?? c.path}
                <span className="ml-1 font-mono text-[10px] text-ink-400">{c.path}</span>
              </div>
            ))
          )}
          {impacted.length > 12 && (
            <p className="text-[10.5px] text-ink-400">…and {impacted.length - 12} more.</p>
          )}
        </div>
      )}
    </section>
  )
}

// ---------------------------------------------------------------------------
function RevisionsCard({ data }: { data: Profile }) {
  if (data.revisions.length === 0) return null
  return (
    <section className="panel p-4">
      <SectionTitle icon={<History size={13} />} title="Revisions" count={data.revisions.length} />
      <div className="mt-2 space-y-1.5">
        {data.revisions.map((r) => (
          <div key={r.revision_no} className="flex items-center gap-2 text-[11.5px]">
            <span className="font-mono text-[10.5px] text-ink-400">
              r{r.revision_no}
            </span>
            <span className="font-mono text-[10.5px] text-ink-500">{r.content_hash}</span>
            {r.via_autopilot && <Chip variant="hollow">autopilot</Chip>}
            <span className="ml-auto text-[10.5px] text-ink-400">{ago(r.at)}</span>
          </div>
        ))}
      </div>
    </section>
  )
}

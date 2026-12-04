import { useState } from 'react'
import { useOutletContext } from 'react-router-dom'
import {
  AlertTriangle,
  Blocks,
  CircleCheck,
  Download,
  FileCode2,
  Link2,
  Loader2,
  Play,
  ShieldCheck,
  Shuffle,
  TriangleAlert,
} from 'lucide-react'

import { API_BASE, api, useApi, type HelixError } from '../../lib/api'
import { Badge, Chip, ErrorNote, cx } from '../../components/ui'
import {
  FooterBanner,
  MetricStrip,
  Panel,
  StatTile,
} from '../../components/patterns'
import { BundleBrowser } from './BundleBrowser'
import { OkfPanel } from './OkfPanel'

/**
 * Knowledge interchange — the bundle, RDF out, SPARQL in, and the shapes that
 * constrain both.
 *
 * An enterprise ontology team lives in Turtle and SPARQL. Telling them to learn
 * a REST API is how a platform gets rejected by the people it is for.
 *
 * **The bundle browser leads.** This page used to open on a verdict — conformant
 * or not, N broken links — which answers a question nobody asks before they have
 * seen the artefact. The repository view goes first because "what is in it?"
 * precedes "is it well-formed?", and the conformance panel reads as a judgement
 * on something concrete once the reader has the file tree in front of them.
 *
 * **The fidelity warning stays on the screen, not in a footnote.** Concepts
 * export whole; edge *reasoning* does not — proposal state, confidence and the
 * inference rule behind an edge have no RDF equivalent. A customer who exports,
 * edits and re-imports without knowing that loses their entire review history,
 * and they discover it during an audit rather than during the export.
 *
 * **SPARQL is read-only and says why.** The projection is built for the query
 * and discarded, so a write would mutate a graph that ceases to exist — a query
 * that silently does nothing is worse than one that refuses.
 */

type Ctx = { lakeId: string }

const SAMPLES: Array<{ label: string; query: string }> = [
  {
    label: 'Concepts grounded in a source',
    query: `PREFIX prov: <http://www.w3.org/ns/prov#>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
SELECT ?concept ?source WHERE {
  ?c prov:wasDerivedFrom ?source ;
     rdfs:label ?concept .
} LIMIT 20`,
  },
  {
    label: 'Everything a Patient is part of',
    query: `PREFIX dct: <http://purl.org/dc/terms/>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
SELECT ?child ?parent WHERE {
  ?a dct:isPartOf ?b .
  ?a rdfs:label ?child .
  ?b rdfs:label ?parent .
} LIMIT 20`,
  },
  {
    label: 'Draft concepts',
    query: `PREFIX helix: <https://helix.pwc.com/ns/>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
SELECT ?label WHERE {
  ?c helix:lifecycle "draft" ;
     rdfs:label ?label .
} LIMIT 20`,
  },
]

export default function TabKnowledge() {
  // Mounted on both scopes. Without a productId this projects the lake's
  // shared layer; with one, what that product actually resolves.
  const { lakeId, productId } = useOutletContext<Ctx & { productId?: string }>()
  const fidelity = useApi<any>(() => api.exportFidelity(lakeId, productId), [lakeId, productId])
  const shapes = useApi<any>(() => api.validateShapes(lakeId, false, productId), [lakeId, productId])

  const [query, setQuery] = useState(SAMPLES[0].query)
  const [rows, setRows] = useState<Array<Record<string, string>> | null>(null)
  const [meta, setMeta] = useState<{ count: number; projected_triples: number } | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<HelixError | null>(null)

  async function run() {
    setBusy(true)
    setError(null)
    try {
      const r = (await api.sparql(lakeId, { query }, productId)) as any
      setRows(r.rows ?? [])
      setMeta({ count: r.count ?? 0, projected_triples: r.projected_triples ?? 0 })
    } catch (e) {
      setError(e as HelixError)
      setRows(null)
    } finally {
      setBusy(false)
    }
  }

  const f = fidelity.data
  const s = shapes.data
  const columns = rows && rows.length ? Object.keys(rows[0]) : []
  const scope = productId ? `?product_id=${productId}` : ''

  return (
    <div className="space-y-5">
      <div className="flex justify-end">
        <a
          href={`${API_BASE}/lakes/${lakeId}/export.ttl${scope}`}
          className="btn-brand inline-flex items-center gap-1.5 rounded-lg px-3.5 py-2 text-[12.5px] font-semibold"
        >
          <Download size={13} /> Download .ttl
        </a>
      </div>

      {/* Numbers first, because the export's size is what a reader checks
          against their own expectation before they open anything. */}
      <MetricStrip>
        <StatTile
          icon={<Blocks size={17} />}
          label="Concepts"
          value={f ? f.concepts : '—'}
          caption="export whole"
        />
        <StatTile
          icon={<Link2 size={17} />}
          label="Relationships"
          value={f ? f.edges : '—'}
          caption="reasoning does not survive"
          tone="warn"
        />
        <StatTile
          icon={<Shuffle size={17} />}
          label="Triples"
          value={f ? f.triples.toLocaleString() : '—'}
          caption="RDF projection"
          tone="muted"
        />
        <StatTile
          icon={s?.ok ? <ShieldCheck size={17} /> : <TriangleAlert size={17} />}
          label="Shapes"
          value={s ? (s.ok ? 'Clean' : 'Blocked') : '—'}
          caption={s ? `${s.concepts_checked} checked` : undefined}
          tone={s?.ok ? 'ok' : 'danger'}
        />
      </MetricStrip>

      {/* ---- the bundle itself ---- */}
      <BundleBrowser
        lakeId={lakeId}
        productId={productId}
        fidelity={f}
        actions={
          <a
            href={`${API_BASE}/okf/schemas`}
            className="inline-flex items-center gap-1.5 rounded-lg border border-ink-900/[0.14] px-3 py-1.5 text-[12px] font-medium text-ink-700 transition hover:border-pwc-logo-bright hover:text-link"
          >
            <FileCode2 size={12} /> _schema/
          </a>
        }
      />

      {/* ---- what a consumer may reject it for, and what they may not ---- */}
      <Panel title="Conformance and health" icon={<ShieldCheck size={16} />}>
        <OkfPanel lakeId={lakeId} productId={productId} />
      </Panel>

      {/* ---- the one thing an exporter must be told ---- */}
      {fidelity.error && <ErrorNote error={fidelity.error} />}
      {f && (
        <Panel
          title="A faithful snapshot of meaning, a lossy export of reasoning"
          icon={<AlertTriangle size={16} />}
          sub="Re-importing this file will not restore what it drops."
        >
          <div className="flex flex-wrap gap-1.5">
            {(f.dropped_properties ?? []).map((d: string) => (
              <Chip key={d} variant="hollow">
                {d}
              </Chip>
            ))}
          </div>
          {Object.keys(f.unmapped_edge_types ?? {}).length > 0 && (
            <div className="mt-3 flex flex-wrap items-center gap-1.5">
              <span
                className="text-[10.5px] uppercase tracking-wide text-ink-400"
                title="RDF has no vocabulary for these, so they keep a Helix predicate and only a Helix reader resolves them."
              >
                kept a Helix predicate
              </span>
              {Object.entries(f.unmapped_edge_types as Record<string, number>).map(([k, n]) => (
                <Chip key={k} variant="brand">
                  {k} ×{n}
                </Chip>
              ))}
            </div>
          )}
        </Panel>
      )}

      {/* ---- SPARQL ---- */}
      <Panel
        title="Ask in SPARQL"
        icon={<Play size={16} />}
        sub="Read-only — the projection is built for the query and thrown away."
        right={
          meta ? (
            <span className="text-[11.5px] text-ink-500">
              {meta.count} row{meta.count === 1 ? '' : 's'} ·{' '}
              {meta.projected_triples.toLocaleString()} triples
            </span>
          ) : undefined
        }
      >
        <div className="flex flex-wrap gap-1.5 pb-2.5">
          {SAMPLES.map((sample) => (
            <button
              key={sample.label}
              type="button"
              onClick={() => setQuery(sample.query)}
              className="rounded-md border border-ink-900/[0.10] px-2.5 py-1 text-[11.5px] text-ink-600 transition hover:border-pwc-logo-bright hover:text-link"
            >
              {sample.label}
            </button>
          ))}
        </div>

        <textarea
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          rows={7}
          spellCheck={false}
          className="w-full rounded-xl border border-ink-900/[0.10] bg-paper p-3 font-mono text-[11.5px] leading-relaxed outline-none focus:border-pwc-logo-bright"
        />

        <div className="mt-2.5 flex flex-wrap items-center gap-3">
          <button
            type="button"
            onClick={run}
            disabled={busy}
            className="btn-brand rounded-lg px-3.5 py-1.5 text-[12.5px] font-semibold disabled:opacity-50"
          >
            {busy ? (
              <span className="flex items-center gap-2">
                <Loader2 size={12} className="animate-spin" /> Running…
              </span>
            ) : (
              'Run'
            )}
          </button>
        </div>

        {error && (
          <div className="mt-2.5">
            <ErrorNote error={error} />
          </div>
        )}

        {rows && rows.length > 0 && (
          <div className="scroll-x mt-3 rounded-xl border border-ink-900/[0.07]">
            <table className="w-full text-left text-[11.5px]">
              <thead>
                <tr className="border-b border-ink-900/[0.06]">
                  {columns.map((c) => (
                    <th
                      key={c}
                      className="px-3 py-2 text-[10.5px] font-semibold uppercase tracking-wide text-ink-400"
                    >
                      {c}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {rows.map((r, i) => (
                  <tr key={i} className="border-t border-ink-900/[0.05]">
                    {columns.map((c) => (
                      <td key={c} className="max-w-[28ch] truncate px-3 py-1.5 text-ink-700">
                        {r[c]}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {rows && rows.length === 0 && (
          <p className="mt-2 text-[12px] text-ink-500">
            No rows. The query is valid — nothing in this lake matches it.
          </p>
        )}
      </Panel>

      {/* ---- shapes ---- */}
      <Panel
        title="Shapes"
        icon={<Blocks size={16} />}
        sub="The constraints the editors enforce, written as SHACL so an ontology team can audit them."
        right={
          <a
            href={`${API_BASE}/shapes.ttl`}
            className="inline-flex items-center gap-1.5 rounded-lg border border-ink-900/[0.14] px-3 py-1.5 text-[12px] font-medium text-ink-700 transition hover:border-pwc-logo-bright hover:text-link"
          >
            <FileCode2 size={12} /> shapes.ttl
          </a>
        }
      >
        {shapes.error && <ErrorNote error={shapes.error} />}
        {s && (
          <>
            <div className="flex flex-wrap items-center gap-2 pb-2.5">
              {s.ok ? (
                <span className="flex items-center gap-1.5 text-[12px] text-ok">
                  <CircleCheck size={14} /> No blocking violations across {s.concepts_checked}{' '}
                  concepts
                </span>
              ) : (
                <span className="flex items-center gap-1.5 text-[12px] text-danger">
                  <TriangleAlert size={14} /> Blocking violations present
                </span>
              )}
              {Object.entries(s.counts ?? {}).map(([sev, n]) => (
                <Chip key={sev} variant="hollow">
                  {sev} ×{String(n)}
                </Chip>
              ))}
            </div>

            <div className="divide-y divide-ink-900/[0.05]">
              {(s.violations ?? []).slice(0, 12).map((v: any, i: number) => (
                <div key={i} className="flex flex-wrap items-center gap-1.5 py-2">
                  <Badge
                    tone={
                      v.severity === 'Violation'
                        ? 'danger'
                        : v.severity === 'Warning'
                          ? 'warn'
                          : 'muted'
                    }
                  >
                    {v.severity}
                  </Badge>
                  <span className="text-[12.5px] font-medium text-ink-800">{v.concept_title}</span>
                  <Chip variant="hollow">{v.node_type}</Chip>
                  <code className="font-mono text-[10.5px] text-ink-400">.{v.shape_path}</code>
                  {/* The tier is what determines consequence, so it sits beside
                      the severity rather than being left to be inferred. */}
                  <span
                    className={cx(
                      'ml-auto text-[10.5px]',
                      v.tier === 'tier1_blocking' ? 'text-danger' : 'text-ink-400',
                    )}
                    title={v.message}
                  >
                    {v.tier === 'tier1_blocking'
                      ? 'blocks release'
                      : v.tier === 'tier2_scoring'
                        ? 'lowers the scorecard'
                        : 'raises a queue item'}
                  </span>
                </div>
              ))}
            </div>

            {(s.violations ?? []).length === 0 && (
              <div className="flex items-center gap-2 rounded-xl border border-ok/30 bg-ok/[0.06] p-3 text-[12px] text-ink-700">
                <ShieldCheck size={14} className="text-ok" />
                Every concept satisfies its node type's shape.
              </div>
            )}
          </>
        )}
      </Panel>

      <FooterBanner
        icon={<Download size={17} />}
        title="Nothing here is synchronised"
        detail="PostgreSQL stays the system of record, so an export cannot drift — it can only age."
        action={
          <a
            href={`${API_BASE}/lakes/${lakeId}/export.ttl${scope}`}
            className="inline-flex items-center gap-1.5 rounded-lg border border-ink-900/[0.14] px-3 py-1.5 text-[12px] font-medium text-ink-700 transition hover:border-pwc-logo-bright hover:text-link"
          >
            <Download size={12} /> Export again
          </a>
        }
      />
    </div>
  )
}

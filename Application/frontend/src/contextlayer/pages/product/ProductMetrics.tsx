import { Link, useOutletContext } from 'react-router-dom'
import { Loader2, Ruler } from 'lucide-react'

import { api, useApi } from '../../lib/api'
import { Badge, Chip, Empty, ErrorNote, Section } from '../../components/ui'
import { GlassStat } from '../../components/Glass'
import { StateChip } from '../../components/StateChip'
import { OwnerBadge } from '../../components/TrustPanel'

/**
 * The metrics registry — the single shelf every approved number lives on.
 *
 * A dashboard and an AI assistant showing "restricted antimicrobial share"
 * must show the same value, which means one recipe, agreed once, consumed
 * everywhere. This tab is that shelf: recipe, unit, grain, lifecycle, owner,
 * and — first-class, not a footnote — the gaps. A metric that measures
 * nothing or is grounded in no source is listed with that said, because the
 * registry's job is to make incompleteness visible enough to fix.
 */

interface MetricRow {
  id: string
  path: string
  title: string
  description: string | null
  lifecycle: string
  owner_user_id: string | null
  layer: 'product' | 'lake'
  formula: string | null
  unit: string | null
  grain: string | null
  metric_type: string | null
  numerator: string | null
  denominator: string | null
  dimensions: string[]
  measures_edges: number
  grounding_edges: number
  gaps: string[]
}

export function ProductMetrics() {
  const { productId } = useOutletContext<{ productId: string }>()
  const { data, error, loading } = useApi<{
    metrics: MetricRow[]
    summary: { total: number; with_formula: number; fully_wired: number }
  }>(() => api.productMetrics(productId), [productId])

  const s = data?.summary

  return (
    <div className="space-y-5">
      <Section
        title="Metrics registry"
        icon={<Ruler size={15} />}
      >
        {loading && (
          <div className="flex items-center gap-2 px-1 py-6 text-[12.5px] text-ink-500">
            <Loader2 size={14} className="animate-spin" /> Reading the registry…
          </div>
        )}
        {error && <ErrorNote error={error} />}

        {s && (
          <div className="grid gap-3 sm:grid-cols-3">
            <GlassStat label="Metrics" value={s.total} hint="on this product's shelf" />
            <GlassStat label="With a recipe" value={s.with_formula} hint="formula stated, previewable" />
            <GlassStat
              label="Fully wired"
              value={s.fully_wired}
              hint="formula + measures an entity + grounded in a source"
            />
          </div>
        )}

        {data && data.metrics.length === 0 && (
          <div className="mt-3">
            <Empty
              title="No metrics on the shelf yet"
            />
          </div>
        )}

        {data && data.metrics.length > 0 && (
          <div className="mt-4 overflow-x-auto">
            <table className="w-full text-left text-[12.5px]">
              <thead>
                <tr className="border-b border-ink-900/[0.1] text-[10.5px] uppercase tracking-wide text-ink-400">
                  <th className="py-2 pr-4 font-semibold">Metric</th>
                  <th className="py-2 pr-4 font-semibold">Recipe</th>
                  <th className="py-2 pr-4 font-semibold">Grain</th>
                  <th className="py-2 pr-4 font-semibold">Wiring</th>
                  <th className="py-2 pr-4 font-semibold">Lifecycle</th>
                  <th className="py-2 font-semibold">Owner</th>
                </tr>
              </thead>
              <tbody>
                {data.metrics.map((m) => (
                  <tr key={m.id} className="border-b border-ink-900/[0.05] align-top last:border-0">
                    <td className="max-w-[300px] py-2.5 pr-4">
                      <Link
                        to={`/products/${productId}/concepts/${m.path}`}
                        className="font-medium text-ink-900 hover:text-brand-600"
                      >
                        {m.title}
                      </Link>
                      {m.layer === 'lake' && (
                        <Chip variant="hollow" className="ml-1.5">inherited</Chip>
                      )}
                      {m.description && (
                        <p className="mt-0.5 text-[11px] leading-snug text-ink-500">
                          {m.description}
                        </p>
                      )}
                    </td>
                    <td className="py-2.5 pr-4">
                      {m.metric_type && (
                        <Chip variant="ink" className="mb-1 mr-1.5">{m.metric_type}</Chip>
                      )}
                      {m.formula ? (
                        <code className="font-mono text-[11.5px] text-ink-800">{m.formula}</code>
                      ) : (
                        <span className="text-ink-400">none yet</span>
                      )}
                      {m.unit && (
                        <span className="ml-1.5 text-[10.5px] text-ink-400">{m.unit}</span>
                      )}
                      {/* A ratio whose halves are not separately stated cannot
                          be audited — MetricFlow's discipline, kept visible. */}
                      {m.metric_type === 'ratio' && (m.numerator || m.denominator) && (
                        <div className="mt-1 text-[10.5px] leading-snug text-ink-500">
                          <div>▲ {m.numerator ?? '—'}</div>
                          <div>▼ {m.denominator ?? '—'}</div>
                        </div>
                      )}
                    </td>
                    <td className="py-2.5 pr-4 text-ink-600">
                      {m.grain ?? '—'}
                      {m.dimensions.length > 0 && (
                        <div className="mt-1 flex flex-wrap gap-1">
                          {m.dimensions.map((d) => (
                            <Chip key={d} variant="hollow">by {d}</Chip>
                          ))}
                        </div>
                      )}
                    </td>
                    <td className="py-2.5 pr-4">
                      {m.gaps.length === 0 ? (
                        <Badge tone="ok">fully wired</Badge>
                      ) : (
                        <div className="flex flex-col gap-1">
                          {m.gaps.map((gap) => (
                            <Badge key={gap} tone="warn">{gap}</Badge>
                          ))}
                        </div>
                      )}
                    </td>
                    <td className="py-2.5 pr-4">
                      <StateChip state={m.lifecycle} size="sm" />
                    </td>
                    <td className="py-2.5">
                      <OwnerBadge userId={m.owner_user_id} role="owner" size="sm" />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="mt-3 border-t border-ink-900/[0.06] pt-2.5 text-[11px] leading-relaxed text-ink-400">
              Recipes are previewed against the live source in the Atlas editor before saving —
              the number, with its row count, is the fastest possible review of a formula.
            </p>
          </div>
        )}
      </Section>
    </div>
  )
}

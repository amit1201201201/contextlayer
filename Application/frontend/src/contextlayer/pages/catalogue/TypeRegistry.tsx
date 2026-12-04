import { GitBranch, Shapes } from 'lucide-react'
import { api, useApi } from '../../lib/api'
import { Badge, Chip, ErrorNote, Loading, Section } from '../../components/ui'
import { ShelfHeader } from './CatalogueHub'

/**
 * The Type Registry — **a governed registry, not an enum.**
 *
 * Ontology sprawl is the failure mode of every catalogue product ever sold: a
 * team adds "Metric (v2)" because the constraint on Metric was inconvenient,
 * and eighteen months later nobody can answer what a metric is. So registering
 * a type is an approved act carrying an impact preview that shows the
 * invalidation count *before* the approver decides, and a registry change gives
 * existing concepts a grace period — advisory in the Lake, blocking only from
 * the next promotion.
 *
 * The eight edge families are the other half. An unregistered edge type is
 * rejected **and the error names what is valid for that pair**, because a
 * refusal that does not say what would have worked just teaches people to stop
 * drawing edges.
 *
 * Seven of the eight ship with the platform and describe how the knowledge
 * layer relates to itself. The eighth, `domain`, ships EMPTY and fills up with
 * this organisation's own business verbs — proposed by the ontology engine from
 * real structure, registered only on a steward's accept, and shown here tagged
 * `yours`. That tag matters when somebody is deciding whether a type is safe to
 * change: a verb the platform shipped and a verb this business invented carry
 * very different blast radius.
 */
export function TypeRegistry() {
  const { data, error, loading } = useApi<any>(() => api.catalogue(), [])

  return (
    <div className="space-y-5 animate-fade-up">
      <ShelfHeader
        icon={<Shapes size={15} />}
        eyebrow="Type Registry"
        title="Type registry"
        sub="Manage the approved node and relationship types."
        right={
          <div className="rounded-xl border border-ink-900/[0.08] bg-paper/80 px-4 py-3 backdrop-blur-sm">
            <div className="text-[10.5px] font-semibold uppercase tracking-[0.14em] text-ink-500">
              Registered
            </div>
            <div className="mt-1 flex items-baseline gap-2">
              <span className="figure text-[30px] leading-none">
                {(data?.node_types ?? []).length}
              </span>
              <span className="text-[12px] text-ink-400">
                node · {(data?.edge_types ?? []).length} edge
              </span>
            </div>
          </div>
        }
      />

      {loading && <Loading rows={5} />}
      {error && <ErrorNote error={error} />}

      {data && (
        <Section
          title="Node type registry"
          icon={<Shapes size={15} />}
          bodyClass="p-0"
        >
          <table className="tbl">
            <thead>
              <tr>
                <th>Type</th>
                <th>What it is</th>
                <th>Constraints</th>
                <th className="!text-right">In use</th>
              </tr>
            </thead>
            <tbody>
              {(data.node_types ?? []).map((t: any) => (
                <tr key={t.key}>
                  <td>
                    <span className="font-medium text-ink-900">{t.label}</span>
                    {t.builtin && <span className="ml-2 text-[10px] text-ink-300">built-in</span>}
                  </td>
                  <td className="max-w-md text-[12px] leading-snug text-ink-500">{t.description}</td>
                  <td className="font-mono text-[12px] text-ink-600">{t.constraints}</td>
                  <td className="text-right font-mono text-[12px] text-ink-700">{t.in_use}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Section>
      )}

      {data && (
        <Section
          title="Edge type registry"
          icon={<GitBranch size={15} />}
          sub={
            <>
              Seven families ship with the platform;{' '}
              <strong className="text-ink-700">domain</strong> holds your own business verbs.
            </>
          }
          bodyClass="p-0"
        >
          <table className="tbl">
            <thead>
              <tr>
                <th>Edge</th>
                <th>Family</th>
                <th>Reads as</th>
                <th>From → To</th>
                <th>Mode</th>
                <th className="!text-right">In use</th>
              </tr>
            </thead>
            <tbody>
              {(data.edge_types ?? []).map((t: any) => (
                <tr key={t.key}>
                  <td className="font-mono text-[12px] font-medium text-brand-600">{t.key}</td>
                  <td>
                    <Chip variant={t.family === 'domain' ? 'brand' : undefined}>{t.family}</Chip>
                  </td>
                  {/* Both readings. A registry that shows only the forward verb
                      leaves anyone looking at an inbound arrow to reverse it in
                      their head, which is exactly where direction gets misread. */}
                  <td className="text-[11.5px] text-ink-600">
                    {t.label}
                    {t.inverse_label && (
                      <span className="text-ink-400"> · back: {t.inverse_label}</span>
                    )}
                  </td>
                  <td className="text-[11.5px] text-ink-500">
                    {(t.allowed_source_types ?? []).join(', ') || 'any'} →{' '}
                    {(t.allowed_target_types ?? []).join(', ') || 'any'}
                  </td>
                  <td>
                    {t.propose_only ? (
                      <Badge tone="warn" title="Behaviour-derived and mined — lands for steward confirmation, never as fact.">
                        propose-only
                      </Badge>
                    ) : t.builtin === false ? (
                      <Badge
                        tone="info"
                        title={
                          t.description ||
                          'Registered for this organisation from an ontology-engine proposal.'
                        }
                      >
                        yours
                      </Badge>
                    ) : t.inferable ? (
                      <Badge tone="info">inferable</Badge>
                    ) : (
                      <span className="text-[11.5px] text-ink-400">authored</span>
                    )}
                  </td>
                  <td className="text-right font-mono text-[12px] text-ink-700">{t.in_use}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Section>
      )}

    </div>
  )
}

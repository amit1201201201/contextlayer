import { Link } from 'react-router-dom'
import { AlertTriangle, Link2, Users, Wrench } from 'lucide-react'
import { api, useApi } from '../../lib/api'
import { Badge, Chip, Empty, ErrorNote, Loading, Section } from '../../components/ui'
import { ShelfHeader } from './CatalogueHub'

/**
 * Skills — expertise as a governed asset.
 *
 * A Skill is on this shelf for the same reason a model endpoint is: it is a
 * sanctioned artifact that shapes answers, and *"what expertise has this
 * organisation actually governed?"* is an organisation-level question, not a
 * per-lake one.
 *
 * The taxonomy that keeps it from overlapping its neighbours:
 * **a Skill reasons · a Decision Rule evaluates · a Process maps.** The
 * markdown carries *when and why*; the bound artifact carries the deterministic
 * *how* — which is precisely what preserves the no-LLM-math law. A Skill that
 * invokes nothing has no deterministic half, and the registry refuses it at
 * promotion; surfacing that here means the author finds out while they can
 * still fix it.
 */
export function Skills() {
  const { data, error, loading } = useApi<any>(() => api.catalogueSkills(), [])
  const skills: any[] = data?.skills ?? []
  const unbound = skills.filter((s) => !s.constraint_met)

  return (
    <div className="space-y-5 animate-fade-up">
      <ShelfHeader
        icon={<Wrench size={15} />}
        eyebrow="Skills"
        title="Skills"
        sub="Browse governed skills and the tools they invoke."
        right={
          <div className="rounded-xl border border-ink-900/[0.08] bg-paper/80 px-4 py-3 backdrop-blur-sm">
            <div className="text-[10.5px] font-semibold uppercase tracking-[0.14em] text-ink-500">
              Governed
            </div>
            <div className="mt-1 flex items-baseline gap-2">
              <span className="figure text-[30px] leading-none">{skills.length}</span>
              <span className="text-[12px] text-ink-400">
                skill{skills.length === 1 ? '' : 's'}
              </span>
            </div>
          </div>
        }
      />

      {loading && <Loading rows={3} />}
      {error && <ErrorNote error={error} />}

      {/* The registry constraint, surfaced where it can still be acted on
          rather than at the promotion that refuses it. */}
      {unbound.length > 0 && (
        <div className="flex flex-wrap items-center gap-3 rounded-xl border border-warn/30 bg-warn/[0.06] px-4 py-3">
          <AlertTriangle size={16} className="text-warn" />
          <span className="text-[12.5px] text-ink-700">
            <strong className="text-ink-900">
              {unbound.length} skill{unbound.length === 1 ? '' : 's'} invoke nothing.
            </strong>{' '}
            Reasoning with no bound artifact is an opinion — the type registry refuses these at
            promotion.
          </span>
        </div>
      )}

      {data && skills.length === 0 && (
        <Empty
          icon={<Wrench size={19} />}
          title="No Skills authored yet."
        />
      )}

      {skills.length > 0 && (
        <ul className="stagger space-y-3">
          {skills.map((s) => (
            <li key={s.id} className="tile p-5">
              <div className="flex flex-wrap items-center gap-2">
                <Link
                  to={`/lakes/${s.lake_id}/atlas`}
                  className="font-serif text-[17px] text-ink-900 transition-colors hover:text-brand-600"
                >
                  {s.title}
                </Link>
                <Chip variant="light">{s.lake}</Chip>
                {s.lifecycle === 'draft' && <Badge tone="muted">draft</Badge>}
                <span
                  className={s.constraint_met ? 'ml-auto' : 'ml-auto text-warn'}
                  title={
                    s.constraint_met
                      ? 'Bound to at least one deterministic artifact, as the registry requires.'
                      : 'Invokes nothing. The registry refuses this at promotion — reasoning with no bound artifact is an opinion.'
                  }
                >
                  <span className="inline-flex items-center gap-1 text-[11.5px]">
                    <Link2 size={11} />
                    {s.invokes} invoked
                  </span>
                </span>
              </div>

              {s.capability_statement && (
                <p className="mt-1.5 max-w-3xl text-[12.5px] leading-relaxed text-ink-600">
                  {s.capability_statement}
                </p>
              )}

              <div className="mt-2 flex flex-wrap items-center gap-1.5">
                <span className="font-mono text-[10.5px] text-ink-400">{s.path}</span>
                {(s.serves ?? []).length > 0 && (
                  <>
                    <span className="text-ink-300">·</span>
                    <Users size={11} className="text-ink-400" />
                    {s.serves.map((p: string) => (
                      <Chip key={p} variant="light">
                        {p}
                      </Chip>
                    ))}
                  </>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}

      {data && (
        <Section title="The taxonomy that ends the overlap" icon={<Wrench size={15} />}>
          <div className="grid gap-4 sm:grid-cols-4">
            {[
              ['A Skill', 'reasons', 'When and why, bound to a deterministic how.'],
              ['A Decision Rule', 'evaluates', 'Trigger, tiers, exceptions, authority — and an evaluator.'],
              ['A Process', 'maps', 'How work flows, step by step, with its handoffs.'],
              ['A playbook', 'orders', 'Which Skills to apply, in what sequence, for consumption.'],
            ].map(([what, verb, blurb]) => (
              <div key={what}>
                <div className="text-[12.5px] text-ink-900">
                  <strong>{what}</strong>{' '}
                  <span className="text-brand-600">{verb}</span>
                </div>
                <p className="mt-1 text-[11.5px] leading-relaxed text-ink-500">{blurb}</p>
              </div>
            ))}
          </div>
          <p
            className="mt-3 border-t border-ink-900/[0.06] pt-2.5 text-[11.5px] leading-relaxed text-ink-500"
            title={data.note}
          >
            {String(data.note).split('. ')[0]}.
          </p>
        </Section>
      )}
    </div>
  )
}

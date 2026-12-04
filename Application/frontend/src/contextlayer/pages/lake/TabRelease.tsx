import { useOutletContext } from 'react-router-dom'
import { CheckCircle2, GitCommitVertical, Lock, Rocket, ShieldAlert } from 'lucide-react'
import { api, useApi } from '../../lib/api'
import { Badge, Chip, Empty, Section } from '../../components/ui'

/**
 * Release — Dev → Test → Prod, for meaning.
 *
 * **A Lake has no environments.** Stages belong to a *product's compiled
 * version*, which is why this tab shows versions rather than a lake state.
 * That single choice — version the product, not the Lake — is what turns
 * release discipline from an expensive copy-management problem into a
 * pointer move.
 *
 * The subtle rule the gate table exists to state: **evaluations do not block
 * entry to Test — they gate exit from it.** Requiring a passing suite before a
 * candidate can even be frozen for testing is circular, because you freeze
 * first and test second. It also removes a perverse incentive: under a
 * blocking Dev→Test gate, the cheapest way into Test is to weaken the suite.
 */
export function TabRelease() {
  const { lakeId } = useOutletContext<any>()
  const { data } = useApi<any>(() => api.products(), [])
  const products = (data?.products ?? []).filter((p: any) => p.lake_id === lakeId)

  return (
    <div className="space-y-5">
      <div className="grid gap-3 sm:grid-cols-3">
        <Stage
          name="Dev"
          tone="dev"
          what="The product's working compile — build and iterate freely."
          mutable="Yes, continuously"
        />
        <Stage
          name="UAT"
          tone="uat"
          what="A frozen, immutable candidate: evaluated, reviewed, tried by real agents."
          mutable="No — a fixed snapshot"
        />
        <Stage
          name="Prod"
          tone="prod"
          what="The published truth consumers are served."
          mutable="Only by a governed promotion"
        />
      </div>

      <Section
        title="Products in this lake"
        icon={<Rocket size={15} />}
        sub="Several products can live in one Lake, each binding its own sources and compiling on its own cadence."
        bodyClass="p-0"
      >
        {products.length === 0 ? (
          <Empty
            icon={<Rocket size={19} />}
            title="No products built from this lake yet."
          />
        ) : (
          <ul className="divide-y divide-ink-900/[0.05]">
            {products.map((p: any) => (
              <li key={p.id} className="px-5 py-4">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-serif text-[17px] text-ink-900">{p.name}</span>
                  <Badge
                    tone={p.stage === 'prod' ? 'ok' : p.stage === 'draft' ? 'muted' : 'brand'}
                  >
                    {p.stage_label ?? 'Draft'}
                  </Badge>
                  {p.owns_meaning_layer && (
                    <Chip variant="brand" title="This product compiles its own meaning layer, overlaying the lake-shared one. Reads resolve product over shared.">
                      own meaning layer
                    </Chip>
                  )}
                </div>
                {p.versions?.length > 0 ? (
                  <div className="mt-2 flex flex-wrap gap-1.5">
                    {p.versions.map((v: any) => (
                      <span
                        key={v.id}
                        className="chip chip-light"
                        title={v.stage === 'prod' ? 'Live. Rollback is a single-column pointer move.' : undefined}
                      >
                        {v.version ?? 'dev'} · {v.stage_label ?? v.stage}
                      </span>
                    ))}
                  </div>
                ) : (
                  <div className="mt-1.5 text-[11.5px] text-ink-400">No versions cut yet.</div>
                )}
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section title="The gate sequence" icon={<ShieldAlert size={15} />} bodyClass="p-0">
        <table className="tbl">
          <thead>
            <tr>
              <th>Gate</th>
              <th>Dev → Test (freeze)</th>
              <th>Test → Prod (release)</th>
            </tr>
          </thead>
          <tbody>
            <Gate g="Conformance" a="Schema valid, link integrity ≥ 0.95" b="Same, link integrity ≥ 0.99" />
            <Gate
              g="Evaluation"
              a="Advisory — runs and reports, never blocks"
              b="Platform floor 95% + no-regression"
              note="They do not block entry to Test — they gate exit from it. You freeze first, then test."
            />
            <Gate g="Coverage" a="Description coverage ≥ 0.80 on new concepts" b="≥ 0.95; all changed concepts reviewer-verified" />
            <Gate g="Source binding" a="May read a sandbox or masked production source" b="Must be a production-classed source" />
            <Gate
              g="Human approval"
              a="1 approver: Reviewer"
              b="Developer requests; Department Admin approves"
              note="The checkers rotate by stage because the questions differ — 'is the meaning right?' versus 'do we accept serving this now?'"
            />
          </tbody>
        </table>
      </Section>

      <div className="grid gap-5 sm:grid-cols-2">
        <Section title="Rollback and retirement" icon={<CheckCircle2 size={15} />}>
          <p className="text-[12.5px] leading-relaxed text-ink-600">
            A live version that goes wrong is rolled back by <strong>re-pointing</strong> to a
            previous signed version — a single-column update, no recompile, and the previous version
            never stopped serving.
          </p>
          <p className="mt-2 text-[12.5px] leading-relaxed text-ink-600">
            Retirement is deliberate rather than emergency:{' '}
            <span className="font-mono text-[11.5px]">active → deprecated → sunset → archived</span>,
            with a sunset date never sooner than the longest active grant. A grant issued for ninety
            days is a promise.
          </p>
        </Section>
      </div>
    </div>
  )
}

function Stage({ name, tone, what, mutable }: { name: string; tone: 'dev' | 'uat' | 'prod'; what: string; mutable: string }) {
  const color = { dev: '#7D7D7D', uat: '#B26A00', prod: '#1F3A5F' }[tone]
  return (
    <div className="rounded-xl border border-ink-900/[0.07] bg-paper p-4">
      <div className="flex items-center gap-2">
        <span className="h-2.5 w-2.5 rounded-full" style={{ background: color }} />
        <span className="font-display text-[15px] font-bold text-ink-900">{name}</span>
      </div>
      <p className="mt-1.5 text-[12px] leading-relaxed text-ink-600">{what}</p>
      <div className="mt-2 text-[11px] text-ink-400">Mutable: {mutable}</div>
    </div>
  )
}

function Gate({ g, a, b, note }: { g: string; a: string; b: string; note?: string }) {
  return (
    <tr>
      <td className="font-medium text-ink-900">
        {g}
        {note && <div className="mt-0.5 text-[10.5px] font-normal leading-snug text-ink-400">{note}</div>}
      </td>
      <td className="text-[12px]">{a}</td>
      <td className="text-[12px] font-medium text-ink-800">{b}</td>
    </tr>
  )
}

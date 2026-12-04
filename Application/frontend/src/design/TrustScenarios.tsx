/**
 * The trust grid — all four guarantees visible at once, each independently
 * expandable.
 *
 * NOT a single-select chooser any more. That version showed one guarantee at
 * a time behind a click, which is a storytelling grammar — reveal one big
 * idea, then the next — built for a product tour, not a compliance section.
 * The audience here (an auditor, a security reviewer) wants the opposite: see
 * every guarantee at a glance, then drill into the technical proof for the
 * one they care about. Real enterprise trust pages (AWS Compliance,
 * Salesforce Trust, SOC 2 trust centers) grid every control up front for
 * exactly this reason — nothing is hidden behind a "pick one" interaction.
 *
 * Each card keeps its own `open` state, so expanding one guarantee's
 * enforcement detail says nothing about the other three — a reviewer working
 * through the grid left to right doesn't lose their place.
 *
 * Shared by both public Landing copies; lives in `src/design/` so they cannot
 * drift.
 */
import { useState } from 'react'
import { ChevronDown } from 'lucide-react'

type Guarantee = {
  name: string
  display: string
  chips: string[]
  body: string
  enforced: string[]
}

const GUARANTEES: Guarantee[] = [
  {
    name: 'Role-based access',
    display: 'The right access for each responsibility',
    chips: ['RBAC', 'Scoped permissions', 'Managed identity'],
    body: 'Define what users can view, build, approve and operate according to their role and organisational scope. Shared identity and permission controls apply across both product experiences.',
    enforced: [
      'Roles and actions are managed as explicit platform permissions',
      'Administrative, developer, approver and consumer responsibilities can be separated',
      'Protected operations validate identity and access before execution',
    ],
  },
  {
    name: 'Approval workflows',
    display: 'Human control at material decisions',
    chips: ['Named reviewers', 'Decision history', 'Promotion gates'],
    body: 'Route sensitive changes and agent actions to authorised reviewers. Approval state, reviewer decisions and deployment transitions remain visible as work moves between environments.',
    enforced: [
      'Approval requests are assigned to authenticated users with the required role',
      'Decisions are stored with status, ownership and environment context',
      'UAT and production publishing follow controlled lifecycle transitions',
    ],
  },
  {
    name: 'Traceability and versioning',
    display: 'Know what changed and what ran',
    chips: ['Versioned assets', 'Lineage', 'Execution records'],
    body: 'Keep context products, agents and their dependencies tied to identifiable versions. Operational records help teams understand which configuration, environment and governed assets supported an outcome.',
    enforced: [
      'Published agent versions retain frozen snapshots of dependent resources',
      'Context concepts and products carry source and lifecycle metadata',
      'Execution, approval and deployment records support investigation and review',
    ],
  },
  {
    name: 'Runtime safeguards',
    display: 'Controls travel with the workflow',
    chips: ['Guardrails', 'Human-in-the-loop', 'Observability'],
    body: 'Combine policy guardrails, human approval steps and operational monitoring around agent execution. Controls can be selected according to the risk and delivery model of each use case.',
    enforced: [
      'Guardrails are registered and bound to the agents that require them',
      'Human-in-the-loop nodes can pause workflows for authorised decisions',
      'Observability captures runtime behaviour for ongoing operational review',
    ],
  },
]

export function TrustScenarios() {
  return (
    <div className="reveal">
      <p className="text-[13.5px] text-ink-600">
        Four control areas, each connected to the way the platform is operated.
      </p>

      <div className="mt-6 grid gap-5 sm:grid-cols-2">
        {GUARANTEES.map((g, i) => (
          <GuaranteeCard key={g.name} guarantee={g} delayMs={i * 60} />
        ))}
      </div>

      <p className="mt-5 text-[11.5px] text-ink-500">
        Controls are applied through platform identity, lifecycle, policy and runtime services.
      </p>
    </div>
  )
}

function GuaranteeCard({ guarantee: g, delayMs }: { guarantee: Guarantee; delayMs: number }) {
  const [open, setOpen] = useState(false)

  return (
    <div
      className="card-pwc reveal p-6 sm:p-7"
      style={{ transitionDelay: `${delayMs}ms` }}
    >
      {/* THE NAME CARRIES THE HEADLINE — the term an auditor searches for,
          not the tagline. The punchy phrase survives as a small caption
          underneath, not the thing carrying the type scale. */}
      <h3 className="font-serif text-[20px] leading-[1.2] text-ink-900 sm:text-[22px]">
        {g.name}
      </h3>
      <p className="mt-1 text-[13px] text-ink-500">{g.display}</p>

      <div className="mt-4 flex flex-wrap gap-2">
        {g.chips.map((c) => (
          <span
            key={c}
            className="bg-pwc-peach-deep px-2.5 py-1 text-[12px] font-medium text-ink-900"
          >
            {c}
          </span>
        ))}
      </div>

      <p className="mt-4 text-[14px] leading-relaxed text-ink-700">{g.body}</p>

      <button
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="mt-5 flex items-center gap-2 text-[14px] font-medium text-ink-900 transition-colors hover:text-brand-600"
      >
        How is it enforced?
        <ChevronDown
          size={16}
          className={`transition-transform duration-300 ${open ? 'rotate-180' : ''}`}
        />
      </button>
      {open && (
        <ul className="mt-3 space-y-2 duration-300 animate-in fade-in slide-in-from-top-1">
          {g.enforced.map((e) => (
            <li key={e} className="flex items-start gap-2.5 text-[13px] text-ink-700">
              <span className="mt-[6px] h-1.5 w-1.5 shrink-0 bg-pwc-logo-bright" />
              {e}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

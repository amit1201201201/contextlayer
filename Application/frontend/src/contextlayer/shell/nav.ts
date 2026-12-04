import {
  BrainCircuit,
  Boxes,
  Cable,
  Code2,
  Gauge,
  Inbox,
  Layers,
  MessagesSquare,
  Rocket,
  Store,
  Activity,
  Wallet,
  type LucideIcon,
} from 'lucide-react'

/**
 * The nine navigation sections.
 *
 * Observability and Governance were one section holding two views. Both are
 * gone: the section now points at FinOps, and the Decision ledger it described
 * is no longer offered anywhere in the product.
 *
 * The ordering encodes the rhythm of the work: 1–2 time-ordered (what is
 * happening, what is mine), 3–4 object-ordered (what I build, what I run),
 * 5–6 evidence-ordered (is it working, was it allowed), 7–8 configuration.
 * **Section 9 sits outside that taxonomy on purpose** — the Copilot is neither
 * build, serve, evidence nor config; it is consumption, and it is the section
 * most people in the organisation open most days.
 */
/**
 * Rail groups.
 *
 * These are not a new taxonomy — they are the one this file already documents
 * above, made visible. 1–2 are time-ordered, 3–4 object-ordered, 5 is evidence,
 * 6–7 configuration. Section 8 sits outside it deliberately: the Copilot is
 * neither build, serve, evidence nor config, so it carries `group: null` and
 * renders ungrouped at the foot of the rail rather than being filed under a
 * heading that would misdescribe it.
 */
export type GroupKey = 'now' | 'build' | 'evidence' | 'configure'

export interface AreaGroup {
  key: GroupKey
  label: string
}

/** Render order. A group with no reachable areas is not rendered at all. */
export const AREA_GROUPS: AreaGroup[] = [
  { key: 'now', label: 'Overview' },
  { key: 'build', label: 'Build & run' },
  { key: 'evidence', label: 'Govern & monitor' },
  { key: 'configure', label: 'Platform resources' },
]

/** A page reachable from inside a section, listed under it in the rail. */
export interface AreaChild {
  key: string
  to: string
  label: string
  /**
   * Promote a high-value destination to a peer link in another rail group.
   * Access still comes from its owning area, so visual information
   * architecture never invents a new permission boundary.
   */
  group?: GroupKey
  icon?: LucideIcon
}

export interface Area {
  key: string
  n: number
  to: string
  label: string
  icon: LucideIcon
  question: string
  /** Keep the area as a permission owner and command destination, but omit it
   * when its useful child destinations are promoted directly into the rail. */
  showInRail?: boolean
  /**
   * Pages inside this section, revealed by the chevron beside it.
   *
   * **The parent stays clickable.** A section header that only expands makes
   * its own landing page unreachable — the Catalogue hub is a real page with a
   * real overview on it, and burying it behind a disclosure to save one row
   * loses more than it saves. The chevron and the label are separate targets.
   *
   * These are NOT separately permissioned. The rail filters on `areas` from
   * `GET /me`, which is per SECTION; a child listed here is reachable exactly
   * when its parent is. Gating them individually would need the resolver to
   * answer per page, and inventing that answer here — the one place it would
   * be plausible and wrong — is how a nav starts lying about permissions.
   */
  children?: AreaChild[]
  /*
   * `actions: string[]` USED TO BE HERE AND IS DELETED.
   *
   * It declared, per area, which actions granted the section — and nothing
   * read it. Thirty-three action names, of which most were not in the
   * platform catalogue at all: `dashboard.read`, `queue.read`,
   * `approval.read`, `trace.read`, `metric.read`, `audit.read` are not
   * actions the backend has ever issued. The real ones are `lake.read`,
   * `queue.work`, `proposal.approve`, `ledger.read`.
   *
   * A dead list is harmless; a dead list that LOOKS like the permission model
   * is not, because the next person to gate a control reaches for it. That is
   * D3 one layer out: a second place for the mapping to be wrong in.
   *
   * The rail already filters on `areas` from `GET /me`, and the per-area
   * actions now arrive as `area_actions` from the same resolver.
   */
  /**
   * Which rail group this sits in. **Required** — a new section must declare a
   * group rather than quietly disappearing from a grouped rail. `null` is the
   * explicit "outside the taxonomy" answer, not a default.
   */
  group: GroupKey | null
}

/**
 * ADMINISTRATION IS NOT IN THIS LIST, and that is deliberate.
 *
 * It is reached from the account menu, the way AgentFabric's Admin Page is,
 * and it renders OUTSIDE the shell -- no rail, no breadcrumb. Administering
 * people is not one of the eight places you work; it is somewhere you step
 * out to, do a thing, and come back from. Keeping it in the rail put a
 * settings screen on the same footing as the Dashboard and the Catalogue.
 *
 * The area key still exists in `AreaKey` and the server still returns a
 * verdict for it -- that verdict is what decides whether the menu entry is
 * shown. Removing the rail item did not remove the permission.
 */
export const AREAS: Area[] = [
  {
    key: 'dashboard',
    n: 1,
    to: '/dashboard',
    label: 'Dashboard',
    icon: Gauge,
    question: 'What is happening, and what needs a human now?',
    group: 'now',
  },
  {
    key: 'work',
    n: 2,
    to: '/work',
    label: 'Approvals',
    icon: Inbox,
    question: 'What is awaiting my approval?',
    group: 'now',
  },
  {
    key: 'lakes',
    n: 3,
    to: '/lakes',
    label: 'Lakes',
    icon: Layers,
    question: 'What I build — the cockpit for a domain and its products',
    group: 'build',
  },
  {
    key: 'operations',
    n: 4,
    to: '/operations',
    label: 'Operations',
    icon: Rocket,
    question: 'What I run and serve — releases, products, grants, jobs',
    group: 'build',
  },
  {
    key: 'observability',
    n: 5,
    to: '/finops',
    label: 'FinOps',
    icon: Wallet,
    question: 'What is this costing, and what is driving it?',
    group: 'evidence',
    /*
     * THE KEY IS STILL `observability`, deliberately.
     *
     * `GET /me` returns `areas` keyed by section, and the rail filters on it.
     * Renaming the key here would make this section unreachable for everybody
     * until the control plane's vocabulary was changed to match — a nav entry
     * that silently disappears for the users who need it most. The label and
     * the destination are this product's business; the key is a contract with
     * another service, and it changes on that service's schedule.
     */
    children: [
      { key: 'finops-spend', to: '/finops', label: 'Spend' },
      { key: 'finops-rates', to: '/finops?tab=rates', label: 'Model rates' },
    ],
  },
  {
    key: 'catalogue',
    n: 6,
    to: '/catalogue',
    label: 'Catalogue',
    icon: Boxes,
    question: 'The approved models, sources, tools and packs',
    group: 'configure',
    showInRail: false,
    // Every one of these was already a route and reachable only by landing on
    // the hub and clicking through. Several pages behind one word is a section
    // people stop opening.
    //
    // The TYPE REGISTRY is deliberately absent. Its route still exists and
    // still renders, so a bookmark or a link from elsewhere keeps working —
    // it is hidden from the menus, not withdrawn. Listing it put an
    // internals-shaped page in front of every reader of the Catalogue, and a
    // menu is a claim about what people should be doing.
    children: [
      {
        key: 'models',
        to: '/catalogue/models',
        label: 'Models',
        group: 'configure',
        icon: BrainCircuit,
      },
      {
        key: 'connections',
        to: '/catalogue/connections',
        label: 'Context Connect',
        group: 'configure',
        icon: Cable,
      },
      {
        key: 'mcp',
        to: '/catalogue/mcp',
        label: 'MCP servers',
        group: 'configure',
        icon: Boxes,
      },
      {
        key: 'skills',
        to: '/catalogue/skills',
        label: 'Skills',
        group: 'configure',
        icon: Code2,
      },
      {
        key: 'exchange',
        to: '/catalogue/exchange',
        label: 'Marketplace',
        group: 'configure',
        icon: Store,
      },
    ],
  },
  {
    key: 'copilot',
    n: 7,
    to: '/copilot',
    label: 'Copilot',
    icon: MessagesSquare,
    question: 'Ask the business a question',
    group: null,
  },
]

/** The Lake Cockpit's tabs — lenses on one lake, never separate destinations. */
export const LAKE_TABS = [
  { to: '', label: 'Overview', end: true },
  // Products sits second here too — the cockpit strip and this list must not
  // disagree about the order of the same tabs.
  { to: 'products', label: 'Products' },
  // Lineage is no longer a tab. It is a lens inside the Data Fabric, together
  // with the source picker, the schema browser and the ER view — because
  // "where did this come from" and "what is actually in it" are the same
  // question asked twice, and answering them on two screens meant neither
  // could reach the other's data.
  { to: 'fabric', label: 'Data Fabric' },
  { to: 'compose', label: 'Compose' },
  { to: 'graph', label: 'Graph' },
  { to: 'atlas', label: 'Atlas' },
  { to: 'pulse', label: 'Pulse' },
  { to: 'playground', label: 'Playground' },
  { to: 'settings', label: 'Settings' },
] as const


/**
 * **Where each persona lands after signing in.**
 *
 * Everyone signs in through the same door and then arrives somewhere
 * different, because a Reviewer wants a queue and a Consumer wants a search
 * box — and giving both a dashboard serves neither. Sending everyone to
 * `/dashboard` is not a neutral default: it puts a Reviewer one navigation away
 * from the only screen they use all day, and shows a Consumer a fleet view of
 * work they cannot reach.
 *
 * The landing is chosen by the ACTING BINDING, not by a stored preference, so
 * a person who switches scope lands where that binding belongs.
 */
export const LANDING_BY_ROLE: Record<string, string> = {
  // Their first responsibility is access, not the fleet.
  super_admin: '/administration',
  // The question is "where is my domain drifting", which the dashboard answers.
  // The attention band is dominated by their own gates and grants.
  workspace_admin: '/dashboard',
  // Straight to the work.
  creator: '/lakes',
  // An inbox, not a dashboard: a queue with a claim button and the next item ready.
  reviewer: '/work',
  // A search box, and none of the workshop behind it.
  consumer: '/copilot',
}

/** The landing for an acting role, falling back to the dashboard. */
export function landingFor(role: string | null | undefined): string {
  return (role && LANDING_BY_ROLE[role]) || '/dashboard'
}

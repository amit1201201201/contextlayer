/** The RBAC surface of the control plane. See app/api/rbac.py. */
import { apiGet, apiPost, apiPut, type RequestOptions } from './http'

const BASE = '/platform/v1/rbac'

function via(options?: RequestOptions): RequestOptions {
  return { ...options, base: BASE }
}

export type AppKey = 'agentcore' | 'helix'

export interface AppSummary {
  app: AppKey
  roles: number
  actions: number
}

export interface Role {
  id: string
  app: AppKey
  key: string
  display_name: string | null
  is_bundle: boolean | null
  is_read_only: boolean | null
  can_approve: boolean | null
  min_scope_type: string | null
  action_count: number
}

export interface Action {
  key: string
  plane: AppKey
  description: string | null
  risk_class: string | null
  requires_mfa_freshness: boolean | null
}

export const listApps = () => apiGet<AppSummary[]>('/apps', undefined, via())

export const listRoles = (app: AppKey) =>
  apiGet<Role[]>('/roles', { app }, via())

export const listActions = (app: AppKey) =>
  apiGet<Action[]>('/actions', { app }, via())

export const getRoleActions = (roleId: string) =>
  apiGet<{ role_id: string; app: AppKey; key: string;
           action_keys: string[] }>(`/roles/${roleId}/actions`, undefined, via())

export const setRoleActions = (roleId: string, actionKeys: string[]) =>
  apiPut<{ role_id: string; action_keys: string[] }>(
    `/roles/${roleId}/actions`, { action_keys: actionKeys }, via())

export const createRole = (body: {
  app: AppKey
  key: string
  display_name?: string
}) => apiPost<Role>('/roles', body, via())

/**
 * Group actions the way the screen reads them.
 *
 * The catalogue key is `<product>.<action>`, and the second half carries the
 * shape: `view_x_page` is page access, everything else is an action on that
 * page. Grouping on that is a presentation choice made HERE rather than in the
 * database, so a re-grouping is a UI change and not a migration.
 */
/**
 * Helix's nine areas, and the capabilities each page carries.
 *
 * A PINNED PROJECTION of `_AREA_ACTIONS` in `contextlayer/core/app/api/
 * platform_routes.py`, which is the authority — it is what the rail and
 * `/me/areas` actually resolve against. The console talks to the control
 * plane and not to Helix, so it cannot ask; `tests/test_the_console_knows_
 * helix_pages.py` reads both and fails if they drift, the same bargain
 * `DUAL_CONTROL_ACTIONS` already makes with the catalogue.
 *
 * ELEVEN CAPABILITIES ARE NOT IN THAT MAP because no area is GATED on them —
 * you do not lose the Lakes page for lacking `concept.write`, you lose the
 * Author button. They are placed under the page they are exercised on, which
 * is a presentation choice and is why it lives here rather than in the
 * database.
 */
const HELIX_PAGES: { area: string; label: string; actions: string[] }[] = [
  { area: 'dashboard', label: 'Dashboard', actions: ['lake.read'] },
  { area: 'work', label: 'My Work',
    actions: ['queue.work', 'proposal.open', 'proposal.approve'] },
  { area: 'lakes', label: 'Lakes',
    actions: ['lake.read', 'concept.write', 'rule.manage'] },
  { area: 'catalogue', label: 'Catalogue',
    actions: ['source.manage', 'connection.create', 'model.manage', 'profile.manage'] },
  { area: 'operations', label: 'Operations',
    actions: ['lake.compile', 'pulse.operate', 'promotion.request', 'promotion.approve',
              'product.promote.test', 'product.promote.prod', 'product.publish'] },
  // TWO SCREENS, TWO REQUIREMENTS. The decision ledger asks `ledger.read`;
  // FinOps -- Spend and Model rates -- asks `lake.read` to look and
  // `model.manage` to set a rate. Both of the latter also appear under the
  // pages they were first listed on, for the same reason `role.grant` appears
  // twice below: Helix reaches the same capability from two screens, and an
  // operator revoking it from one page must be able to see that the other
  // goes with it.
  { area: 'observability', label: 'Evidence',
    actions: ['ledger.read', 'lake.read', 'model.manage'] },
  // `role.grant` appears under BOTH, because Helix gates both areas on it.
  // Listed under Administration alone, revoking it there would have closed
  // Governance as well with nothing on screen saying so — which is the
  // drift the console/Helix page test exists to catch, and did.
  { area: 'governance', label: 'Governance',
    actions: ['grant.manage', 'access.recertify', 'role.grant', 'product.share',
              'product.share.external', 'secret.reveal', 'breakglass.invoke'] },
  { area: 'administration', label: 'Administration',
    actions: ['role.grant', 'access.recertify'] },
  { area: 'copilot', label: 'Copilot', actions: ['product.consume'] },
]

/**
 * Helix, grouped by PAGE rather than by key convention.
 *
 * The generic grouper below reads Agent Fabric's naming — `view_x_page`, then
 * `add_`/`edit_`/`delete_` verbs on a shared stem. Helix keys are `noun.verb`
 * (`helix.concept.write`), so nothing matched: every action became its own
 * one-row "page" and the Tabs column read "Actions" on all 26. The screen
 * listed `Access.recertify` and `Concept.write` as if they were screens.
 */
function groupHelix(actions: Action[]) {
  const byKey = new Map(actions.map((a) => [a.key.replace(/^helix\./, ''), a]))
  const used = new Set<string>()
  const out = HELIX_PAGES.map(({ area, label, actions: keys }) => {
    const page = byKey.get(`view_${area}_page`)
    if (page) used.add(`view_${area}_page`)
    const rows = keys.map((k) => byKey.get(k)).filter(Boolean) as Action[]
    rows.forEach((r) => used.add(r.key.replace(/^helix\./, '')))
    return { group: label, pageAccess: page ? [page] : [], actions: rows }
  }).filter((g) => g.pageAccess.length || g.actions.length)

  // ANYTHING THE MAP DOES NOT NAME still has to be grantable. A capability
  // added to the catalogue and not to HELIX_PAGES would otherwise vanish from
  // this screen — present in the database, ungrantable through the UI, and
  // invisible rather than obviously missing.
  const orphans = actions.filter((a) => !used.has(a.key.replace(/^helix\./, '')))
  if (orphans.length) {
    out.push({ group: 'Not yet on a page', pageAccess: [], actions: orphans })
  }
  return out
}

export function groupActions(actions: Action[], app?: AppKey): {
  group: string
  pageAccess: Action[]
  actions: Action[]
}[] {
  if (app === 'helix') return groupHelix(actions)

  const buckets = new Map<string, { pageAccess: Action[]; actions: Action[] }>()

  for (const action of actions) {
    const bare = action.key.split('.').slice(1).join('.')
    const isPage = /^view_.*_page$|^view_dashboard$|^view_models$/.test(bare)
    // "view_projects_page" -> "projects"; "edit_project" -> "project"
    const stem = bare
      .replace(/^view_/, '')
      .replace(/_page$/, '')
      .replace(/^(add|edit|delete|retire|copy|start_stop|enable_disable|request|move)_/, '')
    const group = stem.replace(/_/g, ' ').replace(/^\w/, (c) => c.toUpperCase())

    const bucket = buckets.get(group) ?? { pageAccess: [], actions: [] }
    ;(isPage ? bucket.pageAccess : bucket.actions).push(action)
    buckets.set(group, bucket)
  }

  return [...buckets.entries()]
    .map(([group, v]) => ({ group, ...v }))
    .sort((a, b) => a.group.localeCompare(b.group))
}

/**
 * The control plane, at `/platform/v1`.
 *
 * A thin layer over `http.ts` rather than a second client: the timeouts, the
 * error envelope, the correlation id and the offline detection are already
 * written there and are not worth having two versions of.
 *
 * AUTHENTICATION IS THE COOKIE, and it works only because everything is
 * same-origin. The browser talks to :3200; Vite proxies `/api` to AgentCore
 * and `/platform` to the control plane. So the `access_token_ag` cookie
 * AgentCore set at login is sent to BOTH, and `require_operator` on the
 * control plane verifies it. Point this at `http://localhost:8007` directly
 * and every call returns 401 with no cookie attached -- the fix is the proxy,
 * not a header.
 */
import { apiDelete, apiGet, apiPost, type RequestOptions } from './http'

// Same base as http.ts's default now that identity moved; kept explicit so
// a future change to the shell's default cannot silently repoint the
// operator console at another service.
const BASE = '/platform/v1'

function via(options?: RequestOptions): RequestOptions {
  return { ...options, base: BASE }
}

// --------------------------------------------------------------------------
//  Types — only the fields the console reads.
// --------------------------------------------------------------------------
export interface Org {
  id: string
  name: string
  description: string | null
  tier: string
  status: string
  products: string[]
  created_at?: string
}

export interface Workspace {
  id: string
  kind: string
  key: string
  name: string
  scope_path: string
  status: string | null
}

export interface Identity {
  principal_id: string
  person_id: string | null
  email: string | null
  display_name?: string | null
  type: string
}

export interface Binding {
  id: string
  subject_id: string
  app: string
  role: string
  scope_path: string
  granted_at: string
  granted_by: string | null
  revoked_at: string | null
  email: string | null
  display_name: string | null
}

/** Seeded in `platform_roles`. Bindable today, per app. */
export const ROLES: Record<'agentcore' | 'helix', string[]> = {
  agentcore: ['root', 'super_admin', 'department_admin', 'developer',
              'business_user', 'consumer'],
  helix: ['super_admin', 'workspace_admin', 'creator', 'reviewer', 'consumer'],
}

// --------------------------------------------------------------------------
//  Calls
// --------------------------------------------------------------------------
export const listOrgs = (app?: 'agentcore' | 'helix') =>
  apiGet<Org[]>('/orgs', app ? { app } : undefined, via())

export const createOrg = (body: {
  name: string
  description?: string
  tier?: string
  products?: string[]
}) => apiPost<Org>('/orgs', body, via())

/** Deleting an organisation (deletion plan U3): restorable -- everything stops, nothing is erased. Root only. */
export const deleteOrg = (orgId: string, confirmName: string) =>
  apiPost<{ status: string; people_signed_out: number }>(`/orgs/${orgId}:delete`, { confirm_name: confirmName }, via())

export const restoreOrg = (orgId: string) => apiPost<{ status: string }>(`/orgs/${orgId}:restore`, {}, via())

export const listWorkspaces = (orgId: string) =>
  apiGet<Workspace[]>(`/orgs/${orgId}/workspaces`, undefined, via())

export const createWorkspace = (orgId: string, body: {
  kind: 'domain' | 'workspace'
  key: string
  name: string
  parent_id?: string | null
}) => apiPost<Workspace>(`/orgs/${orgId}/workspaces`, body, via())

export const listIdentities = (orgId: string) =>
  apiGet<Identity[]>(`/orgs/${orgId}/identities`, undefined, via())

export const createIdentity = (orgId: string, body: {
  email: string
  display_name?: string
  person: {
    primary_idp_subject: string
    display_name?: string
    contact_email?: string
  }
}) => apiPost<Identity>(`/orgs/${orgId}/identities`, body, via())

export const listBindings = (orgId: string, includeRevoked = false) =>
  apiGet<Binding[]>(`/orgs/${orgId}/bindings/all`,
                    { include_revoked: includeRevoked }, via())

export const createBinding = (orgId: string, body: {
  subject_id: string
  app: 'agentcore' | 'helix'
  role: string
  scope_path: string
  grant_reason?: string
}) => apiPost<Binding>(`/orgs/${orgId}/bindings`, body, via())

export const revokeBinding = (orgId: string, bindingId: string) =>
  apiDelete<{ id: string; revoked_at: string; already_revoked: boolean }>(
    `/orgs/${orgId}/bindings/${bindingId}`, via())

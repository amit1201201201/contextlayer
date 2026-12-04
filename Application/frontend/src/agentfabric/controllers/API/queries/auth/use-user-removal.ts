// Deleting a user (docs/agent-product-deletion-plan.md, U1). The admin picks the products and whether the person's work
// goes to a new owner or is deleted with them. Each product hands over / deletes its own work:
//   Agent Fabric  GET/POST /api/users/{id}/removal
//   Helix         GET/POST /helix/api/v1/admin/people/{principal_id}/removal   (same session cookie)
// The control plane signs the person out once they hold no role in any product.
import type { UseQueryResult } from "@tanstack/react-query";
import { api } from "../../api";
import { getURL } from "../../helpers/constants";
import { UseRequestProcessor } from "../../services/request-processor";

export interface RemovalCandidate {
  id: string;
  name: string;
  role: string;
}

export interface RemovalItem {
  kind: string;
  id: string;
  name: string;
  on_delete: "delete" | "keep";
  uat?: boolean;
  prod?: boolean;
  triggers?: number;
  coded_apps?: string[]; // a project's coded apps: it can't be deleted while it holds any
}

export interface RemovalGroup {
  key: string; // a department / workspace id, or "org"
  name: string;
  items: RemovalItem[];
  counts?: Record<string, number>; // Helix: concepts and views are counted, not listed
  candidates: RemovalCandidate[];
  default_owner: string | null;
}

export interface AgentFabricRemovalPreview {
  user: { id: string; name: string; email: string | null; username: string; role: string; principal_id: string | null };
  in_products: { agentcore: boolean; helix: boolean };
  groups: RemovalGroup[];
  running: { triggers: number; api_keys: number; teams_apps: number; email_triggers: number; tags: number; cost_limits: number };
  waiting_on_them: number;
  has_prod: boolean;
}

export interface HelixRemovalPreview {
  person: { principal_id: string; name: string; email: string };
  in_products: { agentcore: boolean; helix: boolean };
  groups: RemovalGroup[];
  waiting_on_them: number;
  claimed: number;
  has_prod: boolean;
}

export interface RemovalBody {
  mode: "handover" | "delete";
  owners: Record<string, string>;
  confirm?: string;
}

const HELIX = "/helix/api/v1/admin/people";

/** The message a Helix refusal carries, whichever envelope it came in. */
function helixMessage(body: any, status: number): string {
  return (
    body?.error?.message ||
    body?.detail?.error?.message ||
    (typeof body?.detail === "string" ? body.detail : null) ||
    body?.message ||
    // No body at all is the dev proxy (or a gateway) answering for a Helix that is not running.
    (status >= 500 ? "Context Helix isn't reachable right now. Check that it's running, then try again." : null) ||
    `Helix answered ${status}.`
  );
}

async function helix<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${HELIX}/${path}`, {
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  const body = await res.json().catch(() => null);
  if (!res.ok) throw new Error(helixMessage(body, res.status));
  return body as T;
}

export const useGetUserRemoval = (userId: string | undefined, enabled: boolean) => {
  const { query } = UseRequestProcessor();
  const result: UseQueryResult<AgentFabricRemovalPreview> = query(
    ["useGetUserRemoval", userId],
    async () => (await api.get<AgentFabricRemovalPreview>(`${getURL("USERS")}/${userId}/removal`)).data,
    { enabled: enabled && !!userId, refetchOnWindowFocus: false, retry: false },
  );
  return result;
};

export const useGetHelixRemoval = (principalId: string | null | undefined, enabled: boolean) => {
  const { query } = UseRequestProcessor();
  const result: UseQueryResult<HelixRemovalPreview> = query(
    ["useGetHelixRemoval", principalId],
    () => helix<HelixRemovalPreview>(`${principalId}/removal`),
    { enabled: enabled && !!principalId, refetchOnWindowFocus: false, retry: false },
  );
  return result;
};

export const removeFromAgentFabric = async (userId: string, body: RemovalBody) =>
  (await api.post(`${getURL("USERS")}/${userId}/removal`, body)).data;

export const removeFromHelix = (principalId: string, body: RemovalBody) =>
  helix<any>(`${principalId}/removal`, { method: "POST", body: JSON.stringify(body) });

// Deactivating keeps the person's roles and switches them off everywhere, after their work is handed over or deleted
// (the same preview as removal). Activating switches a deactivated or removed person back on; a removed one gets back
// the roles the removal took. Their work stays with its new owner.
export interface SwitchedOffUser {
  user_id: string;
  principal_id: string;
  name: string;
  email: string;
  role: string;
  org: string | null;
  state: "deactivated" | "removed";
  since: string | null;
  departments: string[];
}

export interface Activation {
  activated: boolean;
  principal_id?: string | null;
  given_back: { app: string; role: string; scope: string }[];
  not_given_back: { app: string; role: string; scope: string; reason: string }[];
}

export const useGetSwitchedOff = (enabled: boolean) => {
  const { query } = UseRequestProcessor();
  const result: UseQueryResult<SwitchedOffUser[]> = query(
    ["useGetSwitchedOff"],
    async () => (await api.get<SwitchedOffUser[]>(`${getURL("USERS")}/switched-off`)).data,
    { enabled, refetchOnWindowFocus: false, retry: false },
  );
  return result;
};

export const deactivateInAgentFabric = async (userId: string, body: RemovalBody) =>
  (await api.post(`${getURL("USERS")}/${userId}/deactivation`, body)).data;

export const deactivateInHelix = (principalId: string, body: RemovalBody) =>
  helix<any>(`${principalId}/deactivation`, { method: "POST", body: JSON.stringify(body) });

export const activateInAgentFabric = async (userId: string) =>
  (await api.post<Activation>(`${getURL("USERS")}/${userId}/activation`)).data;

export const activateInHelix = (principalId: string) =>
  helix<Activation>(`${principalId}/activation`, { method: "POST" });

/** Agent Fabric first (it switches the account on), then Helix (its roles). A Helix refusal is reported, not fatal. */
export async function activateEverywhere(userId: string, principalId?: string | null) {
  const af = await activateInAgentFabric(userId);
  let helixError: string | null = null;
  let hx: Activation | null = null;
  const principal = principalId ?? af.principal_id;   // the Users table knows only the Agent Fabric id
  if (principal) {
    try {
      hx = await activateInHelix(principal);
    } catch (e: any) {
      helixError = e?.message ?? "Context Helix could not be reached.";
    }
  }
  return { givenBack: [...af.given_back, ...(hx?.given_back ?? [])], helixError };
}

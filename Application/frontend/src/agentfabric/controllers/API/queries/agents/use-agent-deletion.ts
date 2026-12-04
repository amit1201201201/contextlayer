// Deleting an agent or some of its deployed versions (docs/agent-product-deletion-plan.md, D1).
// GET  /agents/{id}/deletion -> what the delete dialog shows (rights, versions, approver, waiting request)
// POST /agents/{id}/deletion -> delete the chosen versions, or the whole agent (an owner's PROD part waits for approval)
import type { UseMutationResult, UseQueryResult } from "@tanstack/react-query";
import { api } from "../../api";
import { getURL } from "../../helpers/constants";
import { UseRequestProcessor } from "../../services/request-processor";

export type DeletionEnv = "uat" | "prod";

export interface DeletionVersion {
  deployment_id: string;
  environment: DeletionEnv;
  version: number;
  status: string;
  serving: boolean; // published and running
  default: boolean; // what callers naming no version get
  enabled: boolean;
  moved_to_prod: boolean;
  promoted_from_uat_id: string | null;
  deployed_at: string | null;
  api_keys: number;
  triggers: number;
  shared_with: number;
  in_registry: boolean;
}

export interface AgentDeletionPreview {
  agent: { id: string; name: string; owner_id: string | null; owner_name: string | null };
  rights: {
    can_delete: boolean;
    prod_direct: boolean;
    acting_as: "owner" | "department_admin" | "super_admin" | null;
    reason: string | null;
  };
  versions: DeletionVersion[];
  teams_app: boolean;
  approver: { id: string; name: string } | null;
  pending_request: {
    id: string;
    versions: { deployment_id: string; version: number }[];
    delete_agent: boolean;
    created_at: string;
  } | null;
}

export interface AgentDeletionRequestBody {
  deployment_ids: string[];
  delete_agent: boolean;
  confirm_name?: string;
  reason?: string;
}

export interface AgentDeletionResult {
  removed: { environment: DeletionEnv; version: number }[];
  agent_deleted: boolean;
  after: Partial<Record<DeletionEnv, number | null>>;
  requested: {
    id: string;
    versions: { environment: "prod"; version: number }[];
    delete_agent: boolean;
    approver_id: string;
  } | null;
}

/** What takes over in each environment whose default version is removed (the backend's `after`): the newest
 * version still running there, or null for nothing. Nothing is ever re-activated. */
export function whatTakesOver(
  versions: DeletionVersion[],
  removed: Set<string>,
): Partial<Record<DeletionEnv, number | null>> {
  const out: Partial<Record<DeletionEnv, number | null>> = {};
  (["uat", "prod"] as DeletionEnv[]).forEach((env) => {
    const rows = versions.filter((v) => v.environment === env);
    const current = rows.find((v) => v.default);
    if (!current || !removed.has(current.deployment_id)) return;
    const left = rows.filter((v) => v.serving && !removed.has(v.deployment_id));
    out[env] = left.length ? Math.max(...left.map((v) => v.version)) : null;
  });
  return out;
}

export const useGetAgentDeletion = (agentId: string, enabled: boolean) => {
  const { query } = UseRequestProcessor();
  const result: UseQueryResult<AgentDeletionPreview> = query(
    ["useGetAgentDeletion", agentId],
    async () => (await api.get<AgentDeletionPreview>(`${getURL("AGENTS")}/${agentId}/deletion`)).data,
    { enabled: enabled && !!agentId, refetchOnWindowFocus: false, retry: false },
  );
  return result;
};

export const usePostAgentDeletion = (agentId: string) => {
  const { mutate, queryClient } = UseRequestProcessor();
  const mutation: UseMutationResult<AgentDeletionResult, any, AgentDeletionRequestBody> = mutate(
    ["usePostAgentDeletion", agentId],
    async (body: AgentDeletionRequestBody) =>
      (await api.post<AgentDeletionResult>(`${getURL("AGENTS")}/${agentId}/deletion`, body)).data,
    {
      retry: false, // a refusal (403/409) is an answer, not a blip to retry
      onSettled: () => {
        queryClient.invalidateQueries({ queryKey: ["useGetAgentDeletion", agentId] });
        queryClient.refetchQueries({ queryKey: ["useGetFolder"] });
        queryClient.invalidateQueries({ queryKey: ["useGetPublishStatus"] });
      },
    },
  );
  return mutation;
};

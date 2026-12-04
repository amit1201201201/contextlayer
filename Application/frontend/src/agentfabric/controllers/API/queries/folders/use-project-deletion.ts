// Deleting a project with every agent in it (docs/agent-product-deletion-plan.md, D3). All or nothing.
// GET  /projects/{id}/deletion -> what the delete dialog shows (rights, agents and their versions, what blocks it)
// POST /projects/{id}/deletion -> delete it now, or (an owner with agents in PROD) send it for approval
import type { UseMutationResult, UseQueryResult } from "@tanstack/react-query";
import { api } from "../../api";
import { getURL } from "../../helpers/constants";
import { UseRequestProcessor } from "../../services/request-processor";
import type { DeletionVersion } from "../agents/use-agent-deletion";

export interface ProjectDeletionAgent {
  id: string;
  name: string;
  owner_name: string | null;
  versions: DeletionVersion[];
  may_delete: boolean;
  prod_direct: boolean;
  reason: string | null;
}

export interface ProjectDeletionPreview {
  project: { id: string; name: string };
  rights: {
    can_delete: boolean;
    prod_direct: boolean;
    acting_as: "owner" | "department_admin" | "super_admin" | null;
    reason: string | null;
  };
  protected: boolean; // the Starter Project
  agents: ProjectDeletionAgent[];
  blocked: string[]; // agents this person may not delete: they keep the project
  prod: { id: string; name: string; versions: { deployment_id: string; version: number }[] }[];
  needs_approval: boolean; // an owner with agents in PROD: the whole deletion waits for approval
  approver: { id: string; name: string } | null;
  pending_request: { id: string; created_at: string } | null;
}

export interface ProjectDeletionResult {
  project_deleted: boolean;
  agents_deleted: number;
  removed: { agent: string; environment: "uat" | "prod"; version: number }[];
  requested: { id: string; approver_id: string } | null;
}

export const useGetProjectDeletion = (projectId: string, enabled: boolean) => {
  const { query } = UseRequestProcessor();
  const result: UseQueryResult<ProjectDeletionPreview> = query(
    ["useGetProjectDeletion", projectId],
    async () => (await api.get<ProjectDeletionPreview>(`${getURL("PROJECTS")}/${projectId}/deletion`)).data,
    { enabled: enabled && !!projectId, refetchOnWindowFocus: false, retry: false },
  );
  return result;
};

export const usePostProjectDeletion = (projectId: string) => {
  const { mutate, queryClient } = UseRequestProcessor();
  const mutation: UseMutationResult<ProjectDeletionResult, any, { confirm_name?: string; reason?: string }> = mutate(
    ["usePostProjectDeletion", projectId],
    async (body: { confirm_name?: string; reason?: string }) =>
      (await api.post<ProjectDeletionResult>(`${getURL("PROJECTS")}/${projectId}/deletion`, body)).data,
    {
      retry: false, // a refusal (403/409) is an answer, not a blip to retry
      onSettled: () => {
        queryClient.invalidateQueries({ queryKey: ["useGetProjectDeletion", projectId] });
        queryClient.refetchQueries({ queryKey: ["useGetFolders"] });
      },
    },
  );
  return mutation;
};

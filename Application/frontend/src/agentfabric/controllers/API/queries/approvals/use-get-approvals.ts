import type { useQueryFunctionType } from "@/types/api";
import { api } from "../../api";
import { getURL } from "../../helpers/constants";
import { UseRequestProcessor } from "../../services/request-processor";

export interface ApprovalAgent {
  id: string;
  entityType?: "agent" | "model" | "mcp" | "package" | "coded_app" | "agent_deletion";
  title: string;
  status: "pending" | "approved" | "rejected" | "deployed" | "cancelled";
  description: string;
  submittedBy: {
    name: string;
    avatar?: string;
    email?: string | null;
  };
  approver?: {
    id?: string | null;
    name: string;
    email?: string | null;
    role?: string | null;
  } | null;
  project?: string;
  visibility?: string | null;
  submitted: string;
  version: string;
  environment?: string | null;
  recentChanges: string;
  /** Where to review it (coded apps: the app page in its project). */
  link?: string | null;
}

/**
 * Hook to fetch all agents pending approval
 * Uses React Query for caching and automatic refetching
 */
export const useGetApprovals: useQueryFunctionType<undefined, ApprovalAgent[]> = (
  options?,
) => {
  const { query } = UseRequestProcessor();

  const getApprovalsFn = async (): Promise<ApprovalAgent[]> => {
    const res = await api.get(`${getURL("APPROVALS")}`);
    return res.data;
  };

  return query(["useGetApprovals"], getApprovalsFn, options);
};

import { useMutation, useQuery } from "@tanstack/react-query";
import { api } from "../../api";
import { getURL } from "../../helpers/constants";

export interface CopilotMessage {
  role: "user" | "assistant";
  content: string;
}

export interface CopilotFlowNode {
  id: string;
  name?: string;
  type?: string;
}

export interface CopilotFlowContext {
  agent_name?: string;
  description?: string;
  nodes?: CopilotFlowNode[];
  edges?: string[];
}

export interface CopilotChatParams {
  messages: CopilotMessage[];
  model_id: string;
  flow: CopilotFlowContext;
  signal?: AbortSignal;
}

export interface CopilotChatResult {
  reply: string;
  model_id: string;
  model_display_name?: string;
}

/**
 * One LLM the current user is allowed to run the copilot on.
 *
 * Deliberately NOT the model-catalogue list: `/copilot/models` is scoped to
 * active Agent Fabric LLMs this user can see, without requiring the catalogue
 * permissions that gate `/models/registry`. Someone who can open the builder
 * can run the copilot even if they cannot administer models.
 */
export interface CopilotModel {
  id: string;
  display_name: string;
  provider?: string;
  model_name?: string;
  description?: string | null;
}

export const useCopilotModels = (enabled = true) =>
  useQuery<CopilotModel[]>({
    queryKey: ["copilot-models"],
    queryFn: async () => {
      const res = await api.get(`${getURL("COPILOT")}/models`);
      return res.data ?? [];
    },
    enabled,
    staleTime: 5 * 60 * 1000,
    retry: 1,
  });

export const useCopilotChat = () =>
  useMutation<CopilotChatResult, Error, CopilotChatParams>({
    mutationFn: async ({ signal, ...params }) => {
      const res = await api.post(`${getURL("COPILOT")}/chat`, params, {
        signal,
      });
      return res.data;
    },
    // A cancelled send is the user closing the panel or asking something else,
    // not a failure worth retrying against a paid model.
    retry: false,
  });

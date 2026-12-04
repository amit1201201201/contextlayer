import { useMutation } from "@tanstack/react-query";
import { api } from "../../api";
import { getURL } from "../../helpers/constants";

/** One component the builder is willing to place, as sent to the model. */
export interface ComposerComponent {
  type: string;
  display_name?: string;
  description?: string;
  category?: string;
  outputs?: string[];
  inputs?: string[];
}

export interface ComposerSpecNode {
  ref: string;
  type: string;
  config?: Record<string, unknown>;
}

export interface ComposerSpecEdge {
  from_ref: string;
  from_output: string;
  to_ref: string;
  to_input: string;
}

export interface GenerateFlowResult {
  agent_name: string;
  description: string;
  nodes: ComposerSpecNode[];
  edges: ComposerSpecEdge[];
  reasoning: string;
  /** What the server's validator refused, in words worth showing the user. */
  warnings: string[];
}

/**
 * One earlier turn of the session, as the model will read it back.
 *
 * An assistant turn carries a compact rendering of the plan it produced rather
 * than prose — that is what lets "now add a guardrail" amend the existing graph
 * instead of designing a new one from the words alone.
 */
export interface ComposerTurn {
  role: "user" | "assistant";
  content: string;
}

export interface GenerateFlowParams {
  prompt: string;
  model_id: string;
  components: ComposerComponent[];
  /** Prior turns. The server bounds how many actually reach the model. */
  history?: ComposerTurn[];
  signal?: AbortSignal;
}

export const useGenerateFlow = () =>
  useMutation<GenerateFlowResult, Error, GenerateFlowParams>({
    mutationFn: async ({ signal, ...params }) => {
      const res = await api.post(`${getURL("COMPOSER")}/generate`, params, {
        signal,
      });
      return res.data;
    },
    // A cancelled generation is the user changing their mind, not a fault to
    // retry against a paid model.
    retry: false,
  });

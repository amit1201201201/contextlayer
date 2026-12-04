import { useDeleteDeleteAgents } from "@/controllers/API/queries/agents/use-delete-delete-agents";
import useAgentsManagerStore from "@/stores/agentsManagerStore";
import { useTypesStore } from "@/stores/typesStore";
import {
  extractFieldsFromComponenents,
  processAgents,
} from "@/utils/reactFlowUtils";

export interface DeleteAgentsResult {
  deleted: string[];
  refused: { id: string; name: string | null; kind: string; reason: string }[];
}

/** Take deleted agents out of the local store (the list and the saved components). */
export function dropAgentsFromStore(ids: string[]) {
  const agents = useAgentsManagerStore.getState().agents;
  const { data, agents: myAgents } = processAgents(
    (agents ?? []).filter((agent) => !ids.includes(agent.id)),
  );
  useAgentsManagerStore.getState().setAgents(myAgents);
  useTypesStore.setState((state) => ({
    data: { ...state.data, ["saved_components"]: data },
    ComponentFields: extractFieldsFromComponenents({
      ...state.data,
      ["saved_components"]: data,
    }),
  }));
}

const useDeleteAgent = () => {
  const { mutate, isPending } = useDeleteDeleteAgents();

  // Resolves with what the backend actually did: only `deleted` ids leave the store; `refused` says why the others
  // stayed (someone else's agent, or deployed versions -- those go through the agent's Delete dialog).
  const deleteAgent = async ({
    id,
  }: {
    id: string | string[];
  }): Promise<DeleteAgentsResult> => {
    const ids = Array.isArray(id) ? id : [id];
    return new Promise<DeleteAgentsResult>((resolve, reject) => {
      mutate(
        { agent_ids: ids },
        {
          onSuccess: (result: any) => {
            const outcome: DeleteAgentsResult = {
              deleted: result?.deleted ?? ids,
              refused: result?.refused ?? [],
            };
            dropAgentsFromStore(outcome.deleted);
            resolve(outcome);
          },
          onError: (e) => reject(e),
        },
      );
    });
  };

  return { deleteAgent, isDeleting: isPending };
};

export default useDeleteAgent;

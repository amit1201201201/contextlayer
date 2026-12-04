import useAuthStore from "@/stores/authStore";
import useAgentStore from "@/stores/agentStore";
import useAgentsManagerStore from "@/stores/agentsManagerStore";
import { useFolderStore } from "@/stores/foldersStore";
import { useUtilityStore } from "@/stores/utilityStore";
import type { useMutationFunctionType } from "@/types/api";
import { getURL } from "../../helpers/constants";
import { UseRequestProcessor } from "../../services/request-processor";

/**
 * Signing out is a LOCAL decision, taken immediately.
 *
 * WHY IT USED TO TAKE SECONDS. The mutation awaited `POST /platform/v1/auth/
 * logout` and only cleared the client once the answer came back, so the person
 * sat on an application they had already left while a round trip completed. The
 * cleanup then made it worse: `queryClient.clear()` followed by three
 * `invalidateQueries` calls. Invalidating re-runs every MOUNTED query, and the
 * signed-out page is still mounted at that moment -- so the app fired a burst
 * of requests whose credentials it had just discarded, collected 401s, and the
 * response interceptor treats a 401 as a reason to log out again.
 *
 * SO: CLEAR FIRST, TELL THE SERVER SECOND. `onMutate` runs before the request,
 * which means the stores empty and the route guard redirects on the same tick
 * as the click. Nothing waits for the network.
 *
 * `keepalive` IS WHAT MAKES THAT SAFE. Clearing the client state redirects to
 * the sign-in page, and that is a real navigation -- a normal in-flight request
 * would be cancelled with it, leaving the refresh token live on the server while
 * the browser believed it had signed out. `fetch(..., { keepalive: true })`
 * tells the browser to finish the request after the document goes away, so the
 * server still revokes the session. Not axios: interceptors are the thing that
 * turns the 401s above into another logout, and axios cannot set keepalive.
 *
 * `credentials: "include"` because the session lives in HttpOnly cookies that
 * no script here can read or attach by hand.
 */
export const useLogout: useMutationFunctionType<undefined, void> = (
  options?,
) => {
  const { mutate, queryClient } = UseRequestProcessor();
  const logout = useAuthStore((state) => state.logout);

  const clearClientAuthState = () => {
    logout();
    // `clear()` drops every cache entry outright. The invalidateQueries calls
    // that used to follow it were not just redundant -- they were the refetch
    // storm described above.
    queryClient.clear();

    useAgentStore.getState().resetAgentState();
    useAgentsManagerStore.getState().resetStore();
    useFolderStore.getState().resetStore();
    useUtilityStore.getState().setHealthCheckTimeout(null);
  };

  async function logoutUser(): Promise<any> {
    await fetch(getURL("LOGOUT"), {
      method: "POST",
      credentials: "include",
      keepalive: true,
    });
  }

  const mutation = mutate(["useLogout"], logoutUser, {
    // Before the request, not after it.
    onMutate: () => {
      clearClientAuthState();
    },
    onError: (error) => {
      // The client is already signed out; the server call failing changes
      // nothing the person can see. Recorded, not surfaced.
      console.error(error);
    },
    ...options,
  });

  return mutation;
};

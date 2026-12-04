import { AGENTCORE_ACCESS_TOKEN } from "@/constants/constants";
import useAuthStore from "@/stores/authStore";
import type { useMutationFunctionType } from "@/types/api";
import { api } from "../../api";
import { getURL } from "../../helpers/constants";
import { UseRequestProcessor } from "../../services/request-processor";

interface IRefreshAccessToken {
  // NEITHER TOKEN IS IN THIS RESPONSE ANY MORE -- F14. `POST /refresh` rotates
  // the HttpOnly cookies with Set-Cookie headers; the body carries only how
  // long the new session lasts. Declaring fields the server does not send made
  // it look as though the SPA held the credential when it never could.
  token_type: string;
  expires_in: number;
}

export const useRefreshAccessToken: useMutationFunctionType<
  undefined,
  undefined | void,
  IRefreshAccessToken
> = (options?) => {
  const { mutate } = UseRequestProcessor();

  async function refreshAccess(): Promise<IRefreshAccessToken> {
    const res = await api.post<IRefreshAccessToken>(`${getURL("REFRESH")}`);
    // Cookies are owned by backend Set-Cookie headers, and the rotated access
    // cookie arrives on this very response. There is nothing for the SPA to
    // store: it could not read that cookie to begin with, and the body no
    // longer carries a copy.
    return res.data;
  }

const mutation = mutate(["useRefreshAccessToken"], refreshAccess, {
  ...options,
  retry: 2, // normal retry for transient network errors
});
  return mutation;
};

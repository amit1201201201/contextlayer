import { createContext, useCallback, useEffect, useState } from "react";
import type { AxiosError } from "axios";
import { Cookies } from "react-cookie";
import {
  AGENTCORE_ACCESS_TOKEN,
  AGENTCORE_API_TOKEN,
} from "@/constants/constants";
import { useGetUserData } from "@/controllers/API/queries/auth";
import { useLogout } from "@/controllers/API/queries/auth/use-post-logout";
import { useGetGlobalVariablesMutation } from "@/controllers/API/queries/variables/use-get-mutation-global-variables";
import useAuthStore from "@/stores/authStore";
import { getAuthCookie, setAuthCookie } from "@/utils/utils";
import { useStoreStore } from "../stores/storeStore";
import type { Users } from "../types/api";
import type { AuthContextType } from "../types/contexts/auth";

const initialValue: AuthContextType = {
  accessToken: null,
  role: null,            // Match the new type
  permissions: [],
  login: () => {},
  userData: null,
  setUserData: () => {},
  authenticationErrorCount: 0,
  setApiKey: () => {},
  apiKey: null,
  storeApiKey: () => {},
  getUser: () => {},
};

export const AuthContext = createContext<AuthContextType>(initialValue);

export function AuthProvider({ children }): React.ReactElement {
  const cookies = new Cookies();
  const [accessToken, setAccessToken] = useState<string | null>(
    getAuthCookie(cookies, AGENTCORE_ACCESS_TOKEN) ?? null,
  );
  // --- ADD THESE STATES FOR RBAC ---
  const [role, setRole] = useState<string | null>(null);
  const [permissions, setPermissions] = useState<string[]>([]);
  // ---------------------------------
  const [userData, setUserData] = useState<Users | null>(null);
  const [apiKey, setApiKey] = useState<string | null>(
    getAuthCookie(cookies, AGENTCORE_API_TOKEN),
  );

  const checkHasStore = useStoreStore((state) => state.checkHasStore);
  const fetchApiData = useStoreStore((state) => state.fetchApiData);
  const isAuthenticated = useAuthStore((state) => state.isAuthenticated);
  const storeAccessToken = useAuthStore((state) => state.accessToken);
  const setIsAuthenticated = useAuthStore((state) => state.setIsAuthenticated);
  const setAuthContext = useAuthStore((state) => state.setAuthContext);
  const clearAuthStore = useAuthStore((state) => state.logout);

  const { mutate: mutateLoggedUser } = useGetUserData();
  const { mutate: mutateLogout, mutateAsync: mutateLogoutAsync } = useLogout();
  const { mutate: mutateGetGlobalVariables } = useGetGlobalVariablesMutation();

  const clearLocalAuthState = useCallback(() => {
    setAccessToken(null);
    setRole(null);
    setPermissions([]);
    setUserData(null);
  }, []);

  useEffect(() => {
    const storedAccessToken = getAuthCookie(cookies, AGENTCORE_ACCESS_TOKEN);
    if (storedAccessToken) {
      setAccessToken(storedAccessToken);
    }
  }, []);

  useEffect(() => {
    const apiKey = getAuthCookie(cookies, AGENTCORE_API_TOKEN);
    if (apiKey) {
      setApiKey(apiKey);
    }
  }, []);

  useEffect(() => {
    if (!isAuthenticated) {
      clearLocalAuthState();
      return;
    }

    setAccessToken(storeAccessToken);
  }, [clearLocalAuthState, isAuthenticated, storeAccessToken]);

  const getUser = useCallback(() => {
    mutateLoggedUser(
      {},
      {
        onSuccess: async (user) => {
          if (!user) {
            clearLocalAuthState();
            return;
          }

          // Auto-logout if user account has expired
          if (user.expires_at) {
            const expiresAt = new Date(user.expires_at);
            if (!isNaN(expiresAt.getTime()) && Date.now() >= expiresAt.getTime()) {
              mutateLogout(undefined);
              return;
            }
          }

          setUserData(user);
          useAuthStore.getState().setUserData(user);
          setAuthContext({
            role: user.role,
            permissions: user.permissions,
          });
          setRole(user.role);
          setPermissions(user.permissions || []);
          // WHOAMI HAS ANSWERED. Guards may now trust `permissions`.
          //
          // `isAuthenticated` is seeded synchronously from the readable marker
          // cookie, but permissions arrive with this response -- so between
          // boot and here, an authenticated administrator has an EMPTY
          // permission list. ProtectedAdminRoute read that as "not an admin"
          // and navigated away, which is irreversible: the route unmounts and
          // the URL is replaced, so nothing re-evaluates when the answer lands.
          // A hard refresh on /admin ejected a legitimate admin to "/" every
          // time, with no error to explain it.
          //
          // The flag existed for this and was never set. Now it is.
          useAuthStore.getState().setAuthHydrated(true);


          checkHasStore();
          fetchApiData();
        },
        onError: async (error) => {
          // Released on failure too: a guard that waits forever for an
          // answer that never comes is a hang, not a safeguard. The
          // branches below decide what a failed whoami means.
          useAuthStore.getState().setAuthHydrated(true);
          const status = (error as AxiosError)?.response?.status;
          const isTransportFailure =
            !(error as AxiosError)?.response &&
            Boolean((error as AxiosError)?.message);

          if (isTransportFailure) {
            // On deployed environments (AKS), idle connections get dropped by
            // the ingress / load-balancer.  If the session has also expired
            // the backend would return 401 — but the request never reaches it
            // because the stale TCP connection fails first.  Retry once after
            // a short delay so the browser opens a fresh connection and we can
            // distinguish "truly offline" from "session expired on AKS".
            try {
              await new Promise((r) => setTimeout(r, 1500));
              const retryRes = await fetch("/api/users/whoami", {
                credentials: "include",
              });
              if (retryRes.ok) {
                // Retry succeeded — network was just briefly down, session is
                // still valid.  Next scheduled getUser() picks up fresh data.
                return;
              }
              if (retryRes.status !== 401 && retryRes.status !== 403) {
                // Server error but not auth — keep auth state.
                return;
              }
              // 401/403 — session has expired, fall through to logout below.
            } catch {
              // Still a transport failure — genuinely offline, keep auth.
              return;
            }
          }

          clearLocalAuthState();
          useAuthStore.getState().setUserData(null);

          if (status === 401 || status === 403 || isTransportFailure) {
            try {
              await mutateLogoutAsync(undefined);
            } catch {
              await clearAuthStore();
            }
            setIsAuthenticated(false);
          }
        },
      },
    );
  }, [
    mutateLoggedUser,
    mutateLogout,
    mutateLogoutAsync,
    setAuthContext,
    checkHasStore,
    fetchApiData,
    clearAuthStore,
    clearLocalAuthState,
    setIsAuthenticated,
  ]);

  useEffect(() => {
    // Always attempt whoami on mount; backend can read httpOnly cookies.
    getUser();
  }, [getUser]);

  useEffect(() => {
    if (!userData?.id) return;

    // Keep permissions fresh without forcing manual browser refresh.
    const interval = setInterval(() => {
      getUser();
    }, 20 * 1000);

    const onFocus = () => getUser();
    const onVisibilityChange = () => {
      if (document.visibilityState === "visible") {
        getUser();
      }
    };

    window.addEventListener("focus", onFocus);
    document.addEventListener("visibilitychange", onVisibilityChange);

    return () => {
      clearInterval(interval);
      window.removeEventListener("focus", onFocus);
      document.removeEventListener("visibilitychange", onVisibilityChange);
    };
  }, [userData?.id, getUser]);

  function login(userRole: string, userPermissions: string[]) {
    // NEITHER COOKIE IS OURS TO WRITE -- F14, both halves.
    //
    // This used to take the access token and write it to `access_token_ag`
    // from JavaScript. The control plane already sets that cookie
    // `httponly=True`, and a browser refuses to let script modify an HttpOnly
    // cookie -- so the write did nothing, exactly like the refresh-token write
    // described below. Had it succeeded it would have been WORSE than nothing:
    // replacing a credential script cannot read with one it can.
    //
    // The token is no longer in the login response either. Requests carry the
    // HttpOnly cookie because the axios client sets `withCredentials`; the
    // `Authorization: Bearer` branch in api.tsx is guarded by
    // `customGetAccessToken()`, which reads that same HttpOnly cookie and has
    // therefore always returned null.
    //
    // THE ORIGINAL NOTE, kept because it is the same lesson:
    //
    // This took a `refreshToken` argument and wrote it to `refresh_token_ag`
    // from JavaScript. The control plane already sets that exact cookie
    // HttpOnly, and a browser refuses to let script modify an HttpOnly cookie,
    // so the write did nothing. Had it succeeded it would have been worse than
    // nothing: replacing a credential script cannot read with one it can, which
    // is the whole reason the cookie is HttpOnly.
    //
    // The value it wrote is gone too -- `refresh_token` is no longer in the
    // login response, because `POST /refresh` reads the cookie and never the
    // body, so nothing ever presented it.

    setAuthContext({
      role: userRole,
      permissions: userPermissions,
    });
    setRole(userRole);
    setPermissions(userPermissions);


    // NOT `setAccessToken(...)`: there is no token to set. The credential is
    // the HttpOnly cookie the control plane just issued, which this app cannot
    // read and does not need to -- `withCredentials` attaches it.
    setIsAuthenticated(true);
    getUser();
    getGlobalVariables();
  }

  function storeApiKey(apikey: string) {
    setApiKey(apikey);
  }

  function getGlobalVariables() {
    mutateGetGlobalVariables({});
  }

  return (
    // !! to convert string to boolean
    <AuthContext.Provider
      value={{
        accessToken,
        role,          
        permissions,
        login,
        setUserData,
        userData,
        authenticationErrorCount: 0,
        setApiKey,
        apiKey,
        storeApiKey,
        getUser,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

import { useEffect } from "react";
import { Cookies } from "react-cookie";
import { AGENTCORE_SESSION_EXP } from "@/constants/constants";
import { useLogout, useRefreshAccessToken } from "@/controllers/API/queries/auth";
import { customGetAccessToken } from "@/customization/utils/custom-get-access-token";
import { goToShell } from "@/customization/utils/shell-url";
import useAuthStore from "@/stores/authStore";

const TOKEN_REFRESH_BUFFER_SECONDS = 15;
const MIN_TOKEN_REFRESH_SECONDS = 5;
const FALLBACK_REFRESH_SECONDS = 60;

/**
 * When the session ends.
 *
 * Read from the readable marker cookie, NOT from the token: the token is
 * HttpOnly, so `customGetAccessToken()` returns null in a browser and every
 * schedule fell back to a blind 60-second retry.
 */
const getSessionExpEpoch = (): number | null => {
  const raw = new Cookies().get(AGENTCORE_SESSION_EXP);
  const exp = raw ? Number(raw) : NaN;
  return Number.isFinite(exp) ? exp : null;
};

const getAccessTokenExpEpoch = (token: string | undefined): number | null => {
  if (!token) return null;

  try {
    const payloadPart = token.split(".")[1];
    if (!payloadPart) return null;

    const normalized = payloadPart.replace(/-/g, "+").replace(/_/g, "/");
    const padded = normalized + "=".repeat((4 - (normalized.length % 4)) % 4);
    const payload = JSON.parse(atob(padded));
    return typeof payload?.exp === "number" ? payload.exp : null;
  } catch {
    return null;
  }
};

export const ProtectedRoute = ({ children }) => {
  const isAuthenticated = useAuthStore((state) => state.isAuthenticated);
  const { mutate: mutateRefresh } = useRefreshAccessToken();
  const { mutate: mutateLogout } = useLogout();

  
  const testMockAutoLogin = sessionStorage.getItem("testMockAutoLogin");

  const shouldRedirect = !isAuthenticated;

  useEffect(() => {
    if (!isAuthenticated) return;

    let timeoutId: ReturnType<typeof setTimeout> | undefined;
    let cancelled = false;

    const clearScheduledRefresh = () => {
      if (timeoutId) {
        clearTimeout(timeoutId);
        timeoutId = undefined;
      }
    };

    const logoutStaleSession = () => {
      if (cancelled) return;
      clearScheduledRefresh();
      mutateLogout(undefined);
    };

    const refreshSession = () => {
      if (cancelled) return;

      mutateRefresh(undefined, {
        onSuccess: () => {
          if (!cancelled) {
            scheduleRefresh();
          }
        },
        onError: () => {
          logoutStaleSession();
        },
      });
    };

    const scheduleRefresh = () => {
      if (cancelled) return;
      clearScheduledRefresh();

      const currentToken = customGetAccessToken();
      const tokenExp =
        getSessionExpEpoch() ?? getAccessTokenExpEpoch(currentToken);
      const now = Math.floor(Date.now() / 1000);
      const secondsUntilExpiry = tokenExp ? tokenExp - now : null;

      const nextRefreshInSeconds =
        secondsUntilExpiry === null
          ? FALLBACK_REFRESH_SECONDS
          : Math.max(
              MIN_TOKEN_REFRESH_SECONDS,
              secondsUntilExpiry - TOKEN_REFRESH_BUFFER_SECONDS,
            );

      timeoutId = setTimeout(() => {
        refreshSession();
      }, nextRefreshInSeconds * 1000);
    };

    const refreshIfNeeded = () => {
      if (cancelled) return;

      const currentToken = customGetAccessToken();
      const tokenExp =
        getSessionExpEpoch() ?? getAccessTokenExpEpoch(currentToken);
      const now = Math.floor(Date.now() / 1000);
      const secondsUntilExpiry = tokenExp ? tokenExp - now : null;

      if (secondsUntilExpiry === null || secondsUntilExpiry <= TOKEN_REFRESH_BUFFER_SECONDS) {
        refreshSession();
        return;
      }

      scheduleRefresh();
    };

    const onFocus = () => {
      refreshIfNeeded();
    };

    const onVisibilityChange = () => {
      if (document.visibilityState === "visible") {
        refreshIfNeeded();
      }
    };

    scheduleRefresh();
    window.addEventListener("focus", onFocus);
    document.addEventListener("visibilitychange", onVisibilityChange);

    return () => {
      cancelled = true;
      clearScheduledRefresh();
      window.removeEventListener("focus", onFocus);
      document.removeEventListener("visibilitychange", onVisibilityChange);
    };
  }, [isAuthenticated, mutateLogout, mutateRefresh]);

  if (shouldRedirect || testMockAutoLogin) {
    // OUT TO THE SHELL, not to /login.
    //
    // AgentCore no longer issues credentials -- login, signup and SSO moved to
    // the control plane, and the shell on :3200 is the only screen that offers
    // them. Navigating to AgentCore's own /login would show a form that cannot
    // sign anybody in, which reads as "the login is broken" rather than "you
    // are in the wrong place".
    //
    // The query string is preserved (shared-chat uses `?session=<id>`) so a
    // deep link survives the round trip.
    const currentPath = window.location.pathname + window.location.search;
    goToShell(currentPath);
    // Render nothing while the browser leaves. Returning `children` here would
    // flash the authenticated UI -- with no session behind it, so every panel
    // would immediately 401 -- for as long as the navigation takes.
    return null;
  } else {
    return children;
  }
};

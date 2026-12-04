import { signInUrlWithReturn } from "../../../shared/return-to";

/**
 * Where the front door is.
 *
 * AgentCore stopped being a place you can sign in. Login, signup and SSO moved
 * to the control plane, so an unauthenticated visitor who opens Agent Fabric
 * directly has to be sent to the console rather than shown a login form that
 * no longer works.
 *
 * THE ORIGIN IS DERIVED, NEVER HARDCODED, and that is not a style choice.
 *
 * The session cookie is host-only, and cookie hosts are matched as STRINGS:
 * `localhost` and `127.0.0.1` are different jars. Send someone who opened
 * `127.0.0.1` to a hardcoded `localhost` and they sign in successfully, get
 * bounced back, and are unauthenticated again -- a redirect loop that looks
 * like a broken login. Staying on `window.location.origin` means whichever
 * address they typed, they keep it.
 */
/**
 * THE SHELL IS NO LONGER A DIFFERENT PORT.
 *
 * This resolved `http://<host>:3200` because the three products used to be
 * three deployables. They are one now: a single Vite app serving `/` as the
 * console, `/agent/` here and `/helix/`. Nothing listens on 3200, so an
 * unauthenticated visitor who opened `/agent/` directly was redirected to a
 * refused connection -- a dead browser tab where a sign-in page should be.
 *
 * Same origin is therefore both correct AND the safest default: no port to
 * drift, and the cookie is already in the right jar. VITE_SHELL_URL still
 * wins, for a deployment that really does split them again.
 */
export function shellUrl(): string {
  const configured = import.meta.env.VITE_SHELL_URL as string | undefined;
  if (configured) return configured.replace(/\/+$/, "");
  if (typeof window === "undefined") return "";
  return window.location.origin;
}

/**
 * The sign-in screen, with where to come back to.
 *
 * `?next=` is carried so a deep link survives the round trip. The shell does
 * not read it yet; sending it costs nothing and means the day it does, old
 * builds of this app already cooperate.
 */
export function shellSignInUrl(returnTo?: string): string {
  const base = shellUrl();
  if (!base) return "";

  // TWO THINGS WERE WRONG WITH THE URL THIS BUILT.
  //
  // It placed `?next=` BEFORE the `#`, and the console is a HashRouter: its
  // query lives INSIDE the hash, so `useSearchParams` never saw the parameter
  // and every deep link was silently discarded. `signInUrlWithReturn` puts it
  // where the router reads it.
  //
  // And it sent an ABSOLUTE url (`origin + path`). The console validates what
  // it is handed and refuses anything that is not a bare same-origin path --
  // because accepting absolute URLs is how a `?next=` becomes an open redirect
  // and a credential-harvesting page wearing your own domain. So send the path
  // and let the console resolve it against its own origin.
  const wanted =
    returnTo && returnTo !== "/" && !returnTo.includes("login") ? returnTo : null;
  return signInUrlWithReturn(`${base}/#/signin`, wanted);
}

/**
 * Leave for the shell. A full page navigation, not a router push: it is a
 * different application on a different port, and `replace` keeps the dead
 * AgentCore URL out of the back-button history.
 */
export function goToShell(returnTo?: string): void {
  const target = shellSignInUrl(returnTo);
  if (target) window.location.replace(target);
}

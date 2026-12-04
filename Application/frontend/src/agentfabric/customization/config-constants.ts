/**
 * AgentFabric is one of three route trees in one frontend service, and this is
 * where it learns which part of the URL space is its own.
 *
 * `/agent` matches `agent/index.html`, so the dev server and the built bundle
 * agree without a rewrite rule. `agent/index.html` also carries
 * `<base href="/agent/">`, which is what makes relative assets resolve on a
 * deep link like `/agent/flows/123` instead of being requested from
 * `/agent/flows/`.
 */
export const BASENAME = "/agent";
/** The ONE frontend port. The shell is `/`, ContextLayer is `/helix/`. */
export const PORT = 3000;
export const PROXY_TARGET =
  process.env.VITE_PROXY_TARGET ||
  process.env.BACKEND_URL ||
  `http://${process.env.HOST_IP || "127.0.0.1"}:${process.env.BACKEND_PORT || "7860"}`;
export const API_ROUTES = ["^/api/", "^/api/", "/health"];
export const BASE_URL_API = "/api/";
export const BASE_URL_API_V2 = "/api/";
export const HEALTH_CHECK_URL = "/health_check";
export const DOCS_LINK = "https://www.pwc.com/";

export default {
  DOCS_LINK,
  BASENAME,
  PORT,
  PROXY_TARGET,
  API_ROUTES,
  BASE_URL_API,
  BASE_URL_API_V2,
  HEALTH_CHECK_URL,
};

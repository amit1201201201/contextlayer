/**
 * The ONE frontend service.
 *
 * WHY ONE VITE APP AND NOT THREE.
 *
 * The architecture reviewed with the Enterprise Architect had three dev
 * servers — shell :3100, AgentCore :3000, Helix :3200 — behind one Front Door.
 * That is three node_modules, three build pipelines, three Dockerfiles, three
 * sets of proxy rules and three chances for the design system to drift. This
 * file collapses them into one package, one port and one build.
 *
 * WHY THREE HTML ENTRIES AND NOT ONE ROUTER.
 *
 * Each product owns a mature router that is load-bearing:
 *
 *   · the shell         `HashRouter`         (landing, sign-in, operator console)
 *   · AgentFabric       `createBrowserRouter` with a BASENAME, ~440 routes,
 *                       lazy chunks and five route guards
 *   · ContextLayer      `HashRouter`, nested cockpit outlets whose tabs read
 *                       `lakeId`/`productId` from the outlet context
 *
 * Two routers cannot both own one page, so merging them means rewriting one
 * of them — a large refactor of working code that buys a soft navigation
 * between two products a person switches between a few times a day. Vite's
 * multi-page mode gives the thing that actually mattered: one folder, one
 * `npm install`, one `npm run dev`, one `npm run build`, one `dist`, one
 * service, one design system. Switching product is a page load, which is
 * exactly what it was when they were three origins.
 *
 *   /            → the shell        (index.html)
 *   /agent/      → AgentFabric      (agent/index.html)
 *   /helix/      → ContextLayer     (helix/index.html)
 *
 * THE PROXY IS WHAT MAKES ONE ORIGIN WORK.
 *
 * Identity lives in the control plane and its cookie is host-only. Everything
 * the browser talks to therefore has to be the SAME origin, or the session
 * cookie is neither sent nor set — over plain http `SameSite=None; Secure`
 * does not work, so cross-origin is not a configuration away, it is broken.
 * Each backend keeps its own port on the private network and this server
 * fronts all of them, which is the same shape `deploy/nginx` serves in a
 * deployment.
 */
import react from "@vitejs/plugin-react-swc";
import * as dotenv from "dotenv";
import { existsSync, readFileSync } from "fs";
import path from "path";
import { fileURLToPath } from "url";
import { defineConfig, loadEnv } from "vite";
import svgr from "vite-plugin-svgr";
import tsconfigPaths from "vite-tsconfig-paths";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "..");

// The release string the account menus print. Read here rather than imported
// into a component, so the shipped bundle carries the version and not the
// dependency list that sits beside it in package.json.
const APP_VERSION: string = JSON.parse(
  readFileSync(path.resolve(__dirname, "package.json"), "utf-8"),
).version;

function expandEnvVars(envMap: Record<string, string>): Record<string, string> {
  const expanded: Record<string, string> = { ...envMap };
  const resolveValue = (value: string, depth = 0): string => {
    if (depth > 10 || !value.includes("${")) return value;
    return value.replace(/\$\{([^}]+)\}/g, (_match, key: string) => {
      const replacement = expanded[key] ?? process.env[key] ?? "";
      return resolveValue(replacement, depth + 1);
    });
  };
  for (const [key, value] of Object.entries(expanded)) {
    expanded[key] = resolveValue(value);
  }
  return expanded;
}

function ensureHttpUrl(candidate: string | undefined, fallback: string): string {
  if (!candidate) return fallback;
  try {
    const parsed = new URL(candidate);
    if (parsed.protocol === "http:" || parsed.protocol === "https:") {
      return parsed.toString().replace(/\/$/, "");
    }
  } catch {
    /* fall through */
  }
  return fallback;
}

/**
 * Read the repo-root `.env` first, then AgentFabric's own — the second wins,
 * because a service's own file is the more specific statement about it. Both
 * are optional: every value below has a default that runs on a laptop.
 *
 * `dotenv.parse(readFileSync(p))`, NOT `dotenv.config({ path: p })`.
 * `.config()` is not read-only -- besides returning the parsed values, it
 * WRITES them into `process.env` as a side effect. Calling it here meant
 * every key AgentFabric's `.env` declares (its own AZURE_REDIRECT_URI among
 * them, a different Entra app's redirect target) got injected into
 * `process.env` on every single config evaluation, before `pick()` below
 * ever ran its own precedence chain -- so `pick()`'s "a real environment
 * variable wins" rule was firing against a variable THIS FUNCTION had just
 * manufactured a line earlier, not anything set by the shell, the OS, or a
 * deployment. No `.env` edit, cache clear, or restart could ever have fixed
 * it, because the file was never the problem -- this call was.
 */
function readEnvFiles(): Record<string, string> {
  const merged: Record<string, string> = {};
  for (const p of [
    path.resolve(REPO_ROOT, ".env"),
    path.resolve(REPO_ROOT, "agentfabric/backend/.env"),
  ]) {
    if (!existsSync(p)) continue;
    const parsed = dotenv.parse(readFileSync(p));
    Object.assign(merged, parsed);
  }
  return expandEnvVars(merged);
}

/**
 * Serve `agent/index.html` for deep links under `/agent/`.
 *
 * AGENT BUILDER IS THE ONLY BROWSER ROUTER HERE. The console and Context
 * Helix use HashRouter, so their routes live after the `#` and the server only
 * ever sees `/` or `/helix/` -- which resolve to real files. Agent Builder
 * uses `createBrowserRouter` with a basename (src/agentfabric/routes.tsx), so
 * `/agent/dashboard-admin` is a genuine HTTP path.
 *
 * Vite serves an index.html per ENTRY, not per prefix. Asked for
 * `/agent/dashboard-admin` on a reload it finds no such file, falls back to
 * the root `index.html` -- and the root entry is the CONSOLE. So the address
 * bar still said /agent/dashboard-admin while the marketing landing page
 * rendered: not a redirect, not a routing bug, just the wrong HTML for the
 * URL. Only reloads and pasted links were affected; navigating within the app
 * never asks the server for anything.
 *
 * `middlewareMode` note: this runs BEFORE Vite's own transform middleware, so
 * anything with an extension, anything under a Vite internal path, and any
 * proxied API route must pass through untouched -- rewriting those would break
 * module loading rather than fix navigation.
 */
function agentHistoryFallback() {
  const rewrite = (req: any, res: any, next: () => void) => {
    const url: string = req.url || "";
    const path = url.split("?")[0];

    // /agent/api/... IS ALWAYS A MISTAKE -- answer 404 and say why.
    //
    // Nothing proxies it: the table below matches `^/api/`, so a call that
    // lands here reached the dev server by accident, and the accident is
    // always the same one. `api.get("api/models/registry/")` has no leading
    // slash, so the browser resolves it against the current route and
    // /agent/model-catalogue turns it into /agent/api/models/registry/.
    //
    // Left alone it does NOT 404: Vite's own SPA fallback answers 200 with
    // index.html, the caller stores a page of markup where a JSON array
    // belonged, and the failure surfaces three lines later as
    // `displayModels.map is not a function` -- pointing at the render, not at
    // the URL. An honest 404 lands in the caller's .catch instead, where every
    // one of these already has a sane fallback.
    if (path.startsWith("/agent/api/")) {
      res.statusCode = 404;
      res.setHeader("Content-Type", "application/json");
      res.end(
        JSON.stringify({
          detail:
            `No route ${path}. API calls need a LEADING SLASH ("/api/...") ` +
            `-- a relative "api/..." resolves against the current /agent/ route.`,
        }),
      );
      return;
    }

    // ASK THE BROWSER whether this is a navigation; do not infer it.
    //
    // The first version of this guard inferred it -- "no file extension, not a
    // Vite internal, therefore a navigation" -- and that is wrong for every
    // REST URL in the app. `api/models/registry/visibility-options` is a
    // relative URL, so from /agent/model-catalogue it resolves to
    // /agent/api/models/registry/visibility-options: no extension, not a Vite
    // path, and duly rewritten to index.html. The fetch then returned 200 with
    // a page of HTML, the caller stored it as its JSON payload, and the next
    // line -- `visibilityOptions.departments.map` -- threw on undefined and
    // took the whole route down with an error boundary.
    //
    // 200-with-the-wrong-body is the dangerous failure here. A 404 would have
    // hit the caller's .catch and left the empty fallback in place.
    //
    // Sec-Fetch-Mode states the answer outright and is sent by every browser
    // that matters: `navigate` for an address-bar hit or a reload, `cors` or
    // `same-origin` for fetch/XHR. Where it is absent, Accept carries it --
    // a navigation asks for text/html, while axios asks for
    // application/json, text/plain, */*.
    const mode = req.headers?.["sec-fetch-mode"];
    const isNavigation = mode
      ? mode === "navigate"
      : String(req.headers?.accept || "").includes("text/html");

    // GET/HEAD only. A POST is never a navigation here, and the three
    // `api.post("api/...")` callers would otherwise be rewritten onto a static
    // page -- a create that answers 200 and writes nothing.
    const isGet = req.method === "GET" || req.method === "HEAD";

    const isAgentDeepLink =
      isNavigation &&
      isGet &&
      path.startsWith("/agent/") &&
      path !== "/agent/" &&
      !path.startsWith("/agent/index.html") &&
      !/\.[a-zA-Z0-9]+$/.test(path) &&       // carries no file extension
      !path.startsWith("/agent/@") &&          // vite internals
      !path.startsWith("/agent/src/") &&
      !path.startsWith("/agent/node_modules/");
    if (isAgentDeepLink) req.url = "/agent/index.html";
    next();
  };
  return {
    name: "agent-history-fallback",
    // Both servers, because `vite preview` reproduces the production layout
    // and would otherwise disagree with `vite dev` about the same URL.
    configureServer(server: any) {
      server.middlewares.use(rewrite);
    },
    configurePreviewServer(server: any) {
      server.middlewares.use(rewrite);
    },
  };
}

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  const fileEnv = readEnvFiles();

  /**
   * A REAL ENVIRONMENT VARIABLE BEATS A `.env` FILE. That order is deliberate
   * and it is the opposite of what this config used to do.
   *
   * A file that overrides an explicitly-exported variable is the single most
   * expensive trap in this repository's history: it is how a migration once
   * landed in the wrong database, and how `FRONTEND_PORT=3010 npm run dev`
   * silently kept serving on 3000. A deployment states its configuration in
   * the environment; the file is the laptop default underneath it.
   */
  const pick = (key: string, fallback = "") =>
    process.env[key] || env[key] || fileEnv[key] || fallback;

  const hostIp = pick("HOST_IP", "127.0.0.1");
  const frontendPort = Number(pick("FRONTEND_PORT", "3000")) || 3000;

  // Every backend keeps the port `deploy/ports.yaml` registers for it. Only
  // this server is reachable from a browser.
  const agentfabricTarget = ensureHttpUrl(
    pick("VITE_PROXY_TARGET") || pick("BACKEND_URL"),
    `http://${hostIp}:${pick("BACKEND_PORT", "7860")}`,
  );
  const controlPlaneTarget = ensureHttpUrl(
    pick("VITE_CONTROL_PLANE_TARGET"),
    `http://${hostIp}:${pick("PLATFORM_PORT", "8007")}`,
  );
  const contextlayerTarget = ensureHttpUrl(
    pick("VITE_HELIX_TARGET"),
    `http://${hostIp}:${pick("HELIX_CORE_PORT", "8100")}`,
  );

  /**
   * Streaming responses must not be buffered by the dev proxy. A build log or
   * an Autopilot narration that arrives in one lump at the end is not a
   * stream — the screen sits empty for the whole run and then blinks.
   */
  const streamAware = (proxy: any) => {
    proxy.on("proxyRes", (proxyRes: any, _req: any, res: any) => {
      const ct = proxyRes.headers["content-type"] || "";
      if (ct.includes("text/event-stream") || ct.includes("application/x-ndjson")) {
        res.setHeader("X-Accel-Buffering", "no");
        res.setHeader("Cache-Control", "no-cache, no-transform");
        if (typeof res.flushHeaders === "function") res.flushHeaders();
      }
    });
  };

  const backend = (target: string) => ({
    target,
    changeOrigin: true,
    // TELL THE BACKEND WHICH HOST THE BROWSER ACTUALLY ASKED FOR.
    //
    // `changeOrigin` rewrites Host to the target, so without this the control
    // plane sees `127.0.0.1:8007` and has no way to know the page was served
    // from `localhost:3000`. Its CSRF guard compares the request's Origin
    // against the host it was asked for, and with the real one erased every
    // signed-in POST looked cross-site -- sign-in included.
    //
    // `xfwd` adds the X-Forwarded-* set, which is what a reverse proxy in front
    // of a deployment sends too. So this also makes dev behave the way
    // production does, rather than papering over the difference with a
    // dev-only allowlist entry.
    xfwd: true,
    secure: false,
    ws: true,
    // TEN MINUTES, STATED RATHER THAN INHERITED.
    //
    // A governed ask does graph retrieval, up to three planner calls, SQL
    // against each source and one synthesis; a hard cross-database question
    // legitimately runs for minutes. With nothing set here the proxy falls
    // back to Node's socket defaults, so raising the client's timeout alone
    // would just move the cut-off somewhere less visible -- the request dies
    // in the middle with no answer and no error the product can explain.
    //
    // `timeout` is the wait on the browser's socket, `proxyTimeout` the wait
    // on the backend's. Both, or the shorter one still decides.
    timeout: 600_000,
    proxyTimeout: 600_000,
    configure: streamAware,
  });

  // ONE PROXY TABLE, USED BY BOTH `vite dev` AND `vite preview`.
  //
  // ORDER MATTERS. `^/helix/api/` is listed before anything that could match
  // `/helix/`, so an API call is proxied while `/helix/` itself stays a static
  // page served from this app. They share a prefix because the Helix router
  // prefix IS `/helix/api/v1` -- matching the backend rather than inventing a
  // second spelling.
  const apiProxy = {
    "^/helix/api/": backend(contextlayerTarget),
    "^/platform/": backend(controlPlaneTarget),
    "^/api/": backend(agentfabricTarget),
    "/health": backend(agentfabricTarget),
    "/health_check": backend(agentfabricTarget),
  };

  return {
    base: "/",
    // Three pages, one build. `agent/index.html` and `helix/index.html` are
    // directories rather than `agent.html`, so the served path is `/agent/`
    // and a deep link keeps working under the same nginx `try_files` rule.
    build: {
      outDir: "build",
      rollupOptions: {
        input: {
          shell: path.resolve(__dirname, "index.html"),
          agentfabric: path.resolve(__dirname, "agent/index.html"),
          contextlayer: path.resolve(__dirname, "helix/index.html"),
        },
        // THERE IS NO `manualChunks` HERE, AND THAT IS A MEASURED DECISION.
        //
        // The obvious companion to the lazy routes in src/agentfabric/routes.tsx
        // is a `manualChunks` rule grouping React, the editors, the charts and
        // the flow canvas into vendor chunks. It was written, built and
        // measured, and it made the page SLOWER to start:
        //
        //   baseline, eager routes, no chunking   13,737 kB   3,732 kB gzip
        //   lazy routes + vendor manualChunks     11,352 kB   2,994 kB gzip
        //   lazy routes, no manualChunks           7,326 kB   1,804 kB gzip
        //
        // Naming a chunk makes it SHARED, and a shared chunk has to be fetched
        // as soon as any page needs any part of it -- so a library that Rollup
        // had tucked inside one lazy page's chunk gets hoisted into the entry's
        // preload graph and is downloaded before the first render again. The
        // lazy imports still look right while doing nothing.
        //
        // Those are payloads before the first pixel: the entry script plus the
        // modulepreload links Vite writes into agent/index.html, not the sum of
        // every emitted chunk -- that total RISES with code splitting and is the
        // wrong number to optimise.
        //
        // If vendor chunking is revisited for cache reuse across releases, the
        // measurement above is the bar it has to clear.
      },
    },
    define: {
      __APP_VERSION__: JSON.stringify(APP_VERSION),
      "process.env.BACKEND_URL": JSON.stringify(pick("BACKEND_URL", agentfabricTarget)),
      "process.env.ACCESS_TOKEN_EXPIRE_SECONDS": JSON.stringify(
        pick("ACCESS_TOKEN_EXPIRE_SECONDS", "60"),
      ),
      "process.env.CI": JSON.stringify(pick("CI", "false")),
      "process.env.AGENTCORE_MCP_COMPOSER_ENABLED": JSON.stringify(
        pick("AGENTCORE_MCP_COMPOSER_ENABLED", "true"),
      ),
      "process.env.MSAL_REDIRECT_URI": JSON.stringify(
        pick("MSAL_REDIRECT_URI", `http://${hostIp}:${frontendPort}/agent/agents`),
      ),
      "process.env.MSAL_POST_LOGOUT_REDIRECT_URI": JSON.stringify(
        pick("MSAL_POST_LOGOUT_REDIRECT_URI", `http://${hostIp}:${frontendPort}`),
      ),
      "process.env.AZURE_CLIENT_ID": JSON.stringify(pick("AZURE_CLIENT_ID")),
      "process.env.AZURE_TENANT_ID": JSON.stringify(pick("AZURE_TENANT_ID")),
      "process.env.AZURE_REDIRECT_URI": JSON.stringify(
        pick("AZURE_REDIRECT_URI", `http://${hostIp}:${frontendPort}/agent/agents`),
      ),
      "process.env.SHAREPOINT_TENANT_ID": JSON.stringify(pick("SHAREPOINT_TENANT_ID")),
      "process.env.SHAREPOINT_CLIENT_ID": JSON.stringify(pick("SHAREPOINT_CLIENT_ID")),
      "process.env.MSAL_AUTHORITY": JSON.stringify(
        pick(
          "MSAL_AUTHORITY",
          fileEnv.AZURE_TENANT_ID
            ? `https://login.microsoftonline.com/${fileEnv.AZURE_TENANT_ID}`
            : "",
        ),
      ),
      "process.env.MSAL_SCOPES": JSON.stringify(pick("MSAL_SCOPES", "openid,profile,email")),
      "process.env.AGENTCORE_PUBLISH_URL": JSON.stringify(
        pick("AGENTCORE_PUBLISH_URL", `http://${hostIp}:${pick("AGENTCORE_PUBLISH_PORT", "5839")}`),
      ),
      "process.env.DEFAULT_CONNECTOR_HOST": JSON.stringify(pick("DEFAULT_CONNECTOR_HOST", hostIp)),
      "process.env.LOCALHOST_HOST": JSON.stringify(hostIp),
      "process.env.HOST_IP": JSON.stringify(hostIp),
      "process.env.BACKEND_PORT": JSON.stringify(pick("BACKEND_PORT", "7860")),
      "process.env.FRONTEND_PORT": JSON.stringify(String(frontendPort)),
    },
    plugins: [react(), svgr(), tsconfigPaths(), agentHistoryFallback()],
    server: {
      port: frontendPort,
      // Fail rather than silently landing on 3001. The port is registered in
      // deploy/ports.yaml and a frontend answering somewhere else is a
      // frontend nobody can find — and every MSAL redirect URI registered in
      // Entra names this one.
      strictPort: true,
      // Bind IPv4 explicitly. Vite resolves `localhost` to ::1 only on some
      // Windows setups, which makes http://localhost:3000 work while
      // http://127.0.0.1:3000 refuses — with half the stack on each loopback.
      host: hostIp,
      proxy: apiProxy,
      // NO explicit Cross-Origin-Opener-Policy header here, deliberately.
      // `same-origin-allow-popups` was tried and did not help -- the popup
      // still lost its `window.opener` reference the moment it navigated to
      // login.microsoftonline.com, because COOP compatibility depends on
      // BOTH sides of a cross-origin navigation agreeing, and Microsoft's
      // own login page's policy is outside anything a header here can fix.
      // Leaving this unset means the true browser default (`unsafe-none`,
      // the most permissive option) applies instead.
    },
    // `vite preview` GETS THE SAME PROXY, because otherwise the production
    // build cannot be exercised at all: the bundle is served, every API call
    // 404s, and sign-in is impossible -- so the only thing anyone can check
    // against a real build is the sign-in page. The dev server and the built
    // app must reach the same backends or "it works in dev" means nothing.
    preview: {
      port: frontendPort,
      strictPort: true,
      host: hostIp,
      proxy: apiProxy,
      // NO explicit Cross-Origin-Opener-Policy header here, deliberately.
      // `same-origin-allow-popups` was tried and did not help -- the popup
      // still lost its `window.opener` reference the moment it navigated to
      // login.microsoftonline.com, because COOP compatibility depends on
      // BOTH sides of a cross-origin navigation agreeing, and Microsoft's
      // own login page's policy is outside anything a header here can fix.
      // Leaving this unset means the true browser default (`unsafe-none`,
      // the most permissive option) applies instead.
    },
  };
});

/**
 * Entra ID / Azure SSO for the platform shell's sign-in page.
 *
 * Deliberately its own file, not a re-export of `src/agentfabric/authConfig.js`.
 * That file's redirect-URI fallback resolves to `/agent/agents` -- correct for
 * Agent Fabric's own login screen, wrong here. Sharing it would mean the
 * shell's MSAL popup redirects to a page it does not own the moment
 * `AZURE_REDIRECT_URI`/`MSAL_REDIRECT_URI` is unset or mistyped.
 *
 * `AZURE_CLIENT_ID` / `AZURE_TENANT_ID` / `AZURE_REDIRECT_URI` are read from
 * the SAME three variables `src/agentfabric/authConfig.js` uses -- one Entra
 * app registration for the whole platform, not one per product -- and are
 * injected into `process.env.*` at build time by `vite.config.ts`.
 * `AZURE_REDIRECT_URI` must equal the redirect URI registered for THIS SPA
 * in the Entra app registration exactly (scheme, host, port, path).
 */
import { LogLevel, PublicClientApplication, type Configuration } from '@azure/msal-browser'

// STATIC `process.env.X` ACCESS, NOT A DYNAMIC LOOKUP.
//
// Vite's `define` (vite.config.ts) replaces the LITERAL expression
// `process.env.AZURE_CLIENT_ID` with a JSON-stringified value at build time --
// it is a textual/AST substitution, not a real `process.env` object at
// runtime. `process.env[key]` where `key` is a variable is a computed member
// access esbuild cannot statically resolve, so it survives untouched into the
// browser bundle and reads from whatever `process` happens to be at runtime
// (undefined, or an empty shim) -- silently `undefined` for all three, every
// time, restart or not. Caught by fetching this module's own transformed
// output straight from the dev server and finding `process.env[key]` still
// sitting there unreplaced.
function readEnv(value: string | undefined): string | undefined {
  if (!value) return undefined
  const trimmed = value.trim()
  if (!trimmed || trimmed.includes('${')) return undefined
  return trimmed
}

const clientId = readEnv(process.env.AZURE_CLIENT_ID)
const tenantId = readEnv(process.env.AZURE_TENANT_ID)
const redirectUri = readEnv(process.env.AZURE_REDIRECT_URI)

/** True only when all three are present. Read before ever calling `loginPopup`. */
export const azureSsoConfigured = Boolean(clientId && tenantId && redirectUri)

if (!azureSsoConfigured) {
  // Not thrown: a deployment without Entra configured must still boot and let
  // people sign in with a password. The button below reads this flag and
  // does not render rather than opening a popup that can only fail.
  console.warn('[MSAL] Azure SSO not configured -- set AZURE_CLIENT_ID, AZURE_TENANT_ID '
    + 'and AZURE_REDIRECT_URI in frontend/.env to enable it.', {
    hasClientId: Boolean(clientId), hasTenantId: Boolean(tenantId), hasRedirectUri: Boolean(redirectUri),
  })
}

const msalConfig: Configuration = {
  auth: {
    clientId: clientId ?? '',
    authority: tenantId ? `https://login.microsoftonline.com/${tenantId}` : undefined,
    redirectUri: redirectUri ?? (typeof window !== 'undefined' ? window.location.origin : undefined),
    navigateToLoginRequestUrl: false,
  },
  cache: {
    // sessionStorage, not localStorage: an MSAL cache that outlives the tab
    // is a second place a signed-out session can still be read back from.
    cacheLocation: 'sessionStorage',
    storeAuthStateInCookie: false,
  },
  system: {
    loggerOptions: {
      loggerCallback: (level, message, containsPii) => {
        if (containsPii) return
        if (level === LogLevel.Error) console.error(message)
        else if (level === LogLevel.Warning) console.warn(message)
      },
    },
  },
}

export const loginRequest = { scopes: ['openid', 'profile', 'email'] }

/**
 * One instance for the whole shell. `MsalProvider` takes an already-created
 * instance rather than config, and `main.tsx` awaits `.initialize()` before
 * the first render -- MSAL v3's browser storage read is itself async.
 */
export const msalInstance = new PublicClientApplication(msalConfig)

/**
 * The session — who is acting, proved to the backend.
 *
 * **Identity is not a frontend constant.** The map of seeded people that used
 * to live in `api.ts` is gone: a bundle that knows a user's id and role can be
 * edited by anyone holding the devtools, so it was never a session — it was a
 * suggestion. What replaces it:
 *
 * * `POST /auth/signin` mints a real bearer token, refreshed before it expires
 *   and cleared on a 401.
 * * `GET /me` is the only source of the acting binding: user, org, role,
 *   scopes and areas all come back from the API.
 * * `GET /auth/config` says which sign-in methods this deployment offers, and
 *   supplies the dev identity chooser's list. The chooser exists only because
 *   the *backend* said `mode: 'dev'`.
 *
 * While BE-15 is in flight the `X-Helix-*` development headers still work, but
 * the values come from build-time configuration (`VITE_HELIX_DEV_*`) and the
 * acting identity is still read from `GET /me`. Nothing about who you are is
 * decided in this file.
 */
import { broadcastSignOut, onSignedOutElsewhere } from '../../shared/session-channel'
import { create } from 'zustand'

import {
  HelixError,
  apiGet,
  apiPost,
  setIdentityProvider,
  setUnauthorizedHandler,
  type HeaderMap,
} from './http'
import type { AuthConfig, DevIdentity, Me, ScopePath, SessionToken, UserSummary } from './types'

export type { AuthConfig, DevIdentity, Me } from './types'

/** The six closed personas. Kept for source compatibility; capabilities decide, not this. */
export type Role =
  | 'super_admin'
  | 'workspace_admin'
  | 'creator'
  | 'reviewer'
  | 'consumer'

// --------------------------------------------------------------------------
//  Build-time configuration (never identity, only *which* dev principal)
// --------------------------------------------------------------------------

function readEnv(key: string): string | undefined {
  const env = import.meta.env as unknown as Record<string, string | undefined>
  const value = env?.[key]
  return typeof value === 'string' && value.length > 0 ? value : undefined
}

function normaliseIdentity(raw: unknown, index: number): DevIdentity | null {
  if (!raw || typeof raw !== 'object') return null
  const record = raw as Record<string, unknown>
  const id = typeof record.id === 'string' ? record.id : `identity-${index}`
  const scopes = record.scope_paths
  return {
    id,
    label: typeof record.label === 'string' ? record.label : null,
    email: typeof record.email === 'string' ? record.email : null,
    user_id: typeof record.user_id === 'string' ? record.user_id : null,
    org_id: typeof record.org_id === 'string' ? record.org_id : null,
    role: typeof record.role === 'string' ? record.role : null,
    title: typeof record.title === 'string' ? record.title : null,
    scope_paths: Array.isArray(scopes) ? scopes.filter((s): s is string => typeof s === 'string') : [],
  }
}

/**
 * Development identities from configuration, used only until `/auth/config`
 * answers. `VITE_HELIX_DEV_IDENTITIES` is a JSON array; the single-principal
 * form is the `VITE_HELIX_DEV_ORG`/`_USER`/`_ROLE`/`_SCOPES` quartet. With
 * neither set there is no dev identity and the app is signed out — which is the
 * correct behaviour, not a bug.
 */
function configuredIdentities(): DevIdentity[] {
  const raw = readEnv('VITE_HELIX_DEV_IDENTITIES')
  if (raw) {
    try {
      const parsed: unknown = JSON.parse(raw)
      if (Array.isArray(parsed)) {
        const list = parsed
          .map((item, i) => normaliseIdentity(item, i))
          .filter((item): item is DevIdentity => item !== null)
        if (list.length) return list
      }
    } catch {
      /* malformed configuration is not an identity */
    }
  }

  const org = readEnv('VITE_HELIX_DEV_ORG')
  if (!org) return []
  return [
    {
      id: 'configured',
      label: readEnv('VITE_HELIX_DEV_LABEL') ?? 'Configured development identity',
      org_id: org,
      user_id: readEnv('VITE_HELIX_DEV_USER') ?? null,
      role: readEnv('VITE_HELIX_DEV_ROLE') ?? null,
      scope_paths: (readEnv('VITE_HELIX_DEV_SCOPES') ?? '')
        .split(',')
        .map((s) => s.trim())
        .filter(Boolean),
    },
  ]
}

// --------------------------------------------------------------------------
//  Persistence
// --------------------------------------------------------------------------

// NAMESPACED, because the console writes to this origin too.
//
// Both apps used `helix.session.v2` — one frontend, one origin, so literally
// the same slot — with disjoint shapes and a whole-object `setItem`. Visiting
// Helix erased the console's `role`, and the console boots on
// `persisted.role && hasSession()`, so an operator with a valid cookie was
// bounced to sign-in. In the other direction the console erased Helix's token.
// It presented as a random sign-out, which is the hardest kind of bug to
// report.
const STORAGE_KEY = 'contextlayer.session.v1'
/** Keys this app has used before. Cleared on boot so none can resurrect. */
const LEGACY_STORAGE_KEYS = ['helix.session', 'helix.session.v2']

interface PersistedSession {
  // NO CREDENTIAL IS STORED HERE, and that is the point of this shape.
  //
  // `token` and `refreshToken` used to live in localStorage and were sent as
  // `Authorization: Bearer`. Any XSS anywhere on this origin — including in the
  // other two apps, which share it — could read both and act as the user until
  // they expired. The control plane's cookie is HttpOnly precisely so that
  // cannot happen, and Helix already accepts it server-side.
  //
  // What remains is preference, not credential: nothing here is worth stealing
  // and nothing here proves anything.
  expiresAt: number | null
  devIdentity: DevIdentity | null
  activeScope: ScopePath | null
}

function storage(): Storage | null {
  try {
    return typeof localStorage !== 'undefined' ? localStorage : null
  } catch {
    return null
  }
}

/**
 * Take the old credential off disk WITHOUT destroying the console's session.
 *
 * A browser that visited the previous build still has a bearer and a refresh
 * token sitting in `helix.session.v2`, and moving where we write would leave
 * them there indefinitely. So they have to be removed — but that key is NOT
 * ours alone to delete.
 *
 * THE CONSOLE STILL USES IT. `src/shell/lib/session.ts` writes its own shape
 * to the same key, and boots on `persisted.role && hasSession()`. The first
 * version of this function called `removeItem` on it, which turned the old
 * collision into something worse: opening Helix deleted the console's `role`,
 * so returning to the console bounced a signed-in operator to sign-in with a
 * valid cookie in the jar. Caught by the console → Helix → console test, which
 * is exactly why that test exists.
 *
 * So: delete the two credential FIELDS and write the rest back untouched.
 * Whatever else lives under that key — the console's or a future app's — is
 * none of this app's business.
 */
function scrubLegacyCredential(store: Storage): void {
  for (const key of LEGACY_STORAGE_KEYS) {
    const raw = store.getItem(key)
    if (!raw) continue
    try {
      const parsed = JSON.parse(raw) as Record<string, unknown>
      if (!parsed || typeof parsed !== 'object') continue
      if (parsed.token === undefined && parsed.refreshToken === undefined) continue
      delete parsed.token
      delete parsed.refreshToken
      store.setItem(key, JSON.stringify(parsed))
    } catch {
      // Unparseable means it is not a session we wrote and not one anybody can
      // read. Removing it is safe; leaving a corrupt blob is not useful.
      store.removeItem(key)
    }
  }
}

function loadPersisted(): PersistedSession {
  const empty: PersistedSession = {
    expiresAt: null,
    devIdentity: null,
    activeScope: null,
  }
  const store = storage()
  if (!store) return empty
  try {
    scrubLegacyCredential(store)
    const raw = store.getItem(STORAGE_KEY)
    if (!raw) return empty
    const parsed = JSON.parse(raw) as Partial<PersistedSession>
    return {
      expiresAt: typeof parsed.expiresAt === 'number' ? parsed.expiresAt : null,
      devIdentity: parsed.devIdentity ? normaliseIdentity(parsed.devIdentity, 0) : null,
      activeScope: typeof parsed.activeScope === 'string' ? parsed.activeScope : null,
    }
  } catch {
    // A corrupt session is not worth failing boot over; it is worth discarding.
    return empty
  }
}

function persist(state: PersistedSession): void {
  const store = storage()
  if (!store) return
  try {
    store.setItem(STORAGE_KEY, JSON.stringify(state))
  } catch {
    /* a full or blocked quota must not break the app */
  }
}

function clearPersisted(): void {
  const store = storage()
  if (!store) return
  try {
    store.removeItem(STORAGE_KEY)
  } catch {
    /* ignore */
  }
}

// --------------------------------------------------------------------------
//  Store
// --------------------------------------------------------------------------

/**
 * `no_access` is signed in, but not entitled to THIS product.
 *
 * It is not 'anonymous' and it is not 'expired', and conflating it with either
 * is what produced the sign-in loop: Helix answered a valid session with 401
 * `identity.no_session` when the person held no binding, the store cleared and
 * redirected to sign-in, they signed in again, and arrived at the same 401.
 * Re-authenticating cannot fix an authorisation gap, so the shell must stop
 * asking them to.
 */
export type SessionStatus =
  | 'booting' | 'anonymous' | 'authenticating' | 'authenticated' | 'expired' | 'no_access'

/**
 * Where a person signs in. NOT a route in this application.
 *
 * Helix stopped issuing tokens when identity moved to the control plane, so
 * `/helix/#/signin` was a form that could not authenticate anybody -- it
 * collected a password and had nowhere to send it. The route is gone; this is
 * the address that replaces every reference to it.
 *
 * A root-relative URL rather than a router path, because the console is a
 * different entry point of the same Vite app: `/` serves the shell, `/helix/`
 * serves this one. Leaving via the document, not the router, is also what
 * guarantees no Helix state survives the trip.
 */
export const CONSOLE_SIGNIN_URL = '/#/signin'

export interface SignInInput {
  method?: 'sso' | 'password' | 'dev_identity'
  email?: string
  password?: string
  idp_assertion?: string
  dev_identity_id?: string
}

export interface SessionState {
  status: SessionStatus
  token: string | null
  refreshToken: string | null
  /** Epoch milliseconds. Null when the backend did not say. */
  expiresAt: number | null
  me: Me | null
  authConfig: AuthConfig | null
  /** Set only in header-identity mode, and only from configuration or `/auth/config`. */
  devIdentity: DevIdentity | null
  activeScope: ScopePath | null
  error: HelixError | null
  /** True when a step-up assertion is required before the session is usable. */
  stepUpRequired: boolean

  bootstrap: () => Promise<void>
  loadAuthConfig: (force?: boolean) => Promise<AuthConfig>
  signIn: (input: SignInInput) => Promise<Me | null>
  signInAs: (identity: DevIdentity | string) => Promise<Me | null>
  refresh: () => Promise<boolean>
  reloadMe: () => Promise<Me | null>
  signOut: () => Promise<void>
  setActiveScope: (scope: ScopePath | null) => void
  clear: (status?: SessionStatus) => void
}

const persisted = loadPersisted()

function expiryFrom(token: SessionToken): number | null {
  if (typeof token.expires_in === 'number') return Date.now() + token.expires_in * 1000
  if (token.expires_at) {
    const parsed = Date.parse(token.expires_at)
    return Number.isNaN(parsed) ? null : parsed
  }
  return null
}

let refreshTimer: ReturnType<typeof setTimeout> | null = null
let inflightRefresh: Promise<boolean> | null = null

function cancelRefreshTimer(): void {
  if (refreshTimer !== null) {
    clearTimeout(refreshTimer)
    refreshTimer = null
  }
}

export const useSession = create<SessionState>((set, get) => ({
  status: 'booting',
  // NOT FROM DISK. Nothing persists a credential any more, so a reload starts
  // with no token and authenticates on the control plane's HttpOnly cookie --
  // which the browser attaches itself and this app has always sent
  // (`credentials: 'include'`). A token only ever exists in memory now, put
  // there by the dev-identity sign-in, and it dies with the tab.
  token: null,
  refreshToken: null,
  expiresAt: persisted.expiresAt,
  me: null,
  authConfig: null,
  devIdentity: persisted.devIdentity,
  activeScope: persisted.activeScope,
  error: null,
  stepUpRequired: false,

  // -- configuration -----------------------------------------------------
  loadAuthConfig: async (force = false) => {
    const existing = get().authConfig
    if (existing && !force) return existing

    try {
      const config = await apiGet<AuthConfig>('/auth/config', undefined, {
        anonymous: true,
        skipAuthRefresh: true,
      })
      const resolved: AuthConfig = {
        ...config,
        identities: config.identities?.length ? config.identities : configuredIdentities(),
      }
      set({ authConfig: resolved })
      return resolved
    } catch (cause) {
      // BE-15 has not landed (404), or the core is down. Fall back to what the
      // build was configured with, and SAY it is degraded — a sign-in screen
      // that silently invents its own options is worse than one that admits it
      // could not ask.
      const identities = configuredIdentities()
      const fallback: AuthConfig = {
        mode: identities.length ? 'dev' : 'prod',
        methods: identities.length ? ['dev_identity', 'dev_headers'] : ['sso'],
        identities,
        header_identity: identities.length > 0,
        step_up_supported: false,
        degraded: true,
      }
      set({ authConfig: fallback, error: HelixError.from(cause) })
      return fallback
    }
  },

  // -- boot --------------------------------------------------------------
  bootstrap: async () => {
    set({ status: 'booting', error: null })
    const config = await get().loadAuthConfig()

    if (get().token) {
      const me = await get().reloadMe()
      if (me) return
      const renewed = await get().refresh()
      if (renewed && (await get().reloadMe())) return
      get().clear('anonymous')
    }

    // THE PLATFORM'S SESSION, before we conclude anybody is anonymous.
    //
    // Somebody who signed in at the shell arrives with a valid platform cookie
    // and NO Helix token of their own. This used to fall straight through to
    // `status: 'anonymous'`, AppShell redirected to `/signin`, and they were
    // asked to sign in a second time — on a product whose own sign-in screen
    // says "your role binding is the same in both".
    //
    // `GET /me` is the right probe because it is the only source of the acting
    // binding anyway: the backend resolves the cookie, asks the control plane
    // which org this person acts in, and answers with user, org, role and
    // scopes. Nothing about who you are is decided here.
    //
    // Costs one request on a cold boot, and only when there is no local token.
    const viaPlatform = await get().reloadMe()
    if (viaPlatform) return

    // Header-identity mode: a configured principal presents `X-Helix-*` and the
    // acting binding still comes back from `GET /me`.
    const identity =
      get().devIdentity ??
      (config.header_identity !== false && config.mode === 'dev'
        ? (config.identities?.[0] ?? null)
        : null)

    if (identity) {
      set({ devIdentity: identity })
      const me = await get().reloadMe()
      if (me) return
    }

    set({ status: 'anonymous', me: null })
  },

  // -- sign in -----------------------------------------------------------
  signIn: async (input) => {
    set({ status: 'authenticating', error: null, stepUpRequired: false })
    try {
      const token = await apiPost<SessionToken>('/auth/signin', input, {
        anonymous: true,
        skipAuthRefresh: true,
      })
      applyToken(set, get, token)
      if (token.step_up_required) {
        set({ status: 'anonymous', stepUpRequired: true })
        return null
      }
      return await get().reloadMe()
    } catch (cause) {
      const error = HelixError.from(cause)
      // The endpoint does not exist yet: a named dev identity can still act
      // through the development headers until BE-15 lands.
      if (error.isNotFound && input.dev_identity_id) {
        const config = await get().loadAuthConfig()
        const identity = (config.identities ?? []).find((i) => i.id === input.dev_identity_id)
        if (identity) return await get().signInAs(identity)
      }
      set({ status: get().token ? 'authenticated' : 'anonymous', error })
      throw error
    }
  },

  /**
   * Act as a listed development identity.
   *
   * This re-issues a **real session token** where the backend offers one. It
   * falls back to header identity only while `/auth/signin` is absent, and the
   * resulting identity is still read from `GET /me` — never assumed from the
   * chooser entry.
   */
  signInAs: async (identity) => {
    const config = await get().loadAuthConfig()
    const resolved =
      typeof identity === 'string'
        ? (config.identities ?? []).find((i) => i.id === identity || i.role === identity)
        : identity

    if (!resolved) {
      throw new HelixError(0, {
        error: {
          code: 'auth.identity_unknown',
          message: 'That identity is not offered by this deployment.',
          reason_code: 'IDENTITY_NOT_OFFERED',
          remediation: 'Sign in through the configured identity provider.',
        },
      })
    }

    set({ status: 'authenticating', error: null })
    try {
      const token = await apiPost<SessionToken>(
        '/auth/signin',
        { method: 'dev_identity', dev_identity_id: resolved.id },
        { anonymous: true, skipAuthRefresh: true },
      )
      applyToken(set, get, token)
      set({ devIdentity: resolved })
    } catch (cause) {
      const error = HelixError.from(cause)
      if (!error.isNotFound && error.status !== 501) {
        set({ status: get().token ? 'authenticated' : 'anonymous', error })
        throw error
      }
      cancelRefreshTimer()
      set({ token: null, refreshToken: null, expiresAt: null, devIdentity: resolved })
      persist({
        expiresAt: null,
        devIdentity: resolved,
        activeScope: get().activeScope,
      })
    }

    const me = await get().reloadMe()
    if (!me) set({ status: 'anonymous' })
    return me
  },

  // -- refresh -----------------------------------------------------------
  refresh: async () => {
    const { refreshToken } = get()
    if (!refreshToken) return false
    if (inflightRefresh) return await inflightRefresh

    inflightRefresh = (async () => {
      try {
        const token = await apiPost<SessionToken>(
          '/auth/refresh',
          { refresh_token: refreshToken },
          { anonymous: true, skipAuthRefresh: true },
        )
        applyToken(set, get, token)
        return true
      } catch {
        get().clear('expired')
        return false
      } finally {
        inflightRefresh = null
      }
    })()

    return await inflightRefresh
  },

  // -- identity ----------------------------------------------------------
  reloadMe: async () => {
    try {
      const me = await apiGet<Me>('/me', undefined, { skipAuthRefresh: true })
      const scope = get().activeScope ?? me.scope_paths?.[0] ?? null
      set({ me, status: 'authenticated', error: null, activeScope: scope })
      persist({
        expiresAt: get().expiresAt,
        devIdentity: get().devIdentity,
        activeScope: scope,
      })
      return me
    } catch (cause) {
      const error = HelixError.from(cause)
      // CHECKED BEFORE `isUnauthenticated`, because the two are easy to
      // confuse and only one of them is fixed by signing in again.
      if (error.code === 'identity.no_product_access') {
        set({ me: null, status: 'no_access', error })
        return null
      }
      if (error.isUnauthenticated) {
        get().clear('expired')
        return null
      }
      // A reachable API that refuses `/me` for any other reason leaves the
      // session unauthenticated rather than half-signed-in.
      set({ me: null, status: 'anonymous', error })
      return null
    }
  },

  signOut: async () => {
    const hadToken = Boolean(get().token)
    if (hadToken) {
      try {
        await apiPost('/auth/signout', undefined, { skipAuthRefresh: true, as: 'none' })
      } catch {
        /* the local session goes regardless of what the server says */
      }
    }

    // SIGNING OUT OF HELIX HAS TO SIGN OUT OF THE PLATFORM.
    //
    // Identity moved to the control plane: the browser holds ONE cookie
    // (`access_token_ag`) and Helix, Agent Fabric and the console all read it.
    // Clearing only Helix's own state left that cookie alive, so "sign out"
    // ended a session the user could restore by opening any other product --
    // or by coming back here, because `bootstrap()` finds the cookie and signs
    // them straight back in. A sign-out that leaves you signed in is not one.
    //
    // Verified against the running stack: POST /platform/v1/auth/logout clears
    // all three cookies and /helix/api/v1/me answers 401 immediately after.
    let serverEndedIt = true
    try {
      const res = await fetch('/platform/v1/auth/logout', {
        method: 'POST',
        credentials: 'include',
      })
      serverEndedIt = res.ok
    } catch {
      serverEndedIt = false
    }

    get().clear('anonymous')

    // A LOGOUT THE SERVER NEVER HEARD IS NOT A LOGOUT.
    //
    // The session cookies are HttpOnly, so only the control plane can expire
    // them. If that call did not land -- offline, or the control plane briefly
    // unreachable -- clearing the local store reported success while
    // `access_token_ag` stayed in the jar: still sent, still valid.
    //
    // It also disarmed the bfcache guard, which decides from the presence of
    // `ag_session_exp`. The marker was still there, so a page restored by Back
    // or Forward was judged signed in and rendered.
    //
    // That marker is the one cookie JavaScript may write, so expire it here.
    // It does not revoke the token -- only the control plane can -- but the
    // client stops believing in a session it can no longer prove.
    if (!serverEndedIt && typeof document !== 'undefined') {
      document.cookie = 'ag_session_exp=; Max-Age=0; path=/; SameSite=Lax'
    }

    // Back to the CONTROL PLANE's sign-in, not Helix's own.
    //
    // Helix no longer authenticates anybody -- its sign-in page is a relic of
    // when it did, and landing there after sign-out offers a form that cannot
    // create the cookie the app actually needs. `assign` rather than a router
    // navigation because the console is a different Vite entry point, and a
    // full document load is what guarantees no Helix state survives.
    // `replace`, not `assign`: the signed-out Helix page must not remain a
    // Forward press away.
    if (typeof window !== 'undefined') window.location.replace(CONSOLE_SIGNIN_URL)
  },

  setActiveScope: (scope) => {
    set({ activeScope: scope })
    persist({
      expiresAt: get().expiresAt,
      devIdentity: get().devIdentity,
      activeScope: scope,
    })
  },

  clear: (status = 'anonymous') => {
    cancelRefreshTimer()
    clearPersisted()
    // F16 · TELL THE OTHER TABS. The cookies are already gone at the server,
    // so the other tabs' sessions ended when this one did -- only their
    // SCREENS still say otherwise, until something makes them call the API.
    // `broadcastSignOut` is a no-op when this clear() was itself caused by
    // another tab's broadcast, which is what stops the two echoing.
    broadcastSignOut()

    set({
      status,
      token: null,
      refreshToken: null,
      expiresAt: null,
      me: null,
      devIdentity: null,
      stepUpRequired: false,
    })
  },
}))

// --------------------------------------------------------------------------
//  Token plumbing
// --------------------------------------------------------------------------

type SetState = (partial: Partial<SessionState>) => void
type GetState = () => SessionState

function applyToken(set: SetState, get: GetState, token: SessionToken): void {
  const expiresAt = expiryFrom(token)
  set({
    token: token.session_token,
    refreshToken: token.refresh_token ?? get().refreshToken ?? null,
    expiresAt,
    status: 'authenticated',
    error: null,
  })
  // THE TOKEN ITSELF IS NOT WRITTEN. `applyToken` still puts it in the store
  // above, so the dev-identity sign-in works for the life of the tab; what
  // stops here is the copy that used to survive on disk.
  persist({
    expiresAt,
    devIdentity: get().devIdentity,
    activeScope: get().activeScope,
  })
  scheduleRefresh(get, expiresAt)
}

/**
 * Renew a minute before expiry. A token that expires mid-compile would drop the
 * narration stream, and reconnecting is not the same as resuming.
 */
function scheduleRefresh(get: GetState, expiresAt: number | null): void {
  cancelRefreshTimer()
  if (!expiresAt) return
  const lead = 60_000
  const delay = Math.max(5_000, expiresAt - Date.now() - lead)
  refreshTimer = setTimeout(() => {
    void get().refresh()
  }, delay)
}

// --------------------------------------------------------------------------
//  Wiring the transport seams — done at module load, one direction only
// --------------------------------------------------------------------------

setIdentityProvider((): HeaderMap => {
  const state = useSession.getState()
  if (state.token) return { Authorization: `Bearer ${state.token}` }

  const identity = state.devIdentity
  if (!identity) return {}
  const headers: HeaderMap = {}
  if (identity.org_id) headers['X-Helix-Org'] = identity.org_id
  if (identity.user_id) headers['X-Helix-User'] = identity.user_id
  if (identity.role) headers['X-Helix-Role'] = identity.role
  if (identity.scope_paths?.length) headers['X-Helix-Scopes'] = identity.scope_paths.join(',')
  return headers
})

/**
 * Renew the CONTROL PLANE's cookie, which is what authenticates us now.
 *
 * Not Helix's `/auth/refresh`: that renews a native session token this app no
 * longer holds. The credential is the platform's HttpOnly cookie, so the
 * refresh has to be the platform's too — and it takes no body, because the
 * refresh token is httponly precisely so a script cannot read it to send one.
 *
 * A plain `fetch`, not `apiPost`, because the Helix client prefixes
 * `/helix/api/v1` and this endpoint is on the control plane.
 */
async function refreshPlatformSession(): Promise<boolean> {
  try {
    const res = await fetch('/platform/v1/auth/refresh', {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
    })
    return res.ok
  } catch {
    return false
  }
}

setUnauthorizedHandler(async () => {
  const state = useSession.getState()

  // A NATIVE TOKEN STILL REFRESHES ITSELF, when one exists. It only ever does
  // in dev, put there in memory by the dev-identity sign-in; nothing persists
  // it any more.
  if (state.token && state.refreshToken) {
    return await state.refresh()
  }

  // HEADER-IDENTITY MODE HAS NOTHING TO RENEW. A dev identity is carried in
  // request headers, not in a platform cookie, so the refresh below would post
  // to `/refresh` with no cookie to read, take a 401, and land on the same
  // `clear('expired')` one round trip later. Same outcome, one less request.
  if (state.devIdentity) {
    state.clear('expired')
    return false
  }

  // THE ORDINARY PATH. A 401 here means the access cookie has expired, not
  // that the person is signed out — the refresh cookie usually has days left.
  // Renewing it and retrying is invisible to them.
  //
  // This used to `clear('expired')` the moment it saw no native token, so an
  // access cookie reaching its ten-minute expiry ejected the user to sign-in
  // while a perfectly good refresh cookie sat in the jar unused.
  if (await refreshPlatformSession()) {
    // Re-read the binding: the retry needs a session the store agrees exists.
    await state.reloadMe()
    return true
  }

  state.clear('expired')
  return false
})

if (persisted.expiresAt) scheduleRefresh(useSession.getState, persisted.expiresAt)

// --------------------------------------------------------------------------
//  Reading the session outside React
// --------------------------------------------------------------------------

/** The acting binding, flattened. Every value comes from `GET /me`. */
export interface SessionSnapshot {
  orgId: string
  userId: string
  role: string
  scopes: string
  scopePaths: string[]
  displayName: string | null
  authenticated: boolean
}

export function getSession(): SessionSnapshot {
  const { me, status } = useSession.getState()
  return {
    orgId: me?.org_id ?? '',
    userId: me?.user_id ?? '',
    role: me?.role ?? '',
    scopes: (me?.scope_paths ?? []).join(','),
    scopePaths: me?.scope_paths ?? [],
    displayName: me?.display_name ?? me?.user?.display_name ?? null,
    authenticated: status === 'authenticated',
  }
}

/** Subscribe to session changes. Returns the unsubscribe. */
export function onSession(fn: (snapshot: SessionSnapshot) => void): () => void {
  return useSession.subscribe(() => fn(getSession()))
}

/**
 * Switch the acting development identity by role.
 *
 * The persona switcher is not a debug affordance — it is the access model made
 * visible. It survives only where `/auth/config` reports a dev deployment, and
 * it re-issues a real session rather than editing local state.
 */
export function setRole(role: Role | string): void {
  void useSession
    .getState()
    .signInAs(role)
    .catch(() => {
      /* the caller renders the store's error; a rejected switch must not crash the shell */
    })
}

/** The acting user, as the backend reports them. Null until `/me` answers. */
export function actingUser(): UserSummary | null {
  const me = useSession.getState().me
  if (!me) return null
  if (me.user) return me.user
  if (!me.user_id) return null
  return { id: me.user_id, display_name: me.display_name ?? null, email: me.email ?? null }
}

// --------------------------------------------------------------------------
//  Hooks
// --------------------------------------------------------------------------

export function useMe(): Me | null {
  return useSession((s) => s.me)
}

export function useAuthConfig(): AuthConfig | null {
  return useSession((s) => s.authConfig)
}

export function useSessionStatus(): SessionStatus {
  return useSession((s) => s.status)
}

export function useIsAuthenticated(): boolean {
  return useSession((s) => s.status === 'authenticated')
}

/** The scope the chrome is showing. A user with one binding renders a string, not a picker. */
export function useActiveScope(): ScopePath | null {
  return useSession((s) => s.activeScope)
}


// F16 · AND LISTEN. Registered at module scope, once, because the store is a
// singleton and the subscription must outlive every component that reads it --
// a tab whose last authenticated component unmounted is exactly the tab that
// needs telling.
onSignedOutElsewhere(() => {
  const state = useSession.getState()
  if (state.status === 'anonymous') return
  // 'expired' is the status the union has for "your session ended without you
  // asking", which is exactly what happened here.
  state.clear('expired')
})

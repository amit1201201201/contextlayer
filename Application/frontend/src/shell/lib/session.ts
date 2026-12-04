/**
 * Who is signed in, and how the transport learns about it.
 *
 * Ported from the Helix shell's `lib/session.ts`. The skeleton is unchanged —
 * the zustand store, the localStorage envelope under `helix.session.v2`, the
 * single-flight refresh, the 60-second refresh lead, and the one-way import
 * graph (`session` -> `http`, never back). What changed is the backend it
 * talks to, and one thing it deliberately no longer stores.
 *
 * WHAT IT TALKS TO NOW
 *
 *   POST /api/login    form-encoded username/password (FastAPI's
 *                      OAuth2PasswordRequestForm), returns access_token,
 *                      refresh_token, role, permissions
 *   POST /api/refresh  reads refresh_token_ag from the cookie, no body
 *   POST /api/logout
 *
 * The Helix endpoints it used to call -- /auth/config, /auth/signin, /me,
 * /me/capabilities -- do not exist here. `GET /me` in particular is not
 * replaced by anything: AgentCore's login response already carries `role` and
 * `permissions`, so a second round trip would only add a way to disagree.
 *
 * WHAT IT NO LONGER STORES, AND WHY THAT MATTERS
 *
 * The access token. `AGENTCORE_ACCESS_HTTPONLY` is False, so AgentCore's
 * `access_token_ag` cookie is readable from JavaScript, and `COOKIE_DOMAIN` is
 * None, so it is a host-only cookie. Cookies are not isolated by port
 * (RFC 6265 §8.5), which is the whole reason this app works: sign in on
 * :3200 and the cookie is already visible to AgentCore's SPA on :3000 —
 * no token in a query string, no postMessage, no bridge.
 *
 * Keeping a second copy in localStorage would buy nothing and create a
 * staleness bug: once the user is on :3000, AgentCore's own interceptor
 * rotates the cookie on 401 and our copy would silently be wrong. One source
 * of truth, read on demand.
 *
 * The identity provider below is the same one AgentCore's SPA uses
 * (`customization/utils/custom-get-access-token.ts`) — the cookie, not a store.
 */

import { broadcastSignOut, onSignedOutElsewhere } from '../../shared/session-channel'
import { create } from 'zustand'

import { hasSession } from '../../shared/session-guard'
import {
  HelixError,
  apiPost,
  setIdentityProvider,
  setUnauthorizedHandler,
  type HeaderMap,
} from './http'

/** AgentCore's six. Not Helix's — this app signs in against AgentCore. */
export type Role =
  | 'root'
  | 'super_admin'
  | 'department_admin'
  | 'developer'
  | 'business_user'
  | 'consumer'

/**
 * The body of `POST /platform/v1/auth/login`, as the control plane returns it.
 *
 * NOT AgentCore's old envelope. That one carried `role` and `permissions`,
 * because AgentCore both authenticated you and knew what you could do. The
 * control plane only authenticates: it answers who you are and whether you are
 * the configured platform operator. What you may do inside a product is that
 * product's answer, resolved when you get there.
 */
export interface LoginResponse {
  access_token: string
  // `refresh_token` was here and the server no longer sends it (F14): the
  // refresh cookie is HttpOnly and /refresh reads it from there, so the copy in
  // the body was stored and never presented. Nothing in this file read it.
  token_type: string
  /** Seconds, not a timestamp. */
  expires_in: number
  person_id: string
  email: string
  display_name: string | null
  /** The configured PLATFORM_ROOT_EMAIL. The console is gated on this. */
  is_root: boolean
}

// --------------------------------------------------------------------------
//  Persistence
// --------------------------------------------------------------------------

const STORAGE_KEY = 'helix.session.v2'
/** The key the removed persona switcher used. Cleared on boot so it cannot resurrect. */
const LEGACY_STORAGE_KEY = 'helix.session'

interface PersistedSession {
  userId: string | null
  /** Shown in the console's avatar menu; also what the RBAC pages label. */
  email: string | null
  role: string | null
  permissions: string[]
  /** Epoch ms. Feeds scheduleRefresh; the token itself lives in the cookie. */
  expiresAt: number | null
}

function storage(): Storage | null {
  try {
    return typeof localStorage !== 'undefined' ? localStorage : null
  } catch {
    return null
  }
}

function loadPersisted(): PersistedSession {
  const empty: PersistedSession = {
    userId: null,
    email: null,
    role: null,
    permissions: [],
    expiresAt: null,
  }
  const store = storage()
  if (!store) return empty
  try {
    store.removeItem(LEGACY_STORAGE_KEY)
    const raw = store.getItem(STORAGE_KEY)
    if (!raw) return empty
    const parsed = JSON.parse(raw) as Partial<PersistedSession>
    return {
      userId: typeof parsed.userId === 'string' ? parsed.userId : null,
      email: typeof parsed.email === 'string' ? parsed.email : null,
      role: typeof parsed.role === 'string' ? parsed.role : null,
      permissions: Array.isArray(parsed.permissions)
        ? parsed.permissions.filter((p): p is string => typeof p === 'string')
        : [],
      expiresAt: typeof parsed.expiresAt === 'number' ? parsed.expiresAt : null,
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

export type SessionStatus = 'booting' | 'anonymous' | 'authenticating' | 'authenticated' | 'expired'

export interface SessionState {
  status: SessionStatus
  userId: string | null
  email: string | null
  role: string | null
  permissions: string[]
  expiresAt: number | null
  error: HelixError | null

  signIn: (username: string, password: string) => Promise<LoginResponse>
  signUp: (email: string, password: string, firstName: string, lastName: string) => Promise<LoginResponse>
  ssoAzure: (idToken: string) => Promise<LoginResponse>
  refresh: () => Promise<boolean>
  signOut: () => Promise<void>
  clear: (reason?: 'expired' | 'signed_out') => void
}

const persisted = loadPersisted()

let refreshTimer: ReturnType<typeof setTimeout> | null = null
let inflightRefresh: Promise<boolean> | null = null

function cancelRefreshTimer(): void {
  if (refreshTimer) {
    clearTimeout(refreshTimer)
    refreshTimer = null
  }
}

export const useSession = create<SessionState>((set, get) => ({
  // Not 'booting': there is nothing to boot. Without a stored token there is
  // no session to restore.
  //
  // BUT localStorage ALONE IS NOT EVIDENCE OF A SESSION, and this line used to
  // treat it as if it were -- while its own comment said "the cookie is
  // authoritative anyway" and then never looked at one.
  //
  // `clearPersisted()` runs only from this app's own `clear()`, so every other
  // way a session ends leaves `helix.session.v2.role` behind: signing out in
  // Agent Fabric or Helix, an administrator revoking access, a server-side
  // expiry, the user clearing cookies. Boot after any of those and the store
  // announced 'authenticated', RequireSession let the console through, and the
  // operator watched it paint -- sidebar, header, their remembered email --
  // for a full 401 round trip before the session-expired modal replaced it.
  //
  // It also made the bfcache guard useless HERE. That guard reloads the page
  // to discard the stale heap and let the application boot decide; the boot
  // then rebuilt the same wrong answer from disk.
  //
  // So the cookie is now actually consulted -- the same test the guard uses,
  // imported rather than re-implemented, because two copies would drift.
  status: persisted.role && hasSession() ? 'authenticated' : 'anonymous',
  userId: persisted.userId,
  email: persisted.email,
  role: persisted.role,
  permissions: persisted.permissions,
  expiresAt: persisted.expiresAt,
  error: null,

  async signIn(username, password) {
    set({ status: 'authenticating', error: null })
    try {
      const res = await apiPost<LoginResponse>(
        '/auth/login',
        // JSON now. Identity moved into the control plane, whose endpoint takes
        // a pydantic model -- unlike AgentCore's old /api/login, which took an
        // OAuth2PasswordRequestForm and needed URLSearchParams.
        { email: username, password },
        // `anonymous` so no Authorization header is attached, and
        // `skipAuthRefresh` so a 401 from a WRONG PASSWORD does not trigger a
        // refresh-and-retry. Both are load-bearing.
        { anonymous: true, skipAuthRefresh: true },
      )
      applyToken(set, get, res)
      return res
    } catch (cause) {
      const error = HelixError.from(cause)
      set({ status: 'anonymous', error })
      throw error
    }
  },

  /**
   * Create an account and land signed in.
   *
   * JSON, not URLSearchParams: `/api/signup` takes a pydantic model, unlike
   * `/api/login`'s OAuth2PasswordRequestForm. Sending form data there returns
   * 422, which reads to a user as "something about my details is wrong"
   * rather than "the client used the wrong encoding".
   *
   * The response is the SAME envelope as login and sets the same cookies, so
   * the store is populated exactly as if the user had signed in -- there is no
   * second round trip during which an account exists but no session does.
   */
  async signUp(email, password, firstName, lastName) {
    set({ status: 'authenticating', error: null })
    try {
      const res = await apiPost<LoginResponse>(
        '/auth/signup',
        // The two parts, not a joined string: the server derives
        // `display_name` from them so the three cannot drift apart.
        { email, password, first_name: firstName, last_name: lastName },
        { anonymous: true, skipAuthRefresh: true },
      )
      applyToken(set, get, res)
      return res
    } catch (cause) {
      const error = HelixError.from(cause)
      set({ status: 'anonymous', error })
      throw error
    }
  },

  /**
   * Exchange an already-verified Entra id_token for a control-plane session.
   *
   * The id_token is MSAL's -- minted by Entra, handed to this app in the
   * browser, never seen by any server until this call. `POST /auth/sso/azure`
   * re-verifies its signature against Microsoft's JWKS itself; this store
   * does not trust the token, only the response.
   *
   * Same `AuthOut` envelope as `signIn`/`signUp`, so `applyToken` is reused
   * rather than duplicated -- an SSO session and a password session are
   * indistinguishable to the rest of the app from this point on.
   */
  async ssoAzure(idToken) {
    set({ status: 'authenticating', error: null })
    try {
      const res = await apiPost<LoginResponse>(
        '/auth/sso/azure',
        { idToken },
        { anonymous: true, skipAuthRefresh: true },
      )
      applyToken(set, get, res)
      return res
    } catch (cause) {
      const error = HelixError.from(cause)
      set({ status: 'anonymous', error })
      throw error
    }
  },

  async refresh() {
    if (inflightRefresh) return inflightRefresh
    inflightRefresh = (async () => {
      try {
        // No body: the control plane reads refresh_token_ag from the cookie,
        // which is httponly precisely so the SPA cannot read it to send one.
        const res = await apiPost<LoginResponse>('/auth/refresh', undefined, {
          anonymous: true,
          skipAuthRefresh: true,
        })
        applyToken(set, get, res)
        return true
      } catch {
        get().clear('expired')
        return false
      } finally {
        inflightRefresh = null
      }
    })()
    return inflightRefresh
  },

  async signOut() {
    let serverEndedIt = true
    try {
      await apiPost('/auth/logout', undefined, { as: 'none', skipAuthRefresh: true })
    } catch {
      // A logout that cannot reach the server still ends the local session.
      serverEndedIt = false
    }
    get().clear('signed_out')

    // A LOGOUT THE SERVER NEVER HEARD IS NOT A LOGOUT.
    //
    // Clearing the store and localStorage leaves the COOKIES untouched --
    // they are HttpOnly, so only the server can expire them. Offline, or with
    // the control plane briefly unreachable, this used to report success while
    // `access_token_ag` stayed in the jar: still sent with every request, still
    // valid until it expired on its own, and still enough for the next person
    // at that machine to press Back into a working session.
    //
    // It also disarmed the bfcache guard, which decides from the presence of
    // `ag_session_exp` -- the marker was still there, so a restored page was
    // judged signed in.
    //
    // The marker is the one cookie JavaScript may write, so expire it here.
    // That does not revoke the token -- only the control plane can -- but it
    // makes the client agree it is signed out, and the reload below sends it
    // to a sign-in page rather than a session it cannot use.
    if (!serverEndedIt && typeof document !== 'undefined') {
      document.cookie = 'ag_session_exp=; Max-Age=0; path=/; SameSite=Lax'
    }
  },

  clear(reason) {
    cancelRefreshTimer()
    clearPersisted()
    // F16 · TELL THE OTHER TABS. The cookies are already gone at the server,
    // so the other tabs' sessions ended when this one did -- only their
    // SCREENS still say otherwise, until something makes them call the API.
    // `broadcastSignOut` is a no-op when this clear() was itself caused by
    // another tab's broadcast, which is what stops the two echoing.
    broadcastSignOut()

    set({
      status: reason === 'expired' ? 'expired' : 'anonymous',
      userId: null,
      email: null,
      role: null,
      permissions: [],
      expiresAt: null,
      error: null,
    })
  },
}))

type SetState = (partial: Partial<SessionState>) => void
type GetState = () => SessionState

function applyToken(set: SetState, get: GetState, res: LoginResponse): void {
  // expires_in is SECONDS from now, not an absolute timestamp.
  const expiresAt = res.expires_in ? Date.now() + res.expires_in * 1000 : null
  const next: PersistedSession = {
    // The control plane's person id. AgentCore has its own user row for
    // the same human, resolved on its side from the token -- these are
    // deliberately not the same identifier.
    userId: res.person_id ?? null,
    email: res.email ?? null,
    // `root` is not a role the control plane assigns -- it is the answer
    // to 'is this the configured platform owner'. Stored under the same
    // key so the console's guard and the sign-in branch read one thing.
    role: res.is_root ? 'root' : null,
    // The control plane does not issue permissions. AgentCore resolves
    // those when the browser arrives there; this app has one gate, and
    // it is `is_root`.
    permissions: [],
    expiresAt,
  }
  persist(next)
  set({ ...next, status: 'authenticated', error: null })
  scheduleRefresh(get, expiresAt)
}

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

/** The access token cookie AgentCore sets. Not httpOnly, by its own design. */
const ACCESS_COOKIE = 'access_token_ag'

function accessTokenFromCookie(): string | null {
  if (typeof document === 'undefined') return null
  const match = document.cookie.match(new RegExp(`(?:^|;\\s*)${ACCESS_COOKIE}=([^;]*)`))
  return match ? decodeURIComponent(match[1]) : null
}

setIdentityProvider((): HeaderMap => {
  const token = accessTokenFromCookie()
  return token ? { Authorization: `Bearer ${token}` } : {}
})

setUnauthorizedHandler(async () => {
  const state = useSession.getState()
  return await state.refresh()
})

// A session restored from localStorage still has an expiry to honour.
if (persisted.expiresAt) scheduleRefresh(useSession.getState, persisted.expiresAt)

// --------------------------------------------------------------------------
//  Read-only helpers
// --------------------------------------------------------------------------

export interface SessionSnapshot {
  userId: string
  role: string
  permissions: string[]
  authenticated: boolean
}

export function getSession(): SessionSnapshot {
  const { userId, role, permissions, status } = useSession.getState()
  return {
    userId: userId ?? '',
    role: role ?? '',
    permissions,
    authenticated: status === 'authenticated',
  }
}

/** Subscribe to session changes. Returns the unsubscribe. */
export function onSession(fn: (snapshot: SessionSnapshot) => void): () => void {
  return useSession.subscribe(() => fn(getSession()))
}

export function useSessionStatus(): SessionStatus {
  return useSession((s) => s.status)
}

export function useIsAuthenticated(): boolean {
  return useSession((s) => s.status === 'authenticated')
}


// F16 · AND LISTEN. See the note in clear(): module scope, once, so the
// subscription outlives the components.
onSignedOutElsewhere(() => {
  const state = useSession.getState()
  if (state.status === 'anonymous') return
  state.clear('expired')
})

/**
 * The transport, and the typed error every screen renders.
 *
 * One place that talks to `helix-core`, for the same reason the backend routes
 * everything through the Graph API: one place to change when identity moves
 * from dev headers to real tokens, and one place where the typed error envelope
 * is unwrapped into something a component can render.
 *
 * Three seams keep this module free of any dependency on the session store, so
 * the import graph runs one way (`session` → `http`, never back):
 *
 * * `setIdentityProvider` — who is acting, resolved per request.
 * * `setUnauthorizedHandler` — what to do about a 401 (refresh, then retry once).
 * * `onCapEpoch` — the server telling us a binding changed, so the capability
 *   cache invalidates itself instead of going stale until a reload.
 */
import type { ErrorEnvelope } from './types'

// --------------------------------------------------------------------------
//  Configuration
// --------------------------------------------------------------------------

function readEnv(key: string): string | undefined {
  const env = import.meta.env as unknown as Record<string, string | undefined>
  const value = env?.[key]
  return typeof value === 'string' && value.length > 0 ? value : undefined
}

/**
 * The API root. **Relative by default, because the platform now has one
 * origin.** The frontend service proxies `^/helix/api/` to helix-core on
 * :8100 in development and nginx does the same in a deployment, so the browser
 * only ever talks to the host it was served from — which is the property that
 * makes the session cookie work at all, and it costs no configuration.
 *
 * `absoluteBase()` below resolves this against `window.location`. Setting
 * `VITE_HELIX_API` to an absolute URL still wins, for a deployment that
 * genuinely puts helix-core on its own origin.
 */
export const API_BASE: string = (readEnv('VITE_HELIX_API') ?? '/helix/api/v1')
  .replace(/\/+$/, '')

/** Per-request ceiling. A request that never resolves is a screen that never resolves. */
export const DEFAULT_TIMEOUT_MS: number = Number(readEnv('VITE_HELIX_TIMEOUT_MS') ?? 30000)

// --------------------------------------------------------------------------
//  The typed error
// --------------------------------------------------------------------------

const NETWORK_CODE = 'network.unreachable'

function envelopeOf(body: unknown): Partial<ErrorEnvelope> {
  if (!body || typeof body !== 'object') return {}
  const record = body as Record<string, unknown>
  const nested = record.error
  if (nested && typeof nested === 'object') return nested as Partial<ErrorEnvelope>
  // FastAPI's own `HTTPException(detail={...})` shape, and the flat variant.
  const detail = record.detail
  if (detail && typeof detail === 'object') {
    const inner = (detail as Record<string, unknown>).error
    if (inner && typeof inner === 'object') return inner as Partial<ErrorEnvelope>
    return detail as Partial<ErrorEnvelope>
  }
  if (typeof detail === 'string') return { message: detail }
  if (typeof record.code === 'string' || typeof record.message === 'string') {
    return record as Partial<ErrorEnvelope>
  }
  return {}
}

/**
 * A refusal, unwrapped.
 *
 * Every field of the backend envelope survives the trip, because a screen that
 * shows only `message` throws away the two things that make a denial usable:
 * *which binding would have permitted this* and *what to do next*. `remediation`
 * is rendered by every error surface in the product — see `<ErrorNote>`.
 */
export class HelixError extends Error {
  readonly status: number
  readonly code: string
  readonly reasonCode?: string
  readonly remediation?: string
  readonly requiredBinding?: string
  readonly requiredScope?: string
  readonly requestAccessRoute?: string
  readonly correlationId?: string
  readonly ledgerId?: string
  /**
   * The envelope's `details`, deliberately `any`: a screen reads whatever the
   * specific refusal attached (`pinned_concepts`, `valid_types`, a digest) and
   * narrowing it here would make every one of those call sites a cast.
   */
  readonly details?: Record<string, any>
  readonly envelope: ErrorEnvelope
  /**
   * Seconds until a refused request may be retried, from the `Retry-After`
   * response header or the envelope's `details.retry_after_seconds`.
   *
   * The header is authoritative because a gateway or a proxy can rate-limit
   * without the application ever seeing the request — in which case there is no
   * envelope to carry it. `null` means the platform did not say, which a screen
   * must render as "not stated" rather than inventing a countdown.
   */
  readonly retryAfterSeconds: number | null

  constructor(
    status: number,
    body: unknown,
    fallbackCorrelationId?: string,
    headers?: Headers,
  ) {
    const raw = envelopeOf(body)
    const message =
      raw.message ??
      (status
        ? `HTTP ${status}`
        : `Cannot reach the Helix API at ${API_BASE}.`)
    super(message)
    this.name = 'HelixError'
    this.status = status
    this.code = raw.code ?? (status ? `http.${status}` : NETWORK_CODE)
    this.reasonCode = raw.reason_code ?? undefined
    this.remediation =
      raw.remediation ??
      (status
        ? undefined
        : `Check that helix-core is running and reachable at ${API_BASE}.`)
    this.requiredBinding = raw.required_binding ?? undefined
    this.requiredScope = raw.required_scope ?? undefined
    this.requestAccessRoute = raw.request_access_route ?? undefined
    this.correlationId = raw.correlation_id ?? fallbackCorrelationId ?? undefined
    this.ledgerId = raw.ledger_id ?? undefined
    this.details = (raw.details as Record<string, any> | undefined) ?? undefined
    this.envelope = {
      code: this.code,
      message,
      reason_code: this.reasonCode ?? null,
      remediation: this.remediation ?? null,
      correlation_id: this.correlationId ?? null,
      ledger_id: this.ledgerId ?? null,
      required_binding: this.requiredBinding ?? null,
      required_scope: this.requiredScope ?? null,
      request_access_route: this.requestAccessRoute ?? null,
      details: this.details ?? null,
    }
    this.retryAfterSeconds = parseRetryAfter(headers, this.details)
  }

  /** Rate limited or over an entitlement — the work is allowed, just not now. */
  get isQuota(): boolean {
    return this.status === 429
  }

  /**
   * The platform is up but something it depends on is not.
   *
   * 502/503/504 only. A 500 is deliberately excluded: an unhandled exception is
   * a defect in one endpoint, and telling somebody "the platform is degraded,
   * try later" when the fix is a code change sends them away to wait for
   * nothing.
   */
  get isDegraded(): boolean {
    return this.status === 502 || this.status === 503 || this.status === 504
  }

  /** The request never reached the API — DNS, CORS, offline, timeout, abort. */
  static fromTransport(cause: unknown, url: string, correlationId?: string): HelixError {
    const name = cause instanceof Error ? cause.name : ''
    if (name === 'AbortError') {
      return new HelixError(
        0,
        {
          error: {
            code: 'transport.aborted',
            message: 'The request was cancelled.',
            reason_code: 'REQUEST_ABORTED',
            remediation: 'Nothing was changed. Retry when you are ready.',
          },
        },
        correlationId,
      )
    }
    if (name === 'TimeoutError') {
      return new HelixError(
        0,
        {
          error: {
            code: 'transport.timeout',
            message: 'The API did not answer in time.',
            reason_code: 'REQUEST_TIMEOUT',
            remediation: 'Retry. If it persists, check helix-core and the database connection.',
          },
        },
        correlationId,
      )
    }
    return new HelixError(
      0,
      {
        error: {
          code: NETWORK_CODE,
          message: `Cannot reach the Helix API at ${API_BASE}.`,
          reason_code: 'API_UNREACHABLE',
          remediation: `Check that helix-core is running and that ${url} is reachable from this browser.`,
          details: { cause: cause instanceof Error ? cause.message : String(cause) },
        },
      },
      correlationId,
    )
  }

  /** Normalise anything a `catch` produced into the envelope shape. */
  static from(error: unknown): HelixError {
    if (error instanceof HelixError) return error
    if (error instanceof Error) {
      return new HelixError(0, {
        error: { code: 'client.exception', message: error.message, reason_code: 'CLIENT_EXCEPTION' },
      })
    }
    return new HelixError(0, null)
  }

  get isUnauthenticated(): boolean {
    return this.status === 401
  }

  get isDenied(): boolean {
    return this.status === 403
  }

  get isNotFound(): boolean {
    return this.status === 404
  }

  /** True when the endpoint does not exist yet — a backend task that has not landed. */
  get isUnimplemented(): boolean {
    return this.status === 404 && this.code.startsWith('http.')
  }

  get isConflict(): boolean {
    return this.status === 409
  }

  get isOffline(): boolean {
    return this.status === 0
  }

  toJSON(): ErrorEnvelope & { status: number } {
    return { ...this.envelope, status: this.status }
  }
}

/**
 * `Retry-After` is defined as EITHER delta-seconds OR an HTTP-date, and real
 * gateways send both. Reading only the integer form yields `NaN` on the date
 * form, which a screen then renders as "retry in NaN seconds".
 */
function parseRetryAfter(headers?: Headers, details?: Record<string, any>): number | null {
  const raw = headers?.get('retry-after')
  if (raw) {
    const seconds = Number(raw)
    if (Number.isFinite(seconds) && seconds >= 0) return Math.round(seconds)
    const when = Date.parse(raw)
    // A date already in the past means "now" — never a negative countdown.
    if (Number.isFinite(when)) return Math.max(0, Math.round((when - Date.now()) / 1000))
  }
  const fromBody = details?.retry_after_seconds
  if (typeof fromBody === 'number' && Number.isFinite(fromBody)) {
    return Math.max(0, Math.round(fromBody))
  }
  return null
}

export type { ErrorEnvelope }

// --------------------------------------------------------------------------
//  Identity seam
// --------------------------------------------------------------------------

export type HeaderMap = Record<string, string>

let identityProvider: () => HeaderMap = () => ({})

/**
 * Register how a request proves who is acting. `session.ts` calls this at module
 * load with a bearer token — or, while `app_env=dev` and the backend still
 * accepts them, with the `X-Helix-*` development headers.
 */
export function setIdentityProvider(fn: () => HeaderMap): void {
  identityProvider = fn
}

/** The identity headers for right now. Never throws: a broken provider is not a failed request. */
export function identityHeaders(): HeaderMap {
  try {
    return identityProvider() ?? {}
  } catch {
    return {}
  }
}

// --------------------------------------------------------------------------
//  401 seam
// --------------------------------------------------------------------------

/** Return `true` when the session was renewed and the request is worth one retry. */
export type UnauthorizedHandler = (error: HelixError) => Promise<boolean>

let unauthorizedHandler: UnauthorizedHandler | null = null

export function setUnauthorizedHandler(fn: UnauthorizedHandler | null): void {
  unauthorizedHandler = fn
}

// --------------------------------------------------------------------------
//  Platform-condition seam
// --------------------------------------------------------------------------

/**
 * 429 and 502/503/504 are **platform-wide conditions, not page failures.**
 *
 * A quota is a property of the workspace and a degraded dependency is a
 * property of the deployment — both are true no matter which screen happened to
 * discover them. So they are announced once here and rendered once by the
 * shell, rather than each of twenty pages growing its own copy of the same
 * banner and each disagreeing about the wording.
 *
 * 403 is deliberately NOT announced: a denial is a fact about one resource and
 * one binding, so it belongs to the surface that asked. Broadcasting it would
 * take over the whole screen for something the person may not even have
 * initiated.
 */
export type PlatformConditionListener = (error: HelixError) => void

const conditionListeners = new Set<PlatformConditionListener>()

/** Returns an unsubscribe. Never throws into the request path — see below. */
export function onPlatformCondition(fn: PlatformConditionListener): () => void {
  conditionListeners.add(fn)
  return () => conditionListeners.delete(fn)
}

function announceCondition(error: HelixError): void {
  if (!error.isQuota && !error.isDegraded) return
  for (const fn of conditionListeners) {
    try {
      fn(error)
    } catch {
      // A listener that throws must not convert a 503 the caller was about to
      // handle into an unrelated exception from inside the HTTP layer.
    }
  }
}

// --------------------------------------------------------------------------
//  Capability epoch seam
// --------------------------------------------------------------------------

type CapEpochListener = (epoch: string) => void

const capEpochListeners = new Set<CapEpochListener>()
let lastSeenCapEpoch: string | null = null

/**
 * Subscribe to `X-Helix-Cap-Epoch`. The backend stamps it on responses; when it
 * moves, a binding changed and every cached capability answer is stale. Without
 * this the UI keeps offering an action that was revoked a minute ago.
 */
export function onCapEpoch(fn: CapEpochListener): () => void {
  capEpochListeners.add(fn)
  return () => {
    capEpochListeners.delete(fn)
  }
}

export function currentCapEpoch(): string | null {
  return lastSeenCapEpoch
}

function noteCapEpoch(res: Response): void {
  const epoch = res.headers.get('X-Helix-Cap-Epoch')
  if (!epoch || epoch === lastSeenCapEpoch) return
  lastSeenCapEpoch = epoch
  capEpochListeners.forEach((fn) => {
    try {
      fn(epoch)
    } catch {
      /* a listener's failure is not the request's failure */
    }
  })
}

// --------------------------------------------------------------------------
//  URLs
// --------------------------------------------------------------------------

export type QueryValue =
  | string
  | number
  | boolean
  | null
  | undefined
  | Array<string | number | boolean>

export type QueryParams = Record<string, QueryValue>

function absoluteBase(): string {
  if (/^https?:/i.test(API_BASE)) return API_BASE
  const origin = typeof window !== 'undefined' ? window.location.origin : 'http://127.0.0.1'
  return `${origin}${API_BASE.startsWith('/') ? '' : '/'}${API_BASE}`
}

/**
 * Build a request URL.
 *
 * Empty string, `null` and `undefined` are *omitted* rather than serialised as
 * `"null"` — a filter the user did not set must not become a filter the API
 * applies. Arrays repeat the key, which is what FastAPI's list `Query` reads.
 */
export function buildUrl(path: string, params?: QueryParams): string {
  const url = new URL(`${absoluteBase()}${path.startsWith('/') ? path : `/${path}`}`)
  Object.entries(params ?? {}).forEach(([key, value]) => {
    if (value === undefined || value === null || value === '') return
    if (Array.isArray(value)) {
      value.forEach((item) => {
        if (item === undefined || item === null || item === '') return
        url.searchParams.append(key, String(item))
      })
      return
    }
    url.searchParams.set(key, String(value))
  })
  return url.toString()
}

// --------------------------------------------------------------------------
//  Correlation
// --------------------------------------------------------------------------

/**
 * A client-minted correlation id, sent on every request. When the backend can
 * answer it echoes its own; when the request never arrived, the id on the error
 * is still the one in the network tab.
 */
export function correlationId(): string {
  const c = typeof crypto !== 'undefined' ? crypto : undefined
  if (c && typeof c.randomUUID === 'function') return c.randomUUID()
  return `hx-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

// --------------------------------------------------------------------------
//  Requests
// --------------------------------------------------------------------------

export type ResponseKind = 'json' | 'text' | 'blob' | 'none'

export interface RequestOptions {
  params?: QueryParams
  body?: unknown
  headers?: HeaderMap
  signal?: AbortSignal
  timeoutMs?: number
  /** How to read a successful body. Defaults to `json`. */
  as?: ResponseKind
  /** Send no identity — for `/health` and `/auth/config`, which a signed-out visitor reaches. */
  anonymous?: boolean
  /** Do not refresh-and-retry on 401. The refresh call itself sets this. */
  skipAuthRefresh?: boolean
  /** A replayed write must not double-apply; the backend keys on this. */
  idempotencyKey?: string
  /** Sent as `Accept`. Defaults to `application/json`. */
  accept?: string
}

function composeSignals(
  caller: AbortSignal | undefined,
  timeoutMs: number,
): { signal: AbortSignal; done: () => void } {
  const controller = new AbortController()
  const timer =
    timeoutMs > 0
      ? setTimeout(
          () => controller.abort(new DOMException('Request timed out', 'TimeoutError')),
          timeoutMs,
        )
      : undefined

  const onAbort = () => controller.abort(caller?.reason)
  if (caller) {
    if (caller.aborted) controller.abort(caller.reason)
    else caller.addEventListener('abort', onAbort, { once: true })
  }

  return {
    signal: controller.signal,
    done: () => {
      if (timer !== undefined) clearTimeout(timer)
      caller?.removeEventListener('abort', onAbort)
    },
  }
}

async function readBody(res: Response, as: ResponseKind): Promise<unknown> {
  if (as === 'none' || res.status === 204) return null
  if (as === 'blob') return await res.blob()
  if (as === 'text') return await res.text()

  const contentType = res.headers.get('content-type') ?? ''
  if (contentType.includes('json')) {
    const text = await res.text()
    if (!text) return null
    try {
      return JSON.parse(text) as unknown
    } catch {
      // A 200 that claims JSON and is not is a backend defect. Saying so beats
      // handing a screen a string it will render as `[object Object]`.
      throw new HelixError(res.status, {
        error: {
          code: 'transport.malformed_json',
          message: 'The API returned a body that claimed to be JSON and was not.',
          reason_code: 'MALFORMED_RESPONSE',
          remediation:
            'Report this with the correlation id — the response is being truncated or rewritten in transit.',
        },
      })
    }
  }
  return await res.text()
}

async function readError(res: Response, fallbackCorrelation: string): Promise<HelixError> {
  let body: unknown = null
  try {
    const text = await res.text()
    if (text) {
      try {
        body = JSON.parse(text) as unknown
      } catch {
        body = { error: { code: `http.${res.status}`, message: text.slice(0, 400) } }
      }
    }
  } catch {
    /* a body we cannot read is still a status we can report */
  }
  // Headers go in too: a 429 raised by a gateway never reaches the application,
  // so `Retry-After` is the ONLY place the wait is stated.
  return new HelixError(res.status, body, fallbackCorrelation, res.headers)
}

/**
 * Issue one request.
 *
 * A 401 is handed to the session (which may refresh) exactly once; everything
 * else becomes a `HelixError` carrying the whole envelope. Nothing is swallowed
 * and nothing is retried silently — a write that ran twice is worse than a
 * write that failed loudly.
 */
export async function request<T = unknown>(
  method: string,
  path: string,
  options: RequestOptions = {},
): Promise<T> {
  const {
    params,
    body,
    headers: extraHeaders,
    signal,
    timeoutMs = DEFAULT_TIMEOUT_MS,
    as = 'json',
    anonymous = false,
    skipAuthRefresh = false,
    idempotencyKey,
    accept = 'application/json',
  } = options

  const url = buildUrl(path, params)
  const correlation = correlationId()
  const isFormData = typeof FormData !== 'undefined' && body instanceof FormData

  const send = async (): Promise<Response> => {
    const headers: HeaderMap = {
      Accept: accept,
      'X-Correlation-Id': correlation,
      ...(anonymous ? {} : identityHeaders()),
      // Point-of-use model choice: names a catalogue registration; every
      // model-assisted step this request triggers resolves it. The judge
      // slot ignores it server-side — the carve-out is absolute.
      ...(getPreferredModel() ? { 'X-Helix-Model': getPreferredModel()! } : {}),
      ...(extraHeaders ?? {}),
    }
    // The browser owns the multipart boundary; setting Content-Type breaks it.
    if (body !== undefined && !isFormData) headers['Content-Type'] = 'application/json'
    if (idempotencyKey) headers['Idempotency-Key'] = idempotencyKey

    const { signal: composed, done } = composeSignals(signal, timeoutMs)
    try {
      return await fetch(url, {
        method,
        headers,
        signal: composed,
        // SEND THE PLATFORM SESSION COOKIE.
        //
        // `fetch` omits cookies by default even same-origin, so without this
        // the `access_token_ag` the shell set was never sent and Helix treated
        // a signed-in visitor as anonymous — sending them to a SECOND sign-in
        // on a page that promises one identity across both products.
        //
        // Same-origin only: the frontend proxies `^/helix/api/` to this
        // service, so the browser is talking to the host it was served from.
        // `include` (rather than `same-origin`) so a deployment that does put
        // helix-core on its own origin still works, and the cookie's own
        // SameSite attribute remains the thing that decides.
        credentials: 'include',
        body:
          body === undefined ? undefined : isFormData ? (body as FormData) : JSON.stringify(body),
      })
    } finally {
      done()
    }
  }

  let res: Response
  try {
    res = await send()
  } catch (cause) {
    throw HelixError.fromTransport(cause, url, correlation)
  }

  noteCapEpoch(res)

  if (res.status === 401 && !skipAuthRefresh && unauthorizedHandler) {
    const failure = await readError(res, correlation)
    let renewed = false
    try {
      renewed = await unauthorizedHandler(failure)
    } catch {
      renewed = false
    }
    if (!renewed) throw failure
    try {
      res = await send()
    } catch (cause) {
      throw HelixError.fromTransport(cause, url, correlation)
    }
    noteCapEpoch(res)
  }

  if (!res.ok) {
    const failure = await readError(res, correlation)
    // Announce BEFORE throwing, so the shell reacts even when the caller
    // swallows the error — which is exactly what a background poll does.
    announceCondition(failure)
    throw failure
  }
  return (await readBody(res, as)) as T
}

// --------------------------------------------------------------------------
//  Verb wrappers
// --------------------------------------------------------------------------

export function apiGet<T = any>(
  path: string,
  params?: QueryParams,
  options?: RequestOptions,
): Promise<T> {
  return request<T>('GET', path, { ...options, params })
}

export function apiPost<T = any>(
  path: string,
  body?: unknown,
  options?: RequestOptions,
): Promise<T> {
  return request<T>('POST', path, { ...options, body })
}

export function apiPatch<T = any>(
  path: string,
  body?: unknown,
  options?: RequestOptions,
): Promise<T> {
  return request<T>('PATCH', path, { ...options, body })
}

export function apiPut<T = any>(
  path: string,
  body?: unknown,
  options?: RequestOptions,
): Promise<T> {
  return request<T>('PUT', path, { ...options, body })
}

export function apiDelete<T = any>(path: string, options?: RequestOptions): Promise<T> {
  return request<T>('DELETE', path, options)
}

/** For endpoints that answer in plain text — a grant script, an export. */
export function apiText(
  path: string,
  params?: QueryParams,
  options?: RequestOptions,
): Promise<string> {
  return request<string>('GET', path, { ...options, params, as: 'text', accept: 'text/plain, */*' })
}

/** For a download. The caller owns the object URL it creates from this. */
export function apiBlob(
  path: string,
  params?: QueryParams,
  options?: RequestOptions,
): Promise<Blob> {
  return request<Blob>('GET', path, { ...options, params, as: 'blob', accept: '*/*' })
}

// ---------------------------------------------------------------------------
// Point-of-use model choice. The picker writes it; every request carries it.
// ---------------------------------------------------------------------------
const PREFERRED_MODEL_KEY = 'helix.model.preferred'

export function getPreferredModel(): string | null {
  try {
    return localStorage.getItem(PREFERRED_MODEL_KEY)
  } catch {
    return null
  }
}

export function setPreferredModel(key: string | null): void {
  try {
    if (key) localStorage.setItem(PREFERRED_MODEL_KEY, key)
    else localStorage.removeItem(PREFERRED_MODEL_KEY)
  } catch {
    /* private mode: the choice simply does not persist */
  }
}

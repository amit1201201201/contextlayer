/**
 * What every runtime call shares: where the platform's gateway is, the app's key, and retries with back-off.
 * The platform (or `helix dev`) sets HELIX_LLM_BASE_URL and HELIX_API_KEY; nothing here needs configuring.
 */

const RETRY = new Set([429, 500, 502, 503, 504]);

/** A refused or failed platform call. `status` is the HTTP status (0 when the gateway could not be reached). */
export class HelixError extends Error {
  readonly status: number;
  readonly code?: string;

  constructor(status: number, message: string, code?: string) {
    super(message);
    this.name = "HelixError";
    this.status = status;
    this.code = code;
  }
}

const managedIdentity = () => Boolean(process.env.HELIX_TOKEN_AUDIENCE && process.env.IDENTITY_ENDPOINT && process.env.IDENTITY_HEADER);

export function configured(): boolean {
  return Boolean(process.env.HELIX_LLM_BASE_URL && (process.env.HELIX_API_KEY || managedIdentity()));
}

let appToken: { value: string; until: number } | undefined;

/** A 15-minute app token for this app's managed identity (Container Apps), reused until a minute before expiry. */
async function exchanged(base: string): Promise<string> {
  if (appToken && appToken.until > Date.now()) return appToken.value;
  const query = new URLSearchParams({ resource: process.env.HELIX_TOKEN_AUDIENCE!, "api-version": "2019-08-01",
    ...(process.env.AZURE_CLIENT_ID ? { client_id: process.env.AZURE_CLIENT_ID } : {}) });
  const identity = await fetch(`${process.env.IDENTITY_ENDPOINT}?${query}`, { headers: { "X-IDENTITY-HEADER": process.env.IDENTITY_HEADER! } });
  if (!identity.ok) throw new HelixError(identity.status, "the managed identity endpoint refused");
  const got = await request("POST", "/token", { grant_type: "urn:ietf:params:oauth:grant-type:token-exchange",
    subject_token: ((await identity.json()) as { access_token: string }).access_token }, { base, key: "" });
  appToken = { value: got.access_token, until: Date.now() + Math.max(60, got.expires_in - 60) * 1000 };
  return appToken.value;
}

export async function config(): Promise<{ base: string; key: string }> {
  if (!configured()) {
    throw new HelixError(0, "HELIX_LLM_BASE_URL and HELIX_API_KEY are not set: run the app with `helix dev`, or deploy it");
  }
  const base = process.env.HELIX_LLM_BASE_URL!.replace(/\/+$/, "");
  return { base, key: managedIdentity() ? await exchanged(base) : process.env.HELIX_API_KEY! };
}

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

function wait(attempt: number, retryAfter: string | null): number {
  if (retryAfter && /^\d+$/.test(retryAfter)) return Math.min(Number(retryAfter), 30) * 1000;
  return Math.min(8000, 500 * 2 ** attempt) * (0.5 + Math.random());
}

export interface RequestOptions {
  attempts?: number;
  timeoutMs?: number;
  stream?: boolean;
  base?: string;
  key?: string;
}

async function refusal(response: Response): Promise<HelixError> {
  let error: { message?: string; code?: string } = {};
  try {
    error = ((await response.json()) as { error?: typeof error }).error ?? {};
  } catch {
    /* not JSON */
  }
  return new HelixError(response.status, error.message ?? `HTTP ${response.status}`, error.code);
}

/** JSON in, JSON out (or the open Response when `stream`). Retries throttling, 5xx and connection errors; any other
 * refusal throws at once with the platform's own message. */
export async function request<T = any>(method: string, path: string, body?: unknown, options: RequestOptions = {}): Promise<T> {
  const { base, key } = options.base ? { base: options.base.replace(/\/+$/, ""), key: options.key ?? "" } : await config();
  const attempts = options.attempts ?? 4;
  for (let attempt = 0; ; attempt++) {
    let delay: number;
    try {
      const response = await fetch(`${base}${path}`, {
        method,
        headers: { "Content-Type": "application/json", "User-Agent": "agenthelix-sdk-ts", ...(key ? { Authorization: `Bearer ${key}` } : {}) },
        body: body === undefined ? undefined : JSON.stringify(body),
        signal: AbortSignal.timeout(options.timeoutMs ?? 120_000),
      });
      if (response.ok) return (options.stream ? response : await response.json()) as T;
      const error = await refusal(response);
      // A used-up daily quota resets at midnight: waiting and retrying would only hold the caller up.
      if (!RETRY.has(response.status) || error.code === "quota_exceeded" || attempt === attempts - 1) throw error;
      delay = wait(attempt, response.headers.get("Retry-After"));
    } catch (exc) {
      if (exc instanceof HelixError) throw exc;
      if (attempt === attempts - 1) throw new HelixError(0, `cannot reach the platform at ${base}: ${String(exc)}`);
      delay = wait(attempt, null);
    }
    await sleep(delay);
  }
}

export const enc = encodeURIComponent;

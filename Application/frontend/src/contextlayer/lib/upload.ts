/**
 * Multipart upload, with real progress.
 *
 * `fetch` cannot report upload progress — it exposes a download stream and
 * nothing on the way out — so this is the one place in the data layer that uses
 * `XMLHttpRequest`. A folder of documents is exactly where a progress bar stops
 * being decoration: without one, a 200 MB drop looks like a hung screen.
 *
 * Two rules the wizard depends on:
 *
 * * **A file that could not be read is named.** `uploadEach` returns one
 *   outcome per file so the Files step can list unreadable ones by name rather
 *   than reporting *"3 of 40 failed"*.
 * * **Limits are the server's.** Anything checked here is a courtesy message
 *   ahead of the round trip; the connector's real caps come from its
 *   capabilities and are enforced by `POST /uploads`.
 */
import {
  DEFAULT_TIMEOUT_MS,
  HelixError,
  buildUrl,
  correlationId,
  identityHeaders,
  type QueryParams,
} from './http'
import type { ObjectStoreRef } from './types'

// --------------------------------------------------------------------------
//  Progress
// --------------------------------------------------------------------------

export interface UploadProgress {
  loaded: number
  total: number
  /** 0–100, and 0 when the total is not yet known. */
  percent: number
  /** The file being sent, where the upload is one file per request. */
  file?: string | null
}

export interface UploadOptions {
  method?: 'POST' | 'PUT'
  params?: QueryParams
  headers?: Record<string, string>
  onProgress?: (progress: UploadProgress) => void
  signal?: AbortSignal
  timeoutMs?: number
}

function parseXhrBody(xhr: XMLHttpRequest): unknown {
  const text = xhr.responseText
  if (!text) return null
  const contentType = xhr.getResponseHeader('content-type') ?? ''
  if (contentType.includes('json') || text.trimStart().startsWith('{') || text.trimStart().startsWith('[')) {
    try {
      return JSON.parse(text) as unknown
    } catch {
      return { error: { code: 'transport.malformed_json', message: text.slice(0, 400) } }
    }
  }
  return text
}

/**
 * Send a `FormData` body and resolve with the parsed response.
 *
 * `Content-Type` is deliberately not set: the browser owns the multipart
 * boundary, and overriding it produces a body the server cannot split.
 */
export function apiUpload<T = unknown>(
  path: string,
  form: FormData,
  options: UploadOptions = {},
): Promise<T> {
  const {
    method = 'POST',
    params,
    headers: extraHeaders,
    onProgress,
    signal,
    timeoutMs = Math.max(DEFAULT_TIMEOUT_MS, 120_000),
  } = options

  const url = buildUrl(path, params)
  const correlation = correlationId()

  return new Promise<T>((resolve, reject) => {
    if (signal?.aborted) {
      reject(HelixError.fromTransport(new DOMException('Aborted', 'AbortError'), url, correlation))
      return
    }

    const xhr = new XMLHttpRequest()
    xhr.open(method, url, true)
    xhr.timeout = timeoutMs
    xhr.setRequestHeader('Accept', 'application/json')
    xhr.setRequestHeader('X-Correlation-Id', correlation)
    Object.entries({ ...identityHeaders(), ...(extraHeaders ?? {}) }).forEach(([key, value]) => {
      // Never set Content-Type here — see the note above.
      if (key.toLowerCase() === 'content-type') return
      xhr.setRequestHeader(key, value)
    })

    const onAbort = () => xhr.abort()
    signal?.addEventListener('abort', onAbort, { once: true })

    const finish = () => signal?.removeEventListener('abort', onAbort)

    if (onProgress) {
      xhr.upload.onprogress = (event) => {
        onProgress({
          loaded: event.loaded,
          total: event.lengthComputable ? event.total : 0,
          percent: event.lengthComputable && event.total > 0
            ? Math.round((event.loaded / event.total) * 100)
            : 0,
        })
      }
    }

    xhr.onload = () => {
      finish()
      const body = parseXhrBody(xhr)
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(body as T)
        return
      }
      reject(new HelixError(xhr.status, body, correlation))
    }

    xhr.onerror = () => {
      finish()
      reject(
        new HelixError(
          0,
          {
            error: {
              code: 'network.unreachable',
              message: 'The upload could not reach the Helix API.',
              reason_code: 'API_UNREACHABLE',
              remediation: `Check that helix-core is running and that ${url} is reachable from this browser.`,
            },
          },
          correlation,
        ),
      )
    }

    xhr.ontimeout = () => {
      finish()
      reject(
        new HelixError(
          0,
          {
            error: {
              code: 'transport.timeout',
              message: 'The upload did not complete in time.',
              reason_code: 'REQUEST_TIMEOUT',
              remediation: 'Retry with fewer files, or raise the upload timeout for this deployment.',
            },
          },
          correlation,
        ),
      )
    }

    xhr.onabort = () => {
      finish()
      reject(
        new HelixError(
          0,
          {
            error: {
              code: 'transport.aborted',
              message: 'The upload was cancelled.',
              reason_code: 'REQUEST_ABORTED',
              remediation: 'Nothing was stored. Start the upload again when you are ready.',
            },
          },
          correlation,
        ),
      )
    }

    xhr.send(form)
  })
}

// --------------------------------------------------------------------------
//  Files
// --------------------------------------------------------------------------

export interface UploadFilesOptions extends UploadOptions {
  /** Defaults to `/uploads`. */
  path?: string
  /** The multipart field name the endpoint reads. */
  fieldName?: string
  /** What the files are for, so the backend can scope the object prefix. */
  purpose?: string
  /** Extra multipart fields — a connection id, a thread id. */
  extra?: Record<string, string>
}

function toArray(files: File[] | FileList): File[] {
  return Array.isArray(files) ? files : Array.from(files)
}

function buildForm(files: File[], options: UploadFilesOptions): FormData {
  const form = new FormData()
  const field = options.fieldName ?? 'files'
  files.forEach((file) => form.append(field, file, file.name))
  if (options.purpose) form.append('purpose', options.purpose)
  Object.entries(options.extra ?? {}).forEach(([key, value]) => form.append(key, value))
  return form
}

/** Upload a batch in one request. Returns the object refs the backend stored. */
export async function uploadFiles(
  files: File[] | FileList,
  options: UploadFilesOptions = {},
): Promise<ObjectStoreRef[]> {
  const list = toArray(files)
  if (!list.length) return []
  const response = await apiUpload<ObjectStoreRef[] | { refs?: ObjectStoreRef[]; objects?: ObjectStoreRef[] }>(
    options.path ?? '/uploads',
    buildForm(list, options),
    options,
  )
  if (Array.isArray(response)) return response
  return response?.refs ?? response?.objects ?? []
}

export interface FileUploadOutcome {
  file: string
  size: number
  ok: boolean
  ref: ObjectStoreRef | null
  error: HelixError | null
}

/**
 * Upload one request per file, so a failure is attributable.
 *
 * The batch form is faster; this one is honest. Where the screen must list
 * unreadable files *by name* — the Files branch of the connection wizard — use
 * this and render the outcomes.
 */
export async function uploadEach(
  files: File[] | FileList,
  options: UploadFilesOptions & {
    onFileProgress?: (progress: UploadProgress) => void
    onFileDone?: (outcome: FileUploadOutcome, index: number) => void
  } = {},
): Promise<FileUploadOutcome[]> {
  const list = toArray(files)
  const outcomes: FileUploadOutcome[] = []
  const totalBytesAll = list.reduce((sum, file) => sum + file.size, 0)
  let sentBytes = 0

  for (let index = 0; index < list.length; index += 1) {
    const file = list[index]
    try {
      const refs = await uploadFiles([file], {
        ...options,
        onProgress: (progress) => {
          options.onFileProgress?.({ ...progress, file: file.name })
          options.onProgress?.({
            loaded: sentBytes + progress.loaded,
            total: totalBytesAll,
            percent: totalBytesAll > 0
              ? Math.round(((sentBytes + progress.loaded) / totalBytesAll) * 100)
              : 0,
            file: file.name,
          })
        },
      })
      const outcome: FileUploadOutcome = {
        file: file.name,
        size: file.size,
        ok: true,
        ref: refs[0] ?? null,
        error: null,
      }
      outcomes.push(outcome)
      options.onFileDone?.(outcome, index)
    } catch (cause) {
      const outcome: FileUploadOutcome = {
        file: file.name,
        size: file.size,
        ok: false,
        ref: null,
        error: HelixError.from(cause),
      }
      outcomes.push(outcome)
      options.onFileDone?.(outcome, index)
    }
    sentBytes += file.size
  }

  return outcomes
}

// --------------------------------------------------------------------------
//  Client-side pre-checks
// --------------------------------------------------------------------------

export interface FileLimits {
  /** Per-file ceiling in bytes. */
  maxBytes?: number
  /** Ceiling across the whole selection. */
  maxTotalBytes?: number
  maxCount?: number
  /** Accepted extensions, lower-case and dot-prefixed: `['.pdf', '.csv']`. */
  extensions?: string[]
}

export interface FileScreening {
  accepted: File[]
  rejected: Array<{ file: string; reason: string }>
}

/**
 * Screen a selection before sending it.
 *
 * This is a courtesy, not a control: the same limits are enforced by the
 * endpoint, and the limits themselves come from the connector's declared
 * capabilities rather than from anything decided here.
 */
export function screenFiles(files: File[] | FileList, limits: FileLimits = {}): FileScreening {
  const list = toArray(files)
  const accepted: File[] = []
  const rejected: Array<{ file: string; reason: string }> = []
  let runningTotal = 0

  for (const file of list) {
    const extension = file.name.includes('.')
      ? `.${file.name.split('.').pop()?.toLowerCase() ?? ''}`
      : ''

    if (limits.extensions?.length && !limits.extensions.includes(extension)) {
      rejected.push({
        file: file.name,
        reason: `This source accepts ${limits.extensions.join(', ')}.`,
      })
      continue
    }
    if (limits.maxBytes && file.size > limits.maxBytes) {
      rejected.push({ file: file.name, reason: `Larger than the ${limits.maxBytes} byte limit.` })
      continue
    }
    if (limits.maxCount && accepted.length >= limits.maxCount) {
      rejected.push({ file: file.name, reason: `Over the ${limits.maxCount} file limit.` })
      continue
    }
    if (limits.maxTotalBytes && runningTotal + file.size > limits.maxTotalBytes) {
      rejected.push({ file: file.name, reason: 'Over the total size limit for one upload.' })
      continue
    }
    runningTotal += file.size
    accepted.push(file)
  }

  return { accepted, rejected }
}

/** Total bytes in a selection, for a progress denominator. */
export function totalBytes(files: File[] | FileList): number {
  return toArray(files).reduce((sum, file) => sum + file.size, 0)
}

/**
 * Formatting.
 *
 * Presentation only — nothing here decides anything. Two constraints shape the
 * file:
 *
 * * **No locale or currency is assumed.** `Intl` is asked for the *viewer's*
 *   locale, and `money` takes an explicit currency code because a number
 *   rendered in the wrong currency is not a formatting bug, it is a wrong
 *   number. The POC's hardcoded rupee helper is deliberately not ported.
 * * **Nothing invents a value.** A null count renders as an em dash, never as
 *   `0`, because *we have no figure* and *the figure is zero* are different
 *   facts and the dashboard must not conflate them.
 */

// --------------------------------------------------------------------------
//  Class names
// --------------------------------------------------------------------------

export type ClassValue = string | number | false | null | undefined

/** Join class names, dropping falsy parts. */
export function cx(...parts: ClassValue[]): string {
  return parts.filter(Boolean).join(' ')
}

// --------------------------------------------------------------------------
//  Numbers
// --------------------------------------------------------------------------

/** The em dash the product uses for *no value*. Never a zero standing in for one. */
export const NONE = '—'

export function num(value: number | null | undefined, locale?: string): string {
  if (value === null || value === undefined || Number.isNaN(value)) return NONE
  return new Intl.NumberFormat(locale).format(value)
}

/** `12.4k`, `3.1M` — for a tile where the exact figure lives one click away. */
export function compact(value: number | null | undefined, locale?: string): string {
  if (value === null || value === undefined || Number.isNaN(value)) return NONE
  return new Intl.NumberFormat(locale, { notation: 'compact', maximumFractionDigits: 1 }).format(value)
}

/** A ratio in 0–1 as a percentage. Pass `fromPercent` when the API already scaled it. */
export function pct(
  value: number | null | undefined,
  options: { digits?: number; fromPercent?: boolean } = {},
): string {
  if (value === null || value === undefined || Number.isNaN(value)) return NONE
  const ratio = options.fromPercent ? value / 100 : value
  const digits = options.digits ?? 0
  return `${(ratio * 100).toFixed(digits)}%`
}

/** Requires the currency code — a figure in the wrong currency is a wrong figure. */
export function money(
  value: number | null | undefined,
  currency: string,
  locale?: string,
): string {
  if (value === null || value === undefined || Number.isNaN(value)) return NONE
  return new Intl.NumberFormat(locale, { style: 'currency', currency }).format(value)
}

const BYTE_UNITS = ['B', 'KB', 'MB', 'GB', 'TB', 'PB']

export function bytes(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return NONE
  if (value === 0) return '0 B'
  const exponent = Math.min(BYTE_UNITS.length - 1, Math.floor(Math.log(Math.abs(value)) / Math.log(1024)))
  const scaled = value / 1024 ** exponent
  return `${scaled.toFixed(exponent === 0 ? 0 : scaled >= 100 ? 0 : 1)} ${BYTE_UNITS[exponent]}`
}

/**
 * A token count, framed the way the product frames it: a few thousand tokens of
 * approved meaning, not the whole database.
 */
export function tokens(value: number | null | undefined, locale?: string): string {
  if (value === null || value === undefined || Number.isNaN(value)) return NONE
  return `${compact(value, locale)} tokens`
}

export function plural(count: number, singular: string, pluralForm?: string): string {
  return count === 1 ? singular : (pluralForm ?? `${singular}s`)
}

/** `a, b and c` in the viewer's locale. */
export function list(items: string[], locale?: string): string {
  if (!items.length) return NONE
  const formatter = new Intl.ListFormat(locale, { style: 'long', type: 'conjunction' })
  return formatter.format(items)
}

// --------------------------------------------------------------------------
//  Time
// --------------------------------------------------------------------------

function toDate(value: string | number | Date | null | undefined): Date | null {
  if (value === null || value === undefined || value === '') return null
  const date = value instanceof Date ? value : new Date(value)
  return Number.isNaN(date.getTime()) ? null : date
}

export function dateTime(value: string | number | Date | null | undefined, locale?: string): string {
  const date = toDate(value)
  if (!date) return NONE
  return new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeStyle: 'short' }).format(date)
}

export function dateOnly(value: string | number | Date | null | undefined, locale?: string): string {
  const date = toDate(value)
  if (!date) return NONE
  return new Intl.DateTimeFormat(locale, { dateStyle: 'medium' }).format(date)
}

export function timeOnly(value: string | number | Date | null | undefined, locale?: string): string {
  const date = toDate(value)
  if (!date) return NONE
  return new Intl.DateTimeFormat(locale, { timeStyle: 'medium' }).format(date)
}

const RELATIVE_STEPS: Array<[Intl.RelativeTimeFormatUnit, number]> = [
  ['second', 60],
  ['minute', 60],
  ['hour', 24],
  ['day', 7],
  ['week', 4.348],
  ['month', 12],
  ['year', Number.POSITIVE_INFINITY],
]

/**
 * `4 minutes ago`, `in 2 days`.
 *
 * The attention band orders by blast radius then age, so age is rendered
 * everywhere it is sorted on — a queue that shows *recency* and sorts on *age*
 * reads as broken even when it is right.
 */
export function ago(value: string | number | Date | null | undefined, locale?: string): string {
  const date = toDate(value)
  if (!date) return NONE
  const formatter = new Intl.RelativeTimeFormat(locale, { numeric: 'auto' })
  let delta = (date.getTime() - Date.now()) / 1000
  for (const [unit, span] of RELATIVE_STEPS) {
    if (Math.abs(delta) < span) return formatter.format(Math.round(delta), unit)
    delta /= span
  }
  return formatter.format(Math.round(delta), 'year')
}

/** `1h 04m`, `320ms` — an elapsed span, not a clock time. */
export function duration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || Number.isNaN(ms)) return NONE
  if (ms < 1000) return `${Math.round(ms)}ms`
  const seconds = Math.floor(ms / 1000)
  if (seconds < 60) return `${seconds}s`
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes}m ${String(seconds % 60).padStart(2, '0')}s`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours}h ${String(minutes % 60).padStart(2, '0')}m`
  const days = Math.floor(hours / 24)
  return `${days}d ${String(hours % 24).padStart(2, '0')}h`
}

export type SlaState = 'ok' | 'due' | 'breached' | 'none'

export interface AgeReading {
  ms: number | null
  label: string
  sla: SlaState
}

/** Age plus its SLA state, for a queue row that must show both. */
export function age(
  since: string | number | Date | null | undefined,
  dueAt?: string | number | Date | null,
): AgeReading {
  const start = toDate(since)
  if (!start) return { ms: null, label: NONE, sla: 'none' }
  const ms = Date.now() - start.getTime()
  const due = toDate(dueAt)
  let sla: SlaState = 'none'
  if (due) {
    const remaining = due.getTime() - Date.now()
    sla = remaining < 0 ? 'breached' : remaining < 24 * 3600 * 1000 ? 'due' : 'ok'
  }
  return { ms, label: ago(start), sla }
}

// --------------------------------------------------------------------------
//  Text and identifiers
// --------------------------------------------------------------------------

export function truncate(value: string | null | undefined, max = 80): string {
  if (!value) return ''
  return value.length <= max ? value : `${value.slice(0, Math.max(0, max - 1))}…`
}

/** `sha256:9f3c…21ab` — a digest a human can compare at a glance. */
export function digest(value: string | null | undefined, head = 6, tail = 4): string {
  if (!value) return NONE
  const [prefix, body] = value.includes(':') ? value.split(/:(.+)/) : ['', value]
  if (!body || body.length <= head + tail + 1) return value
  const short = `${body.slice(0, head)}…${body.slice(-tail)}`
  return prefix ? `${prefix}:${short}` : short
}

export function initials(name: string | null | undefined): string {
  if (!name) return '·'
  const parts = name.trim().split(/\s+/).filter(Boolean)
  if (!parts.length) return '·'
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase()
  return `${parts[0][0]}${parts[parts.length - 1][0]}`.toUpperCase()
}

/** The last segment of a dotted scope path, for a breadcrumb leaf. */
export function scopeLeaf(path: string | null | undefined): string {
  if (!path) return NONE
  const parts = path.split('.').filter(Boolean)
  return parts.length ? parts[parts.length - 1] : path
}

/** A scope path split for a breadcrumb, each crumb carrying its full prefix. */
export function scopeCrumbs(path: string | null | undefined): Array<{ label: string; path: string }> {
  if (!path) return []
  const parts = path.split('.').filter(Boolean)
  return parts.map((label, index) => ({ label, path: parts.slice(0, index + 1).join('.') }))
}

/** The leaf of a concept path, for a list that already shows the namespace. */
export function pathLeaf(path: string | null | undefined): string {
  if (!path) return NONE
  const parts = path.split('/').filter(Boolean)
  return parts.length ? parts[parts.length - 1] : path
}

/**
 * A machine key rendered for reading: `keep_distinct` → `Keep distinct`.
 * Applied to platform vocabulary only — never to tenant content, which is
 * shown exactly as the tenant wrote it.
 */
export function humanise(value: string | null | undefined): string {
  if (!value) return NONE
  const spaced = value.replace(/[._-]+/g, ' ').trim()
  if (!spaced) return NONE
  return spaced.charAt(0).toUpperCase() + spaced.slice(1)
}

/** A correlation or entry id, shortened for a footer line but still greppable. */
export function shortId(value: string | null | undefined, length = 8): string {
  if (!value) return NONE
  return value.length <= length ? value : value.slice(0, length)
}

// --------------------------------------------------------------------------
//  Attribution
// --------------------------------------------------------------------------

/**
 * `Maya (via Autopilot)`.
 *
 * An agent-executed change never renders as the agent alone or the person
 * alone: one hides who is accountable, the other hides what actually ran.
 * `<Attribution>` renders this; the string is here so a table cell can too.
 */
export function attribution(
  actor: { display_name?: string | null; kind?: string | null; agent?: string | null } | null | undefined,
): string {
  if (!actor) return NONE
  const name = actor.display_name?.trim()
  const agent = actor.agent?.trim()
  if (actor.kind === 'user_via_agent' || (name && agent)) {
    return `${name ?? 'Unknown user'} (via ${agent ?? 'agent'})`
  }
  if (name) return name
  if (agent) return agent
  return humanise(actor.kind ?? null)
}

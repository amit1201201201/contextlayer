/**
 * "When was this created", once, for every list that shows it.
 *
 * Four screens grew the same requirement at the same time — Context Connect,
 * Models, Lakes and Products all needed a created column, a newest-first
 * order and a filter on age. Written four times they would agree on the day
 * they were written and diverge on the first change: one page would call a
 * window "Last 7 days" and another "This week", and a reader moving between
 * them would have no way to know whether the two meant the same thing.
 *
 * The SERVER already returns these lists newest-first. This module is what the
 * screen uses to say so, and to narrow. It is deliberately not a sort: a list
 * that arrives ordered and is then re-sorted client-side is a list with two
 * opinions about order, and only one of them survives pagination.
 */

/** The windows offered by the filter, in the order they are shown. */
export const CREATED_WINDOWS = [
  { value: 'any', label: 'Any time' },
  { value: '24h', label: 'Last 24 hours' },
  { value: '7d', label: 'Last 7 days' },
  { value: '30d', label: 'Last 30 days' },
  { value: '90d', label: 'Last 90 days' },
  { value: '1y', label: 'Last 12 months' },
] as const

export type CreatedWindow = (typeof CREATED_WINDOWS)[number]['value']

const MS: Record<Exclude<CreatedWindow, 'any'>, number> = {
  '24h': 86_400_000,
  '7d': 7 * 86_400_000,
  '30d': 30 * 86_400_000,
  '90d': 90 * 86_400_000,
  '1y': 365 * 86_400_000,
}

/**
 * Whether a row falls inside the window.
 *
 * **A row with no timestamp is KEPT under "Any time" and dropped by every
 * narrower window.** Hiding it outright would make rows vanish from a page
 * whose filter says "Any time", and keeping it under "Last 24 hours" would
 * assert a creation date the row does not carry. Older rows in this product
 * genuinely predate the column.
 */
export function withinCreated(iso: string | null | undefined, win: CreatedWindow): boolean {
  if (win === 'any') return true
  if (!iso) return false
  const t = Date.parse(iso)
  if (Number.isNaN(t)) return false
  return Date.now() - t <= MS[win]
}

/** `26 Aug 2026` — the date a person would write, not an ISO string. */
export function createdDate(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '—'
  return d.toLocaleDateString(undefined, {
    day: 'numeric', month: 'short', year: 'numeric',
  })
}

/** `14:32` — shown under the date, because "which one did I just add" is a
 *  question about minutes on the day somebody adds three sources. */
export function createdTime(iso: string | null | undefined): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  return d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })
}

/** `just now`, `3h ago`, `12d ago` — for a cell that has room for one line. */
export function createdAgo(iso: string | null | undefined): string {
  if (!iso) return '—'
  const t = Date.parse(iso)
  if (Number.isNaN(t)) return '—'
  const s = Math.max(0, (Date.now() - t) / 1000)
  if (s < 90) return 'just now'
  if (s < 3600) return `${Math.round(s / 60)}m ago`
  if (s < 86_400) return `${Math.round(s / 3600)}h ago`
  if (s < 2_592_000) return `${Math.round(s / 86_400)}d ago`
  if (s < 31_536_000) return `${Math.round(s / 2_592_000)}mo ago`
  return `${Math.round(s / 31_536_000)}y ago`
}

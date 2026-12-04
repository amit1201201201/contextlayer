import { Info } from 'lucide-react'

type Evidence = {
  column?: string | null
  why?: string | null
  rule_label?: string | null
}

export function sharedClassificationReasons(objects: any[] | undefined): Set<string> {
  const rows = objects ?? []
  if (rows.length < 2) return new Set<string>()

  const counts = new Map<string, number>()
  rows.forEach((object: any) => {
    const seen = new Set<string>()
    ;(object.evidence ?? []).forEach((item: Evidence) => {
      const reason = item.why?.trim()
      if (!reason || seen.has(reason)) return
      seen.add(reason)
      counts.set(reason, (counts.get(reason) ?? 0) + 1)
    })
  })

  return new Set(
    [...counts.entries()].filter(([, count]) => count === rows.length).map(([reason]) => reason),
  )
}

/** Keep primary UI copy operational; retain the full explanation in a tooltip. */
export function conciseClassificationReason(reason: string): string {
  const text = reason.trim().replace(/\s+/g, ' ')
  if (/no (active )?classification rules/i.test(text)) {
    return 'No active classification rules apply.'
  }
  if (/rule .+ was skipped:/i.test(text)) {
    return 'A classification rule was skipped.'
  }

  const firstSentence = text.match(/^.*?[.!?](?:\s|$)/)?.[0]?.trim() ?? text
  return firstSentence.length <= 96 ? firstSentence : `${firstSentence.slice(0, 93).trimEnd()}…`
}

export function ClassificationStatus({ reasons }: { reasons: Set<string> }) {
  if (!reasons.size) return null

  return (
    <div
      className="mb-3 flex items-start gap-2 rounded-lg border border-ink-900/[0.07] bg-ink-50/60 px-3 py-2 text-[11.5px] text-ink-600"
      role="status"
    >
      <Info size={14} className="mt-px shrink-0 text-ink-400" aria-hidden />
      <div className="min-w-0">
        <span className="mr-1.5 font-semibold text-ink-700">Classification status</span>
        {[...reasons].slice(0, 2).map((reason) => (
          <span key={reason} className="mr-1" title={reason}>
            {conciseClassificationReason(reason)}
          </span>
        ))}
        {reasons.size > 2 && (
          <span title={[...reasons].slice(2).join('\n')}>+{reasons.size - 2} more</span>
        )}
      </div>
    </div>
  )
}

export function ClassificationWhy({
  evidence,
  shared,
}: {
  evidence?: Evidence[]
  shared?: Set<string>
}) {
  const grouped = new Map<string, { columns: string[]; label?: string | null }>()

  ;(evidence ?? []).forEach((item) => {
    const reason = item.why?.trim()
    if (!reason || shared?.has(reason)) return
    const current = grouped.get(reason) ?? { columns: [], label: item.rule_label }
    if (item.column && !current.columns.includes(item.column)) current.columns.push(item.column)
    if (!current.label && item.rule_label) current.label = item.rule_label
    grouped.set(reason, current)
  })

  if (!grouped.size) return <span className="text-ink-300">—</span>

  return (
    <ul className="space-y-1">
      {[...grouped.entries()].slice(0, 3).map(([reason, item]) => (
        <li key={reason} className="truncate" title={reason}>
          <span className="font-medium text-ink-700">
            {item.label || conciseClassificationReason(reason)}
          </span>
          {item.columns.length > 0 && (
            <span className="ml-1 text-ink-400">
              · {item.columns.slice(0, 2).join(', ')}
              {item.columns.length > 2 ? ` +${item.columns.length - 2}` : ''}
            </span>
          )}
        </li>
      ))}
      {grouped.size > 3 && <li className="text-ink-300">+{grouped.size - 3} more</li>}
    </ul>
  )
}

export const CLASSIFICATION_HELP =
  'Suggestions come from tenant classification rules and require steward review in Atlas.'

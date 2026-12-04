/**
 * The sentence behind a citation, read without leaving the queue.
 *
 * Every proposal cites passage ids. Until this existed, a reviewer deciding one
 * either navigated to the document — losing their place, their scroll and their
 * filters — or accepted the claim without reading its evidence. The second is
 * what actually happens, because it is one click cheaper, and a review queue
 * where the evidence is one click away is a queue that gets cleared rather than
 * read.
 *
 * Three things it insists on showing, each because omitting it would make the
 * card evidence that misleads:
 *
 * - **The heading path.** "Dental treatment unless arising from an accident" is
 *   a covered benefit or an exclusion depending entirely on whether it sits
 *   under "4.2 Exclusions". A quote without its heading can mean the opposite
 *   of itself.
 * - **The OCR warning**, on the card and not in a log. A reader is entitled to
 *   know the sentence they are about to trust came off a scan.
 * - **Where it sits** — the third of forty, not merely that it exists.
 */
import { useEffect, useState } from 'react'
import { AlertTriangle, FileText, Loader2, ScanText } from 'lucide-react'

import { api } from '../lib/api'
import { cx } from './ui'

type Props = {
  lakeId: string
  passageId: string
  productId?: string
  /** Rendered above the quote — usually the attribute the citation supports. */
  label?: string
}

export function PassageEvidence({ lakeId, passageId, productId, label }: Props) {
  const [data, setData] = useState<any>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    setData(null)
    setError(null)
    api
      .passage(lakeId, passageId, productId)
      .then((d) => !cancelled && setData(d))
      // The message is SHOWN, not swallowed. An unresolvable citation is a real
      // finding about the proposal — it usually means the passage belongs to
      // another product's layer or its document was re-ingested — and a card
      // that silently rendered nothing would let the reviewer read the absence
      // as "no evidence was offered".
      .catch((e) => !cancelled && setError(e?.message || 'Could not load this passage.'))
    return () => {
      cancelled = true
    }
  }, [lakeId, passageId, productId])

  if (error) {
    return (
      <div className="rounded-lg border border-warn/30 bg-warn/5 p-3 text-xs text-ink-600">
        <div className="mb-1 flex items-center gap-1.5 font-medium text-warn">
          <AlertTriangle size={12} />
          This citation does not resolve
        </div>
        {error}
      </div>
    )
  }

  if (!data) {
    return (
      <div className="flex items-center gap-2 rounded-lg border border-ink-900/[0.08] bg-paper p-3 text-xs text-ink-400">
        <Loader2 size={12} className="animate-spin" />
        Loading the evidence…
      </div>
    )
  }

  const p = data.passage
  const pages =
    p.page_from == null
      ? null
      : p.page_from === p.page_to
        ? `p${p.page_from}`
        : `p${p.page_from}–${p.page_to}`

  return (
    <div className="rounded-lg border border-ink-900/[0.08] bg-paper p-3">
      {label && (
        <div className="mb-1.5 text-[11px] font-medium text-ink-500">{label}</div>
      )}

      <div className="mb-2 flex flex-wrap items-center gap-2 font-mono text-[10px] text-ink-400">
        <span className="flex items-center gap-1 text-ink-500">
          <FileText size={10} />
          {data.document?.title || 'document'}
        </span>
        {pages && <span>{pages}</span>}
        {data.position?.of ? (
          <span>
            {data.position.at} of {data.position.of}
          </span>
        ) : null}
        {p.kind !== 'prose' && <span className="text-brand-600">{p.kind}</span>}
        {!p.embedded && (
          <span className="text-ink-300" title="Not embedded — findable by keyword only">
            unindexed
          </span>
        )}
      </div>

      {/* The heading path, above the quote, because it is what makes the quote
          mean what it means. */}
      {p.heading_path?.length > 0 && (
        <div className="mb-1.5 font-mono text-[10px] text-ink-400">
          {p.heading_path.join(' › ')}
        </div>
      )}

      <blockquote
        className={cx(
          'border-l-2 border-brand-500/30 pl-3 text-[13px] leading-relaxed text-ink-700',
        )}
      >
        {p.text}
      </blockquote>

      {data.transcription_note && (
        <div className="mt-2 flex items-start gap-1.5 text-[11px] text-warn">
          <ScanText size={11} className="mt-px shrink-0" />
          {data.transcription_note}
        </div>
      )}
    </div>
  )
}

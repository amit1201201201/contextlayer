import { useMemo, useState } from 'react'
import { AlertTriangle, ScanText, Sparkles, Table2 } from 'lucide-react'
import { api, useApi } from '../../lib/api'
import { cx, ErrorNote, Skeleton } from '../../components/ui'

/**
 * The evidence layer, made visible.
 *
 * A document used to render as one wall of extracted text. That is what it was
 * stored as, and it hid three things a steward needs to see:
 *
 * · **Where a passage sits.** A citation that says "the policy PDF" is not one.
 *   Every passage here shows its section and its page, because that is what a
 *   Gateway answer will quote.
 * · **How the text was obtained.** OCR carries transcription risk that a text
 *   layer does not, and it varies WITHIN a document — a scanned annexure bound
 *   into a digital policy differs page by page. Passages read by OCR are marked.
 * · **Whether it is searchable yet.** An un-embedded passage cannot be found by
 *   meaning, and "why did search miss this?" should be answerable on the screen
 *   rather than in a log.
 *
 * The heading path is the panel's organising device rather than decoration: it
 * is the thing that stops a clause under *4.2 Exclusions* being read as a
 * statement of coverage.
 */
export function PassagePanel({
  lakeId,
  conceptId,
}: {
  lakeId: string
  conceptId: string
}) {
  const { data, error, loading } = useApi<any>(
    () => api.conceptPassages(lakeId, conceptId),
    [lakeId, conceptId],
  )
  const [selected, setSelected] = useState<string | null>(null)

  const passages: any[] = data?.passages ?? []
  const summary = data?.summary

  /** Consecutive passages sharing a section are shown under one heading. */
  const groups = useMemo(() => {
    const out: { section: string | null; items: any[] }[] = []
    for (const p of passages) {
      const last = out[out.length - 1]
      if (last && last.section === p.section) last.items.push(p)
      else out.push({ section: p.section, items: [p] })
    }
    return out
  }, [passages])

  if (loading && !data) {
    return (
      <div className="space-y-3 p-5">
        <Skeleton className="h-4 w-40" />
        <Skeleton className="h-20 w-full" />
        <Skeleton className="h-20 w-full" />
      </div>
    )
  }
  if (error) return <div className="p-5"><ErrorNote error={error} /></div>

  if (!passages.length) {
    return (
      <div className="p-6">
        <p className="text-[12.5px] leading-relaxed text-ink-500">
          {data?.empty_reason ?? 'This concept has no stored passages.'}
        </p>
      </div>
    )
  }

  return (
    <div className="flex h-full flex-col">
      {/* ---- What this document is, at a glance -------------------------- */}
      <div className="sticky top-0 z-10 border-b border-ink-900/[0.06] bg-paper-50/95 px-5 py-2.5 backdrop-blur">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-500">
            Passages
          </span>
          <span className="font-mono text-[11px] text-ink-500">{summary.count}</span>
          {summary.page_from != null && (
            <span className="text-[11px] text-ink-400">
              pages {summary.page_from}–{summary.page_to}
            </span>
          )}
          <span className="text-[11px] text-ink-400">
            {summary.tokens.toLocaleString()} tokens
          </span>

          {summary.used_ocr && (
            <span
              className="chip chip-dark !border-warn/30 !bg-warn/[0.08] !text-warn"
              title={`Read by OCR: ${summary.ocr_extractions.join(', ')}. Transcription risk is higher than a text layer.`}
            >
              <ScanText size={11} />
              OCR
            </span>
          )}

          {/* Embedding coverage, with its CONSEQUENCE rather than just a ratio.
              "0 of 14 embedded" tells a steward a number; it does not tell them
              that the document is findable by keyword only, which is the thing
              they would act on. */}
          <span
            className={cx(
              'ml-auto flex items-center gap-1.5 text-[11px]',
              summary.embedded === summary.count && summary.count > 0
                ? 'text-ok'
                : 'text-warn',
            )}
            title={
              summary.embedded === summary.count && summary.count > 0
                ? 'Every passage can be found by meaning as well as by keyword.'
                : 'Passages without an embedding are findable by KEYWORD ONLY. A question '
                  + 'phrased in different words from the text will not reach them.'
            }
          >
            <Sparkles size={11} />
            {summary.embedded} of {summary.count} embedded
            {summary.embedded < summary.count && (
              <span className="text-ink-400">· keyword-only</span>
            )}
          </span>
        </div>
      </div>

      {/* ---- The passages ------------------------------------------------ */}
      <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
        {groups.map((group, gi) => (
          <section key={`${group.section}-${gi}`} className="mb-6">
            {group.section && (
              <h4 className="sticky top-0 mb-2 bg-paper-50/95 py-1 text-[11.5px] font-bold text-ink-800 backdrop-blur">
                {group.section}
              </h4>
            )}
            <div className="space-y-2">
              {group.items.map((p: any) => {
                const isOpen = selected === p.id
                const pages =
                  p.page_from == null
                    ? null
                    : p.page_from === p.page_to
                      ? `p${p.page_from}`
                      : `p${p.page_from}–${p.page_to}`
                return (
                  <article
                    key={p.id}
                    onClick={() => setSelected(isOpen ? null : p.id)}
                    className={cx(
                      'cursor-pointer rounded-lg border p-3 transition-colors duration-150',
                      isOpen
                        ? 'border-brand-500/40 bg-brand-50'
                        : 'border-ink-900/[0.08] bg-paper hover:border-ink-900/20',
                    )}
                  >
                    <div className="mb-1.5 flex flex-wrap items-center gap-2 font-mono text-[10px] text-ink-400">
                      <span className="font-semibold text-ink-500">#{p.ordinal}</span>
                      {pages && <span>{pages}</span>}
                      {p.kind !== 'prose' && (
                        <span className="flex items-center gap-1 text-brand-600">
                          {p.kind === 'table' && <Table2 size={10} />}
                          {p.kind}
                        </span>
                      )}
                      <span>{p.token_count} tok</span>
                      {p.extraction?.includes('ocr') && (
                        <span className="flex items-center gap-1 text-warn" title="Read by OCR">
                          <ScanText size={10} />
                          ocr
                        </span>
                      )}
                      {!p.embedded && (
                        <span className="text-ink-300" title="Not yet embedded — findable by keyword only">
                          not embedded
                        </span>
                      )}
                    </div>

                    <p
                      className={cx(
                        'text-[12.5px] leading-relaxed text-ink-700',
                        // Collapsed by default: a 900-token passage would push
                        // every other passage off the screen, and the panel's
                        // job is to let somebody scan the whole document.
                        !isOpen && 'line-clamp-3',
                        p.kind === 'table' && 'font-mono text-[11.5px]',
                      )}
                    >
                      {p.text}
                    </p>

                    {isOpen && p.heading_path?.length > 1 && (
                      <p className="mt-2 border-t border-ink-900/[0.06] pt-2 font-mono text-[10px] text-ink-400">
                        {p.heading_path.join(' › ')}
                      </p>
                    )}

                    {isOpen && p.kind === 'table' && (
                      <p className="mt-2 flex items-start gap-1.5 text-[11px] leading-snug text-ink-500">
                        <AlertTriangle size={11} className="mt-px shrink-0 text-warn" />
                        Kept whole regardless of length. A table split in two leaves one
                        half of the numbers without the header row that gives them meaning.
                      </p>
                    )}
                  </article>
                )
              })}
            </div>
          </section>
        ))}
      </div>
    </div>
  )
}

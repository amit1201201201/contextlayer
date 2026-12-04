import { useMemo, useState } from 'react'
import {
  AlertTriangle,
  Columns2,
  Download,
  FileSpreadsheet,
  FileText,
  Hash,
  Layers,
  ScanLine,
  Search,
  Sparkles,
  X,
} from 'lucide-react'

import { API_BASE, api, useApi } from '../lib/api'
import { ObjectMark } from './BrandMark'
import { Chip, ErrorNote, Loading, cx } from './ui'

/**
 * The document viewer.
 *
 * **Built around the comparison, not around the file.** A viewer that shows
 * only the PDF is a PDF reader; a viewer that shows only our parse asks a
 * reviewer to confirm our work with our work. The job on this screen is
 * *"does this passage say what the source says?"* — so the default is both,
 * side by side, and clicking a passage scrolls the original to its page.
 *
 * **Every passage carries the locator it was found at**, and the locator is
 * whatever the format actually has: a page for a PDF, a section for a `.docx`
 * (pagination is a property of whatever opens it, not of the file), a sheet for
 * a spreadsheet. Inventing a page number for a Word document would be a
 * citation that cannot be followed.
 *
 * **Extraction method is shown per passage, not per document.** A scanned
 * annexure bound into a digital policy differs page by page, and OCR risk is
 * not uniform across one file. A document-level "OCR: yes" badge would flatten
 * exactly the distinction a reviewer needs.
 */

type Mode = 'split' | 'original' | 'extraction'

const KIND_ICON: Record<string, typeof FileText> = {
  pdf: FileText,
  docx: FileText,
  xlsx: FileSpreadsheet,
  csv: FileSpreadsheet,
}

/** Browsers render PDF natively and nothing else. Saying so beats a blank frame. */
function rendersInline(name: string): boolean {
  return name.toLowerCase().endsWith('.pdf')
}

export function DocumentViewer({
  lakeId,
  conceptId,
  title,
  onClose,
}: {
  lakeId: string
  conceptId: string
  title?: string
  onClose?: () => void
}) {
  const [mode, setMode] = useState<Mode>('split')
  const [page, setPage] = useState<number | null>(null)
  const [q, setQ] = useState('')
  const [active, setActive] = useState<string | null>(null)

  // The editor read is the by-id fetch that already exists — a second
  // near-identical endpoint would be one more thing to keep in step.
  const detail = useApi<any>(() => api.conceptEditor(lakeId, conceptId), [lakeId, conceptId])
  const { data, error, loading } = useApi<any>(
    () => api.conceptPassages(lakeId, conceptId),
    [lakeId, conceptId],
  )

  const passages: any[] = data?.passages ?? []
  const meta = detail.data?.concept ?? detail.data ?? {}
  const fileName = String(meta.title ?? title ?? 'document')
  const fileUrl = `${API_BASE}/lakes/${lakeId}/concepts/${conceptId}/file`
  const inline = rendersInline(fileName)

  /** Pages, in order, each with the section that opens it — the rail. */
  const pages = useMemo(() => {
    const m = new Map<number, { page: number; section: string | null; count: number }>()
    passages.forEach((p) => {
      const n = p.page_from
      if (typeof n !== 'number') return
      const e = m.get(n) ?? { page: n, section: p.section ?? null, count: 0 }
      e.count += 1
      m.set(n, e)
    })
    return [...m.values()].sort((a, b) => a.page - b.page)
  }, [passages])

  /** Sections, for a format that has no pages. */
  const sections = useMemo(() => {
    const seen = new Set<string>()
    const out: string[] = []
    passages.forEach((p) => {
      const s = p.section
      if (s && !seen.has(s)) {
        seen.add(s)
        out.push(s)
      }
    })
    return out
  }, [passages])

  const filtered = useMemo(() => {
    const needle = q.trim().toLowerCase()
    return passages.filter((p) => {
      if (page !== null && p.page_from !== page) return false
      if (!needle) return true
      return (
        String(p.text ?? '').toLowerCase().includes(needle) ||
        String(p.section ?? '').toLowerCase().includes(needle)
      )
    })
  }, [passages, page, q])

  const ocr = passages.filter((p) => String(p.extraction?.method ?? '').includes('ocr'))
  const unembedded = passages.filter((p) => !p.embedded)
  const Icon = KIND_ICON[fileName.split('.').pop()?.toLowerCase() ?? ''] ?? FileText

  return (
    <div className="flex h-full min-h-0 flex-col">
      {/* ---- header ---- */}
      <header className="flex flex-wrap items-center gap-3 border-b border-ink-900/[0.07] px-4 py-3">
        <ObjectMark kind="Document" size={32} label="" />
        <div className="min-w-0">
          <div className="truncate text-[13.5px] font-semibold text-ink-900">{fileName}</div>
          <div className="flex items-center gap-2 text-[10.5px] text-ink-400">
            <span>{passages.length} passages</span>
            {pages.length > 0 && <span>· {pages.length} pages</span>}
          </div>
        </div>

        <div className="ml-auto flex flex-wrap items-center gap-2">
          <div className="flex items-center overflow-hidden rounded-lg border border-ink-900/[0.12]">
            {(['split', 'original', 'extraction'] as Mode[]).map((m) => (
              <button
                key={m}
                type="button"
                onClick={() => setMode(m)}
                title={
                  m === 'split'
                    ? 'Original beside what we read from it — the comparison a reviewer is actually making'
                    : m === 'original'
                      ? 'The file as it was delivered'
                      : 'Only what the platform extracted'
                }
                className={cx(
                  'px-2.5 py-1.5 text-[11.5px] font-medium transition',
                  // `#D04A02`, not the `#FF5100` mark orange. Our own rule is
                  // that the bright orange carries a solid fill only at 13px
                  // semibold or larger — at 11.5px this control would sit
                  // below the contrast the fill was cleared for.
                  mode === m
                    ? 'bg-brand-500 text-white'
                    : 'text-ink-600 hover:bg-ink-900/[0.04]',
                )}
              >
                {m === 'split' ? (
                  <span className="inline-flex items-center gap-1">
                    <Columns2 size={11} /> Both
                  </span>
                ) : m === 'original' ? (
                  'Original'
                ) : (
                  'Extraction'
                )}
              </button>
            ))}
          </div>
          <a
            href={`${fileUrl}?download=true`}
            className="inline-flex items-center gap-1.5 rounded-lg border border-ink-900/[0.14] px-2.5 py-1.5 text-[11.5px] text-ink-700 transition hover:border-brand-500 hover:text-brand-600"
          >
            <Download size={12} /> Download
          </a>
          {onClose && (
            <button onClick={onClose} className="btn btn-ghost !p-1.5" aria-label="Close">
              <X size={16} />
            </button>
          )}
        </div>
      </header>

      {error && <div className="p-4"><ErrorNote error={error} /></div>}
      {loading && <div className="p-4"><Loading rows={4} /></div>}

      {data && (
        <div className="flex min-h-0 flex-1">
          {/* ---- the rail ---- */}
          <nav
            className="w-[168px] shrink-0 overflow-y-auto border-r border-ink-900/[0.07] bg-paper-50 py-2"
            aria-label="Pages"
          >
            <button
              type="button"
              onClick={() => setPage(null)}
              className={cx(
                'relative mx-2 mb-1 block w-[calc(100%-16px)] rounded-lg px-2.5 py-1.5 text-left text-[11.5px] transition',
                page === null ? 'bg-paper font-medium text-ink-900 shadow-sm' : 'text-ink-500 hover:bg-paper/70',
              )}
            >
              {page === null && <span className="doc-rail-mark" aria-hidden />}
              All {pages.length > 0 ? 'pages' : 'sections'}
            </button>

            {pages.length > 0
              ? pages.map((p) => (
                  <button
                    key={p.page}
                    type="button"
                    onClick={() => setPage(p.page)}
                    className={cx(
                      'relative mx-2 mb-1 block w-[calc(100%-16px)] rounded-lg px-2.5 py-2 text-left transition',
                      page === p.page
                        ? 'bg-paper shadow-sm'
                        : 'hover:bg-paper/70',
                    )}
                  >
                    {page === p.page && <span className="doc-rail-mark" aria-hidden />}
                    <div className="flex items-center gap-1.5">
                      <Hash size={9} className="text-ink-300" />
                      <span
                        className={cx(
                          'text-[11px] font-semibold tabular-nums',
                          page === p.page ? 'text-link' : 'text-ink-600',
                        )}
                      >
                        {p.page}
                      </span>
                      <span className="ml-auto text-[9.5px] text-ink-300">{p.count}</span>
                    </div>
                    {p.section && (
                      <div className="mt-0.5 line-clamp-2 text-[10px] leading-snug text-ink-500">
                        {p.section}
                      </div>
                    )}
                  </button>
                ))
              : sections.slice(0, 40).map((s) => (
                  <div
                    key={s}
                    className="mx-2 mb-1 rounded-lg px-2.5 py-1.5 text-[10.5px] leading-snug text-ink-500"
                  >
                    {s}
                  </div>
                ))}

            {pages.length === 0 && sections.length === 0 && (
              <p className="px-3 py-2 text-[10.5px] leading-snug text-ink-400">
                No page or section locators — this format carries none.
              </p>
            )}
          </nav>

          {/* ---- original ---- */}
          {mode !== 'extraction' && (
            <div className={cx('min-w-0 border-r border-ink-900/[0.07]', mode === 'split' ? 'flex-1' : 'flex-[2]')}>
              {inline ? (
                <iframe
                  title={`${fileName} — original`}
                  src={`${fileUrl}#page=${page ?? 1}&view=FitH`}
                  className="h-full w-full bg-ink-900/[0.03]"
                />
              ) : (
                <div className="grid h-full place-items-center p-6">
                  <div className="max-w-[38ch] text-center">
                    <Icon size={26} className="mx-auto text-ink-300" />
                    <div className="mt-2 text-[12.5px] font-semibold text-ink-800">
                      Browsers render PDF, and nothing else
                    </div>
                    <p className="mt-1.5 text-[11.5px] leading-relaxed text-ink-500">
                      This is a {fileName.split('.').pop()?.toUpperCase()}. Rather than show
                      you an empty frame, here is the honest position: download it to see the
                      original, and read what we extracted beside it.
                    </p>
                    <a
                      href={`${fileUrl}?download=true`}
                      className="btn btn-brand mt-3 !px-3.5 !py-2 !text-[12px]"
                    >
                      <Download size={12} /> Download the original
                    </a>
                  </div>
                </div>
              )}
            </div>
          )}

          {/* ---- extraction ---- */}
          {mode !== 'original' && (
            <div className={cx('flex min-w-0 flex-col', mode === 'split' ? 'flex-1' : 'flex-[2]')}>
              <div className="flex items-center gap-2 border-b border-ink-900/[0.06] px-3 py-2">
                <Search size={12} className="shrink-0 text-ink-400" />
                <input
                  value={q}
                  onChange={(e) => setQ(e.target.value)}
                  placeholder="Find in what we read…"
                  className="min-w-0 flex-1 bg-transparent text-[12px] outline-none placeholder:text-ink-300"
                />
                <span className="text-[10.5px] tabular-nums text-ink-400">
                  {filtered.length}/{passages.length}
                </span>
              </div>

              <div className="min-h-0 flex-1 overflow-y-auto px-3 py-2">
                {filtered.map((p) => {
                  const isOcr = String(p.extraction?.method ?? '').includes('ocr')
                  return (
                    <article
                      key={p.id}
                      onClick={() => {
                        setActive(p.id)
                        if (typeof p.page_from === 'number') setPage(p.page_from)
                      }}
                      className={cx(
                        'mb-2 cursor-pointer rounded-xl border p-3 transition',
                        active === p.id
                          ? 'border-pwc-logo-bright bg-pwc-logo-bright/[0.04]'
                          : 'border-ink-900/[0.07] hover:border-ink-900/[0.16]',
                      )}
                    >
                      <div className="flex flex-wrap items-center gap-1.5">
                        {typeof p.page_from === 'number' && (
                          <span className="rounded bg-ink-900/[0.05] px-1.5 py-0.5 text-[9.5px] font-semibold tabular-nums text-ink-600">
                            p.{p.page_from}
                            {p.page_to && p.page_to !== p.page_from ? `–${p.page_to}` : ''}
                          </span>
                        )}
                        {p.section && (
                          <span className="truncate text-[10.5px] font-medium text-ink-600">
                            {p.section}
                          </span>
                        )}
                        {isOcr && (
                          <span
                            title="Read by OCR. Transcription risk is real and is not uniform across a document."
                            className="inline-flex items-center gap-1 rounded bg-warn/10 px-1.5 py-0.5 text-[9.5px] font-medium text-warn"
                          >
                            <ScanLine size={9} /> OCR
                          </span>
                        )}
                        {!p.embedded && (
                          <span
                            title="Not embedded — a question phrased differently will not find this."
                            className="ml-auto inline-flex items-center gap-1 text-[9.5px] text-ink-400"
                          >
                            <Sparkles size={9} /> not indexed
                          </span>
                        )}
                      </div>
                      <p className="mt-1.5 whitespace-pre-wrap text-[11.5px] leading-relaxed text-ink-700">
                        {p.text}
                      </p>
                    </article>
                  )
                })}

                {filtered.length === 0 && (
                  <p className="px-1 py-6 text-center text-[11.5px] text-ink-400">
                    {q ? 'Nothing in the extraction matches that.' : 'No passages on this page.'}
                  </p>
                )}
              </div>

              {/* The two facts a reviewer needs about the WHOLE document. */}
              {(ocr.length > 0 || unembedded.length > 0) && (
                <div className="flex flex-wrap items-center gap-2 border-t border-ink-900/[0.06] px-3 py-2">
                  {ocr.length > 0 && (
                    <Chip variant="hollow">
                      <AlertTriangle size={10} className="mr-1 inline text-warn" />
                      {ocr.length} passage{ocr.length === 1 ? '' : 's'} read by OCR
                    </Chip>
                  )}
                  {unembedded.length > 0 && (
                    <Chip variant="hollow">{unembedded.length} not indexed</Chip>
                  )}
                </div>
              )}
            </div>
          )}

          {/* ---- metadata ---- */}
          {mode !== 'split' && (
            <aside className="w-[232px] shrink-0 overflow-y-auto border-l border-ink-900/[0.07] bg-paper-50 p-3.5">
              <Meta label="Type" value={fileName.split('.').pop()?.toUpperCase()} />
              <Meta label="Passages" value={String(passages.length)} />
              <Meta label="Pages" value={pages.length ? String(pages.length) : '—'} />
              <Meta label="Sensitivity" value={meta.sensitivity} />
              <Meta label="Lifecycle" value={meta.lifecycle} />
              {meta.description && (
                <div className="mt-3">
                  <div className="text-[9.5px] font-semibold uppercase tracking-[0.1em] text-ink-400">
                    Description
                  </div>
                  <p className="mt-1 text-[11px] leading-relaxed text-ink-600">
                    {meta.description}
                  </p>
                </div>
              )}
              <div className="mt-3 flex items-start gap-1.5 text-[10px] leading-snug text-ink-400">
                <Layers size={10} className="mt-0.5 shrink-0" />
                Passages are in reading order, which is not always page order — a sidebar on
                page 3 can belong after the body of page 4.
              </div>
            </aside>
          )}
        </div>
      )}
    </div>
  )
}

function Meta({ label, value }: { label: string; value?: string | null }) {
  if (!value) return null
  return (
    <div className="mb-2.5">
      <div className="text-[9.5px] font-semibold uppercase tracking-[0.1em] text-ink-400">
        {label}
      </div>
      <div className="mt-0.5 text-[12px] text-ink-800">{value}</div>
    </div>
  )
}

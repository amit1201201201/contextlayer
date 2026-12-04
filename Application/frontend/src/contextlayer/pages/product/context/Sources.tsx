import { useEffect, useMemo, useRef, useState } from 'react'
import { FileSpreadsheet, FileText, FileUp, Loader2, Play, RefreshCw, Trash2, X } from 'lucide-react'
import { cx } from '../../../components/ui'
import { api } from '../../../lib/api'

/**
 * What is being read, and the two things you can do with it.
 *
 * Left panel of the Studio: choose documents, look inside one before you commit
 * to it, then either author from them or push the approved registry into the
 * repository and the graph.
 *
 * **The viewer is not a convenience.** These documents become access policy. A
 * steward who cannot see what is inside a file before nine agents read it is
 * approving artifacts extracted from something they never opened — and the first
 * time that matters is when a refusal cites a sentence nobody recognises.
 */

const ICON: Record<string, typeof FileText> = {
  pdf: FileText, txt: FileText, md: FileText, docx: FileText,
  xlsx: FileSpreadsheet, xls: FileSpreadsheet, csv: FileSpreadsheet,
}

function extOf(name: string) {
  return name.split('.').pop()?.toLowerCase() ?? ''
}

//: Used only until the server answers, and only so the picker is never empty.
//: The authoritative list is `GET /connections/uploads/accepted`, which is the
//: converter's own — see the comment on the `accept` attribute below.
const FALLBACK_ACCEPT = ['.pdf', '.docx', '.pptx', '.xlsx', '.xls', '.txt', '.md', '.csv']

export function Sources({
  files, setFiles, onAuthor, onSync, onClear, clearing, artifacts = 0,
  busy, syncing, disabled, unpublished = 0,
}: {
  files: File[]
  setFiles: (f: File[]) => void
  onAuthor: () => void
  onSync: () => void
  /** Close every live artifact, so a new document can be read from a clean
   *  layer. Absent means the caller does not offer it. */
  onClear?: () => void
  clearing?: boolean
  /** How many live artifacts there are. Nothing to clear means no button. */
  artifacts?: number
  /** Approved artifacts not yet written to the repository. */
  unpublished?: number
  busy: boolean
  syncing: boolean
  disabled?: boolean
}) {
  // WHAT THE PARSER CAN ACTUALLY READ, from the parser.
  //
  // Falls back to the old literal list if the call fails, because a picker
  // that accepts nothing is worse than one that accepts too little.
  const [accepted, setAccepted] = useState<string[]>(FALLBACK_ACCEPT)
  useEffect(() => {
    let dead = false
    api.acceptedUploads()
      .then((r) => {
        if (!dead && Array.isArray(r?.extensions) && r.extensions.length) {
          setAccepted(r.extensions)
        }
      })
      .catch(() => { /* keep the fallback */ })
    return () => { dead = true }
  }, [])

  // The caption names the formats people look for and counts the rest, rather
  // than printing twenty-two extensions into a 10px line.
  const caption = useMemo(() => {
    const headline = ['.pdf', '.docx', '.pptx', '.xlsx', '.txt']
      .filter((e) => accepted.includes(e))
      .map((e) => e.slice(1).toUpperCase())
    const rest = accepted.length - headline.length
    return rest > 0 ? `${headline.join(', ')} and ${rest} more` : headline.join(', ')
  }, [accepted])

  const picker = useRef<HTMLInputElement>(null)
  const [preview, setPreview] = useState<File | null>(null)

  return (
    <div className="flex h-full flex-col gap-3">
      <div
        className={cx(
          'rounded-xl border border-dashed p-4 text-center transition-colors',
          busy ? 'border-ink-900/10 bg-ink-50/40' : 'border-ink-900/20 hover:border-brand-500/50',
        )}
        onDragOver={(e) => e.preventDefault()}
        onDrop={(e) => {
          e.preventDefault()
          if (!busy) setFiles([...files, ...Array.from(e.dataTransfer.files)])
        }}
      >
        <FileUp size={18} className="mx-auto mb-1.5 text-ink-400" />
        <p className="text-[12px] text-ink-700">
          Drop documents, or{' '}
          <button
            type="button"
            className="font-semibold text-brand-600 underline-offset-2 hover:underline"
            onClick={() => picker.current?.click()}
            disabled={busy}
          >
            choose files
          </button>
        </p>
        <p className="mt-0.5 text-[10.5px] text-ink-500" title={accepted.join(' ')}>
          {caption}
        </p>
        <input
          ref={picker}
          type="file"
          multiple
          hidden
          // ASKED OF THE SERVER, not restated here. This was a literal seven
          // extensions against the twenty-two the converter implements, so a
          // PowerPoint deck, an HTML export, a scanned image and an `.eml`
          // were all readable and none of them were selectable.
          accept={accepted.join(',')}
          onChange={(e) => {
            setFiles([...files, ...Array.from(e.target.files ?? [])])
            e.target.value = ''
          }}
        />
      </div>

      {files.length > 0 && (
        <ul className="space-y-1">
          {files.map((f, i) => {
            const Icon = ICON[extOf(f.name)] ?? FileText
            return (
              <li
                key={`${f.name}-${i}`}
                className={cx(
                  'group flex items-center gap-2 rounded-lg border px-2 py-1.5 text-[11.5px]',
                  preview === f
                    ? 'border-brand-500/45 bg-brand-50'
                    : 'border-ink-900/10 bg-white hover:border-ink-900/20',
                )}
              >
                <Icon size={13} className="shrink-0 text-ink-500" />
                <button
                  type="button"
                  className="min-w-0 flex-1 truncate text-left text-ink-800"
                  onClick={() => setPreview(preview === f ? null : f)}
                  title="Look inside before it is read"
                >
                  {f.name}
                </button>
                <span className="shrink-0 text-[10px] tabular-nums text-ink-400">
                  {Math.max(1, Math.round(f.size / 1024))} KB
                </span>
                {!busy && (
                  <button
                    type="button"
                    aria-label={`Remove ${f.name}`}
                    className="shrink-0 text-ink-300 opacity-0 transition-opacity hover:text-rose-600 group-hover:opacity-100"
                    onClick={() => {
                      setFiles(files.filter((x) => x !== f))
                      if (preview === f) setPreview(null)
                    }}
                  >
                    <Trash2 size={12} />
                  </button>
                )}
              </li>
            )
          })}
        </ul>
      )}

      {preview && <Viewer file={preview} onClose={() => setPreview(null)} />}

      <div className="mt-auto space-y-2 pt-1">
        <button
          type="button"
          onClick={onAuthor}
          disabled={busy || !files.length || disabled}
          className="btn btn-brand flex w-full items-center justify-center gap-2 !rounded-lg !px-3 !py-2 !text-[12.5px] disabled:opacity-40"
        >
          {busy ? <Loader2 size={13} className="animate-spin" /> : <Play size={13} />}
          {busy ? 'Reading…' : `Author from ${files.length || 0} document(s)`}
        </button>

        <button
          type="button"
          onClick={onSync}
          disabled={syncing || busy || disabled}
          className="flex w-full items-center justify-center gap-2 rounded-lg border border-ink-900/15 bg-white px-3 py-2 text-[12.5px] font-semibold text-ink-800 transition-colors hover:border-ink-900/30 disabled:opacity-40"
          title="Write every approved artifact into the repository and the graph, then recompile"
        >
          {syncing ? <Loader2 size={13} className="animate-spin" /> : <RefreshCw size={13} />}
          {/* THE FIRST PUBLISH IS NOT A RE-SYNC. Calling it one reads as a
              refresh of something already there, so the step that actually puts
              approved policy in the Atlas looked optional. */}
          {syncing
            ? 'Publishing…'
            : unpublished > 0
              ? `Publish ${unpublished} approved artifact(s)`
              : 'Re-sync product'}
        </button>

        {/* CLEAR, AND ONLY WHEN THERE IS SOMETHING TO CLEAR.
            `supersede` retires an old artifact only when a new one makes the
            same claim, so authoring a DIFFERENT document adds to the layer
            rather than replacing it — and a product accumulates the findings of
            every document ever dropped on it. This is how a steward says
            "forget those, read this instead".
            Quiet, and last: it is the destructive one on this panel, and it
            should not sit at the same weight as the two acts that build. */}
        {onClear && artifacts > 0 && (
          <button
            type="button"
            onClick={onClear}
            disabled={!!clearing || busy || syncing}
            className="w-full rounded-lg px-3 py-1.5 text-[11.5px] font-medium text-ink-500 transition-colors hover:bg-paper-100 hover:text-danger disabled:opacity-40"
          >
            {clearing ? 'Clearing…' : `Clear ${artifacts} artifact(s)`}
          </button>
        )}
      </div>
    </div>
  )
}

/**
 * Look inside a file, in the browser, before it is uploaded.
 *
 * PDFs render in the built-in viewer through a blob URL. Text renders as text.
 * Anything binary says so rather than showing mojibake — a viewer that displays
 * a DOCX as garbage teaches people to stop trusting it, and then they stop
 * looking at all.
 */
function Viewer({ file, onClose }: { file: File; onClose: () => void }) {
  const [text, setText] = useState<string | null>(null)
  const [url, setUrl] = useState<string | null>(null)
  const ext = extOf(file.name)

  useEffect(() => {
    let dead = false
    if (ext === 'pdf') {
      const u = URL.createObjectURL(file)
      setUrl(u)
      // Revoked on unmount: a blob URL kept alive per preview pins the whole
      // file in memory, and a steward browsing ten policies would pin ten.
      return () => { dead = true; URL.revokeObjectURL(u) }
    }
    if (['txt', 'md', 'csv'].includes(ext)) {
      void file.text().then((t) => { if (!dead) setText(t.slice(0, 20_000)) })
    }
    return () => { dead = true }
  }, [file, ext])

  return (
    <div className="overflow-hidden rounded-xl border border-ink-900/12 bg-white">
      <div className="flex items-center gap-2 border-b border-ink-900/8 bg-ink-50/60 px-2.5 py-1.5">
        <span className="min-w-0 flex-1 truncate text-[11px] font-medium text-ink-700">
          {file.name}
        </span>
        <button
          type="button"
          aria-label="Close preview"
          className="text-ink-400 hover:text-ink-700"
          onClick={onClose}
        >
          <X size={13} />
        </button>
      </div>
      {ext === 'pdf' && url && (
        <object data={url} type="application/pdf" className="h-[260px] w-full">
          <p className="p-3 text-[11.5px] text-ink-600">
            This browser will not display the PDF inline. It will still be read
            by the agents.
          </p>
        </object>
      )}
      {text !== null && (
        <pre className="max-h-[260px] overflow-auto whitespace-pre-wrap p-2.5 font-mono text-[10.5px] leading-relaxed text-ink-700">
          {text}
        </pre>
      )}
      {ext !== 'pdf' && text === null && (
        <p className="p-3 text-[11.5px] text-ink-600">
          {file.name.split('.').pop()?.toUpperCase()} files are converted on the
          server. The extracted passages appear beside each artifact once the run
          finishes.
        </p>
      )}
    </div>
  )
}

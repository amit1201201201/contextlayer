import { useCallback, useEffect, useState } from 'react'
import * as Dialog from '@radix-ui/react-dialog'
import {
  AlertCircle, ChevronDown, Loader2, Pencil, Plus, Search, Trash2, X,
} from 'lucide-react'
import { cx } from '../../components/ui'
import { apiDelete, apiGet, apiPost, apiPut, HelixError } from '../../lib/http'
import { PageHeader } from './Layout'

/**
 * Help & Support.
 *
 * READING IS FOR EVERYONE SIGNED IN; EDITING IS THE OPERATOR'S. AgentCore gates
 * both halves on the same `add_faq` permission, so a developer who cannot edit
 * the FAQ cannot read it either — a help page nobody who needs help can open.
 * Here the list is open to any session and the Add/Edit/Delete controls are the
 * only operator-gated part, so a 403 on a write never blocks a read.
 *
 * An entry tagged `platform` is true of both products and shows on every tab;
 * one tagged for a product shows only there.
 */

const BASE = '/platform/v1/help'
type Scope = 'platform' | 'agentcore' | 'helix'

interface Question {
  id: string
  app: Scope
  question: string
  answer: string
  sort_order: number
}

function message(err: unknown): string {
  const e = HelixError.from(err)
  if (e.status === 401) return 'Your session has expired. Sign in again.'
  if (e.status === 403) return 'Editing Help & Support is restricted to the platform operator.'
  return e.message || 'The control plane refused that.'
}

const TONE: Record<Scope, string> = {
  platform: 'border-c-border text-c-muted-fg',
  agentcore: 'border-blue-500/40 text-blue-400',
  helix: 'border-emerald-500/40 text-emerald-500',
}

export function Help() {
  const [rows, setRows] = useState<Question[]>([])
  const [tab, setTab] = useState<'all' | 'agentcore' | 'helix'>('all')
  const [query, setQuery] = useState('')
  const [open, setOpen] = useState<string | null>(null)
  const [editing, setEditing] = useState<Question | 'new' | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      setRows(
        await apiGet<Question[]>('', tab === 'all' ? undefined : { app: tab }, {
          base: BASE,
        }),
      )
      setError(null)
    } catch (e) {
      setError(message(e))
    } finally {
      setLoading(false)
    }
  }, [tab])

  useEffect(() => {
    void load()
  }, [load])

  async function remove(q: Question) {
    // No confirm dialog for a FAQ entry: it is one row of text, an operator
    // wrote it, and it can be typed again. A confirm on everything trains
    // people to click through the ones that matter.
    try {
      await apiDelete(`/${q.id}`, { base: BASE })
      await load()
    } catch (e) {
      setError(message(e))
    }
  }

  const needle = query.trim().toLowerCase()
  const visible = needle
    ? rows.filter(
        (r) =>
          r.question.toLowerCase().includes(needle) ||
          r.answer.toLowerCase().includes(needle),
      )
    : rows

  return (
    <>
      <PageHeader
        title="Help & Support"
        subtitle="How this console works, for both products. Entries tagged platform apply to each of them."
        actions={
          <button
            onClick={() => setEditing('new')}
            className="inline-flex items-center gap-1.5 rounded-md bg-c-brand px-3 py-2 text-[13px] font-semibold text-white hover:opacity-90"
          >
            <Plus size={14} /> Add entry
          </button>
        }
      />

      {error && (
        <div className="mb-5 flex items-start gap-2.5 rounded-md border border-c-danger/30 bg-c-danger/[0.08] px-3 py-2.5">
          <AlertCircle size={15} className="mt-px shrink-0 text-c-danger" />
          <p className="text-[12.5px] text-c-fg">{error}</p>
        </div>
      )}

      <div className="mb-4 flex flex-wrap items-center gap-3">
        <div className="inline-flex overflow-hidden rounded-md border border-c-border">
          {(['all', 'agentcore', 'helix'] as const).map((t) => (
            <button
              key={t}
              onClick={() => setTab(t)}
              className={cx(
                'px-4 py-2 text-[13px] font-medium transition-colors',
                tab === t ? 'bg-c-accent text-c-accent-fg' : 'text-c-muted-fg hover:bg-c-muted',
              )}
            >
              {t === 'agentcore' ? 'Agent Fabric' : t === 'helix' ? 'Context Helix' : 'All'}
            </button>
          ))}
        </div>

        <label className="relative ml-auto">
          <Search size={14} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-c-muted-fg" />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search questions and answers…"
            className="w-[280px] rounded-md border border-c-border bg-c-card py-2 pl-8 pr-3 text-[13px] text-c-fg placeholder:text-c-placeholder focus:border-c-ring focus:outline-none"
          />
        </label>
      </div>

      {loading ? (
        <span className="flex items-center gap-2 text-[13px] text-c-muted-fg">
          <Loader2 size={13} className="animate-spin" /> Loading…
        </span>
      ) : visible.length === 0 ? (
        <div className="rounded-md border border-dashed border-c-border px-4 py-10 text-center text-[13px] text-c-muted-fg">
          {rows.length === 0
            ? 'No entries yet. Add the first one.'
            : 'Nothing matches that search.'}
        </div>
      ) : (
        <div className="divide-y divide-c-border overflow-hidden rounded-md border border-c-border">
          {visible.map((q) => (
            <div key={q.id}>
              <div className="flex items-start gap-3 px-4 py-3">
                <button
                  onClick={() => setOpen(open === q.id ? null : q.id)}
                  className="flex flex-1 items-start gap-2.5 text-left"
                >
                  <ChevronDown
                    size={15}
                    className={cx(
                      'mt-0.5 shrink-0 text-c-muted-fg transition-transform',
                      open === q.id && 'rotate-180',
                    )}
                  />
                  <span className="text-[13.5px] font-medium">{q.question}</span>
                </button>
                <span
                  className={cx(
                    'shrink-0 rounded-full border px-2 py-0.5 text-[11px] capitalize',
                    TONE[q.app],
                  )}
                >
                  {q.app}
                </span>
                <button
                  onClick={() => setEditing(q)}
                  aria-label="Edit"
                  className="shrink-0 rounded p-1 text-c-muted-fg hover:bg-c-muted hover:text-c-fg"
                >
                  <Pencil size={14} />
                </button>
                <button
                  onClick={() => void remove(q)}
                  aria-label="Delete"
                  className="shrink-0 rounded p-1 text-c-muted-fg hover:bg-c-muted hover:text-c-danger"
                >
                  <Trash2 size={14} />
                </button>
              </div>
              {open === q.id && (
                <p className="whitespace-pre-wrap px-4 pb-4 pl-[42px] text-[13px] leading-relaxed text-c-muted-fg">
                  {q.answer}
                </p>
              )}
            </div>
          ))}
        </div>
      )}

      <p className="mt-3 text-[12px] text-c-muted-fg">
        {loading ? '' : `${visible.length} of ${rows.length} entries`}
      </p>

      {editing && (
        <EditQuestion
          entry={editing === 'new' ? null : editing}
          onClose={() => setEditing(null)}
          onDone={() => {
            setEditing(null)
            void load()
          }}
        />
      )}
    </>
  )
}

// --------------------------------------------------------------------------

function EditQuestion({
  entry,
  onClose,
  onDone,
}: {
  entry: Question | null
  onClose: () => void
  onDone: () => void
}) {
  const [app, setApp] = useState<Scope>(entry?.app ?? 'platform')
  const [question, setQuestion] = useState(entry?.question ?? '')
  const [answer, setAnswer] = useState(entry?.answer ?? '')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function submit() {
    setBusy(true)
    setError(null)
    const body = {
      app,
      question: question.trim(),
      answer: answer.trim(),
      sort_order: entry?.sort_order ?? 0,
    }
    try {
      if (entry) await apiPut(`/${entry.id}`, body, { base: BASE })
      else await apiPost('', body, { base: BASE })
      onDone()
    } catch (e) {
      setError(message(e))
    } finally {
      setBusy(false)
    }
  }

  const ready = question.trim().length > 0 && answer.trim().length > 0

  return (
    <Dialog.Root open onOpenChange={(o) => !o && onClose()}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-40 bg-black/50" />
        <Dialog.Content data-console-dialog className="fixed left-1/2 top-1/2 z-50 max-h-[88vh] w-[92vw] max-w-[560px] -translate-x-1/2 -translate-y-1/2 overflow-y-auto rounded-lg border border-c-border bg-c-card p-5 shadow-xl">
          <div className="mb-4 flex items-start justify-between gap-4">
            <Dialog.Title className="text-[16px] font-semibold">
              {entry ? 'Edit entry' : 'Add entry'}
            </Dialog.Title>
            <Dialog.Close className="rounded p-1 text-c-muted-fg hover:bg-c-muted">
              <X size={16} />
            </Dialog.Close>
          </div>

          {error && (
            <div className="mb-4 flex items-start gap-2.5 rounded-md border border-c-danger/30 bg-c-danger/[0.08] px-3 py-2.5">
              <AlertCircle size={15} className="mt-px shrink-0 text-c-danger" />
              <p className="text-[12.5px]">{error}</p>
            </div>
          )}

          <label className="mb-1.5 block text-[12px] font-medium">Applies to</label>
          <div className="mb-4 inline-flex overflow-hidden rounded-md border border-c-border">
            {(['platform', 'agentcore', 'helix'] as const).map((a) => (
              <button
                key={a}
                onClick={() => setApp(a)}
                className={cx(
                  'px-3 py-1.5 text-[12.5px] font-medium',
                  app === a ? 'bg-c-accent text-c-accent-fg' : 'text-c-muted-fg hover:bg-c-muted',
                )}
              >
                {a === 'agentcore' ? 'Agent Fabric' : a === 'helix' ? 'Context Helix' : 'Platform'}
              </button>
            ))}
          </div>
          <p className="mb-4 text-[11.5px] text-c-muted-fg">
            {app === 'platform'
              ? 'Shown on every tab.'
              : `Shown only on the ${app} tab.`}
          </p>

          <label className="mb-1.5 block text-[12px] font-medium">
            Question <span className="text-c-danger">*</span>
          </label>
          <input
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            placeholder="How do I…?"
            className="mb-4 w-full rounded-md border border-c-border bg-c-bg px-3 py-2 text-[13px] text-c-fg placeholder:text-c-placeholder focus:border-c-ring focus:outline-none"
          />

          <label className="mb-1.5 block text-[12px] font-medium">
            Answer <span className="text-c-danger">*</span>
          </label>
          <textarea
            value={answer}
            onChange={(e) => setAnswer(e.target.value)}
            rows={6}
            placeholder="The answer, in plain language."
            className="mb-5 w-full rounded-md border border-c-border bg-c-bg px-3 py-2 text-[13px] text-c-fg placeholder:text-c-placeholder focus:border-c-ring focus:outline-none"
          />

          <div className="flex justify-end gap-2">
            <button
              onClick={onClose}
              className="rounded-md border border-c-border px-3 py-2 text-[13px] hover:bg-c-muted"
            >
              Cancel
            </button>
            <button
              onClick={submit}
              disabled={!ready || busy}
              className="inline-flex items-center gap-1.5 rounded-md bg-c-brand px-3 py-2 text-[13px] font-semibold text-white hover:opacity-90 disabled:opacity-50"
            >
              {busy && <Loader2 size={13} className="animate-spin" />} Save
            </button>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  )
}

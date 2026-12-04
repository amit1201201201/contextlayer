import { useMemo, useState } from 'react'
import {
  CheckCheck,
  FileText,
  Loader2,
  Pencil,
  Quote,
  RotateCcw,
  Sparkles,
  Trash2,
  X,
} from 'lucide-react'

import { api, type HelixError } from '../../lib/api'
import { Badge, Chip, ErrorNote, cx } from '../../components/ui'
import { ObjectMark } from '../../components/BrandMark'

/**
 * Draft governed objects from documents — reviewed as a PACK, not a checklist.
 *
 * The review model here is the whole point, and it is the opposite of a
 * per-item queue. A formulary and two protocols legitimately yield sixty-odd
 * proposals; asking a domain expert to tick sixty boxes to confirm what is
 * already right is not review, it is attrition, and it ends with someone
 * clicking "select all" without reading — the worst of both worlds.
 *
 * So the burden is inverted: **everything is IN, and the reviewer's job is to
 * find what is wrong.** They read the pack the way they would read the policy
 * it came from — grouped by kind, each line carrying the sentence it was
 * lifted from — then strike the bad ones, fix the clumsy ones, and accept the
 * rest in one act. Striking a whole kind is one click, because "the entities
 * are noise but the rules are good" is a real and common verdict.
 *
 * This is safe to do in bulk *because of what accepting means*: every object
 * lands as a `draft`, applied to nothing. The per-item scrutiny lives where it
 * belongs — on the concept itself, where a reading is recorded against THAT
 * text.
 */

const KIND_LABEL: Record<string, string> = {
  glossary_term: 'Glossary Term',
  business_rule: 'Business Rule',
  metric: 'Metric',
  entity: 'Entity',
}

/** Read in the order a person would write a spec: words, then rules, then
 *  measures, then the things they talk about. */
const KIND_ORDER = ['glossary_term', 'business_rule', 'metric', 'entity'] as const

const KIND_PLURAL: Record<string, string> = {
  glossary_term: 'Glossary terms',
  business_rule: 'Business rules',
  metric: 'Metrics',
  entity: 'Entities',
}

interface Draft {
  kind: string
  title: string
  quote: string
  definition?: string | null
  obligation?: string | null
  authority?: string | null
  unit?: string | null
  document_title?: string
  document_path?: string
  passage_id?: string
  /** The heading the quoted sentence sits under, and where in the file. A rule
   *  drafted from a clause headed "Exclusions" means the opposite of the same
   *  words headed "Coverage", so the reviewer has to be shown which. */
  section?: string
  page_from?: number | null
  page_to?: number | null
}

/** "§4.2 Exclusions · p. 12" — as much provenance as fits on one line. */
function whereFrom(d: Draft): string {
  const pages =
    d.page_from == null
      ? ''
      : d.page_to && d.page_to !== d.page_from
        ? `pp. ${d.page_from}–${d.page_to}`
        : `p. ${d.page_from}`
  return [d.section, pages].filter(Boolean).join(' · ')
}

/** The one line of prose a draft carries besides its title. */
const bodyOf = (d: Draft) => d.obligation || d.definition || ''

export function DraftFromDocuments({
  lakeId,
  productId,
  onClose,
  onCreated,
}: {
  lakeId: string
  productId?: string
  onClose: () => void
  onCreated?: () => void
}) {
  const [phase, setPhase] = useState<'idle' | 'reading' | 'review' | 'creating' | 'done'>('idle')
  const [drafts, setDrafts] = useState<Draft[]>([])
  /** Struck out by the reviewer. Everything not in here is accepted. */
  const [struck, setStruck] = useState<Set<number>>(new Set())
  const [editing, setEditing] = useState<number | null>(null)
  const [editTitle, setEditTitle] = useState('')
  const [editBody, setEditBody] = useState('')
  const [meta, setMeta] = useState<any>(null)
  const [error, setError] = useState<HelixError | null>(null)
  const [created, setCreated] = useState(0)

  async function read() {
    setPhase('reading')
    setError(null)
    try {
      const r = await api.draftFromDocuments(lakeId, { product_id: productId })
      setDrafts(r.drafts ?? [])
      setMeta(r)
      setStruck(new Set())
      setPhase('review')
    } catch (e) {
      setError(e as HelixError)
      setPhase('idle')
    }
  }

  async function accept() {
    setPhase('creating')
    setError(null)
    try {
      const keep = drafts.filter((_, i) => !struck.has(i))
      const r = await api.acceptDrafts(lakeId, { drafts: keep, product_id: productId })
      setCreated((r.created ?? []).length)
      setPhase('done')
      onCreated?.()
    } catch (e) {
      setError(e as HelixError)
      setPhase('review')
    }
  }

  const groups = useMemo(
    () =>
      KIND_ORDER.map((kind) => ({
        kind,
        items: drafts
          .map((d, i) => ({ d, i }))
          .filter((x) => x.d.kind === kind),
      })).filter((g) => g.items.length > 0),
    [drafts],
  )

  const kept = drafts.length - struck.size

  function strikeAll(indices: number[], on: boolean) {
    setStruck((s) => {
      const n = new Set(s)
      indices.forEach((i) => (on ? n.add(i) : n.delete(i)))
      return n
    })
  }

  function beginEdit(i: number) {
    setEditing(i)
    setEditTitle(drafts[i].title)
    setEditBody(bodyOf(drafts[i]))
  }

  function saveEdit() {
    if (editing === null) return
    const i = editing
    setDrafts((ds) =>
      ds.map((d, j) => {
        if (j !== i) return d
        const title = editTitle.trim() || d.title
        const body = editBody.trim()
        // Write the corrected prose back to whichever field this kind carries,
        // so the edit survives into the concept exactly as typed.
        return d.kind === 'business_rule'
          ? { ...d, title, obligation: body }
          : { ...d, title, definition: body }
      }),
    )
    setEditing(null)
  }

  return (
    <div className="fixed inset-0 z-50 flex justify-end">
      <div className="absolute inset-0 bg-ink-900/25 backdrop-blur-[2px]" onClick={onClose} />
      <aside className="relative flex h-full w-full max-w-[760px] flex-col overflow-hidden border-l border-ink-900/10 bg-paper shadow-overlay">
        <header className="flex items-center gap-2 border-b border-ink-900/[0.07] px-5 py-4">
          <Sparkles size={16} className="text-brand-600" />
          <div className="min-w-0">
            <div className="text-[14px] font-semibold text-ink-900">Draft from documents</div>
            <div className="text-[11px] text-ink-500">
              The model reads your files and drafts the pack — you strike what is wrong and keep the rest.
            </div>
          </div>
          <button onClick={onClose} className="btn btn-ghost ml-auto !p-1.5">
            <X size={16} />
          </button>
        </header>

        <div className="flex-1 overflow-y-auto px-5 py-4">
          {error && <ErrorNote error={error} />}

          {phase === 'idle' && (
            <div className="rounded-2xl border border-ink-900/[0.08] bg-paper p-5 text-center">
              <FileText size={26} className="mx-auto text-ink-300" />
              <p className="mx-auto mt-2 max-w-[46ch] text-[12.5px] leading-relaxed text-ink-600">
                Reads the documents connected to this lake — policy PDFs, Word protocols, Excel
                formularies — and drafts the glossary terms, business rules, metrics and entities
                they state, each with the exact sentence it came from.
              </p>
              <button
                onClick={read}
                className="btn-brand mt-4 rounded-lg px-4 py-2 text-[12.5px] font-semibold"
              >
                <Sparkles size={14} className="mr-1.5 inline" /> Read the documents
              </button>
              <p className="mt-2 text-[10.5px] text-ink-400">
                Uses your chosen model. To add files, connect them under Catalogue → Connections
                (a Files source), then discover.
              </p>
            </div>
          )}

          {phase === 'reading' && (
            <div className="flex items-center gap-2 px-1 py-10 text-[12.5px] text-ink-500">
              <Loader2 size={15} className="animate-spin text-brand-600" />
              Reading the documents and drafting the pack — this makes model calls, so it takes a moment…
            </div>
          )}

          {(phase === 'review' || phase === 'creating') && (
            <>
              <div className="mb-4 flex flex-wrap items-center gap-2 text-[11.5px] text-ink-500">
                <Chip variant="hollow">{meta?.documents_read ?? 0} document(s)</Chip>
                {/* READ, AND OF HOW MANY.
                  * This said "N passage(s)" and meant "N existed" — while the
                  * reader cut every document at 200 and sent whichever came
                  * first. One number could not distinguish "the corpus fitted"
                  * from "most of it was never opened", so the screen reported
                  * the same thing in both cases. */}
                <Chip variant="hollow">
                  {meta?.passages_sent ?? meta?.passages_read ?? 0} of{' '}
                  {meta?.passages_read ?? 0} passage(s) read
                </Chip>
                {meta?.coverage?.strategy && (
                  <Chip variant="hollow">
                    {meta.coverage.strategy === 'pageindex'
                      ? 'sections ranked by the model'
                      : meta.coverage.strategy === 'structural'
                        ? 'breadth over each outline'
                        : meta.coverage.strategy === 'whole'
                          ? 'read in full'
                          : meta.coverage.strategy}
                  </Chip>
                )}
                {(meta?.discarded ?? 0) > 0 && (
                  <Chip variant="hollow">{meta.discarded} un-cited, dropped</Chip>
                )}
                {(meta?.degraded_batches ?? 0) > 0 && (
                  <Chip variant="hollow">{meta.degraded_batches} batch(es) unread</Chip>
                )}
              </div>

              {/* A DOCUMENT THAT CONTRIBUTED NOTHING IS NOT A DETAIL.
                * It is categorically worse than a trimmed one and used to be
                * indistinguishable from it. Named, so the person deciding
                * whether this pack is complete can see which policy was never
                * opened. */}
              {(meta?.coverage?.documents_unread ?? 0) > 0 && (
                <div className="mb-4 rounded-xl border border-warn/30 bg-warn/[0.06] px-4 py-3">
                  <p className="text-[12px] font-semibold text-ink-900">
                    {meta.coverage.documents_unread} document(s) were not read
                  </p>
                  <p className="mt-1 text-[11.5px] leading-relaxed text-ink-600">
                    {(meta.coverage.unread_sample ?? []).join(', ')} contributed nothing to
                    these drafts. Nothing below reflects what they say.
                  </p>
                </div>
              )}

              {drafts.length === 0 && (
                <p className="rounded-xl border border-ink-900/[0.08] bg-paper px-4 py-3 text-[12px] text-ink-500">
                  {meta?.note ??
                    'Nothing to draft — the documents may hold no extractable definitions, or none are connected yet.'}
                </p>
              )}

              <div className="space-y-6">
                {groups.map((g) => {
                  const idx = g.items.map((x) => x.i)
                  const allStruck = idx.every((i) => struck.has(i))
                  const liveCount = idx.filter((i) => !struck.has(i)).length
                  return (
                    <section key={g.kind}>
                      <div className="mb-2 flex items-center gap-2 border-b border-ink-900/[0.07] pb-1.5">
                        <ObjectMark
                          kind={KIND_LABEL[g.kind] ?? 'Entity'}
                          size={14}
                          variant="bare"
                          label=""
                        />
                        <h3 className="text-[12.5px] font-semibold text-ink-900">
                          {KIND_PLURAL[g.kind] ?? g.kind}
                        </h3>
                        <span className="text-[11px] text-ink-400">
                          {liveCount === g.items.length
                            ? g.items.length
                            : `${liveCount} of ${g.items.length}`}
                        </span>
                        {/* "The entities are noise but the rules are good" is a
                            real verdict, and it should cost one click. */}
                        <button
                          type="button"
                          onClick={() => strikeAll(idx, !allStruck)}
                          className="ml-auto text-[11px] text-ink-500 underline-offset-2 hover:text-ink-900 hover:underline"
                        >
                          {allStruck ? 'Restore all' : 'Strike all'}
                        </button>
                      </div>

                      <div className="space-y-1.5">
                        {g.items.map(({ d, i }) => {
                          const out = struck.has(i)
                          const isEditing = editing === i
                          return (
                            <div
                              key={i}
                              className={cx(
                                'rounded-lg border px-3 py-2 transition',
                                out
                                  ? 'border-ink-900/[0.06] bg-ink-900/[0.015] opacity-55'
                                  : 'border-ink-900/[0.08] hover:border-ink-900/[0.16]',
                              )}
                            >
                              {isEditing ? (
                                <div className="space-y-2">
                                  <input
                                    value={editTitle}
                                    onChange={(e) => setEditTitle(e.target.value)}
                                    className="w-full rounded-md border border-brand-500 px-2 py-1 text-[12.5px] font-semibold outline-none"
                                    placeholder="Title"
                                  />
                                  <textarea
                                    value={editBody}
                                    onChange={(e) => setEditBody(e.target.value)}
                                    rows={3}
                                    className="w-full rounded-md border border-brand-500 px-2 py-1 text-[11.5px] leading-relaxed outline-none"
                                    placeholder={
                                      d.kind === 'business_rule'
                                        ? 'What the rule obliges'
                                        : 'The definition'
                                    }
                                  />
                                  <div className="flex items-center gap-2">
                                    <button
                                      onClick={saveEdit}
                                      className="btn-brand rounded-md px-2.5 py-1 text-[11.5px] font-semibold"
                                    >
                                      Save my wording
                                    </button>
                                    <button
                                      onClick={() => setEditing(null)}
                                      className="rounded-md border border-ink-900/[0.14] px-2.5 py-1 text-[11.5px] text-ink-600"
                                    >
                                      Cancel
                                    </button>
                                    <span className="text-[10.5px] text-ink-400">
                                      The citation below is unchanged — it is what the document said.
                                    </span>
                                  </div>
                                </div>
                              ) : (
                                <>
                                  <div className="flex items-start gap-2">
                                    <span
                                      className={cx(
                                        'min-w-0 flex-1 text-[12.5px] font-semibold leading-snug',
                                        out
                                          ? 'text-ink-400 line-through'
                                          : 'text-ink-900',
                                      )}
                                    >
                                      {d.title}
                                    </span>
                                    {out ? (
                                      <button
                                        type="button"
                                        onClick={() => strikeAll([i], false)}
                                        title="Put it back"
                                        className="shrink-0 rounded p-1 text-ink-400 hover:bg-ink-900/[0.05] hover:text-ink-700"
                                      >
                                        <RotateCcw size={13} />
                                      </button>
                                    ) : (
                                      <>
                                        <button
                                          type="button"
                                          onClick={() => beginEdit(i)}
                                          title="Fix the wording"
                                          className="shrink-0 rounded p-1 text-ink-400 hover:bg-ink-900/[0.05] hover:text-ink-700"
                                        >
                                          <Pencil size={13} />
                                        </button>
                                        <button
                                          type="button"
                                          onClick={() => strikeAll([i], true)}
                                          title="Strike it from the pack"
                                          className="shrink-0 rounded p-1 text-ink-400 hover:bg-danger/10 hover:text-danger"
                                        >
                                          <Trash2 size={13} />
                                        </button>
                                      </>
                                    )}
                                  </div>
                                  {bodyOf(d) && (
                                    <p
                                      className={cx(
                                        'mt-0.5 text-[11.5px] leading-snug',
                                        out ? 'text-ink-400' : 'text-ink-600',
                                      )}
                                    >
                                      {bodyOf(d)}
                                    </p>
                                  )}
                                  {/* The evidence. This is what makes a pack
                                      reviewable at speed: a reader checks the
                                      sentence, not the model's confidence. */}
                                  <div className="mt-1 flex items-start gap-1.5">
                                    <Quote size={10} className="mt-[3px] shrink-0 text-ink-300" />
                                    <span className="text-[10.5px] italic leading-snug text-ink-500">
                                      “{d.quote}”
                                      {d.document_title && (
                                        <span className="not-italic text-ink-400">
                                          {' '}
                                          — {d.document_title}
                                          {whereFrom(d) && `, ${whereFrom(d)}`}
                                        </span>
                                      )}
                                    </span>
                                  </div>
                                </>
                              )}
                            </div>
                          )
                        })}
                      </div>
                    </section>
                  )
                })}
              </div>
            </>
          )}

          {phase === 'done' && (
            <div className="rounded-2xl border border-ok/30 bg-ok/[0.05] p-5 text-center">
              <CheckCheck size={26} className="mx-auto text-ok" />
              <p className="mt-2 text-[13px] font-semibold text-ink-900">{created} draft(s) created</p>
              <p className="mx-auto mt-1 max-w-[46ch] text-[11.5px] leading-relaxed text-ink-500">
                They landed as <strong>drafts</strong>, each with its cited sentence
                recorded. Nothing was applied to the live layer — read them on the
                Atlas, where reading each one is the point.
              </p>
              <button onClick={onClose} className="btn btn-light mt-4 !text-[12px]">
                Back to the Atlas
              </button>
            </div>
          )}
        </div>

        {(phase === 'review' || phase === 'creating') && drafts.length > 0 && (
          <footer className="border-t border-ink-900/[0.07] bg-paper-50 px-5 py-3.5">
            <div className="flex items-center gap-3">
              <div className="min-w-0 text-[11px] leading-snug text-ink-500">
                {struck.size > 0 ? (
                  <>
                    <strong className="text-ink-800">{struck.size}</strong> struck ·{' '}
                    <strong className="text-ink-800">{kept}</strong> will be created
                  </>
                ) : (
                  <>
                    Everything is kept unless you strike it. They land as{' '}
                    <strong className="text-ink-800">drafts</strong> — nothing goes live.
                  </>
                )}
              </div>
              <button
                onClick={accept}
                disabled={phase === 'creating' || kept === 0}
                className="btn-brand ml-auto shrink-0 rounded-lg px-4 py-2 text-[12.5px] font-semibold disabled:opacity-50"
              >
                {phase === 'creating' ? (
                  <Loader2 size={14} className="animate-spin" />
                ) : (
                  <>Accept {kept} as drafts</>
                )}
              </button>
            </div>
          </footer>
        )}
      </aside>
    </div>
  )
}

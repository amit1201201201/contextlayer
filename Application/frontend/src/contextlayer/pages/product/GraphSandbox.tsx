import { useCallback, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  CircleAlert,
  Database,
  FileText,
  GitBranch,
  Loader2,
  MessageSquarePlus,
  Pencil,
  Send,
  Shapes,
  Trash2,
} from 'lucide-react'
import { api, type HelixError } from '../../lib/api'
import { ModelPicker } from '../../components/ModelPicker'
import { Chip, Empty, ErrorNote, Section, cx } from '../../components/ui'

/**
 * Ask the context graph — as a conversation, not a single shot.
 *
 * **A sandbox is used by RETURNING to it.** The first version answered one
 * question and forgot it, so you could not compare an answer with the one
 * before, show a colleague what the graph said, or tell whether a rebuild
 * improved anything — which is most of what a sandbox is for. Turns persist with
 * the CONTEXT they were drawn from, because re-asking does not reproduce that
 * evidence: the graph moves underneath it.
 *
 * **The context panel is the point, not decoration.** This graph answers what
 * things mean and where they are kept, so an answer with its sources hidden
 * tests nothing.
 */
export function GraphSandbox({ productId }: { productId: string }) {
  const [chats, setChats] = useState<any[]>([])
  const [chatId, setChatId] = useState<string | null>(null)
  const [turns, setTurns] = useState<any[]>([])
  const [question, setQuestion] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<HelixError | null>(null)
  const [renaming, setRenaming] = useState<string | null>(null)
  const [renameText, setRenameText] = useState('')
  const foot = useRef<HTMLDivElement>(null)

  const loadChats = useCallback(async () => {
    const r: any = await api.graphChats(productId).catch(() => null)
    const list = r?.chats ?? []
    setChats(list)
    return list
  }, [productId])

  const loadTurns = useCallback(async (id: string | null) => {
    if (!id) {
      setTurns([])
      return
    }
    const r: any = await api.graphChatTurns(id).catch(() => null)
    setTurns(r?.turns ?? [])
  }, [])

  useEffect(() => {
    void loadChats()
  }, [loadChats])

  useEffect(() => {
    void loadTurns(chatId)
  }, [chatId, loadTurns])

  // A new turn lands at the bottom, which is where the eye already is.
  useEffect(() => {
    foot.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [turns.length, busy])

  async function ask() {
    const q = question.trim()
    if (!q || busy) return
    setBusy(true)
    setErr(null)
    // Cleared immediately: the question reappears in the transcript the moment
    // the answer lands, and a box that keeps its text invites a double-send
    // while the model is still thinking.
    setQuestion('')
    try {
      const r: any = await api.askGraph(productId, {
        question: q,
        ...(chatId ? { chat_id: chatId } : {}),
      })
      const id = r?.chat_id ?? chatId
      if (id && id !== chatId) setChatId(id)
      await loadTurns(id)
      await loadChats()
    } catch (e) {
      setErr(e as HelixError)
      setQuestion(q) // hand it back rather than losing what they typed
    } finally {
      setBusy(false)
    }
  }

  async function newChat() {
    const r: any = await api.graphNewChat(productId).catch(() => null)
    if (!r?.id) return
    await loadChats()
    setChatId(r.id)
    setTurns([])
  }

  async function removeChat(id: string) {
    await api.graphDeleteChat(id).catch(() => undefined)
    const left = await loadChats()
    if (chatId === id) setChatId(left[0]?.id ?? null)
  }

  async function commitRename(id: string) {
    const title = renameText.trim()
    setRenaming(null)
    if (!title) return
    await api.graphRenameChat(id, { title }).catch(() => undefined)
    await loadChats()
  }

  const latest = turns.length > 0 ? turns[turns.length - 1] : null

  return (
    <div className="space-y-4">
      {err && <ErrorNote error={err} onRetry={() => setErr(null)} />}

      <div className="grid gap-4 lg:grid-cols-[240px_minmax(0,1fr)]">
        {/* ---- conversations ---- */}
        <Section
          title="Chats"
          right={
            <button className="btn btn-light !py-1 !text-[11.5px]" onClick={newChat}>
              <MessageSquarePlus size={12} /> New
            </button>
          }
        >
          <div className="max-h-[420px] space-y-0.5 overflow-y-auto p-2">
            {chats.length === 0 && (
              <p className="px-2 py-3 text-[12px] text-ink-500">
                No chats yet. Ask something and one opens itself.
              </p>
            )}
            {chats.map((c: any) => (
              <div
                key={c.id}
                className={cx(
                  'group flex items-center gap-1 rounded-lg px-2 py-1.5',
                  c.id === chatId ? 'bg-brand-600/[0.07]' : 'hover:bg-ink-900/[0.03]',
                )}
              >
                {renaming === c.id ? (
                  <input
                    autoFocus
                    className="input !py-0.5 !text-[12px]"
                    value={renameText}
                    onChange={(e) => setRenameText(e.target.value)}
                    onBlur={() => commitRename(c.id)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') void commitRename(c.id)
                      if (e.key === 'Escape') setRenaming(null)
                    }}
                  />
                ) : (
                  <>
                    <button
                      type="button"
                      onClick={() => setChatId(c.id)}
                      className="min-w-0 flex-1 text-left"
                      title={c.title}
                    >
                      <span
                        className={cx(
                          'block truncate text-[12.5px]',
                          c.id === chatId ? 'font-medium text-ink-800' : 'text-ink-600',
                        )}
                      >
                        {c.title}
                      </span>
                      <span className="text-[11px] text-ink-400">
                        {c.turns} {Number(c.turns) === 1 ? 'question' : 'questions'}
                      </span>
                    </button>
                    <button
                      type="button"
                      title="Rename"
                      className="opacity-0 transition group-hover:opacity-100"
                      onClick={() => {
                        setRenaming(c.id)
                        setRenameText(c.title)
                      }}
                    >
                      <Pencil size={11} className="text-ink-400 hover:text-ink-700" />
                    </button>
                    <button
                      type="button"
                      title="Delete"
                      className="opacity-0 transition group-hover:opacity-100"
                      onClick={() => removeChat(c.id)}
                    >
                      <Trash2 size={11} className="text-ink-400 hover:text-danger" />
                    </button>
                  </>
                )}
              </div>
            ))}
          </div>
        </Section>

        {/* ---- the conversation ---- */}
        <div className="space-y-4">
          <Section
            title="Ask the context graph"
            sub="What the estate means, and where the data lives. The rows stay in the source."
            right={<ModelPicker compact />}
          >
            <div className="space-y-3 p-4">
              <div className="max-h-[46vh] space-y-4 overflow-y-auto">
                {turns.length === 0 && !busy && (
                  <Empty
                    title="Nothing asked yet"
                    detail="Try: what is this document about? · where do we keep customer churn? · how does an order relate to a customer?"
                  />
                )}

                {turns.map((t: any) => (
                  <Turn key={t.id} turn={t} />
                ))}

                {busy && (
                  <p className="flex items-center gap-2 text-[12.5px] text-ink-500">
                    <Loader2 size={13} className="animate-spin text-brand-600" />
                    Reading the graph…
                  </p>
                )}
                <div ref={foot} />
              </div>

              <div className="flex gap-2">
                <input
                  className="input flex-1"
                  placeholder="Where do we keep customer churn? What is this document about?"
                  value={question}
                  onChange={(e) => setQuestion(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') void ask()
                  }}
                  disabled={busy}
                />
                <button
                  className="btn btn-brand"
                  onClick={ask}
                  disabled={busy || !question.trim()}
                >
                  {busy ? <Loader2 size={13} className="animate-spin" /> : <Send size={13} />}
                  Ask
                </button>
              </div>

              <p className="text-[12px] leading-relaxed text-ink-500">
                This graph holds <strong className="text-ink-700">context</strong>, not rows. It
                answers what things mean, where they are kept and how they join — and for a
                question about values it will tell you which tables and columns to query rather
                than inventing a number.
              </p>
            </div>
          </Section>

          {/* The evidence for the most recent answer. Beside the transcript
              rather than inside every turn: three expanded context panels in a
              row is a wall nobody reads, and the one that matters is almost
              always the last. */}
          {latest && <ContextPanel ctx={latest.context ?? {}} />}
        </div>
      </div>

      <p className="text-[11.5px] text-ink-400">
        Built from the frozen ontology in{' '}
        <Link to="../graph-build" className={cx('font-medium text-brand-600 hover:underline')}>
          Build Context Graph
        </Link>
        . Rebuild there after changing the schema.
      </p>
    </div>
  )
}

/** One question and its answer. */
function Turn({ turn }: { turn: any }) {
  const overview = turn.breadth === 'overview'
  return (
    <div className="space-y-1.5">
      <p className="text-[13px] font-medium text-ink-800">{turn.question}</p>
      <div className="rounded-lg border border-ink-900/[0.08] bg-ink-900/[0.02] p-3">
        {/* An answer drawn from the graph's SHAPE rather than a name match is a
            weaker claim. Saying so is the difference between a summary and an
            assertion the reader believes was targeted. */}
        {overview && (
          <p className="mb-1.5 text-[11px] font-medium uppercase tracking-wider text-ink-500">
            Nothing matched by name — answered from what the graph holds
          </p>
        )}
        <div className="whitespace-pre-wrap text-[13px] leading-relaxed text-ink-700">
          {turn.answer_md}
        </div>
        <div className="mt-2 flex flex-wrap items-center gap-1.5">
          {turn.model && <Chip variant="light">{turn.model}</Chip>}
          {turn.grounded === false && <Chip variant="hollow">ungrounded</Chip>}
          {turn.latency_ms != null && (
            <span className="text-[11px] text-ink-400">{turn.latency_ms} ms</span>
          )}
        </div>
      </div>
    </div>
  )
}

/** The context behind an answer, so a reader can check it rather than trust it. */
function ContextPanel({ ctx }: { ctx: any }) {
  const anything =
    ctx?.sources?.length || ctx?.joins?.length || ctx?.entities?.length || ctx?.records?.length
  if (!anything) return null

  return (
    <Section
      title="What it answered from"
      sub="The context behind the answer, so you can check it rather than trust it."
    >
      <div className="space-y-4 p-4">
        {ctx.sources?.length > 0 && (
          <div>
            <h4 className="mb-1.5 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-ink-500">
              <Database size={12} /> Where the data lives
            </h4>
            <ul className="space-y-1.5">
              {ctx.sources.map((s: any, i: number) => (
                <li key={i} className="rounded-lg border border-ink-900/[0.08] p-2.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-[12.5px] font-medium text-ink-800">
                      {[s.schema, s.table].filter(Boolean).join('.')}
                    </span>
                    {s.realises && <Chip variant="light">{s.realises}</Chip>}
                    {s.connection && (
                      <span className="text-[11.5px] text-ink-500">{s.connection}</span>
                    )}
                    {s.row_estimate > 0 && (
                      <span className="text-[11.5px] text-ink-400">
                        ~{Number(s.row_estimate).toLocaleString()} rows
                      </span>
                    )}
                  </div>
                  {s.purpose && <p className="mt-1 text-[12px] text-ink-600">{s.purpose}</p>}
                  {s.grain && (
                    <p className="mt-0.5 text-[11.5px] text-ink-500">one row is: {s.grain}</p>
                  )}
                  {s.columns?.length > 0 && (
                    <p className="mt-1 font-mono text-[11px] text-ink-500">
                      {s.columns.slice(0, 10).join(', ')}
                    </p>
                  )}
                  {/* A caveat is the single most valuable thing this graph
                      carries — the fact that would have made the query wrong.
                      It gets the warning colour, not a footnote. */}
                  {(s.caveats ?? []).map((c: string, ci: number) => (
                    <p
                      key={ci}
                      className="mt-1 flex items-start gap-1 text-[11.5px] text-warn"
                    >
                      <CircleAlert size={12} className="mt-0.5 shrink-0" />
                      {c}
                    </p>
                  ))}
                </li>
              ))}
            </ul>
          </div>
        )}

        {ctx.joins?.length > 0 && (
          <div>
            <h4 className="mb-1.5 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-ink-500">
              <GitBranch size={12} /> How they join
            </h4>
            <ul className="space-y-1">
              {ctx.joins.map((j: any, i: number) => (
                <li key={i} className="flex flex-wrap items-center gap-2 text-[12px]">
                  <span className="text-ink-700">
                    {j.from_type}{' '}
                    <span className="font-mono text-brand-600">{j.rel_type}</span> {j.to_type}
                  </span>
                  {j.join_left && (
                    <span className="font-mono text-[11px] text-ink-500">
                      ON {j.join_left} = {j.join_right}
                    </span>
                  )}
                  <Chip variant={j.origin === 'declared' ? 'light' : 'hollow'}>{j.origin}</Chip>
                </li>
              ))}
            </ul>
            <p className="mt-1 text-[11px] text-ink-400">
              <strong>declared</strong> is a foreign key the database states;{' '}
              <strong>inferred</strong> was proposed and is worth checking.
            </p>
          </div>
        )}

        {ctx.entities?.length > 0 && (
          <div>
            <h4 className="mb-1.5 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-ink-500">
              <Shapes size={12} /> What the estate models
            </h4>
            <ul className="space-y-1">
              {ctx.entities.map((e: any, i: number) => (
                <li key={i} className="text-[12px] text-ink-600">
                  <span className="font-medium text-ink-800">{e.entity_type}</span>
                  {e.description ? ` — ${e.description}` : ''}
                </li>
              ))}
            </ul>
          </div>
        )}

        {ctx.records?.length > 0 && (
          <div>
            <h4 className="mb-1.5 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-ink-500">
              <FileText size={12} /> Stated in documents
            </h4>
            <div className="flex flex-wrap gap-1.5">
              {ctx.records.map((r: any, i: number) => (
                <Chip key={i} variant="light">
                  {r.entity_type}: {r.name}
                </Chip>
              ))}
            </div>
          </div>
        )}
      </div>
    </Section>
  )
}

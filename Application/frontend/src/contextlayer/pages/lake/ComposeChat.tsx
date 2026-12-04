import { useEffect, useRef, useState } from 'react'
import { Loader2, MessageSquare, Send, Sparkles } from 'lucide-react'
import { api, type HelixError } from '../../lib/api'
import { Chip, Empty, ErrorNote, Section, cx } from '../../components/ui'

/**
 * The conversation, where the plan is.
 *
 * The Autopilot could raise an open question — *"which column is the grain of
 * `prescriptions`?"* — and there was nowhere to answer it. The plan listed the
 * questions, the thread existed, `api.postMessage` had been in the client for
 * some time, and **no route served it**. A conversation with no inbound half is
 * a notification.
 *
 * Two decisions about where this lives:
 *
 * · **Here, not in the top-right Autopilot drawer.** The drawer is for asking
 *   the platform about itself from anywhere. This is the working conversation
 *   about *this build*, and it belongs beside the artefact it is about — a
 *   steward should not have to hold a question in their head while they
 *   navigate to a different surface to answer it.
 *
 * · **Open questions are buttons.** Clicking one puts it in the box as context,
 *   so the answer lands *on* the question rather than floating in a transcript
 *   somebody has to correlate by hand afterwards.
 */
export function ComposeChat({
  lakeId,
  threadId,
  openQuestions = [],
  onAnswered,
}: {
  lakeId: string
  threadId: string | null
  openQuestions?: any[]
  onAnswered?: () => void
}) {
  const [messages, setMessages] = useState<any[]>([])
  const [prose, setProse] = useState('')
  const [answering, setAnswering] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<HelixError | null>(null)
  const endRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    if (!threadId) return
    let cancelled = false
    api
      .messages(lakeId, threadId)
      .then((r: any) => {
        if (!cancelled) setMessages(r.messages ?? [])
      })
      .catch(() => undefined)
    return () => {
      cancelled = true
    }
  }, [lakeId, threadId])

  useEffect(() => {
    endRef.current?.scrollIntoView({ block: 'nearest' })
  }, [messages.length])

  async function send() {
    if (!threadId || !prose.trim()) return
    setBusy(true)
    setError(null)
    try {
      const r: any = await api.postMessage(lakeId, threadId, prose.trim(), answering ?? undefined)
      // Both halves appended locally so the exchange appears at once rather
      // than the question vanishing while the answer is fetched.
      setMessages((m) => [...m, r.posted, r.reply].filter(Boolean))
      setProse('')
      setAnswering(null)
      onAnswered?.()
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(false)
    }
  }

  if (!threadId) {
    return (
      <Section title="Conversation" icon={<MessageSquare size={15} />}>
        <Empty
          title="Open the thread first."
        />
      </Section>
    )
  }

  return (
    <Section
      title="Conversation"
      icon={<MessageSquare size={15} />}
      sub="Where open questions get answered. The thread outlives the run — follow-ups resolve against decisions, not a scraped transcript."
      bodyClass="p-0"
    >
      {openQuestions.length > 0 && (
        <div className="border-b border-ink-900/[0.06] bg-brand-500/[0.03] px-4 py-3">
          <div className="mb-2 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-[0.12em] text-ink-500">
            <Sparkles size={12} className="text-brand-600" />
            Waiting on you · {openQuestions.length}
          </div>
          <div className="flex flex-col gap-1.5">
            {openQuestions.map((q: any, i: number) => {
              const text = typeof q === 'string' ? q : q.question
              const picked = answering === text
              return (
                <button
                  key={i}
                  onClick={() => {
                    setAnswering(picked ? null : text)
                    if (!picked) setProse('')
                  }}
                  className={cx(
                    'rounded-lg border px-3 py-2 text-left text-[12px] leading-relaxed transition',
                    picked
                      ? 'border-brand-500 bg-paper text-ink-900'
                      : 'border-ink-900/[0.10] bg-paper/70 text-ink-600 hover:border-ink-900/25',
                  )}
                >
                  {text}
                  {q?.ruled_out?.length > 0 && (
                    <span className="mt-1 block font-mono text-[10.5px] text-ink-400">
                      already ruled out by declared keys: {q.ruled_out.join(', ')}
                    </span>
                  )}
                </button>
              )
            })}
          </div>
        </div>
      )}

      <div className="max-h-[420px] space-y-3 overflow-y-auto px-4 py-4">
        {messages.length === 0 && (
          <p className="text-[12.5px] text-ink-500">
            Nothing said yet. Answer a question above, or ask anything about this build.
          </p>
        )}
        {messages.map((m: any, i: number) => (
          <div
            key={m?.id ?? i}
            className={cx('flex', m.role === 'user' ? 'justify-end' : 'justify-start')}
          >
            <div
              className={cx(
                'max-w-[80%] rounded-xl px-3 py-2 text-[12.5px] leading-relaxed',
                m.role === 'user'
                  ? 'bg-brand-500 text-white'
                  : 'border border-ink-900/[0.08] bg-paper text-ink-800',
              )}
            >
              {m.attachments?.answers_question && (
                <div
                  className={cx(
                    'mb-1 border-b pb-1 text-[10.5px]',
                    m.role === 'user' ? 'border-white/25 text-white/80' : 'border-ink-900/10 text-ink-400',
                  )}
                >
                  answering: {String(m.attachments.answers_question).slice(0, 80)}
                </div>
              )}
              {m.content_md}
            </div>
          </div>
        ))}
        <div ref={endRef} />
      </div>

      <div className="space-y-2 border-t border-ink-900/[0.06] p-3">
        {error && <ErrorNote error={error} />}
        {answering && (
          <div className="flex items-start gap-2 rounded-lg border border-brand-500/30 bg-brand-500/[0.05] px-2.5 py-1.5">
            <Chip variant="brand">answering</Chip>
            <span className="flex-1 text-[11.5px] leading-relaxed text-ink-700">{answering}</span>
            <button
              onClick={() => setAnswering(null)}
              className="text-[11px] text-ink-400 hover:text-ink-700"
            >
              clear
            </button>
          </div>
        )}
        <div className="flex items-end gap-2">
          <textarea
            value={prose}
            onChange={(e) => setProse(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) void send()
            }}
            rows={2}
            placeholder={
              answering
                ? 'Your answer — e.g. "rx_id is the grain; drug_code is a reference"'
                : 'Ask about this build, or refine the brief…  ⌘↵ to send'
            }
            className="flex-1 resize-none rounded-lg border border-ink-900/[0.10] bg-paper px-3 py-2 text-[12.5px] outline-none placeholder:text-ink-400 focus:border-brand-500"
          />
          <button className="btn btn-brand !py-2" disabled={busy || !prose.trim()} onClick={send}>
            {busy ? <Loader2 size={14} className="animate-spin" /> : <Send size={14} />}
          </button>
        </div>
        <p className="text-[11px] leading-relaxed text-ink-400">
          Answers are recorded on the thread and carried into the next plan revision. Nothing here
          writes meaning on its own.
        </p>
      </div>
    </Section>
  )
}

import { useEffect, useRef, useState } from 'react'
import { useLocation, useParams } from 'react-router-dom'
import {
  ChevronRight,
  Loader2,
  Send,
  Sparkles,
  Wand2,
  X,
  Zap,
} from 'lucide-react'
import { api, useApi, type HelixError } from '../lib/api'
import { ModelPicker } from '../components/ModelPicker'
import { useMe } from '../lib/session'
import { Badge, Chip, cx } from '../components/ui'

/**
 * The Autopilot — a persistent assistant, not a tab.
 *
 * It docks to the right of every authenticated screen and **knows where you
 * are**: opened on a lake it can brief, plan and compile; opened on a product
 * it talks about that product. That context-awareness is the difference between
 * an assistant and a chat box bolted to the corner.
 *
 * Two things it will not do, and says so:
 *
 * · **It prepares; it never approves.** Every gate stays a human's. The panel
 *   surfaces the plan and walks you to the approval — it has no path that
 *   performs one.
 * · **It acts as YOU.** Capability resolves from the acting binding on every
 *   call, so the Autopilot can never do something you could not. If a Creator
 *   cannot publish, neither can their Autopilot.
 */

interface Msg {
  role: 'user' | 'autopilot' | 'system'
  text: string
  at: number
  /** Set when this line came from a deterministic path rather than a model. */
  deterministic?: boolean
  action?: { label: string; run: () => void }
}

export function AutopilotPanel({
  open,
  onClose,
  width,
  dragging,
  separatorProps,
}: {
  open: boolean
  onClose: () => void
  /** Owned by the shell — see the note at its `useResizable` call. */
  width: number
  dragging: boolean
  separatorProps: React.HTMLAttributes<HTMLDivElement> & { tabIndex: number }
}) {
  const loc = useLocation()
  const me = useMe()
  const scrollRef = useRef<HTMLDivElement>(null)

  const lakeId = useLakeIdFromRoute()
  const { data: lake } = useApi<any>(
    () => (lakeId ? api.lakeOverview(lakeId) : Promise.resolve(null)),
    [lakeId],
  )
  const { data: models } = useApi<any>(() => api.catalogueModels(), [])

  const [msgs, setMsgs] = useState<Msg[]>([])
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const [thread, setThread] = useState<any>(null)

  const boundModel = (models?.slots ?? []).find(
    (s: any) => s.key === 'autopilot.chat' && (s.bindings ?? []).length > 0,
  )

  useEffect(() => {
    if (!open || msgs.length) return
    setMsgs([
      {
        role: 'autopilot',
        at: Date.now(),
        deterministic: true,
        text: lake?.lake?.name
          ? `I'm on **${lake.lake.name}**. I can read its bound sources, draft a composition plan from what discovery actually found, and walk you to each approval — I prepare, you decide.`
          : 'Open a lake and I can brief, plan and compile against it. From here I can still explain what the platform is doing and where things are.',
      },
    ])
  }, [open, lake, msgs.length])

  useEffect(() => {
    scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight, behavior: 'smooth' })
  }, [msgs, busy])

  function say(m: Omit<Msg, 'at'>) {
    setMsgs((prev) => [...prev, { ...m, at: Date.now() }])
  }

  async function send(text?: string) {
    const q = (text ?? input).trim()
    if (!q) return
    setInput('')
    say({ role: 'user', text: q })
    setBusy(true)
    try {
      await handle(q)
    } catch (e) {
      const err = e as HelixError
      say({
        role: 'system',
        text: `${err.message}${err.remediation ? ` — ${err.remediation}` : ''}`,
      })
    } finally {
      setBusy(false)
    }
  }

  /**
   * Intent handling.
   *
   * Deterministic first: the verbs the Autopilot genuinely performs are matched
   * directly, so "draft a plan" drafts a plan whether or not a model is bound.
   * Only open-ended conversation needs one — and when none is bound, the panel
   * says which slot is empty instead of going quiet.
   */
  async function handle(q: string) {
    const lower = q.toLowerCase()

    if (!lakeId && /plan|compile|brief|source/.test(lower)) {
      say({
        role: 'autopilot',
        deterministic: true,
        text: 'That needs a lake in view. Open one from **Lakes**, then ask me again — I read its bound sources before answering, so the reply is grounded rather than generic.',
      })
      return
    }

    if (/^(hi|hello|hey)\b/.test(lower)) {
      say({
        role: 'autopilot',
        deterministic: true,
        text: `You're acting as **${(me?.role ?? '').replace(/_/g, ' ')}**. I hold exactly your permissions — nothing I do here is something you could not do yourself.`,
      })
      return
    }

    if (/what can you|help|capab/.test(lower)) {
      say({
        role: 'autopilot',
        deterministic: true,
        text:
          'I can:\n' +
          '· read the sources bound to this lake and tell you what discovery found\n' +
          '· draft a **Composition Plan** from the real schema — entities, joins from declared keys, sensitivity proposals\n' +
          '· run the staged compile and narrate it\n' +
          '· pause at the mediation checkpoint when the sources disagree about identity\n\n' +
          'I do **not** approve anything. Every gate is yours.',
      })
      return
    }

    if (/source|discover|schema|connect/.test(lower)) {
      const conns: any = await api.connections({ status: 'active' })
      const withObjs = (conns.connections ?? []).filter((c: any) => c.objects > 0)
      say({
        role: 'autopilot',
        deterministic: true,
        text: withObjs.length
          ? `${withObjs.length} discovered source(s):\n` +
            withObjs
              .map((c: any) => `· **${c.name}** — ${c.objects} object(s), tier ${c.capture_tier}` +
                (c.read_only_verified ? '' : ' · write-capable'))
              .join('\n')
          : 'No source has been discovered yet. Connect one in **Catalogue → Connections** — I inspect a discovered schema before I ask you anything, so a brief against nothing produces generic questions.',
      })
      return
    }

    if (/plan|draft/.test(lower)) {
      let t = thread
      if (!t) {
        t = await api.openThread(lakeId!, undefined as any)
        setThread(t)
        say({ role: 'system', text: `Thread opened on this lake — ${String(t.id).slice(0, 8)}.` })
      }
      const conns: any = await api.connections({ status: 'active' })
      const ids = (conns.connections ?? []).filter((c: any) => c.objects > 0).map((c: any) => c.id)
      const plan: any = await api.draftPlan(lakeId!, { thread_id: t.id, connection_ids: ids } as any)
      const s = plan.summary ?? {}
      say({
        role: 'autopilot',
        deterministic: s.derivation === 'deterministic_from_discovered_schema',
        text:
          `Drafted **plan v${plan.version}** from ${s.objects_read} discovered object(s):\n` +
          `· ${s.entities_proposed} entities\n` +
          `· ${s.joins_from_declared_keys} join rules — from keys the database itself declares, so facts rather than guesses\n` +
          `· ${s.sensitivity_proposals} sensitivity proposal(s) from your own rules\n\n` +
          (plan.will_not_do?.length
            ? `**Will not do:** ${plan.will_not_do[0]}`
            : '⚠ **Will not do is empty** — usually a sign the brief stated no boundaries.') +
          '\n\nReview and approve it on the Compose tab. I cannot approve it for you.',
        action: {
          label: 'Open the plan',
          run: () => (window.location.hash = `#/lakes/${lakeId}/compose`),
        },
      })
      return
    }

    // Open-ended. This is the only branch that needs a model.
    if (!boundModel) {
      say({
        role: 'autopilot',
        deterministic: true,
        text:
          'No model is bound to the **autopilot.chat** slot, so I can only do the things I perform directly — sources, plans, compiles.\n\n' +
          'Register one in **Catalogue → Models** and bind it to that slot, and I can hold an open conversation as well.',
        action: {
          label: 'Open the Model Catalogue',
          run: () => (window.location.hash = '#/catalogue/models'),
        },
      })
      return
    }

    const answer: any = await api.autopilotChat({
      question: q,
      lake_id: lakeId ?? undefined,
      thread_id: thread?.id,
    })
    say({
      role: 'autopilot',
      text: answer.text,
      deterministic: !answer.by_model,
    })
  }

  if (!open) return null

  return (
    <aside
      // `width` is a px number but `max-w-full` still caps it: below `lg` the
      // panel overlays the whole column, and a 720px drawer on a 390px phone
      // would put its close button off-screen.
      style={{ width }}
      className="fixed right-0 top-[56px] z-40 flex h-[calc(100vh-56px)] max-w-full flex-col border-l border-ink-900/[0.08] bg-paper shadow-[-8px_0_24px_-18px_rgba(20,23,28,0.3)]"
    >
      {/* Resize handle, on the panel's leading edge. Hidden below `lg`, where
          the panel is full-width and there is no second column to trade with. */}
      <div
        {...separatorProps}
        className="group absolute inset-y-0 left-0 z-10 hidden w-[7px] -translate-x-[3px] cursor-col-resize focus-visible:outline-none lg:block"
      >
        <span
          className={cx(
            'pointer-events-none absolute inset-y-0 left-1/2 w-[2px] -translate-x-1/2 transition-colors duration-150',
            dragging
              ? 'bg-pwc-logo-bright'
              : 'bg-transparent group-hover:bg-pwc-logo-bright/50 group-focus-visible:bg-pwc-logo-bright',
          )}
        />
      </div>
      <header className="flex shrink-0 items-center gap-2.5 border-b border-ink-900/[0.07] px-4 py-3">
        <span
          className="flex h-7 w-7 items-center justify-center rounded-lg"
          style={{ background: 'linear-gradient(135deg,#D04A02,#EB8C00)' }}
        >
          <Sparkles size={14} className="text-white" />
        </span>
        <div className="min-w-0 leading-tight">
          <div className="text-[13px] font-semibold text-ink-900">Autopilot</div>
          <div className="truncate text-[10.5px] text-ink-400">
            {lake?.lake?.name ?? 'no lake in view'}
          </div>
        </div>
        {/* Point-of-use model choice — travels with every model-assisted
            request this panel (and Compose, induction, drafting) makes. */}
        <ModelPicker compact />
        {!boundModel && (
          <Badge tone="warn" title="No model bound to autopilot.chat — direct actions still work.">
            no model
          </Badge>
        )}
        <button onClick={onClose} className="btn btn-ghost ml-auto !p-1.5" aria-label="Close">
          <X size={15} />
        </button>
      </header>

      <div ref={scrollRef} className="flex-1 space-y-3 overflow-y-auto px-4 py-4">
        {/* One Autopilot, two doors. The Compose tab is the full workbench —
            brief as an artefact, plan as an artefact, narrated compile. This
            dock is the same brain as a quick companion for every other
            screen. Standing on Compose, it says so instead of looking like a
            second, rival Autopilot. */}
        {loc.pathname.includes('/compose') && (
          <div className="rounded-xl border border-pwc-logo-bright/40 bg-pwc-logo-bright/[0.05] px-3 py-2.5 text-[11.5px] leading-relaxed text-ink-700">
            <strong className="text-ink-900">You are on the Compose workbench</strong> — that
            page IS the Autopilot: your brief, its plan, the compile, all as
            governed artefacts. This dock is the same Autopilot as a quick
            companion for the rest of the platform; anything you ask here only
            prepares — briefs, plans and approvals stay on the workbench.
          </div>
        )}
        {msgs.map((m, i) => (
          <Bubble key={i} msg={m} />
        ))}
        {busy && (
          <div className="flex items-center gap-2 text-[12px] text-ink-400">
            <Loader2 size={13} className="animate-spin text-brand-500" />
            Working…
          </div>
        )}
      </div>

      {msgs.length <= 1 && (
        <div className="shrink-0 space-y-1 px-4 pb-2">
          {['What sources are connected?', 'Draft a plan for this lake', 'What can you do?'].map(
            (s) => (
              <button
                key={s}
                onClick={() => send(s)}
                className="flex w-full items-center gap-2 rounded-lg border border-ink-900/[0.10] bg-paper px-3 py-2 text-left text-[12px] text-ink-600 transition-colors hover:border-brand-500/40 hover:text-brand-600"
              >
                <ChevronRight size={12} className="shrink-0 text-ink-300" />
                {s}
              </button>
            ),
          )}
        </div>
      )}

      <div className="shrink-0 border-t border-ink-900/[0.07] p-3">
        <div className="flex gap-2">
          <input
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && !busy && send()}
            placeholder="Ask the Autopilot…"
            className="field-input flex-1 text-[13px]"
          />
          <button className="btn btn-brand !px-3" onClick={() => send()} disabled={busy || !input.trim()}>
            <Send size={14} />
          </button>
        </div>
        <p className="mt-2 text-[10px] leading-snug text-ink-400">
          Acts with your permissions exactly — never more. It prepares; every approval stays yours.
        </p>
      </div>
    </aside>
  )
}

function Bubble({ msg }: { msg: Msg }) {
  if (msg.role === 'user') {
    return (
      <div className="flex justify-end">
        <div className="max-w-[85%] rounded-xl rounded-br-sm bg-brand-500 px-3 py-2 text-[12.5px] leading-relaxed text-white">
          {msg.text}
        </div>
      </div>
    )
  }
  if (msg.role === 'system') {
    return (
      <div className="rounded-lg border border-ink-900/[0.08] bg-paper-50 px-3 py-2 text-[11.5px] leading-relaxed text-ink-500">
        {msg.text}
      </div>
    )
  }
  return (
    <div className="space-y-1.5">
      <div className="max-w-[92%] rounded-xl rounded-bl-sm border border-ink-900/[0.08] bg-paper-50 px-3 py-2.5 text-[12.5px] leading-relaxed text-ink-700">
        <Markdownish text={msg.text} />
      </div>
      <div className="flex items-center gap-2 pl-1">
        {msg.deterministic && (
          <Chip
            title="Produced without a model — derived directly from what the platform found. Marked so a scripted reply is never mistaken for a model's reasoning."
          >
            <Zap size={9} /> deterministic
          </Chip>
        )}
        {msg.action && (
          <button
            onClick={msg.action.run}
            className="text-[11px] font-semibold text-brand-600 hover:underline"
          >
            {msg.action.label} →
          </button>
        )}
      </div>
    </div>
  )
}

/** Just bold and bullets — enough for an assistant, no HTML injection. */
function Markdownish({ text }: { text: string }) {
  return (
    <>
      {text.split('\n').map((line, i) => (
        <div key={i} className={cx(line.startsWith('·') && 'pl-1', !line && 'h-2')}>
          {line.split(/(\*\*[^*]+\*\*)/g).map((part, j) =>
            part.startsWith('**') && part.endsWith('**') ? (
              <strong key={j} className="font-semibold text-ink-900">
                {part.slice(2, -2)}
              </strong>
            ) : (
              <span key={j}>{part}</span>
            ),
          )}
        </div>
      ))}
    </>
  )
}

/** The lake in view, read from the route rather than from state. */
function useLakeIdFromRoute(): string | null {
  const loc = useLocation()
  const m = loc.pathname.match(/\/lakes\/([0-9a-f-]{36})/i)
  return m ? m[1] : null
}

/** The dock button, rendered in the chrome. */
export function AutopilotToggle({ open, onToggle }: { open: boolean; onToggle: () => void }) {
  return (
    <button
      onClick={onToggle}
      title="Autopilot — your assistant on whatever you are looking at"
      className={cx(
        'flex items-center gap-2 rounded-lg border px-2.5 py-1.5 text-[12px] font-semibold transition-colors',
        open
          ? 'border-brand-500/40 bg-brand-50 text-brand-600'
          : 'border-ink-900/[0.12] bg-paper text-ink-700 hover:border-brand-500/40 hover:text-brand-600',
      )}
    >
      <Wand2 size={14} />
      <span className="hidden sm:inline">Autopilot</span>
    </button>
  )
}

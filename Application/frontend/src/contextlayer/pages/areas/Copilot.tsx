import { useState } from 'react'
import { BookOpen, Loader2, MessagesSquare, Send, ShieldCheck } from 'lucide-react'
import { useSearchParams } from 'react-router-dom'
import { HelixError, api, useApi } from '../../lib/api'
import { Badge, Chip, Empty, ErrorNote, PageHeader, Section } from '../../components/ui'

/**
 * The Copilot — governed consumption for everyone.
 *
 * For most people in the organisation this *is* Context Helix: none of the
 * workshop is visible — no lakes, no stages, no plane vocabulary — only a way
 * to get a trusted answer.
 *
 * Beside the answer sits the governance itself: the approved definitions it
 * was allowed to draw on, what was masked, the version that produced it, and
 * the ledger reference. That makes governance visible **at the moment of
 * consumption** rather than asserted in a brochure.
 */
/** Three questions that show the three shapes of answer this door gives. */
const SUGGESTIONS = [
  'What does attrition mean here?',
  "Can we hold this month's payroll run while finance reconciles?",
  'What does an employee separation involve?',
]

export function Copilot() {
  // The Copilot answers from a PRODUCT through the Gateway. Until one is
  // selected there is nothing to ask against, and saying so beats guessing.
  const [params, setParams] = useSearchParams()
  const { data: lakes, error: lakesError, loading: lakesLoading } = useApi<any>(() => api.lakes(), [])
  // The richest lake, not the first one the API happened to return: a Copilot
  // silently scoped to an empty lake refuses every question and looks broken.
  const allLakes: any[] = [...(lakes?.lakes ?? [])].sort(
    (a, b) => (b.concepts ?? 0) - (a.concepts ?? 0),
  )
  const lakeId = params.get('lake') ?? allLakes[0]?.id ?? null
  const scopeLake = allLakes.find((l) => l.id === lakeId) ?? null
  const [question, setQuestion] = useState('What does attrition mean here?')
  const [result, setResult] = useState<any>(null)
  const [error, setError] = useState<HelixError | null>(null)
  const [busy, setBusy] = useState(false)

  async function ask() {
    setBusy(true)
    setError(null)
    try {
      if (!lakeId) throw new HelixError(0, { error: { code: 'copilot.no_scope', message: 'No lake is in scope.', remediation: 'Choose a lake, or ask an administrator for a grant against a published product.' } })
      setResult(await api.retrieve(lakeId, question, 2))
    } catch (e) {
      setError(e as HelixError)
      setResult(null)
    } finally {
      setBusy(false)
    }
  }

  const pinned = (result?.concepts ?? []).filter((c: any) => c.pinned)

  return (
    <div className="space-y-5 animate-fade-up">
      <PageHeader
        eyebrow="Copilot"
        title="Copilot"
        sub="Ask questions across the context you can access."
      />

      {/* The ask box is the page, so it is built as the page's one object
          rather than as a field inside a panel: a full-width composer on the
          brand wash, with the scope it will answer from named ON it. Which lake
          answers used to be decided silently by "whichever came back first",
          which is not a thing a governed answer should leave implicit. */}
      <div className="surface-card elev-2 overflow-hidden">
        <div className="grad-ember relative border-b border-ink-900/[0.07] px-5 py-4">
          <div className="bg-iso pointer-events-none absolute inset-0 opacity-60" />
          <div className="relative flex flex-wrap items-center gap-3">
            <span className="grid h-9 w-9 shrink-0 place-items-center rounded-xl bg-paper text-link ring-1 ring-inset ring-white/70">
              <MessagesSquare size={16} />
            </span>
            <div className="min-w-0 flex-1">
              <div className="text-[13.5px] font-semibold text-ink-900">Ask</div>
              <div className="text-[11.5px] text-ink-500">
                Answered from curated meaning — never from raw rows.
              </div>
            </div>
            {/* The scope announces itself while it is still resolving. Against
                a remote database the lakes read takes several seconds, and a
                control that simply is not there yet reads as a control that
                does not exist — so the slot is held and labelled. */}
            {lakesLoading && (
              <span className="inline-flex items-center gap-1.5 text-[11.5px] text-ink-400">
                <Loader2 size={13} className="animate-spin" />
                Resolving scope…
              </span>
            )}
            {!lakesLoading && lakesError && (
              <span className="text-[11.5px] text-danger" title={lakesError.message}>
                Scope unavailable
              </span>
            )}
            {allLakes.length > 0 && (
              <label className="inline-flex items-center gap-1.5">
                <span className="text-[10.5px] font-semibold uppercase tracking-[0.09em] text-ink-500">
                  Scope
                </span>
                <select
                  value={lakeId ?? ''}
                  onChange={(e) => setParams({ lake: e.target.value })}
                  className="select-quiet max-w-[220px]"
                  aria-label="Which lake answers"
                >
                  {allLakes.map((l: any) => (
                    <option key={l.id} value={l.id}>
                      {l.name}
                    </option>
                  ))}
                </select>
              </label>
            )}
          </div>
        </div>

        <div className="p-5">
          <div className="flex flex-wrap gap-2">
            <input
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              onKeyDown={(e) => e.key === 'Enter' && ask()}
              placeholder="Ask in plain English…"
              className="field-input min-w-[240px] flex-1 !h-[46px] !text-[15px]"
            />
            <button className="btn btn-brand !h-[46px] !px-5" onClick={ask} disabled={busy}>
              <Send size={15} /> {busy ? 'Thinking…' : 'Ask'}
            </button>
          </div>

          <div className="mt-4 grid gap-2 sm:grid-cols-3">
            {SUGGESTIONS.map((q) => (
              <button
                key={q}
                onClick={() => {
                  setQuestion(q)
                  setTimeout(ask, 0)
                }}
                className="group rounded-xl border border-ink-900/[0.08] bg-paper-50 px-3.5 py-3 text-left transition-all duration-200 ease-swift hover:-translate-y-0.5 hover:border-brand-500/35 hover:bg-paper"
              >
                <span className="block text-[12.5px] leading-snug text-ink-700 group-hover:text-ink-900">
                  {q}
                </span>
                <span className="mt-1.5 flex items-center gap-1 text-[10.5px] font-semibold uppercase tracking-[0.09em] text-ink-400 group-hover:text-link">
                  Ask this <Send size={10} />
                </span>
              </button>
            ))}
          </div>
        </div>

        {/* What is actually behind the box, so the page is not a promise. */}
        {scopeLake && (
          <div className="grad-steel-r flex flex-wrap items-center gap-x-8 gap-y-2 border-t border-ink-900/[0.06] px-5 py-3">
            <ScopeFigure label="Answering from" value={scopeLake.name} />
            <ScopeFigure label="Concepts in scope" value={(scopeLake.concepts ?? 0).toLocaleString()} />
            <ScopeFigure label="Typed edges" value={(scopeLake.edges ?? 0).toLocaleString()} />
            <ScopeFigure label="Products" value={scopeLake.products ?? 0} />
            <span className="ml-auto text-[11px] text-ink-400">
              Every answer is recorded in the ledger with the version that produced it.
            </span>
          </div>
        )}
      </div>

      {error && <ErrorNote error={error} />}

      {result && (
        <div className="grid gap-5 lg:grid-cols-3">
          <Section className="lg:col-span-2" title="Answer" icon={<MessagesSquare size={15} />}>
            {result.concepts.length === 0 ? (
              <Empty
                title="No governed context for this question."
              />
            ) : (
              <>
                <div className="rounded-xl border border-ink-900/[0.07] bg-paper-50 p-4">
                  <p className="text-[13.5px] leading-relaxed text-ink-700">
                    The governed context for this question is assembled below —{' '}
                    <strong>{result.concepts.length} concept(s)</strong>, of which{' '}
                    <strong>{result.pinned_count}</strong> arrived because a governing rule attaches
                    to something in play rather than because they scored well.
                  </p>
                  <p className="mt-2 text-[12px] leading-relaxed text-ink-500">
                    Synthesis runs server-side in the deployed product. This build shows the context
                    package itself rather than a generated sentence, because the model service is not
                    wired here and a fabricated answer would be exactly the thing this platform
                    exists to prevent.
                  </p>
                </div>

                <div className="mt-4 space-y-2">
                  {result.concepts.map((c: any) => (
                    <div
                      key={c.path}
                      className={`rounded-lg border p-3 ${
                        c.pinned ? 'border-ok/25 bg-ok/[0.04]' : 'border-ink-900/[0.07] bg-paper'
                      }`}
                    >
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-[13px] font-medium text-ink-900">{c.title ?? c.path}</span>
                        <Chip>{c.type}</Chip>
                        {c.pinned && <Badge tone="ok">governing</Badge>}
                      </div>
                    </div>
                  ))}
                </div>
              </>
            )}
          </Section>

          {/* The governance, beside the answer. */}
          <div className="space-y-5">
            <Section title="Governed context" icon={<ShieldCheck size={15} />} sub="What this answer was allowed to draw on.">
              <div className="space-y-2.5">
                <Row label="Version" value={result.resolved_at?.product_version_id ?? 'live lake'} />
                <Row label="Valid at" value={result.resolved_at?.valid_at} />
                <Row label="Recorded at" value={result.resolved_at?.recorded_at} />
                <Row label="Pinned by rule" value={String(result.pinned_count)} />
                <Row label="Truncated" value={result.truncated ? 'yes' : 'no'} />
              </div>
              <p className="mt-3 text-[11px] leading-relaxed text-ink-400">
                A grant confers <strong>read authority only</strong>. It never implies authority to
                write, send, trigger or transact — any action taken on this answer carries its own
                authorisation and cites this answer's ledger id as provenance.
              </p>
            </Section>

            {pinned.length > 0 && (
              <Section title="Rules that applied" icon={<BookOpen size={15} />} bodyClass="p-0">
                <ul className="divide-y divide-ink-900/[0.05]">
                  {pinned.map((c: any) => (
                    <li key={c.path} className="px-4 py-2.5">
                      <div className="text-[12.5px] font-medium text-ink-800">{c.title ?? c.path}</div>
                      <div className="text-[10.5px] text-ink-400">
                        included because it governs something in play — not because it looked similar
                      </div>
                    </li>
                  ))}
                </ul>
              </Section>
            )}
          </div>
        </div>
      )}
    </div>
  )
}

function ScopeFigure({ label, value }: { label: string; value: string | number }) {
  return (
    <div className="min-w-0">
      <div className="text-[9.5px] font-semibold uppercase tracking-[0.11em] text-ink-400">
        {label}
      </div>
      <div className="figure mt-0.5 truncate text-[14px] font-semibold leading-none text-ink-900">
        {value}
      </div>
    </div>
  )
}

function Row({ label, value }: { label: string; value?: string }) {
  return (
    <div className="flex items-baseline justify-between gap-3 text-[12px]">
      <span className="text-ink-400">{label}</span>
      <span className="font-mono text-[11px] text-ink-700">{value ?? '—'}</span>
    </div>
  )
}

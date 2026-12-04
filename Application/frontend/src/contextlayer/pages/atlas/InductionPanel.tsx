import { useState } from 'react'
import { Cpu, Database, FileText, Loader2, Quote, Sparkles, TriangleAlert } from 'lucide-react'

import { api, type HelixError } from '../../lib/api'
import { Chip, ErrorNote, Section, cx } from '../../components/ui'

/**
 * Induction — proposing meaning from the customer's own schemas and documents.
 *
 * The Hub answers "where do I start?". This answers "what does MY data mean?",
 * which a catalogue of borrowed vocabularies cannot.
 *
 * **Dry run is the default and the button says so.** A first click that dumps
 * sixty items into a review queue teaches a team to ignore the queue
 * permanently, so the first click shows what WOULD be raised and the second
 * raises it.
 *
 * The two halves report separately because they fail separately: schema
 * matching compares stored embeddings and costs nothing, so it keeps working
 * with no model bound. A steward seeing only schema matches must be able to
 * tell whether the document half found nothing or never ran.
 */

interface Citation {
  passage_id: string
  page_from: number | null
  page_to: number | null
  heading_path: string | null
  quote: string
}

interface Proposal {
  kind: string
  target_path: string
  target_title: string
  source_ref: string
  confidence: number
  rationale: string
  citations: Citation[]
  evidence: Record<string, unknown>
}

interface Result {
  proposals: Proposal[]
  count: number
  notes: string[]
  dry_run: boolean
  queued?: number
  updated?: number
  concepts_written: number
}

export function InductionPanel({ lakeId }: { lakeId: string }) {
  const [result, setResult] = useState<Result | null>(null)
  const [busy, setBusy] = useState<'preview' | 'apply' | null>(null)
  const [error, setError] = useState<HelixError | null>(null)

  async function run(dryRun: boolean) {
    setBusy(dryRun ? 'preview' : 'apply')
    setError(null)
    try {
      setResult((await api.induct(lakeId, { dry_run: dryRun })) as Result)
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(null)
    }
  }

  return (
    <Section
      title="Read meaning from your own data"
      icon={<Sparkles size={15} />}
      sub="Matches your tables against the concepts in this lake, and finds the passages that define them. Proposes only."
    >
      <div className="flex flex-wrap items-center gap-3">
        <button
          type="button"
          onClick={() => run(true)}
          disabled={busy !== null}
          className="btn-brand rounded-lg px-4 py-2 text-[12.5px] font-semibold disabled:opacity-60"
        >
          {busy === 'preview' ? (
            <span className="flex items-center gap-2">
              <Loader2 size={13} className="animate-spin" /> Reading…
            </span>
          ) : (
            'Show me what you find'
          )}
        </button>
        <span className="text-[11.5px] text-ink-500">
          Nothing is queued and nothing is written until you say so.
        </span>
      </div>

      {error && (
        <div className="mt-3">
          <ErrorNote error={error} />
        </div>
      )}

      {result && (
        <div className="mt-4 space-y-3">
          {result.notes.map((n) => (
            <div
              key={n}
              className={cx(
                'flex items-start gap-2 rounded-lg border p-2.5 text-[11.5px] leading-relaxed',
                n.includes('did not run') || n.includes('degraded')
                  ? 'border-warn/30 bg-warn/[0.06] text-ink-600'
                  : 'border-ink-900/[0.08] bg-ink-900/[0.02] text-ink-500',
              )}
            >
              {n.includes('did not run') || n.includes('degraded') ? (
                <TriangleAlert size={13} className="mt-0.5 shrink-0 text-warn" />
              ) : (
                <Cpu size={13} className="mt-0.5 shrink-0 text-ink-400" />
              )}
              {n}
            </div>
          ))}

          {result.proposals.length === 0 ? (
            <p className="text-[12px] text-ink-500">
              Nothing proposed. Either the sources do not resemble anything in this lake, or the
              documents define none of its concepts.
            </p>
          ) : (
            <>
              <div className="space-y-2">
                {result.proposals.map((p, i) => (
                  <ProposalRow key={`${p.target_path}-${p.source_ref}-${i}`} proposal={p} />
                ))}
              </div>

              {result.dry_run ? (
                <div className="flex flex-wrap items-center gap-3 rounded-xl border border-ink-900/[0.08] bg-paper px-4 py-3">
                  <span className="text-[11.5px] text-ink-500">
                    Raising these puts <span className="figure">{result.count}</span> item
                    {result.count === 1 ? '' : 's'} in the review queue. Still no concepts, still
                    no edges — a person decides each one.
                  </span>
                  <button
                    type="button"
                    onClick={() => run(false)}
                    disabled={busy !== null}
                    className="btn-brand ml-auto shrink-0 rounded-lg px-4 py-2 text-[12.5px] font-semibold disabled:opacity-60"
                  >
                    {busy === 'apply' ? (
                      <span className="flex items-center gap-2">
                        <Loader2 size={13} className="animate-spin" /> Raising…
                      </span>
                    ) : (
                      'Raise for review'
                    )}
                  </button>
                </div>
              ) : (
                <div className="rounded-xl border border-ok/30 bg-ok/[0.06] p-3 text-[12.5px] text-ink-700">
                  Raised — <span className="figure">{result.queued ?? 0}</span> new,{' '}
                  <span className="figure">{result.updated ?? 0}</span> already open and updated
                  rather than duplicated. <strong>{result.concepts_written}</strong> concepts
                  written.
                </div>
              )}
            </>
          )}
        </div>
      )}
    </Section>
  )
}

function ProposalRow({ proposal }: { proposal: Proposal }) {
  const fromDoc = proposal.kind === 'passage_definition'
  const cite = proposal.citations?.[0]

  return (
    <div className="rounded-lg border border-ink-900/[0.08] bg-paper p-3">
      <div className="flex flex-wrap items-center gap-1.5">
        {fromDoc ? (
          <FileText size={13} className="shrink-0 text-brand-600" />
        ) : (
          <Database size={13} className="shrink-0 text-brand-600" />
        )}
        <span className="text-[12.5px] font-semibold text-ink-800">{proposal.target_title}</span>
        <Chip variant="hollow">{fromDoc ? 'defined in a document' : 'matches a table'}</Chip>
        <span className="ml-auto figure text-[12px] text-ink-600">
          {(proposal.confidence * 100).toFixed(0)}%
        </span>
      </div>

      <p className="mt-1 text-[11.5px] leading-snug text-ink-600">{proposal.rationale}</p>

      {/* The source sentence, not a paraphrase of it. A steward who cannot read
          what the document actually said will approve on the summary. */}
      {cite && (
        <div className="mt-2 rounded-md border-l-2 border-pwc-logo-bright/50 bg-ink-900/[0.02] py-1.5 pl-2.5 pr-2">
          <div className="flex items-center gap-1.5 text-[10px] uppercase tracking-wide text-ink-400">
            <Quote size={10} />
            page {cite.page_from}
            {cite.heading_path && <span className="normal-case">· {cite.heading_path}</span>}
          </div>
          <p className="mt-0.5 text-[11px] italic leading-snug text-ink-600">“{cite.quote}”</p>
        </div>
      )}

      {!fromDoc && (
        <div className="mt-1.5 truncate font-mono text-[10.5px] text-ink-400">
          {proposal.source_ref}
        </div>
      )}
    </div>
  )
}

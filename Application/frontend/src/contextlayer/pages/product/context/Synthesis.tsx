import { useState } from 'react'
import { Link } from 'react-router-dom'
import { ChevronRight, ExternalLink, Quote, Unlink } from 'lucide-react'
import { Badge, Chip, cx } from '../../../components/ui'
import { KIND_TONE } from './kinds'

/**
 * What came out — the right-hand column of the Studio.
 *
 * One line per artifact, because a reviewer scans a list and reads one item.
 * Click opens it in place: the sentence it was taken from, what it binds to, and
 * whether it can match anything at runtime.
 *
 * **The citation is always shown, never behind a control.** A refusal nobody can
 * trace is one that gets overridden by whoever complains loudest, and the moment
 * the quote costs a click is the moment people stop checking it.
 *
 * The route to the Atlas sits here rather than in the header because this is
 * where the question arises: you have just looked at what the run produced, and
 * the next thing you want is to see it in the graph beside everything else.
 */
export function Synthesis({
  artifacts, productId, counts, synced,
}: {
  artifacts: any[]
  productId: string
  counts?: { total?: number; approved?: number; unbound?: number }
  synced?: { concepts?: number; edges?: number } | null
}) {
  const [open, setOpen] = useState<string | null>(null)

  return (
    <div className="flex h-full flex-col">
      <div className="mb-2 flex flex-wrap items-center gap-1.5">
        <Chip>{counts?.total ?? artifacts.length} artifact(s)</Chip>
        {(counts?.approved ?? 0) > 0 && (
          <Badge tone="ok">{counts?.approved} enforcing</Badge>
        )}
        {(counts?.unbound ?? 0) > 0 && (
          <Chip title="Cannot match at runtime.">{counts?.unbound} unbound</Chip>
        )}
      </div>

      {artifacts.length === 0 ? (
        <p className="rounded-lg border border-dashed border-ink-900/15 p-4 text-center text-[11.5px] leading-relaxed text-ink-500">
          Nothing yet. Upload a policy on the left and the readers will propose
          what they find here.
        </p>
      ) : (
        <ul className="min-h-0 flex-1 space-y-1 overflow-y-auto pr-0.5">
          {artifacts.map((a) => {
            const kind = KIND_TONE[a.kind] ?? KIND_TONE.policy
            const isOpen = open === a.id
            const bound = (a.bindings ?? []).filter((b: any) => b.concept_id)
            return (
              <li key={a.id} className="rounded-lg border border-ink-900/10 bg-white">
                <button
                  type="button"
                  className="flex w-full items-start gap-2 px-2.5 py-2 text-left"
                  onClick={() => setOpen(isOpen ? null : a.id)}
                >
                  <span
                    className="mt-0.5 h-2 w-2 shrink-0 rounded-full"
                    style={{ background: kind.ring }}
                    aria-hidden
                  />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-[12px] font-medium text-ink-900">
                      {a.title}
                    </span>
                    <span className="mt-0.5 flex flex-wrap items-center gap-1">
                      <span className="text-[10px] text-ink-500">{kind.label}</span>
                      {a.state === 'approved' && <Badge tone="ok">enforcing</Badge>}
                      {!a.enforceable && (
                        <span className="inline-flex items-center gap-0.5 text-[10px] text-amber-800">
                          <Unlink size={9} /> unbound
                        </span>
                      )}
                    </span>
                  </span>
                  <ChevronRight
                    size={13}
                    className={cx(
                      'mt-0.5 shrink-0 text-ink-300 transition-transform',
                      isOpen && 'rotate-90',
                    )}
                  />
                </button>

                {isOpen && (
                  <div className="border-t border-ink-900/8 px-2.5 py-2">
                    <p className="text-[11.5px] leading-relaxed text-ink-700">
                      {a.statement}
                    </p>
                    {a.quote && (
                      <p className="mt-1.5 flex gap-1.5 border-l-2 border-ink-900/10 pl-2 text-[11px] italic leading-relaxed text-ink-500">
                        <Quote size={10} className="mt-0.5 shrink-0" />
                        <span>
                          {a.quote}
                          {a.source_document && (
                            <span className="not-italic"> — {a.source_document}</span>
                          )}
                        </span>
                      </p>
                    )}
                    {bound.length > 0 && (
                      <p className="mt-1.5 text-[10.5px] text-ink-600">
                        Governs{' '}
                        {bound.map((b: any, i: number) => (
                          <span key={i}>
                            {i > 0 && ', '}
                            <span className="font-medium text-ink-800">
                              {b.concept_title ?? b.mention}
                            </span>
                          </span>
                        ))}
                      </p>
                    )}
                  </div>
                )}
              </li>
            )
          })}
        </ul>
      )}

      <div className="mt-3 border-t border-ink-900/8 pt-2.5">
        {synced && (
          <p className="mb-1.5 text-[10.5px] text-emerald-700">
            {synced.concepts} concept(s) and {synced.edges} relationship(s) in the model.
          </p>
        )}
        <Link
          to={`/products/${productId}/atlas`}
          className="flex w-full items-center justify-center gap-1.5 rounded-lg border border-ink-900/15 bg-white px-3 py-2 text-[12px] font-semibold text-ink-800 transition-colors hover:border-ink-900/30"
        >
          Open the Atlas <ExternalLink size={12} />
        </Link>
      </div>
    </div>
  )
}

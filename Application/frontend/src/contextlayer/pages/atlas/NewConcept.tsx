import { useState } from 'react'
import { BookOpen, Boxes, Gavel, Loader2, Plus, Ruler, X } from 'lucide-react'
import { api, type HelixError } from '../../lib/api'
import { ErrorNote, cx } from '../../components/ui'

/**
 * Authoring a concept the sources cannot produce.
 *
 * Extraction can tell you a `salary` column exists. It cannot tell you that
 * *"attrition excludes interns"*, or what the business means by "active
 * customer" — those are written by a person, and without this the structured
 * editors could only ever edit what a compile happened to emit, which is the
 * smaller and less valuable half of a meaning layer.
 *
 * **Source Tables and Documents are absent from this list on purpose.** They
 * come from Connect and a compile; hand-writing one would let the Atlas and the
 * source disagree about what exists, and the source always wins that argument.
 */
const TYPES = [
  {
    key: 'Glossary Term',
    icon: BookOpen,
    blurb: 'A word the business uses, defined in the business’s own language.',
    example: 'Active Borrower · Attrition · Net Revenue',
  },
  {
    key: 'Metric',
    icon: Ruler,
    blurb: 'A number with a formula you can run against the source.',
    example: 'Average Facility Tenure · Breach Rate',
  },
  {
    key: 'Business Rule',
    icon: Gavel,
    blurb: 'A rule that governs an answer, with its authority and its dates.',
    example: 'Covenant Breach Escalation · Gratuity Eligibility',
  },
  {
    key: 'Entity',
    icon: Boxes,
    blurb: 'A thing the business recognises, grounded in the tables that hold it.',
    example: 'Counterparty · Employee · Facility',
  },
]

export function NewConcept({
  lakeId,
  productId,
  namespaces,
  onClose,
  onCreated,
}: {
  lakeId: string
  productId?: string
  namespaces?: string[]
  onClose: () => void
  onCreated: (id: string) => void
}) {
  const [nodeType, setNodeType] = useState<string | null>(null)
  const [title, setTitle] = useState('')
  const [description, setDescription] = useState('')
  const [namespace, setNamespace] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<HelixError | null>(null)

  async function submit() {
    if (!nodeType) return
    setBusy(true)
    setError(null)
    try {
      const r: any = await api.createConcept(lakeId, {
        node_type: nodeType,
        title: title.trim(),
        description: description.trim() || undefined,
        namespace: namespace || undefined,
        product_id: productId,
      })
      onCreated(r.id)
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="fixed inset-0 z-dialog flex items-center justify-center p-4">
      <div className="absolute inset-0 bg-ink-900/25 backdrop-blur-[2px] animate-fade-in" onClick={onClose} />
      <div className="relative w-full max-w-[620px] overflow-hidden rounded-2xl border border-ink-900/[0.10] bg-paper shadow-dialog animate-scale-in">
        <div className="flex items-start justify-between border-b border-ink-900/[0.07] px-5 py-4">
          <div>
            <h3 className="heading-intro">Author a concept</h3>
            <p className="mt-1 max-w-md text-[12px] leading-relaxed text-ink-500">
              Meaning the sources cannot produce.{' '}
              {productId ? (
                <>
                  It lands on <strong>this product’s own layer</strong>.
                </>
              ) : (
                <>
                  It lands on the lake’s <strong>shared layer</strong>, inherited by every product.
                </>
              )}
            </p>
          </div>
          <button onClick={onClose} className="btn btn-ghost !p-1.5" aria-label="Close">
            <X size={16} />
          </button>
        </div>

        <div className="max-h-[62vh] overflow-y-auto px-5 py-4">
          <div className="grid gap-2 sm:grid-cols-2">
            {TYPES.map((t) => (
              <button
                key={t.key}
                onClick={() => setNodeType(t.key)}
                className={cx(
                  'rounded-xl border p-3 text-left transition-all duration-interactive ease-swift',
                  nodeType === t.key
                    ? 'border-brand-500/50 bg-brand-50/60 shadow-card-soft'
                    : 'border-ink-900/[0.09] bg-paper hover:border-ink-900/[0.16] hover:shadow-card-soft',
                )}
              >
                <div className="flex items-center gap-2">
                  <t.icon size={15} className={nodeType === t.key ? 'text-brand-600' : 'text-ink-400'} />
                  <span className="text-[13px] font-semibold text-ink-900">{t.key}</span>
                </div>
                <p className="mt-1 text-[11.5px] leading-snug text-ink-500">{t.blurb}</p>
                <p className="mt-1 font-mono text-[10.5px] text-ink-400">{t.example}</p>
              </button>
            ))}
          </div>

          {nodeType && (
            <div className="mt-4 space-y-3.5 border-t border-ink-900/[0.06] pt-4 animate-fade-up">
              <label className="block">
                <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-500">
                  Name
                </span>
                <input
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                  placeholder={nodeType === 'Metric' ? 'Average Facility Tenure' : 'Active Borrower'}
                  className="field-input mt-1.5 w-full text-[13px]"
                  autoFocus
                />
              </label>

              <label className="block">
                <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-500">
                  Definition
                </span>
                <textarea
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                  rows={3}
                  placeholder="One or two sentences a new joiner would understand."
                  className="field-input mt-1.5 w-full resize-y text-[13px] leading-relaxed"
                />
                <span className="mt-1 block text-[11px] text-ink-400">
                  The rest — synonyms, formula, conditions, what it is NOT — is filled in on the
                  structured form that opens next.
                </span>
              </label>

              {(namespaces?.length ?? 0) > 0 && (
                <label className="block">
                  <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-500">
                    Namespace
                  </span>
                  <select
                    value={namespace}
                    onChange={(e) => setNamespace(e.target.value)}
                    className="field-input mt-1.5 w-full text-[13px]"
                  >
                    <option value="">none — sits above the source namespaces</option>
                    {namespaces!.map((n) => (
                      <option key={n} value={n}>
                        {n}
                      </option>
                    ))}
                  </select>
                </label>
              )}

              {error && <ErrorNote error={error} />}
            </div>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-3 border-t border-ink-900/[0.07] bg-paper-50 px-5 py-3.5">
          <button
            className="btn btn-brand"
            onClick={submit}
            disabled={busy || !nodeType || title.trim().length < 2}
          >
            {busy ? <Loader2 size={14} className="animate-spin" /> : <Plus size={14} />}
            Create and open
          </button>
          <span className="text-[11.5px] text-ink-400">
            Starts as a <strong className="text-ink-600">draft</strong> — authoring is
            not publishing.
          </span>
        </div>
      </div>
    </div>
  )
}

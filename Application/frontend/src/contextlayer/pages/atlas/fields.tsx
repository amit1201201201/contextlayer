import { useState } from 'react'
import { Plus, X } from 'lucide-react'
import { cx } from '../../components/ui'

/**
 * The field controls the structured editors are built from.
 *
 * **Nobody edits YAML.** Frontmatter is a storage format; the moment a domain
 * expert has to learn what a mapping key is, the people whose judgement the
 * platform actually depends on stop contributing. So every field kind the
 * backend's editor schema can declare has a control here shaped like the thing
 * it edits — chips for synonyms, clause rows for conditions, a date picker for
 * effective dates — and the raw view stays one click away, never the default.
 *
 * Each control is deliberately dumb: value in, value out, no fetching. The
 * forms above them own the data, so a control can be reused in the create
 * dialog and the edit form without either learning about the other.
 */

export function FieldShell({
  label,
  hint,
  required,
  children,
  wide,
}: {
  label: string
  hint?: string
  required?: boolean
  children: React.ReactNode
  wide?: boolean
}) {
  return (
    <label className={cx('block', wide && 'sm:col-span-2')}>
      <span className="flex items-baseline gap-1.5">
        <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-500">
          {label}
        </span>
        {required && (
          <span className="text-[11px] text-brand-600" title="Required for this concept type">
            required
          </span>
        )}
      </span>
      <div className="mt-1.5">{children}</div>
      {hint && <span className="mt-1 block text-[11px] leading-snug text-ink-400">{hint}</span>}
    </label>
  )
}

export function TextField({
  value,
  onChange,
  placeholder,
  mono,
}: {
  value: any
  onChange: (v: string) => void
  placeholder?: string
  mono?: boolean
}) {
  return (
    <input
      value={value ?? ''}
      onChange={(e) => onChange(e.target.value)}
      placeholder={placeholder}
      className={cx('field-input w-full text-[13px]', mono && 'font-mono !text-[12.5px]')}
    />
  )
}

export function RichText({
  value,
  onChange,
  placeholder,
}: {
  value: any
  onChange: (v: string) => void
  placeholder?: string
}) {
  return (
    <textarea
      value={value ?? ''}
      onChange={(e) => onChange(e.target.value)}
      placeholder={placeholder}
      rows={4}
      className="field-input w-full resize-y text-[13px] leading-relaxed"
    />
  )
}

export function DateField({ value, onChange }: { value: any; onChange: (v: string) => void }) {
  return (
    <input
      type="date"
      value={value ?? ''}
      onChange={(e) => onChange(e.target.value)}
      className="field-input w-full text-[13px]"
    />
  )
}

export function SelectField({
  value,
  onChange,
  options,
}: {
  value: any
  onChange: (v: string) => void
  options: string[]
}) {
  return (
    <select
      value={value ?? ''}
      onChange={(e) => onChange(e.target.value)}
      className="field-input w-full text-[13px]"
    >
      <option value="">—</option>
      {options.map((o) => (
        <option key={o} value={o}>
          {o}
        </option>
      ))}
    </select>
  )
}

/**
 * Synonym chips — discrete tokens rather than a comma-separated string, because
 * each is a candidate for a governed `synonym_of` edge rather than a substring
 * to match on.
 *
 * **They do not become edges by being typed here.** This docstring used to say
 * they did, and the field hint said so on screen; neither was true. The only
 * writer of `synonym_of` is reconciliation at MEDIATE, and query expansion walks
 * the edge — so *"churn"* finding *"attrition"* needs that decision, not this
 * field. Saying otherwise promised a retrieval behaviour an author had no way to
 * discover was missing.
 */
export function ChipsField({
  value,
  onChange,
  placeholder = 'Type and press Enter',
}: {
  value: any
  onChange: (v: string[]) => void
  placeholder?: string
}) {
  const items: string[] = Array.isArray(value) ? value : []
  const [draft, setDraft] = useState('')

  function add() {
    const v = draft.trim()
    if (!v || items.includes(v)) return setDraft('')
    onChange([...items, v])
    setDraft('')
  }

  return (
    <div className="rounded-lg border border-ink-900/[0.12] bg-paper p-2">
      <div className="flex flex-wrap gap-1.5">
        {items.map((it) => (
          <span key={it} className="chip chip-brand !py-1">
            {it}
            <button
              onClick={() => onChange(items.filter((x) => x !== it))}
              className="text-brand-600/60 transition-colors hover:text-brand-600"
              aria-label={`Remove ${it}`}
            >
              <X size={11} />
            </button>
          </span>
        ))}
        <input
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' || e.key === ',') {
              e.preventDefault()
              add()
            }
            if (e.key === 'Backspace' && !draft && items.length) onChange(items.slice(0, -1))
          }}
          onBlur={add}
          placeholder={items.length ? '' : placeholder}
          className="min-w-[140px] flex-1 border-0 bg-transparent px-1 py-1 text-[12.5px] outline-none placeholder:text-ink-300"
        />
      </div>
    </div>
  )
}

/**
 * The anti-definition — `{term, why, instead}`.
 *
 * It renders *above* the definition everywhere it is shown, and it is never
 * ranked out of a retrieval package. *"Attrition is not turnover"* is precisely
 * the correction a model needs and precisely what similarity search discards,
 * so it gets a first-class editor rather than a line in a body field.
 */
export function AntiDefinitionField({
  value,
  onChange,
}: {
  value: any
  onChange: (v: any[]) => void
}) {
  const items: any[] = Array.isArray(value) ? value : []

  function patch(i: number, key: string, v: string) {
    onChange(items.map((it, idx) => (idx === i ? { ...it, [key]: v } : it)))
  }

  return (
    <div className="space-y-2">
      {items.map((it, i) => (
        <div
          key={i}
          className="rounded-lg border-l-2 border-l-warn/50 border-y border-r border-ink-900/[0.08] bg-warn/[0.04] p-3"
        >
          <div className="flex items-center gap-2">
            <span className="text-[12px] font-semibold text-ink-700">Not</span>
            <input
              value={it.term ?? ''}
              onChange={(e) => patch(i, 'term', e.target.value)}
              placeholder="the thing it is confused with"
              className="field-input flex-1 !py-1 text-[12.5px]"
            />
            <button
              onClick={() => onChange(items.filter((_, idx) => idx !== i))}
              className="btn btn-ghost !p-1"
              aria-label="Remove"
            >
              <X size={13} />
            </button>
          </div>
          <input
            value={it.why ?? ''}
            onChange={(e) => patch(i, 'why', e.target.value)}
            placeholder="Why they are different"
            className="field-input mt-1.5 w-full !py-1 text-[12.5px]"
          />
          <input
            value={it.instead ?? ''}
            onChange={(e) => patch(i, 'instead', e.target.value)}
            placeholder="Use this instead"
            className="field-input mt-1.5 w-full !py-1 text-[12.5px]"
          />
        </div>
      ))}
      <button
        className="btn btn-light !text-[12px]"
        onClick={() => onChange([...items, { term: '', why: '', instead: '' }])}
      >
        <Plus size={12} /> Add what it is NOT
      </button>
    </div>
  )
}

/** Structured rule clauses — subject / operator / value, never prose. */
export function ClausesField({ value, onChange }: { value: any; onChange: (v: any[]) => void }) {
  const items: any[] = Array.isArray(value) ? value : []
  const OPS = ['=', '≠', '>', '>=', '<', '<=', 'in', 'not in', 'contains', 'is null', 'is not null']

  function patch(i: number, key: string, v: string) {
    onChange(items.map((it, idx) => (idx === i ? { ...it, [key]: v } : it)))
  }

  return (
    <div className="space-y-1.5">
      {items.map((it, i) => (
        <div key={i} className="flex items-center gap-1.5">
          {i > 0 && (
            <span className="w-8 shrink-0 text-[11px] font-semibold uppercase text-ink-400">
              and
            </span>
          )}
          {i === 0 && <span className="w-8 shrink-0 text-[11px] uppercase text-ink-400">when</span>}
          <input
            value={it.subject ?? ''}
            onChange={(e) => patch(i, 'subject', e.target.value)}
            placeholder="subject"
            className="field-input min-w-0 flex-1 !py-1 font-mono !text-[12px]"
          />
          <select
            value={it.operator ?? '='}
            onChange={(e) => patch(i, 'operator', e.target.value)}
            className="field-input !w-auto !py-1 !text-[12px]"
          >
            {OPS.map((o) => (
              <option key={o} value={o}>
                {o}
              </option>
            ))}
          </select>
          <input
            value={it.value ?? ''}
            onChange={(e) => patch(i, 'value', e.target.value)}
            placeholder="value"
            className="field-input min-w-0 flex-1 !py-1 font-mono !text-[12px]"
          />
          <button
            onClick={() => onChange(items.filter((_, idx) => idx !== i))}
            className="btn btn-ghost !p-1"
            aria-label="Remove clause"
          >
            <X size={13} />
          </button>
        </div>
      ))}
      <button
        className="btn btn-light !text-[12px]"
        onClick={() => onChange([...items, { subject: '', operator: '=', value: '' }])}
      >
        <Plus size={12} /> Add condition
      </button>
    </div>
  )
}

/** Free key/value pairs — extracted document fields, each with its excerpt. */
export function KeyValueField({ value, onChange }: { value: any; onChange: (v: any[]) => void }) {
  const items: any[] = Array.isArray(value) ? value : []

  function patch(i: number, key: string, v: string) {
    onChange(items.map((it, idx) => (idx === i ? { ...it, [key]: v } : it)))
  }

  return (
    <div className="space-y-1.5">
      {items.map((it, i) => (
        <div key={i} className="rounded-lg border border-ink-900/[0.08] bg-paper p-2.5">
          <div className="flex items-center gap-1.5">
            <input
              value={it.field ?? ''}
              onChange={(e) => patch(i, 'field', e.target.value)}
              placeholder="field"
              className="field-input w-[34%] !py-1 !text-[12px]"
            />
            <input
              value={it.value ?? ''}
              onChange={(e) => patch(i, 'value', e.target.value)}
              placeholder="value"
              className="field-input min-w-0 flex-1 !py-1 !text-[12px]"
            />
            <button
              onClick={() => onChange(items.filter((_, idx) => idx !== i))}
              className="btn btn-ghost !p-1"
              aria-label="Remove field"
            >
              <X size={13} />
            </button>
          </div>
          {/* The excerpt is what makes an extracted field checkable rather than
              asserted. Without it, a correction is one person's word against
              another's. */}
          <input
            value={it.excerpt ?? ''}
            onChange={(e) => patch(i, 'excerpt', e.target.value)}
            placeholder="Excerpt from the document this came from"
            className="field-input mt-1.5 w-full !py-1 !text-[11.5px] italic"
          />
        </div>
      ))}
      <button
        className="btn btn-light !text-[12px]"
        onClick={() => onChange([...items, { field: '', value: '', excerpt: '' }])}
      >
        <Plus size={12} /> Add extracted field
      </button>
    </div>
  )
}

/**
 * `authoritative_for`, **per attribute** — never per entity.
 *
 * Workday may be authoritative for grade while the salary register is
 * authoritative for amounts actually paid. Whole-entity ownership cannot
 * express that, and settlement arithmetic depends on it being expressible.
 */
export function AuthorityMatrixField({
  value,
  onChange,
  tables,
}: {
  value: any
  onChange: (v: any[]) => void
  tables: any[]
}) {
  const items: any[] = Array.isArray(value) ? value : []
  const columns = [...new Set(tables.flatMap((t) => t.columns.map((c: any) => c.name)))].sort()
  const sources = [...new Set(tables.map((t) => t.connection))]

  function patch(i: number, key: string, v: string) {
    onChange(items.map((it, idx) => (idx === i ? { ...it, [key]: v } : it)))
  }

  return (
    <div className="space-y-1.5">
      {items.map((it, i) => (
        <div key={i} className="flex items-center gap-1.5">
          <select
            value={it.attribute ?? ''}
            onChange={(e) => patch(i, 'attribute', e.target.value)}
            className="field-input min-w-0 flex-1 !py-1 font-mono !text-[12px]"
          >
            <option value="">attribute…</option>
            {columns.map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </select>
          <span className="shrink-0 text-[11px] text-ink-400">is owned by</span>
          <select
            value={it.source ?? ''}
            onChange={(e) => patch(i, 'source', e.target.value)}
            className="field-input min-w-0 flex-1 !py-1 !text-[12px]"
          >
            <option value="">source…</option>
            {sources.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
          <button
            onClick={() => onChange(items.filter((_, idx) => idx !== i))}
            className="btn btn-ghost !p-1"
            aria-label="Remove"
          >
            <X size={13} />
          </button>
        </div>
      ))}
      <button
        className="btn btn-light !text-[12px]"
        onClick={() => onChange([...items, { attribute: '', source: '' }])}
        disabled={columns.length === 0}
      >
        <Plus size={12} /> Assign an attribute
      </button>
      {columns.length === 0 && (
        <span className="block text-[11px] text-ink-400">
          Nothing to assign yet — this concept has no grounded tables.
        </span>
      )}
    </div>
  )
}

/** Join rules over the grounded tables. */
export function JoinsField({
  value,
  onChange,
  tables,
}: {
  value: any
  onChange: (v: any[]) => void
  tables: any[]
}) {
  const items: any[] = Array.isArray(value) ? value : []
  const cols = tables.flatMap((t) =>
    t.columns.map((c: any) => `${t.qualified}.${c.name}`),
  )

  function patch(i: number, key: string, v: string) {
    onChange(items.map((it, idx) => (idx === i ? { ...it, [key]: v } : it)))
  }

  return (
    <div className="space-y-1.5">
      {items.map((it, i) => (
        <div key={i} className="flex items-center gap-1.5">
          <input
            list="joinable-columns"
            value={it.left ?? ''}
            onChange={(e) => patch(i, 'left', e.target.value)}
            placeholder="left column"
            className="field-input min-w-0 flex-1 !py-1 font-mono !text-[11.5px]"
          />
          <span className="shrink-0 text-[12px] text-ink-400">=</span>
          <input
            list="joinable-columns"
            value={it.right ?? ''}
            onChange={(e) => patch(i, 'right', e.target.value)}
            placeholder="right column"
            className="field-input min-w-0 flex-1 !py-1 font-mono !text-[11.5px]"
          />
          <button
            onClick={() => onChange(items.filter((_, idx) => idx !== i))}
            className="btn btn-ghost !p-1"
            aria-label="Remove join"
          >
            <X size={13} />
          </button>
        </div>
      ))}
      <datalist id="joinable-columns">
        {cols.map((c) => (
          <option key={c} value={c} />
        ))}
      </datalist>
      <button
        className="btn btn-light !text-[12px]"
        onClick={() => onChange([...items, { left: '', right: '' }])}
      >
        <Plus size={12} /> Add join rule
      </button>
    </div>
  )
}

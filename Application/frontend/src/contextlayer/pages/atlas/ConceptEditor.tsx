import { useEffect, useState } from 'react'
import {
  AlertTriangle,
  Check,
  Code2,
  FileText,
  Loader2,
  Sparkles,
  X,
} from 'lucide-react'
import { api, useApi, type HelixError } from '../../lib/api'
import { PassagePanel } from './PassagePanel'
import { Badge, Chip, ErrorNote, Loading, cx } from '../../components/ui'
import {
  AntiDefinitionField,
  AuthorityMatrixField,
  ChipsField,
  ClausesField,
  DateField,
  FieldShell,
  JoinsField,
  KeyValueField,
  RichText,
  SelectField,
  TextField,
} from './fields'
import { FormulaField } from './FormulaField'

/**
 * The structured editor — **one drawer, five shapes**.
 *
 * The form is not hardcoded here. The backend serves an editor schema per node
 * type, so registering a custom type produces a working form instead of a raw
 * textarea, and the validation that runs on save reads from the same
 * declaration the form was built from. This component's whole job is to map a
 * declared field `kind` to a control and hand the values back unchanged.
 *
 * Two things are always visible rather than discoverable:
 *
 * * **What editing costs.** If the concept carries a certificate, the banner
 *   says the edit will reset it, before anything is typed. A steward should
 *   decide to edit knowing the price.
 * * **The raw view, one click away.** It is never the default — YAML is a
 *   storage format — but hiding it entirely would make the structured form feel
 *   like a cage to the people who do read frontmatter.
 */
export function ConceptEditor({
  lakeId,
  conceptId,
  onClose,
  onSaved,
}: {
  lakeId: string
  conceptId: string
  onClose: () => void
  onSaved?: () => void
}) {
  const { data, error, loading, reload } = useApi<any>(
    () => api.conceptEditor(lakeId, conceptId),
    [lakeId, conceptId],
  )
  const { data: grounded } = useApi<any>(
    () => api.groundedColumns(lakeId, conceptId),
    [lakeId, conceptId],
  )

  const [values, setValues] = useState<Record<string, any>>({})
  const [title, setTitle] = useState('')
  const [dirty, setDirty] = useState(false)
  const [busy, setBusy] = useState(false)
  const [saveError, setSaveError] = useState<HelixError | null>(null)
  const [saved, setSaved] = useState<any>(null)
  const [raw, setRaw] = useState(false)

  useEffect(() => {
    if (!data) return
    setValues(data.values ?? {})
    setTitle(data.concept?.title ?? '')
    setDirty(false)
    setSaved(null)
  }, [data])

  function set(key: string, v: any) {
    setValues((prev) => ({ ...prev, [key]: v }))
    setDirty(true)
    setSaved(null)
  }

  async function save() {
    setBusy(true)
    setSaveError(null)
    try {
      const r = await api.saveConcept(lakeId, conceptId, { title, values })
      setSaved(r)
      setDirty(false)
      reload()
      onSaved?.()
    } catch (e) {
      setSaveError(e as HelixError)
    } finally {
      setBusy(false)
    }
  }

  const concept = data?.concept
  const schema = data?.schema
  const isDocument = concept?.node_type === 'Document'

  return (
    <div className="fixed inset-0 z-drawer flex justify-end">
      <div className="absolute inset-0 bg-ink-900/25 backdrop-blur-[2px] animate-fade-in" onClick={onClose} />
      <div
        className={cx(
          'relative flex h-full flex-col bg-paper shadow-drawer animate-slide-in-right',
          // A document needs the source beside the extraction; a form does not.
          isDocument ? 'w-full max-w-[1180px]' : 'w-full max-w-[720px]',
        )}
      >
        {/* ---- header ------------------------------------------------- */}
        <div className="shrink-0 border-b border-ink-900/[0.07] px-6 py-4">
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="text-[11px] font-semibold uppercase tracking-[0.16em] text-brand-600">
                  {schema?.label ?? 'Concept'}
                </span>
                {concept?.layer === 'product' && <Chip variant="brand">product layer</Chip>}
                {concept?.lifecycle === 'draft' && (
                  <Badge tone="muted" title="Not retrievable until it is set active.">
                    draft
                  </Badge>
                )}
              </div>
              <input
                value={title}
                onChange={(e) => {
                  setTitle(e.target.value)
                  setDirty(true)
                }}
                className="heading-page mt-1 w-full border-0 bg-transparent p-0 outline-none focus:ring-0"
              />
              <div className="mt-0.5 font-mono text-[10.5px] text-ink-400">{concept?.path}</div>
            </div>
            <div className="flex shrink-0 items-center gap-1">
              <button
                className={cx('btn btn-ghost !px-2 !py-1.5', raw && 'bg-ink-900/[0.05]')}
                onClick={() => setRaw((v) => !v)}
                title="The stored frontmatter. Never the default — a storage format is not a UI."
              >
                <Code2 size={14} />
              </button>
              <button className="btn btn-ghost !p-1.5" onClick={onClose} aria-label="Close">
                <X size={16} />
              </button>
            </div>
          </div>

          {schema?.blurb && (
            <p className="mt-2 text-[12px] leading-relaxed text-ink-500">{schema.blurb}</p>
          )}


          {schema?.read_only_reason && (
            <div className="mt-3 flex items-start gap-2 rounded-lg border border-ink-900/[0.08] bg-paper px-3 py-2">
              <AlertTriangle size={14} className="mt-0.5 shrink-0 text-ink-400" />
              <span className="text-[11.5px] leading-relaxed text-ink-600">
                <strong className="text-ink-800">Structure is not editable here.</strong>{' '}
                {schema.read_only_reason}
              </span>
            </div>
          )}
        </div>

        {/* ---- body --------------------------------------------------- */}
        {/* A form scrolls as one column. A split view must NOT: each half owns
            its own scroll, or the source and the extraction drift out of step
            and the sticky section headings attach to the wrong container. */}
        <div
          className={cx(
            'min-h-0 flex-1',
            isDocument ? 'flex overflow-hidden' : 'overflow-y-auto',
          )}
        >
          {loading && (
            <div className="p-6">
              <Loading rows={5} />
            </div>
          )}
          {error && (
            <div className="p-6">
              <ErrorNote error={error} />
            </div>
          )}

          {/* Documents: source left, extraction right. Corrections are made on
              the EXTRACTION — never by retyping the document, which would put a
              second version of the source into the lake. */}
          {isDocument && concept && (
            <div className="flex w-1/2 shrink-0 flex-col border-r border-ink-900/[0.07] bg-paper-50">
              {/* Passages, not the flat body.
                  The body_md is a single run of text with no page, no section
                  and no way to cite it. It is still stored, and it is still what
                  a pre-passage document falls back to — but where passages exist
                  they are what a steward should be looking at, because they are
                  what the Gateway will actually quote. */}
              <PassagePanel lakeId={lakeId!} conceptId={conceptId!} />
            </div>
          )}

          {data && (
            <div
              className={cx(
                'p-6',
                // In the split view this half owns its own scroll, matching the
                // passage panel opposite it.
                isDocument && 'w-1/2 min-h-0 overflow-y-auto',
              )}
            >
              {raw ? (
                <pre className="overflow-x-auto rounded-lg border border-ink-900/[0.08] bg-paper p-4 font-mono text-[11.5px] leading-relaxed text-ink-700">
                  {JSON.stringify(values, null, 2)}
                </pre>
              ) : (
                <div className="grid gap-5 sm:grid-cols-2">
                  {(schema?.fields ?? []).map((f: any) => {
                    // `when` gates a field on another's value — currency only
                    // matters once the unit is a currency.
                    if (f.when && !Object.entries(f.when).every(([k, v]) => values[k] === v)) {
                      return null
                    }
                    return (
                      <FieldShell
                        key={f.key}
                        label={f.label}
                        hint={f.hint}
                        required={f.required}
                        wide={WIDE_KINDS.has(f.kind)}
                      >
                        <Control
                          field={f}
                          value={values[f.key]}
                          onChange={(v: any) => set(f.key, v)}
                          lakeId={lakeId}
                          grounded={grounded}
                        />
                      </FieldShell>
                    )
                  })}
                </div>
              )}
            </div>
          )}
        </div>

        {/* ---- footer ------------------------------------------------- */}
        <div className="shrink-0 border-t border-ink-900/[0.07] bg-paper-50 px-6 py-3.5">
          {saveError && (
            <div className="mb-3">
              <ErrorNote error={saveError} />
            </div>
          )}
          {saved && (
            <div className="mb-3 flex items-start gap-2 rounded-lg border border-ok/25 bg-ok/[0.05] px-3 py-2 text-[11.5px] leading-relaxed text-ink-700">
              <Check size={14} className="mt-0.5 shrink-0 text-ok" />
              <span>
                {saved.note ??
                  (saved.content_changed
                    ? 'Saved. The meaning changed.'
                    : 'Saved. Nothing about the meaning changed.')}
              </span>
            </div>
          )}
          <div className="flex flex-wrap items-center gap-3">
            <button className="btn btn-brand" onClick={save} disabled={busy || !dirty}>
              {busy ? <Loader2 size={14} className="animate-spin" /> : <Check size={14} />}
              Save
            </button>
            <button className="btn btn-light" onClick={onClose}>
              {dirty ? 'Discard' : 'Close'}
            </button>
            <span className="ml-auto flex items-center gap-1.5 text-[11px] text-ink-400">
              <Sparkles size={11} />
              Structured form — the stored frontmatter is never typed by hand.
            </span>
          </div>
        </div>
      </div>
    </div>
  )
}

/** Kinds that need the full width of the grid to be usable. */
const WIDE_KINDS = new Set([
  'richtext',
  'anti_definition',
  'formula',
  'clauses',
  'kv',
  'authority_matrix',
  'joins',
  'concept_refs',
])

function Control({
  field,
  value,
  onChange,
  lakeId,
  grounded,
}: {
  field: any
  value: any
  onChange: (v: any) => void
  lakeId: string
  grounded: any
}) {
  const tables: any[] = grounded?.tables ?? []

  switch (field.kind) {
    case 'richtext':
      return <RichText value={value} onChange={onChange} placeholder={field.hint} />
    case 'chips':
      return <ChipsField value={value} onChange={onChange} />
    case 'anti_definition':
      return <AntiDefinitionField value={value} onChange={onChange} />
    case 'clauses':
      return <ClausesField value={value} onChange={onChange} />
    case 'kv':
      return <KeyValueField value={value} onChange={onChange} />
    case 'authority_matrix':
      return <AuthorityMatrixField value={value} onChange={onChange} tables={tables} />
    case 'joins':
      return <JoinsField value={value} onChange={onChange} tables={tables} />
    case 'date':
      return <DateField value={value} onChange={onChange} />
    case 'select':
      return <SelectField value={value} onChange={onChange} options={field.options ?? []} />
    case 'formula':
      return (
        <FormulaField
          value={value}
          onChange={onChange}
          lakeId={lakeId}
          tables={tables}
          fromGroundingEdges={grounded?.from_grounding_edges}
          note={grounded?.note}
        />
      )
    case 'column_ref':
      return (
        <>
          <TextField value={value} onChange={onChange} mono placeholder="column name" />
          <datalist id="all-grounded-columns">
            {tables.flatMap((t) =>
              t.columns.map((c: any) => <option key={`${t.qualified}.${c.name}`} value={c.name} />),
            )}
          </datalist>
        </>
      )
    case 'citation':
      return <TextField value={value} onChange={onChange} placeholder="e.g. Credit Policy 2026 §7.3" />
    case 'concept_refs':
      return <ChipsField value={value} onChange={onChange} placeholder="Concept path, then Enter" />
    default:
      return <TextField value={value} onChange={onChange} />
  }
}

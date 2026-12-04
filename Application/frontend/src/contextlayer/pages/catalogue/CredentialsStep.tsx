import { useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertTriangle,
  Check,
  FolderOpen,
  HardDrive,
  Loader2,
  ShieldCheck,
  Upload,
  X,
} from 'lucide-react'
import { api, useApi, type HelixError } from '../../lib/api'
import { Chip, ErrorNote, cx } from '../../components/ui'
import { Panel } from '../../components/patterns'

/**
 * The credentials step — **method-first, not field-first**.
 *
 * The wizard previously rendered one hardcoded form: a connection URL and a
 * comma-separated schema list, for every connector. That is a Postgres form,
 * and choosing *Local Files & Folders* got it anyway — asking for a connection
 * string and a schema to read a folder of PDFs, and offering nowhere to put the
 * PDFs.
 *
 * Now the connector declares its auth methods and each method declares its
 * fields, and this renders whatever it is given. A connector added later gets a
 * working form with no change here.
 *
 * **The file connector gets one more thing, because a path is not enough.**
 * Its only field is a `root_path` — a folder *on the server*. Correct for a
 * mounted share, useless to somebody in a browser with documents on their
 * laptop. So there are two ways in, side by side and clearly labelled: upload
 * the files, or name a folder the server can already see.
 */
export function CredentialsStep({
  connector,
  name,
  onName,
  values,
  onValues,
  method,
  onMethod,
  busy,
  error,
  onBack,
  onSubmit,
}: {
  connector: any
  name: string
  onName: (v: string) => void
  values: Record<string, any>
  onValues: (v: Record<string, any>) => void
  method: string
  onMethod: (v: string) => void
  busy: boolean
  error: HelixError | null
  onBack: () => void
  onSubmit: () => void
}) {
  const methods: any[] = connector?.auth_methods ?? []
  const chosen = useMemo(
    () => methods.find((m) => m.key === method) ?? methods[0],
    [methods, method],
  )

  // Default the method and seed declared defaults, once per connector.
  useEffect(() => {
    if (!chosen) return
    if (chosen.key !== method) onMethod(chosen.key)
    const seeded: Record<string, any> = { ...values }
    let changed = false
    for (const f of chosen.fields ?? []) {
      if (seeded[f.name] === undefined && f.default !== undefined) {
        seeded[f.name] = f.default
        changed = true
      }
    }
    if (changed) onValues(seeded)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chosen?.key])

  const isFiles = connector?.kind === 'files'
  const missing = (chosen?.fields ?? []).filter(
    (f: any) => f.required && !String(values[f.name] ?? '').trim(),
  )

  return (
    <Panel
      title={`Connect to ${connector?.name ?? 'the source'}`}
      icon={<ShieldCheck size={15} />}
      /* One line. The claim that earns the trust is that there is no reveal
         endpoint anywhere in this product — but that is a fact about the API
         surface, not something a reader of this form can act on, so it sits in
         the hero's promise and in this comment rather than under the title. */
      sub="Secret material is written once and never returned."
    >
      <div className="grid gap-4 sm:max-w-2xl">
        <Field
          label="Display name"
          hint="The key is derived from this and never changes afterwards."
        >
          <input
            value={name}
            onChange={(e) => onName(e.target.value)}
            placeholder={isFiles ? 'e.g. Policy Library' : 'e.g. Lending Core'}
            className="field-input w-full"
          />
        </Field>

        {/* Method before fields. Which method you pick decides what you are
            asked for — the reverse produces a form full of inputs that only
            some authentication paths use. */}
        {methods.length > 1 && (
          <Field label="Authentication" hint="The fields below are this method's, and no others.">
            <div className="flex flex-wrap gap-2">
              {methods.map((m) => {
                // Some registry labels are a name plus a warning in one string
                // — FHIR's anonymous method is "Open server, no credential — an
                // open endpoint holding PHI is a breach". Set as one line it
                // wraps to four and the *name* becomes unfindable, so the head
                // is the button's name and the tail is demoted to the caution
                // line under it. Nothing is discarded; the warning is the whole
                // reason the label reads that way.
                const [head, ...rest] = String(m.label ?? m.key).split(/\s+—\s+/)
                const caution = rest.join(' — ')
                return (
                  <button
                    key={m.key}
                    onClick={() => {
                      onMethod(m.key)
                      onValues({})
                    }}
                    className={cx(
                      'max-w-[300px] rounded-lg border px-3 py-2 text-left transition-all duration-interactive ease-swift',
                      m.key === chosen?.key
                        ? 'border-brand-500/50 bg-brand-50/60'
                        : 'border-ink-900/[0.10] bg-paper hover:border-ink-900/[0.2]',
                    )}
                  >
                    <span className="block text-[12.5px] font-semibold text-ink-900">{head}</span>
                    {caution && (
                      <span className="mt-0.5 block text-[10.5px] leading-snug text-warn">
                        {caution}
                      </span>
                    )}
                    {m.secretless && !caution && (
                      <span className="mt-0.5 block text-[10.5px] text-ok">no secret stored</span>
                    )}
                  </button>
                )
              })}
            </div>
          </Field>
        )}
      </div>

      {isFiles && (
        <UploadPanel
          onUploaded={(rootPath) => onValues({ ...values, root_path: rootPath })}
          currentPath={values.root_path}
        />
      )}

      <div className="mt-5 grid gap-4 sm:max-w-2xl">
        {(chosen?.fields ?? []).map((f: any) => (
          <DeclaredField
            key={f.name}
            field={f}
            connectorKind={connector?.kind}
            value={values[f.name]}
            onChange={(v) => onValues({ ...values, [f.name]: v })}
          />
        ))}
      </div>

      {error && (
        <div className="mt-4 sm:max-w-2xl">
          <ErrorNote error={error} />
        </div>
      )}

      <div className="mt-5 flex flex-wrap items-center gap-3">
        <button className="btn btn-light" onClick={onBack}>
          Back
        </button>
        <button
          className="btn btn-brand"
          disabled={busy || !name.trim() || missing.length > 0}
          onClick={onSubmit}
        >
          {busy ? <Loader2 size={14} className="animate-spin" /> : null}
          {busy ? 'Testing…' : 'Save and test'}
        </button>
        <span className="text-[11.5px] text-ink-400">
          {missing.length > 0
            ? `Still needed: ${missing.map((f: any) => label(f)).join(', ')}`
            : 'Saving does not imply it works — the test decides.'}
        </span>
      </div>
    </Panel>
  )
}

function label(f: any): string {
  return String(f.label ?? f.name).replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase())
}

/** One field, rendered from what the connector declared about it. */
function DeclaredField({
  field,
  value,
  onChange,
  connectorKind,
}: {
  field: any
  value: any
  onChange: (v: any) => void
  connectorKind?: string
}) {
  // The registry is not consistent about its scalar spellings: the Postgres
  // connector declares `int`/`bool`, MongoDB declares `number`/`boolean`. Both
  // are the same two types, and treating only one spelling as known rendered
  // MongoDB's `tls` flag as a free-text box that a reader could type "yes" into
  // and have silently stored as a string. Aliased here rather than normalised
  // in the API, because the wire format is a published contract.
  const raw = String(field.type ?? 'string')
  const kind = raw === 'boolean' ? 'bool' : raw === 'number' ? 'int' : raw

  if (kind === 'bool') {
    return (
      <label className="flex items-start gap-2.5">
        <input
          type="checkbox"
          checked={Boolean(value ?? field.default)}
          onChange={(e) => onChange(e.target.checked)}
          className="mt-0.5 accent-brand-500"
        />
        <span>
          <span className="block text-[12.5px] font-medium text-ink-800">{label(field)}</span>
          {HINTS[field.name] && (
            <span className="mt-0.5 block text-[11px] leading-snug text-ink-400">
              {HINTS[field.name]}
            </span>
          )}
        </span>
      </label>
    )
  }

  const secret = kind === 'secret'
  return (
    <Field
      label={label(field) + (field.required ? '' : ' (optional)')}
      /* The full reasoning: the value goes to the vault as an envelope and the
         connection row keeps only a reference, so a dump of the row discloses
         nothing. That is the reassurance, and it is one sentence too long to
         print under every secret field on the form — the hint states the fact,
         the tooltip carries the mechanism. */
      hint={secret ? 'Goes straight to the vault.' : HINTS[field.name]}
      hintTitle={
        secret
          ? 'Stored as a vault envelope. The connection row keeps only a reference, so a dump of it discloses nothing.'
          : HINT_TITLES[field.name]
      }
    >
      <input
        value={value ?? ''}
        onChange={(e) => onChange(kind === 'int' ? Number(e.target.value) || '' : e.target.value)}
        type={secret ? 'password' : kind === 'int' ? 'number' : 'text'}
        placeholder={
          PLACEHOLDERS[`${connectorKind}.${field.name}`] ??
          PLACEHOLDERS[field.name] ??
          (field.default !== undefined ? String(field.default) : '')
        }
        className={cx(
          'field-input w-full',
          (secret || MONO.has(field.name)) && 'font-mono text-[12.5px]',
        )}
      />
    </Field>
  )
}

const MONO = new Set(['host', 'root_path', 'include_globs', 'identity_client_id'])

const PLACEHOLDERS: Record<string, string> = {
  host: 'db.internal.example.com',
  database: 'lending',
  username: 'helix_reader',
  root_path: '/mnt/share/policies',
  include_globs: '**/*.pdf, **/*.docx',
  identity_client_id: 'the managed identity’s client id',
}

/** One short line under the input. Never two. */
const HINTS: Record<string, string> = {
  root_path: 'A folder on the SERVER, not on your machine.',
  recursive: 'Walk sub-folders as well as the top level.',
  include_globs: 'Comma-separated. Empty takes every readable file.',
  require_ssl: 'Uncheck only for a local or on-prem source with no TLS listener.',
  username: 'A read-only role.',
}

/**
 * The part of each hint that is a justification rather than an instruction.
 *
 * Kept, because every one of these answers a question somebody has actually
 * asked — but on hover, not in the layout. `require_ssl` in particular:
 * discovery *refuses* to run over an unencrypted connection when it's checked,
 * and a reader connecting to a plain local Postgres needs to learn that from
 * the field rather than from a failed test with no obvious fix.
 */
const HINT_TITLES: Record<string, string> = {
  root_path:
    'Server-side path. Use the upload panel above if the documents are on your machine.',
  require_ssl: 'Discovery refuses to run over an unencrypted connection while this is checked.',
  username:
    'Read-only is measured, not assumed: the test attempts a write inside a transaction that is rolled back. Only the GRANT on this role makes the connection read-only.',
}

/**
 * The upload panel.
 *
 * It exists because the file connector's `root_path` is a server path, and the
 * person filling this form is in a browser. The server names the destination
 * folder; nothing about it comes from here.
 */
function UploadPanel({
  onUploaded,
  currentPath,
}: {
  onUploaded: (rootPath: string) => void
  currentPath?: string
}) {
  const { data: limits } = useApi<any>(() => api.uploadLimits(), [])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<HelixError | null>(null)
  const [dragging, setDragging] = useState(false)
  const inputRef = useRef<HTMLInputElement>(null)
  const folderRef = useRef<HTMLInputElement>(null)

  /**
   * One folder per connection, added to across uploads.
   *
   * Each call used to mint a new server folder and repoint the connection at
   * the newest, so uploading three files one at a time left a connection that
   * could see one of them — the other two sat on disk in folders nothing
   * referenced. The batch is held here and sent with every subsequent upload.
   */
  const [batch, setBatch] = useState<string | null>(null)
  const [stored, setStored] = useState<any[]>([])
  const [refused, setRefused] = useState<any[]>([])
  const [limitsNote, setLimitsNote] = useState<string | null>(null)

  async function send(files: FileList | File[] | null) {
    const list = Array.from(files ?? [])
    if (!list.length) return
    setBusy(true)
    setError(null)
    try {
      const r: any = await api.uploadDocuments(list, batch ?? undefined)
      setBatch(r.batch_id)
      // Accumulated, and de-duplicated by name: re-sending a file overwrites
      // it on disk, so showing it twice would misreport what is in the folder.
      setStored((prev) => {
        const byName = new Map(prev.map((f: any) => [f.filename, f]))
        ;(r.stored ?? []).forEach((f: any) => byName.set(f.filename, f))
        return [...byName.values()]
      })
      setRefused(r.refused ?? [])
      setLimitsNote(r.note ?? null)
      onUploaded(r.root_path)
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="mt-5 sm:max-w-2xl">
      <div className="mb-2 flex items-center gap-2">
        <Upload size={14} className="text-brand-600" />
        <span className="text-[12.5px] font-semibold text-ink-900">
          Upload documents from this machine
        </span>
      </div>

      <div
        onDragOver={(e) => {
          e.preventDefault()
          setDragging(true)
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => {
          e.preventDefault()
          setDragging(false)
          void send(e.dataTransfer.files)
        }}
        onClick={() => inputRef.current?.click()}
        className={cx(
          'cursor-pointer rounded-xl border-2 border-dashed px-5 py-7 text-center transition-colors duration-interactive',
          dragging
            ? 'border-brand-500 bg-brand-50/60'
            : 'border-ink-900/[0.14] bg-paper hover:border-brand-500/50 hover:bg-brand-50/30',
        )}
      >
        <input
          ref={inputRef}
          type="file"
          multiple
          hidden
          onChange={(e) => {
            void send(e.target.files)
            // Cleared so choosing the SAME file again still fires a change.
            e.target.value = ''
          }}
        />
        {/* A second input, because `webkitdirectory` turns a picker into a
            folder-only one — a single input cannot offer both. The comment here
            used to claim folder upload worked; the attribute was never set. */}
        <input
          ref={folderRef}
          type="file"
          multiple
          hidden
          // @ts-expect-error — non-standard, honoured by Chromium and WebKit.
          webkitdirectory=""
          directory=""
          onChange={(e) => {
            void send(e.target.files)
            e.target.value = ''
          }}
        />
        {busy ? (
          <span className="inline-flex items-center gap-2 text-[13px] text-ink-600">
            <Loader2 size={15} className="animate-spin" /> Uploading…
          </span>
        ) : (
          <>
            <FolderOpen size={22} className="mx-auto text-ink-300" />
            <div className="mt-2 text-[13px] font-medium text-ink-800">
              Drop files or a folder here
            </div>
            <div className="mt-2 flex items-center justify-center gap-2">
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation()
                  inputRef.current?.click()
                }}
                className="rounded-lg border border-ink-900/[0.14] bg-paper px-3 py-1.5 text-[12px] font-medium text-ink-700 transition hover:border-brand-500 hover:text-brand-600"
              >
                Choose files
              </button>
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation()
                  folderRef.current?.click()
                }}
                className="rounded-lg border border-ink-900/[0.14] bg-paper px-3 py-1.5 text-[12px] font-medium text-ink-700 transition hover:border-brand-500 hover:text-brand-600"
              >
                Choose a folder
              </button>
            </div>
            <div className="mt-1 text-[11.5px] text-ink-400">
              {limits
                ? `${limits.accepted.join(' · ')} — up to ${limits.max_files} files, ${Math.round(
                    limits.max_bytes_per_file / 1024 / 1024,
                  )} MB each`
                : 'Loading the limits…'}
            </div>
          </>
        )}
      </div>

      {/* Caps stated BEFORE somebody hits one. */}
      {limits?.note && (
        <p className="mt-1.5 text-[11px] leading-snug text-ink-400">{limits.note}</p>
      )}

      {error && (
        <div className="mt-3">
          <ErrorNote error={error} />
        </div>
      )}

      {stored.length > 0 && (
        <div className="mt-3 rounded-lg border border-ok/25 bg-ok/[0.05] px-3.5 py-3">
          <div className="flex flex-wrap items-center gap-2 text-[12.5px] font-semibold text-ink-900">
            <Check size={14} className="text-ok" />
            {stored.length} file{stored.length === 1 ? '' : 's'} in this folder
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation()
                inputRef.current?.click()
              }}
              className="ml-auto text-[11.5px] font-medium text-link hover:underline"
            >
              add more
            </button>
          </div>
          <div className="mt-1.5 flex flex-wrap gap-1">
            {stored.slice(0, 20).map((f: any) => (
              <Chip key={f.filename} variant="light">
                {f.filename}
              </Chip>
            ))}
            {stored.length > 20 && (
              <span className="text-[11px] text-ink-400">+{stored.length - 20} more</span>
            )}
          </div>

          {/* Refusals are shown WITH their reason. A file accepted here and
              found unreadable three screens later moves the bad news away from
              the person who could have fixed it.
              Only the LAST upload's refusals: a file refused, renamed and sent
              again should stop being reported as a problem. */}
          {refused.length > 0 && (
            <div className="mt-2.5 border-t border-ink-900/[0.07] pt-2.5">
              <div className="flex items-center gap-1.5 text-[11.5px] font-semibold text-warn">
                <AlertTriangle size={12} />
                {refused.length} refused in the last upload
              </div>
              <ul className="mt-1 space-y-0.5">
                {refused.map((r: any, i: number) => (
                  <li key={i} className="text-[11px] leading-snug text-ink-600">
                    <span className="font-mono">{r.filename}</span> — {r.why}
                  </li>
                ))}
              </ul>
            </div>
          )}

          {limitsNote && (
            <p className="mt-2 text-[11px] leading-snug text-ink-500">{limitsNote}</p>
          )}
        </div>
      )}

      <div className="mt-4 flex items-center gap-2">
        <span className="h-px flex-1 bg-ink-900/[0.08]" />
        <span className="text-[10.5px] font-semibold uppercase tracking-[0.1em] text-ink-400">
          or
        </span>
        <span className="h-px flex-1 bg-ink-900/[0.08]" />
      </div>

      {/* The second route in. It reads a mounted share in place — nothing is
          copied and the upload cap does not apply — which is the only sane
          shape for a document library that is already on a file server. */}
      <div
        className="mt-3 flex items-start gap-2 rounded-lg border border-ink-900/[0.08] bg-paper px-3.5 py-2.5"
        title="A mounted share is read in place: nothing is copied and no upload limit applies."
      >
        <HardDrive size={14} className="mt-0.5 shrink-0 text-ink-400" />
        <p className="text-[11.5px] leading-relaxed text-ink-600">
          <strong className="text-ink-800">Or name a folder the server already sees</strong> in the
          field below — read in place, no upload limit.
          {currentPath && (
            <>
              {' '}
              Currently <code className="font-mono text-[10.5px]">{currentPath}</code>
            </>
          )}
        </p>
      </div>
    </div>
  )
}

/**
 * One labelled input.
 *
 * `hintTitle` exists so a hint can be short on screen and complete on hover.
 * The alternative — printing the whole justification under every field — is
 * what turned this form into six paragraphs with inputs between them, and the
 * reader who wants the justification is a small minority of the readers who
 * have to scroll past it.
 */
function Field({
  label,
  hint,
  hintTitle,
  children,
}: {
  label: string
  hint?: string
  hintTitle?: string
  children: React.ReactNode
}) {
  return (
    <label className="block">
      <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-500">
        {label}
      </span>
      <div className="mt-1.5">{children}</div>
      {hint && (
        <span
          className={cx(
            'mt-1 block text-[11px] leading-snug text-ink-400',
            hintTitle && 'cursor-help decoration-dotted underline-offset-2 hover:underline',
          )}
          title={hintTitle}
        >
          {hint}
        </span>
      )}
    </label>
  )
}

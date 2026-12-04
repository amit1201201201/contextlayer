import { useCallback, useEffect, useMemo, useState } from 'react'
import * as Dialog from '@radix-ui/react-dialog'
import {
  AlertCircle, Download, FileText, Loader2, Plus, Search, X,
} from 'lucide-react'
import { cx } from '../../components/ui'
import { apiBlob, apiGet, apiPost, HelixError } from '../../lib/http'
import { PageHeader } from './Layout'

/**
 * Release Management, for both products.
 *
 * AgentCore's page is 890 lines and has a region selector, because a release
 * there can be cut against another region through the gateway. There is no
 * equivalent here -- the control plane IS the central plane -- so the selector
 * is a PRODUCT tab instead: AgentCore and Helix version independently, and
 * every call below carries `app`.
 *
 * The comparison table is the part worth reading. A release freezes the
 * package set at the moment it was cut, and the backend returns that frozen
 * copy joined against what each service reports today, so `status` says
 * whether a dependency moved since the release went out.
 */

const BASE = '/platform/v1/releases'
const ACTIVE_END_DATE = '9999-12-31'
type App = 'agentcore' | 'helix'
type Bump = 'major' | 'minor' | 'patch'

interface Release {
  id: string
  app: string
  version: string
  major: number
  minor: number
  patch: number
  release_notes: string | null
  document_file_name: string | null
  document_size: number | null
  document_uploaded_at: string | null
  start_date: string
  end_date: string
  created_at: string
  is_active: boolean
  has_document: boolean
  package_count: number
}

interface SnapshotRow {
  id: string
  name: string
  service_name: string
  package_type: 'managed' | 'transitive'
  released_version: string
  released_version_spec: string | null
  current_version: string | null
  status: 'unchanged' | 'upgraded' | 'downgraded' | 'removed' | 'changed'
}

const STATUS_TONE: Record<SnapshotRow['status'], string> = {
  unchanged: 'border-c-border text-c-muted-fg',
  upgraded: 'border-emerald-500/40 text-emerald-500',
  downgraded: 'border-amber-500/40 text-amber-500',
  removed: 'border-c-danger/40 text-c-danger',
  changed: 'border-blue-500/40 text-blue-400',
}

const BUMPS: { key: Bump; label: string; hint: string }[] = [
  { key: 'major', label: 'Major', hint: 'Breaking changes' },
  { key: 'minor', label: 'Minor', hint: 'New features' },
  { key: 'patch', label: 'Patch', hint: 'Fixes only' },
]

function message(err: unknown): string {
  const e = HelixError.from(err)
  if (e.status === 401) return 'Your session has expired. Sign in again.'
  if (e.status === 403) return 'That action is restricted to the platform operator.'
  return e.message || 'The control plane refused that.'
}

const bytes = (n: number | null) =>
  n == null ? '—' : n < 1024 ? `${n} B` : `${Math.round(n / 1024)} KB`
const day = (s: string | null) => (s ? s.slice(0, 10) : '—')

// --------------------------------------------------------------------------

export function ReleaseManagement() {
  const [app, setApp] = useState<App>('agentcore')
  const [releases, setReleases] = useState<Release[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [creating, setCreating] = useState(false)
  const [viewing, setViewing] = useState<Release | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      setReleases(await apiGet<Release[]>('', { app }, { base: BASE }))
      setError(null)
    } catch (e) {
      setError(message(e))
    } finally {
      setLoading(false)
    }
  }, [app])

  useEffect(() => {
    void load()
  }, [load])

  const current = releases.find((r) => r.is_active) ?? null

  return (
    <>
      <PageHeader
        title="Release Management"
        subtitle="Publish a release, attach its document, and freeze the package set that shipped with it — separately for each product."
        actions={
          <button
            onClick={() => setCreating(true)}
            className="inline-flex items-center gap-1.5 rounded-md bg-c-brand px-3 py-2 text-[13px] font-semibold text-white hover:opacity-90"
          >
            <Plus size={14} /> Create Release
          </button>
        }
      />

      {error && (
        <div className="mb-5 flex items-start gap-2.5 rounded-md border border-c-danger/30 bg-c-danger/[0.08] px-3 py-2.5">
          <AlertCircle size={15} className="mt-px shrink-0 text-c-danger" />
          <p className="text-[12.5px] text-c-fg">{error}</p>
        </div>
      )}

      <div className="mb-5 inline-flex overflow-hidden rounded-md border border-c-border">
        {(['agentcore', 'helix'] as const).map((a) => (
          <button
            key={a}
            onClick={() => setApp(a)}
            className={cx(
              'px-4 py-2 text-[13px] font-medium transition-colors',
              app === a ? 'bg-c-accent text-c-accent-fg' : 'text-c-muted-fg hover:bg-c-muted',
            )}
          >
            {a === 'helix' ? 'Context Helix' : 'Agent Fabric'}
          </button>
        ))}
      </div>

      {/* Current release */}
      <div className="mb-6 rounded-md border border-c-border bg-c-card p-4">
        <p className="mb-3 text-[11px] font-semibold uppercase tracking-[0.08em] text-c-muted-fg">
          Current Release
        </p>
        {loading ? (
          <span className="flex items-center gap-2 text-[13px] text-c-muted-fg">
            <Loader2 size={13} className="animate-spin" /> Loading…
          </span>
        ) : !current ? (
          <p className="text-[13px] text-c-muted-fg">
            {app} has never shipped a release. The first one is 1.0.0 whichever
            bump you choose.
          </p>
        ) : (
          <>
            <div className="flex flex-wrap items-center gap-3">
              <span className="text-[24px] font-semibold tracking-tight">
                v{current.version}
              </span>
              <span className="rounded-full border border-emerald-500/40 px-2 py-0.5 text-[11.5px] text-emerald-500">
                Active
              </span>
              <button
                onClick={() => setViewing(current)}
                className="ml-auto rounded-md border border-c-border px-3 py-1.5 text-[12.5px] hover:bg-c-muted"
              >
                View Release
              </button>
            </div>
            {current.release_notes && (
              <p className="mt-2 max-w-[80ch] text-[13px] text-c-muted-fg">
                {current.release_notes}
              </p>
            )}
            <dl className="mt-4 grid grid-cols-2 gap-4 sm:grid-cols-4">
              {[
                ['Start Date', day(current.start_date)],
                ['Document', current.document_file_name ?? '—'],
                ['Size', bytes(current.document_size)],
                ['Packages', String(current.package_count)],
              ].map(([k, v]) => (
                <div key={k}>
                  <dt className="text-[11px] uppercase tracking-[0.08em] text-c-muted-fg">
                    {k}
                  </dt>
                  <dd className="mt-0.5 truncate text-[13px]" title={v}>
                    {v}
                  </dd>
                </div>
              ))}
            </dl>
          </>
        )}
      </div>

      {/* History */}
      <p className="mb-2 text-[11px] font-semibold uppercase tracking-[0.08em] text-c-muted-fg">
        Release History
      </p>
      <div className="overflow-x-auto rounded-md border border-c-border">
        <table className="w-full min-w-[760px] border-collapse text-[13px]">
          <thead>
            <tr className="border-b border-c-border bg-c-muted/40">
              {['Version', 'Status', 'Document', 'Created', 'Packages', 'Notes', ''].map(
                (h, i) => (
                  <th
                    key={h || i}
                    className="px-3 py-2 text-left text-[11px] font-semibold uppercase tracking-[0.08em] text-c-muted-fg"
                  >
                    {h}
                  </th>
                ),
              )}
            </tr>
          </thead>
          <tbody>
            {loading ? (
              <tr>
                <td colSpan={7} className="px-3 py-6 text-c-muted-fg">
                  <span className="flex items-center gap-2">
                    <Loader2 size={13} className="animate-spin" /> Loading…
                  </span>
                </td>
              </tr>
            ) : releases.length === 0 ? (
              <tr>
                <td colSpan={7} className="px-3 py-8 text-center text-c-muted-fg">
                  No releases yet for {app}.
                </td>
              </tr>
            ) : (
              releases.map((r) => (
                <tr key={r.id} className="border-b border-c-border/60 last:border-0">
                  <td className="px-3 py-2.5 font-medium">v{r.version}</td>
                  <td className="px-3 py-2.5">
                    <span
                      className={cx(
                        'rounded-full border px-2 py-0.5 text-[11.5px]',
                        r.end_date === ACTIVE_END_DATE
                          ? 'border-emerald-500/40 text-emerald-500'
                          : 'border-c-border text-c-muted-fg',
                      )}
                    >
                      {r.end_date === ACTIVE_END_DATE ? 'Active' : 'Closed'}
                    </span>
                  </td>
                  <td className="max-w-[220px] truncate px-3 py-2.5 text-c-muted-fg">
                    {r.has_document ? r.document_file_name : 'Unavailable'}
                  </td>
                  <td className="px-3 py-2.5 text-c-muted-fg">{day(r.created_at)}</td>
                  <td className="px-3 py-2.5">{r.package_count}</td>
                  <td className="max-w-[260px] truncate px-3 py-2.5 text-c-muted-fg">
                    {r.release_notes || '—'}
                  </td>
                  <td className="px-3 py-2.5 text-right">
                    <button
                      onClick={() => setViewing(r)}
                      className="rounded-md border border-c-border px-2.5 py-1 text-[12px] hover:bg-c-muted"
                    >
                      View
                    </button>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      {creating && (
        <CreateRelease
          app={app}
          onClose={() => setCreating(false)}
          onDone={() => {
            setCreating(false)
            void load()
          }}
        />
      )}
      {viewing && <ViewRelease release={viewing} onClose={() => setViewing(null)} />}
    </>
  )
}

// --------------------------------------------------------------------------

function Modal({
  title,
  wide,
  onClose,
  children,
}: {
  title: string
  wide?: boolean
  onClose: () => void
  children: React.ReactNode
}) {
  return (
    <Dialog.Root open onOpenChange={(o) => !o && onClose()}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-40 bg-black/50" />
        <Dialog.Content
          data-console-dialog
          className={cx(
            'fixed left-1/2 top-1/2 z-50 max-h-[88vh] w-[92vw] -translate-x-1/2 -translate-y-1/2',
            'overflow-y-auto rounded-lg border border-c-border bg-c-card p-5 shadow-xl',
            wide ? 'max-w-[900px]' : 'max-w-[520px]',
          )}
        >
          <div className="mb-4 flex items-start justify-between gap-4">
            <Dialog.Title className="text-[16px] font-semibold">{title}</Dialog.Title>
            <Dialog.Close className="rounded p-1 text-c-muted-fg hover:bg-c-muted">
              <X size={16} />
            </Dialog.Close>
          </div>
          {children}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  )
}

function CreateRelease({
  app,
  onClose,
  onDone,
}: {
  app: App
  onClose: () => void
  onDone: () => void
}) {
  const [bump, setBump] = useState<Bump>('patch')
  const [notes, setNotes] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function submit() {
    if (!file) return
    setBusy(true)
    setError(null)
    try {
      // FormData, not JSON: lib/http leaves the Content-Type unset for it so
      // the browser can write its own multipart boundary. Setting the header
      // by hand is what breaks these uploads.
      const form = new FormData()
      form.append('app', app)
      form.append('bump_type', bump)
      if (notes.trim()) form.append('release_notes', notes.trim())
      form.append('document_file', file)
      await apiPost('/bump-with-document', form, { base: BASE })
      onDone()
    } catch (e) {
      setError(message(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal title={`Create ${app} release`} onClose={onClose}>
      {error && (
        <div className="mb-4 flex items-start gap-2.5 rounded-md border border-c-danger/30 bg-c-danger/[0.08] px-3 py-2.5">
          <AlertCircle size={15} className="mt-px shrink-0 text-c-danger" />
          <p className="text-[12.5px]">{error}</p>
        </div>
      )}

      <p className="mb-2 text-[12px] font-medium">Version bump</p>
      <div className="mb-4 grid grid-cols-3 gap-2">
        {BUMPS.map((b) => (
          <button
            key={b.key}
            onClick={() => setBump(b.key)}
            className={cx(
              'rounded-md border px-3 py-2.5 text-left transition-colors',
              bump === b.key
                ? 'border-c-accent bg-c-accent/10'
                : 'border-c-border hover:bg-c-muted',
            )}
          >
            <span className="block text-[13px] font-medium">{b.label}</span>
            <span className="block text-[11.5px] text-c-muted-fg">{b.hint}</span>
          </button>
        ))}
      </div>

      <label className="mb-1.5 block text-[12px] font-medium">Release notes</label>
      <textarea
        value={notes}
        onChange={(e) => setNotes(e.target.value)}
        rows={3}
        placeholder="What changed in this release?"
        className="mb-4 w-full rounded-md border border-c-border bg-c-bg px-3 py-2 text-[13px] text-c-fg placeholder:text-c-placeholder focus:border-c-ring focus:outline-none"
      />

      <label className="mb-1.5 block text-[12px] font-medium">
        Release document (.docx)
      </label>
      <input
        type="file"
        accept=".docx"
        onChange={(e) => setFile(e.target.files?.[0] ?? null)}
        className="mb-1 w-full rounded-md border border-c-border bg-c-bg px-3 py-2 text-[13px] file:mr-3 file:rounded file:border-0 file:bg-c-muted file:px-2 file:py-1 file:text-[12px] file:text-c-fg"
      />
      <p className="mb-5 text-[11.5px] text-c-muted-fg">
        Required. The document is stored with the release and the current
        package set is frozen alongside it.
      </p>

      <div className="flex justify-end gap-2">
        <button
          onClick={onClose}
          className="rounded-md border border-c-border px-3 py-2 text-[13px] hover:bg-c-muted"
        >
          Cancel
        </button>
        <button
          onClick={submit}
          disabled={!file || busy}
          className="inline-flex items-center gap-1.5 rounded-md bg-c-brand px-3 py-2 text-[13px] font-semibold text-white hover:opacity-90 disabled:opacity-50"
        >
          {busy && <Loader2 size={13} className="animate-spin" />} Publish
        </button>
      </div>
    </Modal>
  )
}

function ViewRelease({ release, onClose }: { release: Release; onClose: () => void }) {
  const [tab, setTab] = useState<'document' | 'packages'>('document')

  return (
    <Modal title={`${release.app} v${release.version}`} wide onClose={onClose}>
      <div className="mb-4 inline-flex overflow-hidden rounded-md border border-c-border">
        {(['document', 'packages'] as const).map((t) => (
          <button
            key={t}
            onClick={() => setTab(t)}
            className={cx(
              'px-4 py-2 text-[13px] font-medium capitalize transition-colors',
              tab === t ? 'bg-c-accent text-c-accent-fg' : 'text-c-muted-fg hover:bg-c-muted',
            )}
          >
            {t === 'document' ? 'Release Document' : `Packages (${release.package_count})`}
          </button>
        ))}
      </div>
      {tab === 'document' ? (
        <DocumentTab release={release} />
      ) : (
        <PackagesTab releaseId={release.id} />
      )}
    </Modal>
  )
}

function DocumentTab({ release }: { release: Release }) {
  const [html, setHtml] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!release.has_document) return
    apiGet<{ html: string }>(`/${release.id}/document/preview`, undefined, { base: BASE })
      .then((d) => setHtml(d.html))
      .catch((e) => setError(message(e)))
  }, [release.id, release.has_document])

  async function download() {
    const blob = await apiBlob(`/${release.id}/document/download`, undefined, { base: BASE })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = release.document_file_name ?? `${release.version}.docx`
    a.click()
    URL.revokeObjectURL(url)
  }

  if (!release.has_document) {
    return <p className="text-[13px] text-c-muted-fg">No document was attached.</p>
  }

  return (
    <>
      <div className="mb-3 flex flex-wrap items-center gap-3">
        <FileText size={15} className="text-c-muted-fg" />
        <span className="text-[13px]">{release.document_file_name}</span>
        <span className="text-[12px] text-c-muted-fg">
          {bytes(release.document_size)} · uploaded {day(release.document_uploaded_at)}
        </span>
        <button
          onClick={download}
          className="ml-auto inline-flex items-center gap-1.5 rounded-md border border-c-border px-3 py-1.5 text-[12.5px] hover:bg-c-muted"
        >
          <Download size={13} /> Download
        </button>
      </div>
      {error ? (
        <p className="text-[13px] text-c-danger">{error}</p>
      ) : html === null ? (
        <span className="flex items-center gap-2 text-[13px] text-c-muted-fg">
          <Loader2 size={13} className="animate-spin" /> Rendering…
        </span>
      ) : (
        // The backend escapes every character of document text before it
        // builds this HTML (app/api/releases.py:_docx_to_html) -- there is a
        // test that uploads a .docx containing a script tag and asserts it
        // comes back as &lt;script&gt;. Do not move that escaping here.
        <div
          className="prose-sm max-h-[52vh] overflow-y-auto rounded-md border border-c-border bg-c-bg p-4 text-[13px] leading-relaxed [&_h3]:mt-4 [&_h3]:font-semibold [&_p]:mb-2 [&_table]:w-full [&_td]:border [&_td]:border-c-border [&_td]:px-2 [&_td]:py-1"
          dangerouslySetInnerHTML={{ __html: html }}
        />
      )}
    </>
  )
}

function PackagesTab({ releaseId }: { releaseId: string }) {
  const [rows, setRows] = useState<SnapshotRow[] | null>(null)
  const [type, setType] = useState<'managed' | 'transitive'>('managed')
  const [service, setService] = useState('')
  const [query, setQuery] = useState('')
  const [changedOnly, setChangedOnly] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    apiGet<SnapshotRow[]>(`/${releaseId}/packages`, undefined, { base: BASE })
      .then(setRows)
      .catch((e) => setError(message(e)))
  }, [releaseId])

  const services = useMemo(
    () => [...new Set((rows ?? []).map((r) => r.service_name))].sort(),
    [rows],
  )

  const visible = useMemo(() => {
    const q = query.trim().toLowerCase()
    return (rows ?? []).filter(
      (r) =>
        r.package_type === type &&
        (!service || r.service_name === service) &&
        (!q || r.name.toLowerCase().includes(q)) &&
        (!changedOnly || r.status !== 'unchanged'),
    )
  }, [rows, type, service, query, changedOnly])

  if (error) return <p className="text-[13px] text-c-danger">{error}</p>
  if (rows === null) {
    return (
      <span className="flex items-center gap-2 text-[13px] text-c-muted-fg">
        <Loader2 size={13} className="animate-spin" /> Loading…
      </span>
    )
  }

  return (
    <>
      <div className="mb-3 flex flex-wrap items-center gap-2.5">
        <div className="inline-flex overflow-hidden rounded-md border border-c-border">
          {(['managed', 'transitive'] as const).map((t) => (
            <button
              key={t}
              onClick={() => setType(t)}
              className={cx(
                'px-3 py-1.5 text-[12.5px] font-medium capitalize',
                type === t ? 'bg-c-accent text-c-accent-fg' : 'text-c-muted-fg hover:bg-c-muted',
              )}
            >
              {t} ({rows.filter((r) => r.package_type === t).length})
            </button>
          ))}
        </div>

        <label className="relative">
          <Search size={13} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-c-muted-fg" />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search…"
            className="w-[180px] rounded-md border border-c-border bg-c-bg py-1.5 pl-7 pr-2 text-[12.5px] focus:border-c-ring focus:outline-none"
          />
        </label>

        <select
          value={service}
          onChange={(e) => setService(e.target.value)}
          className="rounded-md border border-c-border bg-c-bg px-2 py-1.5 text-[12.5px] focus:border-c-ring focus:outline-none"
        >
          <option value="">All services</option>
          {services.map((s) => (
            <option key={s} value={s}>
              {s}
            </option>
          ))}
        </select>

        <label className="ml-auto flex items-center gap-1.5 text-[12.5px] text-c-muted-fg">
          <input
            type="checkbox"
            checked={changedOnly}
            onChange={(e) => setChangedOnly(e.target.checked)}
          />
          Show changed only
        </label>
      </div>

      <div className="max-h-[48vh] overflow-auto rounded-md border border-c-border">
        <table className="w-full min-w-[680px] border-collapse text-[12.5px]">
          <thead className="sticky top-0 bg-c-card">
            <tr className="border-b border-c-border">
              {['Package', 'Service', 'Released Spec', 'Released', 'Current', 'Status'].map(
                (h) => (
                  <th
                    key={h}
                    className="px-3 py-2 text-left text-[11px] font-semibold uppercase tracking-[0.08em] text-c-muted-fg"
                  >
                    {h}
                  </th>
                ),
              )}
            </tr>
          </thead>
          <tbody>
            {visible.length === 0 ? (
              <tr>
                <td colSpan={6} className="px-3 py-6 text-center text-c-muted-fg">
                  {changedOnly ? 'Nothing changed since this release.' : 'Nothing matches.'}
                </td>
              </tr>
            ) : (
              visible.map((r) => (
                <tr key={r.id} className="border-b border-c-border/60 last:border-0">
                  <td className="px-3 py-2">
                    <code>{r.name}</code>
                  </td>
                  <td className="px-3 py-2 text-c-muted-fg">{r.service_name}</td>
                  <td className="px-3 py-2 text-c-muted-fg">
                    {r.released_version_spec ?? '*'}
                  </td>
                  <td className="px-3 py-2">{r.released_version}</td>
                  <td className="px-3 py-2">{r.current_version ?? '—'}</td>
                  <td className="px-3 py-2">
                    <span
                      className={cx(
                        'rounded-full border px-2 py-0.5 text-[11px] capitalize',
                        STATUS_TONE[r.status],
                      )}
                    >
                      {r.status}
                    </span>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
      <p className="mt-2 text-[12px] text-c-muted-fg">
        Showing {visible.length} of {rows.filter((r) => r.package_type === type).length} {type}
      </p>
    </>
  )
}

import { useCallback, useEffect, useMemo, useState } from 'react'
import { AlertCircle, Info, Loader2, RotateCcw, Save } from 'lucide-react'
import { cx } from '../../components/ui'
import { apiGet, apiPut, HelixError } from '../../lib/http'
import { PageHeader } from './Layout'

/**
 * Platform Configurations.
 *
 * These values are read by the token issuer on every mint -- change the
 * session timeout here and the next token's `exp` moves. That is the whole
 * point, and it is the thing a settings page usually gets wrong: saving into a
 * table nothing consults looks identical to working until somebody times a
 * session.
 *
 * The units mirror AgentCore's page (sec / min / hours / days) because the
 * numbers mean the same thing and an operator should not have to convert in
 * their head when comparing the two.
 */

const BASE = '/platform/v1/settings'

interface Setting {
  key: string
  value: string
  unit: string | null
  description: string | null
  updated_at?: string | null
}

const LABEL: Record<string, string> = {
  session_timeout: 'Session Timeout',
  refresh_timeout: 'Cookie Timeout',
  persistent_cookie: 'Persistent Cookie',
  redis_ttl: 'Redis TTL',
}

const UNITS = ['sec', 'min', 'hours', 'days']

function message(err: unknown): string {
  const e = HelixError.from(err)
  if (e.status === 403) return 'That action is restricted to the platform operator.'
  if (e.status === 401) return 'Your session has expired. Sign in again.'
  // 422 carries the reason the control plane refused it -- a floor, a ceiling
  // or an unknown key -- and it is more useful than anything invented here.
  return e.message || 'The control plane refused that.'
}

export function Settings() {
  const [rows, setRows] = useState<Setting[]>([])
  const [draft, setDraft] = useState<Record<string, { value: string; unit: string | null }>>({})
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [saved, setSaved] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const data = await apiGet<Setting[]>('', undefined, { base: BASE })
      setRows(data)
      setDraft(Object.fromEntries(data.map((s) => [s.key, { value: s.value, unit: s.unit }])))
      setError(null)
    } catch (e) {
      setError(message(e))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  const dirty = useMemo(
    () =>
      rows.some(
        (r) => draft[r.key] && (draft[r.key].value !== r.value || draft[r.key].unit !== r.unit),
      ),
    [rows, draft],
  )

  async function save() {
    setSaving(true)
    setError(null)
    setSaved(false)
    try {
      // The whole set, in one call. The control plane validates before it
      // writes anything, so one bad number leaves all four unchanged rather
      // than applying two of them.
      const updated = await apiPut<Setting[]>(
        '',
        { settings: rows.map((r) => ({ key: r.key, ...draft[r.key] })) },
        { base: BASE },
      )
      setRows(updated)
      setDraft(Object.fromEntries(updated.map((s) => [s.key, { value: s.value, unit: s.unit }])))
      setSaved(true)
    } catch (e) {
      setError(message(e))
    } finally {
      setSaving(false)
    }
  }

  return (
    <>
      <PageHeader
        title="Platform Configurations"
        subtitle="Configure system timeouts and session management."
        actions={
          <>
            <button
              onClick={() => void load()}
              className="inline-flex items-center gap-2 rounded-md border border-c-border px-3 py-1.5 text-[12.5px] font-medium hover:bg-c-muted"
            >
              <RotateCcw size={13} /> Reset to Defaults
            </button>
            <button
              onClick={() => void save()}
              disabled={!dirty || saving}
              className="inline-flex items-center gap-2 rounded-md bg-c-brand px-3 py-1.5 text-[12.5px] font-semibold text-white disabled:cursor-not-allowed disabled:opacity-40"
            >
              {saving ? <Loader2 size={13} className="animate-spin" /> : <Save size={13} />}
              Save Changes
            </button>
          </>
        }
      />

      {error && (
        <div className="mb-5 flex items-start gap-2.5 rounded-md border border-c-danger/30 bg-c-danger/[0.08] px-3 py-2.5">
          <AlertCircle size={15} className="mt-px shrink-0 text-c-danger" />
          <p className="text-[12.5px] text-c-fg">{error}</p>
        </div>
      )}

      <h2 className="mb-2 text-[15px] font-semibold">Timeouts</h2>

      <div className="overflow-x-auto rounded-md border border-c-border">
        <table className="w-full min-w-[720px] border-collapse text-[13px]">
          <thead>
            <tr className="border-b border-c-border bg-c-muted/40">
              {['Setting', 'Value', 'Unit', 'Description'].map((h) => (
                <th
                  key={h}
                  className="px-3 py-2 text-left text-[11px] font-semibold uppercase tracking-[0.08em] text-c-muted-fg"
                >
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {loading ? (
              <tr>
                <td colSpan={4} className="px-3 py-6 text-c-muted-fg">
                  <span className="flex items-center gap-2">
                    <Loader2 size={13} className="animate-spin" /> Loading…
                  </span>
                </td>
              </tr>
            ) : (
              rows.map((r) => {
                const d = draft[r.key] ?? { value: r.value, unit: r.unit }
                const isBool = r.unit === 'bool'
                return (
                  <tr key={r.key} className="border-b border-c-border/60 last:border-0">
                    <td className="px-3 py-3 font-medium">{LABEL[r.key] ?? r.key}</td>
                    <td className="px-3 py-3">
                      {isBool ? (
                        <button
                          role="switch"
                          aria-checked={d.value === 'true'}
                          onClick={() =>
                            setDraft((p) => ({
                              ...p,
                              [r.key]: { ...d, value: d.value === 'true' ? 'false' : 'true' },
                            }))
                          }
                          className={cx(
                            'relative h-5 w-9 rounded-full transition-colors',
                            d.value === 'true' ? 'bg-c-brand' : 'bg-c-muted',
                          )}
                        >
                          <span
                            className={cx(
                              'absolute top-0.5 h-4 w-4 rounded-full bg-paper transition-transform',
                              d.value === 'true' ? 'translate-x-[18px]' : 'translate-x-0.5',
                            )}
                          />
                        </button>
                      ) : (
                        <input
                          value={d.value}
                          inputMode="numeric"
                          onChange={(e) =>
                            setDraft((p) => ({ ...p, [r.key]: { ...d, value: e.target.value } }))
                          }
                          className="w-[110px] rounded-md border border-c-border bg-c-card px-2.5 py-1.5 text-[13px] text-c-fg focus:border-c-ring focus:outline-none"
                        />
                      )}
                    </td>
                    <td className="px-3 py-3 text-c-muted-fg">
                      {isBool ? (
                        '—'
                      ) : (
                        <select
                          value={d.unit ?? 'sec'}
                          onChange={(e) =>
                            setDraft((p) => ({ ...p, [r.key]: { ...d, unit: e.target.value } }))
                          }
                          className="rounded-md border border-c-border bg-c-card px-2 py-1.5 text-[13px] text-c-fg focus:border-c-ring focus:outline-none"
                        >
                          {UNITS.map((u) => (
                            <option key={u} value={u}>
                              {u}
                            </option>
                          ))}
                        </select>
                      )}
                    </td>
                    <td className="px-3 py-3 text-c-muted-fg">{r.description ?? '—'}</td>
                  </tr>
                )
              })
            )}
          </tbody>
        </table>
      </div>

      <div className="mt-5 flex items-start gap-2.5 rounded-md border border-blue-500/25 bg-blue-500/[0.07] px-3 py-2.5">
        <Info size={15} className="mt-px shrink-0 text-blue-400" />
        <p className="text-[12.5px] leading-relaxed text-c-fg">
          <strong>Important.</strong> These are read by the token issuer on every sign-in
          and refresh, so a change applies to the next token minted — not to
          sessions already open. Existing users pick the new values up on their
          next refresh cycle.
        </p>
      </div>

      {saved && !dirty && (
        <p className="mt-3 text-[12.5px] text-c-muted-fg">Saved.</p>
      )}
    </>
  )
}

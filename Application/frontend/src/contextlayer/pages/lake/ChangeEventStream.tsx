import { useEffect, useRef, useState } from 'react'
import { Radio, Trash2 } from 'lucide-react'
import { api, type HelixError } from '../../lib/api'
import { ErrorNote } from '../../components/ui'

/**
 * The Change Event Stream — a row changing, made visible.
 *
 * Every other Pulse screen argues that the pipeline works. This one is the
 * pipeline working: a poll against `GET .../pulse/events`, newest first, so
 * an operator who edits a row in the source can watch it appear here without
 * touching anything else. That is the entire point of building T1 — a demo
 * that never puts a real change on a real screen has not actually shown that.
 *
 * **DELETE is the one no polling tier can catch, so it is the one this screen
 * makes hardest to miss** — its own colour, its own icon, never folded into a
 * neutral "changed" bucket with INSERT and UPDATE.
 *
 * Polling, not a subscription: at demo scale a 2s interval is indistinguishable
 * from a socket and needs no new transport. Revisit if the row count outgrows
 * a plain `useEffect` interval before it outgrows this comment.
 */

interface StreamEvent {
  id: string
  connection_id: string
  connection_name: string
  connector_kind: string
  entity: string
  op: string | null
  capture_tier: string | null
  observed_at: string | null
  captured_at: string | null
  cursor: string | null
}

const OP_STYLE: Record<string, { label: string; className: string }> = {
  insert: { label: 'INSERT', className: 'text-ok bg-ok/[0.08] border-ok/25' },
  update: { label: 'UPDATE', className: 'text-brand-600 bg-brand-50 border-brand-200' },
  delete: { label: 'DELETE', className: 'text-danger bg-danger/[0.10] border-danger/40 font-bold' },
}

/** Second-level precision on purpose — "2 seconds ago" is the freshness proof;
 *  `ago()` elsewhere in the app collapses anything under a minute to "just now",
 *  which would erase the exact signal this screen exists to show. */
function secondsAgo(iso: string | null): string {
  if (!iso) return '—'
  const s = Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 1000))
  if (s < 2) return 'just now'
  if (s < 60) return `${s} seconds ago`
  if (s < 3600) return `${Math.floor(s / 60)}m ago`
  return `${Math.floor(s / 3600)}h ago`
}

export function ChangeEventStream({ lakeId, productId }: { lakeId: string; productId?: string }) {
  const [events, setEvents] = useState<StreamEvent[] | null>(null)
  const [error, setError] = useState<HelixError | null>(null)
  const [, forceTick] = useState(0)
  const inflight = useRef(false)

  useEffect(() => {
    let live = true

    async function poll() {
      if (inflight.current) return
      inflight.current = true
      try {
        const res: any = await api.pulseEvents(lakeId, productId, 50)
        if (live) {
          setEvents(res.events ?? [])
          setError(null)
        }
      } catch (e) {
        if (live) setError(e as HelixError)
      } finally {
        inflight.current = false
      }
    }

    void poll()
    const dataTimer = window.setInterval(poll, 2000)
    // A separate, faster tick just to re-render "N seconds ago" labels between
    // polls — otherwise a 2s-old event visibly sits at the same label for 2s.
    const clockTimer = window.setInterval(() => forceTick((n) => n + 1), 1000)
    return () => {
      live = false
      window.clearInterval(dataTimer)
      window.clearInterval(clockTimer)
    }
  }, [lakeId, productId])

  const latest = events?.[0]

  return (
    <div className="rounded-xl border border-ink-900/[0.07] bg-paper">
      <div className="flex items-center justify-between border-b border-ink-900/[0.06] px-5 py-3.5">
        <div className="flex items-center gap-2">
          <Radio size={15} className="text-brand-500" />
          <span className="font-serif text-[15px] text-ink-900">Change Event Stream</span>
        </div>
        <span className="text-[11px] text-ink-400">
          {latest
            ? `last event ${secondsAgo(latest.captured_at)}`
            : events ? 'no events captured yet' : 'connecting…'}
        </span>
      </div>

      {error && (
        <div className="p-4">
          <ErrorNote error={error} />
        </div>
      )}

      {events && events.length === 0 && !error && (
        <div className="px-5 py-8 text-center text-[12.5px] text-ink-400">
          No changes captured yet. Edit a row on a T1-connected source and it
          will appear here within a few seconds — nothing here is a snapshot.
        </div>
      )}

      {events && events.length > 0 && (
        <div className="max-h-[420px] overflow-y-auto">
          <table className="tbl">
            <thead>
              <tr>
                <th>Entity</th>
                <th>Operation</th>
                <th>Source</th>
                <th>Tier</th>
                <th className="!text-right">When</th>
              </tr>
            </thead>
            <tbody>
              {events.map((e) => {
                const op = OP_STYLE[(e.op ?? '').toLowerCase()] ?? {
                  label: (e.op ?? '?').toUpperCase(),
                  className: 'text-ink-500 bg-ink-900/[0.04] border-ink-900/10',
                }
                const isDelete = (e.op ?? '').toLowerCase() === 'delete'
                return (
                  <tr key={e.id} className={isDelete ? 'bg-danger/[0.03]' : undefined}>
                    <td className="font-mono text-[12px] text-ink-800">{e.entity}</td>
                    <td>
                      <span
                        className={`inline-flex items-center gap-1 rounded-md border px-1.5 py-0.5 text-[10.5px] font-semibold tracking-wide ${op.className}`}
                      >
                        {isDelete && <Trash2 size={10} />}
                        {op.label}
                      </span>
                    </td>
                    <td className="text-[12px] text-ink-500">{e.connection_name}</td>
                    <td className="text-[11px] text-ink-400">{e.capture_tier ?? '—'}</td>
                    <td
                      className="text-right text-[11.5px] text-ink-500"
                      style={{ fontVariantNumeric: 'tabular-nums' }}
                    >
                      {secondsAgo(e.captured_at)}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

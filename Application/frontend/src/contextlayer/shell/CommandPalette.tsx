import { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { CornerDownLeft, Search } from 'lucide-react'
import { AREAS } from './nav'
import { cx } from '../components/ui'
import { api } from '../lib/api'

/**
 * The ⌘K palette — federated over concepts, lakes, products, connections and
 * ledger entries, scope-filtered server-side.
 *
 * Navigation targets resolve locally and instantly; content results come from
 * the search endpoint. When that endpoint is not built yet the palette still
 * navigates and **says** the content half is unavailable, rather than silently
 * returning only sections and implying the lake is empty.
 */
interface Hit {
  kind: string
  id?: string
  title: string
  subtitle?: string
  route: string
}

export function CommandPalette({ onClose }: { onClose: () => void }) {
  const navigate = useNavigate()
  const inputRef = useRef<HTMLInputElement>(null)
  const [q, setQ] = useState('')
  const [remote, setRemote] = useState<Hit[]>([])
  const [remoteAvailable, setRemoteAvailable] = useState(true)
  const [cursor, setCursor] = useState(0)

  useEffect(() => inputRef.current?.focus(), [])

  const local: Hit[] = useMemo(() => {
    const needle = q.trim().toLowerCase()
    return AREAS.filter(
      (a) => !needle || a.label.toLowerCase().includes(needle) || a.question.toLowerCase().includes(needle),
    ).map((a) => ({ kind: 'section', title: a.label, subtitle: a.question, route: a.to }))
  }, [q])

  useEffect(() => {
    const needle = q.trim()
    if (needle.length < 2) {
      setRemote([])
      return
    }
    let cancelled = false
    const t = window.setTimeout(async () => {
      try {
        const res: any = await api.search(needle)
        if (cancelled) return
        setRemoteAvailable(true)
        setRemote(
          (res?.results ?? []).map((r: any) => ({
            kind: r.kind,
            id: r.id,
            title: r.title ?? r.name ?? r.path,
            subtitle: r.subtitle ?? r.path ?? r.scope_path,
            route: r.route ?? routeFor(r),
          })),
        )
      } catch {
        if (!cancelled) {
          setRemoteAvailable(false)
          setRemote([])
        }
      }
    }, 180)
    return () => {
      cancelled = true
      window.clearTimeout(t)
    }
  }, [q])

  const hits = useMemo(() => [...local, ...remote], [local, remote])

  useEffect(() => setCursor(0), [q])

  function go(h: Hit) {
    onClose()
    navigate(h.route)
  }

  return (
    <div className="fixed inset-0 z-[100] flex items-start justify-center pt-[12vh]">
      <div className="absolute inset-0 bg-ink-900/25 backdrop-blur-[2px]" onClick={onClose} />
      <div
        className="relative w-full max-w-[620px] overflow-hidden border border-ink-900/[0.12] bg-paper shadow-overlay"
        onKeyDown={(e) => {
          if (e.key === 'Escape') onClose()
          if (e.key === 'ArrowDown') {
            e.preventDefault()
            setCursor((c) => Math.min(c + 1, hits.length - 1))
          }
          if (e.key === 'ArrowUp') {
            e.preventDefault()
            setCursor((c) => Math.max(c - 1, 0))
          }
          if (e.key === 'Enter' && hits[cursor]) {
            e.preventDefault()
            go(hits[cursor])
          }
        }}
      >
        <div className="flex items-center gap-3 border-b border-ink-900/[0.08] px-4 py-3">
          <Search size={16} className="shrink-0 text-ink-300" />
          <input
            ref={inputRef}
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="Search sections, lakes, products, concepts, connections…"
            className="min-w-0 flex-1 bg-transparent text-[14px] text-ink-900 placeholder:text-ink-300 focus:outline-none"
          />
          <kbd className="border border-ink-900/10 bg-paper-100 px-1.5 py-px font-mono text-[9.5px] text-ink-400">
            esc
          </kbd>
        </div>

        <div className="max-h-[52vh] overflow-y-auto py-1.5">
          {hits.length === 0 && (
            <div className="px-4 py-8 text-center text-[12.5px] text-ink-400">
              Nothing matches “{q}”.
            </div>
          )}
          {hits.map((h, i) => (
            <button
              key={`${h.kind}-${h.route}-${i}`}
              onMouseEnter={() => setCursor(i)}
              onClick={() => go(h)}
              className={cx(
                'flex w-full items-center gap-3 px-4 py-2 text-left transition-colors',
                i === cursor ? 'bg-brand-500/[0.08]' : 'hover:bg-ink-900/[0.03]',
              )}
            >
              <span className="w-[86px] shrink-0 font-mono text-[9.5px] uppercase tracking-[0.08em] text-ink-300">
                {h.kind}
              </span>
              <span className="min-w-0 flex-1">
                <span className="block truncate text-[13px] font-medium text-ink-900">{h.title}</span>
                {h.subtitle && (
                  <span className="block truncate text-[11px] text-ink-400">{h.subtitle}</span>
                )}
              </span>
              {i === cursor && <CornerDownLeft size={13} className="shrink-0 text-brand-500" />}
            </button>
          ))}
        </div>

        {!remoteAvailable && q.trim().length >= 2 && (
          <div className="border-t border-ink-900/[0.08] bg-paper-50 px-4 py-2 text-[11px] text-ink-400">
            Content search is unavailable — showing navigation only. Lakes and concepts are not
            being searched.
          </div>
        )}
      </div>
    </div>
  )
}

function routeFor(r: any): string {
  switch (r.kind) {
    case 'lake':
      return `/lakes/${r.id}`
    case 'product':
      return `/operations/products/${r.id}`
    case 'connection':
      return `/catalogue/connections/${r.id}`
    case 'concept':
      return `/lakes/${r.lake_id}/atlas/concepts/${r.id}`
    // `ledger_entry` was here and is gone with the Decision ledger. No backend
    // returns that kind, and `/governance/ledger/:id` was never a route -- a
    // result of that shape navigated nowhere.
    default:
      return '/dashboard'
  }
}

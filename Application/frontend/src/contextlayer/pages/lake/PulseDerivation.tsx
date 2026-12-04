import { useState } from 'react'
import {
  ArrowDownToLine,
  CircleAlert,
  Database,
  GitBranch,
  Loader2,
  Radio,
  ShieldQuestion,
  Waves,
} from 'lucide-react'

import { api, useApi, type HelixError } from '../../lib/api'
import { Badge, Chip, ErrorNote, cx } from '../../components/ui'
import { GlassBar, GlassCard, GlassHeading, GlassStat, Parallelogram } from '../../components/Glass'

/**
 * Pulse — freshness, and the line between data and meaning.
 *
 * The screen has one job: make *"data flows; meaning waits for a human"*
 * something an operator watches happen, rather than a slogan in a document. So
 * the demonstration is a control, not a diagram — press it and see 500 row
 * changes pass silently while one column change stops and names what it affects.
 *
 * **Capture tier is shown as it is.** A connector polling every five minutes is
 * T4, and the row says *"NOT live"* in as many words. Badging it `live` because
 * the word tests better is how a team learns to distrust every other badge on
 * the screen — and this product's whole proposition is that its badges mean
 * something.
 *
 * **`deletes_detectable` is surfaced by name.** It is the flag teams forget and
 * the one that silently corrupts a lake: a source whose deletes are invisible
 * accumulates concepts grounded in rows that no longer exist, and nothing
 * anywhere reports it.
 */

interface Conn {
  id: string
  name: string
  kind: string
  capture_tier: string | null
  status: string
  objects: number
  deletes_detectable: boolean
  tier_meaning: { label?: string; latency?: string; honest?: string }
}

interface Gated {
  id: string
  title: string
  summary: string
  state: string
  kinds: string[]
  event_count: number | null
  concepts: Array<{ path: string; title: string; node_type: string; depth: number }>
}

interface Overview {
  connections: Conn[]
  gated: Gated[]
}

interface DeriveResult {
  events_seen: number
  events_debounced: number
  data_level_flowed: number
  meaning_level_gated: number
  concepts_impacted: number
  rule: string
}

export function PulseDerivation({ lakeId, productId }: { lakeId: string; productId?: string }) {
  const { data, error, loading, reload } = useApi<Overview>(
    () => api.pulseOverview(lakeId, productId),
    [lakeId, productId],
  )
  const [demo, setDemo] = useState<{ flowed?: DeriveResult; gated?: DeriveResult }>({})
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState<HelixError | null>(null)

  const resource = data?.gated?.[0]?.title?.split(' changed')[0]

  async function demonstrate() {
    if (!resource) return
    setBusy(true)
    setFailed(null)
    try {
      const [flowed, gated] = await Promise.all([
        api.derivePulse(lakeId, {
          events: Array.from({ length: 500 }, () => ({
            kind: 'row_changed',
            resource,
          })),
          dry_run: true,
        }) as Promise<DeriveResult>,
        api.derivePulse(lakeId, {
          events: [{ kind: 'column_type_changed', resource }],
          dry_run: true,
        }) as Promise<DeriveResult>,
      ])
      setDemo({ flowed, gated })
    } catch (e) {
      setFailed(e as HelixError)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="space-y-6">
      {error && <ErrorNote error={error} />}
      {loading && (
        <div className="flex items-center gap-2 px-1 py-6 text-[12.5px] text-ink-500">
          <Loader2 size={14} className="animate-spin" /> Reading capture state…
        </div>
      )}

      {data && (
        <>
          {/* ---- the rule, demonstrated rather than asserted ---- */}
          <section>
            <GlassHeading
              title="Data flows; meaning waits for a human"
              icon={<Waves size={15} />}
              right={
                <button
                  type="button"
                  onClick={demonstrate}
                  disabled={busy || !resource}
                  className="btn-brand rounded-lg px-3.5 py-1.5 text-[12px] font-semibold disabled:opacity-50"
                >
                  {busy ? (
                    <span className="flex items-center gap-2">
                      <Loader2 size={12} className="animate-spin" /> Running…
                    </span>
                  ) : (
                    'Show me'
                  )}
                </button>
              }
            />
            {failed && <ErrorNote error={failed} />}

            <div className="grid gap-3 sm:grid-cols-2">
              <GlassCard className="p-4">
                <div className="flex items-center gap-2">
                  <ArrowDownToLine size={14} className="text-ok" />
                  <span className="text-[12.5px] font-semibold text-ink-800">
                    500 row changes
                  </span>
                </div>
                {demo.flowed ? (
                  <>
                    <div
                      className="mt-2 text-[30px] font-semibold leading-none text-ink-800"
                      style={{ fontVariantNumeric: 'tabular-nums' }}
                    >
                      {demo.flowed.data_level_flowed}
                    </div>
                    <p className="mt-1 text-[11.5px] leading-relaxed text-ink-500">
                      flowed silently. Nothing gated, nothing to review.{' '}
                      <span className="text-ink-600">
                        {demo.flowed.events_debounced} debounced into one unit of work
                      </span>{' '}
                      — a bulk load must not flood the queue.
                    </p>
                  </>
                ) : (
                  <p className="mt-2 text-[11.5px] text-ink-400">
                    Press “Show me” to run this against the live graph.
                  </p>
                )}
              </GlassCard>

              <GlassCard emphasis={demo.gated ? 'strong' : 'none'} className="p-4">
                <div className="flex items-center gap-2">
                  <ShieldQuestion size={14} className="text-brand-600" />
                  <span className="text-[12.5px] font-semibold text-ink-800">
                    1 column type change
                  </span>
                </div>
                {demo.gated ? (
                  <>
                    <div
                      className="mt-2 text-[30px] font-semibold leading-none text-ink-800"
                      style={{ fontVariantNumeric: 'tabular-nums' }}
                    >
                      {demo.gated.concepts_impacted}
                    </div>
                    <p className="mt-1 text-[11.5px] leading-relaxed text-ink-500">
                      concepts affected, found by walking{' '}
                      <code className="text-ink-600">grounded_in</code> outwards. One review
                      item is raised naming every one — a count without the names is a
                      notification, not a task.
                    </p>
                  </>
                ) : (
                  <p className="mt-2 text-[11.5px] text-ink-400">
                    The same button runs both, so the contrast is one action.
                  </p>
                )}
              </GlassCard>
            </div>
          </section>

          {/* ---- what has actually been gated ---- */}
          {data.gated.length > 0 && (
            <section>
              <GlassHeading
                title="Waiting for a person"
                icon={<GitBranch size={15} />}
                sub="Each one names the concepts affected and how far from the change they sit."
              />
              <div className="space-y-2">
                {data.gated.map((g) => (
                  <GlassCard key={g.id} className="p-3.5">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge tone={g.state === 'open' ? 'brand' : 'muted'}>{g.state}</Badge>
                      {g.kinds.map((k) => (
                        <Chip key={k} variant="hollow">
                          {k.replace(/_/g, ' ')}
                        </Chip>
                      ))}
                      {g.event_count ? (
                        <span className="text-[11px] text-ink-500">
                          {g.event_count} events collapsed
                        </span>
                      ) : null}
                    </div>
                    <div className="mt-1.5 text-[12.5px] font-medium text-ink-800">
                      {g.title}
                    </div>
                    <p className="mt-0.5 text-[11.5px] leading-snug text-ink-500">{g.summary}</p>

                    <div className="mt-2.5 space-y-1">
                      {g.concepts.map((c) => (
                        <div key={c.path} className="flex items-center gap-2">
                          {/* Depth drawn, not merely stated — the chain is the
                              argument for why a distant concept is affected. */}
                          <span className="flex shrink-0 items-center gap-0.5">
                            {Array.from({ length: c.depth }).map((_, i) => (
                              <Parallelogram
                                key={i}
                                className="h-1.5 w-2.5"
                                tone={i === c.depth - 1 ? '#FF5100' : '#FF510055'}
                              />
                            ))}
                          </span>
                          <span className="text-[11.5px] text-ink-700">{c.title}</span>
                          <Chip variant="hollow">{c.node_type}</Chip>
                          <span className="ml-auto text-[10.5px] text-ink-400">
                            {c.depth} hop{c.depth === 1 ? '' : 's'} away
                          </span>
                        </div>
                      ))}
                    </div>
                  </GlassCard>
                ))}
              </div>
            </section>
          )}

          {/* ---- capture tiers, stated honestly ---- */}
          <section>
            <GlassHeading
              title="How each source is watched"
              icon={<Radio size={15} />}
              sub="Reported as it is. A five-minute poll is not live, and calling it live would make every other badge here worthless."
            />
            <div className="space-y-2">
              {data.connections.map((c) => {
                const live = ['T1', 'T2', 'T6'].includes(c.capture_tier ?? '')
                return (
                  <GlassCard key={c.id} className="flex flex-wrap items-center gap-3 p-3">
                    <Database size={14} className="shrink-0 text-ink-400" />
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-[12.5px] font-medium text-ink-800">
                        {c.name}
                      </span>
                      <span className="block text-[11px] text-ink-500">
                        {c.tier_meaning.label ?? c.capture_tier} · {c.objects} objects
                      </span>
                    </span>
                    <Chip variant={live ? 'ink' : 'hollow'}>
                      {c.capture_tier ?? '—'} · {c.tier_meaning.latency ?? 'unknown'}
                    </Chip>
                    {!c.deletes_detectable && (
                      <span
                        className="flex items-center gap-1 text-[11px] text-warn"
                        title="A source whose deletes are invisible accumulates concepts grounded in rows that no longer exist."
                      >
                        <CircleAlert size={12} /> deletes invisible
                      </span>
                    )}
                    <span
                      className={cx(
                        'shrink-0 text-[11px]',
                        live ? 'text-ok' : 'text-ink-500',
                      )}
                    >
                      {c.tier_meaning.honest}
                    </span>
                  </GlassCard>
                )
              })}
            </div>
          </section>

          {/* ---- the shape of the estate ---- */}
          <section>
            <GlassHeading title="Capture across the estate" icon={<Waves size={15} />} />
            <div className="grid gap-3 sm:grid-cols-3">
              <GlassStat
                label="Sources"
                value={data.connections.length}
                hint="connected and discoverable"
              />
              <GlassStat
                label="Gated for review"
                value={data.gated.filter((g) => g.state === 'open').length}
                emphasis={data.gated.some((g) => g.state === 'open') ? 'strong' : 'none'}
                hint="meaning changes waiting for a person"
              />
              <GlassStat
                label="Deletes invisible"
                value={data.connections.filter((c) => !c.deletes_detectable).length}
                hint="sources that cannot tell you when a row goes"
              />
            </div>
            <div className="mt-3">
              <GlassBar
                segments={[
                  {
                    label: 'live capture',
                    value: data.connections.filter((c) =>
                      ['T1', 'T2', 'T6'].includes(c.capture_tier ?? ''),
                    ).length,
                    color: '#FF5100',
                  },
                  {
                    label: 'polled',
                    value: data.connections.filter((c) => c.capture_tier === 'T4').length,
                    color: '#FDBE87',
                  },
                  {
                    label: 'snapshot diff',
                    value: data.connections.filter((c) => c.capture_tier === 'T5').length,
                    color: '#E8E4DE',
                  },
                ]}
              />
            </div>
          </section>
        </>
      )}
    </div>
  )
}

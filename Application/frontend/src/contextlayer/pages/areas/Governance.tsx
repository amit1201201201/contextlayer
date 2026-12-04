import { useState } from 'react'
import { Link } from 'react-router-dom'
import { Fingerprint, FileCheck2, Plug, ScrollText, ShieldAlert, Siren } from 'lucide-react'
import { api, useApi } from '../../lib/api'
import { Badge, Empty, ErrorNote, Loading, NotBuilt, PageHeader, Section, Segmented } from '../../components/ui'
import type { HelixErrorShape } from '../../components/ui'
import { ago } from './Dashboard'

/**
 * Section 6 · Governance — *"was it allowed?"*
 *
 * This section had **no route at all** in the previous build, which left about
 * a dozen specified surfaces unreachable. It is deliberately separate from
 * Observability (§5), and the separation is structural rather than tidiness:
 *
 * · §5 answers *why was this **slow*** from traces that are ~2% sampled and
 *   expire in 7–30 days. §6 answers *why was this **allowed*** from the
 *   Decision Ledger, which is total, hash-chained and kept 13 months hot with
 *   seven years in WORM.
 * · A merged page invites a compliance number sourced from a sampled span —
 *   which is exactly the thing the observability ruling forbids.
 * · A `ledger.read` holder — an external auditor on a one-month grant — gets
 *   **this section and nothing else**. Merged, they would either receive
 *   infrastructure telemetry they must not see, or land somewhere mostly blank.
 *
 * The one link between them runs **one direction only**: a ledger entry
 * deep-links to its trace, and renders *"trace expired"* honestly when the
 * trace is gone. A trace never links back, because that link must always
 * resolve and a ledger entry outlives every trace.
 */
export function Governance() {
  const [view, setView] = useState<
    'approvals' | 'ledger' | 'audit' | 'posture' | 'shares'
  >('approvals')
  // WHO READS OUR CONTEXT, across everything. The only question the Consumers
  // page answered that a per-product Share dialog cannot: a share belongs to
  // a product, and "across the estate" belongs here.
  const { data: sharesData } = useApi<any>(() => api.allShares(), [])
  const { data: chain } = useApi<any>(() => api.verifyLedger(), [])
  const { data: inbox, error: inboxError, loading: inboxLoading } =
    useApi<any>(() => api.approvalsInbox({ limit: 50 }), [])
  const { data, error, loading } = useApi<any>(() => api.ledger({ limit: 100 }), [])

  return (
    <div className="space-y-5 animate-fade-up">
      <PageHeader
        eyebrow="Governance"
        title="Decision ledger"
        sub="Review the complete audit trail of governed decisions."
        right={
          <Segmented
            value={view}
            onChange={setView}
            options={[
              {
                value: 'approvals',
                label: inbox?.counts?.inbox
                  ? `Approvals (${inbox.counts.inbox})`
                  : 'Approvals',
              },
              { value: 'ledger', label: 'Decision Ledger' },
              { value: 'audit', label: 'Audit Explorer' },
              { value: 'posture', label: 'Compliance' },
              {
                value: 'shares',
                label: sharesData?.count ? `Shares (${sharesData.count})` : 'Shares',
              },
            ]}
          />
        }
      />

      {view === 'approvals' && (
        <ApprovalsInboxView
          data={inbox}
          error={inboxError}
          loading={inboxLoading}
        />
      )}

      {view === 'ledger' && (
        <>
          {chain && (
            <div
              className={`flex flex-wrap items-center gap-3 rounded-xl border px-4 py-3 ${
                chain.ok ? 'border-ok/25 bg-ok/[0.05]' : 'border-danger/30 bg-danger/[0.06]'
              }`}
            >
              <Fingerprint size={16} className={chain.ok ? 'text-ok' : 'text-danger'} />
              <span className="text-[13px] font-semibold text-ink-900">
                {chain.ok
                  ? `Hash chain intact across ${chain.checked} entries.`
                  : `Chain broken at seq ${chain.broken_at_seq}.`}
              </span>
              <span className="text-[11.5px] leading-snug text-ink-500">
                {chain.ok
                  ? 'Each entry’s hash covers the one before it, so altering a row invalidates every entry after it. Verification is a scan, not a trust exercise — and it is immutable even to a Super Admin.'
                  : chain.reason}
              </span>
            </div>
          )}

          <Section
            title="Decision Ledger"
            icon={<ScrollText size={15} />}
            sub="Append-only. 13 months hot, seven years WORM."
            bodyClass="p-0"
          >
            {loading && <Loading rows={6} />}
            {error && (
              <div className="p-5">
                <ErrorNote error={error} />
              </div>
            )}
            {data && (data.entries ?? []).length === 0 && (
              <Empty
                title="No ledger entries yet."
              />
            )}
            {data && (data.entries ?? []).length > 0 && (
              <div className="overflow-x-auto">
                <table className="tbl">
                  <thead>
                    <tr>
                      <th>#</th>
                      <th>Event</th>
                      <th>Actor</th>
                      <th>Subject</th>
                      <th>Hash</th>
                      <th>When</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.entries.map((e: any) => (
                      <tr key={e.id}>
                        <td className="font-mono text-[11.5px] text-ink-400">{e.seq}</td>
                        <td className="font-mono text-[11.5px] text-ink-800">{e.event_type}</td>
                        <td>
                          {/* Dual attribution — never the machine alone, never
                              the human alone. An AI-executed act is never
                              anonymous and never orphaned. */}
                          {e.actor_type === 'autopilot' ? (
                            <span className="text-[11.5px] text-brand-600">
                              via Autopilot · on behalf of {String(e.on_behalf_of ?? '—').slice(0, 8)}
                            </span>
                          ) : (
                            <span className="text-[11.5px] text-ink-500">{e.actor_type}</span>
                          )}
                        </td>
                        <td className="text-[11.5px] text-ink-500">{e.subject_kind ?? '—'}</td>
                        <td className="font-mono text-[10.5px] text-ink-300">{e.hash}</td>
                        <td className="text-[11px] text-ink-400">{ago(e.at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Section>
        </>
      )}

      {view === 'audit' && (
        <Section title="Unified Audit Explorer" icon={<FileCheck2 size={15} />}>
          <NotBuilt
            what="Cross-plane correlation chain and evidence export"
          />
        </Section>
      )}

      {view === 'posture' && (
        <div className="grid gap-5 lg:grid-cols-2">
          <Section title="Anti-Pattern Shield" icon={<ShieldAlert size={15} />}>
            <NotBuilt what="Compiled rulesets with per-rule hit and false-positive rates" />
          </Section>
          <Section title="Compliance posture" icon={<Siren size={15} />}>
            <NotBuilt what="SOC 2 · ISO 27001 · GDPR / DPDP · AI governance" />
          </Section>
        </div>
      )}

      {/* READ-ONLY, DELIBERATELY. Every share is created and revoked on its own
          product's row in Operations, so there is exactly one way to make one.
          A second mutation surface here would be a second place to look when a
          credential turns out to be live and nobody remembers granting it. */}
      {view === 'shares' && (
        <Section title="Who reads this estate" icon={<Plug size={15} />}>
          {!sharesData ? (
            <Loading />
          ) : (sharesData.shares ?? []).length === 0 ? (
            <Empty title="Nothing outside Helix reads a product yet." />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-[12px]">
                <thead>
                  <tr className="text-left text-[10.5px] uppercase tracking-[0.1em] text-ink-500">
                    <th className="px-3 py-2">Consumer</th>
                    <th className="px-3 py-2">Product</th>
                    <th className="px-3 py-2">Env</th>
                    <th className="px-3 py-2">May do</th>
                    <th className="px-3 py-2">Owner</th>
                    <th className="px-3 py-2">State</th>
                    <th className="px-3 py-2">Last seen</th>
                  </tr>
                </thead>
                <tbody>
                  {(sharesData.shares ?? []).map((sh: any) => (
                    <tr key={sh.id} className="border-t border-ink-900/[0.06]">
                      <td className="px-3 py-2">
                        <div className="font-medium text-ink-900">{sh.name}</div>
                        <div className="font-mono text-[10.5px] text-ink-400">{sh.client_id}</div>
                      </td>
                      <td className="px-3 py-2">
                        <Link
                          to={`/products/${sh.product_id}`}
                          className="text-ink-700 underline-offset-2 hover:underline"
                        >
                          {sh.product}
                        </Link>
                      </td>
                      <td className="px-3 py-2">
                        <Badge tone={sh.stage === 'prod' ? 'info' : 'warn'}>
                          {String(sh.stage).toUpperCase()}
                        </Badge>
                      </td>
                      <td className="px-3 py-2">
                        <div className="flex flex-wrap gap-1">
                          {(sh.scopes ?? []).map((sc: string) => (
                            <span
                              key={sc}
                              className="rounded bg-ink-900/[0.05] px-1.5 py-0.5 font-mono text-[10px] text-ink-600"
                            >
                              {sc}
                            </span>
                          ))}
                        </div>
                      </td>
                      <td className="px-3 py-2 text-ink-600">{sh.owner ?? '—'}</td>
                      <td className="px-3 py-2">
                        <Badge
                          tone={
                            sh.state === 'active'
                              ? 'ok'
                              : sh.state === 'revoked'
                                ? 'danger'
                                : 'warn'
                          }
                        >
                          {sh.state === 'pending_approval' ? 'waiting' : sh.state}
                        </Badge>
                      </td>
                      {/* NEVER USED is different from used long ago, and an
                          auditor asking "what is live but idle?" needs to tell
                          them apart. */}
                      <td className="px-3 py-2 text-ink-500">
                        {sh.last_seen_at ? sh.last_seen_at.slice(0, 10) : 'never used'}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Section>
      )}
    </div>
  )
}

/**
 * The approvals inbox. PHASE E of HELIX-RBAC-PLAN.md.
 *
 * THREE LISTS, NOT ONE, and the separation is the point. "Awaiting you" is
 * what this person must decide; "unassigned" is work nobody owns because no
 * approver was bound at the scope when it was raised; "you raised" is what
 * they asked somebody else for. A single merged list buries the actionable
 * half -- which is the mistake AgentCore's Approvals screen learned not to
 * make.
 *
 * ORDERED OLDEST FIRST for the two queues, because a queue sorted
 * newest-first hides the thing that has waited longest behind everything
 * raised since. "You raised" is newest-first: there, recency is what you want.
 */
function ApprovalsInboxView({
  data,
  error,
  loading,
}: {
  data: any
  error: HelixErrorShape | null
  loading: boolean
}) {
  if (loading) return <Loading />
  if (error) return <ErrorNote error={error} />
  if (!data) return null

  const queues: { key: string; title: string; sub: string; rows: any[] }[] = [
    {
      key: 'inbox',
      title: 'Awaiting your decision',
      sub: 'Raised by somebody else and routed to you. Oldest first.',
      rows: data.inbox ?? [],
    },
    {
      key: 'unassigned',
      title: 'Unassigned',
      sub:
        'No approver was bound at the scope when these were raised — a ' +
        'workspace mid-handover. They are shown rather than hidden, because ' +
        'work nobody owns is exactly the work that gets lost.',
      rows: data.unassigned ?? [],
    },
    {
      key: 'raised',
      title: 'You raised',
      sub: 'What you asked somebody else to decide. Most recent first.',
      rows: data.raised ?? [],
    },
  ]

  return (
    <div className="space-y-5">
      {queues.map((q) => (
        <Section key={q.key} title={q.title} sub={q.sub}>
          {q.rows.length === 0 ? (
            <Empty
              title="Nothing here"
              detail={
                q.key === 'inbox'
                  ? 'No decision is waiting on you.'
                  : q.key === 'unassigned'
                    ? 'Every pending request has an owner.'
                    : 'You have not raised anything.'
              }
            />
          ) : (
            <ul className="divide-y divide-line/60">
              {q.rows.map((r: any) => (
                <li key={r.id} className="flex flex-wrap items-center gap-3 py-3">
                  <Badge>{String(r.subject_type).replace(/_/g, ' ')}</Badge>
                  <span className="font-mono text-xs text-muted">
                    {String(r.subject_id).slice(0, 8)}
                  </span>
                  {r.scope_path && (
                    <span className="font-mono text-xs text-muted">{r.scope_path}</span>
                  )}
                  {/* THE FLAG IS SHOWN, ALWAYS. A decision that skipped review
                      is the one an access review is looking for, and hiding it
                      behind a filter is how it stops being noticed. */}
                  {r.self_approved && <Badge tone="warn">self-approved</Badge>}
                  <Badge tone={r.decision === 'pending' ? 'info' : 'ok'}>
                    {r.decision}
                  </Badge>
                  <span className="ml-auto text-xs text-muted">
                    {r.requested_at ? ago(r.requested_at) : ''}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </Section>
      ))}
    </div>
  )
}

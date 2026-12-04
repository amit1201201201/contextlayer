import { useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import {
  CheckCheck,
  CheckCircle2,
  ChevronRight,
  ArrowRight,
  Clock,
  Cpu,
  Eye,
  Handshake,
  Inbox,
  KeyRound,
  Loader2,
  Lock,
  Rocket,
  Scale,
  ShieldCheck,
  Split,
  Trash2,
  TriangleAlert,
  Undo2,
  UserCheck,
  X,
} from 'lucide-react'
import { api, getSession, useApi, type HelixError, type ProductDeletionRequest } from '../../lib/api'
import { ConfirmDialog } from '../../components/ConfirmDialog'
import { Badge, Chip, Empty, ErrorNote, Loading, cx } from '../../components/ui'
import { useCapability } from '../../lib/capabilities'
import {
  BrandBand,
  PageHero,
  Panel,
} from '../../components/patterns'
import { ASSETS } from '../../../design/assets'

/**
 * My Work — the personal queue.
 *
 * **One inbox, ten origins**, and nothing may invent a second one. A steward
 * opens one screen at 9:30 and sees every kind of work waiting, sorted by what
 * breaches first.
 *
 * This screen was previously a read-only mock: `Claim`, `Approve`, `Decide`,
 * `Keep distinct` and `Park` were rendered with no handlers at all, because
 * `claim` and `resolve` lived in `atlas/queue.py` and were never exposed over
 * HTTP. A queue you cannot claim from is a report — and a button that does
 * nothing is worse than a missing one, because it teaches people the product is
 * broken rather than that the rule is different.
 *
 * **Claim, don't assign.** Everyone eligible sees an item, the first to claim
 * owns it, and claims time out — so a claim never becomes a silent block. The
 * losing claimant is *told* rather than shown a screen that says they own
 * something they do not.
 *
 * ── The rationale that used to be printed on this screen ──────────────────
 * Each of the six tabs carried a two-clause subtitle and a four-line empty
 * state saying the same thing twice. Six panels of policy text on the one
 * screen somebody opens under time pressure is the exact failure this sweep
 * exists to remove, so the reasoning lives here instead:
 *
 * · **The queue** is fed by ten producers — reconciliation, inference, drift,
 *   certification expiry, dead weight and the rest. Nothing may open a second
 *   inbox, so an empty queue means all ten are quiet.
 * · **Proposals** are required only where the touched concept is load-bearing
 *   for a live Prod version. The axis is DEPENDENCY, not environment: a Context
 *   Lake has no environments and there is no "Dev Atlas", so direct edit is the
 *   norm and a proposal is the exception. Reviewing a load-bearing edit now,
 *   while the diff is one concept, beats discovering it at release inside a
 *   diff of three hundred — the edit does not change what Prod serves, the next
 *   promotion does.
 * · **Four eyes** is set at creation and immutable afterwards by any persona,
 *   and self-approval is refused in the database rather than only in this
 *   screen. A four-eyes flag its author can clear is not four eyes.
 * · **Conflict cards** carry a percentage counted by SQL, which a reviewer can
 *   re-verify by re-running the stated query — never a model's estimate. Zero
 *   canonical entities exist until a human clicks, and for a semantic collision
 *   the default outcome is keep-distinct: that card exists to PREVENT a merge.
 * · **Drift** is two systems disagreeing on a shared fact. Approving an overlap
 *   resolution registers a drift check automatically, so forgetting is not an
 *   option, and nothing is auto-resolved — a coin flip is not a decision.
 * · **SLA** is counted in business days against the workspace calendar, and a
 *   breach is recorded permanently. Governance that can be tidied up after the
 *   fact is not measurable.
 */

/**
 * HIDDEN, NOT DELETED.
 *
 * Every queue below this flag still exists: the API is still called, the
 * panels are still written, and flipping this to `true` brings all of them
 * back exactly as they were. Only the tabs, their contents and the counts
 * they feed are withheld while the product is being shown around, so nobody
 * is asked about a queue that is not part of the story yet.
 *
 * The KPI strip is zeroed for the same reason and in the same breath — a strip
 * reading "100 open / 50 conflicts" above a tab bar that offers neither is a
 * worse state than either showing or hiding both.
 */
const SHOW_LEGACY_QUEUES = false

type Tab =
  | 'all'
  | 'queue'
  | 'proposals'
  | 'reconciliation'
  | 'drift'
  | 'handover'
  | 'access'
  | 'models'
  /** The release gate lives here — a candidate asking to be released IS a
      context product approval, and it had a second tab of its own. */
  | 'context_product_approvals'
  | 'pulse_data_approvals'

export function MyWork() {
  // `?tab=` so the dashboard can link at one queue rather than at the page.
  const [params, setParams] = useSearchParams()
  const [tab, setTabState] = useState<Tab>((params.get('tab') as Tab) || 'queue')
  const setTab = (next: Tab) => {
    setTabState(next)
    setParams((prev) => {
      const p = new URLSearchParams(prev)
      p.set('tab', next)
      return p
    }, { replace: true })
  }
  // WHICH DECISIONS, not only which queue. Both endpoints returned pending and
  // nothing else, so a reviewer could see what was waiting and never what they
  // had already decided — the question people actually ask after approving
  // something is "did that go through".
  const [decision, setDecision] = useState<'pending' | 'approved' | 'rejected' | 'all'>('pending')
  const { data, error, loading, reload } = useApi<any>(() => api.inbox(), [])
  const { data: handoverData } = useApi<any>(() => api.handover(), [])
  // GATE 5. The tab exists only for the tier that can decide it — a Creator
  // shown an approvals queue they cannot act on is an invitation to ask why.
  const canDecideModels = useCapability('role.grant').allowed
  const { data: modelReqData, reload: reloadModelReqs } = useApi<any>(
    () => (canDecideModels ? api.modelRequests(decision) : Promise.resolve({ requests: [], count: 0 })),
    [canDecideModels, decision],
  )
  // THE RELEASE GATE. Gate 1 moved off the Atlas and onto the frozen
  // candidate, so this is now the ONLY review a product gets before it serves
  // — and it needs somewhere to land. Same shape as the models tab: shown
  // only to the tier that can decide, because a queue you cannot act on is an
  // invitation to ask why.
  const canDecideReleases = useCapability('release.approve').allowed
  const { data: releaseReqData, reload: reloadReleaseReqs } = useApi<any>(
    () => (canDecideReleases ? api.releaseRequests(decision) : Promise.resolve({ requests: [], count: 0 })),
    [canDecideReleases, decision],
  )
  // DELETION REQUESTS (deletion plan D2): an owner's Prod deletion, decided by a workspace admin or super admin
  // over the product. The server lists the ones this person may decide and the ones they raised (`mine`).
  const canDelete = useCapability('product.delete').allowed
  const { data: deletionData, reload: reloadDeletions } = useApi<any>(
    () => (canDelete ? api.deletionRequests(decision) : Promise.resolve({ requests: [], count: 0 })),
    [canDelete, decision],
  )
  const deletionRequests: ProductDeletionRequest[] = deletionData?.requests ?? []
  const deletionsToDecide = deletionRequests.filter((r) => !r.mine)
  const session = getSession()

  const items: any[] = data?.items ?? []
  const proposals: any[] = data?.proposals ?? []
  const reconciliation: any[] = data?.reconciliation ?? []
  const drift: any[] = data?.drift ?? []
  const handoverCount = handoverData?.counts?.total ?? 0

  const breaching = items.filter((i) => i.sla?.colour === 'red').length

  const LEGACY_TABS: { key: Tab; label: string; count?: number; icon: typeof Inbox }[] = [
    { key: 'queue', label: 'Queue', count: items.length, icon: Inbox },
    { key: 'proposals', label: 'Proposals', count: proposals.length, icon: ShieldCheck },
    { key: 'reconciliation', label: 'Conflicts', count: reconciliation.length, icon: Split },
    { key: 'drift', label: 'Drift', count: drift.length, icon: Scale },
    { key: 'handover', label: 'Handover', count: handoverCount, icon: Handshake },
    { key: 'access', label: 'My Access', icon: KeyRound },
  ]

  const TABS: { key: Tab; label: string; count?: number; icon: typeof Inbox }[] = [
    ...(SHOW_LEGACY_QUEUES ? LEGACY_TABS : []),
    // EVERYTHING WAITING ON ME, in one place. Three named queues and no way to
    // see across them means a reviewer checks three tabs to find out whether
    // they are done — and the answer to "is there anything for me" should not
    // require knowing which kind of thing it is.
    { key: 'all' as Tab, label: 'All',
      count: (canDecideModels ? (modelReqData?.count ?? 0) : 0)
           + (canDecideReleases ? (releaseReqData?.count ?? 0) : 0)
           + deletionsToDecide.length,
      icon: Inbox },
    // NO SEPARATE "RELEASE APPROVALS" TAB. It sat beside an empty tab named
    // "Context Product Approvals" — two tabs for one queue, one of which was
    // the queue and the other of which was the words for it. What waits here is
    // a context product asking to be released, so it belongs under the tab that
    // says so, and the reviewer has one place to look instead of guessing which
    // of the two is the real one.
    ...(canDecideModels
      ? [{ key: 'models' as Tab, label: 'Models',
           count: modelReqData?.count ?? 0, icon: Cpu }]
      : []),
    // THE RELEASE GATE LIVES HERE NOW, and it carries the count that used to
    // sit on the tab that is gone. Shown to everyone: a reviewer sees the
    // queue, and anybody else sees a named tab that says it is empty — a tab
    // that exists and has nothing is a promise, a tab that is missing is a
    // question.
    { key: 'context_product_approvals', label: 'Context products',
      count: canDecideReleases || deletionRequests.length
        ? (canDecideReleases ? (releaseReqData?.count ?? 0) : 0) + deletionsToDecide.length
        : undefined,
      icon: ShieldCheck },
    { key: 'pulse_data_approvals', label: 'Pulse data', icon: Scale },
  ]

  // The selected tab must be one that EXISTS. `useState('queue')` would leave
  // the page on a hidden tab with no strip entry lit and no panel under it --
  // a blank screen that looks broken rather than empty.
  // THE TWO QUEUES AS ONE, newest first. Each kind names itself, because a
  // merged list whose rows do not say what they are is worse than two lists.
  const allRequests = [
    ...(canDecideModels ? (modelReqData?.requests ?? []) : []).map((r: any) => ({
      kind: 'model' as const,
      request_id: r.request_id,
      title: r.name,
      detail: [r.provider, r.model_name].filter(Boolean).join(' · '),
      requester: r.requested_by,
      requested_at: r.requested_at,
      decision: r.decision,
    })),
    ...(canDecideReleases ? (releaseReqData?.requests ?? []) : []).map((r: any) => ({
      kind: 'release' as const,
      request_id: r.request_id,
      title: r.product,
      detail: [r.version, r.gate ? `for ${r.gate === 'prod' ? 'Prod' : 'UAT'}` : null]
        .filter(Boolean).join(' · '),
      requester: r.requested_by,
      requested_at: r.requested_at,
      decision: r.decision,
    })),
    ...deletionsToDecide.map((r) => ({
      kind: 'deletion' as const,
      request_id: r.request_id,
      title: r.product,
      detail: r.kind === 'lake'
        ? `Delete the lake and its ${r.products?.length ?? 0} products`
        : `Delete ${r.versions.map((v) => `PROD ${v.version}`).join(', ')}${r.delete_product ? ' and the product' : ''}`,
      requester: r.requester,
      requested_at: r.requested_at,
      decision: r.decision,
    })),
  ].sort((a, b) =>
    new Date(b.requested_at ?? 0).getTime() - new Date(a.requested_at ?? 0).getTime())

  const visibleKeys = TABS.map((t) => t.key)
  const activeTab: Tab = visibleKeys.includes(tab) ? tab : (visibleKeys[0] ?? 'models')

  return (
    <div className="animate-fade-up">
      <PageHero
        title="Approvals"
        sub="Review requests waiting for your decision."
      />

      {/* NO METRIC STRIP. Four tiles reading Open, Breaching, Conflicts and
          Ownerless, every one of them hardcoded to 0 while the legacy queues
          they counted are switched off. A dashboard of zeros is not a quiet
          morning, it is a broken gauge, and it pushed the queues themselves
          below the fold. */}

      {SHOW_LEGACY_QUEUES && items.length > 0 && (
        <div className="mt-5">
          <BrandBand
            art={ASSETS.photo2.src}
            title={
              breaching > 0
                ? `${breaching} of ${items.length} are past their SLA`
                : `${items.length} items are waiting on you`
            }
            body={
              breaching > 0
                ? 'Breaching items lead the queue. Claim one to take it out of everyone else\u2019s list.'
                : 'Nothing has breached yet. The queue is ordered by what breaches first.'
            }
            actions={
              <button className="btn btn-brand" onClick={() => setTab('queue')}>
                Open the queue <ArrowRight size={14} />
              </button>
            }
          />
        </div>
      )}

      <nav className="tabstrip pb-0.5" aria-label="Approval queues">
        {TABS.map((t) => (
          <button
            key={t.key}
            onClick={() => setTab(t.key)}
            className={cx('subtab', activeTab === t.key && 'subtab-active')}
          >
            <t.icon size={14} strokeWidth={2} />
            {t.label}
            {t.count != null && t.count > 0 && (
              <span className="ml-0.5 rounded-full bg-ink-900/[0.06] px-1.5 py-px font-mono text-[10px] text-ink-600">
                {t.count}
              </span>
            )}
          </button>
        ))}
      </nav>

      {/* WHICH DECISIONS, on its own row. The strip above says which queue;
          this says pending, decided, or everything. Two questions, two rows —
          folding them into one strip makes "Approved" look like a queue. */}
      <div className="flex flex-wrap items-center gap-2 px-1 pb-4 pt-3">
        <span className="text-[11.5px] text-ink-500">Showing</span>
        {(['all', 'pending', 'approved', 'rejected'] as const).map((d) => (
          <button
            key={d}
            onClick={() => setDecision(d)}
            // THE DESIGN SYSTEM'S OWN CLASSES, not hand-rolled utilities.
            // `bg-brand text-white` resolved to no background under
            // `[data-product]`, so the selected chip was white text on white
            // and read as if it had vanished. `btn-brand` is the PwC orange
            // used by every other primary control, and it carries its own
            // foreground.
            className={cx(
              'btn !rounded-full !px-3 !py-1 !text-[12px] capitalize',
              decision === d ? 'btn-brand' : 'btn-light',
            )}
          >
            {d}
          </button>
        ))}
      </div>

      {loading && <Loading rows={5} />}
      {error && <ErrorNote error={error} />}

      {activeTab === 'queue' && data && (
        <Panel
          title="Review queue"
          icon={<Inbox size={15} />}
          sub={undefined}
          bodyClass="p-0"
        >
          {items.length === 0 ? (
            <Empty
              icon={<CheckCircle2 size={19} />}
              tone="ok"
              title={data.empty_state?.headline ?? 'Queue clear.'}
              detail="Nothing is waiting on a person right now."
            />
          ) : (
            <ul className="stagger divide-y divide-ink-900/[0.05]">
              {items.map((i) => (
                <QueueRow key={i.id} item={i} onChanged={reload} />
              ))}
            </ul>
          )}
        </Panel>
      )}

      {activeTab === 'proposals' && (
        <Panel
          title="Change proposals"
          icon={<ShieldCheck size={15} />}
          sub="Raised only where the concept is load-bearing for a live Prod version."
          bodyClass="p-0"
        >
          {proposals.length === 0 ? (
            <Empty
              title="No open proposals."
              detail="Direct edit is the norm here."
            />
          ) : (
            <ul className="stagger divide-y divide-ink-900/[0.05]">
              {proposals.map((p) => {
                const isAuthor = p.author_id === session.userId
                return (
                  <li key={p.id} className="px-5 py-4">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-[13.5px] font-semibold text-ink-900">{p.title}</span>
                      <Badge tone={p.state === 'open' ? 'warn' : 'muted'}>{p.state}</Badge>
                      {p.requires_four_eyes && (
                        <Badge
                          tone="danger"
                          title="Set at creation and immutable afterwards by any persona. A four-eyes flag an author can clear is not four eyes."
                        >
                          four eyes
                        </Badge>
                      )}
                      <span className="text-[11px] text-ink-400">{p.changes} change(s)</span>
                      {/* The load-bearing warning is a fact about the proposal,
                          so it reads as one — a chip with the count, not a
                          three-line justification block. Why it matters is in
                          the tooltip and in this file's header comment. */}
                      {p.load_bearing?.length > 0 && (
                        <Chip
                          variant="brand"
                          title="The edit does not change what Prod serves — the next promotion does. Reviewing it now, while the diff is one concept, beats discovering it at release inside a diff of three hundred."
                        >
                          load-bearing for {p.load_bearing.length} live version(s)
                        </Chip>
                      )}
                    </div>
                    {/* Static text, never a disabled button with no explanation. */}
                    <div className="mt-2.5">
                      {isAuthor ? (
                        <span
                          className="text-[12px] font-medium text-ink-500"
                          title="A second reviewer must agree. This is enforced in the database, not only in this screen."
                        >
                          You cannot approve your own proposal.
                        </span>
                      ) : (
                        <button className="btn btn-brand !px-3 !py-1.5 !text-[12px]">Approve</button>
                      )}
                    </div>
                  </li>
                )
              })}
            </ul>
          )}
        </Panel>
      )}

      {activeTab === 'reconciliation' && (
        <Panel
          title="Conflict cards"
          icon={<Split size={15} />}
          sub="The agent proposes with measured evidence; a human decides."
          bodyClass="p-0"
        >
          {reconciliation.length === 0 ? (
            <Empty
              title="No open cross-source questions."
              detail="Nothing merges on its own."
            />
          ) : (
            <ul className="stagger divide-y divide-ink-900/[0.05]">
              {reconciliation.map((r) => (
                <ConflictCard key={r.id} card={r} onDecided={reload} />
              ))}
            </ul>
          )}
        </Panel>
      )}

      {activeTab === 'drift' && (
        <Panel
          title="Drift & data quality"
          icon={<Scale size={15} />}
          sub="Two systems disagreeing on a shared fact. Never auto-resolved."
          bodyClass="p-0"
        >
          {drift.length === 0 ? (
            <Empty title="No open drift." />
          ) : (
            <ul className="stagger divide-y divide-ink-900/[0.05]">
              {drift.map((d) => (
                <li key={d.id} className="px-5 py-3.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <TriangleAlert size={14} className="text-warn" />
                    <span className="text-[13px] font-semibold text-ink-900">
                      {d.attribute ?? d.kind}
                    </span>
                    {d.disagreement_pct != null && (
                      <Chip>{Math.round(d.disagreement_pct * 100)}% disagree</Chip>
                    )}
                    {d.sample_count != null && (
                      <span className="text-[11px] text-ink-400">n={d.sample_count}</span>
                    )}
                  </div>
                  <div className="mt-1.5 flex gap-4 text-[12px]">
                    <span>
                      <span className="text-ink-400">authoritative: </span>
                      <span className="font-medium text-ink-800">
                        {d.authoritative_value ?? '—'}
                      </span>
                    </span>
                    <span>
                      <span className="text-ink-400">other: </span>
                      <span className="text-ink-600">{d.other_value ?? '—'}</span>
                    </span>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </Panel>
      )}

      {activeTab === 'handover' && <Handover />}
      {activeTab === 'access' && <MyAccess />}
      {/* ONE LIST, NEWEST FIRST. Stacking the two queue components here meant
          three panels and, when nothing matched, three separate empty states
          for one question. Across queues the only ordering a reader wants is
          time, so the kinds interleave rather than sitting in fixed blocks. */}
      {activeTab === 'all' && (
        <Panel title="Approvals" icon={<ShieldCheck size={15} />}>
          {allRequests.length === 0 ? (
            <Empty
              title={
                !canDecideModels && !canDecideReleases && !deletionRequests.length
                  ? 'You do not decide any of these queues.'
                  : decision === 'all'
                    ? 'Nothing here yet.'
                    : `Nothing ${decision} right now.`
              }
            />
          ) : (
            <div className="flex flex-col divide-y divide-ink-900/[0.06]">
              {allRequests.map((r) => (
                <button
                  key={`${r.kind}:${r.request_id}`}
                  onClick={() => setTab(r.kind === 'model' ? 'models' : 'context_product_approvals')}
                  className="flex flex-wrap items-center gap-2 px-1 py-3 text-left hover:bg-ink-900/[0.02]"
                >
                  <span className="chip chip-brand shrink-0">
                    {r.kind === 'model' ? 'MODEL' : 'CONTEXT PRODUCT'}
                  </span>
                  <span className="font-display text-[13.5px] font-bold text-ink-900">
                    {r.title}
                  </span>
                  {r.detail && (
                    <span className="text-[12px] text-ink-500">{r.detail}</span>
                  )}
                  <span className="ml-auto flex items-center gap-3">
                    {r.requester && (
                      <span className="text-[11.5px] text-ink-500">{r.requester}</span>
                    )}
                    {r.requested_at && (
                      <span className="font-mono text-[11px] text-ink-500">
                        {new Date(r.requested_at).toLocaleDateString()}
                      </span>
                    )}
                    <span
                      className={cx(
                        'rounded-full px-2 py-0.5 text-[11px] font-medium capitalize',
                        r.decision === 'approved'
                          ? 'bg-ok/10 text-ok'
                          : r.decision === 'rejected'
                            ? 'bg-danger/10 text-danger'
                            : 'bg-warn/10 text-warn',
                      )}
                    >
                      {r.decision ?? 'pending'}
                    </span>
                  </span>
                </button>
              ))}
            </div>
          )}
        </Panel>
      )}

      {activeTab === 'models' && (
        <ModelApprovals
          requests={modelReqData?.requests ?? []}
          onDecided={reloadModelReqs}
          decision={decision}
        />
      )}

      {/* `activeTab`, not `tab`: the strip falls back when the selected tab is
          not visible, and a panel keyed off the raw state would render under a
          strip entry that is not lit. */}
      {/* THE RELEASE GATE, under the tab that names what is waiting. A frozen
          candidate asking to be released IS a context product approval; it had
          a tab of its own beside an empty one saying the same words. */}
      {activeTab === 'context_product_approvals' && deletionRequests.length > 0 && (
        <DeletionRequests requests={deletionRequests} onDecided={reloadDeletions} />
      )}
      {activeTab === 'context_product_approvals' && (
        canDecideReleases ? (
          <ReleaseApprovals
            requests={releaseReqData?.requests ?? []}
            onDecided={reloadReleaseReqs}
            decision={decision}
          />
        ) : deletionRequests.length ? null : (
          // Empty, and saying so — a tab that renders nothing at all is
          // indistinguishable from one that failed to load.
          <Panel title="Context Product" icon={<ShieldCheck size={15} />}>
            <Empty title="Nothing is waiting here yet." />
          </Panel>
        )
      )}
      {activeTab === 'pulse_data_approvals' && (
        <Empty
          icon={<Scale size={19} />}
          title={
            decision === 'pending'
              ? 'No pulse data request is pending.'
              : decision === 'approved'
                ? 'No pulse data request has been approved.'
                : decision === 'rejected'
                  ? 'No pulse data request has been rejected.'
                  : 'No pulse data requests yet.'
          }
          detail="Pulse data submissions will appear here for the workspace you govern."
        />
      )}
    </div>
  )
}

/**
 * Requests to delete what is in Prod (deletion plan D2). Approving deletes exactly the versions named, and the
 * product too when the request says so; the person who asked sees their request here but cannot decide it.
 */
function DeletionRequests({ requests, onDecided }: { requests: ProductDeletionRequest[]; onDecided: () => void }) {
  const [deciding, setDeciding] = useState<{ req: ProductDeletionRequest; approve: boolean } | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<HelixError | null>(null)

  async function decide(reason?: string) {
    if (!deciding) return
    setBusy(true)
    setError(null)
    try {
      await api.decideDeletion(deciding.req.request_id, deciding.approve, reason ?? '')
      setDeciding(null)
      onDecided()
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(false)
    }
  }

  // A lake request (D4) deletes the lake with every product in it; a product request (D2) names versions.
  const isLake = (r: ProductDeletionRequest) => r.kind === 'lake'
  const what = (r: ProductDeletionRequest) =>
    isLake(r)
      ? `the lake “${r.product}” with its ${r.products?.length ?? 0} product${r.products?.length === 1 ? '' : 's'}`
      : `${r.versions.map((v) => `PROD ${v.version}`).join(', ')}${r.delete_product ? ' and the product itself' : ''} of “${r.product}”`

  return (
    <div className="mb-3 space-y-3">
      {requests.map((r) => (
        <div key={r.request_id} className="rounded-xl border border-ink-900/[0.08] bg-paper p-4">
          <div className="flex flex-wrap items-center gap-2">
            <Trash2 size={15} className="text-danger" />
            <span className="text-[13px] font-semibold text-ink-900">{r.product}</span>
            <Badge tone="danger">Delete request</Badge>
            {isLake(r) && <Badge tone="warn">whole lake · {r.products?.length ?? 0} products</Badge>}
            {isLake(r)
              ? (r.prod ?? []).map((p) => (
                  <Chip key={p.id} variant="brand">
                    {p.name}: {p.versions.map((v) => `PROD ${v.version}`).join(', ')}
                  </Chip>
                ))
              : r.versions.map((v) => (
                  <Chip key={v.id} variant="brand">PROD {v.version}</Chip>
                ))}
            {r.delete_product && <Badge tone="warn">and the product</Badge>}
            <div className="flex-1" />
            <span className="text-[11.5px] text-ink-400">
              {r.requester ?? 'unknown'} · {String(r.requested_at ?? '').slice(0, 16).replace('T', ' ')}
            </span>
          </div>
          {r.reason && (
            <p className="mt-2 text-[12.5px] leading-relaxed text-ink-700">
              <span className="text-ink-500">Reason: </span>&ldquo;{r.reason}&rdquo;
            </p>
          )}
          <div className="mt-3 flex flex-wrap gap-2">
            {r.decision !== 'pending' ? (
              <span
                className={cx(
                  'inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-[12px] font-medium',
                  r.decision === 'approved' ? 'bg-ok/10 text-ok' : 'bg-danger/10 text-danger',
                )}
              >
                {r.decision === 'approved' ? <CheckCircle2 size={13} /> : <X size={13} />}
                <span className="capitalize">{r.decision}</span>
              </span>
            ) : r.mine ? (
              <span className="text-[12px] text-ink-500">Waiting for a workspace admin to decide.</span>
            ) : (
              <>
                <button
                  className="btn btn-light !px-3 !py-1.5 !text-[12px] hover:!border-danger hover:!text-danger"
                  onClick={() => { setError(null); setDeciding({ req: r, approve: true }) }}
                >
                  <Trash2 size={13} /> Approve deletion
                </button>
                <button
                  className="btn btn-light !px-3 !py-1.5 !text-[12px]"
                  onClick={() => { setError(null); setDeciding({ req: r, approve: false }) }}
                >
                  <X size={13} /> Reject
                </button>
              </>
            )}
          </div>
        </div>
      ))}
      <ConfirmDialog
        open={deciding !== null}
        onCancel={() => setDeciding(null)}
        onConfirm={decide}
        tone={deciding?.approve ? 'danger' : 'default'}
        title={deciding ? `${deciding.approve ? 'Delete' : 'Keep'} ${what(deciding.req)}?` : ''}
        body={
          deciding?.approve
            ? 'Approving deletes them now, permanently: they stop serving and every grant and share on them is revoked.'
            : 'Nothing is deleted. The person who asked is told, with your reason.'
        }
        requireReason
        minReasonLength={8}
        reasonPlaceholder="Recorded on the request and the ledger."
        confirmLabel={deciding?.approve ? 'Approve deletion' : 'Reject'}
        busy={busy}
        error={error}
      />
    </div>
  )
}

/**
 * The release queue — every frozen candidate this admin may decide.
 *
 * **This is now the only review a product gets.** Gate 1 used to approve
 * concepts into Dev; it moved here because Dev keeps moving, and an approval
 * given over a state that changes again is an approval of nothing in
 * particular. What is decided here is the frozen candidate that actually
 * reaches a consumer.
 *
 * A reason is mandatory on BOTH verbs. Approving without one loses why; a
 * rejection without one sends the maker back with nothing to act on.
 */
function ReleaseApprovals({
  requests,
  onDecided,
  decision = 'pending',
}: {
  requests: any[]
  onDecided: () => void
  /** Which filter produced this list, so an empty one can say which. */
  decision?: 'pending' | 'approved' | 'rejected' | 'all'
}) {
  const [deciding, setDeciding] = useState<{ req: any; approve: boolean } | null>(null)
  const [reason, setReason] = useState('')
  //: The proof, kept beside the decision. Optional — most approvals are a
  //: sentence — but when there IS a signed mail or a screenshot, losing it
  //: makes the record unable to answer "on what basis".
  const [files, setFiles] = useState<File[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<HelixError | null>(null)

  async function decide() {
    if (!deciding) return
    setBusy(true)
    setError(null)
    try {
      await api.decideRelease(deciding.req.request_id, deciding.approve, reason, files)
      setDeciding(null)
      setReason('')
      setFiles([])
      onDecided()
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(false)
    }
  }

  if (!requests.length) {
    return (
      <Empty
        icon={<Rocket size={20} />}
        title={
          decision === 'pending'
            ? 'No product request is pending.'
            : decision === 'approved'
              ? 'No product request has been approved.'
              : decision === 'rejected'
                ? 'No product request has been rejected.'
                : 'No product requests yet.'
        }
        detail={
          decision === 'pending'
            ? 'A frozen candidate submitted for UAT/PROD appears here, for the workspace you govern.'
            : 'Requests you have already decided appear here.'
        }
      />
    )
  }

  return (
    <div className="space-y-3">
      {requests.map((r) => (
        <div key={r.request_id} className="rounded-xl border border-ink-900/[0.08] bg-paper p-4">
          <div className="flex flex-wrap items-center gap-2">
            <Rocket size={15} className="text-brand-600" />
            <span className="text-[13px] font-semibold text-ink-900">{r.product}</span>
            <Chip variant="brand">{r.version}</Chip>
            {/* THE WHOLE MOVE, not just the destination.
                It read `→ UAT`, which says where it lands and leaves the
                reader to work out what it is leaving — and the two gates are
                told apart by exactly that. `r.stage` cannot supply the origin
                either: a candidate awaiting UAT sits at `test`, a word this
                product no longer shows anyone. Derived from the gate, which is
                the queue's own answer to which decision this is. */}
            <Badge tone="warn">
              {r.gate === 'prod' ? 'UAT → Prod' : 'Dev → UAT'}
            </Badge>
            {/* A graph product whose snapshot failed can be frozen and still
                not be pinned. Promotion refuses it later; saying so here means
                the reviewer is not the one who finds out. */}
            {/* `null` means "not a graph product", `false` means "a graph
                product whose snapshot failed". Only the second is a warning;
                the first used to render one on every OKF candidate. */}
            {r.graph_pinned === false && (
              <Badge tone="warn">graph not pinned</Badge>
            )}
            <div className="flex-1" />
            <span className="text-[11.5px] text-ink-400">
              {r.requested_by} · {String(r.requested_at ?? '').slice(0, 16).replace('T', ' ')}
            </span>
          </div>

          {r.justification && (
            <p className="mt-2 text-[12.5px] leading-relaxed text-ink-700">
              &ldquo;{r.justification}&rdquo;
            </p>
          )}

          {/* NO SCOPE / DIGEST / FROZEN LINE. Three facts an approver does not
              decide on: the scope is the one they govern, the digest is a hash
              nobody compares by eye, and the freeze time is a second timestamp
              beside the request time already in the corner. What the decision
              actually rests on is the product, the version, the gate and the
              reason — all above — and "Review product" for the rest. */}

          <div className="mt-3 flex flex-wrap gap-2">
            {/* A DECIDED REQUEST HAS NO DECISION LEFT. Now that this list can
                show approved and rejected history, the buttons would offer an
                action the endpoint refuses -- it checks the decision is still
                pending -- so the reader is told the outcome instead. */}
            {r.decision && r.decision !== 'pending' ? (
              <span
                className={cx(
                  'inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-[12px] font-medium',
                  r.decision === 'approved'
                    ? 'bg-ok/10 text-ok'
                    : 'bg-danger/10 text-danger',
                )}
              >
                {r.decision === 'approved' ? <CheckCircle2 size={13} /> : <X size={13} />}
                {r.decision === 'approved' ? 'Approved' : 'Rejected'}
                {r.decided_at ? ` · ${new Date(r.decided_at).toLocaleDateString()}` : ''}
              </span>
            ) : (
              <>
            <button
              className="btn btn-brand !px-3 !py-1.5 !text-[12px]"
              onClick={() => { setDeciding({ req: r, approve: true }); setReason(''); setFiles([]) }}
            >
              <CheckCircle2 size={13} /> Approve into {r.gate === 'prod' ? 'Prod' : 'UAT'}
            </button>
            <button
              className="btn btn-light !px-3 !py-1.5 !text-[12px]"
              onClick={() => { setDeciding({ req: r, approve: false }); setReason(''); setFiles([]) }}
            >
              <X size={13} /> Reject
            </button>
              </>
            )}
            {/* APPROVING SOMETHING YOU CANNOT SEE. The two buttons above were
                the entire screen: a version, a digest and a sentence from the
                person asking. Whether the candidate contains what it should
                was not answerable here.

                It opens the PRODUCT, not a summary of it — every tab, the
                Atlas, the graph, the concepts, in the shape the reviewer
                already knows. The cockpit is read-only for them because they
                do not own it, so browsing is safe by the same rule that
                refuses the edit. */}
            {/* STRAIGHT TO THE ATLAS, not to the product's default tab.
                `/products/:id` redirects to `fabric` — the connections and
                tables it reads — which is a fine landing page for the person
                BUILDING a product and the wrong one for the person deciding
                whether its meaning is fit to serve. The Atlas is where the
                concepts, the bundle and the graph are, and it is what an
                approver came to read.

                Only the LANDING changes. Every other tab is still one click
                away and still read-only, so a reviewer who wants the sources
                or the release history goes there — this decides where they
                start, not where they may go. */}
            <Link
              to={`/products/${r.product_id}/atlas`}
              className="btn btn-light !px-3 !py-1.5 !text-[12px]"
            >
              <Eye size={13} /> Review product
            </Link>
          </div>
        </div>
      ))}

      {deciding && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-ink-900/40 p-4">
          <div className="w-full max-w-lg rounded-2xl bg-paper p-5 shadow-xl">
            <div className="text-[14px] font-semibold text-ink-900">
              {deciding.approve ? 'Approve' : 'Reject'} {deciding.req.product} {deciding.req.version}
            </div>
            <p className="mt-1 text-[12px] text-ink-500">
              {deciding.approve
                ? deciding.req.gate === 'prod'
                  ? 'It goes live in Prod alongside the versions already there. Nothing already serving is overwritten.'
                  : 'It moves to UAT. A second person promotes it to Prod from Operations.'
                : 'The candidate stays frozen where it is, with its concepts intact. Nothing is destroyed.'}
            </p>
            <textarea
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              rows={3}
              placeholder="Why? Recorded verbatim on the approval."
              className="field-input mt-3 w-full text-[12.5px]"
            />

            <label className="mt-3 block">
              <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-500">
                Evidence <span className="normal-case text-ink-400">(optional)</span>
              </span>
              <input
                type="file"
                multiple
                accept=".png,.jpg,.jpeg,.gif,.webp,.pdf,.doc,.docx,.txt,.md,.eml,.msg"
                onChange={(e) => setFiles(Array.from(e.target.files ?? []))}
                className="mt-1.5 w-full text-[12px] text-ink-600 file:mr-3 file:rounded-md file:border file:border-ink-900/10 file:bg-paper file:px-3 file:py-1.5 file:text-[12px]"
              />
              <span className="mt-1 block text-[11px] text-ink-400">
                The screenshot, the approval mail, the signed PDF. Kept with the
                decision, not just its name — a record that cannot produce what it
                cites is a record of a conversation nobody can re-read.
              </span>
            </label>

            {files.length > 0 && (
              <ul className="mt-2 space-y-0.5">
                {files.map((f) => (
                  <li key={f.name} className="text-[11.5px] text-ink-600">
                    {f.name} · {(f.size / 1024).toFixed(0)} kB
                  </li>
                ))}
              </ul>
            )}
            {error && <div className="mt-2"><ErrorNote error={error} /></div>}
            <div className="mt-3 flex justify-end gap-2">
              <button className="btn btn-light" onClick={() => setDeciding(null)} disabled={busy}>
                <X size={14} /> Cancel
              </button>
              <button
                className="btn btn-brand"
                onClick={decide}
                disabled={busy || reason.trim().length < 8}
                title={reason.trim().length < 8 ? 'A reason is required.' : undefined}
              >
                {busy ? <Loader2 size={14} className="animate-spin" /> : <CheckCircle2 size={14} />}
                {deciding.approve ? 'Approve' : 'Reject'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}


/**
 * One queue row, with the three verbs that make it a queue: claim, release,
 * resolve. Every one of them was a dead button before.
 */
function QueueRow({ item, onChanged }: { item: any; onChanged: () => void }) {
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<HelixError | null>(null)
  const [resolving, setResolving] = useState(false)
  const [resolution, setResolution] = useState('')
  const session = getSession()

  const mine = item.assignee_id && item.assignee_id === session.userId
  const claimedByOther = item.state === 'claimed' && !mine

  async function run(fn: () => Promise<any>, key: string) {
    setBusy(key)
    setError(null)
    try {
      await fn()
      setResolving(false)
      onChanged()
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(null)
    }
  }

  return (
    <li className="px-5 py-3.5 transition-colors hover:bg-paper">
      <div className="flex items-start gap-3">
        <span
          className={cx(
            'mt-1.5 h-2 w-2 shrink-0 rounded-full',
            item.sla?.colour === 'red'
              ? 'bg-danger'
              : item.sla?.colour === 'amber'
                ? 'bg-warn'
                : 'bg-ok',
          )}
          title={item.sla?.hover}
        />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[13.5px] font-semibold text-ink-900">{item.title}</span>
            <Chip>{item.kind}</Chip>
            {item.origin_signal && (
              <span
                className="text-[10.5px] text-ink-400"
                title="The producer that raised this. Ten of them feed one inbox."
              >
                via {item.origin_signal}
              </span>
            )}
            {item.sla?.label && (
              <span
                className={cx(
                  'inline-flex items-center gap-1 text-[11px]',
                  item.sla.colour === 'red' ? 'text-danger' : 'text-ink-400',
                )}
              >
                <Clock size={11} />
                {item.sla.label}
              </span>
            )}
            {claimedByOther && (
              <Badge tone="muted" title="Claims time out — you do not need to take it from them.">
                claimed
              </Badge>
            )}
            {mine && <Badge tone="brand">yours</Badge>}
          </div>
          {/* One line, with the rest on hover. A queue of eight items raised by
              the same producer prints the same two-sentence summary eight
              times, which turns the list into a wall and buries the one field
              that differs between the rows — the title. */}
          {item.summary && (
            <p
              className="mt-1 line-clamp-1 text-[12.5px] leading-relaxed text-ink-500"
              title={item.summary}
            >
              {item.summary}
            </p>
          )}

          {error && (
            <div className="mt-2">
              <ErrorNote error={error} />
            </div>
          )}

          {resolving && (
            <div className="mt-2.5 flex flex-wrap items-center gap-2">
              <input
                value={resolution}
                onChange={(e) => setResolution(e.target.value)}
                placeholder="What was decided? This goes to the ledger, not just the row."
                className="field-input min-w-[240px] flex-1 !py-1.5 text-[12px]"
                autoFocus
              />
              <button
                className="btn btn-brand !px-3 !py-1.5 !text-[12px]"
                disabled={busy !== null || resolution.trim().length < 2}
                onClick={() => run(() => api.resolveItem(item.id, resolution.trim()), 'resolve')}
              >
                {busy === 'resolve' ? <Loader2 size={12} className="animate-spin" /> : null}
                Record
              </button>
              <button
                className="btn btn-ghost !px-2.5 !py-1.5 !text-[12px]"
                onClick={() => setResolving(false)}
              >
                Cancel
              </button>
            </div>
          )}
        </div>

        {!resolving && (
          <div className="flex shrink-0 gap-1.5">
            {item.state === 'open' && (
              <button
                className="btn btn-light !px-3 !py-1.5 !text-[12px]"
                disabled={busy !== null}
                onClick={() => run(() => api.claimItem(item.id), 'claim')}
                title="Claim, don't assign — the first eligible reviewer to claim owns it."
              >
                {busy === 'claim' ? <Loader2 size={12} className="animate-spin" /> : null}
                Claim
              </button>
            )}
            {mine && (
              <>
                <button
                  className="btn btn-brand !px-3 !py-1.5 !text-[12px]"
                  onClick={() => setResolving(true)}
                >
                  Resolve
                </button>
                <button
                  className="btn btn-ghost !px-2 !py-1.5 !text-[12px]"
                  disabled={busy !== null}
                  onClick={() => run(() => api.releaseItem(item.id), 'release')}
                  title="Put it back in the pool. Without this, people resolve items they should not."
                >
                  <Undo2 size={12} />
                </button>
              </>
            )}
          </div>
        )}
      </div>
    </li>
  )
}

function ConflictCard({ card, onDecided }: { card: any; onDecided: () => void }) {
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<HelixError | null>(null)

  async function decide(action: string) {
    setBusy(action)
    setError(null)
    try {
      await api.decideConflict(card.id, { decision: action })
      onDecided()
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(null)
    }
  }

  return (
    <li className="px-5 py-4">
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone={card.conflict_type === 'semantic_collision' ? 'danger' : 'warn'}>
          {String(card.conflict_type).replace(/_/g, ' ')}
        </Badge>
        {card.measured_pct != null && (
          <Chip
            variant="brand"
            title="Counted by SQL, not estimated by a model. A reviewer can re-run the stated query."
          >
            {Math.round(card.measured_pct * 100)}% measured
          </Chip>
        )}
        {/* Was a two-line paragraph under the sides. The instruction it carries
            — default to keep-distinct — is the button order below; the reason
            is one clause and a tooltip. */}
        {card.conflict_type === 'semantic_collision' && (
          <span
            className="text-[11.5px] text-danger"
            title="This card exists to prevent a merge: two things share a name and mean different things. Merging them would silently destroy one of the two meanings."
          >
            Same name, different meaning — keep distinct.
          </span>
        )}
      </div>
      <div className="mt-2 grid gap-2 sm:grid-cols-2">
        <Side label="Left" value={card.left} />
        <Side label="Right" value={card.right} />
      </div>
      {error && (
        <div className="mt-2">
          <ErrorNote error={error} />
        </div>
      )}
      <div className="mt-3 flex flex-wrap gap-1.5">
        <button
          className="btn btn-brand !px-3 !py-1.5 !text-[12px]"
          disabled={busy !== null}
          onClick={() => decide(card.proposed_action ?? 'map')}
        >
          {busy ? <Loader2 size={12} className="animate-spin" /> : null}
          {String(card.proposed_action ?? 'Decide').replace(/_/g, ' ')}
        </button>
        <button
          className="btn btn-light !px-3 !py-1.5 !text-[12px]"
          disabled={busy !== null}
          onClick={() => decide('keep_separate')}
        >
          Keep distinct
        </button>
        <button
          className="btn btn-ghost !px-3 !py-1.5 !text-[12px]"
          disabled={busy !== null}
          onClick={() => decide('park')}
          title="Park is a first-class outcome: it blocks nothing, guesses nothing, and gets an owner."
        >
          Park
        </button>
      </div>
    </li>
  )
}

/** Assets with no accountable human. */
function Handover() {
  const { data, error, loading } = useApi<any>(() => api.handover(), [])
  const items: any[] = data?.items ?? []

  return (
    <Panel
      title="Handover queue"
      icon={<Handshake size={15} />}
      sub="Assets of someone who left, moved, or was never named."
      bodyClass="p-0"
      right={data?.counts?.high ? <Badge tone="danger">{data.counts.high} high</Badge> : undefined}
    >
      {loading && <Loading rows={3} />}
      {error && (
        <div className="p-5">
          <ErrorNote error={error} />
        </div>
      )}

      {data && items.length === 0 && (
        <Empty
          icon={<UserCheck size={19} />}
          tone="ok"
          title={data.empty_state?.headline ?? 'Everything has an owner.'}
        />
      )}

      {items.length > 0 && (
        <ul className="stagger divide-y divide-ink-900/[0.05]">
          {items.map((i) => (
            <li
              key={`${i.kind}-${i.id}`}
              className={cx(
                'px-5 py-3.5',
                i.severity === 'high' && 'border-l-2 border-l-danger bg-danger/[0.03]',
              )}
            >
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-[13px] font-semibold text-ink-900">{i.title}</span>
                <Chip variant="light">{i.kind}</Chip>
                {i.lake_id && (
                  <Link
                    to={`/lakes/${i.lake_id}/atlas`}
                    className="ml-auto inline-flex items-center gap-0.5 text-[11.5px] text-link hover:underline"
                  >
                    Open in Atlas <ChevronRight size={11} />
                  </Link>
                )}
              </div>
              {/* `why` is the row's one line. `detail` was a second line saying
                  the same thing at greater length, so it is now the tooltip. */}
              <p className="mt-1 text-[12px] leading-relaxed text-ink-500" title={i.detail}>
                {i.why}
              </p>
            </li>
          ))}
        </ul>
      )}

      {/* A gap that is known is not the same as a gap that is hidden — so the
          not-checked kinds stay on screen as chips, with the reason on hover. */}
      {data?.not_checked?.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 border-t border-ink-900/[0.06] bg-paper-50 px-5 py-3">
          <span className="text-[11.5px] text-ink-400">Not checked:</span>
          {data.not_checked.map((n: any) => (
            <Chip key={n.kind} variant="hollow" title={n.why}>
              {n.kind}
            </Chip>
          ))}
        </div>
      )}
    </Panel>
  )
}

/** What I may do, where, and why a control is unavailable. */
function MyAccess() {
  const { data, error, loading } = useApi<any>(() => api.myAccess(), [])

  return (
    <div className="space-y-5">
      {loading && <Loading rows={4} />}
      {error && <ErrorNote error={error} />}

      {data && (
        <>
          <Panel
            title="Your acting binding"
            icon={<KeyRound size={15} />}
            sub="One live binding at a time; breadth comes from scope."
          >
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone="brand">{String(data.acting_binding.role).replace(/_/g, ' ')}</Badge>
              {(data.acting_binding.scope_paths ?? []).map((s: string) => (
                <Chip key={s} variant="light">
                  {s}
                </Chip>
              ))}
              {(data.acting_binding.scope_paths ?? []).length === 0 && (
                <span className="text-[12px] text-ink-400">no scope binding</span>
              )}
            </div>
          </Panel>

          <Panel
            title="What you may do"
            icon={<ShieldCheck size={15} />}
            sub="Every action, with its reason."
            bodyClass="p-0"
            right={
              data.summary && (
                <span className="flex items-center gap-1.5">
                  <Badge tone="ok">{data.summary.allowed} allowed</Badge>
                  {/* A Reviewer's conditional actions ARE their job — shown
                      beside the allowed count, never folded in with refusals. */}
                  {data.summary.conditional > 0 && (
                    <Badge tone="warn">{data.summary.conditional} conditional</Badge>
                  )}
                  <Badge tone="muted">{data.summary.refused} refused</Badge>
                </span>
              )
            }
          >
            <ul className="divide-y divide-ink-900/[0.05]">
              {(data.actions ?? []).map((a: any) => (
                <li
                  key={a.action}
                  className="flex flex-wrap items-baseline gap-x-3 gap-y-1 px-5 py-3"
                >
                  <span
                    className={cx(
                      'h-1.5 w-1.5 shrink-0 rounded-full',
                      a.allowed ? 'bg-ok' : a.conditional ? 'bg-warn' : 'bg-ink-300',
                    )}
                  />
                  <span className="font-mono text-[12px] text-ink-800">{a.action}</span>
                  <span
                    className={cx(
                      'text-[12px]',
                      a.allowed ? 'text-ok' : a.conditional ? 'text-warn' : 'text-ink-400',
                    )}
                  >
                    {a.verdict}
                  </span>
                  {a.reason && (
                    <span className="w-full pl-4 text-[11.5px] leading-snug text-ink-500 sm:w-auto sm:flex-1">
                      {a.reason}
                    </span>
                  )}
                </li>
              ))}
            </ul>
          </Panel>

          {/* `data.note` is backend copy, not ours to delete — but it was set
              at the same weight as the floors it annotates, so it read as a
              fifth floor. Demoted to a footnote with the full text on hover;
              the floors themselves are the content of this panel. */}
          <Panel
            title="The four floors"
            icon={<ShieldCheck size={15} />}
            sub="Guarantees no configuration may remove — not even a Super Admin."
          >
            <div className="grid gap-3 sm:grid-cols-2">
              {(data.floors ?? []).map((f: any) => (
                <div key={f.name} className="rounded-xl border border-ink-900/[0.07] bg-paper p-3.5">
                  <div className="text-[12.5px] font-semibold text-ink-900">{f.name}</div>
                  <p className="mt-1 text-[11.5px] leading-relaxed text-ink-500">{f.detail}</p>
                </div>
              ))}
            </div>
            {data.note && (
              <p className="mt-3 text-[11px] text-ink-400" title={data.note}>
                {data.note}
              </p>
            )}
          </Panel>
        </>
      )}
    </div>
  )
}

function Side({ label, value }: { label: string; value?: string }) {
  return (
    <div className="rounded-lg border border-ink-900/[0.07] bg-paper-50 px-3 py-2">
      <div className="text-[10px] font-semibold uppercase tracking-wide text-ink-400">{label}</div>
      <div className="mt-0.5 font-mono text-[12px] text-ink-800">{value ?? '—'}</div>
    </div>
  )
}


function ModelApprovals({
  requests,
  onDecided,
  decision = 'pending',
}: {
  requests: any[]
  onDecided: () => void
  /** Which filter produced this list, so an empty one can say which. */
  decision?: 'pending' | 'approved' | 'rejected' | 'all'
}) {
  /* GATE 5, the checker's half. Per-item Approve / Reject, and Approve All
   * beside them — never instead of them. Both halves call the same guarded
   * endpoints; the buttons only exist for the tier the server would allow. */
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<HelixError | null>(null)
  // The decision in progress: which request, and which way. A decision that
  // lands with no reason is a click; the dialog is what makes it a decision.
  const [deciding, setDeciding] = useState<{ req: any; approve: boolean } | null>(null)
  const [reason, setReason] = useState('')
  const [files, setFiles] = useState<File[]>([])

  function openDecision(req: any, approve: boolean) {
    setDeciding({ req, approve })
    setReason('')
    setFiles([])
    setError(null)
  }

  async function confirmDecision() {
    if (!deciding) return
    setBusy(deciding.req.request_id)
    setError(null)
    try {
      await api.decideModelRequest(
        deciding.req.request_id, deciding.approve, reason, files)
      setDeciding(null)
      onDecided()
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(null)
    }
  }

  async function approveAll() {
    setBusy('__all__')
    setError(null)
    try {
      await api.approveAllModelRequests()
      onDecided()
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(null)
    }
  }

  return (
    <div className="space-y-3">
      {/* `justify-end`, not `justify-between`. The explainer that used to sit
          here was the left half of the pair; with it gone, `between` would have
          swung the Approve-all button across to the left edge. */}
      <div className="flex items-center justify-end">
        {requests.length > 1 && (
          <button
            className="btn btn-brand !px-3 !py-1.5 !text-[12px]"
            disabled={!!busy}
            onClick={approveAll}
          >
            {busy === '__all__' ? (
              <Loader2 size={13} className="animate-spin" />
            ) : (
              <CheckCheck size={13} />
            )}
            Approve All ({requests.length})
          </button>
        )}
      </div>

      {error && <ErrorNote error={error} />}

      {requests.length === 0 && (
        <Empty
          icon={<Cpu size={19} />}
          title={
            decision === 'pending'
              ? 'No model request is pending.'
              : decision === 'approved'
                ? 'No model request has been approved.'
                : decision === 'rejected'
                  ? 'No model request has been rejected.'
                  : 'No model requests yet.'
          }
          detail={
            decision === 'pending'
              ? "A Creator's Request Model submission lands here, routed by its visibility scope."
              : 'Requests you have already decided appear here.'
          }
        />
      )}

      {requests.map((r) => (
        <div
          key={r.request_id}
          className="rounded-xl border border-ink-900/[0.08] bg-paper p-4"
        >
          <div className="flex flex-wrap items-start gap-3">
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-[13.5px] font-semibold text-ink-900">{r.name}</span>
                <Chip variant="dark">{r.provider}</Chip>
                <span className="font-mono text-[11.5px] text-ink-500">{r.model_name}</span>
              </div>
              <div className="mt-1.5 flex flex-wrap items-center gap-2 text-[11.5px] text-ink-500">
                <Badge tone="muted">{(r.environments ?? []).join(' + ') || 'uat'}</Badge>
                {/* Helix's word for the shared column's 'department'. */}
                <Badge tone="muted">{r.visibility === 'department' ? 'workspace' : r.visibility}</Badge>
                {(r.products ?? []).map((pp: string) => (
                  <Chip key={pp} variant="brand">
                    {pp === 'agentfabric' ? 'Agent Fabric' : 'Context Helix'}
                  </Chip>
                ))}
              </div>
              <p className="mt-2 text-[12px] leading-relaxed text-ink-600">
                {r.justification}
              </p>
              <p className="mt-1 text-[11px] text-ink-400">
                Requested by {r.requested_by ?? 'unknown'}
                {r.requested_at ? ' · ' + new Date(r.requested_at).toLocaleString() : ''}
                {r.rate_limit_rpm ? ' · ' + r.rate_limit_rpm + ' rpm' : ''}
                {r.rate_limit_tpm ? ' · ' + r.rate_limit_tpm + ' tpm' : ''}
              </p>
            </div>
            <div className="flex shrink-0 items-center gap-2">
              <button
                className="btn btn-light !px-3 !py-1.5 !text-[12px]"
                disabled={!!busy}
                onClick={() => openDecision(r, false)}
              >
                {busy === r.request_id ? (
                  <Loader2 size={13} className="animate-spin" />
                ) : (
                  <X size={13} />
                )}
                Reject
              </button>
              <button
                className="btn btn-brand !px-3 !py-1.5 !text-[12px]"
                disabled={!!busy}
                onClick={() => openDecision(r, true)}
              >
                {busy === r.request_id ? (
                  <Loader2 size={13} className="animate-spin" />
                ) : (
                  <CheckCircle2 size={13} />
                )}
                Approve
              </button>
            </div>
          </div>
        </div>
      ))}

      {deciding && (
        <div className="fixed inset-0 z-50 grid place-items-center p-4">
          <div
            className="absolute inset-0 bg-ink-900/25 backdrop-blur-[2px]"
            onClick={() => setDeciding(null)}
          />
          <div
            role="dialog"
            aria-modal="true"
            aria-label={deciding.approve ? 'Approve model request' : 'Reject model request'}
            className="relative w-full max-w-[560px] overflow-hidden rounded-2xl border border-ink-900/10 bg-paper shadow-overlay"
          >
            <div className="px-5 py-4">
              <h3 className="heading-intro">
                {deciding.approve ? 'Approve' : 'Reject'} {deciding.req.name}
              </h3>
              <p className="mt-1.5 text-[12.5px] leading-relaxed text-ink-600">
                {deciding.approve
                  ? 'The model starts serving every product this request names. The reason is recorded on the decision.'
                  : 'The model is recorded and left unusable. The reason is what the requester has to act on.'}
              </p>

              <label className="mt-4 block">
                <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-500">
                  Reason <span className="normal-case text-danger">*</span>
                </span>
                <textarea
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                  rows={3}
                  placeholder={
                    deciding.approve
                      ? 'Why this model is approved, and under what understanding.'
                      : 'What is wrong, and what would make it approvable.'
                  }
                  className="field-input mt-1.5 w-full text-[13px]"
                />
              </label>

              <label className="mt-3 block">
                <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-500">
                  Evidence <span className="normal-case text-ink-400">(optional)</span>
                </span>
                <input
                  type="file"
                  multiple
                  accept=".png,.jpg,.jpeg,.gif,.webp,.pdf,.doc,.docx,.txt,.md,.eml,.msg"
                  onChange={(e) => setFiles(Array.from(e.target.files ?? []))}
                  className="mt-1.5 block w-full text-[12px] text-ink-600 file:mr-3 file:rounded-md file:border file:border-ink-900/[0.12] file:bg-paper file:px-3 file:py-1.5 file:text-[12px] file:font-medium file:text-ink-800"
                />
                <span className="mt-1 block text-[10.5px] leading-snug text-ink-400">
                  A screenshot, the approval mail, a signed note — image, PDF,
                  document, text or email, up to 16 MB each. Stored with the
                  decision, not just named.
                </span>
                {files.length > 0 && (
                  <ul className="mt-2 flex flex-col gap-1">
                    {files.map((f) => (
                      <li key={f.name} className="text-[11.5px] text-ink-600">
                        {f.name}{' '}
                        <span className="text-ink-400">
                          ({Math.max(1, Math.round(f.size / 1024))} KB)
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </label>

              {error && (
                <div className="mt-3">
                  <ErrorNote error={error} />
                </div>
              )}
            </div>

            <div className="flex items-center justify-end gap-2 border-t border-ink-900/[0.07] bg-paper-50 px-5 py-3">
              <button
                className="btn btn-light"
                onClick={() => setDeciding(null)}
                disabled={!!busy}
              >
                Cancel
              </button>
              <button
                className={cx('btn', deciding.approve ? 'btn-brand' : 'btn-light')}
                onClick={confirmDecision}
                disabled={!!busy || (!reason.trim() && files.length === 0)}
                title={
                  !reason.trim() && files.length === 0
                    ? 'Give a reason, or attach the evidence.'
                    : undefined
                }
              >
                {busy ? (
                  <Loader2 size={14} className="animate-spin" />
                ) : deciding.approve ? (
                  <CheckCircle2 size={14} />
                ) : (
                  <X size={14} />
                )}
                {deciding.approve ? 'Approve' : 'Reject'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

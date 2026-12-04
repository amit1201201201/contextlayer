import { useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Background, Handle, Position, ReactFlow, type Edge, type Node } from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import {
  Inbox, Lightbulb, Loader2, MessageCircleQuestion, Send, Users, X,
} from 'lucide-react'

import { api, useApi, useAsync, type HelixError } from '../lib/api'
import { Badge, Chip, Empty, ErrorNote, Segmented, cx } from './ui'
import { OwnerBadge } from './TrustPanel'
import { ago } from '../pages/areas/Dashboard'

/**
 * The operating-model surfaces (blueprint Areas 8, 9, 11, 13) — consumers on
 * the map, usage with the unanswered inbox, the recommendations feed, and the
 * ask dock. Kept in one module because they share a discipline: every number
 * is a live read, every suggestion is convertible into human work, nothing
 * acts on its own.
 *
 * The consumer canvas is the platform's first React Flow surface — adopted
 * here deliberately (per the overhaul plan) where its pan/zoom/handles earn
 * their weight, while the hand-rolled Canvas keeps the graph/lineage views it
 * already serves well. Layout stays ours: three fixed columns, no physics.
 */

// --------------------------------------------------------------------------- #
//  Area 8 — consumer lineage: product → version → consumers
// --------------------------------------------------------------------------- #
function CardNode({ data }: { data: { title: string; sub?: string; badge?: string; tone?: string } }) {
  return (
    <div className="min-w-[190px] rounded-xl border border-ink-900/[0.12] bg-paper px-3 py-2 shadow-card-soft">
      <Handle type="target" position={Position.Left} className="!bg-ink-300" />
      <div className="text-[12px] font-semibold text-ink-900">{data.title}</div>
      {data.sub && <div className="text-[10.5px] text-ink-500">{data.sub}</div>}
      {data.badge && (
        <span className={cx(
          'mt-1 inline-block rounded-md px-1.5 py-0.5 text-[9.5px] font-semibold uppercase tracking-wide',
          data.tone === 'ok' ? 'bg-[#1F7A6C]/10 text-ok' : 'bg-pwc-logo-bright/10 text-link',
        )}>
          {data.badge}
        </span>
      )}
      <Handle type="source" position={Position.Right} className="!bg-ink-300" />
    </div>
  )
}

const NODE_TYPES = { card: CardNode }

export function ConsumerImpact({ productId }: { productId: string }) {
  const { data, error, loading } = useApi<{
    product: { id: string; name: string }
    versions: Array<{ id: string; version: string; stage: string }>
    consumers: Array<{
      consumer_id: string; name: string; kind: string; stage: string
      pinned_version: string | null; calls: number; revoked: boolean
      owner_user_id: string | null; last_call_at: string | null
    }>
  }>(() => api.consumerLineage(productId), [productId])

  const flow = useMemo(() => {
    if (!data) return { nodes: [] as Node[], edges: [] as Edge[] }
    const nodes: Node[] = [{
      id: 'product', type: 'card', position: { x: 0, y: 40 },
      data: { title: data.product.name, sub: 'context product' },
    }]
    const edges: Edge[] = []
    data.versions.forEach((v, i) => {
      nodes.push({
        id: `v:${v.id}`, type: 'card', position: { x: 300, y: i * 110 },
        data: { title: `v${v.version}`, sub: 'frozen version', badge: v.stage, tone: 'ok' },
      })
      edges.push({ id: `pv:${v.id}`, source: 'product', target: `v:${v.id}`, animated: false })
    })
    data.consumers.forEach((c, i) => {
      nodes.push({
        id: `c:${c.consumer_id}`, type: 'card', position: { x: 620, y: i * 110 },
        data: {
          title: c.name, sub: `${c.kind} · ${c.calls} call(s)`,
          badge: c.revoked ? 'revoked' : c.pinned_version ? `pins v${c.pinned_version}` : `stage ${c.stage}`,
          tone: c.revoked ? undefined : 'ok',
        },
      })
      const source = c.pinned_version
        ? `v:${data.versions.find((v) => v.version === c.pinned_version)?.id ?? data.versions[0]?.id}`
        : data.versions[0] ? `v:${data.versions[0].id}` : 'product'
      edges.push({
        id: `vc:${c.consumer_id}`, source, target: `c:${c.consumer_id}`,
        animated: c.calls > 0 && !c.revoked,
        label: c.last_call_at ? `last ${ago(c.last_call_at)}` : undefined,
        labelStyle: { fontSize: 9, fill: '#7D7D7D' },
      })
    })
    return { nodes, edges }
  }, [data])

  if (loading) return <div className="skeleton h-[240px] rounded-xl" />
  if (error) return <ErrorNote error={error} />
  if (!data || data.consumers.length === 0) {
    return (
      <Empty
        title="No consumer holds a grant yet"
      />
    )
  }
  return (
    <div className="h-[300px] overflow-hidden rounded-xl border border-ink-900/[0.08]">
      <ReactFlow
        nodes={flow.nodes}
        edges={flow.edges}
        nodeTypes={NODE_TYPES}
        fitView
        proOptions={{ hideAttribution: true }}
        nodesDraggable
        nodesConnectable={false}
        elementsSelectable={false}
      >
        <Background gap={18} color="#e8eaed" />
      </ReactFlow>
    </div>
  )
}

// --------------------------------------------------------------------------- #
//  Area 9 — usage + the unanswered-questions inbox
// --------------------------------------------------------------------------- #
export function UsagePanel({ productId }: { productId: string }) {
  const { data, error, loading } = useApi<{
    total_calls: number
    refused_share: number | null
    unanswered: Array<{ question: string; reason: string | null; times: number; last_asked: string | null }>
    top_concepts: Array<{ path: string; title: string; retrieved: number; cited: number }>
  }>(() => api.productUsage(productId), [productId])

  if (loading) return <div className="skeleton h-[120px] rounded-xl" />
  if (error) return <ErrorNote error={error} />
  if (!data) return null
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-1.5">
        <Chip variant="hollow">{data.total_calls} call(s) · 30d</Chip>
        {data.refused_share !== null && (
          <Chip variant={data.refused_share > 0.5 ? 'brand' : 'hollow'}>
            {Math.round(data.refused_share * 100)}% refused
          </Chip>
        )}
      </div>
      {data.unanswered.length > 0 && (
        <div>
          <div className="flex items-center gap-1.5 text-[10.5px] font-semibold uppercase tracking-wide text-ink-500">
            <Inbox size={11} /> Unanswered questions — the steward's next authoring tasks
          </div>
          <div className="mt-1.5 space-y-1.5">
            {data.unanswered.slice(0, 6).map((q, i) => (
              <div key={i} className="rounded-lg border border-ink-900/[0.07] px-2.5 py-1.5">
                <div className="text-[12px] text-ink-800">{q.question}</div>
                <div className="text-[10px] text-ink-400">
                  refused {q.times}× {q.last_asked && `· last ${ago(q.last_asked)}`}
                  {q.reason && ` · ${q.reason}`}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
      {data.top_concepts.length > 0 && (
        <div className="text-[11px] text-ink-500">
          Most retrieved:{' '}
          {data.top_concepts.slice(0, 5).map((c) => c.title).join(' · ')}
        </div>
      )}
    </div>
  )
}

// --------------------------------------------------------------------------- #
//  Area 13 — recommendations, never actions
// --------------------------------------------------------------------------- #
export function RecommendationsFeed({ productId }: { productId: string }) {
  const navigate = useNavigate()
  const { data, error, loading } = useApi<{
    recommendations: Array<{ kind: string; title: string; detail: string; route: string }>
  }>(() => api.productRecommendations(productId), [productId])

  if (loading) return <div className="skeleton h-[90px] rounded-xl" />
  if (error) return <ErrorNote error={error} />
  const recs = data?.recommendations ?? []
  if (recs.length === 0) {
    return <p className="text-[12px] text-ink-500">Nothing to suggest — a quiet feed is a healthy estate.</p>
  }
  return (
    <div className="space-y-2">
      {recs.map((r) => (
        <button
          key={r.kind}
          type="button"
          onClick={() => navigate(`/products/${productId}/${r.route === 'overview' ? '' : r.route}`)}
          className="block w-full rounded-xl border border-ink-900/[0.08] px-3 py-2.5 text-left transition hover:border-brand-500"
        >
          <div className="flex items-center gap-1.5 text-[12px] font-semibold text-ink-800">
            <Lightbulb size={12} className="text-link" /> {r.title}
          </div>
          <p className="mt-0.5 text-[11px] leading-snug text-ink-500">{r.detail}</p>
        </button>
      ))}
      <p className="text-[10px] text-ink-400">
        Recommendations, never actions — converting one into work is your click.
      </p>
    </div>
  )
}

// --------------------------------------------------------------------------- #
//  Area 11 — the ask dock, scoped to the product it sits on
// --------------------------------------------------------------------------- #
export function AskDock({ productId }: { productId: string }) {
  const [open, setOpen] = useState(false)
  const [question, setQuestion] = useState('')
  const [result, setResult] = useState<any>(null)
  const { data: consumers } = useApi<any>(
    () => api.consumerLineage(productId), [productId],
  )
  const ask = useAsync(async () => {
    const cid = consumers?.consumers?.find((c: any) => !c.revoked)?.consumer_id
    if (!cid) throw Object.assign(new Error('no consumer'), {
      message: 'No consumer holds a grant yet — issue one from Release, then ask through its eyes.',
    })
    // The live contract takes `as_consumer_id`; the client's older typing
    // still says acting_grant_id — the wire wins.
    setResult(await api.playgroundAsk(productId, { question, as_consumer_id: cid } as never))
  })

  return (
    // In flow, not floating: a fixed FAB overlapped page content on every
    // tab and collided with the Autopilot dock. The button lives in the
    // product header; the panel anchors beneath it.
    <span className="relative inline-flex">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        className="inline-flex items-center gap-1.5 rounded-lg border border-pwc-logo-bright/50 bg-pwc-logo-bright/[0.06] px-3 py-1.5 text-[12px] font-semibold text-link transition hover:bg-pwc-logo-bright/[0.12]"
      >
        <MessageCircleQuestion size={14} /> Ask this product
      </button>
      {open && (
        <div className="absolute right-0 top-full z-40 mt-2 w-[380px] rounded-2xl border border-ink-900/[0.1] bg-paper p-4 shadow-dialog">
          <div className="flex items-center gap-2">
            <span className="text-[12.5px] font-semibold text-ink-900">
              Ask through a consumer's eyes
            </span>
            <button type="button" onClick={() => setOpen(false)} className="ml-auto text-ink-400 hover:text-ink-700">
              <X size={14} />
            </button>
          </div>
          <p className="mt-1 text-[10.5px] leading-snug text-ink-400">
            Same governed path the MCP serves: granted scope, masking, honest refusals.
            Every question lands in the usage inbox.
          </p>
          <div className="mt-2 flex gap-1.5">
            <input
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              onKeyDown={(e) => e.key === 'Enter' && question.trim() && ask.run()}
              placeholder="Which patients have allergy conflicts?"
              className="flex-1 rounded-lg border border-ink-900/[0.12] px-2.5 py-1.5 text-[12px] outline-none focus:border-brand-500"
            />
            <button
              type="button"
              disabled={ask.loading || !question.trim()}
              onClick={() => ask.run()}
              className="btn-brand rounded-lg px-3 py-1.5 disabled:opacity-50"
            >
              {ask.loading ? <Loader2 size={13} className="animate-spin" /> : <Send size={13} />}
            </button>
          </div>
          {ask.error && <div className="mt-2"><ErrorNote error={ask.error as HelixError} /></div>}
          {result && (
            <div className="mt-2 max-h-[260px] overflow-y-auto rounded-lg border border-ink-900/[0.07] bg-page p-2.5">
              <Badge tone={result.outcome === 'answered' ? 'ok' : 'warn'}>
                {result.outcome ?? result.verdict ?? 'result'}
              </Badge>
              <p className="mt-1.5 whitespace-pre-wrap text-[11.5px] leading-relaxed text-ink-800">
                {result.answer_md ?? result.answer ?? result.refusal_reason ?? 'No answer text.'}
              </p>
              {(result.citations?.length ?? 0) > 0 && (
                <p className="mt-1.5 text-[10px] text-ink-400">
                  {result.citations.length} citation(s) — the answer is checkable, not plausible.
                </p>
              )}
            </div>
          )}
        </div>
      )}
    </span>
  )
}

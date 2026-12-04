import { useEffect, useMemo, useState } from 'react'
import {
  AlertTriangle, ArrowRight, Ban, Check, CheckCheck, Gavel, Loader2, Play,
  ShieldAlert, ShieldCheck, Sparkles, Unlink, UploadCloud,
} from 'lucide-react'
import { api, type HelixError } from '../../../lib/api'
import { Badge, Chip, ErrorNote, Section, cx } from '../../../components/ui'
import { KIND_TONE } from './kinds'

/**
 * The review queue and the rehearsal — the two halves of the Studio that are
 * about JUDGEMENT rather than extraction.
 *
 * Lifted out of the page unchanged when the authoring half was rewritten. They
 * were working and covered; retyping them alongside a rewrite would have put
 * both at risk at once.
 *
 * The rehearsal is the one worth defending. An access policy you cannot
 * rehearse is one you discover is wrong when it refuses somebody real, and a
 * rehearsal that reached the data would leak the value it is deciding about.
 */

export function Registry({ data, onDecided, lastRun, bindable, onPublish, publishing }: any) {
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<HelixError | null>(null)
  const [confirming, setConfirming] = useState(false)
  const [bulk, setBulk] = useState<{ done: number; of: number } | null>(null)
  const [skipped, setSkipped] = useState<string[]>([])
  const artifacts: any[] = data?.artifacts ?? []

  // What Approve all would actually act on. `enforceable` mirrors the runtime:
  // an artifact bound to nothing cannot match, and the API refuses to approve
  // one — so it is named up front rather than reported as a failure afterwards.
  const pending = artifacts.filter((a) => a.state === 'proposed')
  const approvable = pending.filter((a) => a.enforceable)
  const blocked = pending.filter((a) => !a.enforceable)

  async function decide(id: string, state: string) {
    setBusy(id + state)
    setError(null)
    try {
      await api.decideContextArtifact(id, { state })
      onDecided()
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(null)
    }
  }

  async function approveAll() {
    setConfirming(false)
    setError(null)
    setSkipped([])
    const failed: string[] = []
    setBulk({ done: 0, of: approvable.length })

    // Four at a time. Serial is a minute for a large registry; unbounded opens
    // forty connections and each one supersedes, which is a write.
    const queue = [...approvable]
    let done = 0
    async function worker() {
      for (;;) {
        const a = queue.shift()
        if (!a) return
        try {
          await api.decideContextArtifact(a.id, {
            state: 'approved',
            reason: 'Approved in bulk from the Context Registry.',
          })
        } catch {
          // One refusal must not take the rest with it. Collected and named.
          failed.push(a.title)
        }
        done += 1
        setBulk({ done, of: approvable.length })
      }
    }
    await Promise.all(Array.from({ length: Math.min(4, queue.length) }, worker))

    setBulk(null)
    setSkipped(failed)
    onDecided()
  }

  if (!data) return null

  return (
    <Section
      title="Context Registry"
      icon={<Gavel size={15} />}
      right={
        <div className="flex items-center gap-1.5">
          <Chip>{data.counts.approved} approved</Chip>
          {data.counts.unpublished > 0 && (
            <Chip title="Approved and enforcing, but not yet in the repository, the graph or the Atlas.">
              {data.counts.unpublished} not published
            </Chip>
          )}
          {data.counts.proposed > 0 && <Chip title="Proposed artifacts enforce nothing.">{data.counts.proposed} awaiting review</Chip>}
          {data.counts.unbound > 0 && <Chip title="Cannot match at runtime.">{data.counts.unbound} unbound</Chip>}
        </div>
      }
    >
      {error && <ErrorNote error={error} />}

      {/*
        APPROVED IS NOT PUBLISHED, and only this banner says so.

        The Atlas reads the repository, and the repository is written by the
        sync — which lived on the other tab, under "Re-sync product". Approving
        here turned a hundred artifacts green while the Atlas kept reporting
        `Context · 0`, and the two screens never referred to each other.
      */}
      {data.counts.unpublished > 0 && onPublish && (
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-brand-300/70 bg-brand-50/60 px-3 py-2">
          <p className="text-[11.5px] leading-snug text-ink-800">
            <span className="font-semibold">
              {data.counts.unpublished} approved artifact(s) are not in the repository yet.
            </span>{' '}
            Approving makes an artifact enforce. Publishing is what puts it in
            the repository, the graph and the Atlas.
          </p>
          <button
            type="button"
            onClick={onPublish}
            disabled={publishing}
            className="btn btn-brand flex items-center gap-1.5 !rounded-lg !px-3 !py-1.5 !text-[11.5px] disabled:opacity-40"
          >
            {publishing ? <Loader2 size={12} className="animate-spin" /> : <UploadCloud size={12} />}
            {publishing ? 'Publishing…' : 'Publish to the model'}
          </button>
        </div>
      )}

      {skipped.length > 0 && (
        <div className="mb-2 rounded-lg border border-amber-300/60 bg-amber-50 px-3 py-2 text-[11.5px] text-amber-900">
          {skipped.length} could not be approved and are still awaiting review:{' '}
          {skipped.slice(0, 4).join('; ')}
          {skipped.length > 4 ? ` and ${skipped.length - 4} more` : ''}.
        </div>
      )}

      {artifacts.length === 0 ? (
        <p className="text-[12.5px] text-ink-500">
          {/* The state, not a lesson about it. `degraded` is kept: a run that
              half-failed is the one thing an empty registry might not mean. */}
          Nothing authored yet.
          {lastRun?.degraded ? ` Last run: ${lastRun.degraded}` : ''}
        </p>
      ) : (
        <div className="space-y-2">
          {artifacts.map((a) => (
            <ArtifactRow key={a.id} a={a} busy={busy} onDecide={decide} bindable={bindable} onBound={onDecided} />
          ))}

          {pending.length > 0 && (
            <div className="rounded-xl border border-ink-900/10 bg-ink-50/50 p-3">
              {bulk ? (
                <div className="flex items-center gap-2 text-[12px] text-ink-700">
                  <Loader2 size={13} className="animate-spin text-brand-500" />
                  Approving {bulk.done} of {bulk.of}…
                </div>
              ) : confirming ? (
                <div className="space-y-2">
                  <p className="text-[12px] leading-relaxed text-ink-800">
                    Approve <strong>{approvable.length}</strong> artifact(s)? Each
                    one starts enforcing immediately — every question this product
                    answers will be checked against them.
                    {blocked.length > 0 && (
                      <>
                        {' '}
                        <span className="text-amber-800">
                          {blocked.length} unbound artifact(s) will be left alone:
                          they name things this product does not model, so they
                          could never match.
                        </span>
                      </>
                    )}
                  </p>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={approveAll}
                      disabled={!approvable.length}
                      className="btn btn-brand inline-flex items-center gap-1.5 !rounded-lg !px-3 !py-1.5 !text-[12px] disabled:opacity-40"
                    >
                      <Check size={13} /> Approve {approvable.length}
                    </button>
                    <button
                      type="button"
                      onClick={() => setConfirming(false)}
                      className="rounded-lg border border-ink-900/15 bg-white px-3 py-1.5 text-[12px] font-semibold text-ink-700"
                    >
                      Cancel
                    </button>
                  </div>
                </div>
              ) : (
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    onClick={() => setConfirming(true)}
                    disabled={!approvable.length}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-ink-900/15 bg-white px-3 py-1.5 text-[12px] font-semibold text-ink-800 transition-colors hover:border-ink-900/30 disabled:opacity-40"
                  >
                    <CheckCheck size={13} /> Approve all
                  </button>
                  <span className="text-[11px] text-ink-500">
                    {approvable.length} of {pending.length} awaiting review can be
                    approved
                    {blocked.length > 0 && `; ${blocked.length} unbound`}.
                  </span>
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </Section>
  )
}

function ArtifactRow({ a, busy, onDecide, bindable, onBound }: any) {
  const kind = KIND_TONE[a.kind] ?? KIND_TONE.procedure
  const Icon = kind.Icon
  const enforcing = ['guardrail', 'policy', 'authority', 'exception'].includes(a.kind)

  return (
    <div
      className={cx(
        'rounded-xl border px-4 py-3',
        a.state === 'approved' ? 'border-emerald-200 bg-emerald-50/40' : 'border-ink-900/[0.08] bg-white',
      )}
    >
      <div className="flex flex-wrap items-start gap-x-3 gap-y-1.5">
        <span className={cx('inline-flex items-center gap-1 rounded-md border px-1.5 py-0.5 text-[10.5px] font-semibold', kind.tone)}>
          <Icon size={11} />
          {kind.label}
        </span>
        <span className="font-medium text-ink-900">{a.title}</span>
        {a.state === 'approved' && <Badge tone="ok">enforcing</Badge>}
        {!a.enforceable && (
          <span className="inline-flex items-center gap-1 text-[11px] text-amber-800" title="Nothing this artifact names is modelled here, so it could never match.">
            <Unlink size={11} /> unbound
          </span>
        )}
        {!a.in_force && <Chip title="Outside its effective dates.">not in force</Chip>}
        {a.scope !== 'global' && <Chip>{a.scope}</Chip>}
      </div>

      <p className="mt-1.5 text-[12.5px] leading-relaxed text-ink-700">{a.statement}</p>

      {a.quote && (
        <p className="mt-1.5 border-l-2 border-ink-900/10 pl-2.5 text-[11.5px] italic leading-relaxed text-ink-500">
          “{a.quote}”
          {a.source_document ? <span className="not-italic"> — {a.source_document}</span> : null}
        </p>
      )}

      <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-ink-400">
        {(a.bindings ?? []).map((b: any, i: number) => (
          <Mention key={i} a={a} b={b} bindable={bindable} onBound={onBound} />
        ))}
        {a.authority && <span>authority: {a.authority}</span>}
        {a.effective_from && <span>from {a.effective_from}</span>}
      </div>

      {a.state === 'proposed' && (
        <div className="mt-2.5 flex gap-1.5">
          <button
            className="btn btn-brand !px-2.5 !py-1 !text-[11.5px] disabled:opacity-50"
            disabled={!!busy || !a.enforceable}
            title={a.enforceable ? undefined : 'Bind it to a concept first — it could never match.'}
            onClick={() => onDecide(a.id, 'approved')}
          >
            {busy === a.id + 'approved' ? 'Saving…' : enforcing ? 'Approve — start enforcing' : 'Approve'}
          </button>
          <button
            className="btn btn-light !px-2.5 !py-1 !text-[11.5px] disabled:opacity-50"
            disabled={!!busy}
            onClick={() => onDecide(a.id, 'rejected')}
          >
            <Ban size={11} className="mr-1" />
            Reject
          </button>
        </div>
      )}
    </div>
  )
}

/**
 * One mention, bound or bindable.
 *
 * The extractor reports the words the document used; only a person knows that
 * "Compensation" means `Pay Grade` in THIS product. Offering the choice here —
 * next to the sentence it came from — is the difference between a registry a
 * steward can finish and a list of things that will never be enforceable.
 */
function Mention({ a, b, bindable, onBound }: any) {
  const [busy, setBusy] = useState(false)

  async function bind(id: string) {
    setBusy(true)
    try {
      await api.bindContextArtifact(a.id, { mention: b.mention, concept_id: id || null })
      onBound()
    } finally {
      setBusy(false)
    }
  }

  if (b.concept_id) {
    return (
      <span>
        {b.mention}
        <span className="text-ink-300"> · {b.role} → </span>
        <span className="text-emerald-700">{b.concept ?? 'bound'}</span>
      </span>
    )
  }

  return (
    <span className="inline-flex items-center gap-1 text-amber-700">
      {b.mention}
      <span className="text-ink-300">· {b.role} →</span>
      <select
        disabled={busy}
        defaultValue=""
        onChange={(e) => void bind(e.target.value)}
        className="rounded border border-amber-300 bg-white px-1 py-0.5 text-[10.5px] text-ink-700"
        title="This product does not model anything by that name. Choose what the sentence meant."
      >
        <option value="">not modelled — bind…</option>
        {(bindable ?? []).map((c: any) => (
          <option key={c.id} value={c.id}>
            {c.title} · {c.node_type}
          </option>
        ))}
      </select>
    </span>
  )
}

/* ───────────────────────────────────────────────────────────── the resolver */

/**
 * The rehearsal. Answers "what would happen if this person asked this" and
 * fetches nothing — which is what makes it safe to run against a live policy.
 */
export function Resolver({ productId, artifacts }: { productId: string; artifacts: any[] }) {
  const [role, setRole] = useState('associate')
  /* EMPTY, NOT A WORKED EXAMPLE. This was seeded with a named individual's
     salary question — a placeholder that reads as real data on a governance
     screen, and one that has to be cleared before the box can be used. The
     field carries a placeholder instead, which is not submitted. */
  const [question, setQuestion] = useState('')
  const [subject, setSubject] = useState('')
  const [out, setOut] = useState<any>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<HelixError | null>(null)

  //: Concepts any artifact is actually bound to. Offering the whole model would
  //: invite a rehearsal against a concept no policy mentions, whose "allow" is
  //: true and tells the reader nothing.
  const bound = useMemo(() => {
    const seen = new Map<string, string>()
    for (const a of artifacts) {
      for (const b of a.bindings ?? []) {
        if (b.concept_id) seen.set(b.concept_id, b.concept ?? b.mention)
      }
    }
    return [...seen.entries()]
  }, [artifacts])

  useEffect(() => {
    if (!subject && bound.length) setSubject(bound[0][0])
  }, [bound, subject])

  async function run() {
    setBusy(true)
    setError(null)
    try {
      setOut(
        await api.resolveContext(productId, {
          actor: { role, target_role: 'partner' },
          question,
          subjects: subject ? [subject] : [],
        }),
      )
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(false)
    }
  }

  return (
    <Section
      title="Resolution"
      icon={<Play size={15} />}
    >
      <div className="flex flex-wrap items-end gap-2">
        <label className="block">
          <span className="mb-1 block text-[11px] font-medium text-ink-500">Asked by</span>
          <select value={role} onChange={(e) => setRole(e.target.value)} className="field !py-1 !text-[12px]">
            {['intern', 'analyst', 'associate', 'consultant', 'manager', 'director', 'partner', 'chairperson'].map((r) => (
              <option key={r} value={r}>{r}</option>
            ))}
          </select>
        </label>
        <label className="block flex-1 min-w-[220px]">
          <span className="mb-1 block text-[11px] font-medium text-ink-500">Question</span>
          <input
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            placeholder="A request to decide against the approved policy"
            className="field !py-1 !text-[12px] w-full"
          />
        </label>
        <label className="block">
          <span className="mb-1 block text-[11px] font-medium text-ink-500">About</span>
          <select value={subject} onChange={(e) => setSubject(e.target.value)} className="field !py-1 !text-[12px]">
            {bound.length === 0 && <option value="">nothing bound yet</option>}
            {bound.map(([id, label]) => (
              <option key={id} value={id}>{label}</option>
            ))}
          </select>
        </label>
        {/* An empty question rehearses nothing and spends a model call doing
            it, so the control says so rather than failing on the server. */}
        <button
          className="btn btn-brand !px-3 !py-1.5 !text-[12px] disabled:opacity-50"
          disabled={busy || !question.trim()}
          onClick={run}
        >
          {busy ? <Loader2 size={12} className="mr-1 animate-spin" /> : <Play size={12} className="mr-1" />}
          Rehearse
        </button>
      </div>

      {error && <ErrorNote error={error} />}

      {out && (
        <div className="mt-3">
          <div
            className={cx(
              'rounded-xl border px-4 py-3',
              out.decision === 'deny'
                ? 'border-rose-200 bg-rose-50'
                : out.decision === 'allow_masked'
                  ? 'border-amber-200 bg-amber-50'
                  : 'border-emerald-200 bg-emerald-50',
            )}
          >
            <div className="flex items-center gap-2">
              {out.decision === 'deny' ? <Ban size={14} className="text-rose-700" /> : <Check size={14} className="text-emerald-700" />}
              <span className="font-display text-[14px] font-bold uppercase tracking-wide">
                {out.decision === 'allow_masked' ? 'allow, masked' : out.decision}
              </span>
            </div>
            <p className="mt-1 text-[12.5px] leading-relaxed text-ink-700">{out.reason}</p>
          </div>

          {out.applied?.length > 0 && (
            <div className="mt-2 space-y-1">
              <div className="text-[10.5px] font-semibold uppercase tracking-[0.11em] text-ink-400">Applied</div>
              {out.applied.map((a: any, i: number) => (
                <div key={i} className="text-[11.5px] text-ink-600">
                  <span className="font-medium">{a.title}</span>
                  <span className="text-ink-400"> · {a.kind} · {a.action}</span>
                  {a.source && <span className="text-ink-400"> · {a.source}</span>}
                </div>
              ))}
            </div>
          )}

          {out.inconclusive?.length > 0 && (
            <div className="mt-2 rounded-lg border border-amber-200 bg-amber-50/60 px-3 py-2">
              <div className="text-[10.5px] font-semibold uppercase tracking-[0.11em] text-amber-800">
                Matched but not evaluable
              </div>
              {out.inconclusive.map((a: any, i: number) => (
                <div key={i} className="text-[11.5px] text-amber-900">
                  {a.title} — {a.why}
                </div>
              ))}
              <p className="mt-1 text-[11px] leading-relaxed text-amber-800">
                Neither applied nor ignored. Denying would refuse people for a rule nobody can
                check; allowing would drop a control somebody approved.
              </p>
            </div>
          )}
        </div>
      )}
    </Section>
  )
}

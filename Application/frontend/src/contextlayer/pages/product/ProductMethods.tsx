import { useMemo, useState } from 'react'
import { Link, useOutletContext } from 'react-router-dom'
import {
  Boxes,
  Check,
  CircleAlert,
  FlaskConical,
  Gauge,
  Loader2,
  Plus,
  Trophy,
  X,
} from 'lucide-react'
import { api, useApi, type HelixError } from '../../lib/api'
import {
  Badge,
  Chip,
  Empty,
  ErrorNote,
  Loading,
  Section,
  cx,
} from '../../components/ui'
import { methodLogo } from '../../../design/assets/methods'

/**
 * Whether the method BENCHMARK — the question set and the comparison run —
 * appears on this page. See the note beside the sections themselves.
 */
const SHOW_BENCHMARK = false

/**
 * Compilation methods — pick one, and compare them on your own corpus.
 *
 * **The screen exists because the choice is empirical.** There is more than one
 * defensible way to turn tables and documents into a context graph, and which
 * one answers a *particular* corpus best cannot be argued, only measured. So
 * this page does two things and keeps them visually separate: it lets a Creator
 * choose, and it shows the evidence for choosing.
 *
 * Three rules the design follows, each because the alternative misleads:
 *
 * · **An unavailable method is shown, greyed, with its reason.** Omitting it
 *   teaches the operator it does not exist.
 * · **A winner never appears without the metric it won at.** "Best" with no
 *   metric is marketing.
 * · **An unlabelled question set gets latency and coverage and no accuracy
 *   claim.** The banner says so rather than letting a fast method look correct.
 */
/**
 * Where to go when a method says it is missing something.
 *
 * Kept on the frontend rather than returned by `available()`, because the
 * server describes what is WRONG and the client owns where a screen lives. A
 * remediation string that hard-coded a route would go stale the moment the
 * route moved, and the server would have no way to know it had.
 */
const SETUP_ROUTE: Record<string, { setup_href: string; setup_label: string }> = {
  neo4j_graphrag: {
    setup_href: '/catalogue/connections/new',
    setup_label: 'Connect an instance →',
  },
}

export function ProductMethods() {
  const { productId, overview } = useOutletContext<any>()
  const methods = useApi<any>(() => api.compilationMethods(), [])
  const questions = useApi<any>(() => api.evaluationQuestions(productId), [productId])
  const history = useApi<any>(() => api.evaluationHistory(productId), [productId])

  const [saving, setSaving] = useState<string | null>(null)
  const [running, setRunning] = useState(false)
  const [err, setErr] = useState<HelixError | null>(null)

  const active: string =
    overview?.product?.compilation_method ?? methods.data?.default ?? 'pg_edges'
  const latest = history.data?.runs?.[0]
  const recommended = history.data?.recommended_default

  async function choose(key: string) {
    setSaving(key)
    setErr(null)
    try {
      await api.updateProductMethod(productId, { compilation_method: key })
      history.reload()
      methods.reload()
      // The cockpit header carries the product row; without this the tab shows
      // the new method and the header still shows the old one.
      window.location.reload()
    } catch (e) {
      setErr(e as HelixError)
    } finally {
      setSaving(null)
    }
  }

  async function run() {
    setRunning(true)
    setErr(null)
    try {
      await api.runEvaluation(productId)
      history.reload()
    } catch (e) {
      setErr(e as HelixError)
    } finally {
      setRunning(false)
    }
  }

  return (
    <div className="space-y-5">
      {err && <ErrorNote error={err} />}

      <Section
        title="How this product compiles its meaning"
        icon={<Gauge size={15} />}
        bodyClass="p-0"
      >
        {methods.loading && <Loading rows={3} />}
        {methods.error && (
          <div className="p-5">
            <ErrorNote error={methods.error} />
          </div>
        )}
        {methods.data && (
          <div className="grid gap-3 p-4 md:grid-cols-2">
            {methods.data.methods.map((m: any) => (
              <MethodCard
                key={m.key}
                method={SETUP_ROUTE[m.key] ? { ...m, ...SETUP_ROUTE[m.key] } : m}
                active={m.key === active}
                recommended={recommended?.method === m.key}
                busy={saving === m.key}
                score={latest?.results?.[m.key]}
                onChoose={() => choose(m.key)}
              />
            ))}
          </div>
        )}
        {/* The "changing the method does not recompile" caption was here. */}
      </Section>

      {/* THE BENCHMARK IS HIDDEN, NOT DELETED.
          Question set → Comparison is how a product PROVES one method beats
          another on its own questions, and it still works end to end — the
          `measured best` badge on the cards above is fed by exactly this run.
          It is an evaluation exercise, not part of choosing a method day to
          day, and two large empty panels underneath the choice made the page
          look unfinished to everyone who was never going to run one.

          A flag rather than a deletion: `recommended` above still reads the
          history this produces, so the feature has a live consumer. Flip it
          back and the benchmark returns exactly as it was. */}
      {SHOW_BENCHMARK && (
        <>
          <QuestionSet
            productId={productId}
            data={questions.data}
            loading={questions.loading}
            onChanged={questions.reload}
          />

          <Section
            title="Comparison"
            icon={<FlaskConical size={15} />}
            sub="The same questions through every available method, scored the same way."
            right={
              <button
                className="btn btn-brand !py-1.5 !text-[12px]"
                disabled={running || !(questions.data?.questions?.length > 0)}
                onClick={run}
              >
                {running ? <Loader2 size={13} className="animate-spin" /> : <FlaskConical size={13} />}
                {running ? 'Running…' : 'Run comparison'}
              </button>
            }
            bodyClass="p-0"
          >
            {history.loading && <Loading rows={3} />}
            {!history.loading && !latest && (
              <Empty
                icon={<FlaskConical size={19} />}
                title="No comparison has run yet."
              />
            )}
            {latest && <Results run={latest} />}
          </Section>
        </>
      )}
    </div>
  )
}

// --------------------------------------------------------------------------
function MethodCard({
  method,
  active,
  recommended,
  busy,
  score,
  onChoose,
}: {
  method: any
  active: boolean
  recommended: boolean
  busy: boolean
  score?: any
  onChoose: () => void
}) {
  const usable = method.available
  return (
    <div
      className={cx(
        // `hx-card-soft` carries the same 10px curve and two-layer shadow the
        // lake cards use — see helix.css. Written as one class rather than
        // repeated utilities so the two surfaces cannot drift apart, and so
        // rule 1's squaring selector exempts it in the same place.
        'hx-card-soft relative flex flex-col p-4',
        active && 'is-active',
        !usable && 'opacity-60',
      )}
    >
      {/* The parallelogram marks the active choice — geometry, not text, so it
          reads at a glance without competing with the label. */}
      {active && <span className="para absolute left-0 top-4 h-5 w-1.5 bg-pwc-logo-bright" />}

      <div className="flex items-start gap-3">
        {/* THE STORE'S OWN MARK. `okf_files` has none and gets the glyph — it
            is this platform's own bundle format, and borrowing a vendor's logo
            for the default method would suggest it runs on their software. */}
        <span
          className={cx(
            'ml-2 grid h-10 w-10 shrink-0 place-items-center overflow-hidden rounded-lg border',
            active ? 'border-brand-500/25 bg-white' : 'border-ink-900/[0.08] bg-white',
          )}
        >
          {methodLogo(method.key) ? (
            <img
              src={methodLogo(method.key)}
              alt=""
              aria-hidden
              className="h-6 w-6 object-contain"
            />
          ) : (
            <Boxes size={18} strokeWidth={1.8} className="text-ink-400" />
          )}
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[13.5px] font-semibold text-ink-900">{method.label}</span>
            {active && <Badge tone="brand">in use</Badge>}
            {recommended && !active && (
              <Badge tone="ok" icon={<Trophy size={11} />}>
                measured best
              </Badge>
            )}
            {method.is_default && !active && <Chip variant="light">platform default</Chip>}
          </div>
          <p className="mt-1 text-[12px] leading-relaxed text-ink-600">{method.description}</p>
          <p className="mt-1.5 text-[11.5px] leading-relaxed text-ink-500">
            <strong className="text-ink-700">Best at:</strong> {method.best_at}
          </p>
        </div>
      </div>

      {!usable && (
        <div className="mt-3 flex items-start gap-1.5 rounded-lg border border-warn/25 bg-warn/[0.05] px-2.5 py-2 text-[11.5px] leading-relaxed text-ink-600">
          <CircleAlert size={13} className="mt-0.5 shrink-0 text-warn" />
          <span>
            {method.unavailable_reason}
            {/* A method that is unavailable because something is MISSING gets a
                way to supply it, right here.

                Without this the Neo4j path had no entrance: the method needs a
                connection before it can be selected, the screen that creates
                one is two levels away in another section, and the tab that
                offers the form only appears once the method is already
                selected. Every door was behind another door. Naming the gap and
                then not opening it is what turns a greyed tile into a dead end. */}
            {method.setup_href && (
              <>
                {' '}
                <Link to={method.setup_href} className="font-medium text-brand-600 hover:underline">
                  {method.setup_label ?? 'Set it up'}
                </Link>
              </>
            )}
          </span>
        </div>
      )}

      {score && (
        <div className="mt-3 grid grid-cols-3 gap-2 border-t border-ink-900/[0.06] pt-2.5 text-center">
          <Figure label="MRR" value={score.mrr?.toFixed(3)} hint="rank of the first correct concept" />
          <Figure label="P@10" value={score.precision_at_k?.toFixed(3)} hint="proportion correct in the top ten" />
          <Figure label="median" value={`${Math.round(score.median_latency_ms)}ms`} hint="per question" />
        </div>
      )}

      <div className="mt-3 flex items-center gap-2">
        <button
          className={cx('btn !py-1.5 !text-[12px]', active ? 'btn-light' : 'btn-brand')}
          disabled={active || !usable || busy}
          onClick={onChoose}
        >
          {busy ? (
            <Loader2 size={13} className="animate-spin" />
          ) : active ? (
            <Check size={13} />
          ) : null}
          {active ? 'Currently in use' : usable ? 'Use this method' : 'Unavailable'}
        </button>
      </div>
    </div>
  )
}

function Figure({ label, value, hint }: { label: string; value?: string; hint: string }) {
  return (
    <div title={hint}>
      <div className="font-mono text-[13px] text-ink-900">{value ?? '—'}</div>
      <div className="text-[10px] uppercase tracking-[0.1em] text-ink-400">{label}</div>
    </div>
  )
}

// --------------------------------------------------------------------------
function QuestionSet({
  productId,
  data,
  loading,
  onChanged,
}: {
  productId: string
  data: any
  loading: boolean
  onChanged: () => void
}) {
  const [q, setQ] = useState('')
  const [expected, setExpected] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<HelixError | null>(null)

  const rows: any[] = data?.questions ?? []
  const labelled = data?.labelled ?? 0

  async function add() {
    if (!q.trim()) return
    setBusy(true)
    setErr(null)
    try {
      await api.addEvaluationQuestion(productId, {
        question: q.trim(),
        expected: expected
          .split(/[\n,]/)
          .map((s) => s.trim())
          .filter(Boolean),
      })
      setQ('')
      setExpected('')
      onChanged()
    } catch (e) {
      setErr(e as HelixError)
    } finally {
      setBusy(false)
    }
  }

  return (
    <Section
      title="Question set"
      icon={<Plus size={15} />}
      sub="What a good answer must surface, stated once, so every method is judged the same way."
      right={
        rows.length > 0 && (
          <span className="text-[11.5px] text-ink-500">
            <strong className="text-ink-800">{labelled}</strong> of {rows.length} labelled
          </span>
        )
      }
      bodyClass="p-0"
    >
      {loading && <Loading rows={2} />}

      {rows.length > 0 && (
        <ul className="divide-y divide-ink-900/[0.05]">
          {rows.map((r) => (
            <li key={r.question} className="px-5 py-2.5">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-[12.5px] text-ink-800">{r.question}</span>
                {r.expected?.length ? (
                  <Chip variant="light">{r.expected.length} expected</Chip>
                ) : (
                  <Chip
                    variant="hollow"
                    title="Measured for latency and coverage, excluded from every accuracy figure — an unlabelled question has no right answer to be scored against."
                  >
                    unlabelled
                  </Chip>
                )}
              </div>
              {r.expected?.length > 0 && (
                <div className="mt-1 font-mono text-[10.5px] text-ink-400">
                  {r.expected.slice(0, 3).join(' · ')}
                  {r.expected.length > 3 ? ` +${r.expected.length - 3}` : ''}
                </div>
              )}
            </li>
          ))}
        </ul>
      )}

      <div className="space-y-2 border-t border-ink-900/[0.06] p-4">
        {err && <ErrorNote error={err} />}
        <input
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder="A question a consumer would actually ask"
          className="w-full rounded-lg border border-ink-900/[0.10] bg-paper px-3 py-2 text-[12.5px] outline-none placeholder:text-ink-400 focus:border-brand-500"
        />
        <textarea
          value={expected}
          onChange={(e) => setExpected(e.target.value)}
          rows={2}
          placeholder="Concept paths a good answer must surface, one per line. Leave empty to measure latency only."
          className="w-full rounded-lg border border-ink-900/[0.10] bg-paper px-3 py-2 font-mono text-[11.5px] outline-none placeholder:font-sans placeholder:text-ink-400 focus:border-brand-500"
        />
        <div className="flex items-center gap-2">
          <button className="btn btn-light !py-1.5 !text-[12px]" disabled={busy} onClick={add}>
            {busy ? <Loader2 size={13} className="animate-spin" /> : <Plus size={13} />}
            Add question
          </button>
          <span className="text-[11px] text-ink-400">
            Without expected paths, accuracy cannot be measured — only speed.
          </span>
        </div>
      </div>
    </Section>
  )
}

// --------------------------------------------------------------------------
function Results({ run }: { run: any }) {
  const rows = useMemo(
    () =>
      Object.values(run.results ?? {}).sort(
        (a: any, b: any) => b.mrr - a.mrr || a.median_latency_ms - b.median_latency_ms,
      ) as any[],
    [run],
  )
  const [open, setOpen] = useState<string | null>(null)

  return (
    <>
      <div className="flex flex-wrap items-center gap-2 border-b border-ink-900/[0.06] px-5 py-3">
        {run.winner ? (
          <>
            <Trophy size={14} className="text-brand-600" />
            <span className="text-[12.5px] text-ink-700">
              <strong className="text-ink-900">{run.winner}</strong> wins on{' '}
              <strong className="text-ink-900">{run.metric}</strong>
            </span>
          </>
        ) : (
          <span className="text-[12.5px] text-ink-700">No winner.</span>
        )}
        <span className="text-ink-300">·</span>
        <span className="text-[11.5px] text-ink-500">
          {run.questions} questions, {run.labelled} labelled
        </span>
        <span className="ml-auto text-[11px] text-ink-400">
          {run.measured_at ? new Date(run.measured_at).toLocaleString() : ''}
        </span>
      </div>

      {/* The caveat sits ABOVE the numbers, not under them. A reader who scrolls
          past a footnote has already believed the table. */}
      {run.inconclusive_reason && (
        <div className="flex items-start gap-2 border-b border-warn/25 bg-warn/[0.05] px-5 py-2.5">
          <CircleAlert size={14} className="mt-0.5 shrink-0 text-warn" />
          <span className="text-[12px] leading-relaxed text-ink-700">
            {run.inconclusive_reason}
          </span>
        </div>
      )}

      <div className="overflow-x-auto">
        <table className="tbl">
          <thead>
            <tr>
              <th>Method</th>
              <th className="!text-right" title="Mean reciprocal rank — how high the first correct concept lands. 1.000 means always first.">
                MRR
              </th>
              <th className="!text-right" title="Proportion of the top ten that were expected.">
                P@10
              </th>
              <th className="!text-right" title="Questions that returned anything at all.">
                Coverage
              </th>
              <th className="!text-right">Median</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {rows.map((s: any) => (
              <>
                <tr
                  key={s.method}
                  className="cursor-pointer"
                  onClick={() => setOpen(open === s.method ? null : s.method)}
                >
                  <td>
                    <span className="font-medium text-ink-900">{s.method}</span>
                    {s.method === run.winner && (
                      <Trophy size={11} className="ml-1.5 inline text-brand-600" />
                    )}
                    {s.errors?.length > 0 && (
                      <Chip variant="hollow" className="ml-1.5">
                        {s.errors.length} error(s)
                      </Chip>
                    )}
                  </td>
                  <td className="text-right font-mono text-[12px]">{s.mrr.toFixed(3)}</td>
                  <td className="text-right font-mono text-[12px]">
                    {s.precision_at_k.toFixed(3)}
                  </td>
                  <td className="text-right font-mono text-[12px]">
                    {(s.coverage * 100).toFixed(0)}%
                  </td>
                  <td className="text-right font-mono text-[12px]">
                    {Math.round(s.median_latency_ms)}ms
                  </td>
                  <td className="text-right text-[11px] text-ink-400">
                    {open === s.method ? 'hide' : 'per question'}
                  </td>
                </tr>
                {open === s.method && (
                  <tr key={`${s.method}-detail`}>
                    <td colSpan={6} className="!bg-paper-50 !py-3">
                      {s.errors?.length > 0 && (
                        <div className="mb-2 rounded-lg border border-danger/25 bg-danger/[0.05] px-3 py-2 text-[11.5px] text-ink-700">
                          {s.errors.map((e: string, i: number) => (
                            <div key={i}>{e}</div>
                          ))}
                        </div>
                      )}
                      <table className="w-full text-left text-[11.5px]">
                        <thead className="text-ink-500">
                          <tr>
                            <th className="py-1 font-medium">Question</th>
                            <th className="py-1 font-medium">Top results</th>
                            <th className="py-1 text-right font-medium">Rank</th>
                            <th className="py-1 text-right font-medium">ms</th>
                          </tr>
                        </thead>
                        <tbody>
                          {(s.per_question ?? []).map((q: any, i: number) => (
                            <tr key={i} className="border-t border-ink-900/[0.05]">
                              <td className="py-1.5 pr-3 text-ink-700">{q.question}</td>
                              <td className="py-1.5 pr-3 font-mono text-[10.5px] text-ink-500">
                                {(q.top ?? []).join(' · ') || '—'}
                              </td>
                              <td className="py-1.5 text-right">
                                {q.first_hit_rank ? (
                                  <span className="text-ok">#{q.first_hit_rank}</span>
                                ) : q.expected ? (
                                  <span className="inline-flex items-center gap-1 text-danger">
                                    <X size={10} /> missed
                                  </span>
                                ) : (
                                  <span className="text-ink-300">unlabelled</span>
                                )}
                              </td>
                              <td className="py-1.5 text-right font-mono text-ink-500">
                                {Math.round(q.latency_ms)}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </td>
                  </tr>
                )}
              </>
            ))}
          </tbody>
        </table>
      </div>
    </>
  )
}

import { useState } from 'react'
import { Link, useNavigate, useOutletContext } from 'react-router-dom'
import {
  ArrowRight,
  Check,
  Database,
  GitCommitVertical,
  Layers,
  Loader2,
  Map,
  Rocket,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
} from 'lucide-react'
import { BrandMark } from '../../components/BrandMark'
import { TrustPanel } from '../../components/TrustPanel'
import { ConsumerImpact, RecommendationsFeed, UsagePanel } from '../../components/OperatingModel'
import { ASSETS } from '../../../design/assets'
import { api, useJobStream, type HelixError } from '../../lib/api'
import { JOB_CONTINUES_LINE, JobModal, type JobStep } from '../../components/JobModal'
import { Badge, Chip, ErrorNote, cx } from '../../components/ui'
import {
  BrandBand,
  MetricStrip,
  NavTile,
  Panel,
  StatTile,
  StepCards,
} from '../../components/patterns'
import { ChartFrame, HBars, ProportionBar, VIZ } from '../../components/charts'
import { RefinementChain } from '../lake/ValuePyramid'

/**
 * The product's front page.
 *
 * It answers three questions in order, and deliberately no others: *what does
 * this product mean*, *what does it read*, and *what is it serving right now*.
 * Anything else belongs on a tab, because an overview that tries to be every
 * tab is a dashboard nobody reads twice.
 *
 * ── The prose that used to sit above every panel ──────────────────────────
 * Seven panels each carried a subtitle of one or two full sentences, plus a
 * six-line pitch inside the compile call-to-action and a three-line note under
 * the release position. Together they made the answer to "what is this product
 * serving?" the eighth thing on the screen. The reasoning is kept here, where
 * the next person to change this file will read it once:
 *
 * · **Trust is composed from measurable parts** — certification, rules passing,
 *   stewardship. A part that is not measured says so and is never scored, so
 *   the number cannot be inflated by the absence of evidence.
 * · **Blast radius ends in people.** The impact map runs product → frozen
 *   version → the consumers that pin it, with call volumes, because "who
 *   breaks if I change this?" is a question about humans and their schedules.
 * · **Refusals are the roadmap.** What was asked and denied is the highest
 *   signal input this product has about what it should mean next.
 * · **A product is an overlay, not a copy.** Almost every product owns very
 *   little and inherits nearly everything from its lake — which is usually
 *   correct, and is the single fact people most often get wrong about this
 *   model. That is why the split is drawn to scale as a bar.
 * · **Dev is not a version.** It is the lake plus this product's own layer,
 *   current at all times; the first version row is cut at the Test freeze, and
 *   a rollback afterwards moves one pointer rather than recompiling anything.
 * · **The compile drafts, it does not apply.** It reads everything the product
 *   is bound to and lands entities, verbed relationships, glossary terms with
 *   cited sentences, candidate metrics and rules as UNCERTIFIED drafts in the
 *   review queue. Nothing reaches the product until a person approves it.
 */
/**
 * The stages the server declares, named as a reader would name them.
 *
 * NORMALIZE ships as a DECLARED no-op rather than being hidden: values arrive
 * as the sources spell them until P3, and a stage that is quietly absent is how
 * "units and currency are declared but never converted" stayed invisible.
 */
const BUILD_STAGES: { key: string; label: string }[] = [
  { key: 'PROFILE', label: 'Read the estate' },
  { key: 'NORMALIZE', label: 'Normalise values (not built yet)' },
  { key: 'PLAN', label: 'Draft and approve the plan' },
  { key: 'COMPILE', label: 'Extract, reconcile, unify' },
  { key: 'SYNTHESIZE', label: 'Propose the ontology' },
  { key: 'INDEX', label: 'Index for retrieval' },
]

/**
 * What has to be true before a build can say anything useful.
 *
 * Each row mirrors a refusal the SERVER actually makes, so the checklist and
 * the button cannot disagree: unchosen sources are a typed 422, and a source
 * bound but never discovered produces an empty plan. Showing them here turns a
 * mid-run failure into a precondition the reader can fix first.
 */
function BuildChecklist({
  boundSources,
  selection,
  method,
}: {
  boundSources: any[]
  selection?: { chosen?: boolean; available?: number; note?: string }
  method?: string
}) {
  const withObjects = boundSources.filter((s) => (s.objects ?? 0) > 0)
  const rows = [
    {
      ok: boundSources.length > 0,
      label:
        boundSources.length > 0
          ? `${boundSources.length} source${boundSources.length === 1 ? '' : 's'} chosen`
          : 'No sources chosen yet',
      hint: boundSources.length === 0 ? 'Choose them below' : undefined,
    },
    {
      ok: withObjects.length > 0,
      label:
        withObjects.length > 0
          ? `${withObjects.length} discovered`
          : 'Nothing discovered on those sources yet',
      hint: withObjects.length === 0 ? 'Run discovery first' : undefined,
    },
    { ok: Boolean(method), label: `Method: ${method ?? 'not set'}` },
  ]
  return (
    <div className="mt-3 space-y-1">
      {rows.map((r) => (
        <div key={r.label} className="flex items-start gap-1.5 text-[11.5px]">
          {r.ok ? (
            <Check size={13} className="mt-[1px] shrink-0 text-ok" />
          ) : (
            <Loader2 size={13} className="mt-[1px] shrink-0 text-warn" />
          )}
          <span className={r.ok ? 'text-ink-600' : 'text-ink-800'}>
            {r.label}
            {r.hint && <span className="text-ink-400"> — {r.hint}</span>}
          </span>
        </div>
      ))}
    </div>
  )
}

export function ProductOverview() {
  const { productId, lakeId, overview, reload } = useOutletContext<any>()
  const navigate = useNavigate()

  // ---- the one action -----------------------------------------------------
  const [jobId, setJobId] = useState<string | null>(null)
  const [building, setBuilding] = useState(false)
  const [buildError, setBuildError] = useState<HelixError | null>(null)
  const stream = useJobStream(jobId)

  async function startBuild() {
    setBuilding(true)
    setBuildError(null)
    try {
      const r = await api.buildProduct(productId)
      setJobId(r.job_id)
    } catch (e) {
      setBuildError(e as HelixError)
    } finally {
      setBuilding(false)
    }
  }

  // The six stages, derived from the job's OWN narration rather than a
  // client-side guess -- which is what makes closing the tab survivable.
  //
  // Read from `event` (the SSE event name, which the server writes straight
  // from the event kind) rather than from `phases[].state`: `useJobStream`
  // populates that from `event.state`, a field the compile spine sets and the
  // build stages do not. Using it here would have shown every stage as
  // 'started' for ever.
  // A plain record, not a Map: `Map` is shadowed in this file by the
  // lucide-react icon of the same name, so `new Map()` is a type error here.
  const lastKindByPhase: Record<string, string> = {}
  for (const ev of stream.events ?? []) {
    if (ev?.phase && ev?.event) lastKindByPhase[String(ev.phase)] = String(ev.event)
  }

  const buildSteps: JobStep[] = BUILD_STAGES.map((st) => {
    const kind = lastKindByPhase[st.key]
    const state: JobStep['state'] = !kind
      ? 'pending'
      : kind === 'failed'
        ? 'failed'
        : kind === 'phase_end'
          ? 'done'
          : 'running'
    const message = (stream.events ?? [])
      .filter((e) => String(e?.phase) === st.key && e?.message)
      .slice(-1)[0]?.message
    return { key: st.key, label: st.label, state, detail: message ?? undefined }
  })

  // `completed` is emitted exactly once, by the executor, after the last stage.
  // Trusting that single event is more honest than inferring success from the
  // stream having closed -- a dropped connection also closes it.
  const sawCompleted = (stream.events ?? []).some((e) => String(e?.event) === 'completed')
  const buildStatus: 'queued' | 'running' | 'succeeded' | 'failed' =
    stream.error || buildSteps.some((b) => b.state === 'failed' && b.key !== 'NORMALIZE')
      ? 'failed'
      : sawCompleted
        ? 'succeeded'
        : jobId
          ? 'running'
          : 'queued'

  // The console lines, in the shape SseConsole reads.
  const buildLines = (stream.events ?? [])
    .filter((e) => e?.message)
    .map((e) => ({
      id: String(e.seq),
      phase: e.phase ? String(e.phase) : undefined,
      at: e.at ?? undefined,
      text: String(e.message),
      level: (String(e.event) === 'failed'
        ? 'error'
        : String(e.event) === 'blocked'
          ? 'warn'
          : 'info') as 'info' | 'ok' | 'warn' | 'error',
    }))

  const meaning = overview?.meaning ?? {}
  const dev = overview?.dev ?? {}
  const versions: any[] = overview?.versions ?? []
  const sources: any[] = overview?.sources ?? []
  /**
   * The sources this product will ACTUALLY compile from.
   *
   * `overview.sources` is every connection the org can reach, each carrying a
   * `bound` flag — so rendering it whole told the user their product would read
   * six sources while the list directly beneath it showed three of them
   * excluded. One screen, two answers, and the wrong one was the one attached
   * to the button. A product bound to the HR systems would have looked like it
   * was about to pull three clinical databases into a workforce model.
   *
   * When no explicit selection has been made the API reports every source as
   * bound, so the fallback is correct rather than merely defensive.
   */
  const boundSources = sources.some((s) => s.bound === false)
    ? sources.filter((s) => s.bound !== false)
    : sources
  const excludedCount = sources.length - boundSources.length
  const byType: any[] = meaning.by_type ?? []
  const live = versions.find((v) => v.serving)

  return (
    <div className="space-y-4">
      <JobModal
        open={Boolean(jobId)}
        onClose={() => {
          setJobId(null)
          reload?.()
        }}
        title="Building this Context Product"
        eyebrow="Build"
        jobId={jobId ?? undefined}
        status={buildStatus}
        steps={buildSteps}
        lines={buildLines}
        error={stream.error ?? null}
        jobRoute={jobId ? `/products/${productId}/compose` : undefined}
        footer={JOB_CONTINUES_LINE}
      />
      {/* No hero. The product cockpit above already carries the object masthead
          with the product's name, its lake and its figures; a second band here
          read as two competing titles and spent four lines explaining a screen
          the reader is already looking at. */}
      <div className="hx-summary-band">
        <MetricStrip>
          <StatTile
            label="Serving"
            value={live?.version ?? 'dev'}
            tone={live ? 'ok' : 'muted'}
            caption={live ? 'Rollback moves one pointer' : 'Nothing frozen yet'}
          />
          <StatTile
            label="Frozen versions"
            value={versions.length}
            tone="muted"
            caption="Cut at the Test freeze"
          />
          <StatTile
            label="Concepts resolved"
            value={meaning.total ?? 0}
            caption={`${meaning.owned_by_product ?? 0} owned · ${meaning.inherited_from_lake ?? 0} inherited`}
          />
          <StatTile
            label="Sources bound"
            value={boundSources.length}
            tone={boundSources.length ? 'ok' : 'danger'}
            caption={`of ${sources.length} your Catalogue offers`}
          />
        </MetricStrip>
      </div>

      {/* The band. Same device as the Lakes index: one photograph, one verb,
          and the number the verb acts on. Which verb depends on where the
          product actually is — there is no state where it says nothing. */}
      <div className="mt-5">
        <BrandBand
          art={ASSETS.banner3.src}
          title={
            meaning.total > 0
              ? `${(meaning.total ?? 0).toLocaleString()} concepts resolved`
              : boundSources.length === 0
                ? 'Choose the sources this product reads'
                : 'Build this product\u2019s knowledge layer'
          }
          body={
            meaning.total > 0
              ? `${meaning.owned_by_product ?? 0} owned by this product, ${meaning.inherited_from_lake ?? 0} inherited from the lake. ${versions.length ? `${versions.length} version${versions.length === 1 ? '' : 's'} frozen.` : 'Nothing frozen yet.'}`
              : boundSources.length === 0
                ? `A product reads what it is given. ${sources.length} approved sources are available in your Catalogue.`
                : 'The compile drafts entities, relationships and terms into the review queue. Nothing applies until approved.'
          }
          actions={
            meaning.total > 0 ? (
              <>
                <Link to="../release" className="btn btn-brand">
                  Open Release <ArrowRight size={14} />
                </Link>
                <Link to="../atlas" className="btn btn-light">
                  Browse the Atlas
                </Link>
              </>
            ) : (
              <>
                <Link to="../fabric" className="btn btn-brand">
                  {boundSources.length === 0 ? 'Choose sources' : 'Open Data Fabric'} <ArrowRight size={14} />
                </Link>
                <Link to="../compose" className="btn btn-light">
                  Brief the Autopilot
                </Link>
              </>
            )
          }
        />

        {/* Only while there is nothing to look at. Once the product carries
            meaning, a how-it-works strip is furniture. */}
        {meaning.total === 0 && (
          <StepCards
            steps={[
              {
                n: '01',
                pict: ASSETS.pictWorld.src,
                title: 'Choose sources',
                body: 'Pick from the approved connections in your Catalogue. A product reads what it is given.',
                to: '#/catalogue/connections',
              },
              {
                n: '02',
                pict: ASSETS.pictOpex.src,
                title: 'Run discovery',
                body: 'The build reads the discovered schema, not the connection.',
              },
              {
                n: '03',
                pict: ASSETS.pictGrowth.src,
                title: 'Compile the meaning',
                body: 'Entities, relationships and terms land as drafts for a person to approve.',
              },
            ]}
          />
        )}
      </div>

      <div className="grid items-start gap-4 lg:grid-cols-3">
        <div className="space-y-4 lg:col-span-2">
          {/* Meaning leads, then trust.
              Trust used to sit first on the argument that a stranger decides in
              five seconds whether to believe this product — true, but it is
              also the one panel here that has to fetch before it can say
              anything, so on arrival the page opened with a grey rectangle and
              the composition it IS about was three scrolls down. What the
              product means is already in hand when the route resolves. */}
          <Panel
            title="Meaning"
            icon={<Layers size={15} />}
            sub="Owned by this product, over what the lake shares."
          >
            {meaning.total === 0 ? (
              /* The magic moment, framed as one: what will be read, and the one
                 button. The six-line pitch that used to sit here said what the
                 compile produces; the queue it produces into says it better,
                 and the guarantee that matters — nothing lands without a human
                 — is now one clause instead of a paragraph. */
              <div
                className="border p-5"
                style={{ background: 'var(--glaze-peach)', borderColor: '#F6CFAF' }}
              >
                <div className="flex items-center gap-2.5">
                  <span className="hx-pgram h-8 w-8">
                    <Sparkles size={15} />
                  </span>
                  <span className="heading-intro">
                    Generate the knowledge layer
                  </span>
                </div>
                <p
                  className="mt-1.5 text-[12.5px] leading-relaxed text-ink-600"
                  title="The compile reads everything this product is bound to and drafts entities, relationships with verbs, glossary terms with cited sentences, candidate metrics and rules. All of it lands as drafts in the review queue; anomalies found on the way are findings, not noise."
                >
                  Lands as drafts in the review queue. Nothing applies until approved.
                </p>
                <div className="mt-3 flex flex-wrap items-center gap-1.5">
                  {boundSources.length === 0 ? (
                    <Chip variant="hollow">no sources yet</Chip>
                  ) : (
                    boundSources.map((s: { id: string; name: string; kind: string }) => (
                      <Chip key={s.id} variant="light">
                        {s.name} · {s.kind}
                      </Chip>
                    ))
                  )}
                  {excludedCount > 0 && (
                    <span
                      className="text-[11px] text-ink-400"
                      title="Chosen under Choose sources. Excluded sources are not read by this product's compile."
                    >
                      {excludedCount} other source{excludedCount === 1 ? '' : 's'} excluded
                    </span>
                  )}
                </div>
                <BuildChecklist
                  boundSources={boundSources}
                  selection={overview?.source_selection}
                  method={overview?.product?.compilation_method}
                />
                <div className="mt-4 flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    className="btn btn-brand"
                    disabled={building || boundSources.length === 0}
                    onClick={startBuild}
                    title={
                      boundSources.length === 0
                        ? 'Choose at least one source below first — a product reads what it is given, never everything by default.'
                        : 'One durable job. It keeps running if you close this page.'
                    }
                  >
                    <Sparkles size={14} />{' '}
                    {building ? 'Building…' : 'Build this Context Product'}
                  </button>
                  <Link
                    to={`/products/${productId}/compose`}
                    className="btn btn-ghost text-[12.5px]"
                    title="The step-by-step path: brief the Autopilot, review the plan, then compile."
                  >
                    or brief the Autopilot step by step
                  </Link>
                </div>
                {buildError && <ErrorNote error={buildError} />}
              </div>
            ) : (
              <>
                {/* The split, drawn to scale. A bar is the fastest way to see that
                    a product owns almost nothing — which is usually correct, and
                    is the fact people most often get wrong about this model. */}
                <ProportionBar
                  height={10}
                  parts={[
                    {
                      label: 'Owned by this product',
                      value: meaning.owned_by_product ?? 0,
                      color: VIZ.accent,
                    },
                    {
                      label: 'Inherited from the lake',
                      value: meaning.inherited_from_lake ?? 0,
                      color: VIZ.series[4],
                    },
                  ]}
                />
                <div className="mt-2.5 flex flex-wrap items-center gap-x-4 gap-y-1 text-[11.5px]">
                  <span className="inline-flex items-center gap-1.5">
                    <span className="h-2 w-2 rounded-sm" style={{ background: VIZ.accent }} />
                    <strong className="text-ink-800">{meaning.owned_by_product ?? 0}</strong>
                    <span className="text-ink-500">owned</span>
                  </span>
                  <span className="inline-flex items-center gap-1.5">
                    <span className="h-2 w-2 rounded-sm" style={{ background: VIZ.series[4] }} />
                    <strong className="text-ink-800">{meaning.inherited_from_lake ?? 0}</strong>
                    <span className="text-ink-500">inherited from the lake</span>
                  </span>
                  {(meaning.overriding_lake ?? 0) > 0 && (
                    <span
                      className="text-warn"
                      title="These concepts redefine a path the lake also defines. For this product the product's version wins; the lake's is untouched."
                    >
                      {meaning.overriding_lake} override the lake
                    </span>
                  )}
                </div>

                {/* Composition by governed type, as a chart rather than a row of
                    chips: a reader wants to know whether this is mostly rules
                    or mostly entities, and eight chips of the same size answer
                    "which types exist" instead. */}
                {byType.length > 0 && (
                  <div className="mt-5 border-t border-ink-900/[0.06] pt-4">
                    <div className="mb-3 text-[10.5px] font-semibold uppercase tracking-[0.1em] text-ink-400">
                      Resolved concepts by governed type
                    </div>
                    <HBars
                      data={byType.map((t) => ({ label: t.type, value: t.count }))}
                      labelWidth={140}
                      barHeight={20}
                      gap={8}
                    />
                  </div>
                )}

              </>
            )}
          </Panel>

          {/* Trust, and the operating-model panels behind it. Each of these
              fetches on mount, so they sit below the meaning they qualify. */}
          <Panel
            title="Trust"
            icon={<ShieldCheck size={15} />}
            sub="Composed from measurable parts. Unmeasured parts are never scored."
          >
            <TrustPanel productId={productId} />
          </Panel>

          <Panel
            title="Who feels a change here"
            icon={<ShieldCheck size={15} />}
            sub="Product → frozen version → the consumers that pin it. Drag the cards."
          >
            <ConsumerImpact productId={productId} />
          </Panel>

          <div className="grid items-start gap-4 md:grid-cols-2">
            <Panel title="Usage" icon={<GitCommitVertical size={15} />} sub="Refusals are the roadmap.">
              <UsagePanel productId={productId} />
            </Panel>
            <Panel
              title="Recommendations"
              icon={<Sparkles size={15} />}
              sub="The platform suggests; a person decides."
            >
              <RecommendationsFeed productId={productId} />
            </Panel>
          </div>

          {/* The picker moved to the Data Fabric, where the schema it produces
              lives. What stays here is the ANSWER — how much this product reads
              and what it turns that into — because an Overview owes a shape,
              not a control. */}
          <ChartFrame
            title="From sources to meaning"
            question="What this product turns its bound sources into."
            source="Each tier is counted, not estimated. A product owns only what it defines itself; the rest is the lake's."
          >
            <RefinementChain
              tiers={[
                {
                  label: 'Owned by this product',
                  value: meaning.owned_by_product ?? 0,
                  caption: 'its own layer over the lake',
                },
                {
                  label: 'Concepts resolved',
                  value: meaning.total ?? 0,
                  caption: `${meaning.inherited_from_lake ?? 0} inherited from the lake`,
                },
                {
                  label: 'Sources bound',
                  value: boundSources.length,
                  caption: `of ${sources.length} your Catalogue offers`,
                },
              ]}
            />
            <div className="mt-3 flex justify-end">
              <Link
                to={`/products/${productId}/fabric`}
                className="btn btn-light !px-2.5 !py-1 !text-[11.5px]"
              >
                <SlidersHorizontal size={12} /> Choose sources in Data Fabric
              </Link>
            </div>
          </ChartFrame>
        </div>

        <div className="space-y-5">
          <Panel title="Release position" icon={<Rocket size={15} />}>
            {live ? (
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-display text-[24px] text-ink-900">{live.version}</span>
                <Badge tone="ok">serving</Badge>
                <span
                  className="text-[11.5px] text-ink-400"
                  title="Rollback moves one pointer — it never recompiles."
                >
                  promoted{' '}
                  {live.promoted_at ? new Date(live.promoted_at).toLocaleDateString() : '—'}
                </span>
              </div>
            ) : (
              <div className="flex flex-wrap items-center gap-2">
                <span className="chip chip-light">stage · dev</span>
                <span
                  className="text-[11.5px] text-ink-400"
                  title="Dev is not a version — it is the lake plus this product's own layer, current at all times. The first version row is cut at the Test freeze."
                >
                  nothing frozen yet
                </span>
              </div>
            )}

            <div className="mt-3 space-y-1 border-t border-ink-900/[0.06] pt-3">
              {versions.length === 0 ? (
                <span className="text-[11.5px] text-ink-400">No frozen versions.</span>
              ) : (
                versions.map((v) => (
                  <div key={v.id} className="flex items-center gap-2 text-[12px]">
                    <GitCommitVertical size={12} className="text-ink-300" />
                    <span className="font-mono text-ink-800">{v.version}</span>
                    <Badge tone={v.stage === 'prod' ? 'ok' : 'muted'}>{v.stage}</Badge>
                    {v.serving && <span className="text-[10.5px] text-link">live</span>}
                  </div>
                ))
              )}
            </div>
          </Panel>

          <Panel title="Dev state" icon={<Sparkles size={15} />}>
            <dl className="space-y-2 text-[12px]">
              <div className="flex justify-between gap-3">
                <dt className="text-ink-500">Manifest digest</dt>
                <dd className="font-mono text-[11px] text-ink-800">
                  {dev.manifest_digest ?? 'not compiled'}
                </dd>
              </div>
              <div className="flex justify-between gap-3">
                <dt className="text-ink-500">Compiled</dt>
                <dd className="text-ink-800">
                  {dev.compiled_at ? new Date(dev.compiled_at).toLocaleString() : '—'}
                </dd>
              </div>
              <div className="flex justify-between gap-3">
                <dt className="text-ink-500">Published to Dev</dt>
                <dd className="text-ink-800">
                  {dev.published_at ? new Date(dev.published_at).toLocaleString() : '—'}
                </dd>
              </div>
            </dl>
            {/* Backend copy explaining what Dev is. Kept — it is not ours to
                delete — but demoted below the three facts it annotates. */}
            {dev.note && (
              <p className="mt-2.5 border-t border-ink-900/[0.06] pt-2.5 text-[11px] text-ink-400">
                {dev.note}
              </p>
            )}
          </Panel>

          {/* The two links that used to be buried at the end of a panel body —
              "Open Release" as a full-width button and "Open this product's
              Atlas" as a right-aligned text link inside the meaning card. Both
              are destinations, so they are destination tiles. */}
          <NavTile
            icon={<Rocket size={20} />}
            title="Release"
            detail="Freeze, promote, roll back."
            count={versions.length}
            countLabel="frozen versions"
            onClick={() => navigate(`/products/${productId}/release`)}
          />
          <NavTile
            icon={<Map size={20} />}
            title="Atlas"
            detail="Every concept this product resolves."
            count={meaning.total ?? 0}
            countLabel="concepts"
            onClick={() => navigate(`/products/${productId}/atlas`)}
          />
        </div>
      </div>
    </div>
  )
}

import { useMemo, useState, type ReactNode } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  BarChart3,
  Cable,
  CheckCircle2,
  Layers,
  SlidersHorizontal,
} from 'lucide-react'
import { api, useApi } from '../../lib/api'
import { useAreaAccess, useCapability } from '../../lib/capabilities'
import { releaseStageCounts } from './Operations'
import { Empty, ErrorNote, Loading } from '../../components/ui'
import {
  MetricStrip,
  PageHero,
  SectionHead,
  StatTile,
} from '../../components/patterns'
import {
  AreaTrend,
  ChartFrame,
  DonutChart,
  HBars,
  StackedColumns,
  Timeline,
  VIZ,
} from '../../components/charts'

/**
 * The Context Command Center.
 *
 * Two things share the top of this screen, and the order matters: **what the
 * estate is doing** (the figures and the shapes they make) and **what cannot
 * proceed without a person** (the ranked attention band, ordered by blast
 * radius then age, never by recency).
 *
 * Everything drawn here comes off the wire. Where the wire cannot support a
 * shape honestly it is not drawn; a missing signal is rendered as an explicit
 * empty state rather than fabricated activity.
 *
 * · The attention band has ten producers — reconciliation, inference, drift,
 *   certification expiry, dead weight and the rest. An empty band therefore
 *   means all ten are quiet, not that one feed broke.
 * · SLA breaches are recorded permanently rather than cleared on resolve.
 *   Governance that can be tidied up after the fact is not measurable.
 */
export function Dashboard() {
  const { data: lakeData } = useApi<any>(() => api.lakes(), [])
  const { data: prodData } = useApi<any>(() => api.products(), [])
  // ONE READ FOR THE WHOLE ESTATE. Every chart below is per PRODUCT — the layer
  // split, the graph size, and the sources bound — and a product
  // is the unit all of those belong to. Assembled client-side that is a request
  // per product per chart.
  const { data: est, error, loading } = useApi<any>(() => api.dashboardEstate(), [])

  // WHO MAY SEE PEOPLE, asked as a capability rather than as a role string.
  // `_areas_for` derives this from `role.grant`/`access.recertify`, which only
  // super_admin and workspace_admin hold -- a reviewer or creator gets `none`
  // and the tile is not drawn. `if (role === ...)` would bake today's matrix
  // into the bundle and go stale the moment a binding is delegated or revoked.
  const canSeePeople = useAreaAccess('administration') !== 'none'

  // HOW WIDE THIS BINDING SEES. `full` is an org-scoped binding, `scoped` is a
  // department. Used only to label the one number that does NOT narrow.
  const orgWide = useAreaAccess('dashboard') === 'full'

  // WHO THE USERS ARE, from the directory Administration lists rather than from
  // the estate ledger. `totals.people` counts DISTINCT ledger actors whose entry
  // carries a lake_id -- so it reads 0 until somebody has acted inside a lake,
  // and it never counts a person who has joined and not yet done anything.
  // Same endpoint and same `role.grant` guard as the Administration page.
  const { data: peopleData } = useApi<any>(
    () => (canSeePeople ? api.helixPeople() : Promise.resolve({ people: [], total: 0 })),
    [canSeePeople],
  )
  const people: any[] = peopleData?.people ?? []
  const peopleTotal = canSeePeople ? (peopleData?.total ?? 0) : 0
  const peopleUnbound = people.filter((p) => !(p.bindings?.length)).length

  // Models, from the shelf counts the Catalogue hub already reads, so the tile
  // and the shelf cannot disagree. `helix_models` carries no scope_path, so
  // this is org-wide for every binding -- same as Connections.
  const { data: hubData } = useApi<any>(() => api.catalogueHub(), [])
  const modelShelf = hubData?.shelves?.models ?? {}
  const modelsActive = modelShelf.active ?? 0
  const modelSlots = modelShelf.slots ?? 0
  const modelSlotsBound = modelShelf.bound_slots ?? 0

  // The same two sources the Approvals page counts its tabs from, gated on the
  // same capabilities, so the tile and the tab cannot report different numbers.
  const canDecideModels = useCapability('role.grant').allowed
  const canDecideReleases = useCapability('release.approve').allowed
  const { data: modelReqData } = useApi<any>(
    () => (canDecideModels ? api.modelRequests('pending') : Promise.resolve({ count: 0 })),
    [canDecideModels],
  )
  const { data: releaseReqData } = useApi<any>(
    () => (canDecideReleases ? api.releaseRequests('pending') : Promise.resolve({ count: 0 })),
    [canDecideReleases],
  )
  const modelReqCount = canDecideModels ? (modelReqData?.count ?? 0) : 0
  const releaseReqCount = canDecideReleases ? (releaseReqData?.count ?? 0) : 0

  /** One card per queue this caller may DECIDE. `role.grant` carries the model
   *  gate; `release.approve` is reached from `promotion.approve`, which the
   *  reviewer and both admin roles hold and a creator does not. Empty for a
   *  creator or consumer, and the whole band is then not drawn. */
  const approvalCards = [
    canDecideModels && {
      to: '/work?tab=models',
      label: 'Model requests',
      value: modelReqCount,
      detail: 'Awaiting your approval',
      alert: Boolean(modelReqCount),
    },
    canDecideReleases && {
      to: '/work?tab=context_product_approvals',
      label: 'Context products',
      value: releaseReqCount,
      detail: 'Awaiting release approval',
      alert: Boolean(releaseReqCount),
    },
    // No feed behind this tab yet, so it has no capability of its own and
    // simply accompanies the queues that do.
    (canDecideModels || canDecideReleases) && {
      to: '/work?tab=pulse_data_approvals',
      label: 'Pulse data',
      value: 0,
      detail: 'Awaiting data approval',
    },
  ].filter(Boolean) as {
    to: string; label: string; value: number; detail: string; alert?: boolean
  }[]
  const navigate = useNavigate()

  const lakes: any[] = lakeData?.lakes ?? []
  const products: any[] = prodData?.products ?? []


  /* ---- the filters -----------------------------------------------------
   *
   * NOTHING BELOW IS A FIXED TOP TEN ANY MORE. Every chart used to slice the
   * first N products in whatever order the server returned, so a reader who
   * wanted the eleventh had no way to reach it and no way to know it existed.
   *
   * Four controls, and they are the four axes this data actually has: which
   * lake, which release stage, how recently the product was created, and how
   * many rows to draw. They are applied ONCE, here, so every figure on the page
   * describes the same set — a page where two charts answer different questions
   * because one of them filtered is worse than a page with no filter at all. */
  const [fLake, setFLake] = useState<string>('all')
  const [fStage, setFStage] = useState<string>('all')
  const [fSince, setFSince] = useState<string>('all')
  const [fTop, setFTop] = useState<number>(10)
  const [fSort, setFSort] = useState<'concepts' | 'edges' | 'sources' | 'context' | 'name'>('concepts')

  const allProducts: any[] = est?.products ?? []

  const lakeOptions = useMemo(() => {
    const seen = new Map<string, string>()
    for (const pr of allProducts) if (pr.lake_id) seen.set(pr.lake_id, pr.lake)
    return [...seen].map(([id, name]) => ({ id, name })).sort((a, b) => a.name.localeCompare(b.name))
  }, [allProducts])

  /** Every chart's input: filtered, then sorted, then cut to the chosen size. */
  const estate = useMemo(() => {
    const cut =
      fSince === 'all' ? 0
      : Date.now() - (fSince === '7d' ? 7 : fSince === '30d' ? 30 : 90) * 86_400_000
    const rank = (x: any) =>
      fSort === 'name' ? 0
      : fSort === 'edges' ? x.edges
      : fSort === 'sources' ? x.sources
      : fSort === 'context' ? x.context
      : x.concepts
    return allProducts
      .filter((x) => fLake === 'all' || x.lake_id === fLake)
      .filter((x) => fStage === 'all' || x.stage === fStage)
      .filter((x) => !cut || (x.created_at && Date.parse(x.created_at) >= cut))
      .sort((a, b) => (fSort === 'name' ? a.name.localeCompare(b.name) : rank(b) - rank(a)))
      .slice(0, fTop)
  }, [allProducts, fLake, fStage, fSince, fTop, fSort])
  const estTotals: any = est?.totals ?? {}

  /** Release stages, counted by the release console's own rule so the tile and
   *  the tab it opens cannot report different numbers. */
  const stageCounts = useMemo(() => releaseStageCounts(products), [products])

  /** The ten products carrying the most meaning, split by layer.
   *
   *  This replaced a ramp of concepts per LAKE. A lake is a container; nobody
   *  ships one. The question underneath it — where is the meaning, and is it
   *  technical, business or context — is answered per product or not at all.
   */
  const layered = useMemo(() => {
    const top = estate.filter((p) => p.concepts > 0)
    return {
      labels: top.map((p) => short(p.name, 14)),
      series: [
        { label: 'Technical', color: VIZ.series[3], values: top.map((p) => p.technical) },
        { label: 'Business', color: VIZ.series[1], values: top.map((p) => p.business) },
        { label: 'Context', color: VIZ.accent, values: top.map((p) => p.context) },
      ],
      rows: top,
    }
  }, [estate])

  /** The graph each product actually compiled to — nodes and edges, together.
   *
   *  Nodes and edges side by side show shape: a product with many concepts and
   *  few edges has been extracted and not yet related. */
  const graphs = useMemo(() => {
    const top = estate.filter((p) => p.concepts > 0 || p.edges > 0)
    return {
      labels: top.map((p) => short(p.name, 14)),
      series: [
        { label: 'Nodes', color: VIZ.series[1], values: top.map((p) => p.concepts) },
        { label: 'Edges', color: VIZ.accent, values: top.map((p) => p.edges) },
      ],
      any: top.length > 0,
    }
  }, [estate])

  /** Each product's repository, by the directory it is actually laid out in.
   *
   *  This card counted `context/` alone, which on a real estate is two products
   *  out of twenty-four — two bars, and no way to see the other twenty-two.
   *  A repository is a TREE: `rules/`, `glossary/`, `entities/`, `metrics/`,
   *  `context/`, and one directory per bound source. That shape is what a
   *  steward recognises, so that is what is drawn.
   *
   *  The six biggest directories across the filtered set get their own band and
   *  everything else is gathered into one. Not a cap for its own sake: seven
   *  colours is where a stacked bar stops being readable, and an "other" band
   *  that is honestly labelled beats twenty bands nobody can tell apart. */
  const repo = useMemo(() => {
    const rows = estate.filter((p) => (p.directories?.length ?? 0) > 0)
    const total = new Map<string, number>()
    for (const pr of rows)
      for (const d of pr.directories)
        total.set(d.directory, (total.get(d.directory) ?? 0) + d.concepts)

    const named = [...total.entries()].sort((a, b) => b[1] - a[1]).slice(0, 6).map(([d]) => d)
    const palette = [VIZ.accent, VIZ.series[1], VIZ.series[2], VIZ.series[3], VIZ.series[4], VIZ.series[5]]

    const series = named.map((dir, i) => ({
      label: dir,
      color: palette[i],
      values: rows.map((pr) =>
        (pr.directories.find((d: any) => d.directory === dir)?.concepts ?? 0)),
    }))
    const other = rows.map((pr) =>
      pr.directories
        .filter((d: any) => !named.includes(d.directory))
        .reduce((a: number, d: any) => a + d.concepts, 0))
    if (other.some((n) => n > 0)) {
      series.push({ label: 'other', color: '#CBD1D6', values: other })
    }
    return { labels: rows.map((pr) => short(pr.name, 14)), series, any: rows.length > 0 }
  }, [estate])

  /** Which products the stage chart counts: everything the lake and date
   *  filters allow, WITHOUT the row cap. "How much of the estate is released"
   *  is a question about the estate; capping it at ten answers a different
   *  question every time somebody moves the slider. */
  //  FROM `products`, NOT `allProducts`. `dashboard/estate` resolves a product
  //  to ONE stage, so a product serving Prod with a UAT candidate open counted
  //  as prod alone -- while the In UAT and In Prod tiles above, which use the
  //  release console's rule, counted it in both. Two numbers for one product on
  //  one screen. The chart reads the console's rule now, so they agree.
  const scopeForStages = useMemo(() => {
    const cut =
      fSince === 'all' ? 0
      : Date.now() - (fSince === '7d' ? 7 : fSince === '30d' ? 30 : 90) * 86_400_000
    return products
      .filter((x) => fLake === 'all' || x.lake_id === fLake)
      .filter((x) => !cut || (x.created_at && Date.parse(x.created_at) >= cut))
  }, [products, fLake, fSince])

  /** Products by release stage. THREE, not four.
   *
   *  `draft` and `dev` are one state on this screen: neither is released, and
   *  both are somebody still building. A product is `dev` until it has a UAT
   *  candidate, `uat` until that candidate is promoted, then `prod`. The server
   *  collapses them the same way, so the chart and the release console agree. */
  const stages = useMemo(() => {
    const n = releaseStageCounts(scopeForStages)
    const counts: Array<[string, string, number]> = [
      ['dev', 'DEV', n.offConsole],
      ['uat', 'UAT', n.uat],
      ['prod', 'PROD', n.prod],
    ]
    return counts.map(([k, label, value]) => {
      // The stage filter still narrows this, as it did before: at UAT the other
      // two bars read zero rather than the chart ignoring the control above it.
      const shown = fStage === 'all' || fStage === k ? value : 0
      return {
        label,
        value: shown,
        title: `${shown} product(s) at ${label}`,
      }
    })
  }, [scopeForStages, fStage])

  /** The release track as DATES. A stage count says three are at UAT; it
   *  cannot say when any of them got there, or that four were built in one
   *  afternoon while another has sat in dev a week. That is a duration, and a
   *  duration wants a timeline. */
  const timeline = useMemo(
    () =>
      estate
        .filter((p) => p.milestones?.created)
        .slice(0, 12)
        .map((p) => ({
          label: short(p.name, 18),
          start: p.milestones.created,
          // Open until it reaches production — an unfinished row is drawn
          // hollow rather than filled to today, which would claim it ended.
          end: p.milestones.prod ?? null,
          marks: [
            p.milestones.dev && { at: p.milestones.dev, label: 'Dev', color: VIZ.series[3] },
            p.milestones.uat && { at: p.milestones.uat, label: 'UAT', color: VIZ.series[1] },
            p.milestones.prod && { at: p.milestones.prod, label: 'Prod', color: VIZ.accent },
          ].filter(Boolean) as any[],
          title: `${p.name} — created ${String(p.milestones.created).slice(0, 10)}`,
        })),
    [estate],
  )

  /** How the estate grew: products created, accumulating over time.
   *
   *  The one genuine time series on this page, so it gets the one shape built
   *  for a time series. Cumulative rather than per-day because the question is
   *  "how big has this become", not "was Tuesday busy". */
  const growth = useMemo(() => {
    const dated = [...scopeForStages]
      .filter((p) => p.created_at)
      .sort((a, b) => Date.parse(a.created_at) - Date.parse(b.created_at))
    if (dated.length < 2) return { labels: [], values: [] }
    const byDay = new Map<string, number>()
    for (const p of dated) {
      const d = String(p.created_at).slice(0, 10)
      byDay.set(d, (byDay.get(d) ?? 0) + 1)
    }
    const days = [...byDay.keys()].sort()
    let run = 0
    return {
      labels: days.map((d) => new Date(d).toLocaleDateString(undefined, { day: 'numeric', month: 'short' })),
      values: days.map((d) => (run += byDay.get(d) ?? 0)),
    }
  }, [scopeForStages])

  /** The whole selection's meaning as one part-of-whole. Three slices is what
   *  a donut is actually for; the per-product bars beside it answer "which
   *  product", and this answers "what is the estate made of". */
  const layerTotals = useMemo(
    () => [
      { label: 'Technical', value: estate.reduce((a, p) => a + p.technical, 0), color: VIZ.series[3] },
      { label: 'Business', value: estate.reduce((a, p) => a + p.business, 0), color: VIZ.series[1] },
      { label: 'Context', value: estate.reduce((a, p) => a + p.context, 0), color: VIZ.accent },
    ].filter((x) => x.value > 0),
    [estate],
  )

  /** How many sources each product reads, and — on hover — which ones. The
   *  count alone leaves "which systems does this read" a second question. */
  const sourcesByProduct = useMemo(
    () =>
      estate
        .filter((p) => p.sources > 0)
        .map((p) => {
          const names: string[] = p.source_names ?? []
          // A binding whose connection has been removed still counts, so the
          // names can be fewer than the number. Say so rather than look wrong.
          const missing = p.sources - names.length
          const listed = names.length
            ? names.join('\n')
            : 'Source names unavailable'
          return {
            label: short(p.name, 20),
            value: p.sources,
            title: `${p.name} — ${p.sources} source${p.sources === 1 ? '' : 's'}\n${listed}${
              missing > 0 && names.length ? `\n+ ${missing} removed` : ''
            }`,
          }
        }),
    [estate],
  )

  const totals = useMemo(
    () =>
      lakes.reduce(
        (a, l) => ({
          concepts: a.concepts + (l.concepts ?? 0),
          edges: a.edges + (l.edges ?? 0),
          open: a.open + (l.open_items ?? 0),
          openLakes: a.openLakes + ((l.open_items ?? 0) > 0 ? 1 : 0),
          empty: a.empty + ((l.concepts ?? 0) === 0 ? 1 : 0),
        }),
        { concepts: 0, edges: 0, open: 0, openLakes: 0, empty: 0 },
      ),
    [lakes],
  )

  /** Both facts the Lakes tile now carries: how many hold nothing, and how many
   *  departments they span. The second had its own tile, whose caption reported
   *  the lake count the tile beside it already showed. */
  const lakeCaption = useMemo(() => {
    if (lakes.length === 0) return undefined
    const spread = estTotals.workspaces ?? 0
    const state = totals.empty ? `${totals.empty} empty` : 'All hold concepts'
    return spread > 0 ? `${state} · ${spread} departments` : state
  }, [lakes.length, estTotals.workspaces, totals.empty])

  if (loading) return <Loading rows={6} />
  if (error) return <ErrorNote error={error} />


  return (
    <div className="hx-dashboard animate-fade-up">
      <PageHero
        title="Dashboard"
        sub="Monitor products, approvals, and activity across your scope."
        actions={
          <>
            <Link to="/lakes" className="btn btn-light">
              <Layers size={14} /> Open a lake
            </Link>
            <Link to="/catalogue/connections" className="btn btn-brand">
              <Cable size={14} /> Connect a source
            </Link>
          </>
        }
      />

      <div className="hx-dashboard-metrics">
        {/* ONE ROW, left to right: who, where, what feeds it, what reasons over
            it, what was built, what is testing, what is live.
            A CAPTION CARRIES A SECOND FACT OR IT IS NOT DRAWN. Every tile used
            to caption its zero -- "None yet", "Nothing live yet" -- which
            restates the number above it and promises a future the data has not
            earned. `caption` is optional on StatTile, so nothing is drawn.
            Departments is folded into the Lakes caption: its own tile reported
            the lake count, which the tile beside it already carried. */}
        <MetricStrip cols={canSeePeople ? 7 : 6}>
          {canSeePeople && (
            <StatTile label="Users" value={peopleTotal} tone="muted"
              caption={
                peopleTotal === 0
                  ? undefined
                  : peopleUnbound > 0
                    ? `${peopleUnbound} without a role`
                    : orgWide
                      ? 'Across the organisation'
                      : 'In this department'
              }
              onClick={() => navigate('/administration')} />
          )}
          <StatTile label="Lakes" value={estTotals.lakes ?? lakes.length} tone="brand"
            caption={lakeCaption}
            onClick={() => navigate('/lakes')} />
          {/* Active connections, captioned with whether any are failing.
              THE ONE TILE THAT DOES NOT NARROW. `helix_connections` carries no
              scope_path -- `helix_lakes` is the only table that does -- so this
              counts the whole organisation whatever the binding. Said out loud
              on a departmental binding rather than left to look departmental. */}
          <StatTile label="Connections" value={estTotals.sources ?? 0}
            tone={(estTotals.sources_failing ?? 0) > 0 ? 'warn' : 'muted'}
            caption={
              (estTotals.sources ?? 0) === 0
                ? undefined
                : (estTotals.sources_failing ?? 0) > 0
                  ? `${estTotals.sources_failing} not connecting`
                  : orgWide
                    ? 'All connecting'
                    : 'All connecting · org-wide'
            }
            onClick={() => navigate('/catalogue/connections')} />
          {/* Whether the models are DOING anything is the second fact: one that
              no task uses is registered, not working. "Task slot" is our word,
              not the reader's, so the caption says use rather than mechanism.
              Org-wide, as Connections is. */}
          <StatTile label="Models" value={modelsActive}
            tone={modelsActive > 0 && modelSlotsBound === 0 ? 'warn' : 'muted'}
            caption={
              modelsActive === 0
                ? undefined
                : modelSlotsBound === 0
                  ? 'Not in use'
                  : `Used by ${modelSlotsBound} of ${modelSlots} tasks`
            }
            onClick={() => navigate('/catalogue/models')} />
          <StatTile label="Context products" value={estTotals.products ?? products.length} tone="muted"
            caption={
              (estTotals.products ?? products.length) === 0
                ? undefined
                : stageCounts.offConsole > 0
                  ? `${stageCounts.offConsole} in development`
                  : 'All released'
            }
            onClick={() => navigate('/operations')} />
          <StatTile label="In UAT" value={stageCounts.uat} tone="muted"
            caption={stageCounts.uat > 0 ? 'Approved, ready for Prod' : undefined}
            onClick={() => navigate('/operations?stage=uat')} />
          <StatTile label="In Prod" value={stageCounts.prod} tone="brand"
            onClick={() => navigate('/operations?stage=prod')} />
        </MetricStrip>
      </div>

      {/* NOTHING TO DECIDE, NO SECTION. A Creator holds the request end of the
          ladder and none of the approve end, so this whole band was three cards
          reading 0 above a queue they cannot act on. Each card is gated on the
          capability that decides it, and the band disappears when none is held. */}
      {approvalCards.length > 0 && (
      <div>
          <SectionHead
            title={<SectionTitle icon={<Activity size={16} />} label="Operational overview" />}
            sub="Requests awaiting your decision."
            right={
              <Link to="/work" className="btn btn-light !text-[12px]">
                Open approvals <ArrowRight size={14} />
              </Link>
            }
          />

          <div className="hx-dashboard-command">
            <div
              className="hx-dashboard-status-grid"
              style={{ gridTemplateColumns: `repeat(${approvalCards.length}, minmax(0, 1fr))` }}
            >
              {approvalCards.map((card) => (
                <StatusSummary key={card.to} {...card} />
              ))}
            </div>

          </div>
      </div>
      )}

      {/* ---- the analytics ------------------------------------------------ */}
      <SectionHead
        title={<SectionTitle icon={<Layers size={16} />} label="Context product overview" />}
        sub="Choose the product set once; every estate chart below updates to match."
      />
      <div className="hx-dashboard-filterbar">
        <div className="hx-dashboard-filter-intro">
          <span className="hx-dashboard-filter-icon"><SlidersHorizontal size={16} /></span>
          <span>
            <strong>Filter analytics</strong>
            <small>Product controls update every estate chart</small>
          </span>
        </div>
        <div className="hx-dashboard-filter-controls">
          <Picker label="Lake" value={fLake} onChange={setFLake}
            options={[{ v: 'all', l: 'All lakes' },
                      ...lakeOptions.map((x) => ({ v: x.id, l: x.name }))]} />
          <Picker label="Created" value={fSince} onChange={setFSince}
            options={[{ v: 'all', l: 'Any time' }, { v: '7d', l: 'Last 7 days' },
                      { v: '30d', l: 'Last 30 days' }, { v: '90d', l: 'Last 90 days' }]} />
          <StagePicker value={fStage} onChange={setFStage} />
          <span className="hx-dashboard-filter-divider" aria-hidden />
          <div className="hx-dashboard-display-controls" title="These controls affect ranked product charts only">
            <Picker label="Rank by" value={fSort} onChange={(v) => setFSort(v as any)}
              options={[{ v: 'concepts', l: 'Concepts' }, { v: 'edges', l: 'Edges' },
                        { v: 'context', l: 'Context' }, { v: 'sources', l: 'Sources' },
                        { v: 'name', l: 'Name' }]} />
            <Picker label="Show" value={String(fTop)} onChange={(v) => setFTop(Number(v))}
              options={[{ v: '5', l: 'Top 5' }, { v: '10', l: 'Top 10' },
                        { v: '20', l: 'Top 20' }, { v: '999', l: 'All' }]} />
          </div>
        </div>
        {(fLake !== 'all' || fStage !== 'all' || fSince !== 'all' || fTop !== 10 || fSort !== 'concepts') && (
          <button
            type="button"
            className="hx-dashboard-clear"
            onClick={() => {
              setFLake('all')
              setFStage('all')
              setFSince('all')
              setFTop(10)
              setFSort('concepts')
            }}
          >
            Clear filters
          </button>
        )}
      </div>

      {/* WHAT THE FIGURES BELOW ARE ABOUT. A filtered page that does not say it
          is filtered is a page reporting a number somebody will quote. */}
      <p className="hx-dashboard-scope-summary">
        Showing {estate.length} of {allProducts.length} product(s)
        {fLake !== 'all' && <> in <b>{lakeOptions.find((x) => x.id === fLake)?.name}</b></>}
        {fStage !== 'all' && <> at <b>{fStage.toUpperCase()}</b></>}
        {fSince !== 'all' && <> created in the last <b>{fSince.replace('d', ' days')}</b></>}
        {estate.length === 0 && ' — nothing matches these filters.'}
      </p>

      {/* THE WIDE CHARTS GET THE PAGE. Two of these are stacked bars with
          up to seven bands across ten products; in a third of the width the
          bands come out thinner than the rules between them. */}
      <div className="grid gap-4 xl:grid-cols-3">
        <ChartFrame
          className="xl:col-span-2"
          title="Graph size by product"
          question="How big is each product's graph, and has it been related yet?"
          legend={graphs.series.map((x) => ({ label: x.label, color: x.color! }))}
          source="Accepted edges only — proposed relationships are not counted until somebody approves them."
        >
          {graphs.any ? (
            <StackedColumns labels={graphs.labels} series={graphs.series} height={248} />
          ) : (
            <Empty title="Nothing has been compiled" />
          )}
        </ChartFrame>

        {/* THREE SLICES OF ONE WHOLE — which is what a donut is for, and what
            three columns of 22, 1 and 1 were not: two of them were a hairline
            against the axis and the share was left to be worked out. */}
        <ChartFrame
          title="Products by stage"
          question="How much of the estate is actually released?"
          legend={stages.map((x, i) => ({ label: x.label, color: [VIZ.series[3], VIZ.series[1], VIZ.accent][i] }))}
          source="Dev is everything the release console does not show. A product serving Prod with a UAT candidate open counts in both, so the slices can total more than the centre."
        >
          {scopeForStages.length ? (
            <div className="flex justify-center py-3">
              <DonutChart
                data={stages.map((x, i) => ({
                  label: x.label,
                  value: x.value,
                  color: [VIZ.series[3], VIZ.series[1], VIZ.accent][i],
                }))}
                size={210}
                thickness={32}
                centerValue={scopeForStages.length}
                centerLabel="products"
              />
            </div>
          ) : (
            <Empty title="No products" />
          )}
        </ChartFrame>
      </div>

      <SectionHead
        title={<SectionTitle icon={<BarChart3 size={16} />} label="Advanced estate analytics" />}
        sub="Inspect repository structure, release progress, semantic composition, and source coverage."
      />

      <div className="mt-4">
        <ChartFrame
          title="Repository composition"
          question="What is inside each product's repository?"
          legend={repo.series.map((x) => ({ label: x.label, color: x.color! }))}
          source="Top-level directories. The six largest are named; the rest are gathered into one band."
        >
          {repo.any ? (
            <StackedColumns labels={repo.labels} series={repo.series} height={248} />
          ) : (
            <Empty
              title="No product has a repository"
              detail="Compile a product to lay one out."
            />
          )}
        </ChartFrame>
      </div>

      {/* A DURATION, WHICH NO COUNT ON THIS PAGE CAN SHOW. */}
      <div className="mt-4 grid gap-4 xl:grid-cols-3">
        <ChartFrame
          className="xl:col-span-2"
          title="Release timeline"
          question="How long has each product taken to get where it is?"
          source="Diamonds mark Dev, UAT and Prod. A hollow bar is still running."
        >
          {timeline.length ? (
            <div className="py-2">
              <Timeline rows={timeline} labelWidth={150} />
            </div>
          ) : (
            <Empty title="No release history" />
          )}
        </ChartFrame>

        <ChartFrame
          title="Estate growth"
          question="How fast is this estate being built?"
          legend={[{ label: 'Products', color: VIZ.accent }]}
          source="Cumulative, by the day each product was created."
        >
          {growth.labels.length > 1 ? (
            <AreaTrend
              labels={growth.labels}
              series={[{ label: 'Products', values: growth.values }]}
              height={220}
              showDots
              ariaLabel="Products created over time"
            />
          ) : (
            <Empty title="Not enough history to draw a trend" />
          )}
        </ChartFrame>
      </div>

      {/* MOVED DOWN from above the attention band, and now beside the charts
          it belongs with. The donut answers "what is the estate made of"; the
          bars beside it answer "which product". */}
      <div className="mt-4 grid gap-4 xl:grid-cols-[minmax(0,1fr)_minmax(0,20rem)]">
        <ChartFrame
          title="Meaning by product"
          question="Where does the meaning sit, and what kind is it?"
          legend={layered.series.map((x) => ({ label: x.label, color: x.color! }))}
          source="Technical is source tables and documents; context is what a person approved."
        >
          {layered.rows.length ? (
            <StackedColumns labels={layered.labels} series={layered.series} height={250} />
          ) : (
            <Empty title="No product in this selection holds concepts" />
          )}
        </ChartFrame>

        <ChartFrame
          title="Across the selection"
          question="What is this estate made of?"
          legend={layerTotals.map((x) => ({ label: x.label, color: x.color! }))}
        >
          {layerTotals.length ? (
            <div className="flex justify-center py-3">
              <DonutChart
                data={layerTotals}
                size={200}
                thickness={30}
                centerValue={fmt(layerTotals.reduce((a, x) => a + x.value, 0))}
                centerLabel="concepts"
              />
            </div>
          ) : (
            <Empty title="Nothing to split" />
          )}
        </ChartFrame>
      </div>

      <div className="mt-4">
        <ChartFrame
          title="Sources by product"
          question="How many systems does each product read?"
          source="Bound at product level; a lake only holds them."
        >
          {sourcesByProduct.length ? (
            <div className="py-2">
              <HBars data={sourcesByProduct} labelWidth={140} barHeight={22} gap={9} />
            </div>
          ) : (
            <Empty title="No product reads a source" />
          )}
        </ChartFrame>
      </div>

      <div className="py-5" />
    </div>
  )
}



/**
 * One control, five instances, so the filter bar reads as one thing.
 *
 * A native `<select>` on purpose: it is keyboard- and screen-reader-correct
 * without a line of code, and a bespoke listbox on a filter that changes a
 * chart is a lot of surface for no gain a reader can see.
 */
function Picker({ label, value, onChange, options }: {
  label: string
  value: string
  onChange: (v: string) => void
  options: Array<{ v: string; l: string }>
}) {
  return (
    <label className="flex items-center gap-1.5 text-[12px] text-ink-600">
      <span className="font-semibold text-ink-600">{label}</span>
      <select
        className="rounded-md border border-ink-900/[0.16] bg-paper px-2.5 py-1.5 text-[13px] text-ink-800"
        value={value}
        onChange={(e) => onChange(e.target.value)}
      >
        {options.map((o) => (
          <option key={o.v} value={o.v}>{o.l}</option>
        ))}
      </select>
    </label>
  )
}

function StagePicker({ value, onChange }: { value: string; onChange: (value: string) => void }) {
  const stages = [
    { value: 'all', label: 'All' },
    { value: 'dev', label: 'Dev' },
    { value: 'uat', label: 'UAT' },
    { value: 'prod', label: 'Prod' },
  ]
  return (
    <div className="hx-dashboard-stage-filter" role="group" aria-label="Filter by release stage">
      <span>Stage</span>
      <div className="hx-dashboard-stage-options">
        {stages.map((stage) => (
          <button
            key={stage.value}
            type="button"
            aria-pressed={value === stage.value}
            className={value === stage.value ? 'is-active' : undefined}
            onClick={() => onChange(stage.value)}
          >
            {stage.label}
          </button>
        ))}
      </div>
    </div>
  )
}

function SectionTitle({ icon, label }: { icon: ReactNode; label: string }) {
  return (
    <span className="hx-dashboard-section-title">
      {icon}
      <span>{label}</span>
    </span>
  )
}

function StatusSummary({ to, label, value, detail, alert }: {
  to: string
  label: string
  value: number
  detail: string
  alert?: boolean
}) {
  return (
    <Link to={to} className={alert ? 'hx-dashboard-status is-alert' : 'hx-dashboard-status'}>
      <span className="hx-dashboard-status-icon">
        {alert ? <AlertTriangle size={18} /> : <CheckCircle2 size={18} />}
      </span>
      <span>
        <strong>{Number(value).toLocaleString()}</strong>
        <b>{label}</b>
        <small>{detail}</small>
      </span>
      <ArrowRight size={16} className="ml-auto" />
    </Link>
  )
}

/** Axis labels have to fit under a column; a 24-character lake name does not. */
function short(v?: string, n = 16): string {
  const t = String(v ?? '\u2014')
  if (t.length <= n) return t
  // Elide the MIDDLE. Six lakes named "Lifecycle Walk <hash>" share a
  // 15-character prefix, so trimming the tail renders all six as the same
  // axis label. The full name stays in the tooltip.
  const head = Math.ceil((n - 1) / 2)
  const tail = Math.floor((n - 1) / 2)
  return t.slice(0, head) + '\u2026' + t.slice(t.length - tail)
}

function fmt(n?: number) {
  if (n == null) return '—'
  return n.toLocaleString()
}

export function ago(iso?: string | null) {
  if (!iso) return '—'
  const s = (Date.now() - new Date(iso).getTime()) / 1000
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.floor(s / 60)}m ago`
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`
  return `${Math.floor(s / 86400)}d ago`
}

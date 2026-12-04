import { Link, useOutletContext } from 'react-router-dom'
import { api, useApi } from '../../lib/api'
import {
  ArrowRight,
  Cable,
  GitBranch,
  Share2,
  ShieldAlert,
  SlidersHorizontal,
} from 'lucide-react'
import { Badge, Chip, Empty, cx } from '../../components/ui'
import {
  BrandBand,
  Meter,
  Panel,
  StatTile,
  StepCards,
} from '../../components/patterns'
import { ASSETS } from '../../../design/assets'
import { ChartFrame, DonutChart, HBars, VIZ } from '../../components/charts'
import { RefinementChain } from './ValuePyramid'

/**
 * One lake's health, its sources and its shape, in a single glance.
 *
 * ── The paragraphs this tab used to print ────────────────────────────────
 * Four panels carried a subtitle that was really an essay, and the reader who
 * needed them needed them once. They are kept here, and on the tooltips of the
 * exact controls they explain:
 *
 * · **Ontology sprawl is the failure mode of every catalogue product**, so
 *   registering a custom concept type is an approved act with an impact
 *   preview rather than a free-text field.
 * · **A certificate that expires drops the concept to steward-verified rather
 *   than to nothing.** The audit question is "was this certified in March?",
 *   and a status that vanishes cannot answer it.
 * · **The seven edge families** are grounding, structure, governance, time,
 *   quality, expertise and consumption. The list is closed on purpose — an
 *   eighth family is a schema change, not a config toggle.
 * · **Capability flags are flags, not promises.** A polled source is never
 *   badged "live", and a connector that cannot see deletions says so, because
 *   a watermark poll leaves no `updated_at` behind on a row that vanished.
 * · **"Bound sources: 3" on a lake nobody had bound anything to** was the
 *   original defect on this screen: the query behind it had no filter of any
 *   kind, and the label made the number read as a decision. It now counts what
 *   this lake COMPILES FROM and says when that is a default rather than a
 *   choice — because approving a connector for a department and binding it to
 *   a lake are two different acts by two different people.
 */
export function TabOverview() {
  const { lakeId, overview } = useOutletContext<any>()
  // The overview payload does not carry a product count; the pyramid's top
  // tier is the whole reason the shape reads as a value chain, so it is worth
  // one cheap read rather than a tier that says "—".
  const { data: prodData } = useApi<any>(() => api.products(), [])
  const products: number = (prodData?.products ?? []).filter(
    (p: any) => p.lake_id === lakeId,
  ).length
  const byType: any[] = overview?.concepts_by_type ?? []
  const byFamily: any[] = overview?.edges_by_family ?? []
  const connections: any[] = overview?.connections ?? []
  const sel = overview?.source_selection

  const totalConcepts = byType.reduce((s, t) => s + t.count, 0)
  const totalEdges = byFamily.reduce((s, f) => s + f.count, 0)
  const awaiting = (overview?.open_reconciliation_proposals ?? 0) + (overview?.proposed_edges ?? 0)


  /* Nothing curated and nothing bound: the lake exists, and that is all. */
  const isNew = totalConcepts === 0 && totalEdges === 0

  if (isNew) {
    const bound = sel?.bound ?? 0
    const available = sel?.available ?? connections.length
    return (
      <div className="space-y-4">
        <BrandBand
          art={ASSETS.banner1.src}
          title={bound === 0 ? 'Choose what this lake reads' : 'Brief the Autopilot'}
          body={
            bound === 0
              ? `A lake reads what it is given. ${available} approved source${available === 1 ? '' : 's'} are waiting in your Catalogue.`
              : `${bound} source${bound === 1 ? '' : 's'} bound. The Autopilot inspects the discovered schema and proposes the first concepts for a person to approve.`
          }
          actions={
            <>
              <Link to={bound === 0 ? '../fabric' : '../compose'} className="btn btn-brand">
                {bound === 0 ? 'Choose sources' : 'Open Compose'} <ArrowRight size={14} />
              </Link>
              <Link to="/catalogue/connections" className="btn btn-light">
                Connect a new source
              </Link>
            </>
          }
        />

        <StepCards
          steps={[
            {
              n: '01',
              pict: ASSETS.pictWorld.src,
              title: 'Choose sources',
              body: 'Pick from the approved connections in your Catalogue. Schema is discovered, not declared.',
            },
            {
              n: '02',
              pict: ASSETS.pictOpex.src,
              title: 'Curate the concepts',
              body: 'The Autopilot proposes; a person approves. Every decision lands in the ledger.',
            },
            {
              n: '03',
              pict: ASSETS.pictGrowth.src,
              title: 'Build a context product',
              body: 'Version it, release it, and grant access on its own cadence.',
            },
          ]}
        />
      </div>
    )
  }

  return (
    <div className="space-y-4">
      {/* No hero on this tab. The cockpit masthead above already names the lake
          and carries its figures; a second header here was two headers stacked
          and a sentence explaining a screen the reader is already looking at. */}
      {/* The four figures that used to sit here are now in the cockpit masthead
          directly above, which carries them on every tab. Repeating them was
          the same four numbers twice within 200 vertical pixels. */}

      <div className={cx('grid items-start gap-4 lg:grid-cols-3', byType.length === 0 && 'hidden')}>
        <ChartFrame
          className="lg:col-span-3"
          title="What this lake knows"
          question="Concepts by governed type."
          source={
            byType.length
              ? `${totalConcepts.toLocaleString()} concept(s) across ${byType.length} type(s). A new type is an approved act, not a free-text field.`
              : undefined
          }
        >
          {byType.length === 0 ? (
            <Empty title="No concepts yet." detail="Brief the Autopilot on the Compose tab." />
          ) : (
            <HBars
              data={byType.map((t) => ({ label: t.type, value: t.count }))}
              labelWidth={150}
              barHeight={22}
              gap={9}
            />
          )}
        </ChartFrame>

      </div>

      <div className="grid items-start gap-4 lg:grid-cols-2">
        <ChartFrame
          title="Edge families"
          question="Seven families, closed by design."
          source="An eighth family is a schema change, not a config toggle."
        >
          {byFamily.length === 0 ? (
            <Empty title="No edges yet." />
          ) : (
            <div className="flex flex-wrap items-center gap-6">
              <DonutChart
                data={byFamily.map((f, i) => ({
                  label: f.family,
                  value: f.count,
                  color: VIZ.series[i % VIZ.series.length],
                }))}
                size={148}
                thickness={24}
                centerValue={totalEdges.toLocaleString()}
                centerLabel="edges"
              />
              <div className="min-w-[160px] flex-1 space-y-1.5">
                {byFamily.map((f, i) => (
                  <div key={f.family} className="flex items-center gap-2 text-[12px]">
                    <span
                      aria-hidden
                      className="h-[9px] w-[14px] shrink-0 rounded-[2px]"
                      style={{ background: VIZ.series[i % VIZ.series.length] }}
                    />
                    <span className="capitalize text-ink-600">{f.family}</span>
                    <span className="figure ml-auto font-semibold text-ink-900">{f.count}</span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </ChartFrame>

        {/* The lake as a value chain, drawn.
            This slot used to list the sources — which is a Data Fabric question
            asked on the wrong screen, and it answered it twice over since the
            masthead already counts them. What belongs on an Overview is the
            SHAPE: how many physical sources become how much curated meaning,
            and how many products are served off it. Three numbers whose whole
            point is their ratio, so they are drawn as one figure rather than
            three tiles that make the reader do the division. */}
        <ChartFrame
          title="From sources to products"
        >
          <RefinementChain
            tiers={[
              {
                label: 'Context products',
                value: products,
                caption: products === 1 ? 'served from this lake' : 'served from this lake',
              },
              {
                label: 'Curated concepts',
                value: totalConcepts,
                caption: `${totalEdges.toLocaleString()} typed edge(s) between them`,
              },
              {
                label: 'Sources read',
                value: sel?.bound ?? connections.filter((c: any) => c.bound !== false).length,
                caption: `of ${sel?.available ?? connections.length} your Catalogue offers`,
              },
            ]}
          />
        </ChartFrame>
      </div>
    </div>
  )
}


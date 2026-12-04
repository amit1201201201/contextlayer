import { useNavigate } from 'react-router-dom'
import {
  Boxes,
  Cable,
  Code2,
  Cpu,
  Library,
  Plug,
  ShieldCheck,
  Repeat2,
} from 'lucide-react'

import { api, useApi } from '../../lib/api'
import { ErrorNote, Loading } from '../../components/ui'
import { FooterBanner, NavTile, PageHero } from '../../components/patterns'
import { ChartFrame, HBars } from '../../components/charts'

/**
 * The Catalogue — one shelf for everything the organisation has registered.
 *
 * **One shelf, not four admin screens.** A connection, the model allowed to
 * read through it, the skill that uses the result and the MCP server exposing
 * it are four halves of the same governance decision; filing them apart is how
 * an estate ends up half-governed.
 *
 * The page states what each shelf is and how much is on it, and then gets out
 * of the way. It used to carry a paragraph per card explaining the weight of
 * the decision behind it — true, well-written, and completely wrong for a
 * landing page: nobody arrives here to read, they arrive to go somewhere. That
 * writing now lives on the shelf it belongs to, where the decision is actually
 * made.
 */

interface Shelf {
  key: string
  to: string
  label: string
  icon: typeof Cable
  blurb: string
  /**
   * `undefined` means **this shelf reported nothing**, and it is rendered as an
   * em dash rather than a zero. The difference matters: "0 connections" is a
   * claim about the estate, and this page made it wrongly for months — every
   * count read `data.connections` while the wire nests them under
   * `data.shelves.connections`, so a workspace with six live sources, two
   * models and ten MCP servers rendered as an empty shelf on the one screen
   * that exists to say what the organisation has registered.
   */
  count: (s: any) => number | string | undefined
  countLabel: string
}

const SHELVES: Shelf[] = [
  {
    key: 'connections',
    to: '/catalogue/connections',
    label: 'Context Connect',
    icon: Cable,
    blurb: 'Enterprise systems, applications and data sources — read in place.',
    count: (s) => s.connections?.active ?? 0,
    countLabel: 'connections',
  },
  {
    key: 'models',
    to: '/catalogue/models',
    label: 'Model Catalogue',
    icon: Cpu,
    blurb: 'Which models are allowed, under whose key, and for which job.',
    count: (s) => s.models?.active ?? 0,
    countLabel: 'models',
  },
  {
    key: 'mcp',
    to: '/catalogue/mcp',
    label: 'MCP Servers',
    icon: Plug,
    blurb: 'Managed endpoints and tools exposed over MCP.',
    count: (s) => s.mcp?.live ?? 0,
    countLabel: 'servers',
  },
  {
    key: 'tools',
    to: '/catalogue/tools',
    label: 'Reference Tools',
    icon: Library,
    blurb: 'Standards, schemas and lookup libraries behind deterministic answers.',
    count: (s) => s.reference_tools?.total ?? 0,
    countLabel: 'libraries',
  },
  {
    key: 'skills',
    to: '/catalogue/skills',
    label: 'Skills',
    icon: Code2,
    blurb: 'Reusable skills and actions that orchestrate work.',
    count: (s) => s.skills,
    countLabel: 'skills',
  },
  // THE TYPE REGISTRY IS HIDDEN, NOT REMOVED. `/catalogue/types` still routes
  // and still renders, so a bookmark or an inbound link keeps working; it is
  // simply no longer advertised here or in the rail. The node and edge types
  // an organisation sanctions are a thing a steward configures once, and
  // giving it a card gave it the same weight as Models and Consumers, which
  // people use every day.
  {
    key: 'exchange',
    to: '/catalogue/exchange',
    label: 'Internal Exchange',
    icon: Repeat2,
    blurb: 'Finished products other teams have published, with their trust signals.',
    count: (s) => s.exchange?.published ?? 0,
    countLabel: 'published assets',
  },
]

export function CatalogueHub() {
  const navigate = useNavigate()
  const { data, error, loading } = useApi<any>(() => api.catalogueHub(), [])
  // The wire nests every shelf under `shelves`. The fallback to the root keeps
  // an older deployment working rather than blanking the page.
  const s = data?.shelves ?? data ?? {}

  const registered = SHELVES.map((shelf) => ({ shelf, n: shelf.count(s) })).filter(
    (r) => typeof r.n === 'number' && r.n > 0,
  ) as Array<{ shelf: Shelf; n: number }>
  const total = registered.reduce((a, r) => a + r.n, 0)

  return (
    <div className="space-y-4">
      <PageHero
        eyebrow="Catalogue"
        title="Catalogue"
        sub="Browse approved sources, models, tools, and reusable assets."
        motif="blocks"
        metrics={
          data
            ? [
                { label: 'Registered assets', value: total, tone: 'brand' },
                { label: 'Shelves in use', value: `${registered.length} of ${SHELVES.length}` },
                {
                  label: 'Unhealthy connections',
                  value: s.connections?.unhealthy ?? 0,
                  tone: s.connections?.unhealthy ? 'danger' : undefined,
                },
                { label: 'Tasks using a model', value: `${s.models?.bound_slots ?? 0}/${s.models?.slots ?? 0}` },
              ]
            : undefined
        }
      />

      {error && <ErrorNote error={error} />}
      {loading && <Loading rows={4} />}

      {data && (
        <div className="stagger grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
          {SHELVES.map((shelf) => {
            const n = shelf.count(s)
            return (
              <NavTile
                key={shelf.key}
                icon={<shelf.icon size={20} />}
                title={shelf.label}
                detail={shelf.blurb}
                count={n === undefined ? '—' : n}
                countLabel={shelf.countLabel}
                onClick={() => navigate(shelf.to)}
              />
            )
          })}
        </div>
      )}

      {registered.length > 0 && (
        <ChartFrame
          title="What is on the shelf"
          question="Registered assets by kind."
          source={
            data?.note ??
            'One governance model across the whole AI supply chain — every kind is owned and revocable the same way.'
          }
        >
          <HBars
            data={registered.map((r) => ({ label: r.shelf.label, value: r.n }))}
            labelWidth={170}
            barHeight={22}
            gap={9}
            onSelect={(label) => {
              const hit = SHELVES.find((x) => x.label === label)
              if (hit) navigate(hit.to)
            }}
          />
        </ChartFrame>
      )}

      {/* No action, for the reason the Connections banner carries: it led to
          the Decision ledger, which the product no longer offers. */}
      <FooterBanner
        icon={<ShieldCheck size={18} />}
        title="One platform. One governance model."
        detail="Every asset follows the same access controls, approval path and audit trail."
      />
    </div>
  )
}

/**
 * The header every shelf page shares — kept here because the shelves import it.
 */
export function ShelfHeader({
  title,
  eyebrow,
  sub,
  blurb,
  right,
}: {
  title: string
  /** Icon is accepted for call-site compatibility; the hero carries the motif. */
  icon?: React.ReactNode
  eyebrow?: string
  sub?: React.ReactNode
  blurb?: string
  right?: React.ReactNode
}) {
  return (
    <PageHero title={title} sub={sub ?? blurb} actions={right} />
  )
}

export { Boxes }

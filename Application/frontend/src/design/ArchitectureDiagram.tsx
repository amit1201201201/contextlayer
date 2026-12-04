/**
 * **Context Helix — the complete platform architecture**, drawn rather than
 * photographed.
 *
 * The source of truth is slide 2 of `CH_Architecture.pptx`; every label here is
 * transcribed from it, not paraphrased. A PNG export of that slide exists and
 * was the obvious thing to drop in — this is HTML instead, for reasons that are
 * about the reader rather than about purity:
 *
 *   · THE TYPE IS THE POINT. That slide is six columns and ~90 labels across
 *     11.8M EMU. Rasterised into this section's width, its body text lands
 *     between 6 and 8 CSS pixels — legible at 100% on nobody's screen, and
 *     illegible on every phone. A picture of words is not words.
 *   · It reflows. Six columns at xl, three at md, one on a phone, and the
 *     left-to-right flow survives as top-to-bottom order.
 *   · It is selectable, searchable, translatable and readable to a screen
 *     reader, which an image of a diagram is not at any resolution.
 *   · It follows the theme and the type scale, so it ages with the page
 *     instead of becoming the one flat rectangle on it.
 *
 * STRUCTURE, and why two columns are hand-written while four are data.
 * `FLOW_COLUMNS` covers Data Layer, Ingestion, Serving and Downstream, which
 * are all the same shape: a header and a stack of cards. The Helix Engine and
 * the Governed Learning Loop are not that shape — one nests an orange panel of
 * paired tiles between two full-width strips, the other is a ring. Forcing
 * either into the generic renderer would mean a config language expressive
 * enough to describe arbitrary layout, which is JSX with extra steps.
 *
 * Static. No fetch, no counts — this is architecture, not telemetry.
 */
import type { ComponentType, SVGProps } from 'react'

/* THE VENDOR MARKS, from @thesvg/react (glincker/thesvg) -- the library this
   product already uses for the connector catalogue, so the SAP on this diagram
   is the same SAP a user sees when they register a source.

   IMPORTED ONE BY ONE, NOT AS A BARREL. The package carries 6,513 icons; a
   namespace import pulls all of them into the bundle because Vite cannot prove
   which are unused. These 25 are what the diagram names.

   ServiceNow is deliberately absent -- the library has no mark for it, and a
   lettermark standing in among real logos reads as a rendering failure. Its
   card names it in text, like every other product without a glyph. */
import Sap from '@thesvg/react/sap'
import Workday from '@thesvg/react/workday'
import Oracle from '@thesvg/react/oracle'
import Snowflake from '@thesvg/react/snowflake'
import Databricks from '@thesvg/react/databricks'
import Sharepoint from '@thesvg/react/microsoft-sharepoint'
import Jira from '@thesvg/react/jira'
import Postgresql from '@thesvg/react/postgresql'
import Mysql from '@thesvg/react/mysql'
import SqlServer from '@thesvg/react/microsoft-sql-server'
import VsCode from '@thesvg/react/visual-studio-code'
import Claude from '@thesvg/react/claude'
import Cursor from '@thesvg/react/cursor'
import Langchain from '@thesvg/react/langchain'
import Crewai from '@thesvg/react/crewai'
import Clickhouse from '@thesvg/react/clickhouse'
import AzContainerApps from '@thesvg/react/azure-container-apps-environments'
import AzPostgres from '@thesvg/react/azure-azure-database-postgresql-server'
import AzRedis from '@thesvg/react/azure-azure-managed-redis'
import AzBlob from '@thesvg/react/azure-blob-block'
import AzServiceBus from '@thesvg/react/azure-azure-service-bus'
import AzKeyVault from '@thesvg/react/azure-key-vaults'
import AzEntra from '@thesvg/react/azure-entra-managed-identities'
import AzFoundry from '@thesvg/react/azure-ai-studio'
import AzFrontDoor from '@thesvg/react/azure-front-door-and-cdn-profiles'

type Mark = ComponentType<SVGProps<SVGSVGElement>>

type Card = {
  title: string
  /** Sub-lines exactly as the slide has them, in order. */
  lines?: string[]
  /** The vendor marks this card names, in the order the sub-line names them. */
  marks?: Mark[]
}

type FlowColumn = {
  key: string
  header: string
  /** The qualifier the slide prints after the middot in the header bar. */
  qualifier?: string
  cards: Card[]
}

/* -------------------------------------------------------------------------
 * The four columns that are a header and a stack.
 * ---------------------------------------------------------------------- */
const FLOW_COLUMNS: FlowColumn[] = [
  {
    key: 'data',
    header: 'Data layer',
    qualifier: 'sources',
    cards: [
      { title: 'Systems of Record', lines: ['SAP · Workday · Oracle'], marks: [Sap, Workday, Oracle] },
      { title: 'Systems of Data', lines: ['Snowflake · Databricks · DW'], marks: [Snowflake, Databricks] },
      { title: 'Systems of Knowledge', lines: ['SharePoint · docs · SOPs'], marks: [Sharepoint] },
      { title: 'Systems of Work', lines: ['ServiceNow · Jira · BPM'], marks: [Jira] },
      { title: 'Other Data Sources', lines: ['PostgreSQL, MySQL, SQL Server and others'],
        marks: [Postgresql, Mysql, SqlServer] },
    ],
  },
  {
    key: 'ingestion',
    header: 'Ingestion',
    cards: [
      {
        title: 'Context Connect',
        lines: [
          'integration fabric',
          'JDBC · REST · OData · SOAP',
          'log-CDC · webhook · SFTP',
          'on-prem Gateway Agent',
        ],
      },
      {
        title: 'Context Pulse',
        lines: [
          'keeps context true',
          'change capture (CDC)',
          'drift & schema detection',
          'incremental re‑derivation',
        ],
      },
    ],
  },
  {
    key: 'serving',
    header: 'Serving',
    qualifier: 'MCP',
    cards: [
      {
        title: 'Context Gateway',
        lines: ['the one governed door', 'OAuth2 · MCP endpoint', 'REST API integration'],
      },
      { title: 'Marketplace', lines: ['Packs · Registry'] },
      { title: 'Use-Case Hub', lines: ['Verticals & Horizontal'] },
      { title: 'Context Engineering', lines: ['reference consumer'] },
    ],
  },
  {
    key: 'downstream',
    header: 'Downstream',
    cards: [
      { title: 'IDE & coding agents · MCP', lines: ['VS Code · Claude Code · Codex · Cursor'],
        marks: [VsCode, Claude, Cursor] },
      { title: 'Autonomous agents', lines: ['LangGraph · AutoGen · CrewAI'], marks: [Langchain, Crewai] },
      { title: 'Copilots & chat/voice', lines: ['employee & customer Q&A'] },
      { title: 'Workflows', lines: ['invoice · claims · KYC'] },
      { title: 'BI · dashboards · apps', lines: ['governed KPIs · SDK'] },
    ],
  },
]

/** The eight tiles inside the orange panel, in the slide's reading order. */
const GRAPH_TILES: { label: string; mark?: Mark }[] = [
  { label: 'Concepts' },
  { label: 'Typed bitemporal edges' },
  { label: 'Ontology: Entities · Metrics · Rules' },
  { label: 'Skills (governed expertise)' },
  { label: 'OKF Index: index.md · logs' },
  { label: 'Reconciliation Agent' },
  { label: 'Retrieval Engine' },
  { label: 'PostgreSQL', mark: Postgresql },
]

const LOOP_STEPS = ['1 · Signal', '2 · Proposal', '3 · Promote', '4 · Measure']

const GOVERNANCE = [
  'RBAC (personas/scopes)',
  'Approval Engine (maker ≠ checker)',
  'Tenancy (Postgres RLS)',
  'Secrets (Key Vault/KMS)',
  'Observability (OpenTelemetry)',
  'Evaluations (golden + certs)',
  'Guardrails (Anti-Pattern Shield)',
  'Immutable Audit',
]

const AZURE: { label: string; mark: Mark }[] = [
  { label: 'Container Apps', mark: AzContainerApps },
  { label: 'PostgreSQL Flexible', mark: AzPostgres },
  { label: 'Managed Redis', mark: AzRedis },
  { label: 'Blob Storage', mark: AzBlob },
  { label: 'Service Bus + Event Hubs', mark: AzServiceBus },
  { label: 'Key Vault', mark: AzKeyVault },
  { label: 'Entra ID', mark: AzEntra },
  { label: 'Azure Foundry', mark: AzFoundry },
  { label: 'ClickHouse', mark: Clickhouse },
  { label: 'Front Door', mark: AzFrontDoor },
]

/** The four verbs the slide prints on the arrows between columns. */
const STAGES = ['extract', 'compile', 'publish', 'MCP']

/* -------------------------------------------------------------------------
 * Pieces
 * ---------------------------------------------------------------------- */

/**
 * A row of vendor marks, sized so they read as marks rather than as decoration.
 *
 * `aria-hidden`: every logo here duplicates a name already in the card's own
 * sub-line, so announcing them again would read the card's contents twice.
 */
function Marks({ marks, size = 15 }: { marks?: Mark[]; size?: number }) {
  if (!marks?.length) return null
  return (
    <span aria-hidden className="mt-1.5 flex flex-wrap items-center gap-1.5">
      {marks.map((M, i) => (
        <M key={i} width={size} height={size} className="shrink-0" />
      ))}
    </span>
  )
}

/** The orange cap every column wears. */
function ColumnHead({ label, qualifier }: { label: string; qualifier?: string }) {
  return (
    <div className="flex items-baseline gap-1.5 rounded-t-xl bg-pwc-logo-bright px-3.5 py-2 text-white">
      <span className="text-[10.5px] font-bold uppercase tracking-[0.08em]">{label}</span>
      {qualifier && (
        <span className="text-[10.5px] font-normal opacity-80">· {qualifier}</span>
      )}
    </div>
  )
}

/**
 * A card: a bold name, the slide's own sub-lines, and the marks it names.
 *
 * `hx-arch-card` carries the radius and the warm rim — see design/pwc.css. It
 * is a class rather than utilities because the glow is three stacked shadows
 * and a hover transition, which as Tailwind arbitrary values would be an
 * unreadable 200-character string repeated at six call sites.
 */
function Tile({ card, className = '' }: { card: Card; className?: string }) {
  return (
    <div className={`hx-arch-card flex flex-col justify-center px-3.5 py-2.5 ${className}`}>
      <div className="text-[11.5px] font-bold leading-snug text-pwc-ink">{card.title}</div>
      {card.lines?.map((l) => (
        <div key={l} className="mt-0.5 text-[10.5px] leading-snug text-ink-600">
          {l}
        </div>
      ))}
      <Marks marks={card.marks} />
    </div>
  )
}

/** Column body: the quiet field the cards sit on. */
function ColumnBody({ children }: { children: React.ReactNode }) {
  return (
    <div className="hx-arch-well flex flex-1 flex-col gap-2 p-2.5">
      {children}
    </div>
  )
}

/**
 * THE STAGE VERB, on the seam between two columns.
 *
 * Absolutely positioned onto the grid gutter, and shown ONLY from `xl` up —
 * that is the one breakpoint where the six columns are guaranteed to sit in a
 * single row, so a chip pinned to a column's left edge is guaranteed to land in
 * a gutter. Below it the columns stack and the same chip would float over a
 * card. The flow is not lost there: stacking order carries it.
 */
function Stage({ label }: { label: string }) {
  return (
    <span
      aria-hidden
      className="hx-arch-stage absolute -left-5 top-1/2 z-10 hidden -translate-x-1/2 -translate-y-1/2 whitespace-nowrap px-2 py-0.5 text-[9.5px] font-bold uppercase tracking-[0.04em] text-brand-500 xl:inline-block"
    >
      {label} →
    </span>
  )
}

/**
 * The Helix Engine — the widest column, and the only one with internal
 * structure: an authoring strip, the orange semantic core, a two-up row, and
 * the lifecycle band that runs under all of it.
 */
function EngineColumn() {
  return (
    <div className="relative flex h-full flex-col">
      <Stage label={STAGES[1]} />
      <ColumnHead label="The Helix Engine" qualifier="build governed context" />
      <ColumnBody>
        <Tile
          card={{
            title: 'Context Composer + Helix Autopilot',
            lines: ['brief → plan → approve → execute  (plan-first authoring)'],
          }}
          className="text-center [&>div]:text-center"
        />

        {/* THE SEMANTIC CORE, and the only solid orange field in the diagram.
            It is the one block the whole picture is arranged around, so it is
            the one block allowed to carry the brand at full strength. */}
        <div className="hx-arch-core rounded-xl p-2.5">
          <div className="pb-2 pt-1 text-center text-[11px] font-bold uppercase tracking-[0.07em] text-white">
            Context Graph — the semantic core
          </div>
          <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-2">
            {GRAPH_TILES.map((t) => (
              <div
                key={t.label}
                className="flex items-center justify-center gap-1.5 rounded-lg bg-white px-2.5 py-2 text-center text-[10.5px] font-semibold leading-snug text-pwc-ink"
              >
                {t.mark && <t.mark aria-hidden width={13} height={13} className="shrink-0" />}
                <span>{t.label}</span>
              </div>
            ))}
          </div>
        </div>

        <div className="grid flex-1 grid-cols-1 gap-2 sm:grid-cols-2">
          <Tile
            card={{ title: 'Context Atlas', lines: ['stewardship · HITL · certify'] }}
            className="text-center [&>div]:text-center"
          />
          <Tile
            card={{ title: 'Catalogue Hub', lines: ['models · task slots · MCP'] }}
            className="text-center [&>div]:text-center"
          />
        </div>

        <Tile
          card={{
            title: 'Lifecycle   Dev → Test → Prod',
            lines: ['eval gates · promotion · versioning · rollback'],
          }}
          className="text-center [&>div]:text-center"
        />
      </ColumnBody>
    </div>
  )
}

/**
 * The governed learning loop, as an actual ring.
 *
 * The first cut was a 3x3 grid with the steps at the compass points — the same
 * four labels in the same four places, and it read as a table. The claim is
 * that this is a CYCLE, and a cycle has to be drawn: two concentric circles,
 * four curved arrows sweeping clockwise between the steps, and the outcome in
 * the middle.
 *
 * SVG for the ring and the arrows, HTML for the labels, positioned on top with
 * percentages. Text inside SVG does not wrap, does not inherit the type scale
 * and does not resize with the container; the ring behind it is pure geometry
 * and belongs in SVG. `viewBox` + `preserveAspectRatio` keep the two in step at
 * any width.
 *
 * The arrows sit BETWEEN the steps rather than on them (each sweeps the gap
 * from one label to the next), because an arrowhead touching a box reads as
 * pointing AT it rather than as travelling THROUGH the cycle.
 */
function LearningLoop() {
  /* Four arcs on the 42-unit-radius circle, each spanning the gap between two
     adjacent steps: 12 degrees clear of the box it leaves and the box it
     approaches, so no arrowhead lands on a label. */
  const arcs = [
    { d: 'M 72.5 22 A 42 42 0 0 1 92 47', k: 'ne' },
    { d: 'M 92 73 A 42 42 0 0 1 72.5 98', k: 'se' },
    { d: 'M 47.5 98 A 42 42 0 0 1 28 73', k: 'sw' },
    { d: 'M 28 47 A 42 42 0 0 1 47.5 22', k: 'nw' },
  ]

  return (
    <div className="relative flex h-full flex-col">
      <ColumnHead label="Governed learning loop ★" />
      <ColumnBody>
        <div className="relative mx-auto w-full max-w-[290px] py-1">
          {/* Square box, so the circle stays a circle at every width. */}
          <div className="relative w-full pb-[100%]">
            <svg
              viewBox="0 0 120 120"
              className="absolute inset-0 h-full w-full"
              aria-hidden
              focusable="false"
            >
              <circle cx="60" cy="60" r="52" className="fill-none stroke-ink-900/[0.10]" strokeWidth="1" />
              <circle cx="60" cy="60" r="32" className="fill-none stroke-ink-900/[0.10]" strokeWidth="1" />
              <defs>
                <marker
                  id="hx-loop-arrow"
                  viewBox="0 0 10 10"
                  refX="8"
                  refY="5"
                  markerWidth="5"
                  markerHeight="5"
                  orient="auto-start-reverse"
                >
                  <path d="M 0 1 L 9 5 L 0 9 z" fill="#FF5100" />
                </marker>
              </defs>
              {arcs.map((a) => (
                <path
                  key={a.k}
                  d={a.d}
                  className="fill-none stroke-pwc-logo-bright"
                  strokeWidth="1.6"
                  strokeLinecap="round"
                  markerEnd="url(#hx-loop-arrow)"
                />
              ))}
            </svg>

            {/* THE HUB — the thing the cycle produces, in the middle of it. */}
            <div className="absolute left-1/2 top-1/2 w-[38%] -translate-x-1/2 -translate-y-1/2 text-center text-[10.5px] font-bold leading-tight text-brand-500">
              self-improving context
            </div>

            {LOOP_STEPS.map((step, i) => (
              <div
                key={step}
                className="hx-arch-step absolute whitespace-nowrap px-2 py-1 text-center text-[10px] font-semibold text-pwc-ink"
                style={
                  [
                    { left: '50%', top: '2%', transform: 'translate(-50%, 0)' },
                    { left: '100%', top: '50%', transform: 'translate(-100%, -50%)' },
                    { left: '50%', top: '98%', transform: 'translate(-50%, -100%)' },
                    { left: '0%', top: '50%', transform: 'translate(0, -50%)' },
                  ][i]
                }
              >
                {step}
              </div>
            ))}
          </div>
        </div>

        <div className="hx-arch-card mt-auto px-3.5 py-2.5">
          <div className="text-[11px] font-bold leading-snug text-pwc-ink">
            Feedback → proposal → promotion → measured.
          </div>
          <p className="mt-1 text-[10.5px] leading-snug text-ink-600">
            A signal is never an edit — a human approves, the gates ship it, the data proves it
            worked, or it reverts.
          </p>
        </div>
      </ColumnBody>
    </div>
  )
}

/** A full-width band: an orange title bar over a row of equal chips. */
function Plane({
  title,
  note,
  items,
  columns,
}: {
  title: string
  note: string
  /** A bare label, or a label with the mark of the service it names. */
  items: (string | { label: string; mark: Mark })[]
  columns: string
}) {
  return (
    <div className="mt-3">
      <div className="flex flex-wrap items-baseline justify-center gap-x-2 rounded-full bg-pwc-logo-bright px-4 py-1.5 text-white">
        <span className="text-[10.5px] font-bold uppercase tracking-[0.08em]">{title}</span>
        <span className="text-[10.5px] opacity-85">· {note}</span>
      </div>
      <div className={`mt-2.5 grid gap-2 ${columns}`}>
        {items.map((item) => {
          const label = typeof item === 'string' ? item : item.label
          const Mk = typeof item === 'string' ? null : item.mark
          return (
            <div
              key={label}
              className="hx-arch-card flex items-center justify-center gap-1.5 px-2 py-2 text-center text-[10.5px] font-semibold leading-snug text-pwc-ink"
            >
              {Mk && <Mk aria-hidden width={14} height={14} className="shrink-0" />}
              <span>{label}</span>
            </div>
          )
        })}
      </div>
    </div>
  )
}

/* -------------------------------------------------------------------------
 * The diagram
 * ---------------------------------------------------------------------- */
export function ArchitectureDiagram() {
  return (
    <figure className="reveal m-0">
      {/* COLUMN WIDTHS ARE THE SLIDE'S, ROUNDED. Measured off the shape
          offsets in slide2.xml: the engine is 30% of the canvas and the loop
          20%, against ~12% for each of the four stacks. A six-equal-column
          grid would give the semantic core the same room as Ingestion and
          quietly change what the picture claims is central. */}
      <div className="grid grid-cols-1 gap-2 md:grid-cols-2 xl:grid-cols-[1.15fr_0.95fr_2.5fr_1fr_0.95fr_1.6fr] xl:gap-x-10">
        {FLOW_COLUMNS.slice(0, 2).map((col, i) => (
          <div key={col.key} className="relative flex flex-col">
            {i > 0 && <Stage label={STAGES[0]} />}
            <ColumnHead label={col.header} qualifier={col.qualifier} />
            <ColumnBody>
              {col.cards.map((c) => (
                <Tile key={c.title} card={c} className="flex-1" />
              ))}
            </ColumnBody>
          </div>
        ))}

        <EngineColumn />

        {FLOW_COLUMNS.slice(2).map((col, i) => (
          <div key={col.key} className="relative flex flex-col">
            <Stage label={STAGES[2 + i]} />
            <ColumnHead label={col.header} qualifier={col.qualifier} />
            <ColumnBody>
              {col.cards.map((c) => (
                <Tile key={c.title} card={c} className="flex-1" />
              ))}
            </ColumnBody>
          </div>
        ))}

        <LearningLoop />
      </div>

      <Plane
        title="Governance & trust plane"
        note="spans every layer above"
        items={GOVERNANCE}
        columns="grid-cols-2 sm:grid-cols-4 xl:grid-cols-8"
      />
      <Plane
        title="Azure deployment"
        note="private endpoints · TLS 1.2+ · per-tenant RLS isolation · Container Apps"
        items={AZURE}
        columns="grid-cols-2 sm:grid-cols-5 xl:grid-cols-10"
      />

    </figure>
  )
}

export default ArchitectureDiagram

/* The four stage verbs read as a sentence when the columns stack, which is why
   they are a flat list rather than a property on each column: `extract →
   compile → publish → MCP` is one path through the diagram, and a reader on a
   phone should still be able to recite it. */
export const ARCHITECTURE_STAGES = STAGES

/** Exported for the same reason the tiles are data: so a future page can list
 *  the trust plane without re-typing it and letting the two drift. */
export const ARCHITECTURE_PLANES = { governance: GOVERNANCE, azure: AZURE }

export type { Card as ArchitectureCard }

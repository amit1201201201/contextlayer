import {
  siAnthropic,
  siApacheairflow,
  siApachekafka,
  siApachespark,
  siClickhouse,
  siDatabricks,
  siElasticsearch,
  siGooglebigquery,
  siGooglecloud,
  siGooglegemini,
  siHuggingface,
  siLooker,
  siMariadb,
  siMistralai,
  siMongodb,
  siMysql,
  siOllama,
  siPostgresql,
  siRedis,
  siSap,
  siSnowflake,
  siSqlite,
} from 'simple-icons'

import { cx } from './ui'
import { CONNECTOR_SVG_ICONS } from '../lib/connectorIcons'

/**
 * A provider's own mark, wherever the product names that provider.
 *
 * simple-icons has removed OpenAI, AWS (including S3 and DynamoDB),
 * Microsoft/Azure, Oracle and Salesforce (including Tableau) at those
 * companies' request, so those specific marks come from `@thesvg/react`
 * instead (`svgIcon`, resolved via `lib/connectorIcons.tsx`) rather than the
 * `letters` lettermark this component used before that library was wired in.
 * `letters` remains the fallback for anything neither library carries.
 *
 * The colour is kept even where a glyph is absent, because at 20px in a list
 * the colour is what the eye actually sorts by. A wall of identical grey tiles
 * is the thing this component exists to prevent.
 *
 * **Our own objects are not brands.** A Lake, a Product, an Ontology and an
 * Atlas get a consistent icon language in the PwC ramp — never a logo, because
 * inventing a logo for a noun is how a product ends up with forty of them.
 */

interface Brand {
  label: string
  hex: string
  /** A simple-icons record: `{ title, hex, path }`. */
  icon?: { path: string; title: string }
  /** A thesvg.org slug, resolved through `CONNECTOR_SVG_ICONS`. Checked
   *  before `icon` — full-colour vendor art beats a single-colour path. */
  svgIcon?: string
  /** A stroke-drawn lucide path, for a connector that is not a vendor at
   *  all — "Local Files & Folders" reads a filesystem, not a brand, and
   *  giving it someone else's logo (thesvg's closest match is the "Files by
   *  Google" app mark) would misattribute it. Rendered like `ObjectMark`. */
  strokeIcon?: string
  /** Used when no icon source has the mark. One or two characters, never three. */
  letters?: string
}

/**
 * Keyed by what the platform actually stores — a connector `kind`, a model
 * `provider` id. Aliases are listed rather than normalised at the call site, so
 * a screen never has to know that `azure_openai` and `azure` are the same tile.
 */
const BRANDS: Record<string, Brand> = {
  // ---- databases and warehouses ----
  postgres: { label: 'PostgreSQL', hex: '#4169E1', svgIcon: 'postgresql', icon: siPostgresql },
  postgresql: { label: 'PostgreSQL', hex: '#4169E1', svgIcon: 'postgresql', icon: siPostgresql },
  mysql: { label: 'MySQL', hex: '#4479A1', svgIcon: 'mysql', icon: siMysql },
  mariadb: { label: 'MariaDB', hex: '#003545', icon: siMariadb },
  mongodb: { label: 'MongoDB', hex: '#47A248', svgIcon: 'mongodb', icon: siMongodb },
  sqlite: { label: 'SQLite', hex: '#003B57', icon: siSqlite },
  redis: { label: 'Redis', hex: '#FF4438', icon: siRedis },
  snowflake: { label: 'Snowflake', hex: '#29B5E8', svgIcon: 'snowflake', icon: siSnowflake },
  databricks: { label: 'Databricks', hex: '#FF3621', svgIcon: 'databricks', icon: siDatabricks },
  bigquery: { label: 'BigQuery', hex: '#669DF6', svgIcon: 'google-bigquery', icon: siGooglebigquery },
  clickhouse: { label: 'ClickHouse', hex: '#FFCC01', svgIcon: 'clickhouse', icon: siClickhouse },
  dynamodb: { label: 'DynamoDB', hex: '#4053D6', svgIcon: 'dynamodb', letters: 'DB' },
  elasticsearch: { label: 'Elasticsearch', hex: '#005571', svgIcon: 'elasticsearch', icon: siElasticsearch },

  // Absent from simple-icons — removed there at the trademark holder's
  // request — so these come from thesvg instead. `letters` stays as the
  // last-resort fallback if a slug ever stops resolving.
  oracle: { label: 'Oracle', hex: '#C74634', svgIcon: 'oracle', letters: 'O' },
  sqlserver: { label: 'SQL Server', hex: '#CC2927', svgIcon: 'microsoft-sql-server', letters: 'SQL' },
  redshift: { label: 'Redshift', hex: '#8C4FFF', svgIcon: 'aws-amazon-redshift', letters: 'RS' },
  synapse: { label: 'Synapse', hex: '#0078D4', svgIcon: 'azure-azure-synapse-analytics', letters: 'SY' },

  // ---- object stores and files ----
  files: {
    label: 'Local files & folders',
    hex: '#7D7D7D',
    strokeIcon: 'M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z',
  },
  s3: { label: 'Amazon S3', hex: '#569A31', svgIcon: 'aws-amazon-simple-storage-service', letters: 'S3' },
  gcs: { label: 'Cloud Storage', hex: '#4285F4', svgIcon: 'google-cloud-storage', icon: siGooglecloud },
  adls: { label: 'ADLS', hex: '#0078D4', svgIcon: 'azure-data-lake-storage-gen1', letters: 'AD' },
  // `azure-blob-block`, NOT `azure-blob` — see the note in connectorIcons.tsx.
  // The latter is a monochrome document outline, not the Azure mark.
  azureblob: { label: 'Azure Blob', hex: '#0078D4', svgIcon: 'azure-blob-block', letters: 'AZ' },
  // REGISTERED CONNECTORS THAT HAD NO MARK. `dropbox`, `sftp` and
  // `tabular_files` are all live kinds in `app/connect/__init__.py` and all
  // three rendered as letter tiles. `tabular_files` gets a stroke glyph rather
  // than Excel's: it reads a delimited OR an Excel file, and stamping
  // Microsoft's mark on a CSV would name the wrong product.
  dropbox: { label: 'Dropbox', hex: '#0061FE', svgIcon: 'dropbox', letters: 'DB' },
  box: { label: 'Box', hex: '#0061D5', svgIcon: 'box', letters: 'BX' },

  // ---- the rest of what `app/connect/__init__.py` registers ----
  //
  // AUDITED AGAINST THE REGISTRY, not added one at a time as somebody noticed.
  // Eight registered connector kinds had no entry here at all and drew a grey
  // "?" tile: box, slack, github, gitlab, neo4j, rest, webhook and fhir. A
  // picker that shows a real logo for two thirds of its rows looks broken on
  // the other third.
  slack: { label: 'Slack', hex: '#4A154B', svgIcon: 'slack', letters: 'SL' },
  github: { label: 'GitHub', hex: '#181717', svgIcon: 'github', letters: 'GH' },
  gitlab: { label: 'GitLab', hex: '#FC6D26', svgIcon: 'gitlab', letters: 'GL' },
  neo4j: { label: 'Neo4j', hex: '#018BFF', svgIcon: 'neo4j', letters: 'N4' },

  // PROTOCOLS, NOT PRODUCTS. REST, a webhook and FHIR are specifications —
  // there is no vendor whose mark belongs on them, and borrowing one would
  // name a company that has nothing to do with the connection. Stroke glyphs,
  // the same treatment `files` gets.
  rest: {
    label: 'REST API',
    hex: '#697079',
    strokeIcon: 'M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71',
  },
  webhook: {
    label: 'Webhook',
    hex: '#697079',
    strokeIcon: 'M18 16.98h-5.99c-1.1 0-1.95.94-2.48 1.9A4 4 0 0 1 2 17c.01-.7.2-1.4.57-2M6 17l3.13-5.78c.53-.97.1-2.18-.5-3.1a4 4 0 1 1 6.89-4.06M12 6l3.13 5.73C15.66 12.7 16.9 13 18 13a4 4 0 0 1 0 8',
  },
  fhir: {
    label: 'FHIR',
    hex: '#E63946',
    strokeIcon: 'M22 12h-4l-3 9L9 3l-3 9H2',
  },
  // No `svgIcon`: the catalogue names `openssh`, but that slug is not among
  // the marks `connectorIcons.tsx` imports, so declaring it here would be a
  // reference that silently resolves to nothing. Letters are the honest
  // fallback until the icon is actually imported.
  sftp: { label: 'SFTP', hex: '#697079', letters: 'SF' },
  tabular_files: {
    label: 'CSV / Excel upload',
    hex: '#217346',
    strokeIcon: 'M3 3h18v18H3zM3 9h18M3 15h18M9 3v18M15 3v18',
  },

  // ---- streaming and pipelines ----
  kafka: { label: 'Apache Kafka', hex: '#231F20', icon: siApachekafka },
  airflow: { label: 'Airflow', hex: '#017CEE', icon: siApacheairflow },
  spark: { label: 'Spark', hex: '#E25A1C', icon: siApachespark },
  dbt: { label: 'dbt', hex: '#FF694B', letters: 'dbt' },

  // ---- BI ----
  tableau: { label: 'Tableau', hex: '#E97627', letters: 'TB' },
  looker: { label: 'Looker', hex: '#4285F4', icon: siLooker },
  powerbi: { label: 'Power BI', hex: '#F2C811', letters: 'BI' },

  // ---- business systems ----
  sap: { label: 'SAP', hex: '#0FAAFF', svgIcon: 'sap', icon: siSap },
  salesforce: { label: 'Salesforce', hex: '#00A1E0', svgIcon: 'salesforce', letters: 'SF' },
  workday: { label: 'Workday', hex: '#F38B00', svgIcon: 'workday', letters: 'W' },
  servicenow: { label: 'ServiceNow', hex: '#62D84E', letters: 'SN' },

  // ---- model providers ----
  openai: { label: 'OpenAI', hex: '#412991', letters: 'AI' },
  azure_openai: { label: 'Azure OpenAI', hex: '#0078D4', letters: 'AZ' },
  azure: { label: 'Azure', hex: '#0078D4', letters: 'AZ' },
  anthropic: { label: 'Anthropic', hex: '#191919', icon: siAnthropic },
  google: { label: 'Google', hex: '#4285F4', icon: siGooglecloud },
  vertex: { label: 'Vertex AI', hex: '#4285F4', icon: siGooglecloud },
  gemini: { label: 'Gemini', hex: '#8E75B2', icon: siGooglegemini },
  mistral: { label: 'Mistral AI', hex: '#FA520F', icon: siMistralai },
  ollama: { label: 'Ollama', hex: '#000000', icon: siOllama },
  huggingface: { label: 'Hugging Face', hex: '#FFD21E', icon: siHuggingface },
  cohere: { label: 'Cohere', hex: '#39594D', letters: 'CO' },
  bedrock: { label: 'Bedrock', hex: '#01A88D', letters: 'BR' },
  groq: { label: 'Groq', hex: '#F55036', letters: 'GQ' },
  // Lettered rather than aliased to OpenAI. OpenRouter speaks the
  // OpenAI wire but is a different service, and stamping OpenAI's mark
  // on it would tell an operator their traffic goes somewhere it does
  // not. The hex is OpenRouter's own.
  openrouter: { label: 'OpenRouter', hex: '#6467F2', letters: 'OR' },
}

/** Spellings the platform stores that are the same product. */
const ALIASES: Record<string, string> = {
  psql: 'postgres',
  pg: 'postgres',
  mongo: 'mongodb',
  objectstore: 's3',
  aws_s3: 's3',
  // `resolveBrand` strips whitespace but NOT underscores, and the kind stored
  // on a connection is `azure_blob` while the brand is keyed `azureblob` — so
  // every Azure Blob source in the product has been rendering as a grey "A"
  // tile beside a row of real vendor logos. Aliased rather than normalised,
  // which is what the note above this map asks for.
  azure_blob: 'azureblob',
  azureblobstorage: 'azureblob',
  adls_gen2: 'adls',
  'azure-openai': 'azure_openai',
  azureopenai: 'azure_openai',
  openai_compatible: 'openai',
  custom: 'openai',
  groq: 'openai',
  vertex: 'google',
  gcp: 'google',
  googlecloud: 'google',
  mssql: 'sqlserver',
  'sql-server': 'sqlserver',
}

export function resolveBrand(kind?: string | null): Brand | null {
  if (!kind) return null
  const k = String(kind).toLowerCase().replace(/\s+/g, '')
  return BRANDS[k] ?? BRANDS[ALIASES[k] ?? ''] ?? null
}

/** `#4169E1` + 0.10 → `#4169E11a`. Keeps alpha maths out of the markup. */
export function tint(hex: string, alpha: number): string {
  const a = Math.round(Math.max(0, Math.min(1, alpha)) * 255)
  return `${hex}${a.toString(16).padStart(2, '0')}`
}

export function BrandMark({
  kind,
  size = 20,
  variant = 'tile',
  className,
  label,
}: {
  kind?: string | null
  size?: number
  /** `tile` for lists and cards; `bare` for inline and on-canvas use. */
  variant?: 'tile' | 'bare'
  className?: string
  /** Overrides the accessible name. Pass `''` where a text label sits beside it. */
  label?: string
}) {
  const brand = resolveBrand(kind)
  // `label` is intentionally `''` wherever a text name sits beside the mark
  // (a "no accessible name" sentinel, checked separately below) — `??`
  // does not fall through on `''`, so a plain `label ?? brand?.label` left
  // `name` empty for every one of those tiles. `||` treats that sentinel the
  // same way `??` treats `undefined`: the tile still shows nothing, but the
  // `letters` and `title` fallbacks below get the real name to draw from
  // instead of landing on the bare `?` glyph.
  const name = label || brand?.label || String(kind ?? 'source')
  const hex = brand?.hex ?? '#7D7D7D'
  const glyph = Math.round(size * (variant === 'tile' ? 0.56 : 1))
  const SvgIcon = brand?.svgIcon ? CONNECTOR_SVG_ICONS[brand.svgIcon] : undefined

  const inner = SvgIcon ? (
    // `light` — not `default` — because several thesvg marks (MySQL among
    // them) ship their `default` variant in white, meant to sit on that
    // brand's own solid dark backdrop. On this component's own light tile
    // background that rendered as a blank box. Icons with no `light` variant
    // fall back to `default` on their own (`_variants[variant] || _variants.default`
    // inside the generated component), so this is safe everywhere. Spread as
    // `any`: each icon's own `variant` union differs (only some include
    // `'light'`), which is exactly why `CONNECTOR_SVG_ICONS`'s shared type
    // omits the prop rather than widening it — see that file's comment.
    <SvgIcon {...({ variant: 'light' } as any)} width={glyph} height={glyph} aria-hidden focusable="false" />
  ) : brand?.icon ? (
    <svg
      width={glyph}
      height={glyph}
      viewBox="0 0 24 24"
      fill={hex}
      aria-hidden
      focusable="false"
    >
      <path d={brand.icon.path} />
    </svg>
  ) : brand?.strokeIcon ? (
    <svg
      width={glyph}
      height={glyph}
      viewBox="0 0 24 24"
      fill="none"
      stroke={hex}
      strokeWidth={1.7}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden
      focusable="false"
    >
      <path d={brand.strokeIcon} />
    </svg>
  ) : (
    <span
      aria-hidden
      style={{
        color: hex,
        // Two characters at 0.34 of the tile, one at 0.44 — a single letter set
        // at the two-character size looks lost in the middle of the tile.
        fontSize: Math.round(size * ((brand?.letters ?? '?').length > 1 ? 0.34 : 0.44)),
        fontWeight: 700,
        letterSpacing: '-0.02em',
        lineHeight: 1,
      }}
    >
      {brand?.letters ?? (name[0] ?? '?').toUpperCase()}
    </span>
  )

  if (variant === 'bare') {
    return (
      <span
        className={cx('inline-grid place-items-center', className)}
        style={{ width: size, height: size }}
        role={label === '' ? undefined : 'img'}
        aria-label={label === '' ? undefined : name}
        aria-hidden={label === '' ? true : undefined}
        title={name}
      >
        {inner}
      </span>
    )
  }

  return (
    <span
      className={cx('inline-grid shrink-0 place-items-center rounded-[7px] border', className)}
      style={{
        width: size,
        height: size,
        // A tint of the brand's own colour rather than a flat grey: at 20px in
        // a list of eighty connectors, colour is what the eye sorts by long
        // before it reads the glyph.
        background: tint(hex, 0.09),
        borderColor: tint(hex, 0.2),
      }}
      role={label === '' ? undefined : 'img'}
      aria-label={label === '' ? undefined : name}
      aria-hidden={label === '' ? true : undefined}
      title={name}
    >
      {inner}
    </span>
  )
}

/** Every brand the product can draw — for a marketplace grid or a picker. */
export function knownBrands(): Array<{ key: string; brand: Brand }> {
  return Object.entries(BRANDS)
    .filter(([k]) => !ALIASES[k])
    .map(([key, brand]) => ({ key, brand }))
    .sort((a, b) => a.brand.label.localeCompare(b.brand.label))
}

// ---------------------------------------------------------------------------
//  Our own objects
// ---------------------------------------------------------------------------
/**
 * A Lake is not a brand, and neither is a Product, an Ontology or an Atlas.
 *
 * They get a consistent glyph in the PwC ramp rather than a logo, because
 * inventing a logo for a noun is how a product ends up with forty of them and
 * no way to tell which is which. One shape per concept, one colour per family,
 * and the same pair everywhere the noun appears.
 *
 * Colours are drawn from the PwC accent set (`#D04A02` tangerine, `#EB8C00`
 * orange, `#FFB600` yellow, `#7D7D7D` grey) plus the two ink steps — never
 * arbitrary hues, and never `#FF5100`, which is reserved for large geometry.
 */
export const OBJECT_MARKS: Record<
  string,
  { label: string; hex: string; glyph: 'layers' | 'box' | 'graph' | 'book' | 'rule' | 'ruler' | 'doc' | 'agent' | 'brain' }
> = {
  lake: { label: 'Context Lake', hex: '#D04A02', glyph: 'layers' },
  product: { label: 'Context Product', hex: '#B03E02', glyph: 'box' },
  ontology: { label: 'Ontology', hex: '#EB8C00', glyph: 'graph' },
  atlas: { label: 'Atlas', hex: '#7D7D7D', glyph: 'book' },
  agent: { label: 'Agent', hex: '#4d5560', glyph: 'agent' },
  model: { label: 'Model', hex: '#383f48', glyph: 'brain' },

  // Concept types, sharing the family colours above so a Metric reads as
  // ontology-family wherever it appears.
  Entity: { label: 'Entity', hex: '#EB8C00', glyph: 'graph' },
  Metric: { label: 'Metric', hex: '#EB8C00', glyph: 'ruler' },
  'Business Rule': { label: 'Business Rule', hex: '#B03E02', glyph: 'rule' },
  'Decision Rule': { label: 'Decision Rule', hex: '#B03E02', glyph: 'rule' },
  'Glossary Term': { label: 'Glossary Term', hex: '#7D7D7D', glyph: 'book' },
  Document: { label: 'Document', hex: '#7D7D7D', glyph: 'doc' },
  'Source Table': { label: 'Source Table', hex: '#4d5560', glyph: 'box' },
  Skill: { label: 'Skill', hex: '#D04A02', glyph: 'brain' },
}

const GLYPH_PATHS: Record<string, string> = {
  layers: 'M12 2 2 7l10 5 10-5-10-5ZM2 12l10 5 10-5M2 17l10 5 10-5',
  box: 'M21 8v8l-9 5-9-5V8l9-5 9 5ZM3 8l9 5 9-5M12 13v8',
  graph: 'M12 5a2 2 0 1 0 0-4 2 2 0 0 0 0 4ZM5 22a2 2 0 1 0 0-4 2 2 0 0 0 0 4ZM19 22a2 2 0 1 0 0-4 2 2 0 0 0 0 4ZM12 5v6M12 11 5 18M12 11l7 7',
  book: 'M4 4v15a2 2 0 0 0 2 2h14V6H6a2 2 0 0 1-2-2ZM4 4a2 2 0 0 1 2-2h14v4',
  rule: 'M12 2 3 6v6c0 5 3.8 9.4 9 10 5.2-.6 9-5 9-10V6l-9-4ZM9 12l2 2 4-4',
  ruler: 'M3 17h18M6 17V9M11 17V5M16 17v-6M21 17v-3',
  doc: 'M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8l-6-6ZM14 2v6h6M8 13h8M8 17h5',
  agent: 'M12 3a4 4 0 0 1 4 4v1h1a3 3 0 0 1 3 3v4a5 5 0 0 1-5 5H9a5 5 0 0 1-5-5v-4a3 3 0 0 1 3-3h1V7a4 4 0 0 1 4-4ZM9 13h.01M15 13h.01',
  brain: 'M9 3a3 3 0 0 0-3 3 3 3 0 0 0-2 5 3 3 0 0 0 1 5 3 3 0 0 0 4 3h1V3H9ZM15 3a3 3 0 0 1 3 3 3 3 0 0 1 2 5 3 3 0 0 1-1 5 3 3 0 0 1-4 3h-1V3h1Z',
}

export function ObjectMark({
  kind,
  size = 20,
  variant = 'tile',
  className,
  label,
}: {
  kind: string
  size?: number
  variant?: 'tile' | 'bare'
  className?: string
  label?: string
}) {
  const mark = OBJECT_MARKS[kind] ?? OBJECT_MARKS[kind?.toLowerCase?.() ?? ''] ?? {
    label: kind,
    hex: '#7D7D7D',
    glyph: 'box' as const,
  }
  const name = label ?? mark.label
  const glyph = Math.round(size * (variant === 'tile' ? 0.56 : 1))

  const svg = (
    <svg
      width={glyph}
      height={glyph}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.7}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden
      focusable="false"
    >
      <path d={GLYPH_PATHS[mark.glyph] ?? GLYPH_PATHS.box} />
    </svg>
  )

  if (variant === 'bare') {
    return (
      <span
        className={cx('inline-grid place-items-center', className)}
        style={{ width: size, height: size }}
        title={name}
        aria-hidden={label === '' ? true : undefined}
        role={label === '' ? undefined : 'img'}
        aria-label={label === '' ? undefined : name}
      >
        {svg}
      </span>
    )
  }

  /**
   * The tile variant is a PARALLELOGRAM, not a rounded square.
   *
   * PwC's mark is two skewed bars and the brand uses that skew as its hero
   * device — both `hero-loop.jpg` and `pwc-com-banner-3.jpg`, PwC's own assets
   * already in this repo, carry a large orange parallelogram laid across the
   * photograph. Using it at object-mark size is the cheapest way to make a
   * dense list read as PwC rather than as generic SaaS.
   *
   * The skew lives on a pseudo-element (`.hx-pgram::before`) rather than on
   * this span, because skewing the box would skew the glyph inside it too.
   * The glyph is a child, and children of `.hx-pgram` are explicitly upright.
   */
  return (
    <span
      className={cx('hx-pgram', className)}
      style={{ width: size, height: size }}
      title={name}
      aria-hidden={label === '' ? true : undefined}
      role={label === '' ? undefined : 'img'}
      aria-label={label === '' ? undefined : name}
    >
      {svg}
    </span>
  )
}

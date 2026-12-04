// The full 67-source connector catalogue, transcribed from the master plan at
// `ContextGraph/Claude/CONN_67_SOURCE_MASTER_PLAN.md` — one row per connector,
// grouped exactly as that document groups them. `kind` is set only on entries
// Core-Platform has actually registered (see app/connect/__init__.py); an
// entry with no `kind` renders as a disabled "Planned" tile in the wizard
// rather than being wired to a connection.
//
// FHIR is a live, registered Core-Platform connector that is NOT one of the
// 67 sources in the master plan — kept here (dropping a working connector
// would be a regression) under its own category rather than folded silently
// into the master list.
export type CatalogueConnector = {
  name: string
  color: string
  kind?: string
  /** thesvg.org slug — see `lib/connectorIcons.tsx`. Omitted where no real
   *  mark exists in the library; the picker falls back to a colored initial
   *  rather than guessing at a slug that would 404. */
  icon?: string
  /**
   * One line saying what the SYSTEM is — not what the connector does.
   *
   * Every tile in this grid reads schemas and rows in place, so repeating that
   * on sixty-seven cards distinguishes none of them. What a reader scanning
   * the grid does not know is which of these is a warehouse and which is a
   * helpdesk, and that is what this answers.
   */
  blurb?: string
}
export type CatalogueCategory = { title: string; blurb: string; connectors: CatalogueConnector[] }

export const CONNECTOR_CATALOGUE: CatalogueCategory[] = [
  {
    title: 'Databases',
    blurb: 'Transactional systems of record — the tables the business runs on.',
    connectors: [
      { name: 'PostgreSQL', color: '#336791', kind: 'postgres', icon: 'postgresql', blurb: "Open-source relational database, and this platform's own engine." },
      { name: 'MySQL/MariaDB', color: '#4479A1', kind: 'mysql', icon: 'mysql', blurb: 'The most widely deployed open-source relational database.' },
      { name: 'SQL Server', color: '#CC2927', kind: 'sqlserver', icon: 'microsoft-sql-server', blurb: "Microsoft's relational engine, common behind .NET and Dynamics." },
      { name: 'Oracle', color: '#F80000', kind: 'oracle', icon: 'oracle', blurb: 'Enterprise relational database, typical of long-lived finance and ERP estates.' },
      // Aurora and Cloud SQL are wire-compatible with either Postgres or
      // MySQL; this tile is the Postgres-flavoured path (this product's
      // primary engine). The MySQL-flavoured path is the same `aws_iam` /
      // `gcp_iam` auth method, reached from the "MySQL/MariaDB" tile instead
      // — one auth method per cloud, not one per (cloud, engine) pair.
      { name: 'Aurora', color: '#527FFF', kind: 'postgres', icon: 'aws-amazon-aurora', blurb: 'AWS-managed Postgres and MySQL, wire-compatible with both.' },
      { name: 'Azure SQL', color: '#0078D4', kind: 'sqlserver', icon: 'azure-sql-server', blurb: "Microsoft's managed SQL Server, without the server." },
      { name: 'Cloud SQL', color: '#4285F4', kind: 'postgres', icon: 'gcp-cloud-sql', blurb: "Google's managed Postgres, MySQL and SQL Server." },
      { name: 'SAP HANA', color: '#0FAAFF', icon: 'sap', blurb: "SAP's in-memory database, underneath S/4HANA and BW." },
      { name: 'IBM Db2', color: '#0530AD', icon: 'ibm', blurb: "IBM's relational engine, still core to mainframe and iSeries estates." },
      { name: 'Teradata', color: '#F37440', icon: 'teradata', blurb: 'Long-established analytics warehouse for very large enterprises.' },
    ],
  },
  {
    title: 'Warehouses',
    blurb: 'Query-engine and warehouse-native change feeds.',
    connectors: [
      { name: 'Snowflake', color: '#29B5E8', kind: 'snowflake', icon: 'snowflake', blurb: 'Cloud data warehouse with storage and compute billed apart.' },
      { name: 'Google BigQuery', color: '#669DF6', kind: 'bigquery', icon: 'google-bigquery', blurb: "Google's serverless warehouse, queried without provisioning." },
      { name: 'Databricks', color: '#FF3621', kind: 'databricks', icon: 'databricks', blurb: 'Lakehouse over object storage, with Delta tables and change feeds.' },
      { name: 'Amazon Redshift', color: '#8C4FFF', icon: 'aws-amazon-redshift', blurb: "AWS's columnar warehouse, usually the hub of a Redshift-centred estate." },
      { name: 'Azure Synapse', color: '#0078D4', icon: 'azure-azure-synapse-analytics', blurb: "Microsoft's warehouse and analytics workspace in one service." },
      { name: 'ClickHouse', color: '#FFCC01', icon: 'clickhouse', blurb: 'Columnar store built for fast aggregation over very wide tables.' },
      { name: 'Trino', color: '#DD00A1', icon: 'trino', blurb: 'Query engine that federates other stores rather than holding data itself.' },
    ],
  },
  {
    title: 'NoSQL & Search',
    blurb: 'Document, key-value and search engines.',
    connectors: [
      { name: 'MongoDB', color: '#47A248', kind: 'mongodb', icon: 'mongodb', blurb: 'Document database, where the schema lives in the documents.' },
      { name: 'Elasticsearch/OpenSearch', color: '#005EB8', icon: 'elasticsearch', blurb: 'Search and log analytics over indexed documents.' },
      { name: 'DynamoDB', color: '#4053D6', icon: 'dynamodb', blurb: "AWS's key-value store, sized for very high request volume." },
      { name: 'Cassandra', color: '#1287B1', icon: 'cassandra', blurb: 'Wide-column store built to survive the loss of whole datacentres.' },
    ],
  },
  {
    title: 'Files & Storage',
    blurb: 'Documents, spreadsheets and PDFs from a folder or the cloud.',
    connectors: [
      { name: 'Amazon S3', color: '#569A31', kind: 's3', icon: 'aws-amazon-simple-storage-service', blurb: 'AWS object storage — the default home for documents and exports.' },
      // `azure-blob-block`, not `azure-blob`: the latter is a monochrome
      // document outline in thesvg, so the wizard tile rendered a near-blank
      // glyph where every neighbour showed a vendor mark.
      { name: 'Azure Blob/ADLS', color: '#0089D6', kind: 'azure_blob', icon: 'azure-blob-block', blurb: "Microsoft's object and data-lake storage." },
      { name: 'Google Cloud Storage', color: '#4285F4', kind: 'gcs', icon: 'google-cloud-storage', blurb: "Google's object storage for files, exports and archives." },
      { name: 'SFTP', color: '#697079', kind: 'sftp', icon: 'openssh', blurb: 'A file drop over SSH, still how most partners exchange data.' },
      { name: 'SMB Share', color: '#697079', blurb: 'A Windows network share, typical of on-premises document stores.' },
      { name: 'Box', color: '#0061D5', kind: 'box', icon: 'box', blurb: 'Cloud content management, common for regulated document libraries.' },
    ],
  },
  {
    title: 'Microsoft 365',
    blurb: 'Files, mail and collaboration across the Microsoft tenant.',
    connectors: [
      { name: 'SharePoint', color: '#0078D4', icon: 'microsoft-sharepoint', blurb: 'Where most organisations keep policies, SOPs and team documents.' },
      { name: 'OneDrive', color: '#0078D4', icon: 'microsoft-onedrive', blurb: 'Personal and shared Microsoft 365 file storage.' },
      { name: 'Outlook', color: '#0078D4', icon: 'microsoft-outlook', blurb: 'Corporate mail and calendars on Exchange.' },
      { name: 'Teams', color: '#6264A7', icon: 'microsoft-teams', blurb: 'Channel conversations, meetings and the files attached to them.' },
      { name: 'Dataverse', color: '#742774', blurb: 'The data layer behind Power Platform and Dynamics 365.' },
      { name: 'Azure DevOps', color: '#0078D4', icon: 'azure-azure-devops', blurb: 'Work items, repositories and pipelines for delivery teams.' },
    ],
  },
  {
    title: 'Google Workspace',
    blurb: 'Drive, mail, sheets and calendars.',
    connectors: [
      { name: 'Google Drive', color: '#4285F4', icon: 'google-drive', blurb: 'Shared documents, spreadsheets and slides.' },
      { name: 'Gmail', color: '#EA4335', icon: 'gmail', blurb: 'Corporate mail on Google Workspace.' },
      { name: 'Sheets', color: '#0F9D58', icon: 'google-sheets', blurb: 'Spreadsheets, still where a surprising amount of policy is written.' },
      { name: 'Calendar', color: '#4285F4', icon: 'google-calendar', blurb: 'Meetings and shared availability.' },
    ],
  },
  {
    title: 'CRM',
    blurb: 'Systems of record for customers and pipeline.',
    connectors: [
      { name: 'Salesforce', color: '#00A1E0', icon: 'salesforce', blurb: 'The customer record — accounts, opportunities and cases.' },
      { name: 'Dynamics 365', color: '#0078D4', icon: 'microsoft-dynamics-365', blurb: "Microsoft's CRM for sales, service and field operations." },
      { name: 'HubSpot', color: '#FF7A59', icon: 'hubspot', blurb: 'Marketing, sales and service records for mid-market teams.' },
      { name: 'Zoho', color: '#E42527', icon: 'zoho', blurb: 'Customer and pipeline records on the Zoho suite.' },
      { name: 'Pipedrive', color: '#017737', icon: 'pipedrive', blurb: 'Sales pipeline and deal history.' },
      { name: 'Gong', color: '#7B34D6', icon: 'gong', blurb: 'Recorded sales conversations and their transcripts.' },
    ],
  },
  {
    title: 'ERP & Finance',
    blurb: 'Enterprise resource planning and financial systems.',
    connectors: [
      { name: 'SAP S/4HANA', color: '#0FAAFF', icon: 'sap', blurb: 'The finance and supply-chain system of record for large enterprises.' },
      { name: 'SAP ECC', color: '#0FAAFF', icon: 'sap', blurb: "SAP's classic ERP, still running finance and logistics in many groups." },
      { name: 'NetSuite', color: '#000000', blurb: "Oracle's cloud ERP and financials, common in mid-market groups." },
      { name: 'Oracle Fusion/EBS', color: '#F80000', icon: 'oracle', blurb: "Oracle's ERP suites for finance, procurement and HR." },
      { name: 'D365 F&O', color: '#0078D4', icon: 'microsoft-dynamics-365-finance-and-operations', blurb: "Microsoft's finance and operations ERP." },
      { name: 'QuickBooks/Xero', color: '#2CA01C', icon: 'quickbooks', blurb: 'Small-business accounting ledgers.' },
    ],
  },
  {
    title: 'HR',
    blurb: 'Workforce, payroll and recruiting systems.',
    connectors: [
      { name: 'Workday', color: '#F58220', icon: 'workday', blurb: 'The employee record — jobs, compensation and org structure.' },
      { name: 'SuccessFactors', color: '#0FAAFF', icon: 'sap', blurb: "SAP's HR suite for performance and talent." },
      { name: 'BambooHR', color: '#98CB4A', blurb: 'HR records and time off for smaller organisations.' },
      { name: 'ADP', color: '#D0271D', icon: 'adp', blurb: 'Payroll and statutory filings.' },
      { name: 'Greenhouse', color: '#24A47F', icon: 'greenhouse', blurb: 'Applicant tracking through the hiring process.' },
      { name: 'Lever', color: '#5A38F6', blurb: 'Applicant tracking through the hiring process.' },
    ],
  },
  {
    title: 'ITSM & Dev',
    blurb: 'Tickets, tickets, code and process.',
    connectors: [
      { name: 'Zendesk', color: '#03363D', icon: 'zendesk', blurb: 'Customer support tickets and their conversations.' },
      { name: 'ServiceNow', color: '#62D84E', blurb: 'IT service management — incidents, changes and the CMDB.' },
      { name: 'Jira', color: '#0052CC', icon: 'jira', blurb: 'Issues, sprints and delivery history.' },
      { name: 'Confluence', color: '#172B4D', icon: 'confluence', blurb: 'Team documentation and internal knowledge pages.' },
      { name: 'GitHub', color: '#181717', kind: 'github', icon: 'github', blurb: 'Source repositories, pull requests and their discussion.' },
      { name: 'GitLab', color: '#FC6D26', kind: 'gitlab', icon: 'gitlab', blurb: 'Source, review and CI/CD in one platform.' },
    ],
  },
  {
    title: 'Collaboration',
    blurb: 'Team messaging and shared workspaces.',
    connectors: [
      { name: 'Slack', color: '#4A154B', kind: 'slack', icon: 'slack', blurb: 'Channel conversations and the decisions taken in them.' },
      { name: 'Notion', color: '#000000', icon: 'notion', blurb: 'Wikis, notes and lightweight databases.' },
      { name: 'Dropbox', color: '#0061FF', kind: 'dropbox', icon: 'dropbox', blurb: 'Cloud file storage and sharing.' },
    ],
  },
  {
    title: 'Generic',
    blurb: 'Structured payloads, feeds and uploads with no dedicated connector.',
    connectors: [
      { name: 'Generic REST (OpenAPI)', color: '#2f6dff', kind: 'rest', icon: 'openapi', blurb: 'Any HTTP endpoint described by an OpenAPI document.' },
      { name: 'Webhook Receiver', color: '#2f6dff', kind: 'webhook', blurb: 'Events pushed to this platform as they happen.' },
      { name: 'GraphQL', color: '#E10098', icon: 'graphql', blurb: 'A single typed endpoint queried for exactly the fields needed.' },
      { name: 'CSV/Excel Upload', color: '#217346', kind: 'tabular_files', icon: 'microsoft-excel', blurb: 'One delimited or Excel file, parsed into rows.' },
      // `files`, NOT `tabular_files`. Two connectors, and the difference is
      // what they read: `tabular_files` parses ONE delimited or Excel file
      // into rows; `files` walks a DIRECTORY of documents and detects
      // deletions between sweeps, which the tabular reader cannot.
      // The CSV/Excel tile was repointed at `tabular_files` in 5fa1ade5,
      // which left `files` registered in the backend with no way to reach it.
      { name: 'Local Files & Folders', color: '#5A6872', kind: 'files', blurb: 'A directory of documents, swept for changes and deletions.' },
    ],
  },
  {
    // A category of its own, and not folded into 'Databases', because the
    // arrow points the other way. Every other tile in this file is a system
    // Helix READS — its schema is discovered, its rows are extracted, and it
    // can be chosen as a source for a compile. This one is WRITTEN: the
    // compiled context graph is projected into it, and it is never read back
    // as evidence. Listing it beside PostgreSQL would invite somebody to pick
    // it as a source and wonder why discovery returns nothing.
    title: 'Graph targets',
    blurb: 'Written to, not read from — where a compiled context graph is projected.',
    connectors: [{ name: 'Neo4j', color: '#018BFF', kind: 'neo4j', blurb: 'A property graph this platform writes a compiled context graph into.' }],
  },
  {
    title: 'Other',
    blurb: 'Registered on this deployment, outside the 67-source master plan.',
    connectors: [{ name: 'FHIR', color: '#E63946', kind: 'fhir', blurb: 'The healthcare interoperability standard for patient and clinical records.' }],
  },
]

// ---------------------------------------------------------------------------
//  kind -> category, from the catalogue above and nowhere else
// ---------------------------------------------------------------------------

/**
 * Which catalogue category a stored `connector_kind` belongs to.
 *
 * **THE CATALOGUE IS THE ONLY TAXONOMY.** `TabFabric` used to carry its own —
 * five regexes over the kind string — and the two disagreed the moment a
 * connector was added to one and not the other: `box` and `dropbox` matched
 * none of the patterns and filed themselves under "Other sources", while the
 * Context Connect picker two clicks away showed them under Files & Storage.
 * A reader comparing the two screens had no way to tell which was lying.
 *
 * Several kinds appear under more than one category — `postgres` is the engine
 * behind Aurora and Cloud SQL as well as PostgreSQL itself — so the FIRST
 * category listing a kind wins, which is the primary one by the catalogue's own
 * ordering.
 */
const CATEGORY_BY_KIND: Map<string, CatalogueCategory> = (() => {
  const m = new Map<string, CatalogueCategory>()
  for (const cat of CONNECTOR_CATALOGUE) {
    for (const c of cat.connectors) {
      if (c.kind && !m.has(c.kind)) m.set(c.kind, cat)
    }
  }
  return m
})()

/** The catalogue entry for a kind, when one is registered for it. */
export function catalogueEntryForKind(kind?: string | null): CatalogueConnector | undefined {
  if (!kind) return undefined
  for (const cat of CONNECTOR_CATALOGUE) {
    const hit = cat.connectors.find((c) => c.kind === kind)
    if (hit) return hit
  }
  return undefined
}

/**
 * The category a kind belongs to. Falls back to a synthetic "Other" rather
 * than to `undefined`, so a kind registered on the server but absent from this
 * catalogue is still SHOWN — being unlisted is not a reason to hide a source
 * somebody has connected.
 */
export function categoryForKind(kind?: string | null): CatalogueCategory {
  const hit = kind ? CATEGORY_BY_KIND.get(kind) : undefined
  return (
    hit ?? {
      title: 'Other',
      blurb: 'Registered on this deployment, outside the source catalogue.',
      connectors: [],
    }
  )
}

/** Catalogue order, for sorting the categories a screen actually has rows for. */
export function categoryOrder(title: string): number {
  const i = CONNECTOR_CATALOGUE.findIndex((c) => c.title === title)
  return i === -1 ? CONNECTOR_CATALOGUE.length : i
}

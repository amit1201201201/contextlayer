// Real vendor marks for the connector catalogue and BrandMark, sourced from
// @thesvg/react (glincker/thesvg, MIT-licensed code; brand marks remain the
// property of their trademark holders — the same terms every connector
// platform's picker operates under). Statically imported one-by-one so Vite
// tree-shakes to only the ~55 marks this deployment's catalogue actually
// uses, not the library's full 6,500+ icon set.
import type { ComponentType, SVGProps } from 'react'

import Postgresql from '@thesvg/react/postgresql'
import Mysql from '@thesvg/react/mysql'
import MicrosoftSqlServer from '@thesvg/react/microsoft-sql-server'
import Oracle from '@thesvg/react/oracle'
import AwsAmazonAurora from '@thesvg/react/aws-amazon-aurora'
import AzureSqlServer from '@thesvg/react/azure-sql-server'
import GcpCloudSql from '@thesvg/react/gcp-cloud-sql'
import Sap from '@thesvg/react/sap'
import Ibm from '@thesvg/react/ibm'
import Teradata from '@thesvg/react/teradata'
import Snowflake from '@thesvg/react/snowflake'
import GoogleBigquery from '@thesvg/react/google-bigquery'
import Databricks from '@thesvg/react/databricks'
import AwsAmazonRedshift from '@thesvg/react/aws-amazon-redshift'
import AzureAzureSynapseAnalytics from '@thesvg/react/azure-azure-synapse-analytics'
import Clickhouse from '@thesvg/react/clickhouse'
import Trino from '@thesvg/react/trino'
import Mongodb from '@thesvg/react/mongodb'
import Elasticsearch from '@thesvg/react/elasticsearch'
import Dynamodb from '@thesvg/react/dynamodb'
import Cassandra from '@thesvg/react/cassandra'
import AwsAmazonSimpleStorageService from '@thesvg/react/aws-amazon-simple-storage-service'
import AzureBlob from '@thesvg/react/azure-blob'
// The BRANDED Azure Blob mark. `azure-blob` in this library is a
// monochrome document outline whose only colours are #181818 and white —
// it renders as a near-invisible glyph beside real vendor logos.
// `azure-blob-block` is the Azure one, in Azure's own blues.
import AzureBlobBlock from '@thesvg/react/azure-blob-block'
// Neo4j is a registered connector kind (a graph TARGET) and had no mark.
import Neo4j from '@thesvg/react/neo4j'
import GoogleCloudStorage from '@thesvg/react/google-cloud-storage'
import Box from '@thesvg/react/box'
import MicrosoftSharepoint from '@thesvg/react/microsoft-sharepoint'
import MicrosoftOnedrive from '@thesvg/react/microsoft-onedrive'
import MicrosoftOutlook from '@thesvg/react/microsoft-outlook'
import MicrosoftTeams from '@thesvg/react/microsoft-teams'
import AzureAzureDevops from '@thesvg/react/azure-azure-devops'
import GoogleDrive from '@thesvg/react/google-drive'
import Gmail from '@thesvg/react/gmail'
import GoogleSheets from '@thesvg/react/google-sheets'
import GoogleCalendar from '@thesvg/react/google-calendar'
import Salesforce from '@thesvg/react/salesforce'
import MicrosoftDynamics365 from '@thesvg/react/microsoft-dynamics-365'
import Hubspot from '@thesvg/react/hubspot'
import Zoho from '@thesvg/react/zoho'
import Pipedrive from '@thesvg/react/pipedrive'
import Gong from '@thesvg/react/gong'
import MicrosoftDynamics365FinanceAndOperations from '@thesvg/react/microsoft-dynamics-365-finance-and-operations'
import Quickbooks from '@thesvg/react/quickbooks'
import Workday from '@thesvg/react/workday'
import Adp from '@thesvg/react/adp'
import Greenhouse from '@thesvg/react/greenhouse'
import Zendesk from '@thesvg/react/zendesk'
import Jira from '@thesvg/react/jira'
import Confluence from '@thesvg/react/confluence'
import Github from '@thesvg/react/github'
import Gitlab from '@thesvg/react/gitlab'
import Slack from '@thesvg/react/slack'
import Notion from '@thesvg/react/notion'
import Dropbox from '@thesvg/react/dropbox'
import Openapi from '@thesvg/react/openapi'
import Graphql from '@thesvg/react/graphql'
import MicrosoftExcel from '@thesvg/react/microsoft-excel'
import AzureDataLakeStorageGen1 from '@thesvg/react/azure-data-lake-storage-gen1'

// No `variant` prop here even though every underlying icon component has
// one — each icon's own union of allowed values differs (some carry
// 'wordmark', others don't), and this registry is never called with one.
// Widening to `string` made every entry below fail assignability, because a
// component that only accepts its own narrow union isn't assignable to a
// type promising to accept any string.
type IconComponent = ComponentType<SVGProps<SVGSVGElement>>

// Keyed by thesvg slug — connectorCatalog.ts entries and BrandMark.tsx
// BRANDS entries both point at these same slugs, so there is one place
// that knows what a mark actually looks like.
export const CONNECTOR_SVG_ICONS: Record<string, IconComponent> = {
  'postgresql': Postgresql,
  'mysql': Mysql,
  'microsoft-sql-server': MicrosoftSqlServer,
  'oracle': Oracle,
  'aws-amazon-aurora': AwsAmazonAurora,
  'azure-sql-server': AzureSqlServer,
  'gcp-cloud-sql': GcpCloudSql,
  'sap': Sap,
  'ibm': Ibm,
  'teradata': Teradata,
  'snowflake': Snowflake,
  'google-bigquery': GoogleBigquery,
  'databricks': Databricks,
  'aws-amazon-redshift': AwsAmazonRedshift,
  'azure-azure-synapse-analytics': AzureAzureSynapseAnalytics,
  'clickhouse': Clickhouse,
  'trino': Trino,
  'mongodb': Mongodb,
  'elasticsearch': Elasticsearch,
  'dynamodb': Dynamodb,
  'cassandra': Cassandra,
  'aws-amazon-simple-storage-service': AwsAmazonSimpleStorageService,
  'azure-blob': AzureBlob,
  'azure-blob-block': AzureBlobBlock,
  'neo4j': Neo4j,
  'google-cloud-storage': GoogleCloudStorage,
  'box': Box,
  'microsoft-sharepoint': MicrosoftSharepoint,
  'microsoft-onedrive': MicrosoftOnedrive,
  'microsoft-outlook': MicrosoftOutlook,
  'microsoft-teams': MicrosoftTeams,
  'azure-azure-devops': AzureAzureDevops,
  'google-drive': GoogleDrive,
  'gmail': Gmail,
  'google-sheets': GoogleSheets,
  'google-calendar': GoogleCalendar,
  'salesforce': Salesforce,
  'microsoft-dynamics-365': MicrosoftDynamics365,
  'hubspot': Hubspot,
  'zoho': Zoho,
  'pipedrive': Pipedrive,
  'gong': Gong,
  'microsoft-dynamics-365-finance-and-operations': MicrosoftDynamics365FinanceAndOperations,
  'quickbooks': Quickbooks,
  'workday': Workday,
  'adp': Adp,
  'greenhouse': Greenhouse,
  'zendesk': Zendesk,
  'jira': Jira,
  'confluence': Confluence,
  'github': Github,
  'gitlab': Gitlab,
  'slack': Slack,
  'notion': Notion,
  'dropbox': Dropbox,
  'openapi': Openapi,
  'graphql': Graphql,
  'microsoft-excel': MicrosoftExcel,
  'azure-data-lake-storage-gen1': AzureDataLakeStorageGen1,
}

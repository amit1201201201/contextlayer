import {
  BASE_URL_API,
  BASE_URL_API_V2,
  BASE_URL_PLATFORM,
} from "../../../constants/constants";

export const URLs = {
  TRANSACTIONS: `monitor/transactions`,
  API_KEY: `api_key`,
  FILES: `files`,
  FILE_MANAGEMENT: `files`,
  VERSION: `version`,
  MESSAGES: `monitor/messages`,
  BUILDS: `monitor/builds`,
  STORE: `store`,
  USERS: "users",
  // Absolute, because these three are served by the CONTROL PLANE and
  // not by AgentCore. getURL prefixes BASE_URL_API to a relative value,
  // which would send them to /api/login -- a route that no longer
  // exists here.
  LOGOUT: `${BASE_URL_PLATFORM}auth/logout`,
  LOGIN: `${BASE_URL_PLATFORM}auth/login`,
  REFRESH: `${BASE_URL_PLATFORM}auth/refresh`,
  BUILD: `build`,
  CUSTOM_COMPONENT: `custom_component`,
  AGENTS: `agents`,
  FOLDERS: `projects`,
  PROJECTS: `projects`,
  VARIABLES: `variables`,
  VALIDATE: `validate`,
  CONFIG: `config`,
  STARTER_PROJECTS: `starter-projects`,
  SIDEBAR_CATEGORIES: `sidebar_categories`,
  ALL: `all`,
  VOICE: `voice`,
  PUBLIC_FLOW: `agents/public_agent`,
  MCP: `mcp/project`,
  MCP_SERVERS: `mcp/servers`,
  KNOWLEDGE_BASES: `knowledge_bases`,
  MODELS: `models`,
  REGISTRY: `registry`,
  VECTOR_DB_CATALOGUE: `vector-db-catalogue`,
  GUARDRAILS_CATALOGUE: `guardrails-catalogue`,
  APPROVALS: `approvals`,
  CONTROL_PANEL: `control-panel`,
  PUBLISH: `publish`,
  ROLES: `roles`,
  HELP_SUPPORT: `help-support`,
  ORCHESTRATOR: `orchestrator`,
  PACKAGES: `packages`,
  CONNECTOR_CATALOGUE: `connector-catalogue`,
  TRIGGERS: `triggers`,
  TEAMS: `teams`,
  HITL: `v1/hitl`,
  TAGS: `tags`,
  COST_LIMITS: `cost-limits`,
  SEMANTIC_SEARCH: `semantic-search/search`,
  COPILOT: `copilot`,
  COMPOSER: `composer`,
  CODED_APPS: `apps`,
  // Reset moved with the rest of identity. It had to: the password now lives
  // in platform_credentials, so a reset served here would rewrite a column
  // nothing reads at login -- telling the user their password had changed
  // when it had not.
  REQUEST_PASSWORD_RESET: `${BASE_URL_PLATFORM}auth/password/reset-request`,
  RESET_PASSWORD: `${BASE_URL_PLATFORM}auth/password/reset`,
  VALIDATE_RESET_TOKEN: `${BASE_URL_PLATFORM}auth/password/validate-token`,
  // DIRECT_PASSWORD_RESET is gone. It was labelled in the source it came from
  // as a fallback "until SMTP is ready on the client" -- an endpoint that
  // changed any account's password given only an email address. It is not
  // being carried into the control plane.
  DIRECT_PASSWORD_RESET: `${BASE_URL_PLATFORM}auth/password/reset`,
} as const;

// IMPORTANT: FOLDERS endpoint now points to 'projects' for backward compatibility

export function getURL(
  key: keyof typeof URLs,
  params: any = {},
  v2: boolean = false,
) {
  let url = URLs[key];
  for (const paramKey of Object.keys(params)) {
    url += `/${params[paramKey]}`;
  }
  // An entry that already starts with "/" names its own service -- the
  // control plane's auth routes do -- and must not be prefixed with
  // AgentCore's base, which would produce /api//platform/v1/auth/login.
  if (url.startsWith("/")) return url;
  return `${v2 ? BASE_URL_API_V2 : BASE_URL_API}${url}`;
}

export type URLsType = typeof URLs;

/**
 * The wire protocol a registered MCP server speaks.
 *
 * `streamable_http` is what MCP standardised on in 2025 and what every current
 * server serves, Helix included: one endpoint answering POST/GET/DELETE with the
 * session carried in an `Mcp-Session-Id` header. `sse` is the 2024 two-endpoint
 * transport, retained because servers in the field still speak only that.
 *
 * They are not interchangeable and cannot be distinguished from the URL, which
 * is why this is a stored field rather than something inferred at connect time.
 * While this union held only `"sse" | "stdio"`, a Streamable HTTP server could
 * not be represented here at all — so the catalogue could not accept one.
 */
export type McpTransportMode = "streamable_http" | "sse" | "stdio";

export type MCPServerInfoType = {
  id?: string;
  name: string;
  description?: string;
  mode: string | null;
  toolsCount: number | null;
  error?: string;
};

export type MCPServerType = {
  name: string;
  command?: string;
  url?: string;
  args?: string[];
  env?: Record<string, string>;
  headers?: Record<string, string>;
};

// --- MCP Registry types (PostgreSQL-backed) ---

export interface McpRegistryType {
  id: string;
  server_name: string;
  description?: string | null;
  mode: McpTransportMode;
  /**
   * Which SUB-PRODUCT may consume this server: "agentfabric", "helix", or
   * both. One MCP catalogue serves both products, so a server is offered
   * to one only if it is named. Absent means every product -- rows that
   * predate the column were written when there was one product that could
   * reach them.
   */
  products?: string[] | null;
  deployment_env?: "DEV" | "UAT" | "PROD" | "dev" | "uat" | "prod";
  environments?: string[] | null;
  url?: string | null;
  command?: string | null;
  args?: string[] | null;
  has_env_vars: boolean;
  has_headers: boolean;
  is_active: boolean;
  status?: string;
  org_id?: string | null;
  dept_id?: string | null;
  visibility?: "private" | "public";
  public_scope?: "organization" | "department" | null;
  public_dept_ids?: string[];
  shared_user_ids?: string[];
  approval_status?: "pending" | "approved" | "rejected";
  requested_by?: string | null;
  request_to?: string | null;
  requested_at?: string | null;
  reviewed_at?: string | null;
  reviewed_by?: string | null;
  review_comments?: string | null;
  tools_count?: number | null;
  tools_checked_at?: string | null;
  tools_snapshot?: McpToolInfo[] | null;
  created_by?: string | null;
  created_by_email?: string | null;
  created_by_id?: string | null;
  created_at?: string;
  updated_at?: string;
}

export interface McpRegistryCreateRequest {
  server_name: string;
  description?: string | null;
  mode: McpTransportMode;
  /**
   * Which SUB-PRODUCT may consume this server: "agentfabric", "helix", or
   * both. One MCP catalogue serves both products, so a server is offered
   * to one only if it is named. Absent means every product -- rows that
   * predate the column were written when there was one product that could
   * reach them.
   */
  products?: string[] | null;
  deployment_env?: "DEV" | "UAT" | "PROD" | "dev" | "uat" | "prod";
  environments?: string[] | null;
  url?: string | null;
  command?: string | null;
  args?: string[] | null;
  env_vars?: Record<string, string> | null;
  headers?: Record<string, string> | null;
  is_active?: boolean;
  status?: string;
  org_id?: string | null;
  dept_id?: string | null;
  visibility?: "private" | "public";
  public_scope?: "organization" | "department" | null;
  public_dept_ids?: string[] | null;
  shared_user_emails?: string[] | null;
  created_by?: string | null;
  created_by_id?: string | null;
}

export interface McpRegistryUpdateRequest {
  server_name?: string;
  description?: string | null;
  mode?: McpTransportMode;
  products?: string[] | null;
  deployment_env?: "DEV" | "UAT" | "PROD" | "dev" | "uat" | "prod";
  environments?: string[] | null;
  url?: string | null;
  command?: string | null;
  args?: string[] | null;
  env_vars?: Record<string, string> | null;
  headers?: Record<string, string> | null;
  is_active?: boolean;
  status?: string;
  org_id?: string | null;
  dept_id?: string | null;
  visibility?: "private" | "public";
  public_scope?: "organization" | "department" | null;
  public_dept_ids?: string[] | null;
  shared_user_ids?: string[] | null;
}

export interface McpTestConnectionRequest {
  mode: McpTransportMode;
  /**
   * Which SUB-PRODUCT may consume this server: "agentfabric", "helix", or
   * both. One MCP catalogue serves both products, so a server is offered
   * to one only if it is named. Absent means every product -- rows that
   * predate the column were written when there was one product that could
   * reach them.
   */
  products?: string[] | null;
  url?: string | null;
  command?: string | null;
  args?: string[] | null;
  env_vars?: Record<string, string> | null;
  headers?: Record<string, string> | null;
}

export interface McpTestConnectionResponse {
  success: boolean;
  message: string;
  tools_count?: number;
  tools?: McpToolInfo[];
}

export interface McpToolInfo {
  name: string;
  description: string;
}

export interface McpProbeResponse {
  success: boolean;
  message: string;
  tools_count?: number;
  tools?: McpToolInfo[];
}

// --- Risk advisor types (decision-support for admins reviewing MCP configs) ---

export type McpRiskSeverity = "high" | "medium" | "low";
export type McpRiskOverall = "looks_ok" | "review_carefully" | "high_risk";

export interface McpRiskFinding {
  category: string;
  severity: McpRiskSeverity;
  rule_id: string;
  title: string;
  detail: string;
  recommendation: string;
}

export interface McpRiskAnalyzeRequest {
  mode?: McpTransportMode | null;
  products?: string[] | null;
  url?: string | null;
  command?: string | null;
  args?: string[] | null;
  env_vars?: Record<string, string> | null;
  headers?: Record<string, string> | null;
}

export interface McpRiskAnalysisResponse {
  overall: McpRiskOverall;
  high_count: number;
  medium_count: number;
  low_count: number;
  findings: McpRiskFinding[];
}

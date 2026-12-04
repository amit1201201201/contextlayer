// Coded agents & apps (bring-your-own code deployed to Azure Container Apps).
// Backend: agentcore/api/coded_apps.py. Writes never retry: a repeated deploy or upload is a second deploy.
import { api } from "../../api";
import { getURL } from "../../helpers/constants";
import { UseRequestProcessor } from "../../services/request-processor";

/** Where an app runs. PROD is read and configured here, but only an approved promotion deploys it. */
export type CodedEnv = "uat" | "dev" | "prod";

export type CodedLive = {
  version: number;
  url: string | null;
  paused: boolean;
  deployed_at: string | null;
};

export type CodedAppSummary = {
  id: string;
  name: string;
  description: string | null;
  org_id: string;
  project_id: string | null;
  created_at: string;
  environments: Partial<Record<CodedEnv, CodedLive>>;
  /** A PROD promotion waiting for approval. */
  pending_promotion: {
    id: string;
    version: number;
    requested_at: string;
  } | null;
  /** Releases to PROD without a request (root, super admin, the app's department admin), as for agents. */
  prod_direct?: boolean;
};

export type CodedDeployment = {
  id: string;
  environment: CodedEnv;
  version: number;
  status:
    | "deploying"
    | "running"
    | "failed"
    | "superseded"
    | "paused"
    | "removed"
    | "expired";
  url: string | null;
  detail: string | null;
  created_at: string;
  finished_at: string | null;
};

export type CodedApp = Omit<CodedAppSummary, "environments"> & {
  status: string;
  /** Gateway calls a day (UTC) the app may make; null: no cap. */
  daily_quota?: number | null;
  versions: {
    number: number;
    status: string;
    sha256: string;
    bytes: number;
    created_at: string;
  }[];
  deployments: CodedDeployment[];
};

export type CodedService = {
  name: string;
  route: string | null;
  port: number | null;
  size: string;
  min_replicas: number;
  max_replicas: number;
  scale_on: string;
  public_paths: string[];
  env: { name: string; value?: string; secret?: string }[];
  state: string;
  replicas: number;
};

export type CodedEnvironment = {
  environment: CodedEnv;
  auth?: string;
  signin?: "agenthelix" | "entra";
  url?: string | null;
  live: {
    id: string;
    version: number;
    deployed_at: string | null;
    paused: boolean;
  } | null;
  services: CodedService[];
};

const base = () => getURL("CODED_APPS");
const noRetry = { retry: false } as const;

export const useGetCodedApps = (projectId?: string, options = {}) => {
  const { query } = UseRequestProcessor();
  return query(
    ["useGetCodedApps", projectId ?? "all"],
    async (): Promise<CodedAppSummary[]> =>
      (
        await api.get(base(), {
          params: projectId ? { project_id: projectId } : {},
        })
      ).data,
    options,
  );
};

/** Apps created before every app had a project (decision D12): offered for a one-time move. */
export const useGetUnassignedCodedApps = (options = {}) => {
  const { query } = UseRequestProcessor();
  return query(
    ["useGetCodedApps", "unassigned"],
    async (): Promise<CodedAppSummary[]> =>
      (await api.get(base(), { params: { unassigned: true } })).data,
    options,
  );
};

export const useMoveCodedApp = () => {
  const { mutate } = UseRequestProcessor();
  return mutate(
    ["useGetCodedApps"],
    async ({ appId, projectId }: { appId: string; projectId: string }) =>
      (await api.patch(`${base()}/${appId}`, { project_id: projectId })).data,
    noRetry,
  );
};

export const useGetCodedApp = (appId: string, options = {}) => {
  const { query } = UseRequestProcessor();
  return query(
    ["useGetCodedApp", appId],
    async (): Promise<CodedApp> => (await api.get(`${base()}/${appId}`)).data,
    { enabled: !!appId, ...options },
  );
};

export const useGetCodedEnvironment = (appId: string, env: CodedEnv) => {
  const { query } = UseRequestProcessor();
  return query(
    ["useGetCodedEnvironment", appId, env],
    async (): Promise<CodedEnvironment> =>
      (await api.get(`${base()}/${appId}/environments/${env}`)).data,
    { enabled: !!appId, refetchInterval: 30_000 },
  );
};

export const useGetCodedLogs = (
  appId: string,
  env: CodedEnv,
  service: string,
  live: boolean,
) => {
  const { query } = UseRequestProcessor();
  return query(
    ["useGetCodedLogs", appId, env, service],
    async (): Promise<{
      source: "live" | "stored";
      lines: string[];
      note?: string;
    }> =>
      (
        await api.get(`${base()}/${appId}/logs`, {
          params: { environment: env, service, lines: 300 },
        })
      ).data,
    {
      enabled: !!appId && !!service,
      refetchInterval: live ? 3_000 : false,
      retry: false,
    },
  );
};

export const useGetCodedSecrets = (appId: string, env: CodedEnv) => {
  const { query } = UseRequestProcessor();
  return query(
    ["useGetCodedSecrets", appId, env],
    async (): Promise<{ name: string; updated_at: string }[]> =>
      (
        await api.get(`${base()}/${appId}/secrets`, {
          params: { environment: env },
        })
      ).data,
    { enabled: !!appId },
  );
};

export const useGetCodedAccess = (appId: string, env: CodedEnv) => {
  const { query } = UseRequestProcessor();
  return query(
    ["useGetCodedAccess", appId, env],
    async (): Promise<{ email: string; added_at: string }[]> =>
      (
        await api.get(`${base()}/${appId}/access`, {
          params: { environment: env },
        })
      ).data,
    { enabled: !!appId },
  );
};

export const useCreateCodedApp = () => {
  const { mutate } = UseRequestProcessor();
  return mutate(
    ["useGetCodedApps"],
    async (body: { name: string; description?: string; project_id?: string }) =>
      (await api.post(base(), body)).data as { id: string; name: string },
    noRetry,
  );
};

export const useDeployCodedApp = (appId: string) => {
  const { mutate } = UseRequestProcessor();
  return mutate(
    ["useGetCodedApp", appId],
    async (body: { environment: CodedEnv; version?: number }) =>
      (await api.post(`${base()}/${appId}/deployments`, body)).data as {
        id: string;
        version: number;
      },
    noRetry,
  );
};

export const useSetCodedSecret = (appId: string, env: CodedEnv) => {
  const { mutate } = UseRequestProcessor();
  return mutate(
    ["useGetCodedSecrets", appId, env],
    async ({ name, value }: { name: string; value: string }) =>
      (await api.put(`${base()}/${appId}/secrets/${env}/${name}`, { value }))
        .data as { note: string },
    noRetry,
  );
};

export const useDeleteCodedSecret = (appId: string, env: CodedEnv) => {
  const { mutate } = UseRequestProcessor();
  return mutate(
    ["useGetCodedSecrets", appId, env],
    async (name: string) =>
      (await api.delete(`${base()}/${appId}/secrets/${env}/${name}`)).data,
    noRetry,
  );
};

export const useAddCodedAccess = (appId: string, env: CodedEnv) => {
  const { mutate } = UseRequestProcessor();
  return mutate(
    ["useGetCodedAccess", appId, env],
    async (email: string) =>
      (await api.put(`${base()}/${appId}/access/${env}`, { email })).data as {
        status: string;
      },
    noRetry,
  );
};

export const useRemoveCodedAccess = (appId: string, env: CodedEnv) => {
  const { mutate } = UseRequestProcessor();
  return mutate(
    ["useGetCodedAccess", appId, env],
    async (email: string) =>
      (
        await api.delete(
          `${base()}/${appId}/access/${env}/${encodeURIComponent(email)}`,
        )
      ).data as { status: string },
    noRetry,
  );
};

/** Stop (pause) or start everything the app runs in one environment. */
export const useStartStopCodedApp = () => {
  const { mutate } = UseRequestProcessor();
  return mutate(
    ["useGetCodedApps"],
    async ({
      appId,
      env,
      action,
    }: {
      appId: string;
      env: CodedEnv;
      action: "start" | "stop";
    }) =>
      (await api.post(`${base()}/${appId}/environments/${env}/${action}`))
        .data as { status: string },
    noRetry,
  );
};

/** Ask for the version live in UAT to run in PROD; decided in Review & Approval. */
export const usePromoteCodedApp = () => {
  const { mutate } = UseRequestProcessor();
  return mutate(
    ["useGetCodedApps"],
    async ({
      appId,
      ...body
    }: {
      appId: string;
      version?: number;
      justification?: string;
      emails?: string[];
    }) =>
      (await api.post(`${base()}/${appId}/promotions`, body)).data as {
        version: number;
        approver: string | null;
        status: "pending" | "approved";
        direct?: boolean;
      },
    noRetry,
  );
};

export type CodedAuditRow = {
  at: string;
  action: string;
  environment: CodedEnv | null;
  version: number | null;
  by: string | null;
  message: string | null;
  details: Record<string, unknown> | null;
};

/** The app's audit trail, newest first (plan 4.2). */
export const useGetCodedAudit = (appId: string) => {
  const { query } = UseRequestProcessor();
  return query(
    ["useGetCodedAudit", appId],
    async (): Promise<CodedAuditRow[]> =>
      (await api.get(`${base()}/${appId}/audit`)).data,
    { enabled: !!appId, refetchInterval: 15_000 },
  );
};

/** Back to a version that already ran in the environment (no rebuild; in PROD no new approval). */
export const useRollbackCodedApp = (appId: string) => {
  const { mutate } = UseRequestProcessor();
  return mutate(
    ["useGetCodedApp", appId],
    async (body: { environment: CodedEnv; version?: number }) =>
      (await api.post(`${base()}/${appId}/rollback`, body)).data as {
        id: string;
        version: number;
      },
    noRetry,
  );
};

/** Remove the app from Azure everywhere; the record and audit trail stay. */
export const useDeleteCodedApp = () => {
  const { mutate } = UseRequestProcessor();
  return mutate(
    ["useGetCodedApps"],
    async ({ appId, confirm }: { appId: string; confirm: string }) =>
      (await api.delete(`${base()}/${appId}`, { params: { confirm } }))
        .data as { deleted: string; removed: string[] },
    noRetry,
  );
};

export type CodedTraceSummary = {
  trace_id: string;
  name: string;
  started_at: string;
  duration_ms: number | null;
  spans: number;
  tokens: number;
  errors: number;
  status: "ok" | "error";
  environment: string;
};

export type CodedSpan = {
  span_id: string;
  parent_id: string | null;
  name: string;
  kind: string;
  status: "ok" | "error";
  started_at: string;
  duration_ms: number;
  input: string | null;
  output: string | null;
  model: string | null;
  prompt_tokens: number | null;
  completion_tokens: number | null;
  attributes: Record<string, unknown> | null;
};

/** The app's latest traces (plan 5.2), reported by `agenthelix.trace`. */
export const useGetCodedTraces = (appId: string) => {
  const { query } = UseRequestProcessor();
  return query(
    ["useGetCodedTraces", appId],
    async (): Promise<CodedTraceSummary[]> =>
      (await api.get(`${base()}/${appId}/traces`)).data,
    { enabled: !!appId, refetchInterval: 10_000 },
  );
};

export const useGetCodedTrace = (appId: string, traceId: string | null) => {
  const { query } = UseRequestProcessor();
  return query(
    ["useGetCodedTrace", appId, traceId ?? ""],
    async (): Promise<CodedSpan[]> =>
      (await api.get(`${base()}/${appId}/traces/${traceId}`)).data,
    { enabled: !!appId && !!traceId },
  );
};

export type CodedUsageRow = {
  kind: "chat" | "embedding" | "guardrail";
  model: string;
  calls: number;
  prompt_tokens: number;
  completion_tokens: number;
  cost_usd: number | null;
  unpriced_calls: number;
  errors: number;
  blocked: number;
  avg_latency_ms: number | null;
};

export type CodedUsage = {
  since: string;
  totals: {
    calls: number;
    errors: number;
    prompt_tokens: number;
    completion_tokens: number;
    cost_usd: number | null;
    unpriced_calls: number;
    guardrail_checks: number;
    guardrail_blocked: number;
  };
  models: CodedUsageRow[];
  daily: {
    day: string;
    calls: number;
    tokens: number;
    cost_usd: number | null;
  }[];
};

/** What the app spent through the LLM gateway (plan 5.4), from the gateway's own records. */
export const useGetCodedUsage = (appId: string, days: number) => {
  const { query } = UseRequestProcessor();
  return query(
    ["useGetCodedUsage", appId, String(days)],
    async (): Promise<CodedUsage> =>
      (await api.get(`${base()}/${appId}/usage`, { params: { days } })).data,
    { enabled: !!appId, refetchInterval: 30_000 },
  );
};

/** One poll of a running deploy: its status and the log lines after `after`. */
export async function fetchDeployment(
  appId: string,
  deploymentId: string,
  after: number,
) {
  return (
    await api.get(`${base()}/${appId}/deployments/${deploymentId}`, {
      params: { after },
    })
  ).data as CodedDeployment & { events: string[]; next: number };
}

/** The API's error text, whichever shape `detail` has. */
export function apiError(error: any): string {
  const detail = error?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (detail?.message)
    return [detail.message, ...(detail.errors ?? [])].join("\n");
  return error?.message ?? "Something went wrong";
}

// ---- kill switches and daily quotas --------------------------------------------------------------------------------
export type CodedQuota = {
  daily_quota: number | null;
  used_today: number;
  may_edit: boolean;
  bindings: { id: string; kind: string; name: string; stage: string; daily_quota: number | null; used_today: number }[];
};

export type BoundResource = {
  org_id: string;
  kind: string;
  resource_id: string;
  name: string;
  apps: number;
  stages: string[];
  switched_off: { id: string; reason: string | null; at: string } | null;
  may_switch: boolean;
};

export const useGetCodedQuota = (appId: string) => {
  const { query } = UseRequestProcessor();
  return query(
    ["useGetCodedQuota", appId],
    async (): Promise<CodedQuota> => (await api.get(`${base()}/${appId}/quota`)).data,
    { enabled: !!appId, refetchInterval: 30_000 },
  );
};

export const useGetBoundResources = () => {
  const { query } = UseRequestProcessor();
  return query(
    ["useGetBoundResources"],
    async (): Promise<BoundResource[]> => (await api.get(`${base()}/resources`)).data,
  );
};

/** Suspend (every platform call refused) or resume an app. Admins over the app only. */
export const setCodedAppSuspended = async (appId: string, suspend: boolean) =>
  (await api.post(`${base()}/${appId}/${suspend ? "suspend" : "resume"}`)).data as { status: string };

/** The app's daily cap, or one binding's; null removes it. */
export const setCodedQuota = async (appId: string, dailyQuota: number | null, bindingId?: string) =>
  (await api.put(bindingId ? `${base()}/${appId}/bindings/${bindingId}/quota` : `${base()}/${appId}/quota`,
                 { daily_quota: dailyQuota })).data;

export const switchOffResource = async (r: BoundResource, reason: string) =>
  (await api.post(`${base()}/resources/switch-off`,
                  { org_id: r.org_id, kind: r.kind, resource_id: r.resource_id, reason: reason || null })).data;

export const switchOnResource = async (switchId: string) =>
  (await api.delete(`${base()}/resources/switch-off/${switchId}`)).data;

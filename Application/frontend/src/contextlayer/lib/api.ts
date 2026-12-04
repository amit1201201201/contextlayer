/**
 * The Helix API client.
 *
 * Everything goes through here rather than bare `fetch`, for the same reason
 * the backend routes everything through the Graph API: one place to change when
 * identity moves from dev headers to real tokens, and one place where the typed
 * error envelope is unwrapped into something a component can render.
 *
 * What used to live in this file and no longer does:
 *
 * * **`PEOPLE`** — a map of seeded user ids and roles compiled into the bundle.
 *   Identity now comes from `POST /auth/signin` and `GET /me` (see `session.ts`).
 * * **`FIXTURE`** — a hardcoded lake and workspace id. Every screen resolves its
 *   own object from the API or from the route; a demo id in the data layer is a
 *   demo that only works on one database.
 *
 * The transport, session, capability, streaming, upload and formatting concerns
 * live in their own modules; this file is the endpoint map plus the two data
 * hooks, and it re-exports the pieces a screen usually wants together.
 */
import { useCallback, useEffect, useRef, useState } from 'react'

import {
  API_BASE,
  HelixError,
  apiDelete,
  apiGet,
  apiPatch,
  apiPost,
  apiPut,
  apiText,
  buildUrl,
  request,
  type QueryParams,
  type RequestOptions,
} from './http'
import {
  actingUser,
  getSession,
  onSession,
  setRole,
  useSession,
  type SessionSnapshot,
} from './session'
import type {
  AnswerResult,
  CapabilityMatrix,
  ClassificationRule,
  CompileRunHandle,
  Connection,
  ConnectionHealth,
  ConnectionTestResult,
  Connector,
  ConsumptionGrant,
  DevPack,
  DiscoveredObject,
  Job,
  JobEvent,
  Lake,
  LedgerVerification,
  MediationAction,
  MediationCheckpoint,
  Me,
  ObjectStoreRef,
  OnboardingChecklist,
  Plan,
  PlanDiff,
  PlanItem,
  Product,
  ProductVersion,
  ReadinessReport,
  ReconcileProposal,
  SchemaDriftEvent,
  SearchResults,
  SelectorPreview,
  Thread,
  ApprovalRequest,
  ApprovalsInbox,
  HelixBinding,
  HelixPerson,
  HelixRoleMatrix,
} from './types'

// --------------------------------------------------------------------------
//  Re-exports — one import for the common case
// --------------------------------------------------------------------------

export {
  API_BASE,
  HelixError,
  apiDelete,
  apiGet,
  apiPatch,
  apiPost,
  apiPut,
  apiText,
  buildUrl,
  request,
}
export type { QueryParams, RequestOptions }

export { actingUser, getSession, onSession, setRole, useSession }
export type { SessionSnapshot }
export {
  useAuthConfig,
  useIsAuthenticated,
  useMe,
  useActiveScope,
  useSessionStatus,
  type Role,
} from './session'

export {
  can,
  checkCapability,
  describeDenyReason,
  refreshCapabilities,
  useAreaAccess,
  useAreas,
  useCapabilities,
  useCapability,
  useCapabilityMap,
} from './capabilities'

export {
  clearResume,
  openStream,
  streamSSE,
  useJobStream,
  useSSE,
  useThreadStream,
  type SseFrame,
  type StreamState,
} from './sse'

export { apiUpload, screenFiles, uploadEach, uploadFiles, type UploadProgress } from './upload'

export type * from './types'

/** The acting binding, flattened. Kept for source compatibility with the old shape. */
export type Session = SessionSnapshot

// --------------------------------------------------------------------------
//  Endpoints
// --------------------------------------------------------------------------

/**
 * Every route the flow touches, in the order the flow walks them.
 *
 * Endpoints whose screens are being rewritten under FE-06…FE-15 still answer as
 * `any` so the pages that consume them today keep compiling; the response
 * shapes they will be narrowed to are already in `types.ts`, so a screen can
 * annotate its own call: `useApi<LakeOverview>(() => api.lakeOverview(id), [id])`.
 * Everything new below is typed at the call site.
 */
/**
 * How long a bulk write may take before the client gives up.
 *
 * Deliberately generous. These operations write tens of rows across a remote
 * database; the cost is round trips, not computation, and a client that gives
 * up mid-write leaves the caller unable to tell a slow success from a failure.
 */
export const BULK_WRITE_TIMEOUT_MS = 180_000

export const api = {
  // -- platform ----------------------------------------------------------
  /** Public. The landing page renders reachability from this and nothing else. */
  health: () => apiGet('/health', undefined, { anonymous: true, skipAuthRefresh: true }),

  me: () => apiGet<Me>('/me'),
  capabilities: () => apiGet<CapabilityMatrix>('/me/capabilities'),
  onboarding: () => apiGet<OnboardingChecklist>('/onboarding/checklist'),
  dashboard: () => apiGet('/dashboard'),

  /** The estate an administrator holds: totals, one row per product, and which
   *  products each consumer may actually reach. One call — the per-product
   *  endpoints would be seventy requests to draw six charts. */
  dashboardEstate: () => apiGet<any>('/dashboard/estate'),

  /* ---- FinOps ---------------------------------------------------------
   * Token counts have been recorded per model call since models were wired
   * in; what was missing was a RATE. These three are that: what was spent,
   * how it divides across consumers, and what a token costs. */
  finopsSummary: (q: { since?: string; until?: string; product_id?: string } = {}) => {
    const p = new URLSearchParams()
    Object.entries(q).forEach(([k, v]) => { if (v) p.set(k, String(v)) })
    const qs = p.toString()
    return apiGet<any>(`/finops/summary${qs ? `?${qs}` : ''}`)
  },
  finopsConsumers: (q: { since?: string; until?: string } = {}) => {
    const p = new URLSearchParams()
    Object.entries(q).forEach(([k, v]) => { if (v) p.set(k, String(v)) })
    const qs = p.toString()
    return apiGet<any>(`/finops/consumers${qs ? `?${qs}` : ''}`)
  },
  finopsPrices: () => apiGet<any>('/finops/prices'),
  setModelPrice: (body: {
    provider: string
    model_name: string
    model_type: string
    input_per_million: number
    output_per_million?: number | null
    currency?: string
    note?: string
    effective_from?: string
  }) => apiPut<any>('/finops/prices', body),
  search: (q: string, p: { kinds?: string[]; limit?: number } = {}) =>
    apiGet<SearchResults>('/search', { q, ...p }),

  // -- catalogue: connectors and connections -----------------------------
  connectors: () => apiGet<{ connectors: Connector[] }>('/connectors'),
  connector: (kind: string) => apiGet<Connector>(`/connectors/${kind}`),

  connections: (p: { status?: string; connector_kind?: string; lake_id?: string } = {}) =>
    apiGet<{ connections: Connection[] }>('/connections', p),
  connection: (id: string) => apiGet<Connection>(`/connections/${id}`),
  createConnection: (
    body: Partial<Connection> & {
      config?: Record<string, unknown>
      /** Credential material, held only until it reaches the vault seam.
       *
       *  Absent from `Connection` on purpose — that type describes what the API
       *  RETURNS, and a credential is never returned. It is accepted here
       *  because `ConnectionIn` accepts it on the way in, and omitting it from
       *  this signature meant the only way to create a connection with a
       *  password was to cast the body and lose the checking on every other
       *  field. */
      secret?: Record<string, unknown>
    },
  ) => apiPost<Connection>('/connections', body),
  /**
   * Adjust a connection's own settings, or correct what a failed `:test`
   * named as the cause — a stale host, a renamed database, a wrong
   * password — on the SAME connection row rather than creating a new one.
   * `pulse_interval_seconds: null` clears the override and falls back to the
   * tier default; omitting any field leaves it untouched.
   */
  updateConnection: (
    id: string,
    body: {
      pulse_interval_seconds?: number | null
      config?: Record<string, unknown>
      auth_method?: string
      secret?: Record<string, unknown>
    },
  ) => apiPatch<{ connection_id: string; changed: string[] }>(`/connections/${id}`, body),
  /**
   * Remove a source, its discovery history and its stored key.
   *
   * Refused with `400` once a compile has read it — the refusal names the
   * namespaces that would be left grounded in a source that no longer exists.
   * `force` is the deliberate override.
   */
  deleteConnection: (id: string, force = false) =>
    apiDelete(`/connections/${id}${force ? '?force=true' : ''}`),

  /** What deleting this lake involves: who may, and every product in it with its versions (deletion plan D4). */
  lakeDeletion: (id: string) => apiGet<LakeDeletion>(`/lakes/${id}/deletion`),
  /** Delete the lake with every product in it -- or, for an owner with products in Prod, ask for approval. */
  deleteLakeCompletely: (id: string, body: { confirm_name?: string; reason?: string }) =>
    apiPost<LakeDeletionResult>(`/lakes/${id}/deletion`, body),

  // ---- compilation methods: which representation meaning lives in --------
  /** Every registered method with its availability. Unavailable ones are
   *  listed with a reason rather than omitted. */
  compilationMethods: () => apiGet<any>('/compile/methods'),

  /** Identity and compilation method. Changing the method does NOT recompile. */
  updateProductMethod: (
    productId: string,
    body: { compilation_method?: string; name?: string; description?: string },
  ) => apiPatch<any>(`/products/${productId}`, body),

  evaluationQuestions: (productId: string) =>
    apiGet<any>(`/products/${productId}/evaluation/questions`),
  addEvaluationQuestion: (
    productId: string,
    body: { question: string; expected: string[]; note?: string },
  ) => apiPost<any>(`/products/${productId}/evaluation/questions`, body),
  /** Runs every AVAILABLE method over the question set. A bulk operation. */
  runEvaluation: (productId: string) =>
    apiPost<any>(`/products/${productId}/evaluation:run`, undefined, {
      timeoutMs: BULK_WRITE_TIMEOUT_MS,
    }),
  evaluationHistory: (productId: string) => apiGet<any>(`/products/${productId}/evaluation`),

  /** Delete a product completely. Refused when Prod is involved: that goes through the delete dialog. */
  deleteProduct: (id: string) => apiDelete(`/products/${id}`),
  /** What deleting this product involves: who may, and every version not yet retired (deletion plan D2). */
  productDeletion: (id: string) => apiGet<ProductDeletion>(`/products/${id}/deletion`),
  /** Delete some versions, or the whole product. An owner's Prod part becomes a request. */
  deleteProductVersions: (
    id: string,
    body: { version_ids: string[]; delete_product: boolean; confirm_name?: string; reason?: string },
  ) => apiPost<ProductDeletionResult>(`/products/${id}/deletion`, body),
  deletionRequests: (status = 'pending') =>
    apiGet<{ requests: ProductDeletionRequest[]; count: number }>(`/deletion-requests?status=${status}`),
  decideDeletion: (requestId: string, approve: boolean, reason: string) =>
    apiPost<any>(`/deletion-requests/${requestId}:${approve ? 'approve' : 'reject'}`, { reason }),

  /** The wizard's blocking gate: `ok` **and** `read_only_verified`, or no Next. */
  testConnection: (id: string) => apiPost<ConnectionTestResult>(`/connections/${id}:test`),
  connectionTest: (id: string, testId: string) =>
    apiGet<ConnectionTestResult>(`/connections/${id}/tests/${testId}`),
  discoverConnection: (id: string) =>
    apiPost<{ objects: DiscoveredObject[]; count: number }>(`/connections/${id}:discover`),
  connectionObjects: (id: string, p: { cursor?: string; limit?: number; q?: string } = {}) =>
    apiGet<{ objects: DiscoveredObject[]; next_cursor?: string | null }>(
      `/connections/${id}/objects`,
      p,
    ),
  /**
   * **Data plane.** Read this object's rows and return its statistical profile.
   *
   * Separate from `connectionObjects`, which is the catalogue, because this one
   * costs the source real work and can disclose business content — so it is an
   * explicit act against one named object, and every run is ledgered.
   */
  profileObject: (
    connectionId: string,
    objectId: string,
    p: { sample_rows?: number; refresh?: boolean } = {},
  ) =>
    apiPost<any>(
      `/connections/${connectionId}/objects/${objectId}:profile` +
        `?sample_rows=${p.sample_rows ?? 20}${p.refresh ? '&refresh=true' : ''}`,
      undefined,
      { timeoutMs: 180_000 },
    ),
  /** The last profile still in the worker's cache, or an explicit nothing. */
  objectProfile: (connectionId: string, objectId: string) =>
    apiGet<any>(`/connections/${connectionId}/objects/${objectId}/profile`),
  connectionDrift: (id: string) =>
    apiGet<{ events: SchemaDriftEvent[] }>(`/connections/${id}/drift`),
  connectionHealth: (id: string) => apiGet<ConnectionHealth>(`/connections/${id}/health`),
  activateConnection: (id: string) => apiPost<Connection>(`/connections/${id}:activate`),
  pauseConnection: (id: string, reason?: string) =>
    apiPost<Connection>(`/connections/${id}:pause`, reason ? { reason } : undefined),

  /** Structured upload lives in `upload.ts`; this is the read side of what landed. */
  uploads: (p: { purpose?: string } = {}) => apiGet<{ objects: ObjectStoreRef[] }>('/uploads', p),

  catalogue: () => apiGet('/catalogue'),

  // -- lakes -------------------------------------------------------------
  lakes: () => apiGet('/lakes'),
  createLake: (body: {
    key: string
    name: string
    description?: string
    scope_path: string
    workspace_id: string
    sensitivity_label?: string
  }) => apiPost<Lake>('/lakes', body),
  lakeOverview: (id: string) => apiGet(`/lakes/${id}/overview`),

  // -- Ontology Hub ------------------------------------------------------
  // Four calls, and only the last one writes. The split is the feature: a pack
  // in the catalogue is a definition nobody has adopted, and the interesting
  // question -- what does this collide with? -- has no answer until a lake is
  // named.
  ontologyPacks: () => apiGet('/ontology/packs'),
  ontologyPack: (key: string) => apiGet(`/ontology/packs/${key}`),
  ontologyPreview: (lakeId: string, key: string, productId?: string) =>
    apiGet(
      `/lakes/${lakeId}/ontology/packs/${key}/preview`,
      productId ? { product_id: productId } : undefined,
    ),
  ontologyImports: (lakeId: string) => apiGet(`/lakes/${lakeId}/ontology/imports`),

  /** Synthesise a model of THIS business from its own schema and documents.
   *  Writes nothing — every entity, rule and metric comes back with the column
   *  or the quoted sentence that justifies it. Slow: several model passes. */
  /** Model the business as a DURABLE JOB, narrated per pass.
   *
   * The synchronous `synthesizeOntology` below holds a socket open for minutes
   * and has nowhere to put the engine's per-pass events, so the screen could
   * only show a spinner that cannot tell "reading 400 passages" from "wedged".
   * This returns a `job_id` immediately and the caller narrates from
   * `/jobs/{id}/stream` — the same shape the compile already uses. */
  /** Whether a model build is running for this product, without starting one.
   *
   *  `ontology:build` already returns the in-flight job instead of starting a
   *  second, but it is a POST — a page cannot ask it on mount without building
   *  a model on every product somebody merely opens. */
  ontologyBuildStatus: (productId: string) =>
    apiGet<any>(`/products/${productId}/ontology/build-status`),
  buildOntologyJob: (productId: string) =>
    apiPost<{ job_id: string; state: string; stream: string; already_running?: boolean }>(
      `/products/${productId}/ontology:build`,
      {},
    ),
  synthesizeOntology: (lakeId: string, productId?: string) =>
    apiPost<any>(
      `/lakes/${lakeId}/ontology:synthesize`,
      productId ? { product_id: productId } : {},
      { timeoutMs: 600_000 },
    ),
  /** Land the newest PROPOSED pack for a product into its graph.
   *
   *  `acceptSynthesis` below does the same job from the other direction: the
   *  browser posts the proposals it is holding to a lake-scoped route. That
   *  works while a browser is holding them, and it is what the review screen
   *  uses when a steward has kept some and dropped others.
   *
   *  This one takes nothing but the product: the server reads the persisted
   *  pack, so accepting does not depend on a tab still being open, and it names
   *  the generation it accepted. */
  acceptOntology: (productId: string) =>
    apiPost<{
      generation: number
      written: Record<string, number>
      edges: number
      edge_types_added: number
      skipped: { kind: string; what?: string; why: string }[]
      already_accepted?: boolean
    }>(`/products/${productId}/ontology:accept`, {}),

  acceptSynthesis: (
    lakeId: string,
    body: {
      product_id?: string
      /** New edge types to register. Sent FIRST by the server for a reason:
       *  a relationship whose verb is unregistered cannot be written, so the
       *  vocabulary has to land before the facts that use it. */
      predicates?: any[]
      entities?: any[]
      relationships?: any[]
      metrics?: any[]
      glossary?: any[]
      rules?: any[]
      /** Properties and the values they take. Added with the `Attribute` node
       *  type; without it here the extractor proposed attributes, the pack
       *  carried them, and this call dropped them on the floor. */
      attributes?: any[]
    },
  ) => apiPost<any>(`/lakes/${lakeId}/ontology:accept-synthesis`, body, { timeoutMs: 300_000 }),

  // -- Mediation ---------------------------------------------------------
  // Deciding and applying are separate calls because they are separate acts:
  // `decide` records a human's answer and writes no meaning, `unify` applies
  // every approved answer and refuses while any question is still open.
  // `productId` selects the LAYER. Omitted, the server matches the shared lake
  // layer exactly -- so the lake Atlas keeps the queue it had, rather than
  // silently widening to every product's questions.
  reconciliationQueue: (lakeId: string, state?: string, productId?: string) =>
    apiGet(`/lakes/${lakeId}/reconciliation`, {
      ...(state ? { state } : {}),
      ...(productId ? { product_id: productId } : {}),
    }),
  reconciliationCard: (proposalId: string) => apiGet(`/reconciliation/${proposalId}`),
  decideReconciliation: (
    proposalId: string,
    body: { decision: string; reason?: string; attributes?: string[] },
  ) => apiPost(`/reconciliation/${proposalId}:decide`, body),
  /** One verdict over a bucket of questions. Each is still recorded separately. */
  decideReconciliationMany: (
    lakeId: string,
    body: { proposal_ids: string[]; decision: string; reason?: string },
  ) => apiPost<any>(`/lakes/${lakeId}/reconciliation:decide-many`, body),
  // `productId` decides WHICH LAYER the approved decisions are written to.
  // Omitted it writes the shared lake layer, which is right for the lake Atlas
  // and would be wrong -- and invisible -- from a product cockpit.
  unifyLake: (lakeId: string, productId?: string) =>
    apiPost(`/lakes/${lakeId}/reconciliation:unify`, {},
      productId ? { params: { product_id: productId } } : undefined),

  // -- Induction ---------------------------------------------------------
  // `dry_run` defaults true server-side too. A first run that dumps sixty items
  // into a queue teaches a team to ignore the queue permanently.
  induct: (
    lakeId: string,
    body: { dry_run?: boolean; from_schemas?: boolean; from_passages?: boolean } = {},
  ) => apiPost(`/lakes/${lakeId}/induct`, body),

  // -- Pulse -------------------------------------------------------------
  /**
   * Freshness and the derivation gate, scoped. With `productId` it shows the
   * sources THAT product reads and the items gated against its own meaning —
   * a lens over one set of change events, never a second capture.
   */
  pulseOverview: (lakeId: string, productId?: string) =>
    apiGet(`/lakes/${lakeId}/pulse`, productId ? { product_id: productId } : {}),
  pulseEvents: (lakeId: string, productId?: string, limit = 50) =>
    apiGet(`/lakes/${lakeId}/pulse/events`, {
      ...(productId ? { product_id: productId } : {}),
      limit: String(limit),
    }),
  derivePulse: (
    lakeId: string,
    body: { events: Array<Record<string, unknown>>; dry_run?: boolean },
  ) => apiPost(`/lakes/${lakeId}/pulse:derive`, body),
  meaningLevelKinds: () => apiGet('/pulse/meaning-level-kinds'),

  // -- Decision rules ----------------------------------------------------
  // `preview` does not write an evaluation row; `evaluate` does. A builder that
  // recorded a receipt per keystroke would bury the real evaluations.
  ruleOperators: () => apiGet('/rules/operators'),
  /**
   * Decision rules, resolved as the same two-layer overlay as concepts.
   * With `productId` the product's own rules override the lake's on the same
   * key; without it, only the shared layer comes back.
   */
  rules: (lakeId: string, productId?: string) =>
    apiGet(`/lakes/${lakeId}/rules`, productId ? { product_id: productId } : {}),
  upsertRule: (
    lakeId: string,
    key: string,
    body: Record<string, unknown>,
    productId?: string,
  ) =>
    apiPut(
      `/lakes/${lakeId}/rules/${key}${productId ? `?product_id=${productId}` : ''}`,
      body,
    ),
  evaluateRule: (ruleId: string, body: { inputs: Record<string, unknown>; valid_at?: string }) =>
    apiPost(`/rules/${ruleId}:evaluate`, body),
  previewRule: (ruleId: string, body: { inputs: Record<string, unknown>; valid_at?: string }) =>
    apiPost(`/rules/${ruleId}:preview`, body),
  ruleEvaluations: (ruleId: string) => apiGet(`/rules/${ruleId}/evaluations`),
  /**
   * Sweeps — the rule patrols its bound sources instead of waiting to be
   * asked. `sweepRule` reconciles the violation list and writes a receipt;
   * `sweepPreview` runs the identical patrol and persists nothing, so a
   * steward sees a binding's consequences before certifying it.
   */
  sweepRule: (ruleId: string) => apiPost(`/rules/${ruleId}:sweep`, {}),
  sweepPreview: (ruleId: string) => apiPost(`/rules/${ruleId}:sweep-preview`, {}),
  sweepHistory: (ruleId: string) => apiGet(`/rules/${ruleId}/sweeps`),
  violations: (
    lakeId: string,
    opts: { product_id?: string; rule_id?: string; status?: string; include_cleared?: boolean } = {},
  ) => apiGet(`/lakes/${lakeId}/violations`, opts),
  adjudicateViolation: (violationId: string, body: { status: string; note?: string }) =>
    apiPost(`/violations/${violationId}:adjudicate`, body),
  ruleCoverage: (lakeId: string, productId?: string) =>
    apiGet(`/lakes/${lakeId}/rule-coverage`, productId ? { product_id: productId } : {}),

  // -- RDF and shapes ----------------------------------------------------
  /**
   * All four take an optional `productId`. Without it they project the lake's
   * SHARED layer only — an export that carried every product's private overlay
   * is a disclosure, not a convenience.
   */
  exportFidelity: (lakeId: string, productId?: string) =>
    apiGet(`/lakes/${lakeId}/export/fidelity`, productId ? { product_id: productId } : {}),
  sparql: (lakeId: string, body: { query: string; limit?: number }, productId?: string) =>
    apiPost(
      `/lakes/${lakeId}/sparql${productId ? `?product_id=${productId}` : ''}`,
      body,
    ),
  validateShapes: (lakeId: string, reference = false, productId?: string) =>
    apiGet(`/lakes/${lakeId}/shapes/validate`, {
      ...(reference ? { reference: true } : {}),
      ...(productId ? { product_id: productId } : {}),
    }),

  // -- OKF ---------------------------------------------------------------
  // Conformance and health arrive in one response but stay separate fields:
  // §11 legality, and everything §11 forbids rejecting a bundle for.
  okfHealth: (lakeId: string, asOf?: string, productId?: string) =>
    apiGet(`/lakes/${lakeId}/okf/health`, {
      ...(asOf ? { as_of: asOf } : {}),
      ...(productId ? { product_id: productId } : {}),
    }),
  /**
   * The OKF bundle as FILES — the same objects `write_bundle` puts on disk,
   * with their bytes and their parsed frontmatter.
   *
   * Not a reconstruction: the previous browser on this data assembled a
   * plausible tree from the health check's link graph, which is a second
   * implementation of the exporter written in TypeScript.
   */
  okfBundle: (lakeId: string, productId?: string) =>
    apiGet<any>(`/lakes/${lakeId}/bundle`, productId ? { product_id: productId } : {}),
  okfFile: (lakeId: string, path: string) =>
    apiGet<any>(`/lakes/${lakeId}/bundle/file`, { path }),
  /** Save an edited concept file back to the concept it came from. */
  saveOkfFile: (lakeId: string, body: { path: string; text: string; reason?: string }) =>
    apiPut<any>(`/lakes/${lakeId}/bundle/file`, body),
  okfSchemas: () => apiGet('/okf/schemas'),

  // -- Consumption: the estate of robots ---------------------------------
  // Publishing puts a product on the shelf; a GRANT decides who may read it.
  // The two are separate calls because they are separate approvals.
  consumers: () => apiGet('/consumers'),
  consumerScopes: () => apiGet('/consumers/scopes'),
  registerConsumer: (body: { name: string; kind: string; description?: string }) =>
    apiPost('/consumers', body),
  approveConsumer: (id: string) => apiPost(`/consumers/${id}:approve`, {}),
  revokeConsumer: (id: string, body: { reason: string }) =>
    apiPost(`/consumers/${id}:revoke`, body),
  rotateConsumerSecret: (id: string) => apiPost(`/consumers/${id}:rotate`, {}),
  consumerGrants: (id: string) => apiGet(`/consumers/${id}/grants`),
  consumerUsage: (id: string, days = 7) => apiGet(`/consumers/${id}/usage`, { days }),
  requestGrant: (id: string, body: Record<string, unknown>) =>
    apiPost(`/consumers/${id}/grants`, body),
  /** Raise a grant for a REGISTERED consumer. Lands `pending_approval`.
   *
   *  Distinct from `issueGrant`, which the Playground uses: that one takes a
   *  consumer NAME and mints a sandbox identity around it, which is right for
   *  trying a product out and wrong for an agent that already exists. This one
   *  attaches to an account somebody registered and approved, which is the
   *  path every real consumer takes.
   *
   *  It had no client at all -- the route, the scope vocabulary and the
   *  approve/revoke buttons were all built, so a grant could be approved and
   *  revoked from the console but never created there. */
  requestConsumerGrant: (
    accountId: string,
    body: {
      product_id: string
      stage?: string
      scopes?: string[]
      masking_policy?: Record<string, unknown>
      ttl_days?: number | null
    },
  ) => apiPost<any>(`/consumers/${accountId}/grants`, body),
  approveGrant: (grantId: string) => apiPost(`/grants/${grantId}:approve`, {}),
  revokeGrant: (grantId: string, body: { reason: string }) =>
    apiPost(`/grants/${grantId}:revoke`, body),
  /**
   * Both are BULK WRITES, and the 30-second default is a ceiling meant for
   * ordinary requests.
   *
   * Accepting fifteen concepts and their edges runs ~90 statements, and a
   * remote Postgres answers each in ~270 ms — so the work is inherently tens of
   * seconds and no amount of tuning makes it a normal request. Timing out here
   * was the worst available shape: the write **completed** server-side while
   * the UI reported failure, so the obvious next move was to retry an action
   * that had already happened.
   */
  proposeOntologyImport: (lakeId: string, body: { pack_key: string; product_id?: string }) =>
    apiPost(`/lakes/${lakeId}/ontology/imports`, body, { timeoutMs: BULK_WRITE_TIMEOUT_MS }),
  acceptOntologyImport: (importId: string, body: { skip_paths: string[] }) =>
    apiPost(`/ontology/imports/${importId}:accept`, body, {
      timeoutMs: BULK_WRITE_TIMEOUT_MS,
    }),
  updateLake: (id: string, body: Partial<Lake>) => apiPatch<Lake>(`/lakes/${id}`, body),

  concepts: (
    id: string,
    p: {
      q?: string
      node_type?: string
      sensitivity?: string
      owner?: string
      cursor?: string
      limit?: number
    } = {},
  ) => apiGet(`/lakes/${id}/concepts`, p),
  conceptDetail: (id: string, path: string) => apiGet(`/lakes/${id}/concepts/detail`, { path }),
  /**
   * The concept's full home page in one read: description, relationship
   * sentences, key metrics, executable rules with their patrol state, OKF
   * sources with credibility signals, ownership, utilization, revisions.
   * Resolved through the product overlay when `productId` is given.
   */
  conceptProfile: (id: string, path: string, productId?: string) =>
    apiGet(`/lakes/${id}/concepts/profile`, {
      path,
      ...(productId ? { product_id: productId } : {}),
    }),
  facets: (id: string) => apiGet(`/lakes/${id}/atlas/facets`),
  putConcept: (
    id: string,
    body: { path: string; frontmatter: Record<string, unknown>; body_md?: string; reason?: string },
  ) => apiPut(`/lakes/${id}/concepts`, body),
  bulkAtlas: (id: string, body: { operation: string; concept_ids: string[]; params?: Record<string, unknown>; dry_run?: boolean }) =>
    apiPost(`/lakes/${id}/atlas/bulk`, body),

  documents: (id: string, p: { connection_id?: string; cursor?: string } = {}) =>
    apiGet(`/lakes/${id}/documents`, p),
  document: (id: string, documentId: string) => apiGet(`/lakes/${id}/documents/${documentId}`),
  decideExtraction: (
    id: string,
    documentId: string,
    extractionId: string,
    body: { decision: string; reason: string },
  ) => apiPost(`/lakes/${id}/documents/${documentId}/extractions/${extractionId}:decide`, body),

  // -- graph -------------------------------------------------------------
  graph: (id: string, p: { valid_at?: string; recorded_at?: string; limit?: number } = {}) =>
    apiGet(`/lakes/${id}/graph`, p),
  /** Walk the graph. Pass `product_id` when the concepts live in a product's
   *  own meaning layer — without it the walk sees only the lake's SHARED
   *  layer and comes back empty for every product-owned concept. */
  neighborhood: (
    id: string,
    p: {
      seeds?: string[]
      depth?: number
      product_id?: string
      /** `both` also follows edges pointing AT the seed. A view asking
       *  "what relates to this" needs it — `measures`, `governs` and
       *  `sliced_by` are all inbound. */
      direction?: 'out' | 'both'
    } = {},
  ) => apiGet(`/lakes/${id}/graph/neighborhood`, p),
  impact: (id: string, conceptIds: string[]) =>
    apiGet(`/lakes/${id}/graph/impact`, { concept_ids: conceptIds }),
  paths: (id: string, p: { from: string; to: string; max_depth?: number }) =>
    apiGet(`/lakes/${id}/graph/paths`, p),
  constraints: (id: string) => apiGet(`/lakes/${id}/constraints`),
  /** Propose-only, permanently. `auto_applied` is always 0 and the UI must not imply otherwise. */
  runInference: (id: string) => apiPost(`/lakes/${id}/inference:run`),
  retrieve: (id: string, question: string, depth = 2) =>
    apiPost(`/lakes/${id}/retrieve`, { question, depth }),
  loadBearing: (id: string, path: string) => apiGet(`/atlas/concepts/${id}/load-bearing`, { path }),

  // -- autopilot ---------------------------------------------------------
  /** Read the lake's live thread without creating one — safe on mount, and
   *  the only way a re-entered tab can find the thread it was just using. */
  /** `productId` selects the LAYER. Omitted resolves the lake-shared thread.
   *  A product does NOT inherit the lake's thread: two products sharing one
   *  conversation meant one product's plan draft superseded the other's
   *  approved plan, and that product's next compile then refused. */
  currentThread: (lakeId: string, productId?: string) =>
    apiGet<{ thread: Thread | null }>(
      `/lakes/${lakeId}/autopilot/thread`,
      productId ? { product_id: productId } : undefined,
    ),
  /** Get-or-create. `workspaceId` is optional: the server derives it from the
   *  lake, which is correct — workspace is control-plane, never a client's
   *  assertion. Every caller that guessed it was passing undefined anyway. */
  openThread: (lakeId: string, workspaceId?: string, ifAbsent = true, productId?: string) =>
    apiPost<Thread>(`/lakes/${lakeId}/autopilot/thread`, {
      ...(workspaceId ? { workspace_id: workspaceId } : {}),
      ...(productId ? { product_id: productId } : {}),
      if_absent: ifAbsent,
    }),
  postBrief: (
    lakeId: string,
    threadId: string,
    prose: string,
    // The server stores these as objects (name, size, stored path), not
    // strings — the old `string[]` type would have silently stringified
    // each one into "[object Object]".
    extra: { uploaded_file_refs?: Record<string, unknown>[]; connection_ids?: string[] } = {},
  ) => apiPost(`/lakes/${lakeId}/autopilot/thread/${threadId}/brief`, { prose, ...extra }),
  /**
   * Say something in the thread and get a reply.
   *
   * `answersQuestion` carries the open question being answered, so the reply
   * lands ON that question instead of floating in a transcript somebody has to
   * correlate by hand.
   */
  postMessage: (lakeId: string, threadId: string, prose: string, answersQuestion?: string) =>
    apiPost(`/lakes/${lakeId}/autopilot/thread/${threadId}/message`, {
      prose,
      answers_question: answersQuestion,
    }),
  messages: (lakeId: string, threadId: string, afterSeq = 0) =>
    apiGet(`/lakes/${lakeId}/autopilot/thread/${threadId}/messages`, { after_seq: afterSeq }),
  memory: (lakeId: string, threadId: string, p: { kind?: string; as_of?: string } = {}) =>
    apiGet(`/lakes/${lakeId}/autopilot/thread/${threadId}/memory`, p),
  pinMemory: (
    lakeId: string,
    threadId: string,
    body: { kind: string; key: string; value: Record<string, unknown> },
  ) => apiPost(`/lakes/${lakeId}/autopilot/thread/${threadId}/memory`, body),

  /**
   * Draft a Composition Plan.
   *
   * `compile_scope` matters and was missing: `runCompile` has always sent
   * `product_id`, so a product compile EXECUTED against the product layer while
   * the plan it executed had been drafted against the lake. The two halves
   * disagreed about what was being built — the plan reconciled across the whole
   * shared layer, then the run wrote somewhere else.
   */
  draftPlan: (
    lakeId: string,
    body: {
      thread_id: string
      brief_id?: string
      connection_ids?: string[]
      compile_scope?: 'lake' | 'product'
      target_product_id?: string
    },
  ) => apiPost<Plan>(`/lakes/${lakeId}/autopilot/plan:draft`, body),
  plan: (lakeId: string, planId: string) =>
    apiGet<Plan>(`/lakes/${lakeId}/autopilot/plan/${planId}`),
  planDiff: (lakeId: string, planId: string, against: number) =>
    apiGet<PlanDiff>(`/lakes/${lakeId}/autopilot/plan/${planId}/diff`, { against }),
  updatePlanItem: (
    lakeId: string,
    planId: string,
    itemId: string,
    body: { state?: string; spec?: Record<string, unknown> },
  ) => apiPatch<PlanItem>(`/lakes/${lakeId}/autopilot/plan/${planId}/items/${itemId}`, body),
  /** Sends `expected_version`: approving a plan someone revised under you must fail. */
  approvePlan: (lakeId: string, planId: string, expectedVersion: number) =>
    apiPost<Plan>(`/lakes/${lakeId}/autopilot/plan/${planId}:approve`, {
      expected_version: expectedVersion,
    }),
  /**
   * Strike items before approving. Returns the NEW plan version — the struck
   * items stay readable on the superseded one, and the reason lands in the new
   * version's `will_not_do`.
   */
  strikePlanItems: (
    lakeId: string,
    planId: string,
    body: { item_ids: string[]; reason: string; expected_version: number },
  ) => apiPost<Plan>(`/lakes/${lakeId}/autopilot/plan/${planId}:strike`, body),

  // -- compile and jobs --------------------------------------------------
  compile: (lakeId: string, body: { plan_id: string; connection_ids?: string[] }) =>
    apiPost<CompileRunHandle>(`/lakes/${lakeId}/compile`, body),
  checkpoint: (lakeId: string, runId: string) =>
    apiGet<MediationCheckpoint>(`/lakes/${lakeId}/compile/${runId}/checkpoint`),
  /** Refused with a typed envelope while unresolved > 0. Nothing unresolved is guessed. */
  resumeCompile: (lakeId: string, runId: string) =>
    apiPost<CompileRunHandle>(`/lakes/${lakeId}/compile/${runId}:resume`),

  jobs: (p: { kind?: string; lake_id?: string; product_id?: string; state?: string; limit?: number } = {}) =>
    apiGet<{ jobs: Job[] }>('/jobs', p),
  job: (id: string) => apiGet<Job>(`/jobs/${id}`),
  jobEvents: (id: string, afterSeq = 0) =>
    apiGet<{ events: JobEvent[] }>(`/jobs/${id}/events`, { after_seq: afterSeq }),
  retryJob: (id: string) => apiPost<Job>(`/jobs/${id}:retry`),
  /** The SSE path. Open it through `useJobStream`, which resumes on `Last-Event-ID`. */
  /** Run an approved plan. Returns when the run finishes OR blocks at MEDIATE. */
  /**
   * Start a compile. **Detached by default, and that is not an optimisation.**
   *
   * A compile reads every bound source and writes a graph — minutes of round
   * trips against a remote database. Run inline, the browser gave up at 30s
   * while the work carried on server-side, so the screen reported failure for a
   * compile that was running fine and the obvious next move was to start a
   * second one.
   *
   * Detached, this returns a `job_id` immediately and the caller narrates from
   * `/jobs/{id}/stream`.
   */
  runCompile: (
    lakeId: string,
    body: { plan_id: string; thread_id?: string; connection_ids?: string[]; product_id?: string },
    detach = true,
  ) => apiPost<any>(`/lakes/${lakeId}/compile${detach ? '?detach=true' : ''}`, body),
  /** The persisted narration — replayable from any seq, which is what makes
   *  a mid-run refresh resume rather than lose the story. */
  jobEventsPolled: (jobId: string, afterSeq = 0) =>
    apiGet<any>(`/jobs/${jobId}/events`, { after_seq: afterSeq }),
  resumeCompileRun: (jobId: string) => apiPost<any>(`/jobs/${jobId}:resume`),
  /** The most recent compile for a scope, so a cold reload restores the run.
   *  Pass `includeFinished` to also get completed runs — without it the
   *  restore is a no-op for the commonest case, a compile that finished. */
  latestCompile: (
    lakeId: string,
    productId?: string,
    opts: { includeFinished?: boolean } = {},
  ) =>
    apiGet<any>(`/lakes/${lakeId}/compile/latest`, {
      ...(productId ? { product_id: productId } : {}),
      ...(opts.includeFinished ? { include_finished: true } : {}),
    }),
  // THE CALL THAT GATES `resume`. While this was product-blind, the server
  // could correctly make Product B's run resumable and the browser would still
  // count Product A's conflicts and refuse to offer the button -- so the
  // MEDIATE fix looked like it did nothing.
  openConflicts: (lakeId: string, productId?: string) =>
    apiGet<any>(
      `/lakes/${lakeId}/reconciliation`,
      productId ? { product_id: productId } : undefined,
    ),
  decideConflict: (proposalId: string, body: { decision: string; reason?: string }) =>
    apiPost<any>(`/reconciliation/${proposalId}:decide`, body),

  // ---- gate 3: Atlas review ----------------------------------------------
  /** Self-review is refused server-side; the response names each refusal. */
  verifyInLake: (
    lakeId: string,
    body: { concept_ids: string[]; note?: string },
  ) => apiPost<any>(`/lakes/${lakeId}/concepts:verify`, body),
  /** The response says whether the edit changed the meaning. */
  editConcept: (
    lakeId: string,
    conceptId: string,
    body: { title?: string; description?: string; body_md?: string },
  ) => apiPatch<any>(`/lakes/${lakeId}/concepts/${conceptId}`, body),

  /**
   * Which sources this product compiles its own meaning layer from.
   *
   * The complete set, not a delta — sending `[]` is a deliberate reset to
   * "no opinion, read everything", which is what a product with no bindings
   * already does.
   */
  setProductSources: (productId: string, body: { connection_ids: string[]; reason?: string }) =>
    apiPut<any>(`/products/${productId}/sources`, body),

  /**
   * The same choice at LAKE scope. Products inside the lake inherit it unless
   * they have chosen for themselves; resolution is product → lake → workspace.
   */
  setLakeSources: (lakeId: string, body: { connection_ids: string[]; reason?: string }) =>
    apiPut<any>(`/lakes/${lakeId}/sources`, body),

  // ---- gate 4: the Dev release ------------------------------------------
  compileDevPackFor: (productId: string) =>
    apiPost<any>(`/products/${productId}/dev-pack:compile`),
  readinessFor: (productId: string) => apiGet<any>(`/products/${productId}/readiness`),
  /** Blocking checks cannot be acknowledged away — only advisories appear here. */
  devPublishProduct: (productId: string, body: { reason: string; acknowledged?: string[] }) =>
    apiPost<any>(`/products/${productId}:dev-publish`, body),

  // ---- ONE approval for the whole Atlas ---------------------------------
  /**
   * What a single approval would settle, and what would refuse it.
   *
   * `questions_outstanding` counts on the SAME predicate `unify` blocks on, so
   * the button cannot promise an approval the server will refuse.
   */
  atlasApprovalStatus: (productId: string) =>
    apiGet<any>(`/products/${productId}/atlas:approval-status`),
  /**
   * Settle every open question at its recommended answer, apply, compile and
   * publish to Dev -- as one act, under one reason.
   *
   * Replaces four separate gates that were four decisions asked of the same
   * person about the same work in the same sitting. Blocking readiness
   * failures still refuse; advisories are acknowledged by the approver.
   */
  approveAtlas: (productId: string, body: { reason: string }) =>
    apiPost<any>(`/products/${productId}/atlas:approve`, body),

  // ---- Dev -> Test -> Prod ----------------------------------------------
  /** Cuts the FIRST version row. Dev has none, by design. */
  freezeCandidate: (productId: string, body: { reason: string }) =>
    apiPost<any>(`/products/${productId}/versions:freeze`, body),
  /**
   * UAT -> Prod.
   *
   * Four eyes is the default: the server compares the freezer against the
   * promoter. When they are the same person it no longer refuses -- it records
   * `self_approved` on the version and says so in the response -- so a single
   * operator can ship without the row losing how it was approved.
   */
  /** Stop a product serving, without revoking a grant or moving a version.
   *
   *  Reversible by `startProduct`. The only stop available before this was
   *  revoking every grant, which is one-way — each consumer would need
   *  re-issuing and re-approving to come back. */
  stopVersion: (versionId: string, body: { reason: string }) =>
    apiPost<any>(`/versions/${versionId}:stop`, body),
  startVersion: (versionId: string) =>
    apiPost<any>(`/versions/${versionId}:start`, {}),
  /** A Creator asks for Prod. Somebody else decides it — the request lands in
   *  their My Work under Release approvals. */
  requestProd: (versionId: string, body: { reason: string }) =>
    apiPost<any>(`/versions/${versionId}:request-prod`, body),
  promoteVersion: (versionId: string, body: { reason: string }) =>
    apiPost<any>(`/versions/${versionId}:promote`, body),
  rollbackProduct: (productId: string, body: { to_version_id: string; reason: string }) =>
    apiPost<any>(`/products/${productId}:rollback`, body),
  versionsFor: (productId: string) => apiGet<any>(`/products/${productId}/versions`),

  // ---- the release gate: Test -> UAT ------------------------------------
  //
  // Gate 1 used to sit on the Atlas, approving concepts into Dev. It moved
  // here, because Dev keeps moving: an approval given over Dev goes stale the
  // moment somebody edits it again, and what actually reaches a consumer is
  // the frozen candidate. So the review happens once, over the artefact that
  // is promoted.
  /**
   * Ask for a frozen candidate to be approved into UAT. **The maker's half.**
   *
   * Guarded by `release.request`, which a Creator holds. Somebody who already
   * holds the approval capability is approved on the spot instead — the
   * response says which happened via `approved`.
   */
  submitVersionForUat: (versionId: string, body: { reason: string }) =>
    apiPost<any>(`/versions/${versionId}:submit`, body),
  /** The My Work queue: every candidate this admin may decide. */
  releaseRequests: (status: string = 'pending') =>
    apiGet<any>(`/release/requests?status=${encodeURIComponent(status)}`),

  /**
   * The bell. `unread` is counted UNCAPPED while the list is capped at 50, so
   * the dot and the panel can legitimately disagree — the dot is the truth
   * about how much is waiting.
   */
  notifications: () => apiGet<{
    notifications: {
      id: string
      kind: string
      subject_type: string
      subject_id: string
      title: string
      link: string | null
      created_at: string | null
      read_at: string | null
    }[]
    unread: number
  }>('/notifications'),
  /** Dismiss means READ, not deleted — the row stays for the record. */
  dismissNotification: (id: string) => apiPost(`/notifications/${id}:dismiss`),
  dismissAllNotifications: () => apiPost('/notifications:dismiss-all'),
  /**
   * Decide a candidate. `reason` is mandatory on BOTH — a rejection without one
   * sends the maker back with nothing to act on.
   *
   * Refused with `MAKER_IS_NOT_CHECKER` when the decider is the submitter;
   * that is compared as identities, not permissions, so no role grant satisfies
   * it.
   */
  decideRelease: (
    requestId: string,
    approve: boolean,
    reason: string,
    attachments?: File[],
  ) => {
    // MULTIPART, because a decision carries proof. Same shape as
    // `decideModelRequest` — one form for every approval that takes evidence,
    // so the two gates cannot drift on what counts as one.
    const form = new FormData()
    form.append('reason', reason)
    for (const f of attachments ?? []) form.append('attachments', f, f.name)
    // `request` detects FormData and leaves Content-Type unset so the browser
    // owns the multipart boundary — setting it by hand omits the boundary and
    // the server cannot parse the body at all.
    return request<any>(
      'POST',
      `/release/requests/${requestId}:${approve ? 'approve' : 'reject'}`,
      { body: form, timeoutMs: 120_000 },
    )
  },

  // ---- sharing a product over MCP ----------------------------------------
  //
  // Reached from the product's own row on Operations. Not a second way to mint
  // a credential: the same service account, the same grant, the same
  // maker/checker rule as the Consumers page — one round trip instead of four.
  /**
   * Mint a credential and grant it this product. **Returns the secret once.**
   *
   * The response also carries `connection`, the copy-paste block for every
   * transport, generated by the same function the consumer-facing
   * `/client-config` uses — so the two cannot drift into describing different
   * endpoints.
   */
  createShare: (
    productId: string,
    body: {
      name?: string
      stage: 'uat' | 'prod'
      scopes?: string[]
      quota_per_day?: number | null
      qps_cap?: number | null
      ttl_days?: number | null
      /** No expiry: the credential works until it is revoked. */
      never_expires?: boolean
    },
  ) => apiPost<any>(`/products/${productId}/shares`, body),
  /** Shares of one product. `stage` narrows to the tab the dialog opened from. */
  shares: (productId: string, stage?: string) =>
    apiGet<any>(`/products/${productId}/shares${stage ? `?stage=${stage}` : ''}`),
  /** Every share in the org — the Governance view, read-only. */
  allShares: () => apiGet<any>('/shares'),
  /** The endpoint and snippets again — never the secret, which is unrecoverable. */
  shareConnection: (productId: string, shareId: string) =>
    apiGet<any>(`/products/${productId}/shares/${shareId}/connection`),
  revokeShare: (shareId: string) => apiPost<any>(`/shares/${shareId}:revoke`, {}),
  /** A new expiry counted from now, or none. The same client id and secret keep working. */
  renewShare: (shareId: string, body: { ttl_days?: number; never_expires?: boolean }) =>
    apiPost<any>(`/shares/${shareId}:renew`, body),

  // ---- share + playground ------------------------------------------------
  consumersFor: (productId: string) => apiGet<any>(`/products/${productId}/consumers`),
  issueGrant: (
    productId: string,
    body: {
      consumer_name: string
      kind?: string
      masked_fields?: string[]
      stage?: string
      expires_in_days?: number
    },
  ) => apiPost<any>(`/products/${productId}/grants`, body),
  /** `as_consumer_id` is REQUIRED — the schema refuses a run with no grant. */
  /** Ask through a consumer's grant.
   *
   *  Its own timeout, because 30 seconds is under this call's normal working
   *  time and not a fault: one governed ask does retrieval over the graph, up
   *  to three planner calls (the main plan, one per source when a question
   *  spans two databases, plus a re-plan when a filter value turns out not to
   *  exist), validated SQL against each source, and one synthesis. Measured
   *  runs land at 19-28 seconds, so the default cut off real answers mid-flight
   *  and reported TRANSPORT.TIMEOUT — which reads as a broken product rather
   *  than a slow question.
   *
   *  Ten minutes, not three. The timeout is not a performance budget: it is
   *  the point at which the client stops believing an answer is still coming,
   *  and cutting off work the server is still doing wastes the whole run
   *  rather than saving anything. A hard question across two databases with a
   *  re-plan can legitimately take minutes; a genuinely wedged request is
   *  caught by the run failing, not by a stopwatch. */
  askAsConsumer: (
    productId: string,
    body: {
      question: string
      as_consumer_id: string
      /** Which version to answer as. Optional; defaults to current Prod.
       *
       *  F12: that default used to be the only behaviour, so "check what UAT
       *  will serve before promoting" could not be asked. */
      /** The version to answer as. `null` is an explicit request for Dev --
       *  omitting the key instead falls through to the grant's own pin. */
      as_version_id?: string | null
      depth?: number
      /** Which conversation this question belongs to. Optional — a question
       *  asked without one is still recorded, exactly as every run was before
       *  sessions existed. */
      session_id?: string
    },
  ) => apiPost<any>(`/products/${productId}/playground:ask`, body, {
    timeoutMs: 600_000,
  }),

  // ---- playground sessions ------------------------------------------------
  /** This product's conversations, most recently used first. */
  playgroundSessions: (productId: string) =>
    apiGet<any>(`/products/${productId}/playground/sessions`),
  playgroundNewSession: (productId: string, body: { title?: string } = {}) =>
    apiPost<any>(`/products/${productId}/playground/sessions`, body),
  playgroundRenameSession: (sessionId: string, body: { title: string }) =>
    apiPatch<any>(`/playground/sessions/${sessionId}`, body),
  playgroundDeleteSession: (sessionId: string) =>
    apiDelete<any>(`/playground/sessions/${sessionId}`),
  /** The transcript, oldest first — the order a conversation is read in. */
  playgroundSessionRuns: (sessionId: string) =>
    apiGet<any>(`/playground/sessions/${sessionId}/runs`),
  /** An unrestricted, dev-stage, one-day consumer for testing your own product.
   *  Not a way around grants: it is pinned to `dev` so it can never read a
   *  published version, needs `grant.manage` you already hold, and is ledgered. */
  playgroundSandbox: (productId: string) =>
    apiPost<{
      consumer_id: string
      grant_id: string
      scopes: string[]
      expires_at: string
      note: string
    }>(`/products/${productId}/playground:sandbox`, {}),

  playgroundRuns: (productId: string) => apiGet<any>(`/products/${productId}/playground/runs`),

  // ---- My Work: the verbs the queue was missing ---------------------------
  /** Claim, don't assign. The first eligible reviewer to claim owns it. */
  claimItem: (itemId: string) => apiPost<any>(`/work/items/${itemId}:claim`),
  /** Put it back. Without this, people resolve items they should not. */
  releaseItem: (itemId: string) => apiPost<any>(`/work/items/${itemId}:release`),
  /** Settle it, recording WHAT was decided — into the ledger, not just the row. */
  resolveItem: (itemId: string, resolution: string) =>
    apiPost<any>(`/work/items/${itemId}:resolve`, { resolution }),
  /** What I may do, where, and why a control is unavailable. */
  myAccess: () => apiGet<any>('/work/my-access'),
  /** Assets with no accountable human. */
  handover: () => apiGet<any>('/work/handover'),

  /**
   * Lineage (`mode: 'lineage'`) or the ER view (`mode: 'er'`).
   *
   * Derived on read. There is no stored lineage table, because a second copy
   * of the truth goes stale the first time somebody re-runs EXTRACT — and it
   * goes stale silently.
   */
  lineage: (
    lakeId: string,
    p: { mode?: 'lineage' | 'er' | 'columns'; root_id?: string; product_id?: string; depth?: number } = {},
  ) => apiGet<any>(`/lakes/${lakeId}/lineage`, p as any),

  // ---- AI-assisted authoring: drafted by a machine, decided by a human ----
  /**
   * Draft descriptions, leads, tags and query patterns for source tables.
   * Capped server-side at 40 per run because drafting costs tokens. Pass
   * `use_model: false` for a pass that is free, deterministic and still
   * produces every field except the sentence.
   */
  draftDescriptions: (
    lakeId: string,
    body: {
      limit?: number
      use_model?: boolean
      only_missing?: boolean
      /** House context — what business this is, and what its words mean. */
      instruction?: string
    } = {},
  ) => apiPost<any>(`/lakes/${lakeId}/authoring/draft`, body),
  /** How many assets a scope matches and what it costs — BEFORE spending it. */
  enrichPreview: (
    lakeId: string,
    body: { scope?: 'all' | 'top_25' | 'top_50'; only_missing?: boolean; product_id?: string } = {},
  ) => apiPost<any>(`/lakes/${lakeId}/authoring/preview`, body),
  /**
   * The Model Fabric — which models a compile scope is built with.
   *
   * Returns the whole resolution ladder, not just the binding: a slot can
   * answer from this scope, from the organisation's default, or from nothing
   * at all, and only the first is reproducible.
   */
  scopeModels: (lakeId: string, productId?: string) =>
    apiGet<any>(`/lakes/${lakeId}/models`, productId ? { product_id: productId } : {}),
  setScopeModels: (
    lakeId: string,
    body: {
      reasoning_model_key?: string
      embedding_model_key?: string
      per_slot?: Record<string, string>
      reason?: string
    },
    productId?: string,
  ) =>
    apiPut<any>(
      `/lakes/${lakeId}/models${productId ? `?product_id=${productId}` : ''}`,
      body,
    ),
  clearScopeModel: (lakeId: string, slotKey: string, productId?: string) =>
    apiDelete<any>(
      `/lakes/${lakeId}/models/${encodeURIComponent(slotKey)}` +
        (productId ? `?product_id=${productId}` : ''),
    ),
  /** The queue, plus the accept rate that governs the 50% kill switch. */
  authoringAssists: (lakeId: string, undecidedOnly = true, productId?: string) =>
    apiGet<any>(`/lakes/${lakeId}/authoring/assists`, {
      undecided_only: undecidedOnly,
      ...(productId ? { product_id: productId } : {}),
    }),
  /** Accept, edit or reject. Accept and edit write a new concept revision. */
  decideAssist: (
    eventId: string,
    body: { outcome: 'accepted' | 'edited' | 'rejected'; description?: string },
  ) => apiPost<any>(`/authoring/assists/${eventId}`, body),
  /** A whole review pass in one call — accepts, edits and rejects together.
   *  Each outcome is still recorded per row, so the accept rate stays honest. */
  decideAssists: (
    decisions: Array<{
      event_id: string
      outcome: 'accepted' | 'edited' | 'rejected'
      description?: string
    }>,
  ) => apiPost<any>(`/authoring/assists:decide`, { decisions }),

  // ---- the steward surfaces inside a lake --------------------------------
  /** Seven metrics, each drilling through to the concepts that failed it. */
  scorecards: (lakeId: string, productId?: string) =>
    apiGet<any>(`/lakes/${lakeId}/scorecards`, productId ? { product_id: productId } : {}),
  bulkHistory: (lakeId: string) => apiGet<any>(`/lakes/${lakeId}/bulk`),
  /** Mandatory. The database itself refuses an apply with no preview. */
  bulkPreview: (
    lakeId: string,
    body: {
      op: string
      selector: Record<string, any>
      params: Record<string, any>
      /** Which layer to sweep. Stamped into the stored selector so apply
       *  reproduces exactly what preview displayed. */
      product_id?: string
    },
  ) => apiPost<any>(`/lakes/${lakeId}/bulk:preview`, body),
  /** Refused if the preview is older than 10 minutes — the lake moves. */
  bulkApply: (lakeId: string, body: { operation_id: string; reason: string }) =>
    apiPost<any>(`/lakes/${lakeId}/bulk:apply`, body, { timeoutMs: BULK_WRITE_TIMEOUT_MS }),
  /** Two clocks, genuinely independent. Read-only, and the server says so. */
  timeTravel: (lakeId: string, p: { recorded_at?: string; valid_at?: string } = {}) =>
    apiGet<any>(`/lakes/${lakeId}/time-travel`, p as any),

  // ---- document upload -----------------------------------------------------
  /** The caps, so the panel can state them BEFORE somebody hits one. */
  uploadLimits: () => apiGet<any>('/connections/upload-limits'),
  /**
   * Send documents; the server names the folder and returns it. The client
   * never supplies any part of the destination — an endpoint taking a file
   * AND a path is an arbitrary write primitive.
   */
  /**
   * Upload documents to the staging folder a Files connection reads.
   *
   * `batch` ADDS to the folder a previous call created. Without it every call
   * minted a new folder and the connection was repointed at the newest — so
   * uploading three files one at a time produced a connection that could see
   * one of them.
   */
  uploadDocuments: async (files: File[], batch?: string) => {
    const form = new FormData()
    for (const f of files) form.append('files', f, f.name)
    if (batch) form.append('batch', batch)
    // `request` already detects FormData and leaves Content-Type unset so the
    // browser can own the multipart boundary — setting it by hand omits the
    // boundary and the server cannot parse the body at all.
    return request<any>('POST', '/connections/uploads', {
      body: form,
      // Uploads are not a 30-second operation on a slow link.
      timeoutMs: 120_000,
    })
  },

  // ---- Context Authoring & Resolution --------------------------------------
  //
  // Authoring is slow by nature — nine agents reading policy documents — and
  // the 30s default would abandon a run that is working. The server returns
  // its narration with the result, so the page can replay what happened rather
  // than show a spinner that explains nothing.
  authorContext: (
    productId: string,
    body: { root_path: string; agents?: string[]; files?: string[] },
  ) =>
    apiPost<any>(`/products/${productId}/context:author`, body, {
      timeoutMs: 600_000,
    }),

  /** Start a run and get its id back at once. The Studio uses this: nine
   *  readers over a folder is a minute or more, and a browser holding one
   *  request for a minute cannot show the orchestration while it happens. */
  startContextAuthoring: (
    productId: string,
    body: { root_path: string; agents?: string[]; files?: string[] },
  ) =>
    apiPost<any>(`/products/${productId}/context:author`, { ...body, background: true }),

  /** What has happened in a run since phase `after`. Polled while it runs, and
   *  read once on mount — which is what makes the Studio survive a tab switch. */
  contextRunProgress: (productId: string, runId: string, after = 0) =>
    apiGet<any>(`/products/${productId}/context/runs/${runId}/progress?after=${after}`),

  /** Write every approved artifact into the repository and the graph, then
   *  recompile so the Atlas shows it. Backgrounded for the same reason. */
  /** What the converter can read, so the picker never offers less than it. */
  acceptedUploads: () =>
    apiGet<{ extensions: string[]; max_bytes: number; max_bytes_total: number }>(
      '/connections/uploads/accepted',
    ),

  // ---- Product Pulse ----------------------------------------------------
  //
  // One GET for the whole screen: policy, the run in flight and the history.
  // Three round trips to render one panel is how a status page ends up showing
  // a policy from one moment and a run from another.
  productPulse: (productId: string) =>
    apiGet<any>(`/products/${productId}/pulse`),

  setProductPulse: (productId: string, body: Record<string, unknown>) =>
    apiPut<any>(`/products/${productId}/pulse`, body),

  runProductPulse: (productId: string) =>
    apiPost<any>(`/products/${productId}/pulse:run`, {}),

  productPulseRun: (productId: string, runId: string) =>
    apiGet<any>(`/products/${productId}/pulse/runs/${runId}`),

  /** Carry a blocked refresh on, once its identity questions are answered. */
  resumeProductPulse: (productId: string, runId: string) =>
    apiPost<any>(`/products/${productId}/pulse/runs/${runId}:resume`, {}),

  /** The one human decision: publish everything this refresh produced. */
  approveProductPulse: (productId: string, runId: string, note?: string) =>
    apiPost<any>(`/products/${productId}/pulse/runs/${runId}:approve`, { note }),

  /** Keep serving the bundle that is serving now. Not an undo — see the API. */
  rejectProductPulse: (productId: string, runId: string, note?: string) =>
    apiPost<any>(`/products/${productId}/pulse/runs/${runId}:reject`, { note }),

  /** The fleet view: which products need somebody, across every lake. */
  /** What each row said before, and what it says now — read through policy. */
  productPulseDeltas: (
    productId: string,
    q: { entity?: string; row_key?: string; op?: string; limit?: number; as_role?: string } = {},
  ) => {
    const p = new URLSearchParams()
    Object.entries(q).forEach(([k, v]) => {
      if (v !== undefined && v !== null && v !== '') p.set(k, String(v))
    })
    const qs = p.toString()
    return apiGet<any>(`/products/${productId}/pulse/deltas${qs ? `?${qs}` : ''}`)
  },

  /** Per source, what its rows are captured by — and what they could be. */
  productPulseCapture: (productId: string) =>
    apiGet<any>(`/products/${productId}/pulse/capture`),

  /** A steward's capture decision for one entity. Discovery proposes. */
  declareCapture: (
    connectionId: string, objectId: string,
    body: { mode: string; cursor_column?: string | null; key_column?: string | null },
  ) => apiPut<any>(`/connections/${connectionId}/objects/${objectId}/capture`, body),

  /** Open-ended conversation with Autopilot, grounded in real lake state.
   *
   * `AutopilotPanel` has called this since 880a42c1 and the method was never
   * added, so `npx tsc` failed for everyone on a panel that could not compile.
   * The route exists — `POST /autopilot/chat`, taking exactly these three
   * fields — so this only reconnects a call to the endpoint it already names.
   */
  autopilotChat: (body: { question: string; lake_id?: string; thread_id?: string }) =>
    apiPost<any>('/autopilot/chat', body),

  pulseFleet: () => apiGet<any>('/pulse/products'),

  /** Close every live context artifact on a product, so authoring can start
   *  over. Closes on record time — it does not delete, and it does not touch
   *  the concepts a previous run published. */
  clearContext: (productId: string) =>
    apiPost<{ cleared: number }>(`/products/${productId}/context:clear`, {}),

  syncContext: (productId: string, body: { deterministic?: boolean } = {}) =>
    apiPost<any>(`/products/${productId}/context:sync`, { ...body, background: true }),

  contextArtifacts: (productId: string, state = 'proposed,approved') =>
    apiGet<any>(`/products/${productId}/context/artifacts?state=${encodeURIComponent(state)}`),

  latestContextRun: (productId: string) =>
    apiGet<any>(`/products/${productId}/context/runs/latest`),

  decideContextArtifact: (artifactId: string, body: { state: string; reason?: string }) =>
    apiPost<any>(`/context/artifacts/${artifactId}:decide`, body),

  bindableConcepts: (productId: string) =>
    apiGet<any>(`/products/${productId}/context/bindable`),

  /** Point one mention at a concept. Not fuzzy-matched on ingest: a policy
   *  bound to the WRONG concept is enforced and refuses the wrong people
   *  quietly, where an unbound one announces itself and cannot be approved. */
  bindContextArtifact: (
    artifactId: string,
    body: { mention: string; concept_id: string | null },
  ) => apiPost<any>(`/context/artifacts/${artifactId}:bind`, body),

  /** A DRY RUN. Fetches nothing — the only safe way to test an access policy. */
  resolveContext: (
    productId: string,
    body: { actor: Record<string, unknown>; question?: string; subjects?: string[]; attribute?: string },
  ) => apiPost<any>(`/products/${productId}/context:resolve`, body),

  // ---- the catalogue shelves ----------------------------------------------
  /** Counts for every shelf, so the hub can be a real index rather than a table. */
  catalogueHub: () => apiGet<any>('/catalogue/hub'),
  /** The MCP endpoints this org exposes, and the grants that actually reach them. */
  catalogueMcp: () => apiGet<any>('/catalogue/mcp'),
  /**
   * The INBOUND registry — external MCP servers this product may consume.
   *
   * The opposite direction from `catalogueMcp`, which lists the endpoints Helix
   * EXPOSES. Two directions under one page name is how a steward comes to read
   * a context product as an external dependency, so the two calls are named for
   * what they return rather than for the page that shows them.
   */
  consumedMcpServers: () => apiGet<any>('/catalogue/mcp-servers'),
  consumedMcpTools: (serverId: string) =>
    apiGet<any>(`/catalogue/mcp-servers/${serverId}/tools`),
  /**
   * Register an external MCP server onto the shared catalogue, from Helix.
   *
   * The row is written by the platform mcp-service, which owns the shelf and
   * the vault. `also_agentfabric` is off by default: a server reachable from one
   * product's network is not automatically reachable from the other's.
   */
  registerConsumedMcpServer: (body: {
    server_name: string
    url: string
    transport?: 'streamable_http' | 'sse' | 'stdio'
    description?: string
    headers?: Record<string, string>
    auth?: Record<string, string>
    also_agentfabric?: boolean
  }) => apiPost<any>('/catalogue/mcp-servers', body),
  /** The config block a consuming team pastes in. Never returns a token. */
  mcpClientConfig: (productId: string) =>
    apiGet<any>(`/catalogue/mcp/${productId}/client-config`),
  /** The deterministic arithmetic a model is never allowed to perform itself. */
  referenceTools: () => apiGet<any>('/catalogue/reference-tools'),
  /** Expertise as a governed asset, across every lake. */
  catalogueSkills: () => apiGet<any>('/catalogue/skills'),
  /** Finished products other teams published. Nobody joins anybody's workspace. */
  catalogueExchange: () => apiGet<any>('/catalogue/exchange'),

  // ---- the structured editors --------------------------------------------
  /**
   * The form definition AND the current values, in one call. Two calls would
   * flash an empty form before the values land, which on a governance surface
   * reads as "there was nothing here".
   */
  conceptEditor: (lakeId: string, conceptId: string) =>
    apiGet<any>(`/lakes/${lakeId}/concepts/${conceptId}/editor`),
  /**
   * A document's passages — the evidence layer, in reading order.
   *
   * Separate from `conceptEditor` on purpose: a 400-page policy has hundreds of
   * passages, and making the editor wait for them would delay the form for a
   * panel most people never scroll to.
   */
  conceptPassages: (lakeId: string, conceptId: string) =>
    apiGet<any>(`/lakes/${lakeId}/concepts/${conceptId}/passages`),

  /**
   * ONE passage, by the id a proposal cites.
   *
   * Every proposal the engine makes cites passage ids, and the only way to read
   * one was to fetch its whole document and search the array. So a reviewer
   * either navigated away from the queue — losing their place and their
   * filters — or accepted the claim without reading the sentence behind it.
   * The second is what actually happens, because it is one click cheaper.
   *
   * `productId` is required for the overlay: a citation is a URL a curious
   * reviewer can edit, and without it this would resolve any passage in the
   * lake from any product.
   */
  passage: (lakeId: string, passageId: string, productId?: string) =>
    apiGet<any>(
      `/lakes/${lakeId}/passages/${passageId}` +
        (productId ? `?product_id=${productId}` : ''),
    ),
  /**
   * How much of a lake can be found by meaning rather than keyword.
   *
   * Surfaced because an empty vector index is otherwise invisible: retrieval
   * keeps working and keeps citing while quietly answering from keyword
   * matching alone.
   */
  indexCoverage: (lakeId: string) => apiGet<any>(`/lakes/${lakeId}/index/coverage`),
  /** Embed everything in the lake that has no vector yet. Re-running is free. */
  /**
   * Embed the lake. Synchronous by design — it reports what it wrote — but it
   * is a provider round trip per batch over every concept AND passage, so the
   * 30s default was timing out mid-run on a real corpus and reporting
   * "the API did not answer in time" for work that was actually succeeding.
   */
  runIndexEmbed: (lakeId: string, productId?: string) =>
    apiPost<any>(`/lakes/${lakeId}/index:embed`, {}, {
      timeoutMs: 300_000,
      // QUERY, not body: the route declares its scalars as query parameters
      // (`limit: int = 2000`), so a body field would be accepted by the
      // transport and then quietly ignored by the handler.
      ...(productId ? { params: { product_id: productId } } : {}),
    }),
  /**
   * The one write path for every editor, so "changing meaning resets
   * certification" holds for a formula exactly as it holds for a definition.
   */
  saveConcept: (
    lakeId: string,
    conceptId: string,
    body: { title?: string; values?: Record<string, any>; body_md?: string },
  ) => apiPatch<any>(`/lakes/${lakeId}/concepts/${conceptId}/editor`, body),
  /** Author a concept the sources cannot produce — a rule, a metric, a term. */
  createConcept: (
    lakeId: string,
    body: {
      node_type: string
      title: string
      description?: string
      namespace?: string
      product_id?: string
      values?: Record<string, any>
    },
  ) => apiPost<any>(`/lakes/${lakeId}/concepts`, body),
  /** What the formula builder autocompletes over. A column not here cannot be typed. */
  groundedColumns: (lakeId: string, conceptId: string) =>
    apiGet<any>(`/lakes/${lakeId}/concepts/${conceptId}/grounded-columns`),
  /** Run the formula against the source BEFORE saving. Read-only, bounded, ledgered. */
  previewMetric: (
    lakeId: string,
    body: { connection_id: string; table: string; expression: string; where?: string },
  ) => apiPost<any>(`/lakes/${lakeId}/metrics:preview`, body),

  // ---- the product layer -------------------------------------------------
  /**
   * A product's own cockpit data. Distinct from `lakeOverview` in the one way
   * that matters: counts split into **owned** and **inherited**, because a
   * product is an overlay on the lake and not a copy of it.
   */
  productOverview: (productId: string) => apiGet<any>(`/products/${productId}/overview`),
  /**
   * The resolved Atlas — the product's own concepts laid over the lake-shared
   * ones, product winning on the same path. Each row carries `layer` and
   * `overrides_lake` so the UI can show WHERE a definition came from rather
   * than presenting one flat list that hides the inheritance.
   */
  /**
   * Build this Context Product — ONE call replacing the seven the browser used
   * to orchestrate, and the poll loop whose 240 x 2.5s ceiling was a hard
   * ten-minute wall on the whole build.
   *
   * Returns a job id. The work is on a job row, so closing the tab no longer
   * ends it, and a failed stage now fails the build instead of being swallowed.
   */
  buildProduct: (productId: string) =>
    apiPost<{ job_id: string; state: string; sources: number; stream: string }>(
      `/products/${productId}/build`,
      {},
    ),
  /**
   * The ontology proposals waiting on this product's layer.
   *
   * Replaces a module-level Map with a 30-minute TTL. The engine writes
   * nothing and returned its proposals in the response body, so the Ontology
   * tab either got a hand-off a refresh destroyed, or re-ran the engine and
   * received a DIFFERENT set than the one it had just been promised.
   */
  /**
   * What the last build changed about what the engine proposes.
   *
   * The backend returns a COMPUTED diff, deliberately: `app/atlas/diff.py` and
   * `models/atlas.py` both state the contract as "the frontend renders; it
   * does not diff. Two implementations drift." So this is rendered as given —
   * it is not fed to DiffView, whose props are two documents and which would
   * compute a second, competing diff in the browser.
   *
   * `available: false` carries a reason (first build, never built). An empty
   * diff and "there was nothing to compare" look identical on screen and mean
   * opposite things.
   */
  productSynthesisDiff: (productId: string) =>
    apiGet<{
      available: boolean
      why?: string
      identical?: boolean
      from_generation?: number
      to_generation?: number
      buckets?: Record<string, { added: string[]; removed: string[]; changed: string[]; unchanged: number }>
      totals?: { added: number; removed: number; changed: number }
      note?: string
    }>(`/products/${productId}/synthesis/diff`),
  /** The live pack, or -- when there is no OPEN one -- what was accepted.
   *  `read_live_pack` filters `state = 'proposed'`, so an accepted pack
   *  vanishes from `pack`; without `accepted` the caller cannot tell that
   *  apart from never having built one. */
  productSynthesis: (productId: string) =>
    apiGet<{
      pack: any | null
      accepted?: {
        generation: number
        reviewed_at: string | null
        entities: number
        relationships: number
        metrics: number
        glossary: number
        rules: number
      }
    }>(`/products/${productId}/synthesis`),
  productConcepts: (productId: string, p?: Record<string, any>) =>
    apiGet<any>(`/products/${productId}/concepts`, p),
  /** Typed edges as subject - predicate - object, read from the rows rather
   *  than from the compiled projection, so an edit made a minute ago is here. */
  /** State a relationship by hand. The verb must already be sanctioned — a new
   *  one is proposed by a build and approved once, never minted from an edit. */
  upsertProductRelationship: (productId: string, body: Record<string, any>) =>
    apiPut<any>(`/products/${productId}/relationships`, body),
  /** Close one. The row survives and its validity ends. */
  retireProductRelationship: (productId: string, body: Record<string, any>) =>
    apiPost<any>(`/products/${productId}/relationships:retire`, body),
  productRelationships: (productId: string, p?: Record<string, any>) =>
    apiGet<any>(`/products/${productId}/relationships`, p),

  /** Create or replace one concept in THIS product's layer.
   *
   *  One verb for create and update: `write_concept` is create-or-supersede,
   *  identity is the `path`, and an unchanged hash is a no-op. Two calls would
   *  have meant the caller guessing which applies. */
  upsertProductConcept: (
    productId: string,
    body: {
      path: string
      node_type: string
      title?: string
      description?: string
      body_md?: string
      lifecycle?: string
      sensitivity?: string
    },
  ) => apiPut<any>(`/products/${productId}/concepts`, body),

  /** Withdraw a concept. Retire, not delete — record time depends on the row
   *  surviving, and a retired metric also loses its sanctioned computation. */
  retireProductConcept: (productId: string, conceptId: string) =>
    apiPost<any>(`/products/${productId}/concepts/${conceptId}:retire`, {}),

  /** Has this product's meaning moved since its last build? */
  ontologySyncStatus: (productId: string) =>
    apiGet<any>(`/products/${productId}/ontology/sync-status`),

  /** Bring the CHANGED rows back into agreement. Not a rebuild: it reads no
   *  source and re-runs no extraction — see app/graph/resync.py. Generous
   *  timeout because re-embedding a large edit is the slow part. */
  ontologyResync: (productId: string) =>
    apiPost<any>(`/products/${productId}/ontology:resync`, {}, { timeoutMs: 300_000 }),
  /** Re-serialise a scope's projection from concepts already committed.
   *  Seconds, and reads no sources — the recovery path for a projection that
   *  was never rendered because the compile paused at MEDIATE. */
  renderProjection: (lakeId: string, productId?: string) =>
    apiPost<any>(
      `/lakes/${lakeId}/compile:render${productId ? `?product_id=${productId}` : ''}`,
      {},
      { timeoutMs: 120_000 },
    ),
  productGraph: (productId: string, p?: Record<string, any>) =>
    apiGet<any>(`/products/${productId}/graph`, p),

  // -- the Neo4j context-graph pipeline ----------------------------------
  //
  // Propose → edit → freeze → build, in that order and enforced server-side.
  // The ontology is a SCHEMA: entity types and relationship types with the
  // tables and columns that realise them. It never carries records.

  /** The live ontology, plus what this product's sources can contribute. */
  graphOntology: (productId: string) =>
    apiGet<any>(`/products/${productId}/graph/ontology`),

  /** Derive a schema from the sources. Writes a draft, superseding any live one.
   *
   *  Slow on a large estate — it reads every table's structure once — so the
   *  timeout is generous rather than the default. */
  proposeGraphOntology: (productId: string, body: { graph_id: string }) =>
    apiPost<any>(`/products/${productId}/graph/ontology:propose`, body, {
      timeoutMs: 300_000,
    }),

  /** Save an edited ontology. THE add/modify/remove path.
   *
   *  Sent whole rather than patched: an ontology is validated as a unit — a
   *  relationship is only valid against the entity list it ships with — so a
   *  partial update would be validated against a state that exists nowhere. */
  saveGraphOntology: (
    productId: string,
    body: { graph_id: string; entities: any[]; relationships: any[] },
  ) => apiPut<any>(`/products/${productId}/graph/ontology`, body),

  freezeGraphOntology: (productId: string) =>
    apiPost<any>(`/products/${productId}/graph/ontology:freeze`, {}),
  unfreezeGraphOntology: (productId: string) =>
    apiPost<any>(`/products/${productId}/graph/ontology:unfreeze`, {}),

  /** Read documents into passages, so the ontology has evidence to be proposed
   *  from. Discovery finds the files; this is what opens them. */
  readGraphSources: (productId: string) =>
    apiPost<any>(`/products/${productId}/graph:read-sources`, {}, {
      timeoutMs: 300_000,
    }),

  /** Build the graph. Returns a job id — the work runs on the server, so
   *  closing the tab does not end it. */
  buildGraph: (
    productId: string,
    body?: {
      enrich_semantics?: boolean
      extract_records?: boolean
      include_samples?: boolean
      include_reference_data?: boolean
    },
  ) =>
    apiPost<{ job_id: string; state: string; graph_id: string; stream: string }>(
      `/products/${productId}/graph:build`,
      body ?? {},
    ),

  /** The built graph, in the shape the explorer draws. */
  graphContext: (productId: string, p?: Record<string, any>) =>
    apiGet<any>(`/products/${productId}/graph/context`, p),

  /** Ask the context graph. The sandbox for a Neo4j product.
   *
   *  Returns the CONTEXT alongside the answer — a sandbox exists to show
   *  whether the graph carries what an answer needs, and an answer with its
   *  sources hidden tests nothing. */
  // ---- graph conversations -----------------------------------------------
  /** This product's sandbox conversations, most recently used first. */
  graphChats: (productId: string) =>
    apiGet<{ chats: any[] }>(`/products/${productId}/graph/chats`),
  graphNewChat: (productId: string, body: { title?: string } = {}) =>
    apiPost<any>(`/products/${productId}/graph/chats`, body),
  graphRenameChat: (chatId: string, body: { title: string }) =>
    apiPatch<any>(`/graph/chats/${chatId}`, body),
  graphDeleteChat: (chatId: string) => apiDelete<void>(`/graph/chats/${chatId}`),
  /** The transcript, oldest first — the order a conversation is read in. */
  graphChatTurns: (chatId: string) =>
    apiGet<{ turns: any[] }>(`/graph/chats/${chatId}/turns`),

  askGraph: (
    productId: string,
    body: { question: string; limit?: number; chat_id?: string },
  ) =>
    apiPost<{
      answer: string
      grounded: boolean
      degraded?: string
      model?: string
      context: {
        graph_id: string
        terms: string[]
        entities: any[]
        sources: any[]
        joins: any[]
        records: any[]
      }
    }>(`/products/${productId}/graph:ask`, body, { timeoutMs: 180_000 }),
  /**
   * Copy an inherited concept down into this product so it can diverge.
   * The fork starts `uncertified` — a definition nobody has read yet does not
   * inherit the certificate of the one it was copied from.
   */
  forkConcept: (productId: string, conceptId: string, body?: { reason?: string }) =>
    apiPost<any>(`/products/${productId}/concepts/${conceptId}:fork`, body ?? {}),

  // ---- model catalogue ---------------------------------------------------
  catalogueProviders: () => apiGet<any>('/catalogue/providers'),
  //: What a provider currently serves. A CATALOGUE, NOT A GUARANTEE --
  //: an id can be listed and still refuse, and an id can be absent and
  //: still work (OpenRouter lists 388 chat models and no embedding
  //: models, while its `/embeddings` serves them). So the caller offers
  //: these as suggestions beside a field somebody can still type into.
  catalogueProviderModels: (provider: string, freeOnly = false) =>
    apiGet<{ models: string[]; free_count?: number; total?: number; note?: string }>(
      `/catalogue/providers/${provider}/models?free_only=${freeOnly}`),
  catalogueModels: () => apiGet<any>('/catalogue/models'),
  /** The key goes to the vault and is never returned by any endpoint. */
  registerModel: (body: {
    name: string
    provider: string
    model_name: string
    base_url?: string
    api_key?: string
    /**
     * Which sub-products this model is offered to.
     *
     * The registry is shared with Agent Fabric now, so registering a model and
     * offering it to a product are no longer the same act. Omitted means Helix
     * alone — the safe direction, because the reverse silently widens who may
     * send context to that provider.
     */
    products?: ('helix' | 'agentfabric')[]
    /** `llm` or `embedding`. Inferred from the model name when omitted. */
    model_type?: string
    /** The admin's door takes the same fields the Creator's request does —
     *  a model onboarded here and one approved from a request are the same
     *  row, and the tenancy applies to BOTH products because it is one row. */
    environments?: ('uat' | 'prod')[]
    visibility_scope?: 'private' | 'workspace' | 'department' | 'organization'
    temperature?: number
    max_output_tokens?: number
    rate_limit_rpm?: number
    rate_limit_tpm?: number
  }) => apiPost<any>('/catalogue/models', body),
  /**
   * Gate 5, the maker's half: a Creator ASKS for a model instead of
   * registering it. The row is created pending on the shared registry —
   * offered to no picker — and routed to a Workspace Admin or Super Admin,
   * who decides it from My Work.
   */
  requestModel: (body: {
    name: string
    provider: string
    model_name: string
    base_url?: string
    api_key?: string
    /** Defaults to BOTH products — one approval covers both pickers. */
    products?: ('helix' | 'agentfabric')[]
    environments?: ('uat' | 'prod')[]
    /** `workspace` is Helix's word; the server stores the shared column's
     *  `department`. Both spellings are accepted. */
    visibility_scope?: 'private' | 'workspace' | 'department' | 'organization'
    temperature?: number
    max_output_tokens?: number
    rate_limit_rpm?: number
    rate_limit_tpm?: number
    project: string
    reason: string
    model_type?: string
  }) => apiPost<any>('/catalogue/models:request', body),
  /** The Request form's sanity check: one real call, nothing stored. The
   *  same probe runs again inside `:request`, so a submission can never
   *  succeed with an endpoint that would not have passed this. */
  testModelConnection: (body: {
    provider: string
    model_name: string
    base_url?: string
    api_key?: string
  }) => apiPost<{ ok: boolean; detail?: string; remediation?: string }>(
    '/catalogue/models:test-connection', body),
  /** Gate 5, the checker's half — the My Work queue and its decisions. */
  modelRequests: (status: string = 'pending') =>
    apiGet<{ requests: any[]; count: number }>(
      `/catalogue/models/requests?status=${encodeURIComponent(status)}`),
  /**
   * Decide one request, with the reason and any evidence.
   *
   * MULTIPART: the decision may carry the approval mail, a screenshot or a
   * signed note, and those are files rather than JSON. The reason is
   * mandatory — the server refuses a decision with neither.
   */
  decideModelRequest: (
    id: string,
    approve: boolean,
    reason: string,
    attachments?: File[],
  ) => {
    const form = new FormData()
    form.append('reason', reason)
    for (const f of attachments ?? []) form.append('attachments', f, f.name)
    // `request` detects FormData and leaves Content-Type unset so the browser
    // owns the multipart boundary — setting it by hand omits the boundary and
    // the server cannot parse the body at all.
    return request<any>(
      'POST',
      `/catalogue/models/requests/${id}:${approve ? 'approve' : 'reject'}`,
      { body: form, timeoutMs: 120_000 },
    )
  },
  approveAllModelRequests: (note?: string) =>
    apiPost<any>('/catalogue/models/requests:approve-all', { note }),
  /**
   * Remove a registration and its stored key.
   *
   * Refused with `400` while any task slot points at it — a binding whose
   * model is gone still reads as bound while resolving to nothing.
   */
  deleteModel: (id: string) => apiDelete<any>(`/catalogue/models/${id}`),
  /**
   * Change a registration. **Only what is sent is written**, so a field left
   * out keeps its stored value — send `null` to clear one deliberately.
   *
   * `api_key` is omitted when the box is blank: an edit form cannot show the
   * stored key, so blank means "unchanged", never "remove it".
   *
   * Guarded by `model.gate` on the server — Super Admin and Workspace Admin,
   * the same pair who decide gate 5. A Creator holds `model.manage` and is
   * refused here.
   */
  updateModel: (
    id: string,
    body: {
      name?: string
      provider?: string
      model_name?: string
      base_url?: string | null
      api_key?: string
      products?: ('helix' | 'agentfabric')[]
      model_type?: string
      environments?: ('uat' | 'prod')[]
      visibility_scope?: string
      temperature?: number | null
      max_output_tokens?: number | null
      rate_limit_rpm?: number | null
      rate_limit_tpm?: number | null
      is_active?: boolean
    },
  ) => apiPatch<any>(`/catalogue/models/${id}`, body),
  testModel: (id: string) => apiPost<any>(`/catalogue/models/${id}:test`),
  // `bindSlot` is GONE, with the control that called it. A model is chosen
  // once per lake or product at Compose, and every step for that product
  // resolves it. Two screens that both decide which model answers is one
  // screen too many.

  // -- reconciliation ----------------------------------------------------
  proposals: (lakeId: string, p: { state?: string; run_id?: string } = {}) =>
    apiGet<{ proposals: ReconcileProposal[] }>(`/lakes/${lakeId}/reconcile/proposals`, p),
  /** map · keep_distinct · reject · park. A reason is mandatory on every one. */
  /** Answer an identity question in your own words. The model maps the
   *  sentence onto one of the seven decisions and may answer `unclear`, which
   *  parks it; your exact words are stored either way, beside the reading. */
  /** Read the VALUES in every source and propose the columns that match.
   *
   *  A durable job, not a call that blocks: reading a column is a network
   *  round trip, so an estate takes a minute or two. It narrates each table
   *  as it goes — poll `jobEventsPolled` and read `ev.job.state`. */
  discoverCrossSourceKeys: (productId: string) =>
    apiPost<{
      job_id: string
      state: string
      stream: string
      already_running?: boolean
    }>(`/products/${productId}/reconcile:discover`, {}),

  answerProposal: (
    proposalId: string,
    body: { answer: string; question?: string; surface?: string },
  ) =>
    apiPost<{
      decision_id: string
      action: string
      why: string
      interpreted: boolean
    }>(`/reconciliation/${proposalId}:answer`, body),

  decideProposal: (
    lakeId: string,
    proposalId: string,
    body: { action: MediationAction; reason: string; canonical_name?: string },
  ) => apiPost<ReconcileProposal>(`/lakes/${lakeId}/reconcile/proposals/${proposalId}:decide`, body),
  setAuthoritative: (lakeId: string, proposalId: string, connectionId: string) =>
    apiPost(`/lakes/${lakeId}/reconcile/proposals/${proposalId}:set-authoritative`, {
      connection_id: connectionId,
    }),
  unmatched: (lakeId: string) => apiGet(`/lakes/${lakeId}/reconcile/unmatched`),

  // -- work --------------------------------------------------------------
  inbox: (p: { lake_id?: string; state?: string } = {}) => apiGet('/work/inbox', p),
  claim: (itemId: string) => apiPost(`/work/inbox/${itemId}:claim`),
  atlasQueue: (p: { lake_id?: string; state?: string } = {}) => apiGet('/atlas/queue', p),
  atlasProposals: (p: { lake_id?: string; state?: string } = {}) => apiGet('/atlas/proposals', p),
  atlasProposal: (id: string) => apiGet(`/atlas/proposals/${id}`),
  createProposal: (body: { lake_id: string; changes: unknown[]; reason?: string }) =>
    apiPost('/atlas/proposals', body),
  approveProposal: (id: string, reason: string) =>
    apiPost(`/atlas/proposals/${id}:approve`, { reason }),
  rejectProposal: (id: string, reason: string) =>
    apiPost(`/atlas/proposals/${id}:reject`, { reason }),

  // -- products ----------------------------------------------------------
  /** The Operations list view — every product with its lake and versions. */
  products: () => apiGet('/operations/products'),
  // `productList` is GONE. It pointed at `GET /products`, which is not a route
  // -- products are listed by `/operations/products` above, or per lake. It had
  // never been called, so the 404 was waiting for whoever called it first, and
  // a method that always fails is worse than a missing one: it reads as the
  // supported way to do the thing.
  product: (id: string) => apiGet<Product>(`/products/${id}`),
  // A product is created INSIDE a lake, so the lake is in the path rather than
  // the body — the hierarchy is the route, not a foreign key the caller supplies.
  createProduct: (body: Partial<Product> & { lake_id: string; name: string }) => {
    const { lake_id, ...rest } = body
    return apiPost<Product>(`/lakes/${lake_id}/products`, rest)
  },
  updateProduct: (id: string, body: Partial<Product>) => apiPatch<Product>(`/products/${id}`, body),
  /**
   * The composed trust surface: score, measurable parts (nulls stated, never
   * scored), and the raw signals a card leads with.
   */
  productTrust: (id: string) => apiGet(`/products/${id}/trust`),
  /** The metrics registry: every resolved Metric with recipe, wiring and gaps. */
  productMetrics: (id: string) => apiGet(`/products/${id}/metrics`),
  /**
   * Draft typed objects from the lake's ingested documents — the LLM reads,
   * a human keeps. Returns proposals with cited sentences; writes nothing.
   */
  draftFromDocuments: (lakeId: string, body: { document_paths?: string[]; product_id?: string } = {}) =>
    apiPost<any>(`/lakes/${lakeId}/authoring/from-documents`, body),
  /** Create the ticked drafts as draft/uncertified concepts. */
  acceptDrafts: (lakeId: string, body: { drafts: any[]; product_id?: string }) =>
    apiPost<any>(`/lakes/${lakeId}/authoring/accept-drafts`, body),
  /** Product → version → consumers, with pinned versions and call volumes. */
  consumerLineage: (id: string) => apiGet(`/products/${id}/consumer-lineage`),
  /** Calls by day, refused share, the unanswered-questions inbox, top concepts. */
  productUsage: (id: string, days = 30) => apiGet(`/products/${id}/usage`, { days }),
  /** Recommendations, never actions — each convertible into review work by a person. */
  productRecommendations: (id: string) => apiGet(`/products/${id}/recommendations`),
  previewSelector: (id: string, selector?: Product['concept_selector']) =>
    apiPost<SelectorPreview>(`/products/${id}/selector:preview`, selector ? { concept_selector: selector } : undefined),
  compileDevPack: (id: string) => apiPost<{ job_id: string }>(`/products/${id}/dev:compile`),
  devPack: (id: string) => apiGet<DevPack>(`/products/${id}/dev/pack`),
  devReadiness: (id: string) => apiGet<ReadinessReport>(`/products/${id}/dev/readiness`),
  /** Blocking checks cannot be acknowledged away; advisory ones need a reason. */
  devPublish: (id: string, body: { reason: string; acknowledged_advisories?: string[] }) =>
    apiPost<{ listing_state: string; dev_manifest_digest: string; ledger_id: string }>(
      `/products/${id}/dev:publish`,
      body,
    ),
  productVersions: (id: string) =>
    apiGet<{ versions: ProductVersion[] }>(`/products/${id}/versions`),
  sourceBindings: (id: string) => apiGet(`/products/${id}/source-bindings`),

  // -- playground and copilot -------------------------------------------
  grants: (productId: string) =>
    apiGet<{ grants: ConsumptionGrant[] }>(`/products/${productId}/grants`),
  /** Acting-as, always: answering as yourself proves nothing about the grant. */
  playgroundAsk: (
    productId: string,
    body: { question: string; acting_grant_id: string; depth?: number; valid_at?: string },
  ) => apiPost<AnswerResult>(`/products/${productId}/playground/ask`, body),
  feedback: (body: { ledger_id: string; verdict: 'up' | 'down'; note?: string }) =>
    apiPost('/feedback', body),

  // -- governance and observability --------------------------------------
  /** Who holds which Helix role, and where. The admin page's list. */
  helixBindings: (p: { include_revoked?: boolean } = {}) =>
    apiGet<{ bindings: HelixBinding[]; total: number; roles: string[] }>(
      '/admin/bindings', p),
  /** Grant a Helix role at a scope. `role.grant` only. */
  grantHelixRole: (body: {
    subject_id: string
    role: string
    scope_path: string
    reason?: string
  }) => apiPost<HelixBinding>('/admin/bindings', body),
  /** Soft revoke: the evidence the access was held survives. */
  revokeHelixRole: (bindingId: string) =>
    apiDelete<{ revoked?: boolean }>(`/admin/bindings/${bindingId}`),
  /**
   * Everyone this administrator may grant a Helix role to — **including people
   * who hold none**, who are invisible to `helixBindings` by definition and
   * are exactly who you opened the page to find.
   *
   * Scope-narrowed server-side: a Workspace Admin sees their workspace, not
   * the company directory.
   */
  /**
   * The departments somebody may be placed in — the dialog's dropdown.
   *
   * Scope-narrowed server-side, so every option is one this caller may
   * actually use. A dropdown whose choices are refused on submit is worse
   * than a free-text box, because it looks authoritative.
   */
  /**
   * Create a workspace — what appointing a Workspace Admin does.
   *
   * AgentCore's dialog does the same for a Department Admin: the department
   * comes into existence with the person who runs it. Returns the created
   * unit, whose `scope_path` is what the binding is then written against.
   */
  createHelixWorkspace: (body: { name: string; parent_scope?: string | null }) =>
    apiPost<{ id: string; kind: string; key: string; name: string; scope_path: string }>(
      '/admin/workspaces', body),
  helixWorkspaces: () =>
    apiGet<{
      workspaces: { id: string; key: string; name: string; kind: string; scope_path: string }[]
      total: number
    }>('/admin/workspaces'),
  helixPeople: () =>
    apiGet<{ people: HelixPerson[]; total: number; roles: string[]; scope_paths: string[] }>(
      '/admin/people'),
  /** Deleting a workspace (plan U2): everything inside goes; the last product's call archives it. */
  workspaceDeletion: (unitId: string) => apiGet<WorkspaceDeletion>(`/admin/workspaces/${unitId}/deletion`),
  deleteWorkspace: (unitId: string, body: { confirm_name: string; finish?: boolean; move_people_to?: string | null }) =>
    apiPost<Record<string, unknown>>(`/admin/workspaces/${unitId}/deletion`, body),
  /** Deleting a person (plan U1): what they own here, per workspace, and who could take it over. */
  personRemoval: (principalId: string) => apiGet<PersonRemoval>(`/admin/people/${principalId}/removal`),
  removePerson: (principalId: string, body: RemovalBody) =>
    apiPost<{ handed_over: Record<string, number>; deleted: Record<string, number>; signed_out_everywhere: boolean }>(
      `/admin/people/${principalId}/removal`, body),
  /** The same hand-over (or delete) of their work, but their roles stay and they are switched off everywhere. */
  deactivatePerson: (principalId: string, body: RemovalBody) =>
    apiPost<{ handed_over: Record<string, number>; deactivated: boolean }>(`/admin/people/${principalId}/deactivation`, body),
  /** Switch a deactivated or removed person back on; a removed one gets back the Helix roles the removal took. */
  activatePerson: (principalId: string) =>
    apiPost<{ activated: boolean; given_back: { app: string; role: string; scope: string }[] }>(
      `/admin/people/${principalId}/activation`, {}),
  /**
   * Add somebody to the organisation AND give them their first Helix role, in
   * one transaction. A person created without one can sign in and do nothing.
   */
  addHelixPerson: (body: {
    email: string
    display_name?: string | null
    first_name?: string | null
    last_name?: string | null
    role: string
    scope_path: string
    /** When the role lapses. Omit for a binding that never expires. */
    expires_at?: string | null
    /** Unchecked "Active" creates the principal inactive. */
    active?: boolean
    /** Super Admin appointing a workspace_admin only: ['helix','agentcore']
     *  also binds the person as the department's admin in Agent Fabric. */
    products?: string[]
  }) =>
    apiPost<{ id: string; created: boolean; binding: { role: string; scope_path: string } | null }>(
      '/admin/people', body),
  /**
   * Who may do what — **from the platform catalogue**, never a table typed here.
   *
   * A hand-written persona table on the page is a second copy of the access
   * model that nothing compares to the first. It goes stale silently, because
   * prose never throws.
   */
  helixRoleMatrix: () => apiGet<HelixRoleMatrix>('/admin/matrix'),

  /**
   * The approvals inbox. What awaits MY decision, what is unassigned, and
   * what I raised.
   *
   * Before `helix_approval_request` existed, Helix could answer "what did I
   * approve" but never "what is waiting for me" -- approval state lived on
   * nine tables and recorded only `approved_by`, after the event.
   */
  approvalsInbox: (p: { limit?: number } = {}) =>
    apiGet<ApprovalsInbox>('/approvals/inbox', p),
  /** Everything that skipped review. The access-review query. */
  selfApproved: (p: { limit?: number } = {}) =>
    apiGet<{ items: ApprovalRequest[]; total: number; by_surface: Record<string, number> }>(
      '/approvals/self-approved', p),

  ledger: (p: { limit?: number; event_type?: string; subject_id?: string; subject_kind?: string } = {}) =>
    apiGet('/ledger/entries', p),
  ledgerEntry: (id: string) => apiGet(`/ledger/entries/${id}`),
  /** Reports **where** the chain broke, not merely that it did. */
  verifyLedger: () => apiGet<LedgerVerification>('/ledger/verify'),
  classificationRules: (p: { scope_path?: string } = {}) =>
    apiGet<{ rules: ClassificationRule[] }>('/governance/classification-rules', p),
  observability: (lakeId?: string) => apiGet('/observability/summary', { lake_id: lakeId }),
  learnHealth: (lakeId?: string) => apiGet('/learn/health', { lake_id: lakeId }),
}

export type Api = typeof api

// --------------------------------------------------------------------------
//  Data hooks
// --------------------------------------------------------------------------

export interface UseApiResult<T> {
  data: T | null
  error: HelixError | null
  loading: boolean
  reload: () => void
}

export interface UseApiOptions {
  /** Skip the call entirely — an id the route has not resolved yet. */
  enabled?: boolean
  /** Keep the last good data on screen while a refetch fails. */
  keepPreviousData?: boolean
}

/**
 * Load once, and on demand.
 *
 * The envelope survives: `error` is a `HelixError` with `code`, `reason_code`,
 * `remediation` and `required_binding` intact, because a screen that renders
 * only `message` throws away everything that makes a refusal actionable.
 */
/* ------------------------------------------------------------- deletion (D2) -- */

export interface ProductDeletionVersion {
  id: string
  version: string
  stage: 'uat' | 'prod'
  released: boolean
  candidate: boolean
  live: boolean
  stopped: boolean
  grants: number
  shares: number
  released_at: string | null
}

export interface ProductDeletion {
  product: { id: string; name: string; owner_user_id: string | null }
  rights: { can_delete: boolean; prod_direct: boolean; acting_as: string | null; reason: string | null }
  versions: ProductDeletionVersion[]
  live_readers: number
  approver: { name: string } | null
  pending_request: { id: string; versions: { id: string; version: string }[]; delete_product: boolean } | null
}

export interface ProductDeletionResult {
  removed: { stage: string; version: string }[]
  product_deleted: boolean
  after: Record<string, string | null>
  requested: { id: string; versions: { stage: string; version: string }[]; delete_product: boolean; approver_name: string | null } | null
}

export interface ProductDeletionRequest {
  request_id: string
  /** `lake` (D4): `product` and `lake_id` then name the lake, `prod` lists its products in Prod. */
  kind?: 'product' | 'lake'
  prod?: { id: string; name: string; versions: { id: string; version: string }[] }[]
  products?: { id: string; name: string }[]
  product_id: string
  product: string
  lake_id: string
  versions: { id: string; version: string }[]
  delete_product: boolean
  reason: string | null
  requester: string | null
  requested_at: string
  decision: string
  mine: boolean
}

/** Deleting a workspace (docs/agent-product-deletion-plan.md, U2) -- Helix's part. */
export interface WorkspaceDeletion {
  workspace: { id: string; name: string; protected: boolean }
  lakes: { id: string; name: string; products: { name: string; prod: boolean }[] }[]
  loose_products: number
  connections: { id: string; name: string }[]
  service_accounts: number
  people: { principal_id: string; name: string; email: string; roles: string[]; only_here: boolean }[]
  move_targets: { id: string; name: string }[]
}
/** Deleting a person (docs/agent-product-deletion-plan.md, U1) -- one product's part of it. */
export interface RemovalGroup {
  key: string // a workspace / department id, or "org"
  name: string
  items: { kind: string; id: string; name: string; on_delete: 'delete' | 'keep'; uat?: boolean; prod?: boolean }[]
  counts?: Record<string, number>
  candidates: { id: string; name: string; role: string }[]
  default_owner: string | null
}
export interface PersonRemoval {
  person: { principal_id: string; name: string; email: string }
  in_products: { helix: boolean; agentcore: boolean }
  groups: RemovalGroup[]
  waiting_on_them: number
  claimed: number
  has_prod: boolean
}
export interface RemovalBody {
  mode: 'handover' | 'delete'
  owners: Record<string, string>
  confirm?: string
}

export interface LakeDeletion {
  lake: { id: string; name: string }
  rights: ProductDeletion['rights']
  products: {
    id: string
    name: string
    owner_name: string | null
    versions: ProductDeletionVersion[]
    may_delete: boolean
    prod_direct: boolean
    reason: string | null
  }[]
  blocked: string[]
  prod: { id: string; name: string; versions: { id: string; version: string }[] }[]
  needs_approval: boolean
  approver: { name: string } | null
  pending_request: { id: string; requested_at: string } | null
}

export interface LakeDeletionResult {
  lake_deleted: boolean
  products_deleted: number
  requested: { id: string; approver_name: string | null } | null
}

export function useApi<T>(
  fn: () => Promise<T>,
  deps: unknown[] = [],
  options: UseApiOptions = {},
): UseApiResult<T> {
  const { enabled = true, keepPreviousData = false } = options
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<HelixError | null>(null)
  const [loading, setLoading] = useState(enabled)
  const [nonce, setNonce] = useState(0)

  const fnRef = useRef(fn)
  fnRef.current = fn

  useEffect(() => {
    if (!enabled) {
      setLoading(false)
      return
    }
    let live = true
    setLoading(true)
    fnRef
      .current()
      .then((result) => {
        if (!live) return
        setData(result)
        setError(null)
      })
      .catch((cause: unknown) => {
        if (!live) return
        setError(HelixError.from(cause))
        if (!keepPreviousData) setData(null)
      })
      .finally(() => {
        if (live) setLoading(false)
      })
    return () => {
      // Late results must not land on an unmounted screen, and a stale response
      // must not overwrite a newer one.
      live = false
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, nonce, enabled, keepPreviousData])

  const reload = useCallback(() => setNonce((n) => n + 1), [])

  return { data, error, loading, reload }
}

export interface UseAsyncResult<A extends unknown[], T> {
  run: (...args: A) => Promise<T | null>
  data: T | null
  error: HelixError | null
  loading: boolean
  reset: () => void
}

/**
 * The imperative counterpart: a write the user triggers.
 *
 * `run` resolves `null` on failure and records the `HelixError` in `error` for
 * the screen to render — the refusal is *displayed*, never dropped. Pass
 * `onError` when the caller must also branch on it.
 */
export function useAsync<A extends unknown[], T>(
  fn: (...args: A) => Promise<T>,
  options: { onSuccess?: (result: T) => void; onError?: (error: HelixError) => void } = {},
): UseAsyncResult<A, T> {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<HelixError | null>(null)
  const [loading, setLoading] = useState(false)

  const live = useRef(true)
  useEffect(() => {
    live.current = true
    return () => {
      live.current = false
    }
  }, [])

  const fnRef = useRef(fn)
  fnRef.current = fn
  const optionsRef = useRef(options)
  optionsRef.current = options

  const run = useCallback(async (...args: A): Promise<T | null> => {
    setLoading(true)
    setError(null)
    try {
      const result = await fnRef.current(...args)
      if (live.current) {
        setData(result)
        setLoading(false)
      }
      optionsRef.current.onSuccess?.(result)
      return result
    } catch (cause) {
      const failure = HelixError.from(cause)
      if (live.current) {
        setError(failure)
        setLoading(false)
      }
      optionsRef.current.onError?.(failure)
      return null
    }
  }, [])

  const reset = useCallback(() => {
    setData(null)
    setError(null)
    setLoading(false)
  }, [])

  return { run, data, error, loading, reset }
}

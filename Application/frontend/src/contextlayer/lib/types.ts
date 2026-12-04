/**
 * The wire contract.
 *
 * Every shape the flow reads off `helix-core`, mirrored once so a screen never
 * re-describes a payload in an inline `any`. These are **descriptions of what
 * the backend sends**, not a schema the frontend imposes: where the API is
 * still being built (BE-05 … BE-15) the optional fields say so honestly rather
 * than pretending a field exists.
 *
 * Two rules hold everywhere in this file:
 *
 * 1. **Nothing is domain-shaped.** No business-domain names, no table or column
 *    name prefixes, no sensitivity guessed from a name. Classification arrives
 *    from the tenant's own rules (`ClassificationRule`) and is carried as
 *    evidence, never inferred here.
 * 2. **Unions come from the database's CHECK constraints**, so a value the UI
 *    switches on is a value the backend can actually produce. Where the backend
 *    keeps a column open (`conflict_type` detail, `job.kind`) the type stays a
 *    string rather than inventing a closed set.
 */

// --------------------------------------------------------------------------
//  Primitives
// --------------------------------------------------------------------------

/** A UUID as the API serialises it. */
export type Uuid = string
/** An ISO-8601 timestamp string, always UTC off the wire. */
export type Iso = string
/** An `ltree` scope path, e.g. `org_a.workspace_b`. Never parsed for meaning. */
export type ScopePath = string

export type Json = string | number | boolean | null | Json[] | { [k: string]: Json }

// --------------------------------------------------------------------------
//  Vocabulary shared across objects
// --------------------------------------------------------------------------

/** `helix_sensitivity_t`. Ordered least → most restrictive. */
export type Sensitivity = 'public' | 'internal' | 'confidential' | 'pii'

/** `helix_lifecycle_t` — per concept. `in_review` is a proposal state, not this. */
export type Lifecycle = 'draft' | 'active' | 'retired'


/** `helix_stage_t` — on a **product version**, never on a Lake. */
export type Stage = 'dev' | 'uat' | 'prod'

/**
 * The one state vocabulary the chrome renders (see `StateChip`). `sunset`
 * carries a date and `quarantined` is terminal; `not_bound` is the hollow chip
 * that means *nothing has been cut here yet*, which is not a failure.
 */
export type ObjectState = 'building' | 'warm' | 'cold' | 'sunset' | 'quarantined' | 'not_bound'

/**
 * A gate outcome. `errored` is deliberately distinct from `blocked`: *the check
 * could not run* is not a quality verdict and must never render as one.
 */
export type CheckState = 'pass' | 'advisory' | 'blocked' | 'errored'

/**
 * The five closed personas. A person holds exactly one live binding.
 *
 * `domain_admin` WAS HERE AND IS GONE -- D2 in HELIX-RBAC-PLAN.md. The control
 * plane has no such role, so no binding could ever carry it: a reader sizing
 * the model counted six personas and five existed. Helix keeps its five
 * (Part 6.2), so nothing will ever issue a sixth.
 */
export type Role =
  | 'super_admin'
  | 'workspace_admin'
  | 'creator'
  | 'reviewer'
  | 'consumer'

/** How much of a navigation area a binding reaches. `none` is *absent*, not greyed. */
export type AreaAccess = 'full' | 'scoped' | 'none'

/** The nine navigation sections. Governance is a section in its own right. */
export type AreaKey =
  | 'dashboard'
  | 'work'
  | 'lakes'
  | 'catalogue'
  | 'operations'
  | 'governance'
  | 'observability'
  | 'administration'
  | 'copilot'

/** Who acted. An agent-executed change always names the human it acted for. */
export interface Actor {
  kind: 'user' | 'service_account' | 'autopilot' | 'user_via_agent' | 'process' | 'system' | 'root'
  user_id?: Uuid | null
  display_name?: string | null
  agent?: string | null
  binding_id?: Uuid | null
}

// --------------------------------------------------------------------------
//  Identity, session and capabilities  (BE-15)
// --------------------------------------------------------------------------

/** `GET /auth/config` — which sign-in methods this deployment actually offers. */
export interface AuthConfig {
  /** `dev` enables the identity chooser; `prod` never renders a password field. */
  mode: 'dev' | 'prod'
  methods: AuthMethod[]
  /** Selectable identities, supplied by the backend in dev. Never a frontend constant. */
  identities?: DevIdentity[]
  idp_name?: string | null
  sso_start_url?: string | null
  step_up_supported?: boolean
  /** True while `X-Helix-*` header identity is still accepted (pre-BE-15 / dev only). */
  header_identity?: boolean
  /**
   * Set by the client, not the server: the config could not be read and was
   * reconstructed from build-time configuration. The chooser must say so.
   */
  degraded?: boolean
}

export type AuthMethod = 'sso' | 'password' | 'dev_identity' | 'dev_headers'

/**
 * A selectable dev identity. The values come from `/auth/config` (or, before
 * BE-15 lands, from build-time `VITE_HELIX_DEV_*` configuration) — never from a
 * map compiled into the bundle.
 */
export interface DevIdentity {
  id: string
  label?: string | null
  email?: string | null
  user_id?: Uuid | null
  org_id?: Uuid | null
  role?: string | null
  scope_paths?: ScopePath[]
  title?: string | null
}

/** `POST /auth/signin` / `POST /auth/refresh`. */
export interface SessionToken {
  session_token: string
  refresh_token?: string | null
  /** Seconds until expiry, if the backend reports it that way. */
  expires_in?: number | null
  expires_at?: Iso | null
  token_type?: string
  user?: UserSummary | null
  org_id?: Uuid | null
  role?: string | null
  scope_paths?: ScopePath[]
  /** Set when the backend wants a second factor before the session is usable. */
  step_up_required?: boolean
  step_up_token?: string | null
}

export interface UserSummary {
  id: Uuid
  display_name?: string | null
  email?: string | null
  title?: string | null
  avatar_url?: string | null
}

/** A role binding: a persona held at a scope, optionally time-boxed. */
export interface Binding {
  id?: Uuid
  role: string
  scope_path: ScopePath
  scope_label?: string | null
  granted_at?: Iso | null
  expires_at?: Iso | null
  granted_by?: string | null
  reason?: string | null
}

/** `GET /me` — the acting binding, and what it may reach. */
export interface Me {
  user_id: Uuid | null
  /**
   * NULL for somebody who has signed up and is not yet in an organisation.
   * They are signed in and Helix knows who they are; they simply hold no
   * binding anywhere, so there is no tenant to name.
   */
  org_id: Uuid | null
  role: string | null
  /**
   * Signed in, holding no Helix binding. The shell renders an empty product
   * that says so, rather than bouncing to sign-in -- signing in again cannot
   * fix an authorisation gap, and being sent there repeatedly is what made
   * this look like broken authentication.
   */
  unbound?: boolean
  actions: string[]
  scope_paths: ScopePath[]
  areas: Partial<Record<AreaKey, AreaAccess>>
  /**
   * Per-area: which of that area's actions this binding HOLDS and which it
   * LACKS — served by the same resolver that decided `areas`, so a greyed
   * control's reason and the server's refusal cannot disagree.
   *
   * `missing` is the useful half: exactly what a person would have to be
   * granted for the control to work, which is what an administrator needs to
   * hear when "why can't I click this" comes back.
   */
  area_actions?: Partial<Record<AreaKey, { held: string[]; missing: string[] }>>
  bindings?: Binding[]
  user?: UserSummary | null
  display_name?: string | null
  email?: string | null
  /** The organisation's NAME. `org_id` is the identifier; this is what a person reads. */
  org_name?: string | null
  /**
   * The WORKSPACE this person's binding sits in — "HR" for `org.pwc.hr`, and
   * the same fact AgentCore's account menu prints as "Department".
   *
   * Null for a Super Admin, whose binding sits at the organisation and so in
   * no unit. That null is the gate: the menu shows the row when a name comes
   * back, rather than testing a list of role keys that would drift from
   * `platform_roles.min_scope_type`.
   */
  workspace_name?: string | null
  workspace_id?: Uuid | null
  cap_epoch?: string | null
  note?: string | null
}

/** `GET /me/capabilities` — what may be done, and why not where it may not. */
export interface CapabilityMatrix {
  role: string
  /** Held actions. `*` is a wildcard; `lake.*` is a prefix wildcard. */
  actions: string[]
  /** action → machine-readable reason it is denied. */
  deny_reasons: Record<string, string>
  /** Changes whenever a binding changes; the client caches on this. */
  cap_epoch: string
  bindings: Binding[]
  areas?: Partial<Record<AreaKey, AreaAccess>>
  /** action → the binding that would grant it, for the request-access route. */
  required_bindings?: Record<string, string>
  request_access_route?: string | null
}

/** The verdict `<Gate>` renders. `reason` is machine-readable, never prose. */
export interface CapabilityVerdict {
  action: string
  allowed: boolean
  reason: string | null
  /** A readable sentence for the code in `reason`, or the code itself. */
  explanation: string | null
  requiredBinding: string | null
  requestAccessRoute: string | null
  loading: boolean
}

// --------------------------------------------------------------------------
//  Errors
// --------------------------------------------------------------------------

/**
 * The typed refusal every route returns. A caller must be able to tell *what*
 * was refused, *why*, and *what to do next* without reading our logs.
 */
export interface ErrorEnvelope {
  code: string
  message: string
  reason_code?: string | null
  remediation?: string | null
  correlation_id?: string | null
  ledger_id?: string | null
  /** Which binding would have permitted this, and at which scope. */
  required_binding?: string | null
  required_scope?: ScopePath | null
  request_access_route?: string | null
  details?: Record<string, unknown> | null
}

// --------------------------------------------------------------------------
//  Connectors, connections and discovery  (BE-01, BE-05)
// --------------------------------------------------------------------------

/** Freshness the connector can honestly hold. Never rounded up. */
export type FreshnessTier = 'T1' | 'T2' | 'T3' | 'T4' | 'T5' | 'T6'

export interface Connector {
  kind: string
  name: string
  version?: string | null
  description?: string | null
  package_type?: string | null
  capabilities: Record<string, boolean | string | number>
  auth_methods: string[]
  freshness_tier?: FreshnessTier | null
  freshness_label?: string | null
  read_only?: boolean
  docs_url?: string | null
  logo_key?: string | null
}

export type ConnectionStatus =
  | 'draft'
  | 'pending_approval'
  | 'testing'
  | 'active'
  | 'paused'
  | 'error'

export interface Connection {
  id: Uuid
  workspace_id: Uuid
  key: string
  name: string
  connector_kind: string
  connector_version?: string | null
  auth_method?: string | null
  /** Only ever a reference. A credential is never returned, masked or otherwise. */
  credential_ref?: string | null
  capabilities: Record<string, unknown>
  capture_tier?: FreshnessTier | null
  permitted_operations: string[]
  read_only_verified: boolean
  status: ConnectionStatus
  status_detail?: string | null
  approval_request_id?: Uuid | null
  last_tested_at?: Iso | null
  max_bytes_scanned_per_run?: number | null
  dry_run_before_profile?: boolean
  /** Lakes and scopes this connection may be used by, decided at creation. */
  usage_scopes?: string[]
  config?: Record<string, unknown> | null
  created_at?: Iso | null
  updated_at?: Iso | null
  object_count?: number | null
  health?: ConnectionHealth | null
  /** The interval actually governing this connection right now — the override if one is set, otherwise the tier default. Seconds. */
  sync_interval_seconds?: number | null
  /** When Pulse last re-read this source's shape. `null` means never — due at the worker's next sweep, not a future date. */
  last_synced_at?: Iso | null
  /** `last_synced_at + sync_interval_seconds`. `null` when never synced. */
  next_sync_due_at?: Iso | null
}

export type TestFailureClass =
  | 'network'
  | 'auth'
  | 'permission'
  | 'tls'
  | 'quota'
  | 'timeout'
  | 'unsupported'

/** `POST /connections/{id}:test`. The wizard's blocking gate reads `ok` **and** `read_only_verified`. */
export interface ConnectionTestResult {
  id?: Uuid
  connection_id?: Uuid
  ok: boolean
  latency_ms?: number | null
  read_only_verified: boolean
  failure_class?: TestFailureClass | null
  message?: string | null
  remediation?: string | null
  /** Copy-ready least-privilege grant, so a failure is actionable, not a red toast. */
  grant_script?: string | null
  checks?: Array<{ key: string; state: CheckState; detail?: string | null }>
  unreadable_files?: Array<{ name: string; reason: string }>
  readable_count?: number | null
  tested_at?: Iso | null
}

export interface DiscoveredColumn {
  name: string
  data_type?: string | null
  nullable?: boolean | null
  suggested_sensitivity?: Sensitivity | null
  classification_evidence?: ClassificationEvidence[] | null
  distinct_count?: number | null
  null_fraction?: number | null
  sample_values?: Json[] | null
  masked?: boolean
}

export interface DiscoveredObject {
  id: Uuid
  connection_id: Uuid
  sync_run_id?: Uuid | null
  object_kind: string
  schema_name?: string | null
  object_name: string
  columns?: DiscoveredColumn[] | null
  declared_foreign_keys?: Json | null
  row_count_estimate?: number | null
  /** A **suggestion** for a steward to confirm. Never applied to a concept silently. */
  suggested_sensitivity?: Sensitivity | null
  classification_evidence?: ClassificationEvidence[] | null
  content_hash?: string | null
  first_seen_at?: Iso | null
  last_seen_at?: Iso | null
  disappeared_at?: Iso | null
  /** Document sources: what extraction actually got out of the file. */
  extracted_chars?: number | null
  page_count?: number | null
  detected_metadata?: Record<string, unknown> | null
}

/** Why a classification was suggested — the rule that fired, never a hunch. */
export interface ClassificationEvidence {
  rule_id?: Uuid | null
  match_kind?: 'object_name_regex' | 'column_name_regex' | 'column_type' | 'tag' | string
  pattern?: string | null
  matched?: string | null
  assigns_sensitivity?: Sensitivity | null
  assigns_domain?: string | null
  note?: string | null
}

/** A tenant-owned classification rule. Ships EMPTY for a new tenant. */
export interface ClassificationRule {
  id: Uuid
  scope_path: ScopePath
  match_kind: 'object_name_regex' | 'column_name_regex' | 'column_type' | 'tag'
  pattern: string
  assigns_sensitivity?: Sensitivity | null
  assigns_domain?: string | null
  assigns_tags?: string[] | null
  priority: number
  enabled: boolean
  created_by?: Uuid | null
  created_at?: Iso | null
}

export interface SchemaDriftEvent {
  id: Uuid
  connection_id: Uuid
  object_name: string
  change_kind: string
  detail?: Record<string, unknown> | null
  breaking: boolean
  paused_syncs: boolean
  queue_item_id?: Uuid | null
  created_at?: Iso | null
}

export interface ConnectionHealth {
  connection_id: Uuid
  state: 'healthy' | 'degraded' | 'failing' | 'paused' | 'unknown'
  last_success_at?: Iso | null
  last_failure_at?: Iso | null
  failure_class?: TestFailureClass | null
  credential_expires_at?: Iso | null
  declared_tier?: FreshnessTier | null
  observed_p95_seconds?: number | null
  breaching?: boolean
  detail?: string | null
}

/** `POST /uploads` — a per-request, per-user scoped object reference. */
export interface ObjectStoreRef {
  id?: Uuid
  bucket: string
  object_key: string
  content_type?: string | null
  size_bytes?: number | null
  sha256?: string | null
  original_filename?: string | null
  purpose?: string | null
  uploaded_by?: Uuid | null
  created_at?: Iso | null
}

// --------------------------------------------------------------------------
//  Lakes, concepts and the graph
// --------------------------------------------------------------------------

export interface Lake {
  id: Uuid
  key: string
  name: string
  description?: string | null
  status: 'active' | 'archived' | string
  scope_path: ScopePath
  workspace_id?: Uuid | null
  sensitivity_label?: Sensitivity | null
  discoverability?: 'discoverable' | 'undiscoverable' | string
  owner_user_id?: Uuid | null
  steward_user_id?: Uuid | null
  owner?: Actor | null
  steward?: Actor | null
  domain_tags?: string[] | null
  concepts?: number
  edges?: number
  products?: number
  open_items?: number
  state?: ObjectState
  version_label?: string | null
  created_at?: Iso | null
  archived_at?: Iso | null
}

export interface LakeOverview {
  lake: Lake
  counts?: Record<string, number>
  concepts_by_type?: Array<{ type: string; count: number }>
  sources?: Connection[]
  recent_jobs?: Job[]
  open_queue?: number
  unresolved_proposals?: number
  coverage?: { described_pct?: number; verified_pct?: number }
  [k: string]: unknown
}

export interface Concept {
  id: Uuid
  lake_id: Uuid
  namespace?: string | null
  path: string
  title?: string | null
  node_type: string
  node_type_id?: Uuid | null
  frontmatter: Record<string, Json>
  body_md?: string | null
  ai_summary?: string | null
  description?: string | null
  lifecycle: Lifecycle
  sensitivity: Sensitivity
  stale_after?: Iso | null
  owner_user_id?: Uuid | null
  steward_user_id?: Uuid | null
  owner?: Actor | null
  steward?: Actor | null
  /** Authored by a model? Then it carries an unverified badge until a human says otherwise. */
  generated_by?: string | null
  generated_at?: Iso | null
  via_autopilot?: boolean
  authored_by_user_id?: Uuid | null
  verified?: Array<{ by?: string; at?: Iso; note?: string }> | null
  not_definitions?: string[] | null
  content_hash?: string | null
  superseded_by_id?: Uuid | null
  sources?: ConceptSource[]
  tags?: string[]
  updated_at?: Iso | null
  created_at?: Iso | null
}

export interface ConceptSource {
  id?: Uuid
  concept_id?: Uuid
  source_key?: string | null
  resource: string
  title?: string | null
  author?: string | null
  usage_count?: number | null
  last_modified?: Iso | null
  page?: number | null
  char_range?: [number, number] | null
  connection_id?: Uuid | null
  object_key?: string | null
  sha256?: string | null
}

export interface ConceptRevision {
  id: Uuid
  concept_id: Uuid
  concept_path: string
  revision_no: number
  content_hash: string
  diff?: Record<string, unknown> | null
  author_id?: Uuid | null
  via_autopilot: boolean
  proposal_id?: Uuid | null
  created_at?: Iso | null
}

export interface GraphNode {
  id: Uuid
  path: string
  title?: string | null
  node_type: string
  lifecycle?: Lifecycle
  sensitivity?: Sensitivity
  owner?: string | null
  freshness?: string | null
  [k: string]: unknown
}

export interface GraphEdge {
  id: Uuid
  from_concept_id: Uuid
  to_concept_id: Uuid
  edge_type: string
  family: string
  weight?: number | null
  confidence?: number | null
  provenance: 'human' | 'inferred' | 'reconciled' | 'imported' | 'mined' | string
  proposal_state: 'proposed' | 'accepted' | 'rejected' | 'parked' | string
  properties?: Record<string, Json>
}

export interface GraphView {
  nodes: GraphNode[]
  edges: GraphEdge[]
  truncated?: boolean
  node_count?: number
  valid_at?: Iso | null
  recorded_at?: Iso | null
}

export interface ConstraintViolation {
  id?: Uuid
  concept_id?: Uuid | null
  concept_path?: string | null
  constraint_key: string
  kind: string
  severity: 'error' | 'warning'
  blocking?: boolean
  message: string
  drill_route?: string | null
  detected_at?: Iso | null
}

export interface InferenceProposal {
  id: Uuid
  rule: string
  from_concept_id?: Uuid | null
  to_concept_id?: Uuid | null
  edge_type?: string | null
  confidence?: number | null
  chain?: Array<{ step: string; detail?: string }>
  provenance?: string | null
  state?: 'proposed' | 'accepted' | 'rejected' | 'parked'
}

// --------------------------------------------------------------------------
//  Autopilot — thread, brief, memory, plan
// --------------------------------------------------------------------------

export type ThreadState =
  | 'briefing'
  | 'planning'
  | 'awaiting_approval'
  | 'executing'
  | 'resident'
  | 'archived'

export interface Thread {
  id: Uuid
  lake_id: Uuid
  workspace_id: Uuid
  title?: string | null
  state: ThreadState
  owner_user_id: Uuid
  last_active_at?: Iso | null
  archived_at?: Iso | null
  created_at?: Iso | null
}

export interface ThreadMessage {
  id: Uuid
  thread_id: Uuid
  seq: number
  role: 'user' | 'autopilot' | 'system' | 'tool'
  content_md?: string | null
  attachments?: Json | null
  tool_call?: Record<string, Json> | null
  tokens?: number | null
  actor?: Actor | null
  created_at?: Iso | null
}

export interface Brief {
  id: Uuid
  thread_id: Uuid
  version: number
  intent_summary?: string | null
  synonyms?: Json | null
  exclusions?: Json | null
  sensitivity_directives?: Json | null
  uploaded_file_refs?: Json | null
  connection_ids?: Uuid[]
  created_by?: Uuid | null
  created_at?: Iso | null
}

export type MemoryKind = 'decision' | 'preference' | 'definition' | 'constraint' | 'open_question'

/** Append-only and bitemporal: *what did we decide in August* is answerable. */
export interface MemoryEntry {
  id: Uuid
  thread_id: Uuid
  kind: MemoryKind
  key: string
  value: Record<string, Json>
  source?: string | null
  source_ref?: Uuid | null
  valid_from: Iso
  valid_to?: Iso | null
  superseded_by_id?: Uuid | null
  created_by?: Uuid | null
  actor?: Actor | null
}

export type PlanState = 'draft' | 'revised' | 'approved' | 'superseded' | 'executed'

export type PlanItemKind =
  | 'entity'
  | 'table_mapping'
  | 'join_rule'
  | 'glossary_term'
  | 'business_rule'
  | 'metric'
  | 'sensitivity_tag'
  | string

export type PlanItemState = 'planned' | 'accepted' | 'dropped' | 'executing' | 'done' | 'skipped' | 'failed'

export interface PlanItem {
  id: Uuid
  plan_id: Uuid
  ordinal: number
  kind: PlanItemKind
  spec: Record<string, Json>
  /** Deterministic items are drawn from discovery; model-proposed ones look different. */
  deterministic: boolean
  state: PlanItemState
  resulting_concept_id?: Uuid | null
  executed_at?: Iso | null
  error?: string | null
}

export interface Plan {
  id: Uuid
  thread_id: Uuid
  version: number
  state: PlanState
  compile_scope: 'lake' | 'product'
  target_product_id?: Uuid | null
  summary?: Record<string, Json> | null
  items: PlanItem[]
  /** The explicit refusals. A plan that lists nothing it will not do is not a plan. */
  will_not_do: Array<{ item: string; reason: string }> | string[]
  open_questions?: Array<{ key: string; question: string; blocking?: boolean }> | null
  reconciliation_findings?: ReconcileProposal[] | null
  approved_by?: Uuid | null
  approved_at?: Iso | null
  ledger_entry_id?: Uuid | null
  execution_job_id?: Uuid | null
  created_at?: Iso | null
}

export interface PlanDiff {
  from_version: number
  to_version: number
  added: PlanItem[]
  removed: PlanItem[]
  changed: Array<{ before: PlanItem; after: PlanItem; fields: string[] }>
}

// --------------------------------------------------------------------------
//  Reconciliation and mediation  (BE-10)
// --------------------------------------------------------------------------

export type ConflictType =
  | 'overlap'
  | 'identity'
  | 'semantic_collision'
  | 'synonymy'
  | 'format_conflict'

export type MediationAction = 'map' | 'keep_distinct' | 'reject' | 'park'

export interface ReconcileSide {
  concept_id?: Uuid | null
  ref?: string | null
  namespace?: string | null
  path?: string | null
  title?: string | null
  connection_id?: Uuid | null
  sample_values?: Json[] | null
  column?: string | null
  attributes?: Record<string, Json> | null
}

export interface ReconcileProposal {
  id: Uuid
  lake_id: Uuid
  run_id?: Uuid | null
  conflict_type: ConflictType | string
  left: ReconcileSide
  right: ReconcileSide
  /** The measurement, with its `n` — a percentage without a denominator is a rumour. */
  evidence: Record<string, Json>
  measurement_sql?: string | null
  measured_pct?: number | null
  measured_n?: number | null
  confidence?: number | null
  exceptions?: Json | null
  proposed_action?: MediationAction | null
  state: 'open' | 'mapped' | 'kept_distinct' | 'rejected' | 'parked' | string
  decided_by?: Uuid | null
  decided_at?: Iso | null
  decision_reason?: string | null
  dedupe_key?: string | null
  review_again_at?: Iso | null
  ledger_entry_id?: Uuid | null
}

export interface MediationCheckpoint {
  id: Uuid
  thread_id: Uuid
  plan_id?: Uuid | null
  execution_job_id?: Uuid | null
  reconciliation_run_id: Uuid
  state: 'open' | 'resolved' | 'cancelled'
  unresolved_count: number
  opened_at: Iso
  resolved_at?: Iso | null
  resolved_by?: Uuid | null
}

// --------------------------------------------------------------------------
//  Jobs and the run console  (BE-09)
// --------------------------------------------------------------------------

export type JobState = 'queued' | 'leased' | 'running' | 'blocked' | 'completed' | 'failed' | 'dead'

export type CompilePhase = 'EXTRACT' | 'RECONCILE' | 'MEDIATE' | 'UNIFY'

export type PhaseState = 'started' | 'done' | 'paused' | 'skipped' | 'blocked' | 'failed'

export interface Job {
  id: Uuid
  kind: string
  lake_id?: Uuid | null
  product_id?: Uuid | null
  run_id?: Uuid | null
  payload: Record<string, Json>
  state: JobState
  priority?: number
  attempts: number
  max_attempts: number
  error?: string | null
  error_class?: string | null
  correlation_id?: string | null
  acting_user_id?: Uuid | null
  actor?: Actor | null
  started_at?: Iso | null
  finished_at?: Iso | null
  created_at?: Iso | null
  /** Set when execution paused at MEDIATE with something the plan did not settle. */
  checkpoint_id?: Uuid | null
  cost?: { tokens?: number; usd?: number } | null
}

/**
 * One persisted progress event. `seq` is what `Last-Event-ID` resumes from, so
 * *this continues if you close this page* is literally true.
 */
export interface JobEvent {
  seq: number
  job_id?: Uuid
  event?: string
  phase?: CompilePhase | string | null
  state?: PhaseState | string | null
  message?: string | null
  /** Which plan item this narration line belongs to. */
  plan_item_id?: Uuid | null
  checkpoint_id?: Uuid | null
  unresolved_count?: number | null
  counts?: Record<string, number> | null
  at?: Iso | null
  data?: Record<string, Json> | null
}

export interface CompileRunHandle {
  job_id: Uuid
  run_id: Uuid
}

// --------------------------------------------------------------------------
//  Context Products  (BE-13)
// --------------------------------------------------------------------------

export type ListingState = 'draft' | 'published' | 'deprecated' | 'archived'

export interface ConceptSelectorClause {
  by: 'type' | 'tag' | 'path_glob' | 'id'
  value: string
}

export interface ConceptSelector {
  include: ConceptSelectorClause[]
  exclude?: ConceptSelectorClause[]
}

export interface Product {
  id: Uuid
  lake_id: Uuid
  workspace_id: Uuid
  key: string
  name: string
  description?: string | null
  owner_user_id?: Uuid | null
  owner?: Actor | null
  discoverability?: 'discoverable' | 'undiscoverable' | string
  sensitivity_profile?: Record<string, Json> | null
  listing_state: ListingState
  concept_selector?: ConceptSelector | null
  current_prod_version_id?: Uuid | null
  /** Dev is the Lake's working compile — it is not a ProductVersion row. */
  dev_manifest_digest?: string | null
  dev_published_at?: Iso | null
  versions?: ProductVersion[]
  created_at?: Iso | null
  updated_at?: Iso | null
}

export interface ProductVersion {
  id: Uuid
  product_id: Uuid
  lake_id: Uuid
  version: string
  /** Only ever `uat` or `prod`. Dev never occupies a version row. */
  stage: 'uat' | 'prod'
  /**
   * When this cleared the UAT gate — null while it is still a candidate.
   * A candidate and an approved build share `stage: 'uat'`; this separates
   * them, and `stageApproved` reads it.
   */
  approved_at?: Iso | null
  manifest_digest?: string | null
  pinned_recorded_at?: Iso | null
  frozen_at?: Iso | null
  promoted_at?: Iso | null
  created_by?: Uuid | null
  state?: ObjectState
}

export interface SelectorPreview {
  resolved_concepts: Array<Pick<Concept, 'id' | 'path' | 'title' | 'node_type' | 'sensitivity'>>
  counts_by_type: Record<string, number>
  /** What the selector matched but sensitivity withheld — stated, never silently dropped. */
  excluded_by_sensitivity: Array<{ path: string; sensitivity: Sensitivity; reason: string }>
  total: number
}

/** The token-economy artifact: approved meaning, not the whole database. */
export interface DevPack {
  product_id: Uuid
  manifest_digest: string
  token_estimate: number
  compiled_at?: Iso | null
  metrics: Array<{
    path: string
    name: string
    definition?: string | null
    sql?: string | null
    attested?: boolean
    grain?: string | null
    unit?: string | null
  }>
  glossary: Array<{ path: string; term: string; definition: string; not_definitions?: string[] }>
  rules: Array<{ path: string; name: string; statement: string; severity?: string | null }>
  entities: Array<{
    path: string
    name: string
    source?: string | null
    columns?: Array<{ name: string; type?: string | null; description?: string | null; enum_values?: Json[] }>
  }>
  sources_in_scope: Array<{ connection_id: Uuid; name: string; objects: number }>
  anti_patterns?: string[]
}

export interface ReadinessCheck {
  key: string
  label?: string | null
  state: CheckState
  detail?: string | null
  /** Where to go and fix it. A gate without a route is a dead end. */
  drill_route?: string | null
  count?: number | null
  /** Advisory checks may be acknowledged with a reason; blocking ones may not. */
  acknowledgeable?: boolean
  /** Present when `state === 'errored'`: the check could not run. */
  error_class?: string | null
  correlation_id?: string | null
}

export interface ReadinessReport {
  product_id: Uuid
  manifest_digest?: string | null
  checks: ReadinessCheck[]
  blocked: boolean
  evaluated_at?: Iso | null
}

export interface ConsumptionGrant {
  id: Uuid
  product_id: Uuid
  product_version_id?: Uuid | null
  name: string
  kind: 'agent' | 'copilot' | 'dashboard' | 'person' | 'coding_agent' | string
  /** True for the ephemeral grant the Playground mints; it is still ledgered. */
  synthetic?: boolean
  scope_path?: ScopePath | null
  masking_policy_id?: Uuid | null
  expires_at?: Iso | null
}

// --------------------------------------------------------------------------
//  Answering — Copilot and Playground  (BE-14)
// --------------------------------------------------------------------------

export interface Citation {
  concept_id?: Uuid | null
  path?: string | null
  title?: string | null
  quote?: string | null
  resource?: string | null
  page?: number | null
  confidence?: number | null
}

export interface ContextPackageItem {
  concept_id?: Uuid | null
  path: string
  title?: string | null
  tokens?: number | null
  /** Why this was in the pack: seeded, expanded, pinned, mandatory. */
  inclusion_reason?: string | null
  pinned?: boolean
  redacted?: boolean
}

export interface AnswerResult {
  answer: string
  citations: Citation[]
  package: {
    items: ContextPackageItem[]
    pinned?: number
    redacted?: number
    token_count?: number
  }
  /** What was withheld **from the acting identity** — stated, not merely omitted. */
  masked_fields?: Array<{ field: string; reason: string; policy?: string | null }>
  refused?: boolean
  refusal_reason?: string | null
  ledger_id?: Uuid | null
  budget_ms?: number | null
  token_count?: number | null
  product_version?: string | null
  acting_grant_id?: Uuid | null
}

// --------------------------------------------------------------------------
//  Work, governance and observability
// --------------------------------------------------------------------------

export interface QueueItem {
  id: Uuid
  lake_id?: Uuid | null
  kind: string
  state: 'open' | 'claimed' | 'resolved' | 'dismissed' | 'parked' | string
  title?: string | null
  summary?: string | null
  concept_id?: Uuid | null
  concept_path?: string | null
  claimed_by?: Uuid | null
  claimed_at?: Iso | null
  sla_due_at?: Iso | null
  blast_radius?: number | null
  source_badge?: string | null
  route?: string | null
  created_at?: Iso | null
}

export interface Proposal {
  id: Uuid
  lake_id?: Uuid | null
  title?: string | null
  state: 'draft' | 'open' | 'changes_requested' | 'approved' | 'merged' | 'withdrawn' | string
  author?: Actor | null
  changes?: Array<{ concept_path: string; change_kind: string; diff?: Json }>
  blast_radius?: Array<{ path: string; owner?: string | null }>
  /** Draft by AI, decide by human — the brief sits at the top of the review. */
  ai_review_brief?: string | null
  requires_four_eyes?: boolean
  policy_snapshot?: Record<string, Json> | null
  bound_to_digest?: string | null
  digest_stale?: boolean
  created_at?: Iso | null
  ledger_entry_id?: Uuid | null
}

export interface LedgerEntry {
  id: Uuid
  seq: number
  event_type: string
  lake_id?: Uuid | null
  product_version_id?: Uuid | null
  subject_kind?: string | null
  subject_id?: Uuid | null
  actor_type: string
  actor_id?: string | null
  actor?: Actor | null
  on_behalf_of_user_id?: Uuid | null
  binding_id?: Uuid | null
  payload: Record<string, Json>
  prev_hash?: string | null
  entry_hash: string
  correlation_id?: string | null
  created_at?: Iso | null
  trace_id?: string | null
}

export interface LedgerVerification {
  ok: boolean
  entries_checked: number
  /** Where it broke, not merely that it did. */
  broken_at_seq?: number | null
  broken_entry_id?: Uuid | null
  detail?: string | null
  verified_at?: Iso | null
}

export interface OnboardingStep {
  key: string
  label: string
  done: boolean
  count: number
  cta_route: string
  cta_label?: string | null
  detail?: string | null
}

export interface OnboardingChecklist {
  steps: OnboardingStep[]
  complete: boolean
}

export interface AttentionCard {
  id: string
  kind: string
  title: string
  sentence: string
  object_route?: string | null
  age_seconds?: number | null
  sla_state?: 'ok' | 'due' | 'breached' | null
  blast_radius?: number | null
  /** ERRORED is not REJECTED. The two must not render alike. */
  outcome?: 'errored' | 'rejected' | 'pending' | null
  primary_action?: { label: string; route: string; action?: string } | null
}

export interface DashboardKpi {
  key: string
  label: string
  value: number
  /** Which labelled row this belongs to: scale, or health & attention. */
  band: 'scale' | 'health'
  route?: string | null
  detail?: string | null
}

export interface Dashboard {
  kpis: DashboardKpi[]
  attention: AttentionCard[]
  portfolio: Array<Lake & { products?: Product[] }>
  sources?: Connection[]
  [k: string]: unknown
}

export interface SearchHit {
  id: string
  kind: string
  title: string
  subtitle?: string | null
  route: string
  /** Command palette entries carry the action they need, so they disable rather than hide. */
  required_action?: string | null
  score?: number | null
}

export interface SearchResults {
  groups: Array<{ kind: string; label: string; hits: SearchHit[] }>
  total: number
  truncated?: boolean
}

export interface ObservabilitySummary {
  [k: string]: unknown
}


/**
 * One decision on the single approval record.
 *
 * `request_to` is the column the record exists for: it names the approver when
 * the request is MADE, which is what makes "what awaits my decision" a query
 * rather than an unanswerable question. `null` means nobody was bound at the
 * scope when it was raised -- a workspace mid-handover -- and the request is
 * shown as unassigned rather than lost.
 */
export interface ApprovalRequest {
  id: string
  subject_type:
    | 'term' | 'decision_rule' | 'ontology_profile' | 'composition_plan'
    | 'synthesis_pack' | 'consumption_grant' | 'service_account'
    | 'pack_import' | 'product_version'
  subject_id: string
  scope_path: string | null
  requested_by: string | null
  request_to: string | null
  reviewed_by: string | null
  requested_at: string | null
  reviewed_at: string | null
  decision: 'pending' | 'approved' | 'rejected' | 'withdrawn'
  /** The decision skipped review. `WHERE self_approved` is the access review. */
  self_approved: boolean
  justification: string | null
}

export interface ApprovalsInbox {
  inbox: ApprovalRequest[]
  unassigned: ApprovalRequest[]
  raised: ApprovalRequest[]
  counts: { inbox: number; unassigned: number; raised: number }
}


/**
 * One role binding, as the Helix admin page sees it.
 *
 * There is no Helix table behind this. `helix_app_rw` holds no privilege on
 * `platform_role_bindings` at all, so the product asks the control plane over
 * HTTP and renders the answer -- a second copy of who-may-do-what is the split
 * truth this model exists to remove.
 */
export interface HelixBinding {
  id: string
  subject_id: string
  app: string
  role: string
  scope_path: string
  granted_at: string | null
  granted_by: string | null
  revoked_at: string | null
  email: string | null
  display_name: string | null
}


/** `GET /admin/matrix` — the role/action matrix, read from the catalogue. */
export interface HelixRoleMatrix {
  app: string
  roles: {
    id: string
    key: string
    display_name: string
    min_scope_type: string | null
    can_approve: boolean
    is_read_only: boolean
    action_keys: string[]
  }[]
  actions: {
    key: string
    description: string | null
    /** `low` · `medium` · `high` · `dual_control`. The last means two people. */
    risk_class: string | null
    requires_mfa_freshness: boolean
  }[]
  note?: string
}


/** `GET /admin/people` — a person in the organisation, with the Helix roles they hold. */
export interface HelixPerson {
  /** The PRINCIPAL id — what a grant is written against. */
  id: string
  person_id: string | null
  display_name: string | null
  email: string | null
  type: string
  status: string
  created_at: string | null
  /**
   * Empty for somebody who holds no Helix role. That is not a gap in the data
   * — it is the state an administrator is here to change.
   */
  updated_at?: string | null
  bindings: {
    id: string
    app: string
    role: string
    scope_path: string | null
    granted_at: string | null
    /** `valid_to`. Null means it does not expire. */
    expires_at?: string | null
    /** The raw id. No foreign key -- it spans the identity cutover. */
    granted_by?: string | null
    /** Resolved to a name where one exists; the id is the fallback. */
    granted_by_name?: string | null
  }[]
}

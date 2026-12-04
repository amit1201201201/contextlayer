# AgentHelix semantic and Context Product architecture

**Analysis date:** 16 August 2026  
**Scope:** `contextlayer/core`, with the local official OKF v0.2 repository used as the reference specification.

## Executive answer

AgentHelix should be understood as:

> Raw enterprise data -> governed semantic model -> OKF representation -> secure runtime consumption

It is not merely:

> Raw data -> LLM -> Markdown files -> another LLM

The semantic engineering in Helix is not made unnecessary by OKF. The two solve different problems:

- **Semantic engineering** determines, validates and governs what the customer's data means.
- **OKF** packages that meaning in a portable, human-readable and agent-readable form.
- **The runtime Gateway** securely retrieves the right accepted meaning and, where implemented, the right live business facts.
- **An LLM** helps propose meaning and write a natural-language answer. It is not the system of record and should not be allowed to invent identities, joins, SQL or policy conclusions.

The current architecture is directionally stronger than relying only on the OKF reference agent. It adds source control, tenancy, evidence, reconciliation, review, releases, masking, grants, retrieval and audit. However, two important product gaps remain:

1. The current build renders the OKF projection before the later ontology-synthesis proposals are reviewed and accepted. The accepted ontology must therefore be rendered again before release.
2. Runtime retrieval handles semantic concepts, graph relationships and document passages, but the main REST/MCP Gateway does not yet implement the governed live-source `query_data` operation. Consequently, a question requiring both a live PostgreSQL value and a document policy cannot yet be answered fully and safely end to end.

---

## 1. The simplest mental model

| Part | Simple meaning |
|---|---|
| Raw databases and files | Evidence supplied by the customer. |
| Context Connect | Registers, tests and discovers the evidence sources. |
| Model Catalogue | Registers which LLM or embedding model may perform each AI task. |
| Lake | Shared governed knowledge boundary. |
| Context Product | A versioned, consumable semantic product for one purpose. |
| Semantic backbone | The compiler that turns evidence into trusted meaning. |
| Ontology | Definitions of business things, properties, relationships, rules and metrics. |
| Canonical graph in PostgreSQL | Helix's authoritative and versioned meaning store. |
| OKF | A portable Markdown/YAML projection of the accepted meaning. |
| Atlas | The review, correction, evidence and visualization workspace. |
| REST/MCP Gateway | The secure production interface used by agents and applications. |
| LLM | A probabilistic assistant used for proposals and answer wording. |

A useful analogy is:

- Raw sources are source code.
- The semantic backbone is the compiler and type checker.
- The canonical graph is the compiled internal representation.
- OKF is one portable output package.
- Atlas is the debugger and review environment.
- REST/MCP is the governed production runtime.

Creating syntactically valid OKF directly with an LLM is possible. It does not prove that the content is complete, semantically correct, current, secure or approved.

---

## 2. End-to-end high-level solution architecture

```text
                         AGENTHELIX CONTROL PLANE

 Context Connect                                      Model Catalogue
 +----------------------------+                      +---------------------------+
 | Register source            |                      | Register LLM/embedding    |
 | Store secret through vault |                      | Store API credentials     |
 | Test connectivity          |                      | Test endpoint             |
 | Discover tables/files      |                      | Bind models to task slots |
 | Profile source objects     |                      | Lake/product overrides    |
 +-------------+--------------+                      +-------------+-------------+
               |                                                   |
               +-----------------------+---------------------------+
                                       |
                              Create Context Lake
                                       |
                            Create Context Product
                                       |
                         Select product data sources
                                       |
                     Select output method, for example OKF
                                       |
                                   GENERATE
                                       |
                                       v
                         SEMANTIC COMPILATION PLANE

 Profile -> Normalize -> Plan -> Extract -> Reconcile -> Mediate -> Unify
                                       |
                                       v
                       Ontology synthesis and verification
                                       |
                                       v
                           Atlas review and acceptance
                                       |
                                       v
                    Canonical Context Graph in PostgreSQL
                         +-------------+--------------+
                         |                            |
                   Render OKF bundle             Build indexes
              concepts/index/log/manifest    vector/lexical/graph
                         |                            |
                         +-------------+--------------+
                                       |
                            Evaluate and release
                              Dev -> Test -> Prod
                                       |
                                       v
                          SECURE CONSUMPTION PLANE

                    OAuth/service account/product grant
                                       |
                       Context access-policy decision
                                       |
                      +----------------+----------------+
                      |                                 |
                    REST                               MCP
          ask/search/get/traverse/metrics       Agent tools/resources
                      |                                 |
                      +----------------+----------------+
                                       |
                    Agents / copilots / workflows / BI / IDEs
```

The architecture has four logical planes.

### 2.1 Configuration and control plane

This plane contains:

- source Catalogue and credential references;
- source test and discovery results;
- Model Catalogue and task-slot bindings;
- lakes and products;
- source selections;
- compilation/output-method selection;
- users, roles, service accounts and product grants.

### 2.2 Semantic build plane

This plane contains:

- source profiling;
- normalization contracts;
- composition planning;
- technical extraction;
- cross-source reconciliation;
- human mediation;
- canonical unification;
- ontology, glossary, metric and rule proposals;
- evidence verification;
- vector and graph indexing.

### 2.3 Artifact and release plane

This plane contains:

- the canonical graph and its revisions;
- the rendered OKF projection;
- Atlas review surfaces;
- quality and evaluation results;
- Dev, Test and Prod releases;
- version pins, hashes, attestations and rollback coordinates.

### 2.4 Serving and security plane

This plane contains:

- OAuth/service identity;
- product and version grants;
- allowed operations;
- masking and row-filter policies;
- REST and MCP transports;
- retrieval traces, citations, utilization and feedback.

---

## 3. Configuration flow before Generate

### 3.1 Add sources in Context Connect

A source is registered in the Catalogue. Helix then:

1. Stores the non-secret connection configuration.
2. Stores credentials through the vault abstraction.
3. Tests whether the source can be reached.
4. Discovers its structure, such as tables, columns, views and foreign keys.
5. Stores discovered objects for product selection and later profiling.
6. For file sources, records the file/document material that can later be parsed into passages.

The active source endpoints are in [`app/api/build_routes.py`](app/api/build_routes.py).

Discovery is not the same as ontology generation. It establishes what physically exists before an AI model is allowed to interpret it.

### 3.2 Add models in Model Catalogue

Models are attached to named work slots instead of being treated as one generic AI model. Current slots include:

- `autopilot.plan`;
- `autopilot.chat`;
- `graph.induct`;
- `atlas.summarise`;
- `retrieval.answer`;
- `eval.judge`;
- `index.embed`.

The task-slot catalogue is in [`app/api/model_routes.py`](app/api/model_routes.py).

This allows, for example:

- one reasoning model for ontology proposals;
- another model for runtime answers;
- a dedicated embedding model for search;
- product-level or lake-level model overrides.

Model resolution follows a hierarchy: explicit request override, product binding, lake binding, organization/default binding and finally a defined fallback.

### 3.3 Create a lake

A lake is the shared governed knowledge boundary. It can hold common sources, terminology, ontology, policies and multiple Context Products.

For example:

```text
LT Foods Enterprise Lake
|- Rice Supply Chain Context Product
|- Quality and Compliance Context Product
|- Procurement Context Product
`- Sales Intelligence Context Product
```

### 3.4 Create a Context Product

A Context Product is a versioned, purpose-specific view over the lake. It can inherit common lake meaning and add a product-owned meaning overlay.

### 3.5 Select product sources

The product records exactly which connections it may compile. This binding is handled in [`app/api/product_routes.py`](app/api/product_routes.py).

This matters because selecting three product sources must not silently cause the build to read every active organizational connection.

### 3.6 Select OKF

The UI currently presents four methods:

- direct PostgreSQL graph;
- OKF files;
- Apache Fuseki/RDF;
- Neo4j GraphRAG.

The current practical state is:

- PostgreSQL is the native system-of-record baseline.
- OKF rendering is implemented.
- Fuseki requires the external service to be configured.
- Neo4j remains registered but explicitly unavailable/not implemented.

Most importantly, the selected method is a representation choice. Every method is expected to use the same shared semantic spine defined in [`app/compile/registry.py`](app/compile/registry.py).

---

## 4. What actually happens when Generate is clicked

Generate creates a persisted build job and a dispatch record. The API can start a background fast path, while a worker can claim persisted work. Progress is written as job events and streamed to the UI.

The current top-level stage order in [`app/build/stages.py`](app/build/stages.py) is:

```text
PROFILE -> NORMALIZE -> PLAN -> COMPILE -> SYNTHESIZE -> INDEX
```

`PROFILE`, `PLAN` and `COMPILE` are fatal stages. `NORMALIZE`, `SYNTHESIZE` and `INDEX` are treated as degradable stages. Therefore, the UI and release checks must distinguish a fully healthy build from one whose core graph compiled but whose richer semantics or indexes degraded.

### 4.1 PROFILE

Helix creates a deterministic view of the selected estate:

- discovered tables and views;
- columns and data types;
- declared foreign keys;
- existing accepted concepts;
- terminology;
- documents and stored passages;
- product boundaries.

This is the factual input given to later semantic stages. It prevents the model from defining its own imaginary database schema and then validating itself against that same imaginary schema.

For large estates, the prompt is bounded rather than loading the entire customer estate into one LLM context window. The current profile/synthesis route uses selected document passages and compact table representations. This controls cost, but it also means coverage must be measured and incremental processing must eventually ensure that the whole relevant corpus is considered.

One present limitation is that the standard build profile refuses an estate with no discovered tables. A purely document-only product therefore needs a separate clean path or a change to this precondition.

### 4.2 NORMALIZE

Normalization declares semantic contracts. It does not rewrite the customer's database.

Examples include:

- date and timestamp meaning;
- timezone ambiguity;
- currency ambiguity;
- measurement units;
- canonical column families;
- column-to-semantic-property mappings;
- terminology and synonym aliases;
- items requiring steward review.

This is necessary because apparently similar fields can carry different meanings. In a rice business, `yield` could mean agricultural yield per hectare, milling recovery percentage, manufacturing output or financial return. OKF can store the final definition, but it cannot decide the correct definition by itself.

### 4.3 PLAN

Autopilot creates a composition plan from the discovered estate:

- sources and objects to include;
- objects to exclude;
- candidate entities;
- candidate table mappings;
- declared joins;
- sensitivity suggestions;
- open questions;
- expected work.

The LLM can improve business naming, but the plan remains grounded in discovered source objects.

In the current one-click build, the plan is drafted and then automatically approved using the acting user. This is convenient for a pilot, but a regulated deployment may require a separate maker/checker approval before compilation.

### 4.4 COMPILE

The `COMPILE` stage contains the shared semantic spine:

```text
EXTRACT -> RECONCILE -> MEDIATE -> UNIFY -> method-specific render
```

#### EXTRACT

Helix creates grounded source concepts:

- selected tables and views become technical concepts;
- columns and mappings retain source references;
- declared foreign keys become technical relationships;
- documents become document concepts and cited passages;
- writes retain revision, evidence and ledger information.

The purpose is to establish what the source says before proposing richer business meaning.

#### RECONCILE

Helix searches for concepts that might represent the same business thing across sources.

For example:

```text
ERP.party_no
CRM.customer_id
Sales.customer_code
Distributor.dealer_number
```

It creates proposals rather than silently merging them.

#### MEDIATE

When cross-source identity is ambiguous, the build pauses for a human decision. A steward can decide that two concepts are the same, distinct, synonymous or unresolved.

This is why a correct enterprise build cannot always finish with no human involvement. Sometimes the only accurate answer is that the source evidence is insufficient to merge two identities automatically.

#### UNIFY

Accepted identity decisions produce canonical concepts and bridges such as `same_as` and `synonym_of`. Source concepts survive for lineage and audit.

#### OKF render

When OKF is selected, the accepted graph is rendered as:

- concept Markdown files with YAML frontmatter;
- Markdown relationships;
- root and directory `index.md` files;
- `log.md`;
- `okf.json` manifest;
- per-file hashes;
- source digest and renderer version;
- a generation-stamped ZIP stored in `helix_okf_bundles`.

The concrete renderer is [`app/compile/method_okf.py`](app/compile/method_okf.py).

The canonical concepts and edges remain in PostgreSQL. OKF is rendered from that record; it does not replace it.

### 4.5 SYNTHESIZE

After `COMPILE`, the ontology engine proposes richer business meaning:

- business entities;
- business relationships;
- glossary terms and synonyms;
- metrics;
- business rules;
- document-derived concepts;
- new predicate types where necessary.

Entity proposals are produced first. Relationship, metric and document passes then use those entities. The verifier checks claims against real tables, columns, relationship endpoints and stored document passages. Unverifiable claims are rejected or downgraded rather than accepted merely because an LLM produced valid JSON.

The resulting synthesis pack is persisted for Atlas review. Acceptance through [`app/api/ontology_routes.py`](app/api/ontology_routes.py) writes selected proposals as `draft` and `uncertified`, with evidence attached.

### 4.6 INDEX

Helix indexes current semantic concepts and passages:

- embeddings through the `index.embed` model when configured;
- lexical retrieval as a fallback;
- graph edges for bounded traversal.

Indexing runs in bounded slices of 2,000 items, with a maximum of 20 slices in a single build execution. A capped build reports that more indexing is required rather than silently claiming total completion.

---

## 5. The important lifecycle problem in the current order

The actual order today is:

```text
Compile the grounded graph
-> Render OKF
-> Generate richer ontology proposals
-> Wait for Atlas acceptance
-> Index current accepted concepts
```

The first OKF generation cannot contain proposals that did not exist until after it was rendered. This is not corruption because those proposals are not yet accepted. Nevertheless, it is a confusing product lifecycle.

After a steward accepts ontology proposals, the product must explicitly re-render the selected projection through:

```text
POST /lakes/{lake_id}/compile:render?product_id={product_id}
```

The route in [`app/api/compile_routes.py`](app/api/compile_routes.py) performs this cheaply from committed concepts without rereading all sources or calling the LLM again.

### Recommended product lifecycle

The clearer design is:

```text
GENERATE DRAFT
Profile -> Normalize -> Plan -> Extract -> Reconcile
                 -> Ontology Synthesis -> Verify
                            |
                            v
ATLAS REVIEW
Identity mediation -> ontology edits -> accept/reject proposals
                            |
                            v
FINALIZE
Unify -> render OKF -> index -> evaluate
                            |
                            v
PUBLISH
Dev -> Test -> Prod
```

The user-facing verbs should mean:

- **Generate Draft:** produce grounded technical meaning and reviewable business proposals.
- **Finalize:** serialize the accepted semantic state and rebuild indexes.
- **Publish:** create the governed consumable release.

This separation will make the architecture easier for both users and leadership to understand.

---

## 6. Is Helix losing accuracy by not using Google's OKF library exactly?

### 6.1 First correction: the repository is not a mandatory runtime library

The local official repository at:

```text
C:\Users\durej\Downloads\Helix\Cloned-Repos\knowledge-catalog\okf
```

contains two different things:

1. The **OKF v0.2 specification**, which defines the format and its conformance rules.
2. A **reference agent**, which demonstrates one possible way to produce bundles.

The official README describes the reference agent as a proof of concept. The specification explicitly says that OKF does not prescribe storage, serving or query infrastructure. It allows consumers to be agents, user interfaces, search indexes or deterministic code.

Therefore:

> Helix does not need to use the reference agent's internal Google ADK/BigQuery implementation to be a valid OKF producer or consumer.

Helix must conform to the format and prove interoperability. It is free to use PostgreSQL, pgvector, its own semantic compiler and a governed Gateway.

### 6.2 Three different meanings of accuracy

These should never be mixed together.

| Accuracy type | Question | What provides it? |
|---|---|---|
| Format conformance | Is this valid OKF v0.2? | Writer, parser, conformance tests and independent interoperability tests. |
| Semantic accuracy | Do the concepts, joins, rules and metrics correctly represent the business? | Profiling, normalization, evidence, reconciliation, verification and human review. |
| Answer accuracy | Did runtime retrieve current facts and applicable policies and calculate correctly? | Secure retrieval, governed computations, live data access, temporal policy selection, citations and evaluation. |

A bundle can be perfectly conformant and still contain a wrong definition or an incorrect metric. The standard cannot know whether LT Foods' definition of milling yield is correct. That is the responsibility of the semantic and governance pipeline.

### 6.3 Current Helix OKF evidence

Helix currently has real v0.2-oriented implementation code:

- [`app/okf/reader.py`](app/okf/reader.py);
- [`app/okf/writer.py`](app/okf/writer.py);
- [`app/okf/exporter.py`](app/okf/exporter.py);
- [`app/okf/conformance.py`](app/okf/conformance.py);
- [`app/okf/schemas.py`](app/okf/schemas.py);
- [`app/okf/trust.py`](app/okf/trust.py);
- [`app/compile/method_okf.py`](app/compile/method_okf.py).

During this analysis:

- the targeted OKF and Gateway test selection completed with **46 passed and 13 skipped**;
- the current Helix reader/conformance checker loaded all four official local bundles;
- `acme_retail`, `crypto_bitcoin`, `ga4` and `stackoverflow` were all reported conformant against v0.2 with zero errors and zero warnings.

This proves useful **consumer-side compatibility** with the local reference examples. It does not yet prove universal compatibility or certify every Helix-produced release.

### 6.4 Remaining OKF assurance work

Before claiming full standard interoperability, add the following release tests:

1. Generate a Helix OKF bundle from a realistic PostgreSQL-plus-documents fixture.
2. Parse that generated bundle with an independent parser/reference consumer.
3. Round-trip unknown frontmatter fields without losing them.
4. Verify root version, reserved files, relative and absolute links, trust fields, provenance and lifecycle fields.
5. Verify attested-computation contracts and receipts where live calculations are exposed.
6. Check stable concept paths and minimal diffs across incremental changes.
7. Run these checks in CI for every supported OKF version.

### 6.5 Is the current approach better?

For an enterprise Context Product, the architecture is better than using only the reference agent because Helix adds:

- tenant and product boundaries;
- credential handling;
- source discovery;
- canonical identity and reconciliation;
- evidence and lineage;
- accepted versus proposed meaning;
- bitemporal/versioned graph state;
- Atlas review;
- Dev/Test/Prod release control;
- grants, masking, scopes and audit;
- optimized runtime retrieval.

It is not automatically better in every respect. A custom implementation creates an obligation to continuously prove OKF interoperability. The best approach is therefore:

> Keep Helix's governed semantic compiler and canonical graph, render a strict OKF projection, and validate every release with both Helix and an independent/reference-compatible checker.

Do not replace the semantic backbone with the reference agent. Also do not treat the official repository as merely inspiration and ignore its format rules.

---

## 7. How OKF progressive disclosure works

OKF permits `index.md` files in directories. They let a human or agent see a small table of contents, select a relevant concept and then follow links to related concepts. This avoids loading a complete bundle into an LLM context window.

A valid OKF consumer could work like this:

```text
Question
-> LLM opens root index.md
-> chooses HR policy section
-> opens that directory's index.md
-> reads Notice Period concept
-> follows links to Separation Policy and Recovery Rule
-> forms an answer
```

This is a valid consumption pattern. It is not the only standard-compliant pattern, and OKF does not prescribe it as the mandatory runtime.

For large or highly regulated products, file-by-file LLM traversal has limitations:

- repeated file parsing;
- variable model behavior;
- no guaranteed best-match ranking;
- context-window and token costs;
- difficult product/version pinning;
- difficult masking of individual concepts or fields;
- no automatic access to current transactional rows;
- weak latency guarantees;
- difficult auditing of every traversal decision.

Helix preserves the same progressive-disclosure idea but exposes it through indexed operations such as `index`, `search`, `get_concept` and `traverse`.

---

## 8. How Helix answers runtime questions today

### 8.1 Is an LLM used at runtime?

**Yes, in Mode 1 `ask`, if a model is bound to `retrieval.answer`.**

The LLM is used at the end of the process to turn a governed context package into a readable answer. It is not currently used to wander freely through the raw data estate.

The current path is:

```text
Question
-> authorize product grant
-> vector or lexical seed search
-> bounded graph traversal
-> attach mandatory rules/policies
-> select valid/as-of concept versions
-> load accepted concept bodies and passages
-> apply masking
-> fit evidence into a token budget
-> create citations and retrieval trace
-> retrieval.answer LLM writes the response
```

The retrieval pipeline is in [`app/retrieval/pipeline.py`](app/retrieval/pipeline.py), and final answer synthesis is in [`app/gateway/modes.py`](app/gateway/modes.py).

If no answer model is bound, Helix returns the retrieved evidence and explicitly says that no answer was synthesized. If no governed evidence matches, it refuses to invent an answer.

### 8.2 Mode 2 does not require a Helix answer LLM

REST/MCP consumers can instead call primitives:

- product index;
- search concepts;
- get a whole concept;
- traverse relationships;
- list metrics.

The consuming HR Copilot can then use its own LLM. In this mode, Helix governs retrieval, while the external application owns final synthesis quality.

### 8.3 Runtime does not primarily parse `index.md`

The main REST/MCP `ask` and search paths query Helix's canonical concept/edge store and its indexes. They do not unzip the OKF bundle and ask the LLM to browse `index.md` on every request.

This is intentional and generally better for production latency, masking, version pinning, audit and graph traversal.

The OKF artifact still has important uses:

- portable export;
- human and coding-agent browsing;
- standards-aligned exchange;
- Atlas file-tree and graph verification;
- offline consumption;
- release hashing and diffing.

The UI and product language should call OKF an **output/projection format** if REST/MCP will continue to use the canonical runtime. Calling it a complete runtime method would imply that selecting OKF changes the serving engine, which is not what the current Gateway does.

---

## 9. HR example: notice days plus a 125-page policy

Question:

> “How many days of my notice period are left, and what are the repercussions if I leave now?”

Assume:

- the employee's resignation and last-working-date values are in Azure PostgreSQL;
- the company's notice-period policy is a 125-page PDF;
- the answer must only expose the logged-in employee's data;
- consequences depend on the currently effective policy version.

This is a **hybrid semantic question**. It requires both:

1. a live fact and deterministic calculation; and
2. policy interpretation from governed documents.

### 9.1 What Helix can do today

The current platform can:

- discover the HR database schema;
- model employee/resignation/notice concepts and their mappings;
- parse and store policy passages when document ingestion succeeds;
- propose notice-period rules and terminology from those passages;
- preserve citations to the policy evidence;
- retrieve relevant accepted policy concepts and passages;
- traverse related rules and concepts;
- use the `retrieval.answer` LLM to explain retrieved material;
- enforce the product grant and concept-level masking on the current Gateway path;
- record retrieval and answer traces.

### 9.2 What it cannot safely do end to end today

The Gateway advertises a `data:query` permission and the policy layer contains safe parameterized row-filter construction. The Catalogue also advertises a `query_data` tool.

However, there is no corresponding complete REST/MCP `query_data` operation that:

- plans a sanctioned live query;
- binds the employee identity;
- applies the grant's row filters before execution;
- runs read-only SQL against the selected PostgreSQL connection;
- returns a typed, masked and auditable result to the answer pipeline.

Therefore the current production path can find the notice policy but cannot reliably fetch the employee's current resignation row and calculate the days remaining.

If the employee values happened to be copied into a concept during an earlier build, Helix might retrieve that snapshot. It should not use that as the authoritative answer because it may be stale and may expose the wrong person's data.

The honest current result should be similar to:

> “I found the applicable notice-period policy, but I could not retrieve your live resignation record through an approved data operation. I cannot calculate the remaining days safely.”

Any apparently complete answer today would either be using application-specific code outside the audited Gateway or risking hallucinated/stale live facts.

### 9.3 Required target runtime flow

The correct future flow is:

```text
HR Copilot question
        |
        v
1. Authenticate the user/service and resolve the Context Product release
        |
        v
2. Resolve employee identity from trusted session claims
   Never ask the LLM to choose an employee_id
        |
        v
3. Semantic planner identifies two needs
   A. live notice-period facts
   B. applicable notice policy and consequences
        |
        +-------------------------------+
        |                               |
        v                               v
4A. Governed data operation        4B. Semantic/document retrieval
    Retrieve semantic mappings         Search accepted concepts
    LLM creates query plan/SQL         Traverse policy/rule links
    Parse and validate SQL AST          Select effective policy version
    Inject identity/row filters        Load exact cited passages
    Enforce query safety limits        Attach mandatory HR rules
    Run read-only parameterized SQL
    Mask and type the result
        |                               |
        +---------------+---------------+
                        |
                        v
5. Deterministic calculation
   days_left = approved_last_working_date - calculation_date
   Evaluate approved policy conditions
                        |
                        v
6. Attest the execution
   Query/computation id, parameters, source, row count,
   release version, policy version and result digest
                        |
                        v
7. LLM synthesizes a plain-language answer
   It may explain facts and rules; it may not change calculations
                        |
                        v
8. Return citations, as-of date, uncertainty and audit/ledger id
```

### 9.4 The LLM's proper role in this answer

The correct distinction is:

> The LLM can be the **SQL author and query planner**. Helix must remain the **execution authority**.

This does not mean every query must be hardcoded. For a genuinely ad hoc business question, the LLM can generate the final query shape using the approved semantic model. Before that SQL reaches PostgreSQL, deterministic controls must establish whether it is semantically valid, permitted and safe.

The LLM should:

- understand the user's intent;
- retrieve the relevant entities, metrics, relationships and source mappings;
- generate a logical query plan and, where appropriate, the SQL for an ad hoc question;
- use only the tables, columns, joins and calculations exposed through the selected Context Product;
- select from allowed semantic tools;
- help retrieve the correct policy concepts;
- explain the policy in simple language;
- combine the deterministic fact and policy result;
- state uncertainty and required HR approval.

The LLM must not be allowed to:

- execute its generated SQL without validation;
- invent physical tables, columns, joins or business definitions outside the approved semantic mappings;
- decide its own data permissions;
- obtain the current employee identity from prompt text when a trusted session claim exists;
- bypass product grants;
- remove tenant, employee or other mandatory row filters;
- issue writes, DDL or unrestricted database commands;
- replace deterministic calculations with an unverified answer written in prose;
- invent a policy clause;
- select an obsolete policy version;
- decide a legal/financial consequence that the accepted policy does not state.

The runtime query path should therefore be:

```text
Question
-> retrieve the approved semantic model and applicable access policy
-> LLM produces a structured query plan and SQL
-> SQL parser converts it to an abstract syntax tree
-> semantic validator checks tables, columns, joins, metrics and grain
-> policy layer injects tenant, product, identity and row restrictions
-> safety layer enforces SELECT-only, limits, timeout and cost budget
-> query broker executes with a read-only source identity
-> result is typed, masked, attested and recorded
-> LLM explains the result together with the retrieved policy evidence
```

“Deterministic” describes the enforcement around the query, not necessarily the creation of every query. Given the same SQL, identity and grant, the mandatory restrictions must always be applied in the same way. A probabilistic model must never be able to persuade the enforcement layer to omit them.

For example, the LLM may generate:

```sql
SELECT
    r.approved_lwd,
    r.approved_lwd - CURRENT_DATE AS notice_days_remaining
FROM hr.resignation AS r
WHERE r.employee_id = :current_employee_id
  AND r.status = 'APPROVED'
ORDER BY r.updated_at DESC
LIMIT 1
```

Helix, not the model, resolves `:current_employee_id` from the authenticated principal. It can also inject an organization predicate, reduce selected columns, enforce an approved status definition, or reject the query if the requested mapping or join is not permitted.

### 9.5 Query operating modes

Different questions need different levels of freedom:

| Query category | SQL source | Runtime treatment |
|---|---|---|
| Certified HR/finance metric | Approved and versioned computation | Execute the certified computation with bound parameters and attest the result. |
| Normal ad hoc analytical question | LLM-generated plan and SQL | Parse, semantically validate, policy-rewrite, cost-check and execute read-only. |
| Unknown or high-risk request | LLM proposal only | Refuse execution or send the query/mapping proposal for steward approval. |

For HR, payroll, finance and legal data, certified computations should be preferred for high-impact calculations. LLM-generated SQL remains valuable for broader ad hoc questions, but it must pass the same security and semantic controls.

### 9.6 Recommended OKF concepts for the HR case

The released product could contain concepts such as:

```text
entities/employee.md
entities/resignation.md
policies/notice-period-policy.md
rules/early-release-rule.md
rules/notice-pay-recovery-rule.md
metrics/notice-days-remaining.md
computations/notice-days-remaining.md
references/policies/notice-policy-page-42.md
```

The computation concept should declare:

- its approved runtime;
- required parameters;
- the sanctioned query or computation reference;
- input and output types;
- source mappings;
- access requirements;
- attester;
- freshness/staleness requirements.

This follows OKF's attested-computation idea while still allowing LLM-generated ad hoc SQL. Certified computations carry a pre-approved contract; dynamic SQL carries a validated query plan and execution receipt. The official specification itself describes runtime execution and attestation as external runtime artifacts, not something the bundle magically provides.

### 9.7 Example of a trustworthy response

A target response might be:

> As of 16 August 2026, your approved last working date is 10 September 2026, so 25 calendar days remain. If you leave today, the current Notice Period Policy says the unserved period may be recovered through notice pay unless early release is approved by HR and your manager. This is subject to the exceptions in clause 7.2. I used your live resignation record and the policy effective from 1 April 2026.

It should also include:

- the database fact timestamp or as-of date;
- the exact policy page/section citation;
- the product and release version;
- the deterministic computation identifier;
- any masked or unavailable evidence;
- a warning when HR discretion is involved;
- the ledger or trace identifier.

---

## 10. REST and MCP consumption architecture

### 10.1 REST

A consumer:

1. Obtains a service token.
2. Receives a grant for a particular product, stage/version and operation set.
3. Calls `ask`, `index`, `search`, `get_concept`, `traverse` or `metrics`.
4. The policy-enforcement point checks identity, grant, stage/version, scope, expiry, quota and masking.
5. Helix retrieves the permitted context.
6. Helix returns evidence or an answer with citations and audit coordinates.

The REST routes are in [`app/api/gateway_routes.py`](app/api/gateway_routes.py).

### 10.2 MCP

MCP exposes the same logical operations as agent tools. The product identifier is part of the MCP endpoint. The MCP handler calls the shared Gateway mode functions rather than maintaining a separate ungoverned graph.

The MCP routes are in [`app/api/mcp_routes.py`](app/api/mcp_routes.py).

This is the right architectural principle:

> REST and MCP are different transports over the same product, policy decision and retrieval implementation.

The missing live `query_data` capability must also be implemented once and shared by both transports. It should not become separate REST SQL code and MCP SQL code.

---

## 11. What to tell leadership

The concise leadership explanation is:

> OKF tells us how to package and navigate knowledge. It does not tell us whether two customer IDs represent the same person, whether revenue is gross or net, which policy version applies, whether a source row may be shown to this user, or whether the LLM invented a relationship. Helix's semantic backbone solves those problems and then exports the accepted result as OKF.

Leadership is correct that a fast LLM-to-OKF path can be useful. It should be offered as a clearly labeled build mode, not used as the only enterprise path.

| Mode | Intended use | Controls |
|---|---|---|
| Rapid Draft | Demonstration and early exploration | Profile, bounded LLM proposals, citations, OKF draft; explicitly unverified. |
| Governed | Normal production products | Normalization, reconciliation, verification, Atlas review, versioned render and evaluation. |
| Regulated | HR, finance, legal and compliance | Maker/checker, strict identity, attested computations, full lineage, policy gates and release approval. |

This avoids running every expensive stage for every experiment without weakening the production foundation.

---

## 12. Recommended implementation priorities from this architecture

### Priority 0: make the lifecycle unambiguous

1. Separate `semantic compile` from `OKF render` in user-facing language.
2. Change the product workflow to Generate Draft -> Review -> Finalize -> Publish.
3. Ensure finalization renders OKF after accepted ontology changes.
4. Refuse publication when the selected projection is stale relative to accepted graph state.

### Priority 1: complete hybrid runtime answering

1. Implement one shared governed data-operation service.
2. Expose it as REST and MCP `query_data` through the same service.
3. Add an LLM SQL planner grounded only in approved semantic mappings, relationships, metrics and source capabilities.
4. Parse every proposed query into an AST and validate tables, columns, joins, aggregation grain, functions and parameters.
5. Bind end-user/employee identity from trusted claims, never from model-generated values.
6. Inject tenant and row filters after generation so the LLM cannot omit or remove them.
7. Enforce `SELECT`-only execution, read-only connections, statement timeout, row/byte limits, cost limits and allowed schemas/tables.
8. Prefer approved computations for certified HR/finance metrics while permitting validated LLM SQL for normal ad hoc analysis.
9. Apply field masking and data classification to typed results.
10. Attach execution receipts and attestations.
11. Join live results with policy/document retrieval in one answer plan.
12. Add the HR notice-period case, including malicious and over-broad query attempts, as an end-to-end acceptance test.

### Priority 2: prove OKF production interoperability

1. Add a Helix-producer -> independent-consumer CI test.
2. Test official examples on every OKF-related change.
3. Add round-trip tests for unknown extension fields.
4. Validate computations, provenance, trust and lifecycle families.
5. Sign and version released bundles.
6. Add object storage for OKF archives beyond the current 64 MB inline limit.

### Priority 3: measure semantic and answer quality separately

1. Semantic gold sets for entity, relationship, synonym, metric and rule accuracy.
2. Retrieval gold sets for relevant concept and passage recall.
3. Live-query tests for identity, row filters, masking and temporal correctness.
4. Answer tests requiring citations, correct calculations and honest refusal.
5. Regression checks per product release and model change.

---

## Final verdict

1. **No, Helix is not inherently losing accuracy by using its own OKF implementation.** The official reference agent is not a mandatory runtime library. The standard is the format specification. Helix's current consumer-side v0.2 compatibility is credible, but generated artifacts still need automated independent producer-side interoperability tests.
2. **Yes, Helix uses an LLM at runtime for Mode 1 answer synthesis.** It first retrieves governed concepts and passages and then gives that bounded package to the model.
3. **No, the primary runtime does not currently rely on an LLM traversing physical `index.md` files.** It implements the same progressive-disclosure idea through database-backed search, graph traversal and concept retrieval.
4. **The current HR example is not fully implemented end to end.** Helix can retrieve and explain the notice policy, but the main Gateway cannot yet execute the governed live PostgreSQL query needed to calculate the employee's remaining notice days.
5. **The correct target is hybrid retrieval:** live facts through governed data operations, policies through semantic/document retrieval, certified calculations where required, and validated LLM-generated SQL for normal ad hoc analysis.
6. **The LLM may author the query, but it is not the execution authority.** Helix must parse and semantically validate the SQL, inject non-removable identity and row restrictions, enforce read-only cost-bounded execution, mask the result and record an execution receipt before the LLM explains it.

That combination—not OKF alone—is what makes a Context Product reliable for enterprise agents, workflows and copilots.

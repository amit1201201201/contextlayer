# AgentHelix Context Layer — Second Real-State Analysis

**Audit date:** 16 August 2026  
**Main code reviewed:** `aimldevteam/Core-Platform`, with a detailed review of `contextlayer/core` and the Agent Builder Context Product node  
**Purpose:** Judge the revamped platform as working software, not as an architecture presentation.

---

## 1. Direct answer

The product has improved substantially. It is no longer just a collection of screens and intended workflows. There is now a serious backend foundation for governed Context Products:

- PostgreSQL-backed tenant isolation and RLS;
- source catalogue, connections, discovery and profiling;
- product-scoped source and model bindings;
- a staged build pipeline;
- document conversion, passages and citations;
- semantic mappings and normalization declarations;
- ontology proposals grounded in columns and document quotes;
- human review, versioning, releases and attestations;
- OKF bundle generation;
- product-scoped retrieval;
- a shared policy door for REST and MCP consumers;
- an Agent Builder Context Product component;
- durable job-dispatch tables with leasing, retry and dead-letter concepts;
- Pulse change events, risk classification and incremental derivation machinery.

That is a strong change from the earlier codebase.

However, my honest answer to the exact pilot question is:

> **AgentHelix is ready for a carefully controlled proof-of-value pilot, but it is not yet ready to promise an unattended, production-grade pilot over 1,000 mixed documents plus continuously changing Azure PostgreSQL data.**

It is also not yet correct to say that it can serve every business use case automatically. The architecture is use-case-neutral, which is good, but several domain configuration fields are not connected to behavior, ontology synthesis sees only a bounded part of a large estate, and the platform has not been capacity- or accuracy-tested on a real customer corpus.

The most important remaining gaps are not cosmetic:

1. database row-level CDC is not scheduled or wired;
2. modified and deleted files are not detected by the scheduled Pulse path;
3. newly discovered files are not automatically converted into passages by Pulse;
4. the normal files connector blocks PPTX, images and HTML before the Docling converter can see them, and EML/MSG are unsupported;
5. ontology synthesis uses at most 60 passages across the entire product and prompt views are capped for large schemas;
6. long jobs do not heartbeat their worker lease;
7. human management APIs have insufficient production authorization enforcement;
8. a Gateway `get_concept` policy bug can fail at runtime, while field masking and row filters are not connected to all response paths;
9. Context Product FinOps is not implemented, although AgentFabric has a separate generic trace-cost and cost-limit foundation;
10. Power BI does not have a usable governed data/semantic-model integration;
11. large OKF archives have no object-storage persistence path;
12. database-dependent integration areas, including key RLS and durable-dispatch paths, were not fully exercised in this environment.

This is a promising governed semantic platform, but not yet a finished enterprise context operating system.

---

## 2. What I mean by “built”

This report uses four separate levels. They should not be mixed.

| Level | Meaning |
|---|---|
| Designed | A schema, class, route name, comment or UI concept exists. |
| Implemented | Working logic exists in a function or service. |
| Wired | The normal product flow actually calls that logic. |
| Proven | It has run successfully with its real database, model, connector, worker and representative volume. |

Many weak product audits call the first two levels “done.” This report does not.

For example, the files connector implements a `capture()` method that emits content hashes. That logic is implemented. The scheduled Pulse sweep does not call it, so modified-file capture is not wired. Therefore dynamic file refresh is not built end to end.

---

## 3. Audit evidence and limitations

### 3.1 Static evidence

I inspected the active backend routes, models, migrations, connectors, build stages, semantic and ontology modules, Pulse, job workers, release/OKF code, Gateway, MCP paths, tests, dependencies and the Agent Builder Context Product component.

The core currently contains approximately:

- 178 application source files;
- 82 test files;
- 35 Alembic revisions, from `0000` through `0034`;
- one linear Alembic head, `0034_terms`.

The migrations now cover graph foundations, lineage, credentials, passages, embeddings, ontology packs, consumption, product/source bindings, compilation methods, OKF bundles, rule sweeps, domain predicates, build records, synthesis packs, normalization/mappings, job dispatch, Pulse details, quality snapshots, ontology profiles and terminology.

### 3.2 Runtime evidence

The local application imports successfully in the project virtual environment.

The backend test run produced:

```text
892 passed, 174 skipped
```

The Agent Builder Context Product component produced:

```text
21 passed
```

These are positive results. They show that the code is much more coherent than before.

They do **not** prove the stated customer pilot. The available environment did not provide the real PostgreSQL integration setup used by the database/RLS tests. Database-dependent tests, including cross-organisation and durable-dispatch cases, were among the skipped tests. The Agent Builder tests use mocked HTTP rather than a live Context Layer deployment.

I did not have a real Azure PostgreSQL instance, 1,000-document customer corpus, production worker cluster, customer identity provider, Power BI tenant or model-provider load account. Therefore any statement about these is a source-verified readiness assessment, not a successful customer benchmark.

---

## 4. Overall scorecard

The scores below measure readiness for the customer scenario in the question, not the amount of code written.

| Area | State | Readiness | Honest assessment |
|---|---|---:|---|
| Catalogue and product structure | Strong | 4/5 | Real models and APIs exist for connections, lakes, products, scopes and bindings. |
| Azure PostgreSQL snapshot onboarding | Mostly built | 3.5/5 | Ordinary PostgreSQL over SSL should work. Azure-specific operational integration is not proven. |
| Mixed-document onboarding | Partial | 2.5/5 | Good Docling path exists, but the front connector does not admit many promised formats. |
| Semantic normalization | Useful but narrow | 3/5 | Strong type/currency/timezone declarations; not a general canonical-data or entity-resolution layer. |
| Ontology engineering | Strong proposal engine, incomplete operating process | 3.5/5 | Evidence-grounded and governed, but large-estate coverage and profile management remain incomplete. |
| Business glossary and rules | Real | 3.5/5 | Document-derived, cited proposals work in code; corpus coverage and customer accuracy are unproven. |
| Metrics | Real definitions, partial execution | 3/5 | Metrics can be proposed and governed; this is not yet a BI semantic execution layer. |
| Knowledge graph and lineage | Strong | 4/5 | Typed graph, mappings, evidence, temporal state and impact concepts are substantial. |
| OKF | Strong for moderate bundles | 4/5 | Real rendering/read-back/conformance logic; archive storage stops above 64 MB. |
| Fuseki/RDF | Implemented path | 3/5 | Useful secondary projection, not the main pilot blocker. |
| Neo4j | Not implemented | 0.5/5 | Registered but deliberately refuses execution. |
| Human governance | Strong concepts, mixed wiring | 3.5/5 | Proposals and review exist, but the default build auto-approves its composition plan. |
| Pulse schema drift | Partial | 2.5/5 | Scheduled rediscovery exists, but its comparison is incomplete. |
| Pulse row/document content changes | Not sufficient | 1/5 | No scheduled database row CDC; modified/deleted file capture is not wired. |
| Consumer REST and MCP | Substantial | 3.5/5 | Real product-scoped gateway and shared PEP, with important enforcement defects to fix. |
| Agent Builder | Built but not live-proven | 3.5/5 | Real node and green unit tests; no full deployed integration test. |
| Power BI | Missing | 1/5 | No native connector, OData/tabular model or governed data query path. |
| Human management security | Unsafe for production as-is | 1.5/5 | RLS is good, but identity headers and missing capability guards are critical risks. |
| CBAC | Foundation only | 2.5/5 | Grants, scopes and sensitivity exist; true context-aware policy is incomplete. |
| FinOps | Partial elsewhere, missing for Context Products | 1.5/5 | AgentFabric aggregates trace cost and has organisation/department limit screens; Helix builds and products are not attributed or enforced through it. |
| Large-volume processing | Not proven | 2/5 | Bounded and somewhat concurrent, but document ingest is serial and there are hard coverage/storage caps. |
| Production operations | Partial | 2/5 | Worker and health code exist; production packaging, lease safety and scale proof are missing. |

### Overall verdict

- **Architecture quality:** strong.
- **Semantic feature breadth:** substantially improved.
- **Governance foundation:** strong.
- **End-to-end production reliability:** incomplete.
- **Controlled pilot:** possible with restrictions and engineering support.
- **Unattended enterprise pilot matching the question:** not yet a safe promise.
- **Large-scale production readiness:** not yet.

---

## 5. What is genuinely built now

### 5.1 Governed product and tenant foundation

The core is no longer an in-memory graph demo. It has a persistent PostgreSQL model, organisation-aware sessions and RLS-oriented tables. Lakes, Context Products, product versions, source bindings, model bindings, releases, grants, proposals and ledger entries are explicit records.

This is one of the platform’s strongest parts. It gives AgentHelix a better enterprise foundation than many open-source semantic toolkits, which often provide semantic algorithms but leave tenancy, releases and governance to the adopter.

### 5.2 Real source catalogue and connection flow

The registry in `app/connect/__init__.py` registers PostgreSQL, local files, FHIR, MySQL, MongoDB and S3-compatible object storage. Catalogue entries are served from backend registration rather than being only a frontend list.

The connection lifecycle includes:

- configuration;
- separate secret handling through the vault seam;
- reachability testing;
- read-only verification;
- schema/object discovery;
- source profiling;
- source-to-lake/product scope;
- connector capability reporting.

This is real product logic.

### 5.3 Real PostgreSQL discovery and profiling

`app/connect/postgres.py` provides real PostgreSQL logic for:

- SSL connections;
- information-schema and catalogue discovery;
- tables, views, columns and declared foreign keys;
- row estimates;
- bounded data profiling;
- read operations;
- guarded rule/metric SQL;
- statement timeouts;
- read-only grant guidance.

Azure Database for PostgreSQL speaks the PostgreSQL protocol, so the basic connector should be usable when network routing, firewall rules, DNS, SSL mode and credentials are correct.

What is not proven is Azure-specific production setup such as private endpoints, managed identity, certificate rotation, secret rotation and deployment inside the client’s network.

### 5.4 A real staged build

`app/build/stages.py` defines six executable stages:

1. `PROFILE`
2. `NORMALIZE`
3. `PLAN`
4. `COMPILE`
5. `SYNTHESIZE`
6. `INDEX`

The compile internally covers `EXTRACT -> RECONCILE -> MEDIATE -> UNIFY` and method rendering. The stages record progress, use job rows and write persistent synthesis packs. This is much stronger than returning “accepted” from an API while doing no work.

The job dispatcher in `app/jobs/dispatch.py` has genuine PostgreSQL queue semantics:

- `FOR UPDATE SKIP LOCKED` claims;
- leases;
- retries and backoff;
- dead letters;
- expired-lease recovery;
- orphan backfill;
- queue metrics.

One general-use-case limitation is hidden in the first stage: `PROFILE` raises an error when it finds no discovered tables. A product containing only documents therefore cannot use this standard end-to-end build, even though the ontology engine can propose document-grounded concepts. The stated LT Foods example includes a database, so it avoids this failure, but a complete Context Layer should support document-only products through the same governed lifecycle.

### 5.5 Structured document evidence

The document path is one of the most valuable improvements.

`app/connect/documents.py` uses a structured converter and produces passages with headings, order and page anchors where possible. The graph compile path stores the Document concept first and its passages afterward. If extraction fails, the failure is recorded rather than silently pretending the file was processed.

The ontology document pass:

- treats document contents as untrusted prompt data;
- uses fences to reduce prompt-injection risk;
- extracts entities, glossary terms, business rules and metrics;
- requires a passage ID and an exact quote;
- verifies that the quote actually appears in the passage;
- records degraded model batches and their reasons;
- runs document batches with bounded concurrency;
- preserves deterministic result order.

This is a real semantic-processing backbone, not plain vector chunking.

### 5.6 Evidence-grounded ontology proposals

The ontology engine has a defensible design:

- it first builds a deterministic estate profile;
- it separates database evidence from model-generated meaning;
- schema proposals must resolve to real tables and columns;
- document proposals must resolve to real passages and exact quotes;
- proposed relationship verbs are constrained by a registry;
- tenant/product profiles can narrow allowed predicates;
- schema and document entities are reconciled;
- document-only concepts can be proposed;
- aliases and terminology are preserved;
- all ontology results remain proposals until governed acceptance.

This is much better than asking an LLM to “generate an ontology” from a giant prompt and accepting the JSON directly.

### 5.7 Semantic mappings and normalization contracts

The new normalization layer in `app/semantic/normalize.py` has good safety properties:

- it separates identifiers from numeric measures;
- it recognises temporal, numeric, boolean and text families;
- it refuses to assume the timezone of naive timestamps;
- it refuses to assume a currency for an ambiguous monetary column;
- it records raw and canonical samples;
- it versions the transform;
- it preserves a steward-confirmed answer on later builds;
- it opens review items for real ambiguity.

`helix_semantic_mappings` also gives concepts column-level grounding. That is important for lineage and for narrowing Pulse blast radius.

### 5.8 Knowledge graph, temporal model and provenance

The graph layer contains substantially real functionality:

- typed node and edge registries;
- technical, business and semantic layers;
- concept revisions;
- effective and recorded time;
- lineage and source evidence;
- proposal states;
- graph impact and diagnostics;
- passages and retrieval traces;
- ledgered changes;
- terminology and aliases.

The bitemporal design and accepted-versus-proposed split are especially valuable. They support questions such as “what did the product know at that release?” and “what changed after this source update?”

### 5.9 Releases and OKF

The OKF implementation is real. It renders a bundle, records per-file hashes and a manifest, stores a generation and source digest, then reads the rendered archive back for graph/retrieval behavior. This round trip is a strong design choice because it tests the artifact being released, not merely the source tables from which it was made.

Release, attestation and trust concepts are also present. That gives the product a credible “compiled Context Product” story.

### 5.10 Product consumption

There are real REST `/v2` and MCP product-consumption paths. Both are intended to pass through the same grant/policy decision rather than implementing separate security models.

The platform supports:

- server-side `ask` retrieval and synthesis;
- primitive search/index/get/metrics/traverse operations;
- product and release/stage coordinates;
- service accounts and short-lived consumer tokens;
- grants and scopes;
- daily quotas;
- citations, traces and refusal outcomes;
- gated bundle export.

The Agent Builder component exists and supports ask, search, get, index, metrics and traversal operations. Its 21 tests passed.

---

## 6. Semantic backbone compared with the desired pipeline

The earlier desired pipeline was:

```text
Sources -> ingest -> parse -> normalize -> split -> extract
-> conflict/dedup -> KG -> ontology/reasoning/provenance/context
-> stores -> export/visualization/services
```

The revamped product now maps to it as follows.

| Backbone stage | Current AgentHelix state | What is still missing |
|---|---|---|
| Sources | Real connector registry and catalogue | Live proof and deeper enterprise connector operations vary by connector. |
| Ingest | Real for PostgreSQL metadata/data reads and supported files | No durable per-document ingestion jobs; mixed-format gate mismatch; no mail formats. |
| Parse | Strong Docling conversion path for admitted files | PPTX/images/HTML are not admitted by the outer files connector; dependency packaging is inconsistent. |
| Normalize | Real column declarations and document normalization | Limited semantic normalization; no broad canonical master-data/entity resolution pipeline. |
| Split | Real structured passages, headings and page-aware selection | Corpus-wide ontology budget is too small for 1,000 documents. |
| Extract | Grounded schema and document extraction | Large schemas are truncated in prompts; no measured extraction accuracy on client data. |
| Conflict/dedup | Some schema/document merge, verification and mediation | No full cross-source probabilistic entity-resolution operating layer at large scale. |
| KG | Strong typed persistent graph | Scale and query performance are unbenchmarked. |
| Ontology | Real proposal engine, profiles, terms and governance | Profile authoring is not exposed; several profile fields are inactive; no partitioned large-estate merge. |
| Reasoning | Deterministic inference, constraints, rules and RDF/SHACL-related paths | Not a complete OWL/RDFS reasoning service; business-rule execution coverage varies. |
| Provenance | Strong | Needs live end-to-end evidence and operator views under real load. |
| Context | Strong retrieval assembly, pinned constraints and citations | Policy coverage defects and no complete governed data-query operation. |
| Stores | PostgreSQL/pgvector, OKF and Fuseki paths | Neo4j missing; large OKF object storage missing. |
| Export | OKF and governed export concepts | External export loses live policy; large bundle persistence blocks. |
| Visualization | Backend graph/Atlas surfaces exist | I did not find production proof for very large graph UX. |
| Services | REST, MCP and Agent Builder node exist | Power BI/data plane missing; live integration tests missing. |

This semantic backbone is now credible. It is not yet complete at enterprise volume.

---

## 7. Exact LT Foods pilot walkthrough

Assume the client provides:

- one or more Azure PostgreSQL databases;
- a directory of about 1,000 documents;
- PDF, Word, Excel, PowerPoint, images, HTML, EML and MSG files;
- an objective to build a rice-related Context Product for agents, workflows and Power BI.

### 7.1 Connecting Azure PostgreSQL

**Likely workable for a snapshot pilot.**

The connector can use PostgreSQL credentials and SSL, discover schemas and read metadata. It should work against Azure PostgreSQL when connectivity is correctly arranged.

Before a pilot, the following must be proven in the client environment:

- private endpoint/VNet or approved public firewall access;
- DNS resolution from the Helix runtime;
- SSL mode and CA behavior;
- a least-privilege read user;
- permissions for `information_schema` and the necessary catalogue views;
- statement-timeout behavior on large tables;
- secret rotation and failure handling;
- profiling impact on the client database.

No code audit can replace this connectivity rehearsal.

### 7.2 Discovering the database estate

**Mostly workable.**

Tables, views, columns and foreign keys can be discovered. Row estimates and bounded profiles can help build a technical graph. The composition plan generates entity, table-mapping, join and sensitivity items.

There are scale caveats:

- entity naming asks the model about only the first 40 tables and first 12 columns per table;
- ontology prompts render at most 40 tables and 24 columns per table by default;
- tables beyond those limits still exist in the technical layer but may receive mechanical rather than business-quality naming;
- there is no demonstrated partition-and-merge process for a warehouse with hundreds or thousands of tables;
- cross-source identity checks are deliberately bounded and are not a complete customer/master-data resolution system.

For a rice business, schemas may include procurement, farmers, varieties, lots, quality grades, mills, inventory, sales, logistics, export, pricing and finance. A single 40-table semantic window is unlikely to model the whole domain correctly.

### 7.3 Loading 1,000 documents

**Not reliable for the stated mix as-is.**

There are two entry choices.

#### Mounted folder

The local files connector walks recursively and caps discovery at 2,000 files. Therefore 1,000 files fit under its count limit.

But the path must exist on the machine/container running Helix. A path on a client laptop is not automatically visible to a cloud deployment. A client share must be mounted, copied to staging/object storage, or handled by a proper remote-source connector.

The files connector only admits:

- TXT, Markdown, RST and LOG;
- CSV and TSV;
- XLSX and XLS;
- PDF;
- DOCX.

It rejects or marks unsupported:

- PPTX;
- PNG/JPG/TIFF/BMP/WEBP;
- HTML/HTM;
- EML;
- MSG.

This is especially important because `app/connect/documents.py` does know how to convert PPTX, images and HTML. The problem is wiring: `app/connect/files.py` classifies them as unsupported, the plan excludes them, and they never reach the capable converter.

EML and MSG are not supported by either path.

There is a 64 MB per-file read limit in the files connector.

Files are identified by basename during `read()` and `profile()`. Two different subfolders containing `policy.pdf` can resolve to the wrong first matching file. The discovered schema/folder is available, but it is not used to disambiguate the read.

#### Browser upload

Browser upload accepts only the outer files connector’s extension list. It also caps a staging folder at:

- 200 files;
- 32 MB per file;
- 256 MB total.

Therefore one 1,000-file upload is impossible. Multiple batches/connections are possible, but that is an operational workaround, not a polished bulk-ingestion experience.

### 7.4 Parsing and indexing the documents

**Good for supported documents at moderate size; not proven for 1,000.**

Every planned document is read and converted during the compile stage. The converter can produce OCR/layout-aware passages. Passages are stored and later embedded in slices.

The important scale issue is that document compile is effectively sequential by connection and object. There is no durable child job per document, no document-level retry, no checkpoint after each document and no queue-based backpressure. If document 780 causes a long failure, the build cannot simply resume a durable item graph at document 781.

The ontology document extractor is concurrent, but that occurs after conversion and only over selected passages. It does not solve bulk-ingest durability.

### 7.5 Building the rice ontology and glossary

**Capable of producing a useful first draft; not capable of claiming complete coverage of 1,000 documents.**

All selected supported documents can become Document concepts and passages. Retrieval can index those passages.

However, ontology synthesis calls `profile.build(... max_passages=60)`. The 60-passage budget is shared across the entire product corpus. The new router distributes those slots more fairly and reports what was dropped, which is better than silently taking the first 60. It is still only 60 passages.

For 1,000 documents, many documents will receive no passage at all because the shared budget cannot give even one slot to every document. As a result:

- all successfully ingested documents may be searchable;
- only a very small sample informs automatic glossary/rule/metric/domain ontology synthesis;
- a key rice-quality policy, export specification or process document may be absent from the synthesized business model;
- the generated ontology cannot be called a complete interpretation of the corpus.

The correct large-corpus architecture is hierarchical:

1. extract document-level candidates and summaries for every document;
2. persist them with evidence;
3. merge within source/domain batches;
4. resolve duplicates and conflicts;
5. synthesize product-level ontology modules;
6. validate against competency questions and coverage targets.

AgentHelix currently performs a bounded product-level pass instead.

### 7.6 Human review and release

**Substantial, with one important inconsistency.**

Ontology output becomes persistent proposals for Atlas review. Accepted concepts use governed writers and releases can be attested.

But the standard build stage drafts and immediately approves its own composition plan using the acting user. It does not pause for an independent human review before compile. This is convenient for one-click builds, but the behavior is not the same as “Autopilot proposes a plan, a person reviews it, and only then compilation begins.”

Ontology proposals still wait for review, so governance is not absent. The composition gate is simply weaker than the product story suggests.

### 7.7 Agent and workflow consumption

**Promising and close to pilotable.**

The REST/MCP Gateway and Agent Builder node can expose product-scoped context to AI agents and workflows. The node supports the right basic operations and returns citations/traces.

Before client use, a live contract test must cover:

```text
create product -> build -> accept proposals -> release -> create service account
-> grant product -> obtain token -> Agent Builder asks question
-> answer cites the released product -> revoke grant -> access is refused
```

The node uses a 60-second synchronous HTTP timeout, while backend model synthesis can allow longer operations. Slow answer calls may therefore time out at the Agent Builder even when the backend is still working.

### 7.8 Power BI consumption

**Not built as a useful Power BI integration.**

The repository does not provide a Power BI custom connector, OData endpoint, XMLA/tabular semantic model, DirectQuery integration or DAX measure generation. The metrics registry contains semantic definitions and formulas, not a BI-ready data model with queryable rows.

The Gateway advertises a `data:query` scope, but there is no complete governed data-query operation that applies row filters and returns source data for BI.

Power BI could consume a custom REST bridge written specifically for a pilot, but that is new integration work. It should not be presented as a current product capability.

---

## 8. Ontology engineering: how good is it now?

### 8.1 What is strong

The revamped ontology pipeline has the right philosophy:

- domain meaning is not hardcoded into the platform;
- different products can carry different ontology profiles;
- database structure and business documents are both evidence sources;
- facts and model judgments are kept separate;
- every proposal must be grounded;
- relationships use a governed predicate vocabulary;
- established vocabularies can be adopted as priors;
- aliases and glossary terms become searchable terminology;
- accepted concepts and rejected proposals are distinct;
- business rules carry structured fields, not only prose;
- metrics are checked for missing inputs and computability;
- critic/verification passes exist;
- changes are designed to remain proposals until a steward accepts them.

This is a genuinely good foundation.

### 8.2 Why different business use cases are not automatically solved

A generic engine must be configured for each domain. Rice procurement, payroll, insurance claims and healthcare do not share:

- entity identity rules;
- relationship vocabulary;
- unit systems;
- code sets;
- event/grain interpretation;
- privacy classes;
- quality thresholds;
- regulatory vocabulary;
- metric definitions;
- conflict precedence;
- required competency questions.

AgentHelix now has an `OntologyProfile` with domain, subdomain, purpose, scope, intended decisions, stakeholders, standards, allowed predicates, naming conventions, identity rules, association policy, languages/locales and privacy policy.

That is the right data model. It is not yet a complete product feature.

I found no normal API/UI for a steward to create, edit, review and activate these profiles. Tests insert profile rows directly. In normal product use, that makes the feature effectively database-admin-only.

Only part of the profile currently affects execution:

- domain, purpose, intended decisions, standards and some naming settings reach prompts;
- allowed predicates narrow the relationship vocabulary;
- identity rules are stored but are not a working identity-resolution policy;
- association policy is stored, but the associative-class detector is not called by the build;
- privacy policy is stored but is not connected to the Gateway policy engine;
- stakeholders do not drive approvals;
- default language and locales do not form a multilingual normalization/extraction process.

### 8.3 Normalization is narrower than its name suggests

The current normalization stage is useful for data-type semantics, especially timestamps and money. It is not yet a universal semantic normalization layer.

It does not comprehensively handle:

- address and geography normalization;
- units and conversions such as kg, quintal, tonne, bags and moisture percentage;
- product/variety master data;
- party/customer/supplier identity resolution;
- multilingual terms and transliteration;
- code-set mapping;
- fuzzy entity resolution across ERP and documents;
- conflicting definitions with source precedence;
- canonical event and grain models;
- ontology module version compatibility.

There is also a concrete wiring defect: `_lexicon(profile)` supports customer money terms from ontology naming conventions, but the build-time `declare()` call invokes `classify()` without passing the ontology profile. The documented domain override therefore does not currently affect normal builds.

### 8.4 Large-schema coverage is bounded

Two material limits remain:

- plan entity naming: first 40 tables, first 12 columns;
- ontology profile prompt: first 40 tables, first 24 columns.

These are sensible token controls, but they need a partition-and-merge layer. Without one, “bounded” becomes “incomplete” for a large estate.

### 8.5 Competency questions need to become acceptance tests

The engine returns basic generated competency questions and carries intended decisions in the profile prompt. That is not enough.

For an LT Foods pilot, the client should author questions such as:

- Which paddy or rice varieties were procured from each region and supplier?
- What is the accepted moisture range for each grade and process stage?
- How are procurement lot, milling batch, finished-goods lot and sales shipment related?
- Which policy and quality specification governs a lot at a given date?
- How is yield calculated, and which source columns support it?
- Which agents may see supplier price, employee, customer or export data?

Each release should run these as measurable tests: answerability, correct concepts, correct metric, correct temporal version, required citations and access-policy outcome.

### 8.6 Final ontology verdict

> AgentHelix now has a strong ontology proposal and governance foundation. It does not yet have the “best ontology engineering pipeline” because domain-profile authoring, large-estate partitioning, comprehensive normalization/entity resolution, multilingual behavior, policy enforcement and customer-specific evaluation are not complete.

That is not a reason to replace it. It is a reason to finish the operating loop around the strong core.

---

## 9. Business glossary, rules, metrics and domain knowledge

### 9.1 Business glossary

**Built as a governed proposal flow.**

Glossary terms can be extracted from documents with exact quotes and stored as reviewable concepts. Aliases and terms are indexed. This is useful.

Remaining gaps:

- ontology synthesis reads only the bounded passage sample;
- no full corpus coverage score says which documents were semantically processed;
- multilingual synonym handling is incomplete;
- no domain-owner workflow for bulk term import/reconciliation was proven;
- definition conflicts need stronger precedence and adjudication behavior.

### 9.2 Business rules

**Substantial.**

Document rules carry title, statement, applicability, condition, severity, effective date when explicitly stated, passage and quote. Rule evaluation/sweep machinery and governed writers exist.

Remaining gaps:

- not every natural-language rule can become an executable rule;
- no customer-scale validation shows false-positive/false-negative rates;
- temporal and exception logic will need richer structures for real policies;
- policy changes in a modified file are not currently detected end to end by Pulse.

### 9.3 Metrics

**Semantic metric definitions are built; universal metric execution is not.**

The ontology engine can propose metrics, ground inputs and flag missing columns. The metric registry and sanctioned computation/attestation concepts are useful.

But a metric definition is not automatically a trusted SQL query, DAX measure or BI semantic-model measure. Before a metric such as milling yield, broken percentage, inventory aging or procurement cost can power Power BI, it needs:

- a precise grain;
- source mappings;
- filters and dimensions;
- time semantics;
- unit/currency conversions;
- executable SQL or a semantic query plan;
- test fixtures and expected results;
- access policy;
- refresh/freshness behavior;
- release attestation.

AgentHelix has parts of this chain, not the whole BI execution chain.

---

## 10. Pulse: the actual dynamic-update state

Pulse has improved, but this is still the largest difference between the product promise and the active runtime.

### 10.1 What is real

The platform has:

- change-event records;
- capture tiers and freshness concepts;
- a periodic worker sweep;
- scheduled structural rediscovery by tier;
- event risk classification;
- safe refresh, proposal, review and blocked outcomes;
- semantic mappings for impact narrowing;
- derivation jobs;
- review gating for meaning-level changes;
- re-embedding and synthesis queueing;
- quality snapshots.

This is a good control-plane design.

### 10.2 Database changes

| Database event | Current behavior |
|---|---|
| New table/view | Scheduled rediscovery can detect it as `object_added`. |
| New column | Detected by column-name set comparison. |
| Removed column | Detected for an object that is still returned. |
| Column type change | Not detected by the active comparison because it compares names, not types. |
| Removed table/view | Not marked disappeared by the active rediscovery flow. |
| New/updated rows | Not scheduled or captured. |
| Deleted rows | Not captured; the connector explicitly says watermark polling cannot observe deletes. |
| Logical replication/WAL | Not implemented as an active connector path. |

`app/pulse/events.py` contains `poll_watermark()` and `snapshot_diff()` helpers, but there are no application callers. `app/connect/spi.py` contains a richer `diff_schema()` helper, but the live discovery route uses its own simpler comparison.

The scheduler explicitly states that it only performs structural rediscovery and does not schedule row-level T4 polling because no cursor column is modelled.

Therefore a changing Azure PostgreSQL database is **not** handled end to end today.

This does not mean every row update should regenerate the ontology. It means the product must distinguish:

- data freshness that only affects live query results;
- exemplar/profile drift that affects descriptions or classifications;
- new values that affect terminology/entities;
- schema drift that affects semantic mappings;
- policy-sensitive changes that require review.

That distinction is not fully operational yet.

### 10.3 File changes

| File event | Current behavior |
|---|---|
| New supported filename | Eventually detected as a newly discovered object, normally on the T5 interval. |
| Modified contents, same filename | Not detected by the scheduled discovery comparison. |
| Deleted file | Not marked disappeared by the active discovery flow. |
| New unsupported file | Listed as unsupported, then excluded from the plan. |
| Newly discovered supported file | Creates drift and may queue synthesis, but it is not first converted into a Document/passages by the Pulse derivation path. |

The files connector’s `capture()` method produces a hash from path, size and modification time and claims deletion visibility. The scheduled sweep calls `discover_connection()`, not `connector.capture()`. The active discovery diff compares column-name sets such as `filename`, `extension`, `size_bytes` and `relative_path`, not their values. A changed file therefore looks structurally identical.

Even for a new file, synthesis cannot read content that has not yet passed through the document compile stage. Scheduled rediscovery can create the event, but the Pulse synthesis job does not perform document conversion/ingest first.

Therefore dynamic document Pulse is not complete.

### 10.4 Incremental recompilation

The downstream impact/risk/derivation design is good and avoids blindly rebuilding everything. The missing part is trustworthy upstream capture and materialization.

The intended incremental chain should be:

```text
source event/snapshot
-> durable content/version record
-> classify the change
-> extract only changed documents/objects
-> update passages/profiles/mappings
-> compute impacted ontology modules
-> propose or safely refresh
-> evaluate
-> steward approval when meaning changed
-> new release
```

AgentHelix currently has much of the second half and an incomplete first half.

---

## 11. Scale and performance

### 11.1 What has been designed well

- source walks and samples are bounded;
- document model calls are batched;
- document batches use a maximum of six concurrent workers;
- relationship, metric and document synthesis run concurrently after entities;
- embeddings run in slices of 2,000, up to 20 slices per build;
- jobs use database leases and retries;
- retrieval has node, frontier, hop and token budgets;
- content hashes and deterministic ordering reduce unnecessary change noise.

These are good engineering decisions.

### 11.2 Why 1,000 documents are not yet production-proven

- conversion is not a durable per-file work queue;
- the compile stage can run for a long time without a checkpoint between independent files;
- ontology profiling loads all candidate passage rows into memory before selecting 60;
- the 60-passage semantic budget is far below corpus size;
- no throughput benchmark reports pages/minute, OCR pages/minute, cost/document or failure rate;
- no retry policy exists at an individual document/batch artifact level;
- no load test proves PostgreSQL table growth, pgvector performance or Atlas responsiveness;
- browser upload cannot accept 1,000 files in one folder;
- the OKF archive cannot be stored inline above 64 MB and object-storage fallback is not implemented.

The archive limit may or may not be reached because the Document concept body is truncated while passages remain in PostgreSQL. It is still a real hard blocker for a sufficiently large product.

### 11.3 Worker lease defect

The queue lease is 300 seconds and `heartbeat()` exists. `app/jobs/worker.py` defines `HEARTBEAT_SECONDS = 60`, but the active worker never calls `dispatch.heartbeat()` while a handler is running.

A build or synthesis stage lasting longer than five minutes can lose its lease. A reaper can return it to the queue and another worker can start the same job while the original worker is still executing. This can cause duplicate model calls and competing writes.

This is a production blocker for long document builds.

### 11.4 Deployment readiness

The worker service and local runner exist. I did not find a completed Context Layer production Docker/Kubernetes deployment that proves API and worker processes, health checks, scaling, secrets and shutdown behavior together. One deployment descriptor still identifies a worker Dockerfile as planned.

The dependency story also needs correction:

- `pyproject.toml` puts Docling and `python-docx` in an optional `connectors` extra;
- RDF/SHACL dependencies are in an optional `graph` extra;
- `requirements.txt` includes `pypdf`, `openpyxl` and `sqlglot`, but not Docling or `python-docx`.

The local virtual environment currently has important optional libraries installed. A production image built only from `requirements.txt` will silently have less document capability than this development environment.

---

## 12. Security and CBAC

### 12.1 What is strong

The consumer-security foundation is thoughtful:

- organisation-scoped data and RLS;
- service accounts with hashed credentials;
- short-lived access tokens;
- per-product grants;
- stage pinning;
- operation scopes;
- expiry and revocation;
- daily quotas;
- sensitivity ceilings;
- masking and row-filter policy shapes;
- consumption calls and refusals recorded;
- maker/checker concepts;
- REST and MCP intended to share one policy enforcement point.

These are good building blocks for CBAC.

### 12.2 Critical human API identity problem

`app/api/deps.py:get_principal()` says that `X-Helix-Org`, `X-Helix-User`, `X-Helix-Role` and `X-Helix-Scopes` are development headers accepted only in development. The implementation does not check the application environment before accepting them.

When no bearer/platform session resolves, a caller can submit those headers and construct an arbitrary principal. RLS then scopes the database to the organisation asserted by that principal.

Unless a trusted ingress always strips these headers and blocks direct access—which is not enforced in this code—this is a tenant-impersonation risk. Production must fail closed and disable the development identity path.

### 12.3 Critical management authorization gap

`CapabilitiesClient` is implemented, but most management route modules do not use it. Builds, catalogue, compilers, consumers/grants, model catalogue, ontology, products, releases, rules, Pulse and steward routes generally depend on a principal/tenant session but do not consistently require an operation-level capability.

RLS answers “which organisation’s rows may this request touch?” It does not answer “may this user publish a release, create a grant, accept an ontology proposal or delete a source?”

The current route scan found capability integration mainly in selected platform, work and general API routes. This is not sufficient for an enterprise management plane.

### 12.4 Consumer policy defects

There are good policy primitives, but important wiring defects remain.

#### `get_concept` runtime failure

`MaskingPolicy._ORDER` is a tuple. `app/gateway/modes.py:get_concept()` assigns that tuple to `order` and calls `order.get(...)`. A tuple has no `get` method. That operation can fail with `AttributeError` instead of returning a concept or redaction stub.

Other index/search code correctly calls `masking.may_read()`, which makes the remaining stale line more obvious.

#### Field masking is not connected

`apply_masking()` is implemented in `app/gateway/pep.py`, but I found no production caller. A stored field-masking policy therefore does not guarantee that response payload fields are actually masked.

#### Row filters are not connected to a data query

`sql_predicate()` safely binds row-filter values, but it has no production caller. The Gateway advertises `data:query`, but the governed SQL operation that would use these filters is missing.

#### QPS is stored, not enforced

`qps_cap` is read with grants but no QPS limiter enforces it. Daily quota exists; requests-per-second protection does not.

#### Traversal and metadata disclosure

Traversal returns neighbor metadata without applying the same sensitivity transformation used by whole-concept retrieval. Search/index deliberately reveal that restricted concepts exist while hiding descriptions. That may be a valid policy, but it must be a tenant-configurable decision rather than an accidental global rule.

### 12.5 Classification is not fail-safe enough

Classification rules are tenant-owned and the default pack is opt-in. A fresh tenant can therefore have no rules.

During compile, concepts commonly receive `suggested_sensitivity` or fall back to `internal`. A default consumer masking policy also allows up to `internal`. Unrecognized PII that no rule detects can consequently be released as internal and readable.

The discovery response says classification is only a proposal and is not written to a concept, while compile copies the suggested value into concepts. The real behavior and the explanation disagree.

For a client pilot, unknown/unreviewed sensitivity should fail closed for consumption, especially for documents and sampled database content.

### 12.6 Is this true CBAC?

The current system is mainly a combination of:

- tenant isolation;
- product grant;
- consumer identity;
- operation scope;
- release stage;
- sensitivity ceiling;
- quota and expiry.

That is valuable. It resembles RBAC plus ABAC around Context Products.

For terminology, standard **ABAC** means **Attribute-Based Access Control**, not Agent-Based Access Control. An AI agent can be represented as a workload/subject with attributes, but “agent-based access control” should not replace the established meaning in product or security documentation. CBAC can be AgentHelix’s higher-level policy model built on RBAC/ABAC concepts.

A complete **Context-Based Access Control** model should make a decision from:

```text
subject + agent + product/release + requested operation
+ purpose/task + business process + concept/field classification
+ relationship context + jurisdiction/location + time
+ consent/legal basis + source obligations + risk
```

For example:

- a procurement agent may see supplier commercial terms only while performing an approved sourcing workflow;
- a quality agent may see lot-quality attributes but not supplier bank data;
- a general assistant may see a redacted supplier concept but not its price formula;
- a Power BI service identity may query only an approved aggregate at a certified release;
- an agent may traverse from shipment to lot but not from lot to employee unless its purpose permits it.

AgentHelix does not yet evaluate that full context. The ontology profile’s `privacy_policy` is not connected to the Gateway PEP, and policies are not uniformly enforced across search, get, traverse, metrics, SQL and export.

### 12.7 CBAC verdict

> The product has a strong starting policy architecture, but CBAC is not complete and should not yet be advertised as a finished security control.

---

## 13. FinOps

### Current state

The wider Core-Platform has a **partial generic FinOps foundation in AgentFabric**, but **Context Product FinOps is not implemented**.

AgentFabric contains:

- observability parsers for input/output tokens and provider-reported cost;
- trace aggregation into `total_cost_usd`;
- organisation- and department-level cost-limit records;
- monthly/quarterly/custom limit periods;
- warning and breach status calculation;
- warning/breach notification rows.

This is worth reusing. It means Core-Platform is not starting from zero.

It is not currently Context Product FinOps because the cost records are not keyed to Helix lake, Context Product, product version, build job, semantic stage, source or document. Helix model calls are not shown flowing into the AgentFabric trace store. Context Layer ingestion, ontology, embedding, release and Gateway usage therefore cannot be costed per product from this implementation.

AgentFabric also allows an `action_on_breach` value of `notify_and_block`, but the audited code calculates status and creates notifications; I found no execution-path enforcement that blocks a model/build request on that setting.

The model client can return prompt and completion token counts. Retrieval and ingestion have token budgets. Consumer calls record call count, latency and outcome. These are controls and raw ingredients, not FinOps.

I found no durable Context Layer implementation for:

- model token-usage ledger;
- model/provider rate cards with effective dates;
- input/output/cached/reasoning token price calculation;
- embedding cost;
- OCR/document-conversion cost;
- database scan cost;
- storage, vector-index, graph-store or object-store cost;
- network/egress cost;
- cost per product, build, release, source, document, job or consumer;
- budget reservation;
- budget alerts or automatic stops;
- showback/chargeback;
- currency/tax treatment;
- cost-quality trade-off reporting.

In several paths, the model wrapper’s rich completion result is reduced to `.text`, discarding usage from the downstream flow.

### What proper Context Product FinOps should contain

Every billable activity should write a usage event such as:

```text
org / workspace / lake / product / product_version
job / stage / source / document / consumer / request
provider / model / region / rate_card_version
input_tokens / output_tokens / cached_tokens
embedding_tokens / pages_ocr / bytes_scanned / compute_ms
estimated_cost / actual_cost / currency
quality_result / cache_hit / retry / failure
```

Then the product should expose:

- estimated cost before build;
- actual cost after each stage;
- cost per accepted concept and per covered document;
- cost of full versus incremental rebuild;
- cost by consumer/agent;
- monthly product budget and alerts;
- cost versus retrieval/answer quality;
- anomaly detection for loops, retries and runaway agents.

Until this exists, AgentHelix can control some token volume but cannot provide Context Product FinOps.

---

## 14. Features that are useful versus features ahead of their wiring

### 14.1 Features worth keeping and strengthening

These solve real enterprise problems and are not unnecessary complexity:

- tenant RLS and scoped sessions;
- accepted versus proposed facts;
- bitemporal concepts and edges;
- immutable ledger/provenance;
- product/release/stage coordinates;
- source and column evidence;
- passages with citations;
- semantic mappings;
- ontology profiles;
- registry-constrained edge types;
- review queue and attestations;
- OKF generations and digests;
- one PEP for REST and MCP;
- durable leased job queue;
- Pulse impact and risk classification;
- quality snapshots and competency/evaluation direction.

These are the commercial product’s backbone.

### 14.2 Features that currently exist mainly as a model, helper or future seam

These are not necessarily useless, but they should not be counted as completed customer capability:

- ontology-profile fields without authoring APIs and enforcement;
- associative-class detection used only by tests;
- ontology module/digest abstractions without a full build integration;
- file `capture()` hashes that the scheduler does not use;
- row watermark and snapshot helpers with no caller;
- richer schema diff helper bypassed by active discovery;
- Gateway field masking with no caller;
- row-filter SQL builder with no data-query caller;
- `qps_cap` without enforcement;
- `data:query` scope without the data operation;
- Neo4j registration without implementation;
- large-bundle `object_ref_id` design without object-store persistence;
- Power BI branding without a connector/query contract;
- FinOps token fields without a usage ledger.

### 14.3 A recurring engineering warning

Several module comments describe the desired fixed state more strongly than the active code supports:

- dev identity headers are documented as development-only but have no environment guard;
- the worker describes heartbeat timing but never sends a heartbeat;
- the file connector claims snapshot/deletion detection, while the scheduler never calls its capture method;
- the upload route says a mounted folder has “no upload limit,” while the connector walk stops at 2,000 and files above 64 MB are excluded;
- normalization documents customer money-vocabulary overrides, but the build does not pass the profile;
- discovery says sensitivity is not written to concepts, while compile uses the suggestion;
- the Gateway has comments about a fixed tuple-order bug in one operation, while `get_concept` still contains that bug.

The comments are often excellent architecture notes, but they cannot be used as completion evidence. Tests must assert the claimed behavior through the public path.

---

## 15. What is missing for different business use cases

No platform can contain every industry ontology by default. A good platform must provide a repeatable domain-onboarding contract.

AgentHelix needs the following operating process for each use case:

1. Define domain, boundaries and intended decisions.
2. Import/adopt reference vocabularies and code sets.
3. Define identity, grain, unit, currency and temporal rules.
4. Define sensitive classes and legal/purpose restrictions.
5. Select authoritative sources and conflict precedence.
6. Author competency questions and expected answers.
7. Build technical, business and semantic modules independently.
8. Evaluate coverage, consistency and groundedness.
9. Have named domain owners approve changes.
10. Publish and monitor a versioned product.

For the rice scenario, useful domain modules might be:

- suppliers/farmers and procurement;
- crop, season, variety and geography;
- paddy/rice grade and quality specifications;
- lot, batch, mill and transformation/yield;
- inventory and warehouse;
- sales/customer/channel;
- logistics/export/shipment;
- finance/costing/pricing;
- policies, certifications and compliance.

The platform should not attempt to synthesize all of these in one prompt. Each module needs source scope, terminology, predicates, rules, tests, owner and version. Product-level concepts can then connect modules through governed bridge mappings.

---

## 16. Priority defects and risks

### P0 — fix before exposing real client data

1. **Disable asserted development headers in production.** Fail closed unless a real session/service identity is validated.
2. **Add capability checks to every management operation.** In particular: source management, build, proposal acceptance, product/release publishing, grant management, model management and export.
3. **Fix Gateway `get_concept` sensitivity handling.** Use the single tested `may_read()` path.
4. **Apply policy consistently.** Search, get, traverse, metrics, SQL, answer synthesis and export need one enforcement contract.
5. **Make unknown/unreviewed classification fail closed.** Do not treat unidentified customer data as safe internal content.
6. **Implement worker heartbeat or redesign stage leases.** No long build should be re-leased while still running.
7. **Run all RLS/security/migration/queue tests against disposable PostgreSQL in CI.** Skipped tenant-isolation tests cannot be accepted for production.
8. **Build a production runtime artifact.** API, worker, migrations, optional dependencies, health probes, secrets and storage must be reproducible.

### P0 — fix before promising the stated 1,000-document pilot

1. Unify admitted extensions with the structured document converter.
2. Add EML and MSG parsing, including attachments and message metadata.
3. Use stable source IDs based on relative path, not basename.
4. Turn each document/version into a durable resumable job.
5. Add content hashes and idempotent document versions.
6. Build corpus-wide extraction/merge instead of a 60-passage product sample.
7. Add object storage for original files, extracted artifacts and large OKF bundles.
8. Benchmark a representative 1,000-document corpus, including scans and corrupt files.

### P0 — fix before claiming dynamic Pulse

1. Model and configure a cursor strategy for T4 database polling.
2. Add PostgreSQL logical replication/Debezium or an explicit polling alternative.
3. Track row inserts, updates and deletes where promised.
4. Detect table deletion and column type changes.
5. Wire the files connector’s snapshot into the scheduler.
6. Detect created, modified, moved and deleted files.
7. Convert changed files before semantic derivation runs.
8. Persist source checkpoints and make capture replayable/idempotent.
9. Prove that only impacted documents/modules are reprocessed.

### P1 — semantic quality

1. Add ontology-profile authoring, review, activation and version APIs/UI.
2. Make every profile field operational or remove it from the promise.
3. Partition large schemas and corpora into ontology modules.
4. Add cross-module reconciliation and deterministic merge rules.
5. Implement robust entity resolution and identity policies.
6. Add unit, geography, code-set and master-data normalization.
7. Add multilingual term, synonym and transliteration support.
8. Make client competency questions executable release gates.
9. Establish golden datasets and measure precision, recall, groundedness and rule accuracy.
10. Report source/document/schema coverage, not just proposal counts.

### P1 — consumption

1. Complete governed `data:query` with row filters, masking and query limits.
2. Add a Power BI connector or OData/tabular semantic contract.
3. Generate/query certified measures rather than exposing only definitions.
4. Add pagination and output budgets consistently.
5. Reconcile Agent Builder timeout with backend answer duration.
6. Add a live release-to-Agent-Builder integration test.
7. Test MCP and REST for identical authorization and output behavior.

### P1 — FinOps

1. Persist every model/embedding/OCR usage event.
2. Version provider rate cards.
3. Attribute costs to product, version, job, stage, source, document and consumer.
4. Add budgets, alerts and hard/soft stops.
5. Show full-build versus incremental-build savings.
6. Report cost per accepted concept, covered document and successful consumer answer.

### P2 — later expansion

1. Neo4j compiler, only when a customer requirement justifies it.
2. Broader reasoners, only with explicit use cases and evaluation.
3. More connectors after PostgreSQL/files/S3 are operationally solid.
4. Advanced visual analytics after large graph performance is measured.
5. Marketplace/plugin breadth after the core Gateway contract is stable.

---

## 17. Recommended implementation roadmap

### Phase 0 — Truth and safety gate

**Goal:** Make the current claims testable and safe.

Deliverables:

- production-only identity configuration that cannot accept dev headers;
- route-to-capability matrix enforced in code;
- PostgreSQL-backed CI with migrations, RLS and cross-tenant negative tests;
- Gateway policy contract tests for every operation;
- fixed worker heartbeat and duplicate-execution test;
- reproducible API/worker container images with connector and graph extras;
- one full smoke test from connection through release and revocation;
- operational runbook and client-data deletion procedure.

Exit criteria:

- a user from organisation A cannot read or mutate organisation B using any route/header combination;
- a creator cannot perform steward/admin actions;
- a five-to-fifteen-minute job cannot be claimed twice;
- a revoked service account is refused over both REST and MCP;
- no required integration suite is skipped in CI.

### Phase 1 — Universal document ingestion

**Goal:** Reliably ingest the stated 1,000-document mix.

Deliverables:

- one canonical extension/MIME registry used by upload, discovery, planning and conversion;
- PDF, DOCX, XLS/XLSX, PPTX, images and HTML wired end to end;
- EML/MSG parser with attachments, thread metadata and provenance;
- file identity from source connection plus normalized relative path;
- SHA-256 content version and deduplication;
- durable per-document jobs with retry, quarantine and resume;
- object storage for originals and extracted artifacts;
- OCR language configuration;
- malware/content-type validation and archive-bomb protection;
- extraction status/coverage dashboard.

Exit criteria:

- a 1,000-file benchmark finishes after injected worker restarts without restarting successful files;
- duplicate basenames ingest as distinct documents;
- changed files create new versions and deleted files retire old ones;
- every source file ends as succeeded, degraded, quarantined or failed with a reason—never silently absent.

### Phase 2 — Complete Pulse capture

**Goal:** Make “dynamic Context Product” a true runtime feature.

Deliverables:

- PostgreSQL CDC strategy per connection: WAL/change feed where possible, explicit watermark/snapshot otherwise;
- configured cursor, primary key and delete semantics per entity;
- file listing snapshots and content versions;
- schema comparison including objects, columns, types, constraints and views;
- durable capture checkpoints;
- changed-document conversion before semantic derivation;
- impact mapping from source column/passage to ontology module and release;
- debounce/coalescing and replay;
- freshness SLO dashboards based on actual capture.

Exit criteria:

- automated tests cover table/column/type/view changes and row insert/update/delete;
- file add/modify/move/delete each produce the correct product effect;
- an unchanged source causes no LLM work;
- an isolated changed document does not rebuild unrelated modules;
- every event is traceable from source checkpoint to released version.

### Phase 3 — Scalable ontology engineering

**Goal:** Produce complete, domain-specific semantic models rather than bounded samples.

Deliverables:

- ontology-profile authoring and approval surface;
- modular extraction by database domain/document group;
- persisted document-level semantic candidates;
- hierarchical merge and conflict queues;
- entity-resolution service driven by governed identity rules;
- units, currencies, calendars, geographies and code-set normalization;
- reference ontology import/alignment workflow;
- multilingual terms and aliases;
- competency-question registry;
- coverage, groundedness, consistency and stability evaluations;
- product release gate based on customer-agreed thresholds.

Exit criteria:

- every in-scope table and document has a recorded semantic-processing status;
- no source is omitted merely because it falls outside a prompt window;
- all accepted concepts have admissible evidence;
- intended client decisions meet agreed answer/citation accuracy;
- repeat builds over unchanged inputs produce stable output and near-zero model cost.

### Phase 4 — Complete CBAC

**Goal:** Enforce context-aware access consistently.

Deliverables:

- formal policy input model: human/service/agent, task, purpose, workflow, product/release, operation, concept/field, time, location and legal basis;
- policy decision ID attached to every response and trace;
- one enforcement library used by search/get/traverse/metrics/query/ask/export;
- relationship-aware traversal rules;
- purpose-bound and workflow-bound grants;
- fail-closed unknown classification;
- policy simulation and steward explanation;
- decision caching with safe invalidation;
- negative/adversarial security test suite.

Exit criteria:

- the same request receives the same decision over REST, MCP, Agent Builder and Power BI;
- restricted values cannot leak through titles, relationships, metrics, citations or errors;
- policy changes revoke access without rebuilding the product;
- every allow and deny is explainable and auditable.

### Phase 5 — Data and BI consumption

**Goal:** Move from context retrieval to governed semantic data consumption.

Deliverables:

- governed query API with allowlisted source mappings, SQL parsing, limits, row filters and masking;
- certified metric execution;
- semantic dimensions and time behavior;
- Power BI custom connector or supported OData/tabular endpoint;
- release-aware datasets and refresh semantics;
- query lineage from dashboard value to metric, source columns and product release;
- BI service-principal grant workflow.

Exit criteria:

- a Power BI visual can query a certified rice metric under a service grant;
- row/context policies affect results correctly;
- a user can trace a number back to source and definition;
- revoked or expired grants stop refreshes.

### Phase 6 — FinOps and capacity

**Goal:** Know and control the cost of every Context Product.

Deliverables:

- durable usage/cost ledger;
- versioned rate cards;
- pre-build estimate and post-build actual;
- per-product and per-consumer budgets;
- cost dashboards and alerts;
- storage/compute/egress attribution;
- cost-quality evaluation;
- benchmark suite for small, medium and large products;
- load, soak, failover and recovery tests.

Exit criteria:

- finance can explain the monthly cost of one product and one consumer;
- an operator sees whether incremental processing saved cost;
- budget enforcement prevents a runaway build/agent loop;
- published capacity limits are backed by measurements.

---

## 18. What pilot can safely be offered today?

### 18.1 A constrained proof-of-value: conditional go

A pilot can proceed if it is explicitly scoped as a supervised proof of value:

- one Azure PostgreSQL database or a small number of known schemas;
- supported file types only, or pre-convert PPTX/images/HTML/mail before loading;
- preferably tens to low hundreds of priority documents for ontology synthesis, while the rest are treated as retrieval corpus;
- manual rebuild/refresh instead of promising live CDC;
- one worker or careful lease-reaper controls until heartbeat is fixed;
- classification rules imported and reviewed before release;
- no sensitive production data until identity/capability issues are fixed;
- agents/workflows through a tested grant;
- Power BI treated as future/custom integration, not native capability;
- engineering staff monitoring each stage;
- an explicit accuracy workshop with client SMEs.

This can demonstrate real value: catalogue, technical graph, cited documents, first ontology/glossary/rule proposals, review, OKF release and agent consumption.

### 18.2 The full scenario stated in the question: no-go today

Do not currently promise all of the following together:

- all 1,000 mixed-format documents processed automatically;
- full semantic interpretation of the corpus;
- continuous database row CDC;
- automatic modified/deleted document handling;
- incremental recompilation with no unnecessary work;
- native Power BI semantic consumption;
- complete CBAC;
- FinOps;
- unattended multi-worker production reliability.

The source code does not support that combined promise yet.

### 18.3 Enterprise production: no-go until acceptance gates pass

Production readiness should require:

- security penetration and tenant-isolation tests;
- disaster recovery and backup/restore;
- production worker deployment and failover;
- client-scale benchmark;
- source capture correctness;
- semantic accuracy benchmark;
- full policy-path tests;
- audit/export/legal review;
- FinOps and operational SLOs.

---

## 19. Suggested LT Foods pilot design after the P0 fixes

### Step 1 — Scope the domain

Start with one business outcome, not “all rice context.” For example:

> Build a Procurement and Quality Context Product that relates supplier, procurement lot, variety, grade, test result, mill batch and governing quality specification.

Define 15–30 competency questions and access scenarios before ingestion.

### Step 2 — Prepare sources

- connect a read-only Azure PostgreSQL replica or approved endpoint;
- inventory schemas and select only relevant tables/views;
- copy documents into object storage or a mounted read-only share;
- validate MIME types and hashes;
- process all formats through the same canonical document pipeline;
- identify sensitive and legally restricted material.

### Step 3 — Configure the semantic contract

- activate an ontology profile;
- define domain modules;
- define lot/batch/supplier identity rules;
- define units and conversions;
- define allowed predicates;
- import quality-grade and variety vocabularies;
- define source precedence;
- configure classification and CBAC policy.

### Step 4 — Build in modules

Process procurement, quality, inventory and policy documents as separate modules. Extract every document into persistent candidates, then merge at product level. Do not rely on one 60-passage product prompt.

### Step 5 — Review and evaluate

Client SMEs should review:

- wrong/missing entities;
- relationship direction and meaning;
- duplicated terms;
- business rules and exceptions;
- metrics and units;
- effective dates;
- privacy/access classifications.

Run the competency questions and record expected versus actual concepts, facts, citations and denials.

### Step 6 — Release and consume

- publish a signed/attested version;
- grant a non-production Agent Builder service identity;
- run agent workflows against that pinned version;
- demonstrate revocation and refusal;
- add Power BI only after a governed metric/data query path exists.

### Step 7 — Demonstrate change

For the pilot, demonstrate one controlled change of each type:

- one new database column;
- one changed database row;
- one deleted row;
- one new document;
- one modified policy;
- one removed document;
- one accepted ontology proposal;
- one denied sensitive query.

The pilot should not be considered complete until the correct incremental behavior is visible for each.

---

## 20. Final answer to each question

### Does the product cover everything needed for a proper semantic model/context layer?

**No, not everything.** It now covers a large and important portion: governed graph, evidence, ontology proposals, releases, retrieval and consumption. Dynamic capture, large-corpus semantic coverage, universal domain normalization, complete access enforcement, BI data consumption, FinOps and production operations remain incomplete.

### Will it work for different business use cases?

**The architecture can support different domains, but reliable behavior is not automatic.** Each use case needs an authored ontology profile, identity/unit/time/privacy rules, reference vocabularies and competency tests. Several profile fields are not operational today.

### Can it connect to Azure PostgreSQL?

**Probably yes for normal PostgreSQL access over SSL, subject to network and permissions.** This must be proven in the client environment. Azure-specific production identity/network operations are not demonstrated.

### Can it handle 1,000 mixed documents?

**Not end to end in the stated format mix.** The count fits the folder walk, but PPTX/images/HTML are blocked by the outer connector, EML/MSG are unsupported, ingest is not durable per file, and ontology synthesis sees only up to 60 passages across the product.

### Will large customer volume be handled?

**There are useful bounds and concurrency controls, but no evidence yet for a production capacity claim.** A benchmark and architectural changes to document jobs, ontology partitioning and object storage are required.

### Will new and changing directory documents be handled in Pulse?

**Not correctly end to end.** New names may be discovered later. Modified contents and deletions are not handled by the scheduled path, and a newly discovered file is not converted before synthesis.

### Will changing database data be handled in Pulse?

**Schema additions are partially handled. Row changes are not.** There is no active scheduled watermark polling, logical replication or delete capture.

### Are business glossary, domain knowledge, rules and ontology present?

**Yes, as real grounded proposal and governance features.** Their completeness over a large corpus and their accuracy in a new domain are not yet proven.

### Are metrics present?

**Metric semantics and proposals are present. A universal executable BI metric layer is not.**

### Is security present?

**The database and consumer foundations are strong, but there are production-critical identity, authorization, classification and policy-wiring gaps.** It is not safe to call the whole platform production-secure yet.

### Is CBAC present?

**Only as a foundation.** Product grants, scopes, sensitivity and stage context exist. Full purpose/task/relationship/legal context policy, uniformly enforced across every operation, does not.

### Is FinOps present?

**Partially in AgentFabric, but not for Context Products.** AgentFabric has trace-cost aggregation and organisation/department cost-limit notifications. Helix does not persist and attribute build/embedding/OCR/consumption cost per product, and the advertised blocking action is not wired into execution.

### Can agents and workflows consume it?

**Yes in code, and this is one of the more pilot-ready paths.** A live integrated deployment test is still required.

### Can Power BI consume it properly?

**No, not as a native governed semantic/data source today.** A new connector/query layer is required.

### Is anything unnecessary?

The main architectural concepts are useful. The issue is not that the product has too much semantic governance. The issue is that some later-stage abstractions are being counted before their wiring is complete. Finish security, ingestion, Pulse, scale and evaluation before expanding Neo4j, additional reasoners or more connector breadth.

---

## 21. Final opinion

The revamped AgentHelix Context Layer is now a serious product foundation. Its strongest distinction is not one particular extraction algorithm. It is the combination of semantic processing with product scope, evidence, temporal state, review, release, policy and consumption. That is the correct architecture for an enterprise Context Product.

The weakest part is still the operational seam between a changing real-world estate and that governed semantic core. The platform can model and govern meaning once evidence is inside it. It cannot yet reliably ingest every promised format at scale, observe every important source change, process only the affected material, and prove the released result under production security and cost controls.

The right next move is not another broad feature expansion. It is to make one demanding vertical slice indisputably work:

```text
Azure PostgreSQL + 1,000 mixed documents
-> durable complete ingestion
-> modular grounded ontology
-> SME evaluation and approval
-> attested release
-> secure agent and Power BI consumption
-> real incremental database/file change
-> measured cost and quality
```

When that slice passes repeatable acceptance tests, AgentHelix can credibly claim to be an end-to-end Context Layer platform. Today it is a strong governed semantic platform in late prototype/early pilot engineering, with several production blockers still open.

---

## 22. Main source evidence

The most important files behind this assessment are:

- `app/main.py` — application lifecycle and mounted route surface.
- `app/api/deps.py` — human identity, tenant session and capabilities seam.
- `app/api/build_routes.py` — connections, discovery and active schema-drift comparison.
- `app/api/upload_routes.py` — browser upload formats and limits.
- `app/connect/__init__.py` — registered connectors.
- `app/connect/postgres.py` — PostgreSQL discovery/profiling/read behavior.
- `app/connect/files.py` — folder discovery, accepted formats, caps and unused content capture.
- `app/connect/documents.py` — structured document conversion and OCR-capable format set.
- `app/connect/spi.py` — connector contracts and unused richer schema diff.
- `app/autopilot/compose.py` — plan generation, document taxonomy and prompt bounds.
- `app/build/stages.py` — six-stage build and automatic plan approval.
- `app/jobs/dispatch.py` — queue leasing, retry, reaping and heartbeat function.
- `app/jobs/worker.py` — worker handlers and missing heartbeat call.
- `app/graph/compile_stages.py` — document conversion, passage storage and serial object compile.
- `app/graph/ontology_engine/profile.py` — estate profile, 40-table prompt and 60-passage budget.
- `app/graph/ontology_engine/engine.py` — concurrent ontology proposal passes and persistence path.
- `app/graph/ontology_engine/documents.py` — cited glossary/rule/metric/entity extraction.
- `app/semantic/normalize.py` — data-type declarations and profile wiring gap.
- `app/ontology/profile.py` — domain profile and currently inactive fields.
- `app/ontology/associative.py` — associative detection not wired into build.
- `app/ontology/terms.py` — terminology index.
- `app/pulse/schedule.py` — structural-only scheduling.
- `app/pulse/sweep.py` — scheduled rediscovery.
- `app/pulse/events.py` — change helpers without runtime callers.
- `app/pulse/execute.py` — impact action and synthesis queueing.
- `app/gateway/identity.py` — consumer identity, grants and scopes.
- `app/gateway/pep.py` — policy decisions, masking and row-filter helpers.
- `app/gateway/modes.py` — ask/primitives and `get_concept` sensitivity bug.
- `app/compile/method_okf.py` — OKF generation and 64 MB inline limit.
- `app/compile/method_neo4j.py` — explicit unimplemented compiler.
- `app/api/consumer_routes.py` — grant surface and advertised `data:query` scope.
- `pyproject.toml` and `requirements.txt` — dependency packaging mismatch.
- `agentfabric/backend/base/agentcore/components/context_product/context_product_node.py` — Agent Builder integration.
- `agentfabric/backend/base/agentcore/api/observability/` — generic agent trace/token/cost aggregation.
- `agentfabric/backend/base/agentcore/api/cost_limits.py` — organisation/department cost-limit status and notifications, not Helix product attribution or blocking.

This report intentionally treats executable behavior and test evidence as authoritative when comments, models or product language say more than the active path does.

# AgentHelix Context Layer — verified current state

**Audit date:** 14 August 2026  
**Scope:** `contextlayer/core` only, including its application source, migrations, tests, dependency manifest, and the local execution environment. This is a source-level implementation audit, not a claim that a production deployment, external connector, or user interface has been exercised successfully.

## Executive conclusion

AgentHelix is **not merely a hard-coded concept or a UI shell**. It already contains a substantial, persistent context-platform control plane: tenant/product scoping, catalogue and connection records, profiling and drift records, ontology proposal and review flows, governed graph authoring, reconciliation, bitemporal graph reads, compiled releases, retrieval, gateway/MCP surfaces, and a concrete OKF compiler.

The accurate current description is:

> A serious **partially operational Context Layer backend**, with a credible PostgreSQL-to-governed-graph-to-OKF/release path, but without evidence yet of a fully deployed, continuously running, all-connectors, all-backends production system.

The main difference between “implemented” and “ready as a product” is operational completeness. Several important components are real code but still need installed optional dependencies, a durable worker/scheduler topology, integration tests against real systems, and UI/Agent Builder wiring outside this repository.

## How to read the status labels

| Label | Meaning in this audit |
|---|---|
| **Built** | A substantive implementation exists, with persistent models and/or executable service/API code. |
| **Partial** | Core logic exists, but a deployment dependency, adapter, worker, or key path is deliberately incomplete. |
| **Not built here** | The source explicitly says it is not implemented, or the required integration is absent from this repository. |
| **Unverified at runtime** | Source exists, but this audit did not prove it against a live service or a passing full test suite. |

## Lifecycle coverage at a glance

| Product capability | Status | What is actually present | Important qualification |
|---|---|---|---|
| Context products, lakes, versions, lifecycle | **Built** | Product/lake/version models, release state and APIs in `app/models/lifecycle.py` and `app/api/product.py`/`release.py`. | Production workflow and permissions still need full integration tests. |
| Context Connect / source catalogue | **Built / partial by connector** | Connections, credentials, discovered objects, samples, profiles, drift and classifications are persisted. PostgreSQL is concrete. | MySQL, MongoDB and object-store paths require optional packages and live verification. |
| Model Catalogue and model selection | **Built** | Model registry, model client/selection, consumer/use records and embedding/retrieval links are implemented. | Provider credentials, quotas, model availability and quality are runtime concerns. |
| Data profiling, ER/source lineage | **Built** | Profiling, discovered-object records, source evidence, column lineage, constraints and registry structures exist. | The quality of generated results depends on connection access and model availability. |
| Compose / Context Agent | **Built as governed proposal automation** | The autopilot and ontology engine extract, propose, verify, queue and stream work. | It is intentionally not an unchecked autonomous writer of certified ontology. |
| Ontology, business/technical graph, reconciliation | **Built** | Ontology drafts, predicate registration, source evidence, typed relationships, reconciliation proposals/decisions and deterministic checks exist. | More advanced analytics/reasoning and broader ontology standards remain opportunities. |
| Atlas and human-in-the-loop review | **Built on the backend** | Atlas queue, proposals, diffs, certification, quality snapshots, saved views and steward APIs are present. | A polished visual renderer is not proven from this backend-only audit. |
| Authoring of glossary/rules/policies/metrics | **Built as governed change workflows** | Graph/document authoring, rules, decisions, proposals and evidence structures are present. | Review/acceptance UX and document parsing must be validated in the deployed app. |
| Pulse incremental change handling | **Partial** | Events, watermarks, schema/snapshot diffs and derivation-job logic are real. | No continuously running scheduler, queue worker, or production CDC connector service was found. |
| Google OKF compilation | **Built / interoperability partially verified** | Concrete OKF ZIP/bundle generation, reader, writer, exporter, conformance and trust code exist. | Release interoperability and generated-artifact tests should still be automated. |
| Direct PostgreSQL compilation | **Built** | `app/compile/method_pg.py` implements a direct PostgreSQL path. | Must be exercised against real target databases. |
| Apache Fuseki compilation | **Partial** | A compiler path exists. | It falls back in-process when no endpoint is registered, so external durable Fuseki operation is not guaranteed. |
| Neo4j compilation | **Not built here** | The option is represented. | `app/compile/method_neo4j.py` explicitly returns “Not implemented yet”. |
| Release, consumption gateway and MCP | **Built in code** | Release, gateway, identity/PEP modes, consumer grants/ledger, REST and MCP API modules exist. | External deployment, auth configuration and SDK/plugin ergonomics require end-to-end verification. |
| Agent Builder drag/drop component | **Not built in this scope** | No Agent Builder canvas component/integration was found under `contextlayer/core`. | It may live in another repository; it cannot be credited to this codebase. |

## What is materially implemented

### 1. Persistent, tenant-scoped platform foundation

The backend is not driven by a few JSON fixtures. It has a real SQLAlchemy/Alembic persistence layer and **26 migrations** in the audited tree. Models cover organisations/tenants, credentials and connections, source discovery/profile data, graph concepts and revisions, evidence and edges, lifecycle versions, releases, consumers/grants, model registry records, Atlas work, reconciliation, and change/derivation records.

`app/models/_mixins.py` provides product scope plus real bi-temporal fields:

- valid time: `effective_from` / `effective_to`;
- record time: `recorded_from` / `recorded_to`.

`app/graph/asof.py` implements temporal coordinates and predicates, including frozen product-version pins. This means the platform can distinguish “what was valid in the business world” from “when the platform recorded it,” and can reconstruct version-pinned reads. That is a genuine strength, not a future-only feature.

There are tenant/organisation-scoped foreign-key patterns and RLS-related models. That is a sound control-plane design, though the effectiveness of live database RLS policies remains a deployment/test question rather than something source inspection alone can certify.

### 2. Context Connect and Data Fabric

The connection/catalogue layer is substantive:

- `app/connect/postgres.py` supplies a concrete PostgreSQL connector.
- `app/connect/profiling.py` and models for discovered objects, profile samples and schema drift provide the basis for profiling and source-change visibility.
- `app/connect/classify.py` supports tenant-owned classification rules based on name/type/value/tag/cardinality and can attach domain, sensitivity, tags and evidence. It is configurable rather than a fixed hard-coded vocabulary.
- `app/graph/column_lineage.py`, source evidence records, object registries and schema/profile structures provide the building blocks for lineage and source linkage.
- Files, FHIR, documents, MySQL, MongoDB and object-store modules exist under `app/connect/`.

The important qualification is connector readiness. The declared base dependencies contain `pypdf` and `openpyxl`, but not Docling, `pymysql`, `pymongo`, `boto3`, `pyoxigraph`, or `pyshacl`. Therefore, presence of a connector module is not proof that a fresh deployment can use it. PostgreSQL is the best-supported source path; other connections need dependency packaging and live smoke tests.

### 3. Model catalogue and AI control path

`app/models/modelreg.py`, `app/model/client.py`, `app/model/selection.py`, `app/api/model.py`, graph embedding jobs and retrieval records establish a real model-control surface rather than embedding a single provider key in business logic. The code supports choosing LLM and embedding models, records usage/consumers, and connects embeddings to retrieval work.

This is the correct architecture for your “choose models from the Model Catalogue” requirement. It is still **unverified operationally** until provider credentials, rate limits, token accounting, failure modes and model responses are tested in the deployment environment.

### 4. Compose is real, but deliberately governed

The Compose/autopilot layer is split across `app/autopilot/` and `app/graph/ontology_engine/`:

- compose plans, extraction prompts, tools, runner, governance, streaming and thread support exist;
- source profiles feed an ontology engine that proposes entities, relationships, metrics and document meanings;
- deterministic verification and proposed domain-predicate registration occur before acceptance;
- proposal acceptance writes ordinary, uncertified drafts through the repository workflow rather than silently publishing new truth.

This matches a sensible human-in-the-loop implementation. It does **not** claim that an agent can safely infer a full enterprise ontology without review. In particular, the code separates proposal/synthesis from certification, which is a safer and more defensible product behavior than direct LLM graph mutation.

### 5. Ontology, graph construction and reconciliation

The graph layer has materially more than simple node/edge CRUD:

- graph repository, typed concepts, revisions, source evidence, edge/node registries and layers;
- native constraint checks in `app/graph/shapes.py`, with an optional PySHACL bridge when that package is installed;
- deterministic decision rules and source sweeps;
- seven explainable, propose-only inference patterns in `app/graph/inference.py` (such as impact/sensitivity propagation, contradictions, gaps, rollup consistency and duplicate candidates);
- document authoring and graph authoring paths;
- reconciliation in `app/graph/reconcile.py` plus reconciliation models/routes.

The reconciliation engine is particularly substantive. It creates candidates from normalized names and schemas, can use embeddings for semantic candidates, distinguishes identity/overlap/semantic-collision/synonymy/format conflicts, supports deeper measurement evidence, and records stewardship decisions such as `map`, `keep_distinct`, `set_system_of_record`, `accept_synonym`, and `add_mapping_rule`.

So it is inaccurate to say AgentHelix has no entity resolution or no typed conflict handling. The current gap is not the absence of reconciliation; it is the absence of a broader analytics/reasoning suite and real-world accuracy evaluation at scale.

### 6. Authoring and Atlas review surfaces

The required “a user disagrees with an AI-generated context product” scenario is supported architecturally:

- authoring modules can create change proposals against graph/document context;
- source evidence, revisions, decisions and certification are modeled rather than overwriting truth invisibly;
- `app/atlas/` and steward APIs include queueing, proposal and diff handling, quality snapshots, certification-related work and saved views;
- rule APIs and graph decision/rule modules provide a place for governed glossary, rule and policy changes.

This is backend evidence for your Atlas and authoring vision. It does not prove the final browser experience has every required renderer, comparison mode, file explorer or approval screen. Those need to be reviewed in the frontend repository/application as a separate task.

### 7. Pulse: real incremental mechanics, missing always-on operations

`app/pulse/events.py` and `app/pulse/derive.py`, together with `ChangeEvent`, `CaptureWatermark`, `DerivationJob` and drift models, implement durable recording of changes and derivation-oriented processing. This is a sound basis for avoiding a complete recompile for every change.

However, this repository does not show a production CDC topology that continuously captures database WAL/binlog events, schedules polling, owns retries/dead-letter handling, or runs a durable queue worker. At present, Pulse should be described as:

> **Incremental change and derivation machinery exists; a production always-on capture/scheduling service is not yet evidenced.**

Until that is built and measured, the claimed token saving from incremental compilation is an intended design benefit, not a verified production characteristic. The derivation planner must also prove that a changed column, document section, mapping rule, or ontology edit invalidates exactly the required downstream artifacts.

### 8. OKF, direct PostgreSQL and graph backend compilation

The compilation layer is real:

- `app/compile/method_okf.py` produces an OKF archive;
- `app/okf/reader.py`, `writer.py`, `exporter.py`, `conformance.py`, `schemas.py`, `trust.py` and `shapes_bridge.py` implement bundle handling rather than merely naming an OKF option;
- the writer generates root indexes with `okf_version: "0.2"` and can generate `log.md`;
- the fuller exporter preserves richer front matter/extensions and supports bundle construction;
- `app/compile/method_pg.py` implements direct PostgreSQL compilation;
- `app/compile/method_fuseki.py` exists, but may use an in-process fallback instead of a durable external Fuseki endpoint;
- `app/compile/method_neo4j.py` explicitly reserves Neo4j for future work and returns “Not implemented yet.”

The default OKF compiler generates a usable bundle/index flow, but it does not by itself establish every optional OKF artifact in every output path. In particular, a compile path should be tested to confirm its release package includes the intended log/provenance/attestation material and that an independent consumer can read it. Detailed cross-verification against the official local OKF repository is in `further_analysis.md`.

### 9. Retrieval, release and external consumption

Retrieval is not limited to a keyword lookup. `app/retrieval/seed.py` supplies lexical, vector and hybrid/RRF seeding, including lake-configured one-hop glossary synonym expansion; pipeline/assembly code then constrains graph walking and answer context assembly. `app/graph/embedding_job.py` ties this back to the model catalogue.

There are release, consumer, gateway, identity, policy-enforcement, ledger, REST and MCP modules. Those are the correct building blocks for published Context Products being consumed by another agent or external developer.

Two caveats matter:

1. This audit did not observe an external client successfully consuming a released product with real credentials.
2. No Agent Builder canvas component was found within `contextlayer/core`; that integration must be implemented or verified in the Agent Builder codebase.

### 10. What the expanded Semantica audit changes for Helix

The wider Semantica review strengthens, rather than reverses, this assessment. Semantica has valuable graph/ontology algorithms, a substantial React Explorer workbench, broad export/connector ideas and useful agent-framework examples. It does **not** provide a production replacement for Helix's product/version/release/evidence model.

The important implementation lessons are:

- Build Atlas user workflows inspired by Semantica Explorer (ontology review, SHACL/SKOS, temporal diff, lineage, entity-resolution review and graph inspection), but bind every screen/API call to Helix tenant, Context Product, draft/release, valid-time and record-time coordinates. Semantica Explorer defaults to an in-memory graph/session and a shared API key, not Helix-grade RLS or release governance.
- Treat Semantica's architecture diagram as a feature map only. Its generic worker is an idle sleep loop, its generic REST build route returns accepted without starting the commented-out build call, and its local pipeline engine is serial/in-memory. This confirms that Helix still needs its own durable Pulse worker, CDC, queue, schedules, retries, replay and selective-invalidation topology.
- Do not transplant Semantica MCP or plugin code. It has two divergent stdio MCP servers, process-local graph state, direct write tools and no tenant/product/release/grant/attestation scope. Its plugin assets are prompt playbooks and client manifests, while its separate Python plugin registry dynamically imports arbitrary local code.
- Use the comparison to define one Helix gateway contract shared by REST, SDK, MCP and the Agent Builder component: principal, tenant, Context Product, release/version and optional as-of coordinate must be explicit; writes must create reviewable proposals; response citations, tool scope, usage/cost, audit/replay and revocation must be first-class.
- Do not inherit silent quality degradation from external code. Semantica's embedding/vector fallbacks can be hash-derived or random. Helix should fail closed if an approved embedding model is unavailable and visibly record the model/parser/prompt/version/hash/cost used for every context contribution.

## Credible end-to-end paths, and what qualifies them

### Credible code path: PostgreSQL to governed OKF release

The following chain has all major code layers present:

1. Create a product/lake and register a PostgreSQL connection.
2. Discover/profile/classify source objects.
3. Select models and run Compose/ontology proposal work.
4. Review/accept ontology and reconciliation proposals, retaining source evidence and revisions.
5. Compile with the OKF method, create a release, and expose retrieval/gateway/MCP consumption.

This is the strongest “end-to-end” story in the source. It is **credible code-path completion**, not an observed successful production run. It still requires a database, migrations, credentials, configured models, a background execution strategy, an artifact store, and acceptance tests.

### Credible partial path: document to context product

Document ingest code exists and the architecture supports source passages/document meaning and authoring. The recommended Docling-specific path is not install-complete in this checkout because Docling is not declared in `requirements.txt` and is not installed in the examined virtual environment. Basic `pypdf`/`openpyxl` support is declared, but extraction quality and file-format coverage should not be represented as verified until tested with your PDFs, DOCX files, spreadsheets, scans and tables.

### Not demonstrated: live continuous CDC to selective published release

The change records, watermarks and derivation logic support this design, but no operating scheduler/worker/CDC deployment was found. This is the most significant difference between the present backend and the dynamic “Pulse” product vision.

## Verification performed and its limits

The audited application contains approximately **155 Python application files**, **44 `test_*.py` files**, and **26 migrations**. A Python compile/import sanity pass succeeded for the application and selected high-value modules including OKF reader/writer/conformance, temporal graph logic, reconciliation, ontology engine, retrieval seeding and Pulse events.

The local virtual environment could not run the test suite because it did not contain `pytest` (`No module named pytest`), despite pytest being listed as a development dependency. This is an environment/package-install problem, not evidence that tests fail or pass. No claim in this report should be read as a passed integration, security, performance or model-quality test.

## What is incomplete, risky, or needs improvement

### Critical gaps before calling the platform fully runnable

1. **Implement Neo4j or remove the active product claim.** The code explicitly says it is not implemented. A UI option should expose it as planned/disabled until it has the same release, provenance, rollback and temporal guarantees as PostgreSQL/OKF.
2. **Build an operating Pulse service.** Add connector-specific CDC/polling adapters, a durable queue/worker, schedules, retry/dead-letter behavior, idempotency, watermark lifecycle, back-pressure, observable derivation plans and selective invalidation tests.
3. **Make optional connectors installable and testable.** Split extras by source/backend, pin compatible dependencies, build health checks, and test PostgreSQL/MySQL/Mongo/S3/Fuseki/document variants in CI. Do not advertise an adapter as deployable merely because its Python module imports conditionally.
4. **Make document parsing a first-class, pinned capability.** Decide whether Docling is a supported optional extra, install it with platform constraints, and retain raw file hashes, page/section/table/cell anchors, parser version, errors and extraction confidence.
5. **Prove the generated OKF release externally.** Test Helix-generated artifacts with the official/reference reader and a deliberately independent parser. Cover root index/version, links, logs, provenance/trust fields, unknown-front-matter preservation, attestations and incremental update behavior.
6. **Run and repair the test suite.** Install the declared dev dependencies, run tests against isolated PostgreSQL/Redis/object-store fixtures, and report coverage by lifecycle path rather than only unit count.

### Important product improvements

7. **Make Atlas a review product, not only backend records.** Provide stable graph layouts, temporal/as-of selection, source/evidence inspection, proposal diffs, impact analysis, certification state, quality regressions and an OKF file-tree renderer.
8. **Finish Agent Builder integration.** Define a version-pinned Context Product node with discovery, configuration, grants, evaluation/replay, and output citations. Do not let an Agent Builder workflow silently resolve “latest” context unless that is an explicit policy.
9. **Harden gateway/MCP deployment.** Move any deployment-specific URLs/configuration into environment configuration; exercise OAuth/API-key/grant revocation, tenant isolation, prompt-injection resistance for document-derived context, audit logging and release rollback.
10. **Measure AI quality and cost.** Capture model/prompt/parser/version/hash, token/cost and evidence spans for every autonomous proposal. Establish golden data sources and human-review accuracy targets for ontology, reconciliation, classification and retrieval.
11. **Use SHACL deliberately.** Native checks are useful, but if SHACL is part of the product promise, ship/test the `pyshacl` extra and define which constraints are authoritative versus advisory.
12. **Clarify Fuseki semantics.** Make external Fuseki registration/health/durability explicit; an in-process fallback should never be mistaken for an externally published RDF store.

## Direct answers to the original product questions

| Your intended feature | Actual state today |
|---|---|
| Context Products built from sources and models | Strong backend foundation is built. |
| Catalogue-fed source/model dropdown workflows | Data and API backing are built; final UI behavior was not audited here. |
| Profiling, lineage, ER | Real supporting data models and services exist; quality/connector breadth remain to be proven. |
| Google OKF as the primary method | Concrete implementation exists and is the most viable compiler path today. |
| AI Compose creates ontology/relations/rules/metrics/docs | Implemented as proposals plus deterministic checks and human acceptance, not autonomous certified truth. |
| Atlas displays everything and supports HITL | Backend queues/proposals/diffs exist; renderer/UI completeness needs frontend verification. |
| Users amend concepts from new documents | Authoring/evidence/revision foundations exist; document-parser packaging and user workflow need validation. |
| Pulse selectively updates changed context | Events/watermarks/derivations exist; live CDC/scheduling/worker layer is missing. |
| Agent Builder component | Not found in this repository. |
| External REST/MCP consumption | Implemented in code; real deployment and client integration still need proof. |

## Bottom line

You are not “talking in air.” There is substantial backend logic behind the Context Layer, and the governed graph + bi-temporal + reconciliation + OKF direction is a credible foundation.

What is not yet justified is claiming that all advertised sources, all graph backends, live CDC, document intelligence, Atlas UX, Agent Builder wiring and external consumption are complete end-to-end. The correct near-term product message is: **a working governed Context Layer core with a strong OKF-first path, progressing toward full operational automation and integrations.**

For the detailed comparison with the official OKF, Semantica and OpenKB repositories—including what should and should not be adopted—see `further_analysis.md`.

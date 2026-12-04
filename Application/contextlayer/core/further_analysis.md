# Further analysis — OKF, Semantica and OpenKB cross-verified against AgentHelix

**Audit date:** 14 August 2026  
**Compared repositories:**

- Official/local OKF reference repository: `C:\Users\durej\Downloads\Helix\Cloned-Repos\knowledge-catalog\okf`
- Semantica: `C:\Users\durej\Downloads\Helix\Cloned-Repos\semantica\semantica`
- OpenKB: `C:\Users\durej\Downloads\Helix\Cloned-Repos\OpenKB`
- AgentHelix Context Layer: `C:\Users\durej\Downloads\Platform-AI\aimldevteam\Core-Platform\contextlayer\core`

## Executive answers

1. **Does AgentHelix cover everything in the official OKF repository?**  
   No—not every operational convention or independently proven interoperability path. It covers the central OKF v0.2 bundle concepts well and adds far more enterprise control-plane functionality than the reference agent. It can read all four official local example bundles with zero conformance errors/warnings, and it emits a v0.2 root index. The remaining work is cross-tool export validation, logs/attestations on every compile route, and release-level interoperability tests.

2. **Is Semantica valuable?**  
   Yes, chiefly as a rich catalogue of algorithms, contracts and UX/analytics ideas. It is not a safe “drop it into Helix” replacement. Semantica has useful ontology engineering, normalization, semantic extraction, graph analytics, temporal reasoning and visualization modules, but many areas are optional-dependency-heavy, in-memory, adapter-dependent, or explicitly placeholder. Helix is already stronger in tenant/product governance, durable revisions/evidence, bi-temporal scoping, releases and controlled reconciliation.

3. **Should OpenKB/PageIndex be leveraged?**  
   Potentially, as an **optional long-document retrieval strategy**, not as the authoritative Context Layer. OpenKB uses **PageIndex, not PageRank**. PageIndex creates a hierarchical, LLM-assisted document tree and retrieves page ranges without a traditional vector index. This complements Docling/MarkItDown-style parsing; it is not an alternative parser and it has no benchmark in the inspected repository proving superior accuracy. Its output should enter Helix as versioned evidence/proposals subject to the normal ontology, reconciliation, review and release controls.

## Audit method and confidence boundaries

This review enumerated source/test inventories and inspected the execution paths, data models, method implementations, error/fallback behavior, dependency declarations and explicit incomplete markers. The requested Semantica package folders received detailed source-level review; the remaining folders were inventoried and reviewed at module-group level.

It is not a claim that every integration test has been run in a production-like environment. In particular, optional database/graph/LLM/parser services were not provisioned here, and the local Helix virtual environment lacks pytest. Statements below distinguish code that exists from behavior proved against a live system.

This report received a second Semantica-wide pass after the original seven-package analysis. That pass covers the root ARCHITECTURE.md, all root plugin assets, both MCP implementations, the React Explorer, the Python Explorer API, integrations, deployment material, entrypoints, worker, CLI and the remaining semantica packages. Where this expanded review is more specific than the earlier compact table, this newer section is authoritative.

| Repository | Static inventory reviewed | What it is |
|---|---:|---|
| Official OKF | 31 Python source files, 7 test files, 86 Markdown/spec/example files | A reference agent and bundle convention implementation, not a comprehensive enterprise context platform. |
| Semantica | 349 Python source files, 231 test files | A broad modular semantic/KG library with many optional integrations. |
| OpenKB | 56 package Python files, 62 test files | A local-first document knowledge-base/workbench focused on Markdown/wiki compilation and document query. |
| AgentHelix core | ~155 application Python files, 44 test files, 26 migrations | A FastAPI/PostgreSQL-oriented governed Context Layer control plane. |

---

# 1. Official OKF v0.2 coverage

## What the local official repository actually provides

The local `knowledge-catalog/okf` repository is a **reference agent** (`reference-agent`, version `0.1.0`) built around Google ADK, Pydantic, YAML/Markdown handling, BigQuery and web fetching. It is useful evidence of the intended bundle conventions, but it is not an exhaustive schema server, graph database, CDC system, governance platform, or general purpose data connector framework.

Its key sources are:

- `SPEC.md`: bundle layout, Markdown/front-matter convention, links, index/log, status/trust/provenance and versioning guidance;
- `reference_agent/bundle/document.py`: parse/round-trip document front matter, normalized verification/trust and stale-state handling;
- `reference_agent/bundle/index.py`: index generation;
- `reference_agent/tools/bundle_tools.py`: guarded agent writes and bundle maintenance;
- `reference_agent/sources/bigquery.py` and `web/fetcher.py`: its source adapters;
- `reference_agent/viewer/generator.py`: static bundle viewer.

The specification is intentionally permissive in several places: a non-reserved Markdown concept requires `type`; unknown front-matter extensions are expected to survive round-trip; links can be relative or bundle-absolute; `index.md` and `log.md` are reserved bundle documents/conventions. This matters because “official coverage” is not simply a checklist of fixed JSON fields.

## Verified Helix compatibility matrix

| OKF concern | Official reference behavior | AgentHelix implementation | Assessment |
|---|---|---|---|
| Markdown bundle and typed concept files | Markdown files with YAML front matter; `type` is the core required field. | `app/okf/reader.py`, `writer.py`, `exporter.py` and the OKF compiler handle typed Markdown concepts. | **Covered.** |
| Flexible/unknown front matter | Specification favors tolerant extensions and round-tripping. | Exporter/reader preserve rich fields and extensions rather than reducing all concepts to a rigid schema. | **Covered in design; add round-trip regression tests.** |
| Root index and version | Index convention; the official example bundles themselves may omit a root version. | `writer.generate_indexes()` emits root `okf_version: "0.2"`; the compiler invokes index generation. | **Covered.** Earlier assessment that Helix omitted root version was incorrect. |
| Links | Relative links allowed; bundle-absolute paths are recommended in parts of the spec. | Helix reader/conformance resolves bundle links; exporter supports bundle structure and compiler creates relative links. | **Covered, with compatibility tests still needed.** |
| Source provenance and trust | Sources/signals, generated/verified/status/staleness conventions. | `app/okf/trust.py`, exporter/front matter and graph source-evidence model support these concepts. | **Substantially covered; verify every compiler/release route emits the desired fields.** |
| Indexes | Generated navigation/index documents. | Writer and compiler generate indexes. | **Covered.** |
| Log | `log.md` is a reserved/auditable convention. | Writer can generate a log; the simple default compile path does not prove a log is materialized in every ZIP. | **Partial.** |
| Attested computations / actor convention | The spec describes actor/provenance and attestation conventions. | Helix has attestation and ledger-related models/modules plus an OKF trust layer. | **Partial interoperability evidence.** Export/import cross-tests are still required. |
| Conformance and health | Reference code checks document/bundle health. | `app/okf/conformance.py` checks conformance and health diagnostics. | **Covered.** |
| Source ingestion | Reference agent ships BigQuery and web examples. | Helix provides PostgreSQL plus a wider connector architecture. | **Helix exceeds reference scope**, subject to optional-dependency/runtime verification. |
| Human governance/release/tenancy | Not the reference agent’s focus. | Helix has products, versions, Atlas/review, releases, grants and gateway controls. | **Helix exceeds reference scope.** |

## Direct sample-bundle result

Helix’s `read_bundle`, conformance check and health analysis were run against every official bundle in the local OKF repository. All were accepted with **zero conformance errors and zero warnings**.

| Official bundle | Concepts read | `okf_version` in sample | Conformance errors | Warnings | Notable health diagnostics |
|---|---:|---|---:|---:|---|
| `acme_retail` | 9 | absent | 0 | 0 | aging 1, unverified 1, deprecated 1, orphans 3 |
| `crypto_bitcoin` | 9 | absent | 0 | 0 | unverified 9 |
| `ga4` | 9 | absent | 0 | 0 | unverified 9, orphans 1 |
| `stackoverflow` | 26 | absent | 0 | 0 | unverified 26, deprecated 1 |

This is strong evidence that Helix can consume the official local sample bundles. It is **not** proof of the reverse direction: the official reference agent/viewer has not yet been exercised against a real Helix-generated release artifact.

## Important OKF gaps to close

1. **Run bidirectional artifact tests.** Generate a Helix ZIP/release, consume it with the reference agent and viewer, then re-read it with Helix. Test an empty/minimal bundle, deeply linked bundle, unknown front matter, relative and absolute paths, stale/deprecated concepts, source signals and broken links.
2. **Make release logs explicit.** Decide whether every published Context Product must contain `log.md`; if yes, make it a release invariant rather than an optional writer capability.
3. **Test trust/attestation representation.** Ensure actor identifiers, attestations, hashes, computation inputs/outputs and verification state are representable without losing Helix’s richer internal evidence model.
4. **Preserve extensions.** Helix will have richer fields than vendor-neutral OKF. Treat them as namespaced/round-trippable extensions rather than silently flattening or discarding them.
5. **Do not over-rely on the reference viewer.** The reference viewer’s link extraction skips absolute `/...` links despite the specification allowing/recommending them in cases. That is a reference-viewer limitation, not a reason for Helix to reject valid OKF paths.
6. **Prove incremental updates.** An OKF bundle is a representation; it does not by itself prove selective recompilation. Demonstrate changed-source-to-changed-artifact mapping and stable identifiers across updates.

## Verdict on “everything covered?”

**No, not everything is verified end-to-end; yes, the core OKF representation is genuinely implemented.** Helix should describe itself as having **strong v0.2-oriented bundle support with verified import compatibility for the local official examples**, not as universally certified interoperable until the bidirectional artifact suite is in CI.

---

# 2. Semantica detailed audit

## Architectural position

Semantica 0.6.5 is an MIT-licensed modular library. It offers an impressive breadth of ideas: ontology generation, semantic extraction, graph analytics, temporal reasoning, normalization, document parsing, vector/graph/triplet stores, change management, conflict handling, provenance, a FastAPI Explorer and an MCP server.

Breadth is not the same as a cohesive production platform. Its `pyproject.toml` exposes a large optional-dependency matrix: LLM providers, Docling parsing, pySHACL, Snowflake/Databricks, Neo4j/FalkorDB/Neptune/AGE, Oxigraph, several vector stores, Redis/Celery/Kafka/Pulsar/RabbitMQ, cloud storage, monitoring and visualization stacks. Many modules therefore become active only when a compatible external adapter/package is present.

The best use for AgentHelix is to adopt selected **patterns and algorithms behind Helix’s governance boundaries**, not to make Semantica the new source of truth or import its broad dependency graph wholesale.

## Requested-folder inventory

The following inventory covers every direct source file under the requested folders (subpackages are shown where present). Line counts indicate relative implementation size, not quality.

| Folder | Files reviewed |
|---|---|
| `ontology` (22 files) | `__init__.py` (227), `associative_class.py` (410), `class_inferrer.py` (416), `competency_questions.py` (399), `config.py` (169), `domain_ontologies.py` (212), `engine.py` (656), `llm_generator.py` (133), `methods.py` (198), `module_manager.py` (261), `namespace_manager.py` (322), `naming_conventions.py` (395), `ontology_documentation.py` (344), `ontology_evaluator.py` (390), `ontology_generator.py` (1205), `ontology_provenance.py` (69), `ontology_validator.py` (349), `owl_generator.py` (466), `property_generator.py` (397), `registry.py` (137), `requirements_spec.py` (262), `reuse_manager.py` (510). |
| `kg` (24 files) | `__init__.py` (169), `centrality_calculator.py` (799), `community_detector.py` (937), `config.py` (181), `connectivity_analyzer.py` (536), `entity_resolver.py` (246), `graph_analyzer.py` (289), `graph_builder.py` (1150), `graph_validator.py` (291), `kg_provenance.py` (1085), `knowledge_graph.py` (46), `link_predictor.py` (523), `methods.py` (914), `node_embeddings.py` (568), `path_finder.py` (656), `provenance_tracker.py` (238), `registry.py` (490), `seed_manager.py` (219), `similarity_calculator.py` (439), `temporal_model.py` (174), `temporal_normalizer.py` (391), `temporal_query.py` (1758), `temporal_query_rewriter.py` (457), `temporal_reasoning.py` (339). |
| `normalize` (13 files) | `__init__.py` (234), `config.py` (168), `data_cleaner.py` (942), `date_normalizer.py` (678), `encoding_handler.py` (369), `entity_normalizer.py` (567), `language_detector.py` (317), `methods.py` (808), `normalize_provenance.py` (69), `number_normalizer.py` (786), `registry.py` (131), `text_cleaner.py` (362), `text_normalizer.py` (606). |
| `semantic_extract` (19 files) | `__init__.py` (213), `cache.py` (184), `config.py` (194), `coreference_resolver.py` (693), `event_detector.py` (650), `extraction_validator.py` (372), `llm_extraction.py` (337), `methods.py` (2696), `named_entity_recognizer.py` (379), `ner_extractor.py` (672), `providers.py` (1543), `registry.py` (119), `relation_extractor.py` (647), `schemas.py` (184), `semantic_analyzer.py` (648), `semantic_extract_provenance.py` (490), `semantic_network_extractor.py` (655), `triplet_extractor.py` (866), `types.py` (52). |
| `context` (15 files) | `__init__.py` (180), `agent_context.py` (2546), `agent_memory.py` (2257), `causal_analyzer.py` (779), `context_graph.py` (3432), `context_provenance.py` (70), `context_retriever.py` (2801), `decision_context.py` (479), `decision_methods.py` (924), `decision_models.py` (398), `decision_query.py` (1300), `decision_recorder.py` (618), `entity_linker.py` (898), `graph_schema.py` (526), `policy_engine.py` (1043). |
| `core` (7 files) | `__init__.py` (90), `config_manager.py` (658), `lifecycle.py` (613), `methods.py` (427), `orchestrator.py` (1026), `plugin_registry.py` (662), `registry.py` (128). |
| `visualization` (15 files) | `__init__.py` (161), `analytics_visualizer.py` (598), `config.py` (267), `embedding_visualizer.py` (757), `kg_visualizer.py` (856), `methods.py` (554), `ontology_visualizer.py` (1032), `registry.py` (163), `semantic_network_visualizer.py` (381), `temporal_visualizer.py` (912), `utils/__init__.py` (55), `utils/color_schemes.py` (213), `utils/export_formats.py` (128), `utils/layout_algorithms.py` (315), `visualization_provenance.py` (69). |

## 2.1 `semantica/ontology` — useful engineering ideas, uneven validation

### What is materially there

The ontology package is one of Semantica’s strongest areas conceptually:

- `OntologyEngine` supports data/text-derived ontology work, class/property inference, configured triplet-store alignment, SHACL graph validation, SKOS vocabulary access, evaluation, OWL production and version comparison.
- `OntologyGenerator` has a multi-stage path from data through a semantic network to class definitions, typed OWL-ish constructs and taxonomy generation.
- Class/property inference, naming conventions and namespace management are distinct concerns rather than one giant prompt.
- `competency_questions.py` and `requirements_spec.py` provide a valuable requirements-first ontology discipline: express questions the ontology must answer and validate against them.
- `associative_class.py`, `module_manager.py`, `domain_ontologies.py`, `reuse_manager.py`, `ontology_documentation.py`, `ontology_evaluator.py` and `owl_generator.py` offer reusable patterns for modularity, reuse, documentation and evaluation.
- `OntologyValidator.validate_graph()` has a real pySHACL execution path when `pyshacl` is installed.

### What is incomplete or misleading

There are important source-level caveats:

- `ontology/methods.py` describes a broad wrapper API, but the named convenience wrappers around lines 130–166 are literal `pass` stubs. The registry/ingestion/list functions are real; the advertised generic wrapper surface is not.
- The legacy `OntologyValidator.validate()` path is self-described as a placeholder. It mainly checks that class/property collections exist; logical consistency/satisfiability is not implemented and `check_constraint` returns `True`.
- `OntologyGenerator.generate_ontology(validate=True)` reaches that lightweight placeholder validator rather than automatically ensuring the stronger `validate_graph()`/pySHACL path.
- `property_generator.py` contains a placeholder entity lookup; `reuse_manager.py` has a placeholder external-URI fetch path.

### Comparison with Helix

Helix is stronger where product safety matters: tenant/product scoping, source evidence, accepted revisions, review/certification and a proposal-first ontology engine. Semantica is richer in ontology-engineering vocabulary and artifacts: competency questions, SKOS/OWL artifacts, namespaces, associative classes, modular reuse and documentation/evaluation.

### Ontology-engineering assessment for AgentHelix

#### Direct conclusion

AgentHelix has a genuinely good, governed ontology-proposal foundation. It is not yet the best possible ontology engineering pipeline for arbitrary domains, and it should not be presented that way yet.

Helix already does substantially more than a generic LLM that reads a schema and invents a graph: ontology work is scoped to the selected organization, lake and Context Product; candidates are evidence-bound; unsupported candidates are rejected; and accepted material enters the existing revision, certification and release lifecycle. The present design is nevertheless primarily a schema-and-document-grounded proposal pipeline. It lacks a first-class, stakeholder-defined ontology-design layer that makes the business domain, intended decisions, terminology, constraints and standards explicit before generation.

#### What Helix genuinely handles today

The reviewed implementation is materially closer to this flow than to a static hard-coded ontology:

```text
Selected product sources and documents
  -> deterministic estate profile
  -> separate entity, relationship, metric and document-meaning proposals
  -> evidence verification and rejection of unsupported candidates
  -> steward review and governed acceptance
  -> draft concepts, predicates and edges in the Helix lifecycle
```

Concrete source evidence:

- `app/graph/ontology_engine/profile.py` profiles the selected product's discovered tables, columns, foreign keys, existing concepts, adopted-pack vocabulary and document passages. It does not blindly model unrelated tenant sources.
- `passes.py` makes bounded, separate proposal calls for entities, relationships and metrics instead of one unconstrained ontology prompt. Entity attributes can retain physical mappings to `table.column`, semantic roles and optional filters or derivations.
- `documents.py` proposes document-derived entities, glossary terms, business rules and metrics only with a real passage identifier and verbatim quote. Unsupported claims are rejected.
- `verify.py` checks column bindings, relationship endpoints, permitted verbs, metric contracts, dimensions, aliases and self-relations. It drops ungrounded candidates instead of silently repairing them.
- `predicates.py` allows domain-specific verbs such as `reports_to`, `employed_by` or `settles` to be proposed, typed, reviewed and registered. Business meaning does not have to be forced into a tiny universal verb list.
- `reconcile.py` creates name/schema/embedding candidates and supports governed decisions including `accept_synonym`, `keep_distinct`, `map`, `set_system_of_record` and `add_mapping_rule`.
- The product repository/registry, bitemporal records, draft/certification lifecycle and decision ledger provide durable governance for accepted ontology material. `pack_import.py` can also import reviewed structured/RDF/OWL packs and preview their fit.

A payroll Context Product and a healthcare Context Product can therefore use different selected schemas, business documents, accepted vocabulary, imported packs and permitted predicates. This is a real foundation for differentiated ontology creation.

#### What is missing for broad domain and use-case adaptation

Domain adaptation is mostly implicit today: the model infers meaning from table names, foreign keys, documents and existing vocabulary. The product-scoped synthesis path does not yet accept or persist a governed Ontology Profile containing:

- business domain/subdomain, target users and intended agent or analytics decisions;
- business-authored competency questions with expected answer or query patterns;
- regulatory, privacy, temporal, unit and currency semantics;
- approved terminology, forbidden/ambiguous terms, languages and synonym policy;
- approved reference ontology/profile, such as FHIR, FIBO, PROV-O, SKOS or an internal enterprise model;
- domain-specific identity policy, modelling conventions and relationship rules.

The current competency check is a helpful post-proposal grounding check, but it is not a complete competency-question programme. A strong payroll ontology should start with testable questions such as whether Helix can explain a payslip change, calculate gross-to-net pay by employee/period/legal entity/component, identify the effective policy that governed a deduction, and identify the authoritative source for employee grade. Those questions must become executable release tests.

Only one concrete vertical pack is currently built into the checked source: `healthcare_patient360`. The generic pack importer is real, but HR/payroll, finance, procurement, insurance, supply-chain and other vetted vertical packs are not present out of the box.

Helix also has graph and RDF/OKF building blocks such as `instance_of`, `same_as`, `synonym_of`, typed edges, constraints and RDF/OWL import/export, but it does not yet have a fully managed ontology-workbench model for composable module imports, stable namespace/IRI policy, class/property hierarchy, object-property versus datatype-property lifecycle, domain/range/cardinality rules, SKOS multilingual vocabulary, external-standard crosswalks, or associative/temporal classes.

The optional pySHACL bridge and native constraints are positive starts, but they are not yet a complete domain-semantic assurance system: the static shape set is limited, pySHACL is optional, and there is no demonstrated mandatory release-stage satisfiability/contradiction or ontology regression gate. Large estates also need domain segmentation and evidence retrieval; a bounded single proposal pass cannot by itself model an enterprise-wide estate.

#### Recommended layered ontology model

Different use cases should not result in entirely unrelated ontologies generated from scratch. Helix should compose a versioned semantic stack:

```text
Helix enterprise core
  -> approved industry or reference module
    -> tenant canonical module
      -> Context Product/use-case extension
        -> source-specific physical mappings and evidence
```

For a PwC Payslip Knowledge product, the core can supply `Person`, `Organization`, `Document`, `Event`, `Metric`, `Policy` and `Evidence`; an HR/payroll module can add `Employee`, `Employment`, `PayPeriod`, `Earning`, `Deduction`, `Tax` and `NetPay`; the tenant module can define local payroll codes and legal-entity terms; and the product mapping layer maps actual database columns, PDF passages and policy clauses to canonical terms. A healthcare product can reuse the core while selecting another approved vertical module. This gives consistency without suppressing domain differences and lets Pulse re-evaluate only affected mappings/modules instead of recompiling the full ontology.

#### Selective Semantica adoption

| Semantica idea | Value to Helix | Correct adoption |
|---|---|---|
| Requirements specifications and competency questions | Very high | Persist a governed Ontology Profile and execute business-authored questions as release tests. |
| Domain ontologies, module manager and reuse concepts | High | Create versioned core, vertical, tenant and product modules with explicit import/crosswalk contracts. |
| Class/property inference plus namespace/naming managers | High | Add constrained proposal passes, stable IRIs/prefixes and configurable naming conventions. |
| SKOS vocabulary support | High | Govern preferred, alternate and deprecated labels, synonyms, mappings and language tags. |
| Associative-class modelling | High | Model `Employment`, `PayslipLine`, `Assignment`, `Contract`, `Claim` or `OrderLine` as entities when attributes, evidence and temporal status matter. |
| Ontology documentation/evaluation | High | Surface coverage, orphan, redundancy, relation-completeness and competency-question health in Atlas. |
| OWL/RDF output and SHACL generation | Medium | Strengthen interoperability and validation, but make tests, versioning and release gates Helix-owned. |
| Reuse/alignment workflows | Medium | Add reviewable mappings to approved external standards rather than automatic external ontology ingestion. |

Do not transplant Semantica's ontology subsystem as Helix's authoritative runtime. Its `ontology/methods.py` contains literal wrapper stubs; legacy `OntologyValidator.validate()` is explicitly shallow; `OntologyGenerator.generate_ontology(validate=True)` reaches that weaker path; `PropertyGenerator` has a placeholder entity lookup; and `ReuseManager` external retrieval is incomplete. Its pySHACL path is the useful pattern, but Helix must retain tenant scope, evidence, approval, product versioning, release controls and ledger provenance as the authority.

#### Recommended target pipeline

1. **Ontology brief:** domain, use cases, stakeholders, competency questions, policies, terminology, standards and modelling conventions.
2. **Layered starting model:** enterprise core -> approved vertical pack -> tenant canonical extension -> Context Product extension -> physical source mappings.
3. **Evidence preparation:** profile and normalize schemas, parse documents and preserve immutable page/table/cell/span anchors.
4. **Candidate generation:** deterministic schema/FK inference plus constrained LLM extraction, reference-standard alignment and reconciliation/synonym candidates.
5. **Model and verify:** entities, events, associative classes, properties, metrics, rules, identities, temporal validity and typed relationships; attach evidence, confidence, model/version and provenance to every assertion.
6. **Review coherent diffs:** allow domain/data stewards to accept, reject, map, synonymize, keep distinct or supersede changes as an ontology diff rather than isolated node edits.
7. **Semantic assurance:** mandatory native constraints plus pySHACL, competency-question tests, rule/metric examples, ontology-health scoring and regression tests against prior releases.
8. **Publish and monitor:** compatibility/impact analysis, then Pulse-driven partial re-evaluation, re-embedding, competency-question regression and re-certification.

This extends, rather than replaces, the current Helix pipeline. It combines Semantica's useful ontology-engineering patterns with the evidence, tenancy, governance and release architecture required for trustworthy Context Products.

### Best adoption for Helix

Adopt **competency questions as executable release tests**, namespace/naming policies, ontology module boundaries, OWL/SKOS export options and explicit ontology documentation/version-diff views. Use Semantica’s pySHACL idea only after Helix ships/pins/tests `pyshacl`; do not adopt the placeholder validator as a quality gate.

## 2.2 `semantica/kg` — broad graph intelligence, not a governed persistent graph

### What is materially there

`kg` contains a serious set of analytics and graph utilities:

- `GraphBuilder` can construct graphs from dictionaries/entities/relationships/text, use semantic extraction, attempt resolution/conflict detection, attach temporal facts and persist through an optional graph-store adapter.
- Network analysis includes centrality (degree, betweenness, closeness, eigenvector and PageRank), communities (Louvain, Leiden, overlap and label propagation), connectivity/components/bridges, paths, similarity, link-prediction heuristics and node-embedding/random-walk support.
- `GraphValidator` checks basic node and relationship structure and can inspect cycles/orphans with NetworkX.
- Temporal support includes `BiTemporalFact`, normalisation of ISO/partial/relative dates, interval relations, overlap/gap/coverage/timeline analysis, temporal query representation and query rewriting.
- Provenance is treated as a first-class concern in `kg_provenance.py` and `provenance_tracker.py`.

### What is incomplete or needs qualification

- `KnowledgeGraph` itself is only a small in-memory dataclass containing lists/dictionaries. Durable behavior depends on supplying an external `GraphStore`.
- The temporal query API has useful representation/rewrite logic, but `GraphBuilder`’s temporal “query” behavior is simplified snapshot content rather than a full Cypher/SPARQL/natural-language query executor.
- `temporal_query.py` contains a duration `1` placeholder; normalisation intentionally returns `None` for unknown/ambiguous cases. These are limits that callers must handle, not proof of complete temporal reasoning.
- The Semantica bi-temporal representation is thinner than Helix’s persisted valid-time + record-time data coupled to product-version pins, tenant scoping and release semantics.

### Comparison with Helix

Helix already has stronger durable governance: source evidence, revisions, reconciliation decisions, multi-tenant scope, as-of temporal predicates and frozen product version reads. It does **not** currently offer Semantica’s breadth of non-authoritative graph analytics: PageRank/centrality, communities, general link prediction, node2vec-style embeddings, rich interval algebra or semantic query rewriting.

### Best adoption for Helix

Use graph analytics as an **Atlas insight/proposal layer**, never as an automatic truth writer. Good additions are impact ranking, graph-health/community diagnostics, duplicate candidate ranking, explainable temporal interval checks, path explanation and human-review queues for inferred links. Every output should carry version/evidence/model/algorithm parameters and generate a proposal rather than altering an accepted graph.

## 2.3 `semantica/normalize` — high-value missing foundation for Helix

### What is materially there

The normalization package separates deterministic transformations cleanly:

- Unicode, whitespace, special-character and text cleanup;
- HTML/sanitization and encoding/BOM/error handling;
- language detection;
- date/timezone/relative-expression/range parsing;
- entity aliases, name variation and disambiguation;
- missing-value/duplicate/data cleaning;
- numerical parsing, units, currency notation and scientific notation;
- configuration, registry/method APIs and provenance records.

### What is incomplete

`CurrencyNormalizer.convert_currency` is explicitly a placeholder: it warns and returns the original amount rather than using a dated, sourced exchange rate. This should not be used as a financial transformation.

### Comparison with Helix

Helix has practical local normalization in classification and reconciliation (normalised names/schemas) but does not have a broad, independently versioned raw-to-normalized stage for encoding, locale, language, date, units and currency. This is one of the clearest feature gaps exposed by the comparison.

### Best adoption for Helix

Create a deterministic **normalization contract** before semantic extraction:

1. retain immutable raw values and source coordinates;
2. record normalized value, transform version, locale/timezone/unit/currency context and warnings;
3. distinguish safe deterministic normalizations from business-policy conversions;
4. reject ambiguous dates/currencies into review rather than making silent assumptions;
5. use normalized forms consistently for profiling, reconciliation, retrieval and ontology candidates.

Do not copy Semantica’s currency placeholder; use a governed rate source/date policy if conversion is ever enabled.

## 2.4 `semantica/semantic_extract` — broad extraction menu that needs governance

### What is materially there

This package defines useful typed extraction contracts:

- entity, relation and triplet structures with spans/labels/confidence/metadata;
- extraction methods for patterns, regex/rules, ML/Hugging Face and LLM paths;
- NER, relation extraction, triplet extraction, event detection, coreference and semantic-network extraction;
- structured Pydantic output schemas, including temporal relation/source-substring support;
- validation, cache and provenance modules;
- provider adapters for OpenAI, Gemini, Groq, Anthropic, Ollama, DeepSeek, Novita and Hugging Face, plus pools/configuration.

This is much broader than Helix’s current targeted ontology/document extraction passes.

### What needs qualification

- The provider layer calls vendor SDKs directly and depends heavily on optional packages/configuration.
- Many failure paths deliberately return `None`/fallback results. That is sensible resilience behavior but requires explicit quality/status reporting upstream.
- Abstract provider `NotImplementedError` methods are normal interfaces, not a defect. However, an adapter existing does not prove the vendor path is deployable or safe.
- Source spans/confidence are present in the type design, but no code review can substitute for a benchmark of hallucination, relation directionality, schema adherence and source grounding.

### Comparison with Helix

Helix already has the more important enterprise control path: Model Catalogue selection, prompt/model governance, source-bound evidence, deterministic verification, proposal acceptance and release control. It lacks a general NER/event/coreference/triplet extraction framework with a full method/provider matrix.

### Best adoption for Helix

Introduce selected extractors as adapters behind Helix `app/model/`, not behind direct vendor calls. Require every candidate to retain:

- product/lake/version and source hash;
- exact page/section/table/cell/span anchor and quoted evidence;
- parser/model/prompt/extractor versions, confidence, token/cost and error state;
- ontology/reconciliation validation outcome;
- proposal/reviewer/certification lifecycle.

The rule is simple: **extraction may suggest; it must not independently publish graph truth.**

## 2.5 `semantica/context` — strong agent-context ideas, mostly in-memory mechanics

### What is materially there

The package covers an unusually broad notion of context:

- `AgentContext` and `AgentMemory` for task/session/cross-run context;
- `ContextGraph` and `ContextRetriever` with vector, graph and memory adapters;
- entity linking and graph-schema representation;
- decision models, decision recording/query, precedent/approval and policy-engine logic;
- causal analysis and decision-context structures;
- context provenance.

These are useful ideas for the “Context Product consumed by agents” side of AgentHelix.

### What is incomplete or non-product-grade by itself

- `AgentMemory` primarily uses in-memory dictionaries/deques with optional vector/graph adapters and JSON save/load. Its embedding generation is explicitly placeholder-like: it delegates only when an external vector store provides embedding, otherwise returns `None`.
- `ContextGraph` is largely in-memory lists/dicts with optional JSON persistence; it does not itself provide Helix-style tenant/release transaction boundaries.
- `ContextRetriever` catches adapter errors and can degrade quietly when vector/graph/memory support is unavailable.
- `DecisionQuery` has deliberate degradation paths when semantic/structural/centrality capabilities are absent.
- `context_graph.py` includes a modularity placeholder.

### Comparison with Helix

Helix is stronger as a versioned product/release/gateway system. Semantica is richer for first-class agent memory, decision history, precedent and causal context. These should be layered **on top of published Helix Context Product versions**, not turned into a parallel ungoverned context store.

### Best adoption for Helix

Add an optional session/agent memory plane that is:

- scoped to a published Context Product version and consumer identity;
- policy-filtered, TTL/retention controlled and revocable;
- separated from authoritative ontology facts;
- able to record decision/precedent/causal links with provenance;
- replayable for audit and evaluation.

## 2.6 `semantica/core` — useful lifecycle/plugin patterns, not a complete orchestrator

### What is materially there

`core` provides a lazy module facade, configuration manager, lifecycle manager, registry and plugin registry. The lifecycle/hook/configuration separation is a useful pattern, and the plugin registry makes optional capability registration explicit.

### What is incomplete

`orchestrator.py` has explicit module-placeholder behavior. When a required module is unavailable, operations such as knowledge-graph/embedding work may return a `status: "placeholder"`; `_allocate_resources` is also explicitly placeholder-like (`allocated: true`, empty resource list). Dynamic plugin loading imports filesystem code, which is inappropriate without a signed/trusted plugin model.

### Comparison and adoption

Helix already has a more specific FastAPI/PostgreSQL control plane. Borrow lifecycle contracts, health/readiness states and plugin capability declarations, but build the missing Helix worker/scheduler/CDC topology rather than adopting an orchestrator that can report success without actually allocating work.

## 2.7 `semantica/visualization` — valuable Atlas inspiration, not a ready React UI

### What is materially there

Semantica can render/export:

- KG networks, communities, centrality, types and matrices;
- ontology hierarchy, property, structure, matrix, metric and semantic-model views;
- embeddings in 2D/3D/PCA/t-SNE/UMAP, heatmaps, clustering and multimodal views;
- analytics dashboards for ranking/community/connectivity/degree;
- semantic-network views;
- temporal dashboards, evolution, timeline, pattern, snapshot, version and metric-evolution views;
- force, hierarchy and circular layouts, using Plotly/Matplotlib/Graphviz-style outputs and export utilities.

### Limitations

This is Python visualization output, not a complete browser-ready multi-tenant Atlas application. It depends on visualization packages/executables, may return static/Plotly artifacts, and some fallback layouts are random unless a stable seed/layout persistence is applied. `LayoutAlgorithm.compute_layout` being abstract is normal—not an implementation gap.

### Best adoption for Helix

Expose visualizer-derived information as API-ready data rather than embedding Semantica’s Python view layer directly. The most valuable Atlas views are:

- stable, saved graph layouts per product/version;
- valid-time and record-time sliders;
- evidence/provenance and certification overlays;
- source-to-concept-to-consumer impact views;
- schema/ontology/reconciliation diffs;
- graph health, orphan/contradiction/duplicate and community diagnostics;
- embedding/retrieval diagnostics as secondary evidence, never as the source of truth.

## Other Semantica areas that matter

The remaining source tree includes useful subpackages beyond the seven requested folders:

| Package group | What it contains | Relevance to Helix | Caution |
|---|---|---|---|
| `change_management` | Change log, managers, ontology version manager, version storage/checksums. | Strengthen diff/rollback/certification design. | Some storage is local SQLite/in-memory oriented. |
| `conflicts` | Detection, analysis, resolution, source tracking and investigation guide. | Complements Helix reconciliation UX and conflict taxonomy. | At least one complex detector branch is marked placeholder; maintain Helix decision ledger. |
| `deduplication` | Duplicate detection, clustering, similarity, entity merge/strategies. | Candidate ranking and steward-review tooling. | Never auto-merge accepted Helix concepts without governance. |
| `parse` and `split` | Docling/PDF/DOCX/XLSX/image/email/code parsers; semantic/KG/table/structural splitting. | Strong design source for document pipeline/chunking. | Docling is optional; test layout/table/OCR quality and licensing/dependencies. |
| `ingest` | API, files, DBs, DuckDB, Elastic, email, feeds, cloud drives, MCP, repos, web/XML and more. | Connector roadmap reference. | Broad adapter surface needs SSRF, credential and isolation review. |
| `graph_store`, `triplet_store`, `vector_store` | Neo4j/FalkorDB/Neptune/AGE; Jena/Blazegraph/RDF4J/Oxigraph; hybrid/RRF/namespaces. | Useful backend/adaptor contracts. | An abstraction is not a tested production backend; in-memory namespace planning is not tenant RLS. |
| `reasoning` | Datalog/deductive/abductive/Rete/SPARQL/temporal/explanations. | Future governed inference/evaluation layer. | Keep inference proposal-only unless formally validated. |
| `provenance` | W3C PROV-O-oriented models, storage, integrity/hash-chain ideas. | Align well with Helix evidence/attestation ledger. | Map semantics carefully; do not duplicate conflicting ledgers. |
| `pipeline` | Local execution, retries/failure/parallelism/resources/templates/validation. | Worker orchestration reference. | Not a replacement for a durable distributed worker service. |
| `explorer` | Separate FastAPI explorer with analytics, annotations, decisions, provenance, SPARQL/temporal and import/export routes. | Useful Atlas product inspiration. | Do not assume tenant RLS/release security from a standalone explorer. |
| `mcp_server` | Stdio tools for extraction, decisions, precedents, causal chains, graph changes, reasoning and export. | Tool taxonomy for Helix MCP. | Must be wrapped by Helix consumer grants, product versions and audit controls. |
| `export` | RDF/OWL/JSON/CSV/Parquet/Arrow/Cypher/Neo4j CSV. | Useful future export roadmap. | Validate semantic fidelity and license/dependency impact per format. |

## Initial package-only adoption priority

1. **Normalization contract and provenance** — highest immediate value and a real Helix gap.
2. **Competency questions, ontology documentation and testable SHACL gates** — convert ontology quality claims into executable release checks.
3. **Document parsing/chunking/extraction adapters** — behind Helix model/evidence/review controls.
4. **Graph diagnostics and temporal reasoning** — Atlas insight/proposal features first.
5. **Decision/precedent context for agents** — version-pinned, policy-filtered consumer memory.
6. **Additional stores/exports/connectors** — only after a dependency, security, operational ownership and CI plan exists.

## Initial package-only non-adoption rules

- Do not replace Helix’s persistent product/release/evidence model with Semantica’s in-memory `KnowledgeGraph`, `ContextGraph` or `AgentMemory` structures.
- Do not treat wrapper declarations or optional adapters as verified capabilities.
- Do not allow direct LLM provider calls to bypass Helix Model Catalogue, cost controls and audit trail.
- Do not let graph analytics, link prediction or entity merging mutate certified truth automatically.
- Do not dynamically import arbitrary filesystem plugins in a multi-tenant platform.

## 2.8 Semantica architecture document versus executable runtime

### What ARCHITECTURE.md is, and is not

The root ARCHITECTURE.md is a compact 108-line module map with two Mermaid diagrams. Its data-flow diagram describes sources flowing through ingest, parse, normalize, split, extraction, conflict detection, deduplication, KG construction, ontology/reasoning/provenance/context, stores, export/visualization and services. Its second diagram describes decision recording, causal linking, query, governance and audit.

That is useful product language and a good checklist. It is **not** a deployable architecture specification: it contains no service boundaries, message contracts, tenant/RLS model, identity/secrets model, release model, worker/scheduler/CDC topology, recovery/SLOs, artifact durability, approval gates or operational ownership model.

| Diagram promise | What source review found | Consequence for Helix |
|---|---|---|
| One automatic end-to-end pipeline | The modules exist, but no single production orchestrator wires all of them into that diagram. | Treat the diagram as a capability taxonomy, not a runnable reference architecture. |
| Background/distributed execution | semantica/worker.py is a signal-aware loop that sleeps; it does not read a queue, dispatch jobs or own retries/checkpoints. | Do not use it as a Pulse worker model. |
| REST build service | semantica/server.py accepts POST /build but the actual framework build call is commented out; it returns an accepted response. | A successful HTTP acknowledgement is not a completed context compilation. |
| Pipeline parallelism/resources | The execution engine is in-memory and serial by default; it constructs but does not use its ParallelismManager. Resource allocation is bookkeeping, not CPU/GPU/memory enforcement. | Use only as a pipeline-DSL idea; build durable jobs, leases, retries and observability in Helix. |
| Delta operation | Snapshot/delta code exists when callers provide a version manager, triplet store and named RDF graph snapshots. | It is a lower-level comparison primitive, not source CDC or selective recompilation by itself. |
| Orchestrator completeness | core/orchestrator.py is lazy and has explicit module-placeholder/resource-placeholder paths. Graph and embedding work can report placeholder status when dependencies are missing. | Helix must not equate broad module names with executable platform coverage. |

The most useful architectural lesson is positive: make each Helix stage explicit, versioned and observable. The missing lesson is equally important: do not make the architecture diagram itself the proof that the platform is operating.

### Helix architecture comparison and target semantic backbone

#### Candid architectural verdict

Semantica's ARCHITECTURE.md is a strong semantic-capability map. Helix has the stronger architecture for the commercial Context Product platform being built here. The important distinction is that Semantica is a broad knowledge-engineering toolkit/workbench, while Helix is designed as a governed Context Product control plane.

Semantica is materially ahead in breadth of semantic processing: ingestion adapters, parsing, normalization, splitting, extraction variants, graph analytics, reasoning utilities and Explorer workflows. Helix is materially ahead where a customer-facing Context Product needs durable meaning: organization/lake/product scope, evidence, proposal versus accepted truth, bitemporal reads, certification/release, grants and an intended policy-gated REST/MCP gateway.

Neither repository should be treated as a fully complete operating platform. Semantica's diagram does not prove an end-to-end runtime, and Helix has not yet demonstrated its always-on Pulse/CDC/worker topology or full external-consumer/Agent Builder path. The strategic direction is therefore: keep Helix as the control plane and authoritative system of record; make its semantic data plane substantially stronger by borrowing Semantica's processing ideas behind Helix contracts.

| Dimension | Semantica actual position | Helix actual position | Architectural conclusion |
|---|---|---|---|
| Product role | Broad local library and Explorer workbench. | Governed multi-tenant Context Product backend. | Helix is the correct foundation for an enterprise product. |
| Semantic-processing breadth | Broad menu from ingest through visualization. | Stronger in Compose, evidence, reconciliation, OKF and governed lifecycle; narrower before/around extraction. | Borrow selected processing stages, not the whole runtime. |
| Truth and governance | Mostly process-local graphs, direct mutation tools and optional adapters. | Product-scoped proposals, evidence, review, bitemporal records, revisions and releases. | Retain Helix as authority; never make Semantica-style processing directly mutate certified truth. |
| Operational runtime | The generic build endpoint does not run the build; worker is a sleeping loop; pipeline is serial/in-memory. | Durable records/events/watermarks exist, but no demonstrated always-on CDC, scheduler, queue worker, retry/DLQ or replay topology. | Helix must build a real data-plane runtime rather than copy Semantica's skeleton. |
| Graph/vector/triple stores | Broad adapter catalogue with in-memory/random fallback risks. | PostgreSQL/OKF-first path and release model; Neo4j remains unimplemented. | Prefer a small number of verified stores with release/tenant/evidence boundaries. |
| UX and consumption | Rich local Explorer ideas, but no product/release/RLS scope. | Atlas and gateway backend foundation exists, but full UI/external E2E proof is pending. | Rebuild Semantica UX patterns against Helix's governed APIs. |

The evidence behind the Semantica caution is concrete: `semantica/server.py` accepts `/build` but leaves the actual framework build call commented out; `worker.py` is a signal-handled sleep loop rather than a queue worker; its local execution engine is serial/in-memory; and the architecture document does not define tenancy, RLS, credentials, release artifacts, approval gates, CDC or recovery contracts. It is therefore useful as a checklist, not as Helix's production topology.

#### The target semantic backbone for Helix

Do not implement the backbone as one large Compose prompt. Treat it as a versioned, observable sequence of semantic artefacts. Each artefact should have an immutable identifier/hash, organization/lake/product/release coordinates, source/evidence anchors, producer model/package/version, quality result and lineage to its inputs.

```text
Approved source connection / capture watermark
  -> immutable raw snapshot or document artifact
  -> parsed structural artifact
  -> normalized canonical values and terminology
  -> deterministic record/chunk artifacts with exact anchors
  -> extraction candidates: entities, events, relations, claims, metrics, rules
  -> entity resolution, conflict and duplicate candidates
  -> candidate graph plus source-to-canonical semantic mappings
  -> ontology, reasoning, provenance and policy evaluation
  -> steward-approved graph / semantic model / OKF release
  -> version-pinned retrieval indexes, Atlas and REST/MCP/Agent Builder serving
```

This preserves the valuable Semantica ordering while adding what its diagram lacks: product ownership, evidence, approval, release state and selective recomputation. The accepted graph is never overwritten by a parser, extractor, deduplicator, inference engine or embedding model; those components emit candidates/proposals with reasons and evidence.

#### Semantic-processing upgrades Helix should make

| Backbone stage | Current Helix foundation | What should be added or strengthened |
|---|---|---|
| Source capture and raw artifacts | Catalogue, connections, discovery/profile records, change events and watermarks exist. | Immutable source snapshots/manifests, connector-specific checkpoints, durable CDC/poll workers, idempotency keys, back-pressure, retries and DLQ/replay. |
| Parse and structural understanding | Basic document/source support exists; Docling is not declared/verified in this checkout. | Approved parser adapter contract; benchmark PDF/DOCX/XLSX/PPTX/image/OCR/table quality; preserve page/table/cell/span anchors and parser fallback telemetry. |
| Normalization | A clear comparative gap. | First-class deterministic normalization contract for text, Unicode, aliases, IDs, dates/timezones, numbers, units, currencies, locale and language; persist raw value, normalized value, transform version and warning. |
| Split/segmentation | Not yet a clearly complete artifact layer. | Deterministic document chunks and structured-record segments with stable IDs, layout context, parent/child links, semantic boundaries and exact evidence ranges. Do not silently fall back to a different chunking strategy. |
| Semantic extraction | Ontology/document passes can propose entities, relations, metrics, glossary terms and rules with grounding. | Pluggable, evaluated extraction adapters for NER, events, coreference, relation/triplet/claim extraction and tables; model/provider/version/cost trace; bounded schemas and confidence calibration. |
| Conflict, entity resolution and deduplication | Reconciliation plus steward decisions is a substantial Helix strength. | Add richer candidate blocking/scoring, source credibility and temporal/value conflict explanations, but keep all merge/canonicalization actions proposal-only and reversible. |
| Knowledge graph and semantic mapping | Typed predicates, evidence, bitemporal graph state and OKF compilation are strong building blocks. | Formal source-to-canonical mapping artefact: source object/field/passage -> canonical entity/property/metric/rule -> transformation -> evidence -> confidence -> approval. Add identity, domain/range/cardinality, unit and temporal contracts. |
| Ontology, reasoning and policies | Proposal-first ontology engine, constraints/shapes and document evidence are real. | Ontology Profiles, layered core/domain/tenant/product modules, competency-question release tests, SKOS vocabulary, namespaces/IRIs, mandatory SHACL gate and explainable inference proposals. |
| Retrieval and stores | Lexical, vector and hybrid/RRF seeding exists. | Enforce tenant/product/release/as-of filters at storage/query boundary; fail closed on missing semantic embeddings; retain model/dimension/input-hash/cost provenance; use graph/vector/triple stores only through verified adapters. |
| Atlas, export and serving | Backend queues/diffs/releases/gateway/MCP surfaces exist. | Atlas should expose lineage, anchor inspection, ontology/graph diffs, quality regressions, temporal state, conflict review and semantic-health diagnostics. REST, SDK, MCP and the Agent Builder node must call one versioned, policy-enforced gateway. |

#### Required operating architecture

Helix should explicitly separate four planes. This is more important than adding another graph store or another LLM extractor.

```text
Control plane: organizations, credentials, catalogue, models, lakes, Context Products,
               ontology profiles, policies, draft/release lifecycle and consumer grants.

Semantic data plane: capture/CDC -> queue -> idempotent workers -> artifact store ->
                     normalization/extraction/reconciliation/Compose -> impact planner.

Governance plane: evidence/lineage, PEP/RLS, quality gates, SHACL/CQ/evaluations,
                  approval, attestation, audit, rollback and policy decisions.

Serving plane: published release graph/index/OKF artifacts -> Atlas -> REST/SDK/MCP ->
               Agent Builder and external consumers, always product/version/as-of scoped.
```

Pulse belongs to the semantic data plane, not only to a UI scheduling option. A source change should create a durable event, resolve it to impacted artifacts/mappings, enqueue an idempotent derivation plan, run only affected stages, validate the resulting diff, and present a governed proposal or safe automatic low-risk update. It must not simply re-run all Compose work or directly alter a published release.

#### Implementation order

1. **Operationalize one gold path first:** PostgreSQL plus documents -> raw/parsed/normalized evidence -> Compose/reconciliation -> approval -> OKF release -> version-pinned query. Add durable jobs, retry/DLQ/replay, observability and end-to-end acceptance tests before broadening connector count.
2. **Create the semantic artifact contracts:** raw snapshot, parsed document/record, normalized value, chunk, extraction candidate, semantic mapping, conflict decision, ontology proposal, derivation plan and release artifact. Give every contract stable IDs and lineage.
3. **Build normalization and semantic mapping before more autonomous extraction:** this gives cross-source consistency, lowers LLM ambiguity/cost and makes incremental Pulse impact analysis feasible.
4. **Add Semantica-inspired algorithms behind evaluation gates:** parser/chunker variants, NER/events/triplets, source credibility, dedup scoring, graph diagnostics, temporal reasoning and ontology modules. Measure them on Helix gold fixtures; do not accept them because an adapter exists.
5. **Make Atlas and the gateway prove the product:** show evidence and diffs to stewards; expose only published, policy-filtered Context Product versions to Agent Builder, REST/SDK and MCP consumers.

#### Non-negotiable rules

- No random/hash embedding fallback, silent parser/chunker fallback, or silent semantic repair may affect retrieval, reconciliation or accepted truth.
- No direct write from extraction, reasoning, external MCP tools or a plugin into a certified graph/release.
- No source connector, worker or query may bypass tenant/product/release authorization, approved credentials or the Model Catalogue.
- Every automated semantic change must be reproducible from versioned input artifacts and have an impact explanation, evidence citations and a rollback path.
- Add breadth only when a stage has ownership, tests, observability, a security boundary and a clear release contract.

This is the recommended synthesis of both architectures: Semantica supplies the richer semantic-processing blueprint; Helix supplies the governed Context Product architecture. Combining them this way will make Helix's semantic backbone stronger without sacrificing its differentiator.

### Expanded package audit: remaining Semantica modules

| Area | Substantive capability | Source-level limitation | Safe Helix use |
|---|---|---|---|
| change_management | Snapshot/version storage, checksums, node/edge diff, tags, mutation history, restore and ontology-diff concepts. | In-memory/SQLite-oriented; no tenant, source watermark, immutable release or transactional publishing model. | Borrow comparison/rollback semantics for Atlas and Pulse; retain Helix ProductVersion and release ledger as authority. |
| conflicts and deduplication | Conflict taxonomy, source credibility, investigation/report concepts, string/property/relationship scoring, blocking, clustering and merge strategies. | Heuristic/fixed-vocabulary paths; local merge logic can simplify values and does not provide governed published-graph mutation. | Use candidate ranking, explanation and steward UX only; force evidence, approval, rollback and policy checks in Helix. |
| embeddings and vector_store | Multiple embedder/vector backends, hybrid/RRF patterns, filtering and decision-embedding ideas. | Text fallback is deterministic hash vectors described as nonsemantic; generic vector-store fallback is random vectors; Llama store is an explicit random placeholder. Namespace management is in-memory, not RLS. | Reuse RRF/adapter concepts only. Helix must fail closed on missing semantic models and record model/version/dimension/input hash/cost. |
| ingest | Broad file, DB, cloud, stream, API, email, repo, MCP, feed and warehouse adapters; SSRF utility has useful private/loopback/link-local/reserved-IP and redirect/DNS controls. | Streams use local threads/counters, not durable offsets/leases/DLQ/checkpoints. Some DB exporter/query paths interpolate where/order strings; Snowflake documents caller WHERE text appended verbatim. | Borrow contracts and SSRF protections behind Helix vault, source policy, parameterized/allow-listed queries, watermarks and durable workers. |
| parse and split | PDF/DOCX/XLSX/PPTX/HTML/image/OCR/email/code/data parsers, optional Docling adapter, and structural/table/semantic/graph/ontology chunk strategies. | Docling is optional; parsing fallbacks can be lossy. Some advanced splitters silently delegate: LLM splitting retains the rough chunk, ontology-aware delegates to entity-aware, topic-based delegates to semantic-transformer. | Build deterministic chunks with immutable page/table/cell/span anchors, explicit fallback telemetry and document-quality benchmarks. |
| pipeline | Builder, templates, dependency validation, sequential execution, retry/failure hooks and delta-mode contract. | No durable run state, queue, scheduler, idempotency, resume, cross-instance coordinator or actual parallel/resource enforcement. | Use as UX/DSL inspiration only, not as Pulse infrastructure. |
| graph_store and triplet_store | Neo4j/FalkorDB/Neptune/AGE adapters; RDF/triple-store facade for Blazegraph/Jena/RDF4J/Anzo/Oxigraph, SPARQL and named-graph delta. | Adapter presence is not live backend proof. Some fallback/delete/inference/bulk paths are explicitly incomplete. Named-graph delta presupposes stored snapshots. | Use as interface/reference material for Helix Neo4j/Fuseki/RDF work, protected by release, tenant, evidence and health contracts. |
| provenance | W3C-PROV-inspired entities/activities/agents, property/chunk sources, ancestry/descendency, checksums and chain verification. | Defaults are in-memory unless SQLite is supplied; no distributed audit/tenant/object-store control plane. | Extend Helix evidence/attestation ledger with selected source/activity/checksum semantics. |
| reasoning | Datalog, simple deductive/abductive/rete/graph/SPARQL reasoning and explanation structures. | Process-local facts/rules; temporal reasoning module is very thin; no authoritative OWL/SHACL policy assurance. | Produce versioned, explainable inference proposals—not unreviewed facts. |
| export | RDF/OWL, JSON/YAML/CSV/Arrow/Parquet, GraphML/GEXF/DOT, Neo4j CSV/Cypher/LPG/Arango and report output. | Export generation is not signing, artifact registry, access-controlled release or interoperability proof. | Add selected output formats after semantic-fidelity/release tests. |
| seed, llms, utils and evals | Local seed/bootstrap, provider wrappers, logging/progress and helper functions. | Model wrappers lack Helix-style central policy/budget isolation. Progress is process-local. evals is effectively only an init file, not an evaluation framework. | Keep Helix Model Catalogue/gateway; build explicit extraction, ontology, retrieval and CDC regression suites. |

## 2.9 Semantica plugin assets and runtime plugin registry

### What is present

The root plugins directory contains **43 asset files**:

- eight client-manifest directories: Claude, Cline, Codex, Continue, Cursor, OpenClaw, VS Code and Windsurf;
- eight plugin manifests and eight marketplace manifests;
- six platform README files;
- seventeen SKILL.md prompt playbooks covering causal, change, decision, deduplicate, embed, explain, export, extract, ingest, ontology, policy, provenance, query, reason, temporal, validate and visualize;
- three agent prompt profiles: decision advisor, explainability and KG assistant;
- one hooks JSON file.

These are client-facing prompt/playbook assets. They are not implementation adapters, executable IDE extensions, authenticated connector code, a Context Product gateway, or tests. There is no dispatcher that maps the advertised slash commands to an execution path.

### Manifest and prompt quality findings

Five manifests (Cline, Continue, OpenClaw, VS Code and Windsurf) configure standard-input/output execution of python -m semantica.mcp_server. Claude, Codex and Cursor declare no MCP connection. Claude, Codex and Cursor also point at ./skills and/or ./agents even though the shared assets live in sibling directories; the other manifests use ../skills and ../agents. Relative-path resolution is client-dependent, so this is a likely packaging defect that requires installation tests rather than a claim that every client installation fails.

The prompt packs are a useful **UX taxonomy**, but not reliable executable documentation. Examples reference paths and APIs absent from the reviewed source, including semantica.policy.PolicyEngine, semantica.query.QueryEngine, semantica.ontology.OntologyManager, semantica.provenance.ProvenanceTracer and semantica.provenance.change_tracker.ChangeTracker. Other recipes assume incompatible extraction/validation methods or an AgentContext shape that does not match the current implementation. The KG assistant itself warns about a deduplication methods recursion defect and directs users to bypass that API. Use the ideas, but rewrite every skill against tested Helix contracts.

The hooks use Unix shell, jq, grep and command substitution; they are not portable to this Windows environment. Their claimed provenance check only echoes a string; it does not capture or verify provenance. They are not a security or governance control.

### Separate Python runtime plugin mechanism

Semantica core has a different PluginRegistry. It scans flat configured directories for Python files and loads them through importlib/spec.loader.exec_module; classes must expose initialize and execute, and basic dependency recursion/cleanup is implemented. It does **not** consume the client manifests above.

This dynamic loader has no publisher signature/trust verification, sandbox, permission/egress model, lockfile, semver constraint solver, cycle detection, transactional rollback or tenant boundary. It should never be copied into the Helix API process.

### What Helix should adopt instead

Adopt a declarative extension contract:

1. signed/approved connector, parser, transform and visualization packages;
2. declared inputs/outputs, capability scopes, egress requirements, supported artifact versions and resource limits;
3. product/tenant-scoped credentials and approved model access;
4. isolated worker execution, deterministic package/version pinning, audit, revocation and rollback;
5. contract, installation and compatibility tests for every Agent Builder, IDE and MCP client.

## 2.10 Semantica MCP audit: useful prototype, not a Helix gateway

There are **two divergent MCP implementations**.

| Implementation | Packaging and interface | Assessment |
|---|---|---|
| semantica.mcp_server | The project entry point semantica-mcp targets this packaged, raw newline JSON-RPC stdio server. It reports protocol 2024-11-05, has 12 tools and 3 resources. The tools cover extraction, decision recording/query/precedents/causal chain, direct entity/edge writes, reasoning, graph analytics, export and summary. Resources cover graph summary, decisions and schema info. | A useful trusted-local developer prototype. It is not a versioned Context Product consumer interface. |
| root mcp directory | A second, unshipped 14-file implementation describes 17 tools and 4 resources, adding full extraction, graph search, decision impact, abductive reasoning and provenance. | Its README claims pip install -e ".[mcp]" and python -m mcp, but pyproject has no mcp optional extra and package discovery includes only semantica* and integrations*. It is not installed with the distribution and risks collision with the independently named Python mcp package. |

The two servers conflict in tool/resource counts, documentation and versioning: project metadata is 0.6.5 while both server declarations identify 0.4.0. This needs a single supported implementation before external use.

Both versions create one shared in-memory ContextGraph per process. Their automatic restore calls graph.load(path), while ContextGraph exposes load_from_file(path), so configured automatic restore is caught/logged as a warning rather than working. Neither server saves mutations automatically; direct MCP writes are lost when the process exits.

They are also missing every control that Helix must provide: authentication, user/tenant/product/release/as-of scope, RLS/PEP, grants, source policy, human approval, immutable audit/attestation, rate/cost limits, durable jobs and replay. Direct write tools mutate graph facts and decisions.

Source-level API-shape defects reinforce that conclusion: labels/metadata are passed in a shape ContextGraph does not return as a top-level label; category/outcome filtering reads top-level fields although decision data is nested; edge count falls back to zero because ContextGraph exposes stats rather than edge_count; PageRank receives a graph shape it does not expect; advertised JSON schemas are not enforced before dispatch. The packaged server also lacks JSON-RPC batch handling; the top-level server accepts unbounded input/result payloads.

### Correct MCP pattern for Helix

Build one transport-neutral, versioned gateway that serves REST, SDK and MCP from the same contract. Every request should require a principal plus tenant, Context Product, release/version and optionally as-of coordinate. Start read-only with query, explain, lineage, evidence and health resources. Make mutations proposal-only, reviewable and idempotent. Add tool scopes, pagination/output budgets, cost/token traces, citations, durable job handles, audit/replay and revocation. Do not copy Semantica's direct in-memory mutation server.

## 2.11 Explorer, integrations, deployment and client-workflow lessons

### Explorer

The root explorer directory is a real React 19/Vite/TypeScript workbench with about 97 TypeScript/TSX files and ten workspaces: graph, ontology, vocabulary, decision, reasoning, SPARQL, lineage, enrich/entity resolution, import/export, manage and diff/merge. It uses Sigma, Graphology/ForceAtlas2, React Query, Monaco and XYFlow. Its UI contains valuable ideas for Helix Atlas: graph inspector/neighborhoods/path analytics, temporal overlay, ontology editor/health/SHACL/SKOS/alignment/proposal review, provenance/lineage, decision views, entity resolution and diff/merge.

The Python Explorer backend is likewise substantive, with routes for graph, analytics, decisions, temporal snapshots/diffs, enrichment, import/export, provenance, SPARQL, vocabulary and ontology proposals/versions. It now protects API routes with a single SEMANTICA_API_KEY and explicitly returns 503 when no key is configured, unless an unsafe anonymous environment flag is set. The root README saying there is no built-in auth is therefore stale.

It is still not a Helix Atlas backend: GraphSession uses an in-memory ContextGraph; annotations/search/cache are process-local; provenance becomes persistent only when a SQLite path is configured; FalkorDB environment variables are explicitly retained for future direct support. It has no tenant/user/role model, Context Product/release/draft/as-of coordinates, RLS or enterprise authorization. Rebuild selected UX/workflow concepts against Helix's persistent and policy-scoped APIs rather than transplanting its session model.

### Integrations and deployment

The Agno integration files are useful examples of agent memory, shared context, knowledge graph and decision tool adapters. Their defaults/fallbacks are commonly in-memory ContextGraph/FAISS/cache paths and do not bind operations to product release, tenant or grants.

The OpenClaw REST adapter currently calls legacy paths such as /extract, /entities, /relationships, /decisions/search, /causal-chain, /export and /graph/summary. The current Explorer routes use /api/enrich/extract, /api/reason, /api/export and /api/graph paths; the legacy handlers were not found. Its REST mode is therefore not verified compatible with the shipped server. Its MCP mode can only be considered after the separate MCP service and contract are made consistent.

The deploy directory is genuine scaffolding: Docker, Compose, Kubernetes, Helm, Render, Railway, Fly, GCP and Azure assets package/deploy the Explorer web application, with health probes, some network-policy material and API-key guidance. It is not deployment for a complete Context Layer: it does not create a compilation worker, queue, scheduler, CDC service, model gateway, artifact store or Context Product registry. Some Kubernetes/Helm values contain explicit placeholder image digests/hosts, and HPA/replicas do not make an in-memory GraphSession durable.

### Updated adoption priority

1. Normalization contract and provenance.
2. Competency questions, ontology documentation and real SHACL release gates.
3. Document parsing/chunking/extraction adapters with benchmarks and exact anchors.
4. Explorer UX/API patterns rebuilt against Helix product/version/draft/as-of and authorization contracts.
5. Graph diagnostics, temporal reasoning and conflict/dedup insights as proposal-only Atlas features.
6. A single versioned REST/MCP/SDK consumption contract for Agent Builder and external users.
7. Durable worker/CDC/release operation before importing more stores, exports or client plugins.

### Additional non-adoption rules

- Do not copy the Semantica worker, generic /build endpoint, local pipeline engine or deploy manifests as a Helix operating topology.
- Do not permit hash/random embedding fallbacks or in-memory namespace maps in retrieval/reconciliation decisions.
- Do not use either Semantica MCP implementation or its direct-write tools as an enterprise Context Product gateway.
- Do not use plugin prompts, hooks or dynamic Python loading as an authorization, provenance or extension-control mechanism.

---

# 3. OpenKB and PageIndex detailed analysis

## First correction: PageIndex is not PageRank

The OpenKB source contains **PageIndex**, not PageRank. Searches of the repository find no PageRank/page-rank implementation. PageIndex is a hierarchical document/page tree service used for “vectorless reasoning-based retrieval.” It still uses models/LLMs to construct and reason over a document hierarchy; “vectorless” does not mean model-free, deterministic, or necessarily more accurate.

## What OpenKB actually builds

OpenKB is an Apache-2.0, alpha-stage, local-first document knowledge base. Its principal dependencies include `pageindex==0.3.0.dev3`, MarkItDown, PyMuPDF-related PDF handling, LiteLLM, OpenAI Agents SDK, watchdog, YAML and local locking utilities.

Its source architecture includes:

| Area | Important files / behavior |
|---|---|
| Conversion | `converter.py` calculates content SHA-256, retains raw sources, converts PDFs and other documents to Markdown, handles images and writes atomically. PDFs at/above a configured threshold (default 20 pages) are routed to PageIndex; other files go through MarkItDown or simpler paths. |
| Long-document indexing | `indexer.py` uploads/adds documents through `PageIndexClient`, builds a document tree and page artifacts, and retries PageIndex tree creation up to three times because the source explicitly notes TOC accuracy is stochastic. |
| KB schema | `schema.py` creates a wiki-like `sources/`, `summaries/`, `concepts/`, `entities/`, `explorations/`, report/index/log layout. It calls its Markdown format “OKF v0.1”; it is not a full official v0.2 conformance implementation. |
| LLM compilation | `agent/compiler.py` performs summary, concept-plan, concept/entity rewrite and index work. It can create useful navigable knowledge artifacts. |
| Query | `agent/query.py` gives an agent tools such as file reading, targeted PageIndex page-range retrieval and image access. |
| Change/watch | `watch_service.py`, watcher/state/mutation/locks/add coordinator use debouncing, a per-KB worker, journals/snapshots/rollback/recovery and atomic local writes. |
| Quality/usability | `lint.py` checks wiki links/orphans/missing artifacts/index sync/YAML/selected format fields. `visualize.py` produces a simple static wiki-link graph. |
| API/UI | `api.py` and route modules provide a local REST/workbench interface. Authentication is opt-in and warns when an API token is absent. |

## What it does well

1. **Long-document routing.** Distinguishing short documents (whole Markdown context) from long documents (hierarchical page retrieval) is a practical strategy that can reduce prompt size and improve navigation.
2. **Targeted page access.** Query tools can retrieve a relevant page range instead of blindly sending every page to an LLM.
3. **Local durability habits.** SHA-256 registry, atomic writes, locks, journals, snapshots, rollback/recovery and a linter are good lightweight product-engineering patterns.
4. **Human-readable artifacts.** The Markdown/wiki output, source summaries and static graph make a knowledge base inspectable by humans.
5. **Change watching for local files.** The debounced per-KB watcher is useful for a personal/local workbench.

## What it does not provide for AgentHelix

| AgentHelix requirement | OpenKB position |
|---|---|
| Multi-tenant product/lake isolation and database RLS | Not present; it is filesystem/local-KB oriented. |
| Governed ontology/relationship acceptance | Not present as a controlled product lifecycle. LLM compilation rewrites wiki pages. |
| Relational/CRM/ERP/warehouse connectors | Not its focus. |
| Bi-temporal facts and frozen Context Product versions | Not a core feature. |
| Enterprise release/grant/gateway policy | Not present. Local API auth is optional. |
| Durable remote CDC and distributed worker operation | File watcher is local/process-oriented, not a production CDC service. |
| Authoring preservation | Recompile can overwrite manual concept/entity bodies; unsuitable as the authoritative authoring store. |
| Provenance-grade graph truth | Source links exist, but not Helix’s evidence/revision/review/certification architecture. |
| Official OKF v0.2 producer/validator | No. Its schema uses a useful markdown subset and labels it v0.1. |

## Accuracy: what can and cannot be claimed

There is **no benchmark, held-out corpus evaluation, or accuracy evidence in the inspected OpenKB repository** that supports a claim that PageIndex/OpenKB is more accurate than Docling, a vector retrieval system, or Helix’s existing approach.

Also, the comparison “OpenKB versus Docling” is technically the wrong comparison:

- **Docling/MarkItDown/PyMuPDF** primarily address parsing, layout/OCR, tables, cells, pages and conversion to structured Markdown/document representations.
- **PageIndex** addresses long-document organization and retrieval over pages/sections after or alongside document processing.

They can be combined. In fact, OpenKB already uses MarkItDown/PyMuPDF for conversion and PageIndex for selected long PDFs. Its own `indexer.py` acknowledges that table-of-contents/tree accuracy is stochastic and retries the operation; that is a reason to evaluate it carefully, not a reason to reject it outright.

The correct evaluation before product adoption is a representative, governed benchmark:

| Test dimension | Measure |
|---|---|
| Retrieval | Recall@k/coverage of the correct section/page for real user questions. |
| Grounding | Percentage of answer claims tied to exact source page/section/table/cell anchors. |
| Document fidelity | Tables, headings, footnotes, scans/OCR, images, multi-column layouts, DOCX/XLSX/PDF handling. |
| Context quality | Human-rated completeness, absence of irrelevant context, contradiction handling and citation correctness. |
| Ontology impact | Precision/recall of proposed concepts, entities, relationships, glossary terms and mappings after Helix validation. |
| Operations | Cost/page, latency, retry/error rate, data-residency behavior and reproducibility. |
| Safety | Prompt-injection resistance in source documents, tenant isolation, deletion/retention, malformed document handling. |

## Recommended OpenKB integration pattern

Use OpenKB ideas, not OpenKB as the platform’s database of truth:

```text
Raw document + immutable hash
        │
        ├── Helix parser stage (Docling/MarkItDown/PDF fallback, page/table anchors)
        │
        ├── Retrieval-router decision
        │      ├── short/simple → normal Helix passage/graph retrieval
        │      └── long/complex → PageIndex-style hierarchy + targeted page tool
        │
        ├── governed semantic extraction / normalization / reconciliation
        │
        ├── proposal with source spans, model/parser/index versions and cost
        │
        └── Atlas review → accepted graph/release/OKF artifact
```

Specific rules for a safe integration:

1. Make PageIndex an optional, feature-flagged retrieval backend for long/complex documents, selected by measurable routing criteria.
2. Store raw file hash, parser output, page mapping, PageIndex tree/version, retrieved ranges and model/index errors in Helix evidence records.
3. Send source material to PageIndex Cloud only with explicit customer consent, data-residency/DPA review and an alternative local/offline route.
4. Route all LLM calls through Helix Model Catalogue/gateway; do not inherit OpenKB’s direct LiteLLM/OpenAI-Agent key path.
5. Treat OpenKB-generated concepts/entities/wiki pages as candidates. Never let a recompile overwrite accepted Helix glossary or ontology content.
6. Reuse its lint concepts for Helix’s OKF/file-tree quality checks: broken links, orphans, stale index, missing source artifacts and invalid front matter.
7. Do not expose its local API model directly to enterprise users; it warns when API auth is not configured and is not designed as a multi-tenant policy gateway.

## OpenKB decision

**Worth piloting:** hierarchical long-document retrieval, targeted page-range tools, source hashes, local artifact linting and robust file-write/recovery patterns.

**Do not use as the core Context Layer:** its local filesystem data model, optional auth, direct LLM orchestration, wiki rewrite behavior and simple graph are below the governance, temporal, connector and release requirements of AgentHelix.

---

# 4. Cross-repository capability map and recommended direction

| Capability | Best current Helix position | Best external lesson | Recommended action |
|---|---|---|---|
| OKF bundles | Concrete compiler/reader/writer/exporter and sample-bundle compatibility. | Official repo defines conventions/reference behavior. | Add independent bidirectional release tests and a v0.2 conformance fixture suite. |
| Tenant/product/release governance | Helix is strongest. | Neither Semantica nor OpenKB substitutes for it. | Keep Helix as authority. |
| Bitemporal graph semantics | Helix has durable valid/record time plus frozen version reads. | Semantica adds interval/coverage reasoning ideas. | Add explainable temporal diagnostics, retain Helix persistence model. |
| Ontology engineering | Helix has governed proposals/acceptance and evidence. | Semantica adds competency questions, OWL/SKOS, modules/reuse/docs. | Add contracts/exports/tests; do not adopt placeholder validation. |
| Reconciliation | Helix already has candidates, conflict types, deep evidence and human decisions. | Semantica offers dedup/conflict/cluster ideas. | Enrich ranking/diagnostics as proposal-only work. |
| Normalization | Helix has focused normalisation in classification/reconciliation. | Semantica has broad deterministic text/date/number/entity components. | Build a first-class immutable normalisation stage. |
| Semantic extraction | Helix is governed but narrower. | Semantica has NER/event/coref/triplet method matrix. | Add typed adapters behind Helix model/evidence policy. |
| Documents | Helix has document connection logic but Docling is not packaged in base requirements. | OpenKB offers PageIndex routing/lint; Semantica has parser/split ideas. | Build a pinned, benchmarked parser + long-document router. |
| Graph analysis/visualization | Helix has Atlas backend records/diffs/queues. | Semantica has analytics/temporal visualization designs. | Build stable API-driven Atlas views, not a direct Python UI transplant. |
| Change detection | Helix has events, watermarks, derivation jobs. | OpenKB watcher and Semantica pipeline offer patterns only. | Implement durable CDC/scheduling/workers, idempotency and selective invalidation tests. |
| External consumption | Helix has release/gateway/MCP code. | Semantica contributes tool taxonomy but its two MCP servers are divergent local prototypes; OpenKB contributes local-workbench patterns. | Finish one version-pinned consumer contract, grants, audit/replay, output/cost controls and real client tests. |
| Workers, plugins and client delivery | Helix has backend lifecycle records but lacks a demonstrated always-on Pulse topology and Agent Builder node. | Semantica exposes useful UX/manifest ideas, but its worker is idle, plugin loader is unsafe dynamic Python, and client assets have API/path drift. | Build signed extension contracts plus a durable worker/CDC plane; generate/test IDE, SDK, Agent Builder and MCP delivery from one contract. |

## Prioritized implementation roadmap

### Phase 1 — make the existing core demonstrably runnable

1. Install/pin declared development and optional dependencies; run the Helix suite and repair environment/test failures.
2. Establish Docker/CI fixtures for PostgreSQL, Redis, object storage, one LLM stub and an OKF artifact verifier.
3. Make the PostgreSQL → profile → compose proposal → review → OKF ZIP → release → gateway/MCP scenario an automated acceptance test.
4. Implement/disable Neo4j transparently; make Fuseki external durability explicit.
5. Package and benchmark the document stack, including a Docling optional extra if it is a product promise.

### Phase 2 — make Pulse truly incremental

1. Build connector-specific CDC/polling services and a durable job/queue worker.
2. Define change-impact rules from source objects/columns/document sections to ontology/retrieval/OKF artifacts.
3. Preserve stable concept IDs, evidence hashes and release lineage across selective recomputations.
4. Add retries, dead-letter handling, observability, cost budgets and manual replay/rollback.

### Phase 3 — adopt the best external ideas safely

1. Add normalization provenance, competency questions and actual SHACL release gates.
2. Introduce governed NER/event/triplet extraction adapters and graph/temporal diagnostics.
3. Pilot PageIndex-style routing for long documents against a measured corpus.
4. Build Atlas visualizations around versions, evidence, time and approval—not just attractive force graphs.
5. Deliver the Agent Builder Context Product component and a version-pinned REST/MCP developer experience.

### Detailed execution plan and exit gates

The three phases above are the executive summary. This detailed plan is the recommended dependency order for implementation. It intentionally prioritizes the operating and semantic backbone before expanding connector, graph-store, agent or visualization breadth. A later phase may be prototyped early, but it should not be represented as a supported product capability until the exit criteria for its prerequisites are met.

| Priority | Outcome | Why it comes at this point |
|---|---|---|
| P0 | Reproducible engineering and deployment baseline. | Code presence is not proof of a working product path. |
| P1 | One end-to-end, governed Context Product gold path. | Proves the commercial core before functionality expands. |
| P2 | Immutable semantic artefact and mapping contracts. | Pulse, evidence, quality and cross-source meaning depend on these. |
| P3 | Durable, selective Pulse data plane. | Incremental updates require stable artefacts and mappings. |
| P4 | Domain-adaptive ontology engineering and semantic assurance. | More automation needs stronger quality and governance gates. |
| P5 | Measured document intelligence and extraction expansion. | Parser/extractor breadth is useful only when benchmarked and evidence-bound. |
| P6 | Atlas plus one governed consumption contract. | Users and agents must consume certified releases, not mutable working state. |
| P7 | Controlled expansion of connectors, stores, reasoning and integrations. | These multiply security and operational surface area. |

#### P0 - establish the truth and operating baseline

**Objective:** make current capability claims executable in a repeatable local/CI environment and define exactly when a feature is supported, optional, planned or disabled.

**Implementation work**

1. Publish a supported environment matrix: Python, PostgreSQL, queue/broker, object storage, operating system, model-provider stubs, parser extras, pySHACL, graph/triple/vector store extras and their supported versions.
2. Separate and pin the base application dependencies from optional extras. Missing Docling, pySHACL, Neo4j/Fuseki or provider libraries must result in an explicit unsupported/disabled state, never a late failure or silent fallback.
3. Create integration fixtures for PostgreSQL, object storage, the chosen queue, one deterministic LLM response stub, one embedding stub and the official OKF reader/conformance fixtures.
4. Add a runtime capability matrix visible to administrators and tests: `implemented and verified`, `implemented but unverified`, `optional dependency required`, `planned`, or `disabled`. Neo4j should remain planned/disabled until it provides the same tenant, release, evidence and rollback guarantees as the primary path.
5. Build a representative test corpus for the first vertical: relational payroll-style data, policy/payslip documents, known expected concepts/relations/metrics and controlled source-change fixtures.
6. Define production-quality bars now: no random/hash embedding fallback, no direct write to certified truth from an LLM/tool, no uncited source-derived fact, and no cross-tenant/product/release query without a policy decision.

**Exit criteria**

- A clean checkout can create the database schema, run migrations, start required services and execute the supported suite without manual intervention.
- Optional capabilities are accurately reported and tests cover their disabled behavior.
- A build/release record captures dependency versions, model configuration, environment identity and feature flags.

**Do not prioritize yet:** a broad connector catalogue, a second graph backend, PageIndex, general-purpose plugins or advanced graph visualizations.

#### P1 - prove one governed Context Product gold path

**Objective:** make one real Context Product journey work end to end. A payroll/payslip product is an excellent reference because it exercises relational data, documents, rules, metrics, privacy and temporal semantics.

**Required flow**

```text
approved source connection
  -> discovery/profile
  -> Model Catalogue selection
  -> Compose and ontology proposals
  -> evidence/reconciliation/steward review
  -> accepted draft and certification
  -> OKF compile/conformance check
  -> published release
  -> version-pinned REST/MCP retrieval with citations
```

**Implementation work**

1. Define a product acceptance fixture with source schema, documents, expected concepts/relations/metrics/rules, expected source anchors and deliberately hallucinated/unsupported candidate cases.
2. Make Compose write proposal records only. Validate each candidate against selected schema metadata, explicit mappings or quoted document evidence before it enters a review queue.
3. Finish the steward lifecycle as a single coherent flow: inspect evidence, accept/reject/map/keep-distinct, review a graph/ontology diff, certify, compile, publish and roll back a release.
4. Compile the accepted release to an OKF bundle; run Helix conformance plus an independent official/reference reader check; persist checksum, compiler version, source revision set, signed/attested release metadata and compatibility result.
5. Exercise a true consumer path with a non-admin identity. Grant an exact product/release, query via REST and MCP, verify citations and reject unauthorized, cross-tenant, draft and invalid as-of access.
6. Add failure acceptance tests for unavailable models, malformed source documents, unsupported relationship verbs, missing evidence, failed compile, revoked grant and attempted policy bypass.

**Exit criteria**

- The entire flow runs in CI without manual database edits or local process state.
- A released Context Product can be queried by a scoped consumer but cannot leak draft, another tenant's data or an unapproved result.
- Every answer can be traced to a specific release, evidence record and raw source artefact.

**Do not prioritize yet:** every possible source type, full Atlas polish or automated semantic update. Reliability and governance of this narrow path matter more.

#### P2 - create the semantic artefact backbone

**Objective:** make semantic processing explicit, reproducible and selectively recomputable. This is the highest-value architectural strengthening suggested by Semantica.

**Required artefact contracts**

| Artefact | Minimum immutable contents |
|---|---|
| Source snapshot | Connector/source object/version/watermark, extraction time, content/schema hash, access policy and manifest. |
| Parsed artefact | Parser/package/version, structural representation, page/table/cell/span anchors, warnings and source-snapshot link. |
| Normalized value/record | Raw value, canonical value, locale/timezone/unit/currency/language context, transformation version and warnings. |
| Chunk/record segment | Stable ID, parent artefact, exact range/keys, structural context, size metadata and chunker version. |
| Extraction candidate | Typed candidate, output schema, confidence, model/provider/version/cost, exact anchors and rationale. |
| Semantic mapping | Source object/field/passage -> canonical entity/property/metric/rule, transform/derivation, identity policy, evidence, confidence and approval state. |
| Conflict/reconciliation decision | Candidates, score/evidence, decision, steward, policy result, effective time and rollback/supersession link. |
| Derivation plan | Change inputs, impacted artefacts, stages, idempotency key, configuration versions, status, output diff and cost. |
| Release artefact | Product/release coordinates, accepted graph/ontology revision, OKF/index/export hashes, attestation and compatibility result. |

**Implementation work**

1. Define schemas, storage ownership, retention and API contracts for the artefacts above. Critical stage state must not exist only in task logs or LLM prompts.
2. Build a deterministic normalization service before adding more LLM extraction: text/Unicode, identifiers, aliases, dates/timezones, numbers, units, currencies, language and locale. Preserve raw input and record every transform version/warning.
3. Add the formal source-to-canonical semantic mapping model. It must show exactly how a table/column, record field, document passage or calculated expression corresponds to a canonical business term, and how that mapping was approved.
4. Store raw/parsed artifacts in immutable object storage with manifests/content hashes and tenant/product access policy. Retain layout/source evidence needed for later review, not only flattened extracted text.
5. Provide lineage queries from any published concept, metric or answer back through mappings, candidates, chunks, parsed artefacts and source snapshot.

**Exit criteria**

- A reviewer can answer where a semantic fact came from, which source version/model/transform produced it and who accepted it.
- A field/date/unit/name change resolves to directly impacted semantic artefacts without a full graph scan.
- Re-running a deterministic stage with unchanged inputs produces the same output or an explicit, versioned successor.

#### P3 - operationalize Pulse as a durable semantic data plane

**Objective:** turn events, watermarks and derivation records into a continuously operating, selective and recoverable update system.

**Implementation work**

1. Select one durable job architecture and operate it as a product capability: transactional outbox or equivalent event emission, broker/queue, worker leases, heartbeats, idempotency keys, retries/back-off, dead-letter queue and replay tooling.
2. Deliver source capture in customer-value order: schema polling/snapshot diff for the first database, file/object manifest watcher for document sources, then database-native CDC where supported. Persist checkpoints outside process memory.
3. Build the impact planner on P2 artefacts: table/column/row/view/document-section/model/ontology-profile changes should resolve to impacted profile, mapping, chunk, extraction, graph, index and OKF artifacts.
4. Classify update risk: safe refresh, proposal-only semantic update, review-required ontology change and blocked/breaking change. A published semantic definition must never be silently replaced because a source changed.
5. Add selective re-embedding/retrieval rebuild, semantic regression tests, release-diff generation, cancellation, cost/token budgets and manual rollback/replay.
6. Publish operational telemetry: watermark age, queue depth, lag, failures/replays, changed artefact count, recomputation scope, cost, quality-gate failures and time to certified update.

**Exit criteria**

- Killing/restarting a worker loses no event and does not double-apply a change.
- A controlled source change executes only the impacted derivation plan and produces an explainable diff.
- Failure, retry, DLQ and replay have tested operator workflows.
- A released version remains queryable and immutable while its successor is recomputed/reviewed.

**Do not prioritize yet:** multi-region/multi-broker complexity. Prove the approach on one supported source/worker deployment.

#### P4 - introduce domain-adaptive ontology engineering and semantic assurance

**Objective:** progress from source-inferred ontology proposals to a domain/use-case-aware ontology engineering system.

**Implementation work**

1. Add a governed Ontology Profile per Context Product: domain/subdomain, intended decisions, stakeholders, competency questions, terminology, reference standards, identity rules, privacy/regulatory policy, language/locale, modelling conventions and allowed predicates.
2. Build composable modules: Helix enterprise core -> approved industry/domain module -> tenant canonical extension -> Context Product extension -> physical mappings. Version imports/crosswalks and do not copy entire external ontologies without review.
3. Build one genuine vertical pack for payroll after the P1 fixture, then add domains only where a steward, source corpus, competency suite and ownership model exist. The current healthcare pack is a mechanism demonstration, not a broad catalogue.
4. Add SKOS-style terminology: preferred/alternate/deprecated labels, language tags, acronyms, broader/narrower, exact/close match and reviewable synonym policy.
5. Turn competency questions into executable release tests. Add native constraints plus a pinned/tested pySHACL release gate; include identity, domain/range/cardinality, unit/currency and temporal validity checks.
6. Surface semantic-health metrics: orphan/disconnected entities, duplicate candidates, mapping/evidence coverage, relation completeness, competency/SHACL pass rate, steward overturn rate and breaking-change compatibility.
7. Keep reasoning/inference proposal-only until every inferred fact has evidence/proof, rule/model versioning and a defined approval policy.

**Exit criteria**

- A product owner can inspect/approve the ontology brief, module composition and mapping coverage before release.
- Required competency, shape and policy violations fail a release deterministically.
- An ontology-module change produces an impact/compatibility report for affected products and consumers.

#### P5 - expand document intelligence and extraction under measurement

**Objective:** gain Semantica-like processing breadth without creating an unmeasured semantic black box.

**Implementation work**

1. Establish a document evaluation corpus: native/scanned PDF payslips, policy PDFs, DOCX procedures, spreadsheets with merged cells/formulas, presentations, tables, multilingual content and low-quality scans.
2. Choose and pin parser adapters behind a capability contract. Pilot Docling only if it improves layout/table/OCR accuracy, citation preservation and operational reliability against measured baselines.
3. Build deterministic structural chunking first: page/table/section/record-aware boundaries, stable IDs, overlap policy, parent-child context and exact anchors. Record every fallback rather than silently changing strategy.
4. Add extraction adapters incrementally: typed entity/NER, relationships, events, coreference, triples/claims and table semantics. Require strict schemas, calibrated confidence, source evidence, model provenance and gold-fixture precision/recall.
5. Pilot PageIndex-style hierarchical/page-range routing only after baseline retrieval/evidence metrics exist. It must return versioned source ranges into Helix, never rewrite accepted ontology/wiki content directly.
6. Apply document-safety controls: distinguish source quotation from instruction, restrict tools/egress, enforce content policy and preserve reviewer-visible text.

**Exit criteria**

- Parser/chunker/extractor selection is backed by a published internal benchmark for the target corpus.
- Every generated semantic fact exposes a stable page/table/cell/span or record anchor.
- Fallback/degradation is observable and cannot silently lower certified semantic quality.

#### P6 - make Atlas and consumption prove the product

**Objective:** expose a trustworthy published Context Product to stewards, Agent Builder and external developers without exposing internal mutable state.

**Implementation work**

1. Define one transport-neutral, versioned Context Product contract. REST, SDK, MCP and the Agent Builder component must use the same policy layer and require principal, tenant, product, release/version and optional as-of coordinates.
2. Start external access read-only: query/search, graph neighborhood, evidence/citations, lineage, explanation, release/semantic diff and health. Make mutation proposal-only with idempotency, scopes and review routing.
3. Build Atlas for stewardship, not just graph pictures: evidence inspector, source anchors, ontology/module/mapping views, proposal/release diffs, valid/record time selector, impact reports, reconciliation queue, quality dashboard and OKF file-tree/artifact viewer.
4. Deliver the Agent Builder Context Product node against the published gateway. It must select an allowed release, expose retrieval/context settings, return trace/evidence metadata and never bypass grants or source policy.
5. Add external integration tests for an SDK example and at least one MCP/IDE client: grant/revocation, pagination/output budgets, citations, audit traces, rate/cost limits, prompt-injection resistance and release rollback.

**Exit criteria**

- A steward can see why a fact exists and what changes before publishing.
- An external consumer can use only its authorized published product/version through the gateway.
- REST, SDK, MCP and Agent Builder have consistent policy, citation and version behavior.

#### P7 - expand only verified capabilities

**Objective:** grow breadth after the semantic backbone, runtime and consumer contract are proven.

**Priority order within this phase**

1. Additional connectors selected by customer demand and backed by credential vaulting, SSRF protections, watermark semantics, tests and operational ownership.
2. Additional graph/triple/vector stores only for verified requirements. Neo4j must attain the PostgreSQL/OKF path's release/evidence/tenant/as-of guarantees; Fuseki/triple-store use must make named-graph/persistence responsibilities explicit.
3. Semantica-inspired graph diagnostics, temporal reasoning, conflict/dedup ranking and ontology alignment as Atlas proposal features.
4. Selected exports and SDKs generated from the same canonical contract.
5. Signed declarative extension packages for connectors/parsers/transforms/visualizations. Never dynamically import marketplace/tenant Python into the API process.

**Exit criteria**

- Every new capability has an owner, threat model, quality/performance test, operational runbook, versioned contract and release compatibility check.
- No expansion creates an ungoverned second data path or weakens the P0-P6 guarantees.

#### Program-level success metrics

| Dimension | Minimum measurable signal |
|---|---|
| Reproducibility | Percentage of release artefacts reproducible from the same input/configuration; failed reproduction count. |
| Semantic quality | Entity/relation/mapping precision and recall on gold fixtures; steward overturn rate; competency-question and SHACL pass rate. |
| Evidence quality | Percentage of accepted facts/metrics/rules with exact anchors and complete lineage. |
| Pulse efficiency | Changed versus total artefacts, recomputation time/cost, watermark lag and duplicate-job rate. |
| Reliability | Job success/retry/DLQ/replay rates, release rollback time and consumer error rate. |
| Governance | Cross-tenant denial tests, unauthorized access blocks, proposal-to-certified audit completeness and grant-revocation latency. |
| Consumer usefulness | Citation acceptance, retrieval relevance, latency and successful external integration rate. |

#### What must wait for the roadmap gates

- Copying Semantica wholesale or treating its module diagram as a deployment architecture.
- A broad connector catalogue without durable checkpoint/CDC/security semantics.
- A second graph backend merely because the UI can select it.
- Autonomous ontology/graph mutation, automatic merges or direct external MCP writes.
- PageIndex, Docling or advanced splitters before evidence/quality benchmarks exist.
- Attractive graph visualizations that cannot show source evidence, release/version, time or approval state.

The practical sequence is: **prove the governed gold path -> make semantic artefacts explicit -> operate selective Pulse -> enforce ontology quality -> expand documents/extraction -> expose one consistent consumer product -> grow breadth deliberately.**

## Final conclusion

The three external repositories are valuable, but they reinforce—not weaken—the central AgentHelix design decision: a Context Layer must be governed, versioned, evidence-backed and releasable.

AgentHelix already has the strongest enterprise foundation among the compared codebases for that role. The largest opportunities are operationalizing Pulse, packaging/testing document and connector capabilities, adding a normalization layer, importing Semantica’s quality/analytics ideas selectively, and piloting OpenKB’s PageIndex pattern where it demonstrably improves long-document retrieval.

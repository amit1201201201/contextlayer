"""The built-in type registry: the node types, edge families and the
constraints that make each type mean something.

Seven of the eight families ship with members. The eighth — `domain` — ships
empty on purpose; see ``DOMAIN_FAMILY`` below.

**Types are a governed registry, not an enum.** Ontology sprawl — 200 types
where 30 would do — is the failure mode of every catalogue product ever sold,
so registering a *custom* type is an approved act with an impact preview. The
built-ins below are the seed a lake starts from.

The taxonomy that ends three-way overlap, stated once and referenced everywhere:

    a Skill **reasons** · a Decision Rule **evaluates** ·
    a Process **maps** · a consumption playbook **orders**
"""
from __future__ import annotations

from typing import Any

# --------------------------------------------------------------------------- #
#  Node types
# --------------------------------------------------------------------------- #
BUILTIN_NODE_TYPES: list[dict[str, Any]] = [
    {
        "key": "Entity",
        "label": "Entity",
        "description": "A thing the business has: Employee, Vendor, Invoice.",
        "required_frontmatter": ["type", "title"],
        "constraints": [
            {
                "key": "entity_is_grounded",
                "kind": "required_edge",
                "spec": {"edge": "grounded_in", "direction": "out", "min": 1},
                "message": "An Entity must be grounded_in at least one Source Table.",
                "severity": "error",
            }
        ],
    },
    {
        "key": "Metric",
        "label": "Metric",
        "description": "A number the business steers by, with a governed definition.",
        "required_frontmatter": ["type", "title", "description"],
        "constraints": [
            {
                "key": "metric_measures_an_entity",
                "kind": "required_edge",
                "spec": {"edge": "measures", "direction": "out", "min": 1},
                "message": "A Metric must measure at least one Entity.",
                "severity": "error",
            },
            {
                "key": "metric_is_grounded",
                "kind": "required_edge",
                "spec": {"edge": "grounded_in", "direction": "out", "min": 1},
                "message": "A Metric must be grounded_in at least one Source Table.",
                "severity": "error",
            },
        ],
    },
    {
        "key": "Business Rule",
        "label": "Business Rule",
        "description": (
            "A policy that constrains what an answer may say. Most are "
            "descriptive; the ones a business runs on daily become executable "
            "Decision Rules."
        ),
        "required_frontmatter": ["type", "title", "description"],
        "constraints": [
            {
                "key": "rule_has_an_owner",
                "kind": "required_frontmatter",
                "spec": {"fields": ["owner"]},
                "message": "A Business Rule must have a named owner.",
                "severity": "error",
            },
            {
                "key": "rule_has_a_citation",
                "kind": "required_edge",
                "spec": {"edge": "grounded_in", "direction": "out", "min": 1},
                "message": "A Business Rule must cite the document or statute it implements.",
                "severity": "error",
            },
        ],
    },
    {
        "key": "Glossary Term",
        "label": "Glossary Term",
        "description": "What a word means here, including what it does NOT mean.",
        "required_frontmatter": ["type", "title", "description"],
        "constraints": [],
    },
    {
        # THE SIXTH KNOWLEDGE CLASS, and its absence had a visible cost. A
        # rating scale — Exceptional, Strong, Effective, Developing — is four
        # VALUES of one attribute of Performance Review. With nowhere to put
        # them they were extracted as four standalone Glossary Terms, which is
        # why a 51-term glossary reads as padded: `Output`, `Effective` and
        # `Strong` are not terms the business defines, they are the levels of a
        # scale it uses.
        #
        # Deliberately NOT an Entity: an attribute has no independent existence
        # — you cannot ask "how many Effectives are there" — and modelling it as
        # one would put it in the entity count and offer it as a relationship
        # endpoint, both of which would be wrong.
        "key": "Attribute",
        "label": "Attribute",
        "description": (
            "A property of an entity, and the values it may take. Not a thing "
            "in its own right — a grade band, a rating level, a status."
        ),
        "required_frontmatter": ["type", "title"],
        "constraints": [],
    },
    {
        "key": "Document",
        "label": "Document",
        "description": "A policy, SOP or spreadsheet, with its version lineage.",
        "required_frontmatter": ["type", "title"],
        "constraints": [],
    },
    {
        "key": "Source Table",
        "label": "Source Table",
        "description": "A table or view in a connected system. Extracted, never authored.",
        "required_frontmatter": ["type", "title", "resource"],
        "constraints": [],
    },
    # ---- the context layer ------------------------------------------------
    #
    # Approved instructions from the Context Studio land as concepts so that
    # they appear in the repository and the graph beside the technical and
    # business layers. Kept as their OWN types rather than filed under Business
    # Rule: a rule the semantic build derived from the data and a policy a
    # person approved from a PDF answer different questions, and a reader who
    # cannot tell them apart cannot audit either. `layers.node_layer` reads
    # these two keys to draw the third graph.
    {
        "key": "Policy",
        "label": "Policy",
        "description": (
            "An approved instruction that conditions access or action — who may "
            "do what, under which circumstances, cited to the sentence it came "
            "from. Enforced at runtime by the Context Resolver."
        ),
        "required_frontmatter": ["type", "title", "description"],
        "constraints": [],
    },
    {
        "key": "Guardrail",
        "label": "Guardrail",
        "description": (
            "An absolute prohibition. Beats every policy and every exception, "
            "and nothing written later reverses it."
        ),
        "required_frontmatter": ["type", "title", "description"],
        "constraints": [],
    },
    {
        "key": "Anti-Pattern",
        "label": "Anti-Pattern",
        "description": "Negative knowledge — what must never be done, and why.",
        "required_frontmatter": ["type", "title", "description"],
        "constraints": [],
    },
    {
        "key": "Process",
        "label": "Process",
        "description": "How work flows, step by step. A Process MAPS.",
        "required_frontmatter": ["type", "title"],
        "constraints": [],
    },
    {
        "key": "Skill",
        "label": "Skill",
        "description": (
            "Expertise as a first-class governed asset — the third circle of "
            "context (knowledge, EXPERTISE, norms) that no catalogue treats as "
            "first-class. Markdown carries when and why; the bound artifact "
            "carries the deterministic how, which preserves the no-LLM-math law. "
            "A Skill REASONS. Its SKILL.md export is its serialization."
        ),
        "required_frontmatter": ["type", "title", "capability_statement"],
        "constraints": [
            {
                "key": "skill_invokes_a_deterministic_artifact",
                "kind": "required_edge",
                "spec": {"edge": "invokes", "direction": "out", "min": 1},
                "message": (
                    "A Skill must invoke at least one deterministic artifact. "
                    "Reasoning with no bound artifact is an opinion."
                ),
                "severity": "error",
            },
            {
                "key": "skill_serves_a_persona",
                "kind": "required_edge",
                "spec": {"edge": "serves", "direction": "out", "min": 1},
                "message": "A Skill must serve at least one persona.",
                "severity": "error",
            },
        ],
    },
    {
        "key": "Attested Computation",
        "label": "Attested Computation",
        "description": (
            "Sanctioned computation as its own concept — OKF v0.2 §10. Its own "
            "concept rather than a field on a metric, because runtime decides "
            "what parameters mean, one computation backs many consumers, and "
            "trust state is per computation."
        ),
        "required_frontmatter": ["type", "title", "runtime"],
        "constraints": [
            {
                "key": "computation_declares_a_runtime",
                "kind": "required_frontmatter",
                "spec": {"fields": ["runtime"]},
                "message": (
                    "An Attested Computation must declare its runtime: "
                    "`parameters` is meaningless until you know what binds them."
                ),
                "severity": "error",
            }
        ],
    },
    {
        "key": "Few-Shot Example",
        "label": "Few-Shot Example",
        "description": (
            "A governed question/answer exemplar. `role` is either `exemplar` "
            "(may enter a prompt) or `gate` (a release test, NEVER entered into "
            "a prompt) — mixing them means the pass rate measures whether the "
            "model can copy an example it was handed, which is memorisation "
            "rather than capability."
        ),
        "required_frontmatter": ["type", "question", "expected", "intent", "role"],
        "constraints": [
            {
                "key": "example_exemplifies_something",
                "kind": "required_edge",
                "spec": {"edge": "exemplifies", "direction": "out", "min": 1},
                "message": (
                    "An example must exemplify at least one concept, so it is "
                    "reachable by attachment rather than by similarity alone."
                ),
                "severity": "error",
            }
        ],
    },
]


# --------------------------------------------------------------------------- #
#  Edge types — seven families
# --------------------------------------------------------------------------- #
#: The eighth family, and the only one with no built-in members.
#:
#: The seven above describe how the knowledge layer relates to itself. None of
#: them describes how a *business* relates to itself, which is why a model asked
#: to say "this employment belongs to that department" had to reach for
#: `maps_via` — a legal verb that means something else. Domain verbs cannot be
#: shipped, because the right ones depend entirely on the estate: `reports_to`
#: for a workforce, `supplied_by` for a supply chain, `settles` for a ledger.
#: So they are PROPOSED by the ontology engine from real structure and
#: registered only when a steward accepts them.
DOMAIN_FAMILY = "domain"


def _edge(
    key: str,
    family: str,
    label: str,
    *,
    src: list[str] | None = None,
    tgt: list[str] | None = None,
    cardinality: str = "many_to_many",
    inferable: bool = False,
    propose_only: bool = False,
    inverse: str | None = None,
    description: str = "",
) -> dict[str, Any]:
    return {
        "key": key, "family": family, "label": label, "description": description,
        "allowed_source_types": src, "allowed_target_types": tgt,
        "cardinality": cardinality, "inferable": inferable,
        "propose_only": propose_only, "inverse_label": inverse, "builtin": True,
    }


BUILTIN_EDGE_TYPES: list[dict[str, Any]] = [
    # --- grounding: lineage and citation precision -------------------------
    _edge("grounded_in", "grounding", "grounded in", inverse="grounds",
          tgt=["Source Table", "Document"],
          description="Where this meaning comes from. The citation path's first hop."),
    _edge("derived_from", "grounding", "derived from", inverse="derives",
          description="Computed or extracted from another concept."),
    _edge("measures", "grounding", "measures", inverse="measured by",
          src=["Metric"], tgt=["Entity"],
          description="A Metric quantifies an Entity."),
    # A metric's dimensions are the entities it can be cut BY -- department,
    # region, grade. Kept as an edge rather than a frontmatter list because
    # "which metrics can I slice by this entity?" is the question a consumer
    # asks, and a JSON array cannot be walked backwards.
    _edge("sliced_by", "grounding", "sliced by", inverse="slices",
          src=["Metric"], tgt=["Entity"],
          description="A dimension this Metric may be grouped by."),

    # --- structure: governed SQL planning and rollups -----------------------
    #
    # ONE DOCUMENT CITING ANOTHER. Nothing carried this: a document could only
    # be the TARGET of a citation (`grounded_in`, from the rule read out of it),
    # never the source of one, so a corpus of six policies that plainly refer to
    # each other produced six unconnected islands and no multi-hop question
    # could be asked across them.
    #
    # Named `cites`, not `references`: `predicates._VACUOUS` blocks "references"
    # as a proposed verb precisely because it asserts nothing between two
    # entities. Between two DOCUMENTS it is a specific act — this text points
    # the reader at that one — and `cites` says so without colliding with a
    # rule that exists for a different reason.
    _edge("cites", "structure", "cites", inverse="cited by",
          src=["Document"], tgt=["Document"],
          description="This document points the reader at that one — a "
                      "reference stated in its own text, not an inference."),
    _edge("joins_via", "structure", "joins via", inverse="joined from",
          src=["Source Table"], tgt=["Source Table"],
          description="A source-local join the system itself declares — safe "
                      "because it is not an inference."),
    # A relationship an agreed ontology states between two entity TYPES.
    #
    # It exists because nothing else could carry one. `joins_via` is declared
    # Source Table -> Source Table, so it can never join two entity types; and
    # `part_of` asserts containment, which is not a weaker claim than a
    # relationship but a different and wrong one -- `Customer part_of Order`
    # is false, not merely vague. Without this, a context graph published its
    # concepts and silently dropped every relationship between them.
    #
    # Deliberately unconstrained and deliberately vague: the specific verb --
    # places, employs, operates in -- travels as a property, because
    # registering every verb an ontology invents would widen the lake's type
    # system on every build, which `accept_synthesis` caps at forty per
    # request precisely because it is a modelling decision.
    _edge("relates_to", "structure", "relates to", inverse="related from",
          description="A domain relationship between two entity types, as an "
                      "agreed ontology states it. The specific verb is carried "
                      "as a property on the edge."),
    _edge("part_of", "structure", "part of", inverse="has part",
          description="Hierarchy. Rollup consistency validates against it."),
    _edge("instance_of", "structure", "instance of", inverse="has instance",
          description="This individual is one of that class. The line between "
                      "the ontology (what kinds of things exist) and the "
                      "knowledge graph (which ones actually do)."),

    # --- governance: compliance mapping and blast radius --------------------
    _edge("governs", "governance", "governs", inverse="governed by",
          # `Process` because a published PROCEDURE governs the data it
          # produces — "a payslip is not released without payslip_lines" is a
          # constraint on `payslips` in every sense this edge means. Without it
          # the context sync refused every procedure edge. See 0052.
          src=["Business Rule", "Policy", "Guardrail", "Process"],
          tgt=["Metric", "Entity", "Process", "Glossary Term",
               "Business Rule"],
          description="Direction is Rule -> Metric. The reverse is a different "
                      "assertion and is refused. Reaching a concept by this "
                      "edge puts the rule in the ALWAYS_INCLUDE block."),
    _edge("constrains", "governance", "constrains", inverse="constrained by",
          src=["Business Rule", "Anti-Pattern", "Policy", "Guardrail", "Process"],
          description="Also mandatory-inbound for constraint completeness."),
    _edge("mitigates", "governance", "mitigates", inverse="mitigated by"),
    _edge("owned_by", "governance", "owned by", inverse="owns",
          cardinality="many_to_one"),

    # --- time: version selection -------------------------------------------
    _edge("supersedes", "time", "supersedes", cardinality="one_to_one",
          description="The structural signal similarity search cannot see. A "
                      "supersedes edge appearing in a diff is the most "
                      "consequential change a proposal can carry."),

    # --- quality: contradiction, dedup, reconciliation ----------------------
    _edge("contradicts", "quality", "contradicts", inferable=True,
          description="Proposed when two active rules constrain the same entity "
                      "incompatibly — the rule that catches Basic-versus-Gross "
                      "before an employee disputes their settlement."),
    _edge("duplicates", "quality", "duplicates", inferable=True),
    _edge("exemplifies", "quality", "exemplifies",
          src=["Few-Shot Example"],
          description="How an example reaches the context: by ATTACHMENT, not "
                      "by similarity."),
    _edge("same_as", "quality", "same as",
          description="Identity, after a human confirms. Never auto-merged."),
    _edge("synonym_of", "quality", "synonym of",
          description="Glossary expansion walks this ONE hop. Expanding "
                      "transitively drifts the query."),
    _edge("maps_via", "quality", "maps via",
          description="Code and format reconciliation, including the "
                      "no-counterpart case."),

    # --- expertise: Skills attached to entities, metrics, personas ----------
    _edge("invokes", "expertise", "invokes",
          src=["Skill"],
          description="The deterministic artifact a Skill runs."),
    _edge("diagnoses", "expertise", "diagnoses",
          src=["Skill"], tgt=["Metric", "Entity"],
          description="Mandatory-outbound: diagnostic expertise is exactly the "
                      "low-similarity, high-impact content flat RAG discards."),
    _edge("applies_to", "expertise", "applies to", src=["Skill"]),
    _edge("serves", "expertise", "serves", src=["Skill"]),

    # --- consumption: reverse impact, out to the world ----------------------
    # Automatic and PROPOSE-ONLY. Mined from the query-history miner, the
    # Consumer Registry and Gateway citation logs -- behaviour-derived binding,
    # landing for steward confirmation, never hand-drawn.
    _edge("surfaced_by", "consumption", "surfaced by", propose_only=True,
          description="A BI dashboard, report or app reads this."),
    _edge("consumed_by", "consumption", "consumed by", propose_only=True,
          description="A registered agent or consumer reads this."),
    _edge("feeds", "consumption", "feeds", propose_only=True,
          description="A downstream Context Product depends on this."),
]


#: Certification expiry defaults: shorter for rules, longer for glossary terms.
#: A rule is the thing most likely to be quietly overtaken by a policy change.
CERTIFICATION_MONTHS = {
    "Business Rule": 6,
    "Attested Computation": 6,
    "Glossary Term": 24,
    "_default": 12,
}


def edge_family(edge_key: str) -> str | None:
    for e in BUILTIN_EDGE_TYPES:
        if e["key"] == edge_key:
            return e["family"]
    return None


def valid_targets_for(source_type: str, edge_key: str) -> list[str] | None:
    """What this edge may point at from this source type.

    Used to build the error message when an edge is refused: *"invalid edge
    type"* tells an author nothing about what they may write instead, which is
    the difference between a validation layer people learn and one they route
    around.
    """
    for e in BUILTIN_EDGE_TYPES:
        if e["key"] != edge_key:
            continue
        if e["allowed_source_types"] and source_type not in e["allowed_source_types"]:
            return []
        return e["allowed_target_types"]
    return None


# ---------------------------------------------------------------------------
#  Per-org seeding — the step nothing in the application ever performed
# ---------------------------------------------------------------------------
def ensure_registry(scoped) -> dict[str, int]:
    """Give THIS session's org its built-in node and edge types.

    **The defect this closes.** The registries were seeded only by
    `scripts/seed_lake.py`, which hardcodes the demo org id. Nothing in `app/`
    ever inserted a type, so every org created through the product had EMPTY
    registries — and the first compile that wrote anything failed.

    It failed twice over, and the second failure is the instructive one:

    * `_node_type_id` and the edge-type lookup in `repository.py` filter on
      `key` alone and rely on RLS for the tenant boundary. Under the
      application role that is correct. Under a SUPERUSER — which is how every
      local service connects here — RLS is bypassed, so the lookup found
      ANOTHER org's `joins_via` and returned its id.
    * `helix_edges` carries a COMPOSITE foreign key on `(org_id,
      edge_type_id)`, so the cross-tenant id was rejected at the door:
      `Key (org_id, edge_type_id)=(884b0a42…, bcb9ef04…) is not present in
      helix_edge_type_registry`.

    The composite key did its job. Without it the compile would have written
    edges typed by a stranger's registry.

    Idempotent, so it is safe to call on every lake creation and safe to re-run
    over an org that already has some types — a registry half-populated by an
    older release gets the rest rather than a duplicate-key error.
    """
    import json  # noqa: PLC0415
    import uuid as _uuid  # noqa: PLC0415

    from sqlalchemy import text as _sql  # noqa: PLC0415

    added = {"node_types": 0, "edge_types": 0}

    for spec in BUILTIN_NODE_TYPES:
        # `org_id = helix_current_org()`, not `key` alone. The lookup this
        # mirrors is exactly the one that crossed the tenant boundary, and a
        # seeder that repeated the mistake would decide the org already had a
        # type because a DIFFERENT org did — leaving it empty forever.
        if scoped.session.execute(
            _sql("SELECT 1 FROM helix_node_type_registry "
                 " WHERE org_id = helix_current_org() AND key = :k"),
            {"k": spec["key"]},
        ).first():
            continue
        scoped.session.execute(
            _sql(
                """
                INSERT INTO helix_node_type_registry
                  (id, org_id, key, label, description, builtin,
                   required_frontmatter, template, version, data_class)
                VALUES (:id, helix_current_org(), :k, :l, :d, true,
                        CAST(:rf AS jsonb), CAST(:tpl AS jsonb), 1,
                        'operational_metadata')
                """
            ),
            {
                "id": _uuid.uuid4(), "k": spec["key"], "l": spec["label"],
                "d": spec["description"],
                "rf": json.dumps(spec.get("required_frontmatter") or []),
                "tpl": json.dumps(spec.get("template") or {}),
            },
        )
        added["node_types"] += 1

    for spec in BUILTIN_EDGE_TYPES:
        if scoped.session.execute(
            _sql("SELECT 1 FROM helix_edge_type_registry "
                 " WHERE org_id = helix_current_org() AND key = :k"),
            {"k": spec["key"]},
        ).first():
            continue
        scoped.session.execute(
            _sql(
                """
                INSERT INTO helix_edge_type_registry
                  (id, org_id, key, family, label, description, builtin,
                   allowed_source_types, allowed_target_types, cardinality,
                   inferable, propose_only, inverse_label, data_class,
                   approval_state)
                VALUES (:id, helix_current_org(), :k, :f, :l, :d, true,
                        CAST(:src AS jsonb), CAST(:tgt AS jsonb), :card,
                        :inf, :po, :inv, 'operational_metadata',
                        -- A BUILTIN IS SANCTIONED BY SHIPPING. The column
                        -- defaults to 'proposed' so a verb the ENGINE mints
                        -- waits for a person; a builtin is not minted, it is
                        -- part of the platform, and `ck_..._builtin_is_approved`
                        -- refuses the combination. Stated explicitly rather
                        -- than left to the default, because the default is
                        -- deliberately the other answer -- and until this line
                        -- existed, seeding a NEW builtin into an org that had
                        -- already run migration 0064 failed outright, which
                        -- would have broken every new lake.
                        'approved')
                """
            ),
            {
                "id": _uuid.uuid4(), "k": spec["key"], "f": spec["family"],
                "l": spec["label"], "d": spec["description"],
                "src": json.dumps(spec["allowed_source_types"])
                       if spec["allowed_source_types"] else None,
                "tgt": json.dumps(spec["allowed_target_types"])
                       if spec["allowed_target_types"] else None,
                "card": spec["cardinality"], "inf": spec["inferable"],
                "po": spec["propose_only"], "inv": spec.get("inverse_label"),
            },
        )
        added["edge_types"] += 1

    return added

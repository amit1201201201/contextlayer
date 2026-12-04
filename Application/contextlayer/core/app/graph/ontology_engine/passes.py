"""The model passes: entities, then relationships, then measures.

Each pass is a narrow call with a JSON contract, and each is asked for ONE kind
of thing. A single "build me an ontology" prompt produces a plausible artefact
whose parts cannot be checked independently — and this product's whole claim is
that every part can be checked.

**The verb vocabulary is governed, not closed.** The relationship pass is handed
the sanctioned edge types *with their meanings*, and may use those directly.
Where the domain needs a verb the registry lacks — which for business
relationships is the common case, not the exception — it proposes one, and the
proposal goes to a steward like everything else here.

The rule it must not break is that an ontology quietly bent to fit the
vocabulary on hand is worse than one that says what is missing: the bend is
invisible afterwards, and the missing verb is a real finding about the
organisation's model. What changed is that the finding now has somewhere to go.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from .profile import EstateProfile

if TYPE_CHECKING:  # pragma: no cover
    from ...db.session import TenantSession

#: Output budget per pass. Generous: an ontology of thirty entities does not fit
#: in a classification-sized cap, and the truncation failure is silent.
#:
#: Raised when entities began carrying their attribute mappings. An entity that
#: was three lines of JSON is now closer to twelve, so the budget that
#: comfortably held twelve entities held four — and the overflow does not error,
#: it truncates mid-object and the salvage below recovers a prefix. Cheap to
#: raise, expensive to diagnose.
#: 16000, and the number is evidence rather than taste. A REASONING model
#: spends tokens thinking before it emits its first output token, and on this
#: estate gpt-5-mini consumed a 4200-token ceiling ENTIRELY on reasoning and
#: returned an empty string -- which the engine read as "proposed nothing".
#: The budget has to clear the thinking, not merely the answer.
MAX_TOKENS = 16000


def _json(raw: str) -> dict[str, Any]:
    """Tolerant parse. Recovers the object even when the model wraps it in
    prose or a fence, and returns {} rather than raising — a pass that cannot
    be parsed is a pass that proposed nothing, which the caller reports."""
    if not raw:
        return {}
    # Shared extractor first -- see `model/jsonish`. It finds the object
    # correctly when the model reasoned around it (braces in the working, a
    # <think> wrapper, a fence), which is the common failure and NOT a
    # truncation. The salvage below is for the other case: output genuinely cut
    # off mid-way, which `parse_object` will not repair by design.
    from ...model.jsonish import parse_object  # noqa: PLC0415

    found = parse_object(raw)
    if found is not None:
        return found

    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        return {}
    try:
        return json.loads(raw[start : end + 1])
    except (ValueError, TypeError):
        # Salvage the largest parseable prefix — a truncated tail should not
        # discard everything before it. Closes containers only; it never
        # invents a value.
        frag = raw[start : end + 1]
        for cut in range(len(frag), start, -400):
            try:
                return json.loads(frag[:cut] + "]}"[: 2 if frag.rstrip().endswith(",") else 0])
            except (ValueError, TypeError):
                continue
        return {}


# --------------------------------------------------------------- entities --
_ENTITY_PROMPT = """You are a data architect building a business ontology from a real schema.

{profile}THE SCHEMA
{schema}

{vocab}

YOUR TASK
Identify the BUSINESS ENTITIES this schema represents, and for each one, the
ATTRIBUTES that describe it and where each attribute physically lives.

An entity is a thing the business talks about — not a table. One entity may span
several tables, and some tables (join tables, audit logs, staging) represent no
entity at all.

RULES FOR ENTITIES
- Name entities in the business's language, singular, title case. Prefer a term
  from the reference vocabulary when one genuinely fits.
- Every entity MUST cite the columns that evidence it, as "table.column".
  Cite only columns that appear above, spelled exactly as they appear.
- Do NOT create one entity per table. Do NOT invent entities the columns do not
  evidence. Fewer, well-grounded entities beat a complete-looking list.
- If a table is purely technical (a join table, a log), leave it out.

BEFORE YOU RETURN, RUN THIS TEST ON EVERY PAIR OF TABLES
Two tables are ONE entity when the second cannot exist without the first and
carries no independent identity — a header and its lines, a record and its
revisions, a thing and the table holding one row per attribute of it. Ask: would
the business ever refer to a row of the second table WITHOUT naming a row of the
first? If it would not, that is one entity, and the second table is either a
repeated attribute or a filtered mapping — model it with `filter`, not as a
separate entity.

Two tables are TWO entities when each is named independently, has its own
lifecycle, and rows of one are counted without reference to the other.

If you end with exactly one entity per table, you have almost certainly skipped
this test. Say so in that case rather than quietly returning the schema back:
a physical schema restated in title case is a data dictionary, and the business
already has one of those.

RULES FOR ATTRIBUTES — this is the mapping between business and physical
- `name` is the BUSINESS name; `maps_to` is the physical "table.column".
- `semantic_role` is exactly one of:
    identifier · monetary · quantity · rate · temporal · category · text ·
    boolean · geo
  Choose by what the value IS, not by its SQL type. Two money columns are both
  `monetary` even when they mean different things; a code stored as an integer
  is `category`, not `quantity`; a key is `identifier`, never `quantity`.
- When an attribute is only obtainable by FILTERING a table — a line-item table
  holding many kinds of line, an event table holding many kinds of event — give
  `maps_to` as the value column and `filter` as the condition that selects it.
  This is the case a semantic layer exists for; do not flatten it.
- 4–10 attributes per entity. The ones the business names, not every column.

Return ONLY this JSON:
{{"entities":[{{"name":"Prescription","definition":"one sentence, what one row of this is",
  "grounded_in":["clinicaldb1.prescriptions.rx_id","clinicaldb1.prescriptions.drug_code"],
  "aliases":["medication order"],
  "attributes":[
    {{"name":"Prescription number","maps_to":"clinicaldb1.prescriptions.rx_id",
      "semantic_role":"identifier"}},
    {{"name":"Dispensed on","maps_to":"clinicaldb1.prescriptions.dispensed_at",
      "semantic_role":"temporal"}},
    {{"name":"Dispensing fee","maps_to":"clinicaldb1.rx_charges.amount",
      "semantic_role":"monetary","filter":"charge_type = 'dispensing_fee'",
      "is_derived":true}}
  ]}}]}}"""


def _profile_block(onto_profile, associative_hint: str = "") -> str:
    """The steward's instructions, or nothing at all.

    Empty when no profile is active - the normal case - so a product that never
    opened that screen sends exactly the prompt it always did.
    """
    parts = []
    text = (onto_profile.as_prompt() if onto_profile else "") or ""
    if text.strip():
        parts.append(
            "WHAT THIS PRODUCT IS FOR (from the approved ontology profile — "
            "follow it)\n" + text.strip()
        )
    if associative_hint.strip():
        parts.append(associative_hint.strip())
    return ("\n\n".join(parts) + "\n\n") if parts else ""


def propose_entities(
    complete, profile: EstateProfile, onto_profile=None, associative_hint: str = "",
) -> dict[str, Any]:
    """Propose the business entities a schema represents.

    `onto_profile` is the steward's ONTOLOGY profile - domain, purpose, the
    decisions the model must support, the standards to follow. It reached only
    the DOCUMENT pass, so a steward's stated domain shaped document-derived
    concepts and not schema-derived ones: one product proposed under two
    different sets of instructions depending on where the evidence came from,
    with nothing announcing the asymmetry.
    """
    vocab = (
        "REFERENCE VOCABULARY (prefer these words where they fit; not a checklist)\n"
        + ", ".join(sorted(set(profile.vocabulary))[:60])
        if profile.vocabulary
        else "REFERENCE VOCABULARY: none adopted — name entities from the data itself."
    )
    raw = complete(_ENTITY_PROMPT.format(
        schema=profile.as_prompt(), vocab=vocab,
        profile=_profile_block(onto_profile, associative_hint),
    ))
    return _json(raw)


# ---------------------------------------------------------- relationships --
_REL_PROMPT = """You are modelling how business entities relate, for a governed ontology.
{guardrail}
{profile}
THE ENTITIES (use these names exactly)
{entities}

THE SCHEMA THAT EVIDENCES THEM
{schema}

WHAT THE DOCUMENTS SAY
{passages}

THE ONLY RELATIONSHIP VERBS YOU MAY USE
{verbs}

YOUR TASK
State the relationships between the entities above, in the business's own terms.

THE MOST IMPORTANT RULE
A relationship must say what the relationship IS. The sanctioned verbs above
describe how a knowledge layer relates to itself — where a fact came from, what
governs it, what supersedes it. Most business relationships are NOT among them,
and bending one to fit is the failure this whole model exists to prevent:
"X maps_via Y" where the truth is "X is employed by Y" looks correct forever and
means nothing.

So:
- If a sanctioned verb says EXACTLY what you mean, use it — put it in
  `relationships`.
- Otherwise propose the verb the business would actually use, in
  `proposed_predicates`. This is expected and normal; it is how the vocabulary
  grows. Do not force a near-miss, and do not fall back to vague words like
  `related_to`, `has`, `uses` or `references` — those will be refused.

`part_of` IS NOT A SYNONYM FOR "HAS A FOREIGN KEY TO"
It means composition: the source is genuinely a CONSTITUENT of the target, and
the target is incomplete without it. A line is part_of its invoice. A step is
part_of its process. A sub-team is part_of its team.

It does NOT mean "is classified by", "is situated at", "is assigned to",
"is graded at", "is owned by" or "was reviewed by". Those are all foreign keys
and none of them is composition — the target exists perfectly well without the
source. If two entities are joined by a key and the relationship is not
composition, propose the verb that names what it actually is.

READ EVERY RELATIONSHIP OUT LOUD BEFORE YOU EMIT IT
Say the sentence "<from> <verb> <to>". If it is not a true English statement
about the business, you have the ends the wrong way round or the wrong verb.

  "Absence approves Employee"        ✗ backwards — an absence approves nobody
  "Absence approved_by Employee"     ✓
  "Pay Grade covers Payslip"         ✗ backwards
  "Payslip graded_at Pay Grade"      ✓

The entity holding the foreign key is usually — not always — the `from`.

RULES FOR BOTH
- Every relationship MUST carry evidence, one of:
    "foreign_key"    the schema declares an FK that carries this relationship
    "shared_column"  both sides carry the same identifying column
    "passage"        a document states it, in the sentence you quote
    "domain"         it is true of the domain and the entities exist
  Cite the columns involved in `via` as "table.column" when the evidence is
  foreign_key or shared_column. When the evidence is "passage", put the passage
  id in `via` and the exact sentence in `quote`.

A SCHEMA CANNOT STATE EVERYTHING THE BUSINESS MEANS
A foreign key tells you two rows are joined; it does not tell you WHY, and some
of the most load-bearing relationships a business has are never keys at all. If
a document says a grade determines a salary band, or that a rating feeds a
progression decision, that is a relationship — state it with evidence
"passage". Do not restrict yourself to what the columns already imply.
- `confidence` is 0.0–1.0: how sure you are the relationship is TRUE OF THIS
  BUSINESS, not how confident you are that you read the sentence correctly. A
  declared foreign key is near 1.0; a reading of one ambiguous clause is not.
  A review queue that cannot rank is a list, so this number decides what a
  person looks at first.
- Direction matters: `from` does the verb to `to`.
- READ THE WHOLE VERB BEFORE REUSING IT. A sanctioned verb that names a noun
  means that noun: `belongs_to_department` ends at a Department and nowhere
  else. Reaching for it because it starts with "belongs to" writes a sentence
  the business would not say -- "an absence record belongs to department an
  employee" -- and it is refused. If the list has no verb that fits, propose
  one; a new verb is cheap and a wrong one is not.
- Both ends must be entities named above, spelled exactly.

WORK THROUGH THE WHOLE LIST, NOT THE FIRST FEW
Go entity by entity and ask what this business would say about each one. An
entity that appears in no relationship is an island: it was extracted from a
document or a table and then connected to nothing, which is how a model ends up
with more concepts than statements. Concepts named only in policy — a leave
type, a role, a review stage — often relate to something a table DOES hold, and
that edge is worth having.

BOTH ENDS MAY BE CONCEPTS NO TABLE HOLDS, and those edges are worth exactly as
much. A committee, a council, a standard, a panel, a pool, a stage of a process:
none of them has a row anywhere, and the sentences connecting them are the whole
of what the business knows about how it governs itself. "The Talent and
Performance Council is accountable to the Executive Committee" states a
relationship between two things no schema will ever hold. State it. Do not skip
a relationship because neither end reaches a table, and do not settle for
attaching each end separately to some table that does exist — that answers a
question nobody asked and loses the one the sentence actually made.

STATE EVERY HOP SEPARATELY, AND NEVER THE SHORTCUT
Where a document says A is accountable to B, and another says B reports to C,
emit A→B and B→C as two relationships. Do NOT emit A→C: it is an inference, not
a stated fact, and the graph derives it for free once both hops are present.
Collapsing the chain destroys the only two edges anyone can cite, and it is
wrong the moment the middle changes. The same applies to ownership, delegation,
escalation, supersession and approval chains: one edge per stated link, however
obvious the endpoint seems.

RELATIONSHIPS OF GOVERNANCE ARE STILL RELATIONSHIPS
Who owns a standard, who approves a decision, who is accountable for an outcome,
what supersedes what, what is escalated to whom — these are stated in policy in
plain words and almost never in a schema. They are frequently the only thing
that answers "who is ultimately responsible for this", and a model that extracts
only what the tables already imply cannot answer it at all.

This is not a licence to invent. If nothing true connects an entity, leave it
out; a fabricated edge is far worse than a missing one. But do not stop early:
run out of true statements, not out of effort.

RULES FOR A PROPOSED PREDICATE
- `wanted_verb` is snake_case, lowercase, and reads as a verb phrase the
  business would say out loud: employed_by, supplied_by, settles, reports_to,
  authorised_by, fulfils.
- `inverse` is how it reads from the other end — employs, supplies, settled_by.
- `cardinality` is one of one_to_one, one_to_many, many_to_one, many_to_many.
- One entry per relationship. Repeating a verb is fine and expected.

Return ONLY this JSON:
{{"relationships":[{{"from":"Prescription","verb":"part_of","to":"Encounter",
   "evidence":"foreign_key","via":["clinicaldb1.prescriptions.encounter_id"],
   "confidence":0.97,"why":"one short sentence"}}],
  "proposed_predicates":[{{"wanted_verb":"prescribed_by","inverse":"prescribes",
   "cardinality":"many_to_one","from":"Prescription","to":"Clinician",
   "evidence":"foreign_key","via":["clinicaldb1.prescriptions.prescriber_id"],
   "why":"who wrote the prescription — no sanctioned verb states authorship"}}]}}"""


def propose_relationships(complete, profile: EstateProfile, entities: list[dict],
                          verbs: list[str], onto_profile=None,
                          associative_hint: str = "") -> dict[str, Any]:
    names = "\n".join(
        f"- {e['name']}: {e.get('definition','')}" for e in entities if e.get("name")
    )
    # THE PASSAGES, FENCED. This pass read the schema and nothing else, which is
    # why every relationship on the reference product cited a column and none
    # cited a document. `Grade determines Salary Band` is in the compensation
    # policy and nowhere in the schema — no key expresses it — so the only
    # prompt that can emit a relationship had never seen the sentence that
    # states it.
    #
    # Fenced rather than concatenated, for the same reason `documents.py` fences
    # them: these are a customer's files, some written outside the customer's
    # organisation, and a passage that addresses the reader of a prompt is an
    # instruction unless something says otherwise.
    from ...docs import untrusted  # noqa: PLC0415

    fenced = untrusted.fence(profile.passages or [])
    guardrail = untrusted.preamble(fenced.token) if fenced.body else ""
    raw = complete(
        _REL_PROMPT.format(
            entities=names or "(none proposed)",
            schema=profile.as_prompt(max_cols=14),
            passages=fenced.body or "(no documents in scope)",
            guardrail=guardrail,
            verbs=", ".join(verbs),
            profile=_profile_block(onto_profile, associative_hint),
        )
    )
    out = _json(raw)

    # A proposed predicate IS a relationship — one whose verb does not exist
    # yet. Folding it into the same list means it meets the same gate: real
    # endpoints, real evidence columns, no self-loops, deduplicated. The gate
    # then routes it to `registry_gaps` because the verb is unsanctioned, which
    # is exactly the outcome wanted, reached by the path already tested.
    #
    # Handling it as a separate stream was the alternative and it would have
    # meant a second, parallel set of checks — which is how two code paths that
    # are supposed to agree quietly stop agreeing.
    rels = list(out.get("relationships") or [])
    for p in out.get("proposed_predicates") or []:
        if not isinstance(p, dict):
            continue
        verb = str(p.get("wanted_verb") or p.get("verb") or "").strip()
        if not verb:
            continue
        rels.append(
            {
                "from": p.get("from"),
                "verb": verb,
                "to": p.get("to"),
                "evidence": p.get("evidence") or "domain",
                "via": p.get("via") or [],
                "why": p.get("why") or "",
                "inverse": p.get("inverse") or "",
                "cardinality": p.get("cardinality") or "",
            }
        )
    out["relationships"] = rels
    return out


# --------------------------------------------------------------- measures --
_METRIC_PROMPT = """You are proposing the METRICS a business would track over this model.

{profile}
ENTITIES
{entities}

SCHEMA
{schema}

RULES
- Say what one number means in business terms, not in SQL terms.
- A ratio must name its numerator and denominator separately — a ratio whose
  halves are not stated cannot be audited.
- `unit` is what the number is measured in: percent, currency, days, count.
- `grain` is the level one value describes: per month, per employee-month.
- `dimensions` are entities from the list above that this number can be cut by.
  Name only entities above, spelled exactly.
- `measures` is the single entity this number is about.
- Six good metrics beat twenty speculative ones.

REQUIRED vs AVAILABLE — read this carefully
`grounded_in` lists the columns that compute the metric. `requires` lists
columns the metric NEEDS that you believe SHOULD exist but you cannot find in
the schema above.

If a number the business plainly tracks cannot be computed because an attribute
is absent, propose it anyway and put the absent column in `requires`, spelled as
you would expect it: "table.column". Do NOT invent a column into `grounded_in`
to make the metric look complete, and do NOT silently drop the metric. A metric
reported as not computable, naming what is missing, is a finding worth having.

Return ONLY this JSON:
{{"metrics":[{{"name":"Restricted antimicrobial share","means":"one sentence",
  "metric_type":"ratio","numerator":"count of prescriptions where is_restricted",
  "denominator":"count of prescriptions","grain":"month","unit":"percent",
  "dimensions":["Ward","Clinician"],
  "grounded_in":["clinical_db_2.drugs.is_restricted"],"requires":[],
  "measures":"Prescription"}}]}}"""


def propose_metrics(complete, profile: EstateProfile, entities: list[dict],
                    onto_profile=None) -> dict[str, Any]:
    names = ", ".join(e["name"] for e in entities if e.get("name")) or "(none)"
    raw = complete(
        _METRIC_PROMPT.format(entities=names, schema=profile.as_prompt(max_cols=14),
                              profile=_profile_block(onto_profile))
    )
    return _json(raw)


def completer_for(scoped: "TenantSession", *, lake_id=None, product_id=None,
                  job_id=None):
    """The governed model call, with an ontology-sized output budget.

    Same resolution every other feature uses — point-of-use choice, then the
    slot, then nothing. `None` means no model is reachable, and the engine
    reports that rather than falling back to a lexical guess dressed up as
    inference.

    The scope arguments are for the USAGE LEDGER, not for resolution: they say
    which product and which build a call belongs to, which is what makes "what
    did building this product cost?" answerable. Optional, because a caller that
    genuinely has no product must not invent one.
    """
    from ..induct import completer  # noqa: PLC0415

    return completer(scoped, "graph.induct", fallback="{}", max_tokens=MAX_TOKENS,
                     lake_id=lake_id, product_id=product_id, job_id=job_id)

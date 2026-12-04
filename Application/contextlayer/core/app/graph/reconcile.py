"""The Reconciliation Agent — matchers, evidence, and five conflict types.

**The LLM generates hypotheses; SQL measures them.** Every proposal carries a
counted percentage a reviewer can re-verify by re-running the stated query —
*"``EMP_CODE = 'IN' + zero-padded Employee_ID`` holds on 97% of rows"* — never a
model's estimate of one. That difference is what makes a review possible at all:
a reviewer can check a number and cannot check a vibe.

**Two passes, deliberately.** The *cheap* pass (name similarity, schema shape,
sampled value overlap) runs at **plan time**, so identity questions appear
inside the Composition Plan before anything executes. The *deep* pass (full
value overlap by SQL, embeddings, mined join paths) runs **post-extraction**,
because some conflicts are invisible until the data is actually read.

**The agent has no write path to canonical or cross-source edges** — enforced by
grant, not convention. It writes proposals here and nothing else.

Five conflict types, each with a different correct resolution, and the one
people forget is that **semantic collision exists to *prevent* a merge**.
"""
from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any, Iterable, Sequence

from sqlalchemy import text as sqltext

from .. import ledger
from ..db.session import TenantSession
from .compile_stages import CompileScope

#: Below this, a name match is noise. Above it, still only a *hypothesis* --
#: the measurement decides, not the similarity.
log = logging.getLogger("helix.graph.reconcile")

#: Below this, a name match is noise.
NAME_SIMILARITY_FLOOR = 0.72

#: A proposal below this is parked rather than shown. Not because it is wrong,
#: but because a queue full of 30%-confidence guesses trains stewards to skim.
CONFIDENCE_FLOOR = 0.35

#: The decisions a human may record, matching the database CHECK exactly.
#: Named here so the refusal can list them; a caller passing `accept` instead of
#: `accept_synonym` should be told what is valid, not handed a constraint name.
DECISIONS = frozenset({
    "map",                    # these two are one thing - creates a canonical entity
    "keep_distinct",          # they are NOT the same, and the merge is now blocked
    "set_system_of_record",   # both are real; this one is authoritative
    "accept_synonym",         # two names for one meaning
    "add_mapping_rule",       # related through a transformation, not identical
    "reject",                 # the hypothesis is wrong
    "park",                   # not decidable yet - blocks nothing, guesses nothing
})


@dataclass
class Candidate:
    """A hypothesis before it has been measured."""

    left_id: uuid.UUID
    right_id: uuid.UUID
    left_ref: str
    right_ref: str
    conflict_type: str
    signals: dict[str, Any] = field(default_factory=dict)
    hypothesis: str = ""


def _norm(name: str) -> str:
    """Strip separators and common source noise before comparing names."""
    s = re.sub(r"[^a-z0-9]+", "", str(name).lower())
    for prefix in ("tbl", "dim", "fact", "vw", "v"):
        if s.startswith(prefix) and len(s) > len(prefix) + 2:
            s = s[len(prefix):]
            break
    return s


def _name_similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, _norm(a), _norm(b)).ratio()


def _shape_similarity(a_cols: list[dict], b_cols: list[dict]) -> float:
    """How alike two schemas are, by column names and types.

    Deliberately crude. It exists to *rank hypotheses for measurement*, not to
    decide anything — the decision comes from counted value overlap.
    """
    if not a_cols or not b_cols:
        return 0.0
    a_names = {_norm(c.get("name", "")) for c in a_cols}
    b_names = {_norm(c.get("name", "")) for c in b_cols}
    if not a_names or not b_names:
        return 0.0
    overlap = len(a_names & b_names) / max(len(a_names), len(b_names))
    a_types = sorted(str(c.get("type", "")).lower() for c in a_cols)
    b_types = sorted(str(c.get("type", "")).lower() for c in b_cols)
    type_ratio = SequenceMatcher(None, a_types, b_types).ratio()
    return round(0.7 * overlap + 0.3 * type_ratio, 4)


# --------------------------------------------------------------------------- #
#  The cheap pass — plan time
# --------------------------------------------------------------------------- #
def cheap_pass(
    scoped: TenantSession, scope: CompileScope, *, actor: ledger.Actor,
    profile_values: bool = False,
) -> list[Candidate]:
    """Schema and sampled values only. **No full table reads.**

    Runs before the user approves anything, so it must be cheap enough to run
    while they wait and honest enough that its findings survive the deep pass.

    `profile_values` reads columns from the customer's sources to find pairs no
    name resembles -- `employees.employee_no = payslips.staff_ref`, 94% across
    two databases, which the name gate below cannot see. It is DEFAULT OFF, and
    that is a measurement rather than a preference.

    Switched on inline it took **518 seconds** on a fifteen-table estate and,
    bounded to forty reads, still took **107** -- against a cloud database each
    read is a network round trip, and this stage emits no progress, so a
    steward watches "Extracting structure and reconciling identity" for two
    minutes with nothing to read. Worse, the budget that made it 107 seconds
    silently dropped the payslips pair: a cap applied mid-sweep does not
    degrade evenly, it truncates whatever sorted last.

    The docstring above was right and I ignored it. Value discovery is real
    work that belongs in a step of its own -- one that streams, that a person
    starts deliberately, and that can take a minute without anything looking
    wedged. `column_match.propose_by_value` is that work, ready to be called
    from there; wiring it into a stage designed to be instant is what made a
    finished pipeline look broken.
    """
    concepts = _namespaced_concepts(scoped, scope)
    candidates: list[Candidate] = []
    seen_pairs: set[tuple[uuid.UUID, uuid.UUID]] = set()
    #: ONE QUESTION PER PAIR OF NAMES, not per pair of rows. See `_name_pair`.
    seen_names: set[frozenset] = set()

    for i, left in enumerate(concepts):
        for right in concepts[i + 1:]:
            # SOURCE-LOCAL PAIRS ARE STILL SKIPPED — two tables in one database
            # are not a naming collision, they are a schema. But that test used
            # to fire on `None == None` too, which silently excluded every pair
            # of authored concepts from each other: `Grade` and `Pay Grade` both
            # carry a NULL namespace, so the one comparison the reviewer asked
            # for was the one this line refused.
            if left.namespace is not None and left.namespace == right.namespace:
                continue

            # A CONCEPT IS NOT A COLLISION WITH ITSELF.
            #
            # `Employee` exists as an Entity AND as a Glossary Term -- the
            # documents define the word and the schema evidences the thing --
            # so identical titles met here at similarity 1.0 and became:
            #
            #     None.Employee  ~  None.Employee        (decide these)
            #
            # There is nothing to decide. Two concepts with the same title in
            # the same layer are one concept recorded twice, which is a
            # de-duplication for the build to do, not a question for a person.
            if _same_title(left, right):
                continue

            # AND A NUMBER IS NOT A THING. See `_COMPARABLE_KINDS`.
            if not _comparable(left, right):
                continue

            name_sim = _name_similarity(left.title or left.path, right.title or right.path)
            shape_sim = _shape_similarity(
                _columns(left.body_md), _columns(right.body_md)
            )

            if name_sim < NAME_SIMILARITY_FLOOR and shape_sim < 0.5:
                continue

            pair = _name_pair(left, right)
            if pair in seen_names:
                continue
            seen_names.add(pair)

            conflict = _classify(left, right, name_sim, shape_sim)
            seen_pairs.add((left.id, right.id))
            candidates.append(
                Candidate(
                    left_id=left.id, right_id=right.id,
                    left_ref=_ref(left),
                    right_ref=_ref(right),
                    conflict_type=conflict,
                    signals={"name_similarity": round(name_sim, 3),
                             "shape_similarity": shape_sim},
                    hypothesis=_hypothesis(conflict, left, right),
                )
            )

    # ---- CANDIDATES FROM VALUES, which names cannot produce ---------------
    #
    # Everything above gates on `name_sim < 0.72 and shape_sim < 0.5` -- two
    # metadata comparisons. `deep_pass` then measures only what survives, so
    # values were read exclusively for pairs whose NAMES had already agreed:
    # the set where value evidence is least needed.
    #
    # What it missed is the case this whole surface exists for. `employees`
    # and `payslips` share `staff_ref = employee_no` at 94% across two
    # databases and were never compared, because the two words look nothing
    # alike. A steward saw one question about a filename resembling a table
    # name and concluded, correctly, that the agent was matching keywords.
    #
    # This reads the columns and proposes what the data says. Names become a
    # tiebreak, which is the order a catalogue actually works in.
    try:
        from .column_match import propose_by_value  # noqa: PLC0415

        hits = (
            propose_by_value(scoped, concepts, skip_pairs=seen_pairs)
            if profile_values else []
        )
        for hit in hits:
            left, right = hit["left"], hit["right"]
            # Same rule as the name pass: one question per pair of NAMES.
            pair = _name_pair(left, right)
            if pair in seen_names:
                continue
            seen_names.add(pair)
            seen_pairs.add((left.id, right.id))
            candidates.append(
                Candidate(
                    left_id=left.id, right_id=right.id,
                    left_ref=_ref(left),
                    right_ref=_ref(right),
                    # An identity question: do these two columns name the same
                    # real-world thing? The measurement is the evidence, and
                    # the person decides.
                    conflict_type="identity",
                    signals={k: v for k, v in hit.items()
                             if k not in ("left", "right")},
                    hypothesis=(
                        f"{left.title}.{hit['left_column']} and "
                        f"{right.title}.{hit['right_column']} share "
                        f"{hit['shared_distinct']} value(s): "
                        f"{round(hit['left_in_right'] * 100)}% of the first "
                        f"appears in the second, "
                        f"{round(hit['right_in_left'] * 100)}% the other way."
                    ),
                )
            )
    except Exception:  # noqa: BLE001
        # Value profiling touches customer sources; if one is unreachable the
        # name-based candidates above still stand. A degraded pass beats none.
        log.warning("value-based candidate discovery failed", exc_info=True)

    # ---- meaning, where names and shapes agree on nothing ----------------
    #
    # `employees` and `people` share no column name and no token, so name and
    # shape both score near zero — and they are the same thing. That is not an
    # edge case, it is the NORMAL case across two systems bought a decade apart,
    # and a reconciler that only matches on spelling finds nothing in exactly
    # the situations it exists for.
    #
    # The concepts are already embedded, so this costs one SQL query and zero
    # model calls: cosine distance between vectors that were written when the
    # concepts were.
    candidates.extend(
        _by_meaning(scoped, scope, concepts, seen_pairs, seen_names)
    )

    _record_run(scoped, scope, pass_kind="cheap", count=len(candidates), actor=actor)
    return candidates


#: Cosine similarity below which two source tables are not worth measuring.
#: Above it they are still only a HYPOTHESIS — the deep pass decides.
MEANING_FLOOR = 0.45


def _widths_present(scoped, *, lake_id=None, concept_ids=None) -> list[tuple[int, str]]:
    """The embedding widths this scope actually holds, with their columns.

    Comparisons must stay inside one width -- `halfvec` is fixed-width and a
    1536 vector is not comparable with a 2048 one -- so every similarity query
    runs once per width rather than once over a column it hopes is populated.

    Asked of the DATA, not of the bound model: a lake may hold both, because a
    product built before the second width was added keeps its 1536 vectors and
    nothing re-embeds them. Returning only the widths with rows means the extra
    pass costs nothing on a deployment that has only ever used one.
    """
    from ..db.types import EMBEDDING_COLUMNS  # noqa: PLC0415

    clauses = ["org_id = :org", "recorded_to IS NULL"]
    params: dict = {"org": scoped.org_id}
    if lake_id is not None:
        clauses.append("lake_id = :lake")
        params["lake"] = lake_id
    if concept_ids is not None:
        clauses.append("concept_id = ANY(:ids)")
        params["ids"] = list(concept_ids)

    rows = scoped.session.execute(
        sqltext(f"SELECT DISTINCT dim FROM helix_concept_embeddings "
                f" WHERE {' AND '.join(clauses)}"),
        params,
    ).all()
    return [(int(d), EMBEDDING_COLUMNS[int(d)])
            for (d,) in rows if int(d or 0) in EMBEDDING_COLUMNS]


def _by_meaning(
    scoped: TenantSession, scope: CompileScope, concepts: list,
    seen_pairs: set,
    seen_names: set | None = None,
) -> list[Candidate]:
    """Cross-namespace pairs that are similar in MEANING rather than in spelling."""
    by_id = {c.id: c for c in concepts}
    if len(by_id) < 2:
        return []

    # ONE WIDTH AT A TIME -- see `_widths_present`. Both sides of `<=>` must
    # come from the same column: `<=>` against a NULL column yields NULL, so a
    # mismatch returns no candidates and looks exactly like "nothing is
    # similar".
    rows: list = []
    for dim, column in _widths_present(scoped, concept_ids=list(by_id)):
        rows += scoped.session.execute(
        sqltext(
            f"""
            SELECT a.concept_id AS left_id, b.concept_id AS right_id,
                   1 - (a.{column} <=> b.{column}) AS similarity
              FROM helix_concept_embeddings a
              JOIN helix_concept_embeddings b
                ON b.org_id = a.org_id AND b.concept_id > a.concept_id
             WHERE a.org_id = :org
               AND a.concept_id = ANY(:ids) AND b.concept_id = ANY(:ids)
               AND a.dim = {dim} AND b.dim = {dim}
               AND a.{column} IS NOT NULL AND b.{column} IS NOT NULL
               AND 1 - (a.{column} <=> b.{column}) >= :floor
             ORDER BY similarity DESC
             LIMIT 40
            """
        ),
        {"org": scoped.org_id, "ids": list(by_id), "floor": MEANING_FLOOR},
    ).all()

    out: list[Candidate] = []
    for r in rows:
        left, right = by_id.get(r.left_id), by_id.get(r.right_id)
        if left is None or right is None:
            continue
        # THE SAME TWO GUARDS AS THE NAME PASS. Vector similarity produces the
        # same nonsense from the other direction: `Employee` the Entity and
        # `Employee` the Glossary Term have near-identical text and so sit at
        # the top of this list, and a Metric that mentions an entity by name
        # embeds close to it. Neither is a question anybody can answer.
        if _same_title(left, right) or not _comparable(left, right):
            continue
        # A vector match can reach the same NAME pair a name match already
        # asked about, from the other side. One question either way.
        if seen_names is not None:
            pair = _name_pair(left, right)
            if pair in seen_names:
                continue
            seen_names.add(pair)
        if left.namespace == right.namespace:
            continue  # source-local pairs are not reconciliation
        if (left.id, right.id) in seen_pairs or (right.id, left.id) in seen_pairs:
            continue  # already raised by name or shape; do not double-report
        out.append(Candidate(
            left_id=left.id, right_id=right.id,
            left_ref=_ref(left),
            right_ref=_ref(right),
            # Always `synonymy` from this route: embedding similarity says these
            # MEAN something alike, and says nothing about whether they are the
            # same rows. Classifying it as `identity` on a vector distance would
            # be exactly the guess the measurement exists to replace.
            conflict_type="synonymy",
            signals={"embedding_similarity": round(float(r.similarity), 3),
                     "matched_by": "meaning"},
            hypothesis=(
                f"{left.title} and {right.title} are described alike even though "
                f"their names and columns are not. Measurement decides."
            ),
        ))
    return out


#: Containment at or above this, one way, is a reference. Below it in BOTH
#: directions the pair shares a key without either side containing the other —
#: still a join, never an identity claim.
CONTAINED = 0.95


def classify_overlap(hit: dict) -> str:
    """What a measured value overlap actually is.

    Three readings, and only one of them is a merge:

      same_population   each side contains the other. Two representations of
                        one list, which is the case `identity` exists for and
                        the only one where collapsing to a canonical concept is
                        right.

      one-directional   every value of one side appears in the other and not
                        the reverse. That is a FOREIGN KEY. The answer is an
                        edge, not a merge.

      partial           a shared key with neither side contained. Still a join
                        — the two tables reference a third thing — and still
                        not an identity claim.

    Filing all three as `identity` is what made a bundle say a payslip is an
    employee.
    """
    lir = float(hit.get("left_in_right") or 0)
    ril = float(hit.get("right_in_left") or 0)
    if min(lir, ril) >= CONTAINED:
        return "identity"
    return "reference"


def overlap_hypothesis(conflict: str, left, right, hit: dict) -> str:
    """The sentence a reviewer decides on. It must say which claim is being made."""
    lc, rc = hit.get("left_column"), hit.get("right_column")
    shared = hit.get("shared_distinct")
    lir = round(float(hit.get("left_in_right") or 0) * 100)
    ril = round(float(hit.get("right_in_left") or 0) * 100)

    if conflict == "identity":
        return (
            f"{left.title}.{lc} and {right.title}.{rc} contain each other "
            f"({lir}% and {ril}% of {shared} shared value(s)) — they look like "
            f"two representations of one list."
        )
    if ril >= CONTAINED * 100:
        return (
            f"Every {right.title}.{rc} value appears in {left.title}.{lc} "
            f"({shared} shared), but only {lir}% the other way — "
            f"{right.title} looks like it REFERENCES {left.title}."
        )
    if lir >= CONTAINED * 100:
        return (
            f"Every {left.title}.{lc} value appears in {right.title}.{rc} "
            f"({shared} shared), but only {ril}% the other way — "
            f"{left.title} looks like it REFERENCES {right.title}."
        )
    return (
        f"{left.title}.{lc} and {right.title}.{rc} share {shared} value(s) "
        f"({lir}% / {ril}%) without either containing the other — they look "
        f"like they join on a key they both reference."
    )


def _classify(left, right, name_sim: float, shape_sim: float) -> str:
    """Which of the five this looks like — a hypothesis, not a ruling.

    **Same name, low shape similarity is a semantic collision**, and the
    reconciler's job there is to *block* a collapse. Defaulting that case to
    identity — which a naive name-matcher does — is how ``TicketStatus`` and
    ``AccountStatus`` become one broken concept.
    """
    if name_sim > 0.92 and shape_sim < 0.35:
        return "semantic_collision"
    if shape_sim > 0.7:
        return "identity"
    if name_sim > 0.9:
        return "overlap"
    return "synonymy"


def _hypothesis(conflict: str, left, right) -> str:
    return {
        "identity": f"{left.title} and {right.title} may be the same real-world thing.",
        "reference": (
            f"{left.title} and {right.title} share a key — one of them probably "
            f"points at the other."
        ),
        "overlap": f"{left.title} and {right.title} may hold the same fact from two systems.",
        "semantic_collision": (
            f"{left.title} and {right.title} share a name but look structurally "
            "different — they are probably different things."
        ),
        "synonymy": f"{left.title} and {right.title} may be two names for one meaning.",
        "format_conflict": f"{left.title} and {right.title} may encode one fact differently.",
    }.get(conflict, "")


# --------------------------------------------------------------------------- #
#  The deep pass — post-extraction, measured by SQL
# --------------------------------------------------------------------------- #
def deep_pass(
    scoped: TenantSession,
    scope: CompileScope,
    candidates: Sequence[Candidate],
    *,
    actor: ledger.Actor,
    measure: Any | None = None,
) -> list[uuid.UUID]:
    """Measure each hypothesis and write proposals.

    ``measure`` is a callable that runs a counting query against the source and
    returns ``{"pct": float, "sql": str, "exceptions": [...]}``. It is injected
    rather than imported so this module never opens a customer connection
    itself — the connector owns that, and the separation is what keeps
    reconciliation runnable against a fixture.

    A candidate that cannot be measured is **still proposed**, marked
    unmeasured. Dropping it would hide a real question behind a technical
    limitation.
    """
    run_id = _record_run(scoped, scope, pass_kind="deep", count=len(candidates), actor=actor)
    written: list[uuid.UUID] = []

    for cand in candidates:
        evidence: dict[str, Any] = dict(cand.signals)
        measured_pct: float | None = None
        measurement_sql: str | None = None
        exceptions: dict[str, Any] | None = None

        if measure is not None:
            try:
                result = measure(cand)
                if result:
                    measured_pct = result.get("pct")
                    measurement_sql = result.get("sql")
                    exceptions = {"items": result.get("exceptions") or []}
                    evidence["value_overlap_pct"] = measured_pct
                    evidence["measured"] = True
                    # CARRY THE WHOLE READING, not just the headline.
                    #
                    # Only `pct` and `sql` were kept, so a question reached a
                    # steward as "these two tables are 94% alike" -- which is
                    # not a question anybody can answer. WHICH columns, how
                    # many values they share, and which way the containment
                    # runs are the difference between a percentage and a
                    # finding: "all 7 absence records match an employee, 7 of
                    # 16 employees appear" says which table points at which.
                    for key in (
                        "left_column", "right_column", "left_distinct",
                        "right_distinct", "shared_distinct", "left_in_right",
                        "right_in_left", "direction", "low_cardinality",
                        "sequential_ids", "sampled",
                    ):
                        if result.get(key) is not None:
                            evidence[key] = result[key]
            except Exception as exc:  # noqa: BLE001
                evidence["measurement_error"] = str(exc)
                evidence["measured"] = False
        else:
            evidence["measured"] = False

        confidence = _confidence(cand, measured_pct)
        if confidence < CONFIDENCE_FLOOR:
            continue

        dedupe = _dedupe_key(cand)
        if _already_settled(scoped, scope, dedupe):
            # A settled question is not re-raised. Re-raising is how a review
            # queue loses its audience.
            continue

        proposal_id = uuid.uuid4()
        scoped.session.execute(
            sqltext(
                """
                INSERT INTO helix_graph_proposals
                  (id, org_id, lake_id, product_id, run_id, conflict_type,
                   left_concept_id, right_concept_id, left_ref, right_ref,
                   evidence, measurement_sql, measured_pct, confidence,
                   exceptions, proposed_action, state, dedupe_key, data_class)
                VALUES
                  (:id, :org, :lake, :pid, :run, :ct, :l, :r, :lref, :rref,
                   CAST(:ev AS jsonb), :sql, :pct, :conf, CAST(:exc AS jsonb),
                   :action, 'proposed', :dedupe, 'operational_metadata')
                ON CONFLICT DO NOTHING
                """
            ),
            {
                "id": proposal_id, "org": scoped.org_id, "lake": scope.lake_id,
                "pid": scope.product_id, "run": run_id, "ct": cand.conflict_type,
                "l": cand.left_id, "r": cand.right_id,
                "lref": cand.left_ref, "rref": cand.right_ref,
                "ev": _json(evidence), "sql": measurement_sql, "pct": measured_pct,
                "conf": confidence, "exc": _json(exceptions or {}),
                # Semantic collision proposes KEEP DISTINCT as the default
                # action. Every other type proposes the merge-ish action, but
                # this one exists to block one.
                "action": _default_action(cand.conflict_type),
                "dedupe": dedupe,
            },
        )
        written.append(proposal_id)

    scoped.session.execute(
        sqltext(
            "UPDATE helix_reconciliation_runs SET proposals_generated = :n, "
            "state = 'completed', finished_at = now() WHERE id = :id"
        ),
        {"n": len(written), "id": run_id},
    )

    ledger.write(
        scoped, event_type="reconciliation.completed", actor=actor,
        subject_kind="lake", subject_id=scope.lake_id, lake_id=scope.lake_id,
        payload={"run_id": str(run_id), "proposals": len(written), "pass": "deep"},
    )
    return written


def _default_action(conflict_type: str) -> str:
    return {
        "identity": "map",
        # A REFERENCE IS A JOIN, so the question is "is this link real?" and the
        # recommendation is to draw it. `set_system_of_record` — which `overlap`
        # correctly uses — asks which source WINS, and nothing wins a foreign
        # key.
        "reference": "map",
        "overlap": "set_system_of_record",
        # THE ONE THAT MATTERS. Here the reconciler's job is to prevent a merge,
        # so the default the reviewer sees pre-selected is "keep them apart".
        "semantic_collision": "keep_distinct",
        "synonymy": "accept_synonym",
        "format_conflict": "add_mapping_rule",
    }.get(conflict_type, "park")


def _confidence(cand: Candidate, measured_pct: float | None) -> float:
    """A measured overlap dominates every structural signal.

    Name and shape similarity are how the candidate was *found*; the counted
    percentage is the only thing that should decide how strongly it is asserted.
    """
    if measured_pct is not None:
        return round(min(0.99, max(0.05, measured_pct)), 3)
    name = float(cand.signals.get("name_similarity") or 0)
    shape = float(cand.signals.get("shape_similarity") or 0)
    # Capped below 0.7 while unmeasured: an unmeasured hypothesis must never
    # look as strong as a counted one.
    return round(min(0.69, 0.5 * name + 0.5 * shape), 3)


def _dedupe_key(cand: Candidate) -> str:
    pair = "|".join(sorted([str(cand.left_id), str(cand.right_id)]))
    return f"{cand.conflict_type}:{pair}"


def _already_settled(scoped, scope: CompileScope, dedupe: str) -> bool:
    row = scoped.session.execute(
        sqltext(
            """
            SELECT state FROM helix_graph_proposals
            WHERE lake_id = :lake AND product_id IS NOT DISTINCT FROM :pid
              AND dedupe_key = :k
            """
        ),
        {"lake": scope.lake_id, "pid": scope.product_id, "k": dedupe},
    ).first()
    return bool(row and row.state in ("approved", "rejected", "parked"))


#: What an unattended settlement decides. `keep_distinct` says "these are NOT
#: the same", which is the only answer that is safe to give without a person:
#: it writes no canonical entity, fuses nothing, and leaves both concepts
#: standing. Every other approving decision MERGES, and this module says why
#: that asymmetry matters -- "a fuzzy merge that is wrong fuses two genuinely
#: different concepts into one and there is no later step that un-fuses them".
AUTOMATIC_DECISION = "keep_distinct"


def settle_automatically(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None,
    actor: ledger.Actor,
    reason: str = "Settled automatically: this deployment does not gate a build "
                  "on cross-source identity questions.",
) -> int:
    """Close every open proposal on this layer without asking anybody.

    WHY THIS EXISTS. Identity questions were a BLOCKING gate: a build stopped at
    MEDIATE and waited for a person to answer "are these two columns the same
    thing?". On this deployment that is not wanted -- the pipeline is expected
    to run end to end and put ONE approval in front of a person, at the product,
    not a queue of column-level questions inside the build.

    NOT `decide()`, deliberately. That function is the record of a HUMAN
    settling a question: it refuses an autopilot actor by design, and routing an
    automatic close through it would write decisions attributed to somebody who
    never saw them.

    Nor does it write to `helix_reconciliation_decisions` -- see the note in the
    body. That table means "a person decided this, on a screen", and neither
    half is true here.

    Returns the number settled.
    """
    # COUNTED FIRST, because the caller narrates the number and `UPDATE`'s own
    # rowcount is not dependable across drivers. Reading ids as well would be
    # two uses for one query; nothing below needs them.
    settled = scoped.session.execute(
        sqltext(
            "SELECT count(*) FROM helix_graph_proposals "
            " WHERE lake_id = :l AND product_id IS NOT DISTINCT FROM :p "
            "   AND state = 'proposed'"
        ),
        {"l": lake_id, "p": product_id},
    ).scalar_one()
    if not settled:
        return 0

    # NOTHING IS WRITTEN TO `helix_reconciliation_decisions`, and the table
    # itself is what decided that.
    #
    # It has `decided_by_id NOT NULL` and a surface CHECK admitting only
    # `atlas`, `autopilot` and `compose`. Both say the same thing: that table
    # records A PERSON SETTLING A QUESTION, on a screen. An automatic
    # settlement has neither, and the first version of this wrote a row anyway
    # -- which failed, correctly, in front of a user:
    #
    #     NotNullViolation: null value in column "decided_by_id" of relation
    #     "helix_reconciliation_decisions"
    #
    # Inventing a decider to satisfy the column would have been worse than the
    # crash: an audit of "who settled this" would then name somebody who never
    # saw it. The proposal row carries `state`, `decided_at` and
    # `decision_reason`, and leaves `decided_by` NULL -- which is the fact. The
    # ledger entry below records the batch.
    #
    # ONE STATEMENT, not one per row. Every update is identical apart from the
    # id, and the set is already scoped by the SELECT above; issuing N of them
    # is N round trips to say one thing, and leaves a window in which half the
    # layer is settled.
    scoped.session.execute(
        sqltext(
            """
            UPDATE helix_graph_proposals
               SET state = 'approved', decided_at = now(),
                   decision_reason = :reason
             WHERE lake_id = :l AND product_id IS NOT DISTINCT FROM :p
               AND state = 'proposed'
            """
        ),
        {"reason": reason, "l": lake_id, "p": product_id},
    )

    # ONE ledger entry for the batch, not one per proposal. The fact worth
    # recording is "this layer's questions were closed without review", and N
    # identical entries bury it rather than stating it.
    ledger.write(
        scoped, event_type="reconciliation.settled_automatically", actor=actor,
        subject_kind="lake", subject_id=lake_id, lake_id=lake_id,
        payload={"count": settled, "decision": AUTOMATIC_DECISION,
                 "product_id": str(product_id) if product_id else None,
                 "reason": reason},
    )
    return settled


def decide(
    scoped: TenantSession,
    *,
    proposal_id: uuid.UUID,
    decision: str,
    decided_by: uuid.UUID,
    actor: ledger.Actor,
    reason: str | None = None,
    payload: dict[str, Any] | None = None,
    surface: str = "atlas",
) -> uuid.UUID:
    """Record a human decision. **Park is first-class.**

    A parked proposal blocks nothing and guesses nothing; it leaves the active
    queue and appears under a parked filter with an owner. Treating "park" as a
    failure state is what pushes people into deciding things they do not know.
    """
    from ..errors import capability_denied, invalid_action

    # Checked here, with the valid set named. The database CHECK catches this
    # too, one layer too late to be a usable error: a caller passing `accept`
    # instead of `accept_synonym` gets a constraint-violation stack trace naming
    # a constraint they have never heard of, at the end of a transaction that
    # has already written a ledger entry.
    if decision not in DECISIONS:
        raise invalid_action(
            message=f"{decision!r} is not a reconciliation decision.",
            details={"valid_decisions": sorted(DECISIONS)},
        )

    row = scoped.session.execute(
        sqltext("SELECT lake_id, conflict_type FROM helix_graph_proposals WHERE id = :id"),
        {"id": proposal_id},
    ).first()
    if row is None:
        from ..errors import not_found

        raise not_found(message="No such reconciliation proposal.")

    if actor.actor_type == "autopilot":
        # The Autopilot mediates the conversation; it does not decide. It may
        # propose and it may present, and the decision route refuses its token
        # before reading the body.
        raise capability_denied(
            message="The Autopilot cannot decide a reconciliation proposal.",
            remediation="A human settles cross-source questions. The Autopilot prepares them.",
        )

    state = {
        "map": "approved", "accept_synonym": "approved",
        "set_system_of_record": "approved", "add_mapping_rule": "approved",
        "keep_distinct": "approved", "reject": "rejected", "park": "parked",
    }.get(decision, "parked")

    if state in ("rejected", "parked") and not reason:
        from ..errors import HelixError

        raise HelixError(
            code="reconciliation.reason_required", status=422,
            message="Rejecting or parking a proposal requires a reason.",
            remediation=(
                "The reason is what stops the next compile re-raising a settled "
                "question."
            ),
        )

    scoped.session.execute(
        sqltext(
            """
            UPDATE helix_graph_proposals
            SET state = :state, decided_by = :by, decided_at = now(),
                decision_reason = :reason
            WHERE id = :id
            """
        ),
        {"state": state, "by": decided_by, "reason": reason, "id": proposal_id},
    )

    decision_id = uuid.uuid4()
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_reconciliation_decisions
              (id, org_id, proposal_id, lake_id, conflict_type, decision, payload,
               decided_by_id, proposed_by_actor, surface, data_class)
            VALUES (:id, :org, :pid, :lake, :ct, :d, CAST(:payload AS jsonb),
                    :by, :agent, :surface, 'operational_metadata')
            """
        ),
        {
            "id": decision_id, "org": scoped.org_id, "pid": proposal_id,
            "lake": row.lake_id, "ct": row.conflict_type, "d": decision,
            "payload": _json(payload or {}), "by": decided_by,
            "agent": "process:reconciliation-agent", "surface": surface,
        },
    )

    ledger.write(
        scoped, event_type="reconciliation.decided", actor=actor,
        subject_kind="graph_proposal", subject_id=proposal_id, lake_id=row.lake_id,
        payload={"decision": decision, "reason": reason, "surface": surface,
                 "conflict_type": row.conflict_type},
    )

    # STAGE 2: an approved, measured match becomes a join key here.
    #
    # Deciding and applying stay separate everywhere else in this module, and
    # deliberately so -- UNIFY is what writes meaning, and it refuses while any
    # proposal on the layer is open. A join key is not meaning: it is the
    # reviewer's answer to "do these two columns identify the same thing",
    # recorded where the query planner can read it. Deferring it to UNIFY would
    # mean the answer existed and nothing could act on it until an unrelated
    # gate cleared.
    #
    # Returns None for `keep_distinct`, `reject`, `park`, and for anything
    # approved without a measurement behind it.
    promote_to_join_key(
        scoped, proposal_id=proposal_id, decision=decision,
        actor=actor, decided_by=decided_by,
    )
    return decision_id


def set_authoritative(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID,
    canonical_concept_id: uuid.UUID,
    attribute: str,
    source_concept_id: uuid.UUID,
    decided_by: uuid.UUID,
    actor: ledger.Actor,
    reason: str | None = None,
    product_id: uuid.UUID | None = None,
    proposal_id: uuid.UUID | None = None,
) -> uuid.UUID:
    """``authoritative_for`` — **attribute-level**, and it registers drift.

    Workday is authoritative for grade and status; the salary register for
    amounts actually paid. Whole-entity ownership cannot express that, and
    settlement maths depends on it.

    Approving an overlap resolution **automatically** registers a Pulse drift
    check. Registration is automatic; forgetting is not an option — a
    disagreement between the two systems then becomes a data-quality queue item
    rather than a silent coin flip.
    """
    assignment_id = uuid.uuid4()
    drift_id = uuid.uuid4()

    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_drift_items
              (id, org_id, lake_id, kind, concept_id, attribute,
               authoritative_source_id, state, data_class)
            VALUES (:id, :org, :lake, 'value_drift', :cid, :attr, :src, 'open',
                    'operational_metadata')
            """
        ),
        {"id": drift_id, "org": scoped.org_id, "lake": lake_id,
         "cid": canonical_concept_id, "attr": attribute, "src": source_concept_id},
    )

    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_authoritative_assignments
              (id, org_id, lake_id, product_id, canonical_concept_id, attribute,
               source_concept_id, decided_by, reason, proposal_id, drift_check_id,
               data_class)
            VALUES (:id, :org, :lake, :pid, :cid, :attr, :src, :by, :reason,
                    :prop, :drift, 'operational_metadata')
            ON CONFLICT DO NOTHING
            """
        ),
        {
            "id": assignment_id, "org": scoped.org_id, "lake": lake_id,
            "pid": product_id, "cid": canonical_concept_id, "attr": attribute,
            "src": source_concept_id, "by": decided_by, "reason": reason,
            "prop": proposal_id, "drift": drift_id,
        },
    )

    ledger.write(
        scoped, event_type="reconciliation.authority_set", actor=actor,
        subject_kind="concept", subject_id=canonical_concept_id, lake_id=lake_id,
        payload={"attribute": attribute, "source": str(source_concept_id),
                 "reason": reason, "drift_check": str(drift_id)},
    )
    return assignment_id


# --------------------------------------------------------------------------- #
#  helpers
# --------------------------------------------------------------------------- #
#: The node types a duplicate is worth asking about.
#:
#: NOT Business Rule, and that omission is the point. A product carries hundreds
#: of rules and near-identical titles are LEGITIMATE among them — five pay
#: grades with five bonus targets differ only in a percentage, and "merging" them
#: would delete the values. Entities, glossary terms and metrics are the layer
#: where one thing under two names is a real defect: `Grade`, `Pay Grade` and
#: `Employee Grade` are the reviewer's own example and the case this exists for.
_RESOLVABLE_TYPES = ("Entity", "Glossary Term", "Metric")


def _name_pair(left, right) -> frozenset:
    """The identity of a QUESTION: two names, in no particular order.

    Proposals were de-duplicated on `(left.id, right.id)` -- two ROWS -- and a
    concept routinely has more than one row. `Employee` exists as an Entity and
    as a Glossary Term, because the schema evidences the thing and a document
    defines the word; so does `Employment Type`. Two rows against two rows is
    FOUR pairs, and a reviewer was shown:

        Employee ~ Employment Type
        Employee ~ Employment Type
        Employee ~ Employment Type
        Employee ~ Employment Type

    one question, four times, with no way to tell it was one. A frozenset also
    collapses the reverse -- `Active Employee ~ Employee` and
    `Employee ~ Active Employee` are the same question asked from either end.
    """
    import re as _re  # noqa: PLC0415

    def norm(c) -> str:
        return _re.sub(r"[^a-z0-9]+", "", (getattr(c, "title", None) or "").lower())

    return frozenset({norm(left), norm(right)})


def _same_title(left, right) -> bool:
    """Do these two rows carry the same name, normalised?

    Compared on the normalised title rather than the id, because the case this
    exists for is two DIFFERENT rows holding one name -- an Entity and a
    Glossary Term both called `Employee`. Same id would be caught by the loop
    bounds; same name is what actually reached the reviewer.
    """
    import re as _re  # noqa: PLC0415

    def norm(c) -> str:
        return _re.sub(r"[^a-z0-9]+", "", (getattr(c, "title", None) or "").lower())

    a, b = norm(left), norm(right)
    return bool(a) and a == b


def _ref(concept) -> str:
    """`source.Title`, or just `Title` when the concept has no source.

    An authored concept -- an Entity, a Glossary Term, a Metric -- carries a
    NULL namespace by design, and this was an f-string, so every one of them
    reached the reviewer as:

        None.Employee  ~  None.Employment Type

    "None" is Python's word for absence, printed at a person as though it were
    the name of a system. The concept simply has no source; say nothing rather
    than say that.
    """
    title = (getattr(concept, "title", None) or getattr(concept, "path", "") or "").strip()
    namespace = getattr(concept, "namespace", None)
    return f"{namespace}.{title}" if namespace else title


#: Kinds that may sensibly be asked about together. An Entity and a Glossary
#: Term genuinely can name one thing -- that is the question worth asking. A
#: Metric is a NUMBER: it is never "the same thing as" the entity it counts, and
#: `Performance Rating ~ High performance rating share` is not a question a
#: person can answer, because both answers are wrong.
_COMPARABLE_KINDS: dict[str, set[str]] = {
    "entity": {"entity", "glossary_term"},
    "glossary_term": {"entity", "glossary_term"},
    "metric": {"metric"},
    "source_table": {"source_table", "entity"},
}


def _kind_of(concept) -> str:
    """The concept's kind, normalised to the keys `_COMPARABLE_KINDS` uses.

    The registry stores these for display -- `Glossary Term`, `Source Table` --
    so a raw `.lower()` yields `glossary term`, which matches no key, and the
    function then fell through to "same kind only". That silently refused the
    one cross-kind question worth asking (an Entity and a Glossary Term CAN name
    one thing) while looking like it was doing something.
    """
    import re as _re  # noqa: PLC0415

    return _re.sub(r"[^a-z0-9]+", "_", (getattr(concept, "kind", None) or "").strip().lower()).strip("_")


def _comparable(left, right) -> bool:
    """May these two kinds be put to a person as one question?"""
    lk, rk = _kind_of(left), _kind_of(right)
    if not lk or not rk:
        return True          # unknown kind: keep the old, permissive behaviour
    allowed = _COMPARABLE_KINDS.get(lk)
    return rk in allowed if allowed else lk == rk


def _namespaced_concepts(scoped, scope: CompileScope):
    """Concepts a duplicate question may be asked about.

    THE NAME IS NOW A MISNOMER AND THE BEHAVIOUR IS THE FIX. This read required
    `namespace IS NOT NULL`, which admits only source-derived concepts — the
    discovered tables and documents. Every Entity, Glossary Term, Business Rule
    and Metric carries a NULL namespace, so the entire meaning layer was
    structurally invisible to entity resolution: on the reference product that
    was 16 of 332 concepts, and both reconciliation runs produced zero
    candidates. "Is `Grade` the same thing as `Pay Grade`" was a question the
    system could not ask.

    Widened to the authored types as well, deliberately excluding rules — see
    `_RESOLVABLE_TYPES`.
    """
    return scoped.session.execute(
        sqltext(
            """
            SELECT c.id, c.path, c.title, c.namespace, c.body_md,
                   -- THE KIND, so a comparison can refuse to ask whether an
                   -- Entity is "the same thing as" a Metric. Without it every
                   -- concept was a bare name and `Performance Rating` was put
                   -- up against `High performance rating share`.
                   nt.key AS kind
            FROM helix_concepts c
            LEFT JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
            WHERE c.lake_id = :lake AND c.recorded_to IS NULL
              AND c.product_id IS NOT DISTINCT FROM :pid
              AND (c.namespace IS NOT NULL OR nt.key = ANY(:kinds))
            ORDER BY c.namespace NULLS LAST, c.path
            """
        ),
        {"lake": scope.lake_id, "pid": scope.product_id,
         "kinds": list(_RESOLVABLE_TYPES)},
    ).all()


_COL_RE = re.compile(r"^- `([A-Za-z0-9_]+)` — ([^\n·]+)", re.MULTILINE)


def _columns(body_md: str | None) -> list[dict]:
    return [
        {"name": m.group(1), "type": m.group(2).strip()}
        for m in _COL_RE.finditer(body_md or "")
    ]


def _record_run(scoped, scope: CompileScope, *, pass_kind: str, count: int, actor) -> uuid.UUID:
    run_id = uuid.uuid4()
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_reconciliation_runs
              (id, org_id, lake_id, product_id, pass_kind, triggered_by,
               autopilot_thread_id, matchers, proposals_generated, state, data_class)
            VALUES (:id, :org, :lake, :pid, :pass, :trig, :thread,
                    CAST(:m AS jsonb), :n, 'running', 'operational_metadata')
            """
        ),
        {
            "id": run_id, "org": scoped.org_id, "lake": scope.lake_id,
            "pid": scope.product_id, "pass": pass_kind,
            "trig": "plan" if pass_kind == "cheap" else "post_extraction",
            "thread": scope.thread_id,
            "m": _json({"name": True, "schema_shape": True,
                        "value_overlap": pass_kind == "deep"}),
            "n": count,
        },
    )
    return run_id


def _json(value: Any) -> str:
    import json

    return json.dumps(value or {}, default=str)


def latest_run(
    scoped: TenantSession, scope: CompileScope, *, pass_kind: str = "deep"
) -> uuid.UUID | None:
    """The most recent reconciliation run for this scope.

    Exists because :func:`deep_pass` records a run and returns only proposal
    ids, while ``helix_mediation_checkpoints.reconciliation_run_id`` is NOT
    NULL — so the runner had nothing to write there and every compile that
    reached MEDIATE with an open question died on a constraint violation.
    Looking the run up is the smaller change than altering a return type four
    call sites depend on.

    **Scoped by product as well as lake**, because a lake-shared compile and a
    product compile are both recorded against the same lake, and the checkpoint
    must reference the run that actually raised its proposals.
    """
    return scoped.session.execute(
        sqltext(
            """
            SELECT id FROM helix_reconciliation_runs
             WHERE org_id = helix_current_org()
               AND lake_id = :lake
               AND product_id IS NOT DISTINCT FROM :pid
               AND pass_kind = :pass
             ORDER BY started_at DESC
             LIMIT 1
            """
        ),
        {"lake": scope.lake_id, "pid": scope.product_id, "pass": pass_kind},
    ).scalar_one_or_none()


# ---------------------------------------------------------------------------
#  Free text, read as a decision
# ---------------------------------------------------------------------------

#: What the model may return, and nothing else. The seven decisions plus one
#: honest escape: a sentence that does not decide anything must be allowed to
#: say so, or the model will pick the nearest option and the run will proceed
#: on a decision the human did not make.
_INTERPRETABLE = frozenset(DECISIONS | {"unclear"})

_INTERPRET_PROMPT = """A reviewer was shown one identity question about two data \
sources and answered in their own words. Map their answer to exactly one action.

THE QUESTION
{question}

THE REVIEWER'S ANSWER
{answer}

ACTIONS
- map — they are the same thing; merge them into one canonical entity
- keep_distinct — they are NOT the same; the merge must not happen
- set_system_of_record — both are real, one is authoritative
- accept_synonym — two names for one meaning
- add_mapping_rule — related through a transformation, not identical
- reject — the suggested link is simply wrong
- park — cannot be decided yet; park it for someone who knows
- unclear — the answer does not decide this question

RULES
- Return ONLY {{"action": "...", "why": "one short sentence"}}.
- Quote or paraphrase the reviewer's own reason in `why`. Do not invent one.
- Hesitation is not agreement. "I think so?", "probably", "ask Priya" are `park`.
- If the answer is about something else entirely, return `unclear`.
- Never choose `map` unless they clearly said the two are the same thing.
  Merging is the one action that is expensive to undo.
"""


def interpret(
    scoped: TenantSession,
    *,
    question: str,
    answer: str,
    lake_id: uuid.UUID | None = None,
    product_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Read a reviewer's own words as one of the seven decisions.

    The third button. Accept and Reject cover the easy cases; everything a
    reviewer actually knows -- *"these are the same but payroll wins"*,
    *"only after 2024"*, *"ask Priya, she owns this"* -- has nowhere to go, so
    it gets flattened into whichever button is closest and the knowledge is
    lost at the moment it was offered.

    Returns ``{action, why, interpreted}``. ``interpreted`` is False when no
    model is bound or the reply was unusable, and the caller must then show the
    text to a person rather than guess: an uninterpretable answer is a reason to
    stop, never a reason to pick a default. `unclear` is a legal outcome for the
    same reason -- a model that cannot say "this does not decide it" will always
    find something to decide.
    """
    from .induct import ModelUnavailable, completer  # noqa: PLC0415

    text = (answer or "").strip()
    if not text:
        return {"action": "park", "why": "No answer was given.", "interpreted": False}

    # BOTH scopes, or no model resolves. A binding is held per lake AND
    # product, so `completer` with neither returns None and every answer
    # silently parks -- which is what the first version of this did to six
    # perfectly clear sentences, reporting "no model is bound" while a model
    # was bound the whole time.
    complete = completer(
        scoped, "graph.induct", fallback="", max_tokens=300,
        lake_id=lake_id, product_id=product_id,
    )
    if complete is None:
        return {
            "action": "park",
            "why": "No model is bound to read this answer, so it was parked "
                   "with the reviewer's words kept verbatim.",
            "interpreted": False,
        }

    from ..docs import untrusted  # noqa: PLC0415
    from ..model import usage  # noqa: PLC0415

    # The QUESTION and the ANSWER are both instructions in the ordinary sense --
    # this is a person being asked what they meant -- so neither is fenced. What
    # IS fenced is nothing here: the strings come from Helix's own proposal and
    # from the reviewer's keyboard, not from a customer's files.
    try:
        raw = complete(_INTERPRET_PROMPT.format(question=question, answer=text))
    except ModelUnavailable as exc:
        return {"action": "park", "why": f"The answer could not be read ({exc}).",
                "interpreted": False}
    finally:
        usage.flush(scoped, complete, stage="reconcile.interpret")

    body = (raw or "").strip()
    if body.startswith("```"):
        body = re.sub(r"^```(?:json)?\s*|\s*```$", "", body, flags=re.I)
    try:
        import json as _json_mod  # noqa: PLC0415

        parsed = _json_mod.loads(body)
        action = str(parsed.get("action") or "").strip()
        why = str(parsed.get("why") or "").strip()
    except Exception:  # noqa: BLE001 -- an unreadable reply is not a decision
        return {"action": "park", "why": "The answer could not be read as a "
                                         "decision, so it was parked unchanged.",
                "interpreted": False}

    if action not in _INTERPRETABLE:
        return {"action": "park",
                "why": f"{action!r} is not a decision this system takes.",
                "interpreted": False}
    if action == "unclear":
        return {"action": "park",
                "why": why or "That answer does not settle this question.",
                "interpreted": False}
    return {"action": action, "why": why, "interpreted": True}


# ---------------------------------------------------------------------------
#  Stage 2 — an approved match becomes a join key
# ---------------------------------------------------------------------------

#: Decisions that assert the two columns really do identify the same thing.
#:
#: `keep_distinct` is an approval too -- the reviewer approved the ANSWER -- but
#: the answer was "these are not the same", so it must never become a join key.
#: Conflating "decided" with "linked" is how a keep-distinct silently becomes a
#: merge two stages downstream.
_LINKING = frozenset({"map", "accept_synonym", "add_mapping_rule",
                      "set_system_of_record"})


def promote_to_join_key(
    scoped: TenantSession,
    *,
    proposal_id: uuid.UUID,
    decision: str,
    actor: ledger.Actor,
    decided_by: uuid.UUID,
) -> uuid.UUID | None:
    """Turn an approved, MEASURED match into a `joins_via` edge.

    Stage 1 measures; this is what makes the measurement usable. Until now an
    accepted match was a note on a proposal -- true, recorded, and invisible to
    everything downstream. A query planner cannot read a note.

    The edge is the same kind the compiler writes for a foreign key declared
    inside a database. The difference is only in who declared it: there, the
    person who built the schema; here, the person who read the measurement.
    Both are human assertions about identity, and the graph should not care
    which door they came through.

    Returns None when the proposal was decided but not LINKED (`keep_distinct`
    and `reject` are decisions, not links), or when nothing measured it -- a
    join key with no measurement behind it is exactly the guess this whole
    sequence exists to avoid.
    """
    if decision not in _LINKING:
        return None

    row = scoped.session.execute(
        sqltext(
            """
            SELECT lake_id, product_id, left_concept_id, right_concept_id,
                   evidence
              FROM helix_graph_proposals
             WHERE id = :id AND org_id = helix_current_org()
            """
        ),
        {"id": proposal_id},
    ).mappings().first()
    if row is None:
        return None

    # THE CURRENT REVISION, NOT THE ONE THE PROPOSAL SAW.
    #
    # A proposal stores `left_concept_id` as it stood when the question was
    # raised. Concepts are bitemporal, so ANY later write -- a re-compile, a
    # steward's edit, profiling a column's values -- supersedes that row and
    # `write_edge` then refuses both endpoints with "do not exist in this
    # lake". The decision was recorded, the promotion failed, and the only
    # symptom was a product with eight approved identity questions and no
    # cross-source edges.
    #
    # A concept's identity is its PATH within a layer; the id is one revision
    # of it. Resolving through the path is what makes an approval survive the
    # next write.
    def _current(concept_id: uuid.UUID) -> uuid.UUID | None:
        found = scoped.session.execute(
            sqltext(
                """
                SELECT cur.id
                  FROM helix_concepts old
                  JOIN helix_concepts cur
                    ON cur.path = old.path
                   AND cur.lake_id = old.lake_id
                   AND cur.namespace IS NOT DISTINCT FROM old.namespace
                   AND cur.product_id IS NOT DISTINCT FROM old.product_id
                   AND cur.recorded_to IS NULL
                 WHERE old.id = :id AND old.org_id = helix_current_org()
                 LIMIT 1
                """
            ),
            {"id": concept_id},
        ).scalar()
        return found

    left_id = _current(row["left_concept_id"])
    right_id = _current(row["right_concept_id"])
    if not (left_id and right_id):
        log.warning(
            "proposal %s names a concept with no live revision; not promoted",
            proposal_id,
        )
        return None

    evidence = row["evidence"] or {}
    left_col = evidence.get("left_column")
    right_col = evidence.get("right_column")
    if not (left_col and right_col):
        # Approved on name similarity alone. That is a legitimate decision
        # about MEANING -- two concepts are the same thing -- but it names no
        # columns, so there is nothing to join on and inventing a pair here
        # would be the one thing this module refuses to do.
        return None

    from . import repository  # noqa: PLC0415

    try:
        return repository.write_edge(
            scoped,
            lake_id=row["lake_id"],
            from_id=left_id,
            to_id=right_id,
            edge_type="joins_via",
            actor=actor,
            product_id=row["product_id"],
            # `human`, not `inferred`. A machine measured it; a person decided
            # it, and the decision is what the edge records.
            provenance="human",
            properties={
                "left_column": left_col,
                "right_column": right_col,
                "left_in_right": evidence.get("left_in_right"),
                "right_in_left": evidence.get("right_in_left"),
                "shared_distinct": evidence.get("shared_distinct"),
                "direction": evidence.get("direction"),
                "low_cardinality": bool(evidence.get("low_cardinality")),
                "cross_source": True,
                "decision": decision,
                "from_proposal": str(proposal_id),
                "approved_by": str(decided_by),
                "measurement_sql": evidence.get("sql"),
            },
            record_ledger=True,
        )
    except Exception:  # noqa: BLE001
        # The decision is already recorded and must stand. A refused edge is a
        # missing capability, not a reason to lose the human's answer.
        log.warning("could not promote proposal %s to a join key", proposal_id,
                    exc_info=True)
        return None


def approved_join_keys(
    scoped: TenantSession, *, product_id: uuid.UUID | None,
) -> list[dict[str, Any]]:
    """Every human-approved cross-source join, ready for the query planner.

    Read from the graph rather than from the proposals, because the graph is
    where an approved fact lives and a proposal is only how it got there. An
    edge authored by hand in Atlas is just as valid as one promoted from a
    measurement, and this returns both without needing to know the difference.
    """
    from .api import _layer_predicate  # noqa: PLC0415

    layer_sql, params = _layer_predicate(product_id, alias="e")
    rows = scoped.session.execute(
        sqltext(
            f"""
            SELECT e.properties, e.from_concept_id, e.to_concept_id,
                   a.title AS left_title, b.title AS right_title
              FROM helix_edges e
              JOIN helix_edge_type_registry t ON t.id = e.edge_type_id
              JOIN helix_concepts a ON a.id = e.from_concept_id
              JOIN helix_concepts b ON b.id = e.to_concept_id
             WHERE e.org_id = helix_current_org()
               AND t.key = 'joins_via'
               AND e.recorded_to IS NULL
               AND a.recorded_to IS NULL AND b.recorded_to IS NULL
               AND {layer_sql}
            """
        ),
        params,
    ).mappings().all()

    # ONE KEY PER COLUMN PAIR. The same pair can be approved from more than
    # one proposal -- two passes raising the same question, or a re-promotion
    # -- and a duplicated key makes the planner's catalogue longer without
    # making it truer.
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str]] = set()
    for r in rows:
        props = r["properties"] or {}
        if not (props.get("left_column") and props.get("right_column")):
            continue
        fingerprint = (
            str(r["left_title"]), str(props["left_column"]),
            str(r["right_title"]), str(props["right_column"]),
        )
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        out.append({
            "left_concept_id": r["from_concept_id"],
            "right_concept_id": r["to_concept_id"],
            "left_title": r["left_title"],
            "right_title": r["right_title"],
            "left_column": props["left_column"],
            "right_column": props["right_column"],
            "direction": props.get("direction"),
            "low_cardinality": bool(props.get("low_cardinality")),
        })
    return out

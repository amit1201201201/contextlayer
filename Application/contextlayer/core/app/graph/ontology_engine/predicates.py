"""Domain predicates: the verbs a business needs that the platform cannot ship.

Helix's edge registry sanctions twenty-five verbs, and every one of them
describes how the *knowledge layer* relates to itself — `grounded_in`,
`governs`, `derived_from`, `supersedes`. Not one of them describes how a
*business* relates to itself. So a model asked to state that an employment
belongs to a department, or that a shipment fulfils an order, had exactly two
moves: bend the meaning to fit an available verb, or give up.

It did both, and both were bad. Bending produced `Employee maps_via Department`
— legal, checkable, and wrong, in a way that is invisible six months later
because the edge looks as legitimate as every other edge. Giving up produced a
`registry_gap`: an honest report that went nowhere, because there was no path
from *"we need a verb for this"* to *having the verb*.

This module is that path. A gap becomes a **proposed edge type** — verb,
inverse reading, endpoint types, cardinality, and the relationships waiting on
it — which a steward accepts or strikes like any other proposal. Accepting
registers it in the `domain` family; the relationships that needed it are then
written with it.

**Why this is the generic answer.** The alternative was to ship a business verb
list, and there is no such list: `reports_to` is meaningless in a supply chain,
`supplied_by` is meaningless in a workforce, and a union of every domain's verbs
is the 200-type registry that Helix's own type system exists to prevent. The
verbs have to come from the estate in front of us. What the platform supplies is
not the vocabulary but the **discipline**: a name that parses, endpoints that
are real node types, an inverse so the edge reads from both ends, and a human
who agreed.

Nothing here calls a model. Shaping and validation are deterministic, for the
same reason the rest of the gate is: a check the model can influence is not a
check.
"""

from __future__ import annotations

import re
import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

from ..registry_seed import DOMAIN_FAMILY

if TYPE_CHECKING:  # pragma: no cover
    from ...db.session import TenantSession

#: A verb has to survive being a database key, a JSON field and a URL segment.
_VERB_RE = re.compile(r"^[a-z][a-z0-9_]{2,39}$")

#: Words that read as a relationship but assert nothing. `related_to` is the
#: canonical example and the one the reviewer's document singles out: a graph
#: whose predicates are all `related_to` has the shape of meaning and none of
#: the content. Refusing them here is cheaper than un-picking them later.
_VACUOUS = {
    "related_to", "relates_to", "related", "associated_with", "associated",
    "linked_to", "links_to", "connected_to", "connects_to", "has", "is",
    "belongs", "refers_to", "references", "uses", "of", "in", "with",
}

#: Cardinalities the registry column accepts.
_CARDINALITIES = {"one_to_one", "one_to_many", "many_to_one", "many_to_many"}


#: Leading auxiliaries that carry no meaning of their own. `is_located_in` and
#: `located_in` are one verb spelled two ways, and the registry held both.
_STEM_LEADING = ("is_", "was_", "be_", "gets_", "get_")

#: Trailing prepositions. English attaches a different one to the same verb
#: depending on the noun that follows -- located_in a building, located_at a
#: site -- and the registry held `located_in`, `located_at` AND `is_located_in`
#: as three sanctioned types.
_STEM_TRAILING = ("_into", "_from", "_with", "_for", "_in", "_at", "_to", "_on")


def verb_stem(verb: str) -> str:
    """A comparison key that folds ORTHOGRAPHIC variants of one verb.

    `located_in`, `located_at` and `is_located_in` all reduce to `locat`; so do
    `paid_to` and `is_paid_to` to `paid`. That is the whole claim, and the limit
    is worth stating plainly because the alternative is a stemmer nobody can
    predict: **this does not fold SEMANTIC synonyms.** `graded_by` and
    `uses_grade` mean the same thing and stem differently; so do `located_at`
    and `works_at`. Catching those is a judgement about meaning, and it belongs
    to the inverse check, the review queue, or a person -- not to a regex that
    would also fold verbs which merely rhyme.

    Deliberately not a real stemmer. A Porter stemmer would fold `governs` and
    `government`, and this key gates whether a verb is allowed to exist.
    """
    v = (verb or "").strip().lower()
    for pre in _STEM_LEADING:
        if v.startswith(pre) and len(v) > len(pre) + 2:
            v = v[len(pre):]
            break
    for suf in _STEM_TRAILING:
        if v.endswith(suf) and len(v) > len(suf) + 2:
            v = v[: -len(suf)]
            break
    for end in ("ed", "es", "s"):
        if v.endswith(end) and len(v) - len(end) >= 3:
            v = v[: -len(end)]
            break
    return v


def _normalise_verb(raw: str) -> str:
    """`reportsTo`, `reports to`, `REPORTS-TO` -> `reports_to`.

    Models produce all four spellings within a single run. Normalising rather
    than rejecting is right here — unlike a column name, where an approximate
    match must be refused because the citation has to resolve, a verb is a name
    we are about to *create*, so there is nothing to disagree with.
    """
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", str(raw or "").strip())
    s = re.sub(r"[^a-zA-Z0-9]+", "_", s).strip("_").lower()
    return re.sub(r"_{2,}", "_", s)


def _humanise(verb: str) -> str:
    return verb.replace("_", " ")


def _default_inverse(verb: str) -> str:
    """A readable reverse when the model did not supply one.

    Deliberately dumb. `is X by` is a phrasing that is never elegant and never
    wrong, which is the correct trade for a fallback — an inventive inverse that
    misstates the direction is worse than a clumsy one that does not.
    """
    words = verb.split("_")
    if words[0] in ("has", "have"):
        return "belongs to"
    if words[-1] in ("to", "for", "by", "with", "from", "at", "on", "in"):
        return f"is {'_'.join(words[:-1]).replace('_', ' ')} of"
    return f"is {_humanise(verb)} by"


def shape(
    gaps: list[dict[str, Any]] | None,
    *,
    existing_verbs: set[str],
    known_entities: set[str],
    reserved_verbs: set[str] | None = None,
) -> tuple[list[dict[str, Any]], list[tuple[str, str]]]:
    """Turn raw gaps into predicate proposals a steward can act on.

    ``existing_verbs`` are the verbs already legal between two entities;
    ``reserved_verbs`` is every registered key, including those constrained to
    other node types. The two are different sets and conflating them is the bug
    described at the second guard below.

    Returns ``(proposals, rejections)``. A gap that cannot be shaped into
    something registrable is dropped with a reason rather than repaired, on the
    same principle as the rest of the gate.

    Gaps arrive one per *relationship*, so several relationships wanting the
    same verb produce several gaps. They are merged: one proposal for the verb,
    carrying every relationship waiting on it. A steward should decide about
    `reports_to` once, not four times — which is the same complaint that turned
    forty-two individually-ticked rules into one review pack.
    """
    rejected: list[tuple[str, str]] = []
    seen_rejections: set[tuple[str, str]] = set()
    by_verb: dict[str, dict[str, Any]] = {}
    reserved = (reserved_verbs or set()) - set(existing_verbs)

    def reject(what: str, why: str) -> None:
        # One line per distinct problem. Six relationships blocked by one
        # unmodelled entity produced six identical rejections, which pushes the
        # other findings off the screen and reads as six separate faults.
        if (what, why) in seen_rejections:
            return
        seen_rejections.add((what, why))
        rejected.append((what, why))

    for g in gaps or []:
        raw = g.get("wanted_verb") or g.get("verb") or ""
        verb = _normalise_verb(raw)
        label = f"“{raw}”" if raw else "(unnamed verb)"

        if not verb or not _VERB_RE.match(verb):
            reject(label, "not a usable verb name (expected snake_case, 3–40 chars)")
            continue
        if verb in _VACUOUS:
            reject(label, "asserts nothing — a predicate has to say what the relationship IS")
            continue
        if verb in existing_verbs:
            # Already sanctioned between entities. Not a gap, and proposing it
            # would send a steward to register a verb they already have.
            continue

        # THE SAME VERB, SPELLED DIFFERENTLY. Exact membership above is what let
        # `located_in`, `located_at` and `is_located_in` all become sanctioned
        # types for one relationship -- each was a new string, so each passed.
        # Folding orthographic variants here refuses the third spelling and
        # names the one that already exists, so the reviewer is told which verb
        # to use rather than handed a duplicate to approve.
        stem = verb_stem(verb)
        twin = next((e for e in existing_verbs if verb_stem(e) == stem), None)
        if twin is not None:
            reject(label, f"the registry already sanctions “{twin}” for this — use it")
            continue
        if verb in reserved:
            # Registered, but NOT legal between two entities — `applies_to` may
            # only start at a Skill, `governs` at a Business Rule. The model
            # reaches for these because the words fit the business meaning
            # perfectly, and it cannot see the direction constraints.
            #
            # This has to be caught here. `register()` would find the key
            # already present and hand it back as success, and every
            # relationship waiting on it would then be refused at write time
            # with a direction error the reviewer never saw coming — a verb
            # accepted and silently unusable.
            reject(
                label,
                f"“{verb}” is already a registered verb that cannot run between two "
                "entities. Rename the proposal, or model the relationship with the "
                "node type that verb belongs to.",
            )
            continue

        frm = str(g.get("from") or "").strip()
        to = str(g.get("to") or "").strip()
        # Endpoints must be entities this run actually verified. A predicate
        # whose ends do not exist cannot be exercised by the relationships it
        # was proposed for, so registering it would add vocabulary and no facts.
        if not frm or not to or frm.lower() not in known_entities or to.lower() not in known_entities:
            missing = [x or "(blank)" for x in (frm, to) if not x or x.lower() not in known_entities]
            reject(label, f"endpoint(s) are not verified entities: {', '.join(missing)}")
            continue

        card = str(g.get("cardinality") or "").strip().lower()
        if card not in _CARDINALITIES:
            card = "many_to_many"

        entry = by_verb.get(verb)
        if entry is None:
            inverse = _normalise_verb(g.get("inverse") or g.get("inverse_label") or "")
            entry = {
                "verb": verb,
                "label": _humanise(verb),
                "inverse_label": _humanise(inverse) if inverse else _default_inverse(verb),
                "family": DOMAIN_FAMILY,
                # Constrained to Entity at both ends, always. A domain predicate
                # describes the business, and the business layer is entities.
                # Leaving the endpoints open would let a proposed verb be used
                # between a Metric and a Source Table later, which is how a
                # governed registry turns back into a free-text field.
                "from_type": "Entity",
                "to_type": "Entity",
                "cardinality": card,
                "why": str(g.get("why") or "").strip(),
                "examples": [],
                "relationships": [],
            }
            by_verb[verb] = entry

        example = f"{frm} {_humanise(verb)} {to}"
        if example not in entry["examples"]:
            entry["examples"].append(example)
        rel = g.get("relationship")
        if isinstance(rel, dict):
            entry["relationships"].append(rel)

    return list(by_verb.values()), rejected


def register(
    scoped: "TenantSession",
    predicate: dict[str, Any],
    *,
    existing_verbs: set[str] | None = None,
) -> str | None:
    """Write one accepted predicate into the edge registry. Idempotent.

    Returns the registered verb key, or ``None`` when the proposal did not
    survive re-validation. Re-validating on the way in rather than trusting the
    payload matters more here than almost anywhere else in the engine: this is
    the one accept path that changes the *type system* rather than the graph,
    and the request body arrives from a browser.
    """
    verb = _normalise_verb(predicate.get("verb") or "")
    if not verb or not _VERB_RE.match(verb) or verb in _VACUOUS:
        return None
    if existing_verbs is not None and verb in existing_verbs:
        return verb

    # THE STEM GUARD BELONGS HERE TOO, not only in `shape()`.
    #
    # `shape()` is the reviewed path: a gap becomes a proposal a steward sees.
    # But two other paths reach registration without passing through it —
    # `engine.accept` auto-mints a spec for any relationship verb that was used
    # and never proposed, and `build/accept._ensure_verbs` registers straight
    # from a pack. A canonicalisation applied on one of three paths is not a
    # canonicalisation; it is a hole with a comment above it.
    #
    # Returning the EXISTING verb rather than refusing is deliberate: the caller
    # is mid-accept with a relationship that needs a verb, and the right answer
    # is the one already sanctioned for this meaning, not a failure.
    if existing_verbs:
        stem = verb_stem(verb)
        twin = next((e for e in existing_verbs if verb_stem(e) == stem), None)
        if twin is not None:
            return twin

    row = scoped.session.execute(
        sqltext(
            "SELECT key, allowed_source_types, allowed_target_types "
            "  FROM helix_edge_type_registry "
            " WHERE org_id = helix_current_org() AND key = :k"
        ),
        {"k": verb},
    ).first()
    if row is not None:
        # Already registered — fine, unless it is registered with endpoints that
        # exclude entities. Returning it then would report success and leave
        # every relationship using it to be refused at write time.
        src, tgt = row.allowed_source_types, row.allowed_target_types
        if (src and "Entity" not in src) or (tgt and "Entity" not in tgt):
            return None
        return verb

    card = str(predicate.get("cardinality") or "many_to_many").lower()
    if card not in _CARDINALITIES:
        card = "many_to_many"

    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_edge_type_registry
              (id, org_id, key, family, label, description, builtin,
               allowed_source_types, allowed_target_types, cardinality,
               inferable, propose_only, inverse_label, data_class,
               proposed_reason, approval_state)
            -- LIVE ON MINT. Named here as well as defaulted in 0071, so this
            -- path does not depend on a column default somebody may change for
            -- another caller. A verb withheld from the next build's vocabulary
            -- is a verb that build cannot use, and what it reaches for instead
            -- is a builtin -- measured: ten relationships, every one `part_of`.
            -- Duplicate control is `verb_stem()` above, which runs every time
            -- and needs nobody's attention.
            VALUES (:id, :org, :k, :fam, :label, :descr, false,
                    CAST(:src AS jsonb), CAST(:tgt AS jsonb), :card,
                    -- A SEPARATE PARAMETER, not `:descr` a second time. One
                    -- parameter in two positions of one VALUES list is the
                    -- shape the conformance suite refuses: PostgreSQL infers a
                    -- type per position and deduces two for the same $n.
                    false, false, :inv, 'operational_metadata',
                    :reason, 'approved')
            """
        ),
        {
            "id": uuid.uuid4(),
            "org": scoped.org_id,
            "k": verb,
            "fam": DOMAIN_FAMILY,
            "label": str(predicate.get("label") or _humanise(verb))[:120],
            # The reason travels with the type. A steward meeting `settles_into`
            # in two years should be able to read why it was registered without
            # excavating the ledger.
            "descr": (
                str(predicate.get("why") or "").strip()
                or f"A domain predicate registered from an ontology-engine proposal."
            )[:600],
            # Same text, its own bind. `proposed_reason` records why the verb
            # was minted for the person who will approve or reject it; it
            # happens to start life identical to the description and is a
            # different column with a different life ahead of it.
            "reason": (
                str(predicate.get("why") or "").strip()
                or "Registered from an ontology-engine proposal."
            )[:600],
            "src": '["Entity"]',
            "tgt": '["Entity"]',
            "card": card,
            "inv": str(predicate.get("inverse_label") or _default_inverse(verb))[:120],
        },
    )
    return verb

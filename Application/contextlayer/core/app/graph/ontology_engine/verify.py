"""The binding gate. Deterministic, and the model does not get a vote.

Every proposal arriving here claims to be evidenced by something. This file
checks that the something EXISTS — that the cited column is a real column in the
profile, that the cited passage is a real passage, that the verb is one the
registry sanctions, that both endpoints of an edge resolve.

**Unverifiable proposals are dropped and counted, never repaired.** Repairing is
the tempting move — the name is nearly right, the column is nearly spelled
correctly — and it is precisely the move that destroys the guarantee. A record
the platform silently fixed is a record whose citation no longer points at what
justified it, and a steward reading it has no way to tell. Counting the drops
keeps the failure visible: a pass that loses half its output is a prompt problem
somebody should see, not a quality figure to smooth over.

This mirrors `document_authoring._parse_json_drafts`, which discards records
lacking a passage id rather than inventing one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .profile import EstateProfile


@dataclass
class Rejection:
    what: str
    why: str


@dataclass
class Verified:
    entities: list[dict[str, Any]] = field(default_factory=list)
    relationships: list[dict[str, Any]] = field(default_factory=list)
    metrics: list[dict[str, Any]] = field(default_factory=list)
    registry_gaps: list[dict[str, Any]] = field(default_factory=list)
    rejected: list[Rejection] = field(default_factory=list)
    #: Entities that reached the model connected to nothing. Reported so the
    #: prompt's standing instruction against islands is measurable rather than
    #: merely stated; see the note where this is filled in.
    islands: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "entities": self.entities,
            "relationships": self.relationships,
            "metrics": self.metrics,
            "registry_gaps": self.registry_gaps,
            "rejected": [{"what": r.what, "why": r.why} for r in self.rejected],
            "rejected_count": len(self.rejected),
            # Carried into the pack so a reviewer sees what the model connected
            # to nothing. Absent from the envelope, an island is indistinguish-
            # able from an entity whose relationships were simply not looked for.
            "islands": self.islands,
        }


def _canonical(name: str, modelled: list[str]) -> str:
    """Snap a proposed name back to one this product has already committed to.

    The prompt asks the model to reuse existing names exactly. This is what
    happens when it does not — and across runs, it will not. Matching is on the
    normalised form (case, spaces and punctuation removed), which catches
    `Dose Schedule` / `dose schedule` / `Dose-Schedule` but deliberately NOT
    `Recommended Dose Schedule`: a name with an extra qualifier may genuinely be
    a different concept, and fusing two real concepts is unrecoverable whereas
    leaving two visible is something a steward can settle.

    Deterministic, and it runs whether or not the model cooperated — which is
    the same reason every other check in this file exists.
    """
    key = re.sub(r"[^a-z0-9]+", "", (name or "").lower())
    for existing in modelled:
        if re.sub(r"[^a-z0-9]+", "", existing.lower()) == key:
            return existing
    return name


def _split_ref(ref: str) -> tuple[str, str] | None:
    """`source.table.column` or `table.column` -> (table, column)."""
    parts = [p for p in str(ref or "").split(".") if p]
    if len(parts) < 2:
        return None
    return parts[-2], parts[-1]


def _bind_columns(refs: Any, profile: EstateProfile) -> list[str]:
    """The cited columns that genuinely exist, normalised. Order preserved."""
    out: list[str] = []
    for ref in refs or []:
        pair = _split_ref(ref)
        if pair is None:
            continue
        table, column = pair
        if profile.has_column(table, column):
            t = profile.table(table)
            norm = f"{t.qualified}.{column}" if t else f"{table}.{column}"
            if norm not in out:
                out.append(norm)
    return out


def _unbound(refs: Any, profile: EstateProfile) -> list[str]:
    """The cited columns that do NOT exist. The other half of `_bind_columns`.

    Everywhere else in this file an unresolvable citation is a reason to drop
    the proposal. For a metric it is a finding: *the business tracks this number
    and the estate cannot produce it*. Naming the missing column is the whole
    value — "not computable" alone sends someone hunting.
    """
    out: list[str] = []
    for ref in refs or []:
        pair = _split_ref(ref)
        if pair is None:
            continue
        table, column = pair
        if not profile.has_column(table, column):
            norm = f"{table}.{column}"
            if norm not in out:
                out.append(norm)
    return out


#: The semantic role of an attribute — the generic form of the reviewer's
#: GrossPay/NetPay/BaseSalary point (§32). Those three are all money and are not
#: interchangeable; a date is not money; an identifier is not a quantity even
#: when it is stored as one. Naming the ROLE rather than the business term is
#: what makes this work in every domain: a supply chain has monetary and
#: quantity and temporal attributes exactly as a payroll does.
#:
#: Closed on purpose. An open list would drift into business terms within two
#: runs and stop being a classification at all.
SEMANTIC_ROLES = {
    "identifier",   # a key: employee_no, invoice_id, sku
    "monetary",     # an amount of money
    "quantity",     # a count or measure that is not money
    "rate",         # a ratio, percentage or per-unit figure
    "temporal",     # a date, timestamp or period
    "category",     # a code or enumerated classification
    "text",         # free text: names, descriptions, notes
    "boolean",      # a flag
    "geo",          # a place: country, region, coordinates
}


def _bind_attributes(raw: Any, profile: EstateProfile) -> tuple[list[dict[str, Any]], list[str]]:
    """Attributes whose column exists, with their role and any derivation.

    This is the mapping layer the reviewer calls the most important component
    (§21): business name on one side, physical column on the other, and — for
    the case that makes a semantic layer worth having — an optional `filter`,
    so *base salary lives in payslip_lines WHERE component = 'Base salary'* is
    expressible rather than being flattened into a column reference that lies.

    Returns ``(kept, dropped_names)``. Dropping is right for attributes and
    wrong for metrics (see `_unbound`): an attribute that maps to nothing is
    not a finding, it is a hallucinated field.
    """
    kept: list[dict[str, Any]] = []
    dropped: list[str] = []
    seen: set[str] = set()
    for a in raw or []:
        if not isinstance(a, dict):
            continue
        name = str(a.get("name") or "").strip()
        maps_to = str(a.get("maps_to") or a.get("column") or "").strip()
        if not name or name.lower() in seen:
            continue
        bound = _bind_columns([maps_to], profile)
        if not bound:
            dropped.append(name)
            continue
        proposed_role = str(a.get("semantic_role") or "").strip().lower()
        role, coerced = proposed_role, False
        if role not in SEMANTIC_ROLES:
            # Unclassified rather than guessed. A wrong role is worse than a
            # missing one — it is the wrong answer to "is this money?".
            #
            # The coercion is now RECORDED rather than silent. A money column
            # the model labelled `currency_amount` lands as plain `text` and
            # becomes invisible to anything that looks for money — and until
            # this flag existed there was no trace that a judgement had been
            # overruled, so the loss could not be reviewed or measured.
            role, coerced = "text", True
        seen.add(name.lower())
        filt = str(a.get("filter") or "").strip()

        # The physical identity, carried alongside the display string.
        #
        # `_bind_columns` already resolved the Table — and threw its id away,
        # keeping only `f"{t.qualified}.{column}"`, a key built from the
        # CONNECTION DISPLAY NAME. Renaming a connection silently orphaned
        # every mapping in the lake. The ids travel with the attribute so the
        # mapping row can be written against real foreign keys.
        ref = _split_ref(str(a.get("maps_to") or a.get("column") or "").strip())
        t = profile.table(ref[0]) if ref else None
        kept.append(
            {
                "name": name,
                "maps_to": bound[0],
                "semantic_role": role,
                "filter": filt or None,
                # Derivation is STATED, never inferred from the presence of a
                # filter: a filtered mapping may be a plain selection, and
                # calling it derived would misreport how the number is made.
                "is_derived": bool(a.get("is_derived")) or bool(filt),
                # Not rendered anywhere; consumed by the mapping writer. Kept
                # underscore-free because this dict is persisted verbatim into
                # frontmatter and a stray key there is read by humans.
                # ONLY what the profile genuinely holds. `Table` carries an
                # `id` (a real helix_discovered_objects row) and a name; it has
                # no connection_id and no schema, so the writer resolves those
                # from the object id rather than inventing fields here that
                # would silently be None against a NOT NULL column.
                "physical": (
                    {"object_id": str(t.id), "column_name": ref[1] if ref else None}
                    if (t is not None and getattr(t, "id", None) and ref) else None
                ),
                "role_coerced": coerced,
                "proposed_role": proposed_role or None,
            }
        )
    return kept, dropped


def _confidence(raw: Any) -> float | None:
    """A number in [0, 1], or nothing. Never a guess.

    Absent is a legitimate answer and is left absent: a default of 0.5 would be
    indistinguishable from a model that actually said 0.5, and a review queue
    sorted on invented numbers is worse than one that cannot sort.
    """
    try:
        f = float(raw)
    except (TypeError, ValueError):
        return None
    if f != f:  # NaN
        return None
    return max(0.0, min(1.0, f))


def _norm_ws(s: str) -> str:
    """Whitespace-insensitive, case-insensitive. The same normalisation
    `documents.verify_records` uses, so a quote that passes there passes here."""
    return re.sub(r"\s+", " ", s or "").strip().lower()


#: Trailing words that are prepositions rather than a named target. A verb
#: ending in one of these names no entity -- `held_by`, `works_under`.
_PREPOSITIONS = frozenset({
    "to", "in", "at", "on", "of", "by", "for", "from", "with", "into",
    "under", "over", "via", "as", "through", "against", "per", "within",
})


def _singular(word: str) -> str:
    """Crude, and deliberately so -- only enough to match `grades` to `grade`.

    A real stemmer would fold words that merely rhyme, and this decides whether
    a relationship is refused.
    """
    w = (word or "").strip().lower()
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"                      # companies -> company
    # `es` DROPS ONLY AFTER A SIBILANT. Applied blindly it turned "employees"
    # into "employe" while "employee" stayed itself, so the plural and the
    # singular of one word stopped matching -- which silently disabled every
    # rule built on this comparison.
    if w.endswith("es") and len(w) > 3 and (
            w[:-2].endswith(("s", "x", "z", "ch", "sh"))):
        return w[:-2]                            # boxes -> box
    if w.endswith("s") and not w.endswith("ss") and len(w) > 3:
        return w[:-1]                            # employees -> employee
    return w

def _break_cycles(
    relationships: list[dict], mutual: set[str], v: "Verified",
) -> list[dict]:
    """Drop the edge that closes a cycle on a directional verb.

    Per verb, because a cycle is only a contradiction within ONE relation:
    `A part_of B` and `B owned_by A` are two different claims and may both be
    true. Mixing verbs would report a cycle that says nothing.

    Self-loops are kept. `Department has_parent_department Department` is a
    self-referencing TYPE -- the ordinary shape of a hierarchy -- and says
    nothing about any instance owning itself.

    Symmetric verbs are exempt: `a same_as b` and `b same_as a` are the same
    statement, so every symmetric relation is a cycle by construction.
    """
    from collections import defaultdict

    adjacency: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    kept: list[dict] = []

    def reaches(graph: dict[str, set[str]], start: str, goal: str) -> bool:
        """Is `goal` already reachable from `start`? Iterative: a deep chain
        would otherwise recurse as far as the graph is long."""
        seen, stack = {start}, [start]
        while stack:
            for nxt in graph.get(stack.pop(), ()):  # noqa: PLR1702
                if nxt == goal:
                    return True
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        return False

    for r in relationships:
        verb = str(r.get("verb") or "").strip().lower()
        frm = str(r.get("from") or "").strip().lower()
        to = str(r.get("to") or "").strip().lower()
        if not (verb and frm and to) or verb in mutual or frm == to:
            kept.append(r)
            continue
        graph = adjacency[verb]
        # Adding from->to closes a cycle exactly when `from` is already
        # reachable from `to`.
        if reaches(graph, to, frm):
            v.rejected.append(
                Rejection(
                    f"{r.get('from')} {verb} {r.get('to')}",
                    f"closes a cycle on {verb!r}: {r.get('to')} already leads "
                    f"back to {r.get('from')}. A relation with a direction "
                    f"cannot return to where it started",
                )
            )
            continue
        graph[frm].add(to)
        kept.append(r)
    return kept


def _names_an_entity(note: str, entity: str) -> bool:
    """Does this free-text note refer to `entity`?

    Word-boundary matched on the singular, so "employees belong to departments"
    names both `Employee` and `Department`. Deliberately not a substring test:
    "grade" would otherwise match "upgraded" and constrain a verb by accident.
    """
    # THE HEAD NOUN, not every word. A description written for `Pay Grade`
    # says "grade"; one written for `Training Certification` says
    # "certification". Requiring every word refused
    # `Payslip has_grade Pay Grade` and
    # `Training Certification held_by Employee` -- both correct -- because the
    # qualifier was absent from the prose. English puts the head last.
    parts = [p for p in re.split(r"[^a-z]+", str(entity or "").lower()) if p]
    if not parts:
        return False
    head = _singular(parts[-1])
    if len(head) < 3:
        return False
    words = {_singular(w) for w in re.findall(r"[a-z]+", str(note or "").lower())}
    return head in words


def _names_the_same(entity: str, tail: str) -> bool:
    """Does `entity` name the noun `tail`?

    A QUALIFIER IN FRONT IS STILL THE SAME NOUN. `Pay Grade` is a grade, so
    `Payslip has_grade Pay Grade` is right and an equality test refused it --
    measured, as a false positive of the first draft of this rule. The suffix
    test keeps `Department` matching `belongs_to_department` while letting a
    qualified name through.
    """
    e = _singular((entity or "").strip().lower().replace(" ", "_"))
    t = _singular(tail)
    return bool(t) and (e == t or e.endswith("_" + t))



def _reject_rel(v: "Verified", frm: str, verb: str, to: str, why: str) -> None:
    v.rejected.append(Rejection(f"“{frm} {verb} {to}”", why))


def _evidence_key(r: dict) -> tuple:
    """What this relationship rests on, as a comparable value.

    Columns for a structural claim, the passage id for a documented one. The
    `why` text is deliberately excluded: it is the model's wording, it varies
    between runs, and including it would make every re-run's phrasing a new
    piece of evidence and defeat the whole check.
    """
    via = r.get("via")
    if isinstance(via, str):
        via = [via]
    return (
        str(r.get("evidence") or "domain").strip().lower(),
        tuple(sorted(str(x).strip().lower() for x in (via or []) if str(x).strip())),
    )


def _one_verb_per_evidence(
    relationships: list[dict], builtins: set[str], allowed: set[str], v: "Verified",
) -> list[dict]:
    """Collapse restatements: one (from, to, evidence) keeps one verb.

    WHICH VERB SURVIVES, in order, and every step is domain-neutral:

      1. A DOMAIN verb beats a BUILTIN. The builtins are the fallback
         vocabulary -- `part_of` fits anything and says almost nothing -- so
         when the model also reached for a specific verb, the specific one is
         the information.
      2. A verb the registry ALREADY SANCTIONS beats one being proposed. This
         is what stops the vocabulary growing a new synonym every build.
      3. Higher stated confidence.
      4. Alphabetical, so the outcome does not depend on the order the model
         happened to emit them in. Without this the graph changes shape between
         two runs that found exactly the same facts.

    Losers are RECORDED, not dropped silently: a collapse nobody can see is
    indistinguishable from a fact the engine never found.
    """
    groups: dict[tuple, list[dict]] = {}
    order: list[tuple] = []
    for r in relationships:
        frm = str(r.get("from") or "").strip().lower()
        to = str(r.get("to") or "").strip().lower()
        verb = str(r.get("verb") or "").strip().lower()
        if not (frm and to and verb):
            # Malformed; leave it for the main loop to reject with its reason.
            key = ("~raw", id(r))
        else:
            key = (frm, to) + _evidence_key(r)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(r)

    def rank(r: dict) -> tuple:
        verb = str(r.get("verb") or "").strip().lower()
        try:
            conf = float(r.get("confidence"))
        except (TypeError, ValueError):
            conf = 0.0
        return (
            verb in builtins,          # False (domain) sorts before True
            verb not in allowed,       # False (sanctioned) sorts first
            -conf,                     # higher confidence first
            verb,                      # deterministic
        )

    kept: list[dict] = []
    for key in order:
        candidates = groups[key]
        if len(candidates) == 1 or key[0] == "~raw":
            kept.extend(candidates)
            continue
        # NO EVIDENCE, NO CLAIM OF RESTATEMENT.
        #
        # The rule is "one piece of evidence supports one relationship". When
        # the shared key carries no evidence at all -- `domain` with nothing in
        # `via` -- there is nothing to say the two rest on the same thing, and
        # collapsing them is a guess about meaning wearing the rule's clothes.
        #
        # This became reachable when the collapse moved after verification:
        # `_bind_columns` drops columns it cannot resolve and demotes the
        # evidence to `domain`, so two relationships that cited DIFFERENT
        # unresolvable columns arrive here indistinguishable. `Person born_in
        # City` and `Person lives_in City` are two facts, and losing one of
        # them because neither column bound is the wrong trade.
        if not key[-1]:                       # the `via` tuple, empty
            kept.extend(candidates)
            continue
        winner, *losers = sorted(candidates, key=rank)
        kept.append(winner)
        for lose in losers:
            v.rejected.append(
                Rejection(
                    f"{lose.get('from')} {lose.get('verb')} {lose.get('to')}",
                    f"restates {winner.get('from')} {winner.get('verb')} "
                    f"{winner.get('to')} on the same evidence; one fact keeps "
                    f"one verb",
                )
            )
    return kept


def verify(
    profile: EstateProfile,
    *,
    entities: list[dict] | None = None,
    relationships: list[dict] | None = None,
    metrics: list[dict] | None = None,
    registry_gaps: list[dict] | None = None,
    allowed_verbs: set[str] | None = None,
    inverses: dict[str, str] | None = None,
    #: Verbs for which `a verb b` entails `b verb a`. Declared on the edge
    #: type; everything absent is asymmetric. See `engine.symmetric_verbs`.
    symmetric: set[str] | None = None,
    #: The platform's own verbs. They are the FALLBACK vocabulary, so when a
    #: domain verb and a builtin both claim one fact the domain verb wins.
    builtins: set[str] | None = None,
    #: RETIRED, and kept only so callers do not break. A rule that refused a
    #: relationship when the verb's registered DESCRIPTION did not name both
    #: endpoints was built here and removed after one run against real data.
    #:
    #: Descriptions are not reliable enough to reject on. Some are precise
    #: ("A certification is held by an employee"); others are whatever prose
    #: the minting build happened to emit -- `works_under` carries "The firm
    #: operates a hybrid model", so the rule read its subject as "hybrid model"
    #: and refused `Employee works_under Location`. It turned a bad description
    #: into lost facts, which is worse than the imprecision it was chasing.
    #:
    #: The verb NAME is still checked (`_names_the_same`), because a name is
    #: written by the engine to a fixed shape and a description is free text.
    verb_notes: dict[str, str] | None = None,
    #: Names that are legitimate relationship ENDPOINTS but must not be
    #: column-verified — document-derived entities, which are proved by a
    #: verbatim quote rather than by a column and therefore carry no
    #: `grounded_in`. Passing them through `entities` would get them rejected
    #: as "cites no column that exists"; leaving them out entirely got every
    #: relationship that named one dropped as an unresolvable endpoint, which
    #: is precisely `Grade determines Salary Band` — the statement no schema
    #: can make and the whole reason documents were given to this pass.
    extra_endpoints: list[str] | None = None,
) -> Verified:
    v = Verified()
    allowed = allowed_verbs or set()
    inverse_of = {k: str(x).strip().lower().replace(" ", "_")
                  for k, x in (inverses or {}).items() if x}
    mutual = {str(v).lower() for v in (symmetric or set())}
    modelled = list(profile.modelled)

    # ---- entities: must cite at least one real column ----------------------
    kept_names: dict[str, dict] = {}
    for e in entities or []:
        name = _canonical(str(e.get("name") or "").strip(), modelled)
        if not name:
            v.rejected.append(Rejection("(unnamed entity)", "no name"))
            continue
        bound = _bind_columns(e.get("grounded_in"), profile)
        if not bound:
            v.rejected.append(
                Rejection(
                    f"Entity “{name}”",
                    "cites no column that exists in the connected sources",
                )
            )
            continue
        if name.lower() in kept_names:
            continue
        attrs, dropped_attrs = _bind_attributes(e.get("attributes"), profile)
        if dropped_attrs:
            # Counted, not silent. An entity keeping six of nine attributes is
            # a usable entity; an entity that quietly lost three is a mapping
            # layer nobody can trust.
            v.rejected.append(
                Rejection(
                    f"Entity “{name}” attributes",
                    "map to columns that do not exist: " + ", ".join(dropped_attrs[:6]),
                )
            )
        rec = {
            "name": name,
            "definition": str(e.get("definition") or "").strip(),
            "grounded_in": bound,
            "aliases": [str(a) for a in (e.get("aliases") or [])][:6],
            # Which tables it spans — useful to the reviewer and cheap here.
            "tables": sorted({b.rsplit(".", 1)[0] for b in bound}),
            #: The mapping layer: business name -> physical column, with role.
            "attributes": attrs,
        }
        kept_names[name.lower()] = rec
        v.entities.append(rec)

    # ---- relationships: registry verb, resolvable ends, real evidence ------
    known = {n for n in kept_names} | {
        str(n).strip().lower() for n in (extra_endpoints or []) if str(n).strip()
    }
    known |= {t.lower() for t in (profile.existing.get(p, ("", ""))[0] for p in profile.existing) if t}

    seen_edges: set[tuple[str, str, str]] = set()
    # ---- one piece of evidence supports one relationship ------------------- #
    #
    # The reference graph said all four of these, between the same two entities:
    #
    #     Employee part_of              Department
    #     Employee belongs_to_department Department
    #     Employee staff_member_of      Department
    #     Employee works_under          Department
    #
    # and every one of them cited the SAME foreign key --
    # `employees.dept_code -> departments.dept_code`. One fact, four spellings.
    # No check saw it: each is a different verb, so the pair key below does not
    # match, and each is separately well-formed.
    #
    # The rule is about evidence, not meaning, which is what makes it work for
    # any domain: if two verbs rest on the same columns or the same quoted
    # sentence, they are one claim, and a graph that states it four ways is
    # four times as hard to query and no more true.
    #
    # NOT applied when the evidence differs. `Person born_in City` and
    # `Person lives_in City` are two facts about one pair, and they are
    # evidenced differently -- so they both survive, which is correct.
    for r in relationships or []:
        frm = _canonical(str(r.get("from") or "").strip(), modelled)
        to = _canonical(str(r.get("to") or "").strip(), modelled)
        verb = str(r.get("verb") or "").strip()
        label = f"{frm} {verb} {to}".strip()

        # A self-relation is legitimate exactly when the schema evidences it.
        #
        # Blanket-rejecting them was wrong, and wrong in a way that removed the
        # single most valuable structure in most estates: an organisation chart,
        # a department tree, a bill of materials, a chart of accounts and a
        # category hierarchy are all one entity related to itself through a
        # self-referencing foreign key. The reviewer's §6 turns on exactly this
        # — EXEC → TECH → ENG is `Department` pointing at `Department` — and the
        # engine was discarding it as a mistake.
        #
        # The discriminator is evidence, not shape. A model that has lost track
        # of which end it is describing emits `X part_of X` and cites nothing;
        # a real hierarchy cites the column that carries it. So: a self-relation
        # must bind at least one real column, and it is refused otherwise.
        if frm and to and frm.lower() == to.lower():
            if not _bind_columns(r.get("via"), profile):
                v.rejected.append(
                    Rejection(
                        label,
                        "relates a concept to itself and cites no column that carries it — "
                        "a self-relation needs the self-referencing key that evidences it",
                    )
                )
                continue

        # The same pair twice. Two FK columns to one table (agent_code_a and
        # agent_code_b both to `drugs`) legitimately produce two proposals of
        # one relationship; the graph wants it once.
        #
        # THE VERB IS STEMMED IN THE KEY, not used raw. Raw, this key is what
        # let one fact through twice: `located_in Department→Location` and
        # `is_located_in Department→Location` are two different tuples, so both
        # survived into the pack and both were written as edges. Folding the
        # orthographic variants means the first spelling wins and the second is
        # recognised as the restatement it is.
        from .predicates import verb_stem  # noqa: PLC0415  (cycle at import time)

        stem = verb_stem(verb)
        key = (frm.lower(), stem, to.lower())
        if key in seen_edges:
            continue

        # THE SAME FACT READ FROM THE OTHER END. `Payslip Line part_of Payslip`
        # and `Payslip contains_line Payslip Line` are one relationship; the
        # registry already carries the inverse reading on the edge type, so a
        # reversed restatement is a duplicate rather than a second fact. Six
        # such pairs reached the reference product's graph as twelve edges.
        #
        # Only collapsed when the registry AGREES the two verbs are inverses —
        # a bare reversal is not enough, because a genuinely different verb may
        # run the other way between the same two things.
        inv = inverse_of.get(verb)
        if inv and (to.lower(), verb_stem(inv), frm.lower()) in seen_edges:
            continue

        # THE SAME VERB, BOTH WAYS. Only one of these can be true:
        #
        #     Executive Committee          owned_by  Talent and Performance Council
        #     Talent and Performance Council  owned_by  Executive Committee
        #
        # and both reached the reference graph. The check above does not catch
        # it -- that one collapses two DIFFERENT verbs the registry registers as
        # each other's inverse, and this is one verb reversed, which is not an
        # inverse pair. Nor does the type system: `owned_by` is declared
        # Entity -> Entity and both ends are entities.
        #
        # Refused rather than collapsed, because unlike a restatement this is a
        # CONTRADICTION: keeping either one silently picks a winner, and which
        # one you get depends on the order the model happened to emit them.
        # The reviewer is told the pair exists and can assert the true direction.
        #
        # Symmetric verbs are exempt and are declared, not guessed --
        # `same_as`, `contradicts` and `duplicates` mean the same read either
        # way, and refusing their reverse would refuse the point of them.
        if verb not in mutual and (to.lower(), stem, frm.lower()) in seen_edges:
            _reject_rel(
                v, frm, verb, to,
                f"the reverse is already asserted: {to} {verb} {frm}. "
                f"{verb!r} is not declared symmetric, so at most one direction "
                f"can hold -- state the true one",
            )
            continue

        if verb not in allowed:
            # Not a judgement about the relationship — a judgement about the
            # vocabulary. Surfaced as a gap so the registry can grow on purpose.
            #
            # The relationship travels WITH the gap. Previously it was dropped
            # into `rejected` and the gap was reported alone, so a steward who
            # agreed the verb was needed got the verb and lost every fact that
            # needed it — they had to re-run the engine to recover work it had
            # already done. Carrying it here means accepting the predicate and
            # writing its relationships are one act, which is what the steward
            # thought they were agreeing to.
            v.registry_gaps.append(
                {
                    "wanted_verb": verb,
                    "from": frm,
                    "to": to,
                    "why": str(r.get("why") or "").strip() or "not a sanctioned edge type",
                    "inverse": str(r.get("inverse") or "").strip(),
                    "cardinality": str(r.get("cardinality") or "").strip(),
                    "relationship": {
                        "from": frm,
                        "verb": verb,
                        "to": to,
                        "evidence": str(r.get("evidence") or "domain").strip(),
                        "via": _bind_columns(r.get("via"), profile),
                        "why": str(r.get("why") or "").strip(),
                    },
                }
            )
            continue
        if frm.lower() not in known or to.lower() not in known:
            missing = [x for x in (frm, to) if x.lower() not in known]
            v.rejected.append(
                Rejection(label, f"endpoint(s) not among the verified entities: {', '.join(missing)}")
            )
            continue

        # A VERB THAT NAMES ITS TARGET MUST BE POINTED AT THAT TARGET.
        #
        # `belongs_to_department` was written from Absence Record to Employee,
        # and from Payslip to Employee. Its own description says "the plain
        # business meaning of the department code on employee records" -- it is
        # an Employee->Department verb, and the model reached for it as a
        # generic "belongs to" because the offered list is a list of names and
        # a name is easy to half-read.
        #
        # Nothing caught it. The registry declares the verb ["Entity"] ->
        # ["Entity"], which both ends satisfy, so the type system was content;
        # what was wrong was the MEANING, and the meaning is written in the
        # verb's own last word.
        #
        # Only fires when that word IS an entity in this model. `has_manager`
        # ends in a noun too, and `Employee has_manager Employee` is right --
        # there is no Manager entity, so no claim is being made about one.
        # `belongs_to_department` ends in a word that names a real entity, and
        # that is a claim: the target is a Department or the verb is the wrong
        # verb.
        tail = verb.rsplit("_", 1)[-1] if "_" in verb else ""
        if tail and tail not in _PREPOSITIONS:
            named = next((e for e in known if _names_the_same(e, tail)), None)
            if named is not None and not _names_the_same(to, tail):
                _reject_rel(
                    v, frm, verb, to,
                    f"the verb names {named!r} as its target and this points at "
                    f"{to!r}; use a verb that says what this relationship IS",
                )
                continue

        evidence = str(r.get("evidence") or "domain").strip()
        via = _bind_columns(r.get("via"), profile)
        quote = str(r.get("quote") or "").strip()

        # A DOCUMENT-EVIDENCED RELATIONSHIP IS HELD TO THE SAME STANDARD AS A
        # DOCUMENT-EVIDENCED RULE: the passage must exist and the sentence must
        # appear in it, verbatim. `documents.verify_records` has always checked
        # this for rules and terms; without the same check here, "the policy
        # says so" would be the one claim in this pipeline nobody verifies —
        # and it is the claim a model is most tempted to make.
        if evidence == "passage":
            pid = next((str(x) for x in (r.get("via") or []) if str(x).strip()), "")
            # Same repair as `documents.verify_records`: the quote is the
            # evidence and the id is a pointer to it. `Talent and Performance
            # Council owned_by Executive Committee` was refused here with a
            # correct quote and a mistyped id -- a governance edge stated word
            # for word in the source and holdable in no schema.
            passage = profile.cited(pid, quote)
            if passage is None:
                _reject_rel(v, frm, verb, to, "cites a passage that does not exist")
                continue
            if not quote or _norm_ws(quote) not in _norm_ws(passage.text):
                _reject_rel(v, frm, verb, to,
                            "the quote does not appear in the cited passage")
                continue
            via = [pid]
        elif evidence in ("foreign_key", "shared_column") and not via:
            # It claimed structural evidence and cited none that exists. Demote
            # rather than drop: the relationship may still be true of the
            # domain, but it must not claim the schema proves it.
            evidence = "domain"

        seen_edges.add(key)
        v.relationships.append(
            {
                "from": frm, "verb": verb, "to": to,
                "evidence": evidence, "via": via,
                "why": str(r.get("why") or "").strip(),
                # Clamped, not trusted. A model that returns 1.2 or "high" must
                # not put either in a numeric column that a review queue sorts on.
                **({"confidence": _confidence(r.get("confidence"))}
                   if _confidence(r.get("confidence")) is not None else {}),
                **({"quote": quote} if evidence == "passage" else {}),
            }
        )

    # ---- metrics: a contract, and an honest verdict on computability -------
    #
    # The old rule dropped any metric whose columns did not all resolve. That
    # threw away the single most useful thing this engine can tell a business,
    # which the reviewer's document puts squarely (§31): the compensation policy
    # mandates a gender pay gap figure, the employee table has no gender column,
    # and the right output is not silence and not a guess — it is
    #
    #     Gender Pay Gap · NOT COMPUTABLE · requires employees.gender
    #
    # That verdict is generic. A churn rate needs a cancellation date; a fill
    # rate needs a promised quantity; a first-response metric needs a ticket
    # timestamp. In every domain the same check applies, and in every domain the
    # missing column is worth naming.
    #
    # The floor stays: a metric that binds NOTHING is not a finding about the
    # estate, it is a metric about some other database, and it is dropped.
    for m in metrics or []:
        name = str(m.get("name") or "").strip()
        if not name:
            continue
        bound = _bind_columns(m.get("grounded_in"), profile)
        missing = _unbound(m.get("grounded_in"), profile) + _unbound(m.get("requires"), profile)
        if not bound:
            v.rejected.append(
                Rejection(f"Metric “{name}”", "cites no column that exists")
            )
            continue
        mtype = str(m.get("metric_type") or "simple").strip()
        if mtype == "ratio" and not (m.get("numerator") and m.get("denominator")):
            v.rejected.append(
                Rejection(f"Metric “{name}”", "declared a ratio without naming both halves")
            )
            continue
        # Dimensions are entities the metric can be cut by, so they are only
        # real if the entity is. Naming a dimension nothing models produces a
        # contract that promises a slice the product cannot serve.
        dims = [
            d for d in (str(x).strip() for x in (m.get("dimensions") or []))
            if d and d.lower() in known
        ]
        v.metrics.append(
            {
                "name": name,
                "means": str(m.get("means") or "").strip(),
                "metric_type": mtype,
                "numerator": m.get("numerator"),
                "denominator": m.get("denominator"),
                "grain": m.get("grain"),
                "unit": str(m.get("unit") or "").strip() or None,
                "dimensions": dims[:8],
                "grounded_in": bound,
                "measures": m.get("measures"),
                "computable": not missing,
                "missing": missing[:6],
            }
        )

    for g in registry_gaps or []:
        wanted = str(g.get("wanted_verb") or "").strip()
        # A "gap" for a verb the registry HAS is not a gap — it is the model
        # mis-filing a relationship it could have expressed. Reporting it would
        # send a steward to add an edge type that already exists, and would make
        # the genuine gaps harder to see among the noise.
        if not wanted or wanted in allowed:
            continue
        v.registry_gaps.append(
            {
                "wanted_verb": wanted,
                "from": g.get("from"), "to": g.get("to"),
                "why": str(g.get("why") or ""),
            }
        )

    # ---- no cycles on a verb that has a direction -------------------------- #
    #
    # The pairwise check above catches `A owned_by B` beside `B owned_by A`. It
    # cannot see the longer form:
    #
    #     A owned_by B,  B owned_by C,  C owned_by A
    #
    # which says the same impossible thing with a step in between, and which no
    # single edge in it looks wrong. A relation with a direction cannot come
    # back to where it started.
    #
    # Runs last, over what SURVIVED, so it judges the graph actually being
    # written rather than the proposals. The edge that CLOSES the cycle is the
    # one dropped: every edge in a cycle is equally implicated, so the choice is
    # arbitrary and is made deterministic by processing in the order verified.
    # Dropping the last one keeps the longest consistent chain, which is the
    # more useful half.
    # THE COLLAPSE RUNS ON SURVIVORS, NOT ON PROPOSALS.
    #
    # It used to run before the loop, and elected a winner that the per-edge
    # checks then threw out -- so all of these disappeared together:
    #
    #     Job Assignment assigned_to  Employee   collapsed into held_by
    #     Job Assignment derived_from Employee   collapsed into held_by
    #     Job Assignment held_by      Employee   then refused
    #
    # and the fact that a job assignment belongs to an employee was lost
    # entirely. Measured on seven pairs in one run. Choosing among edges that
    # have already passed every other gate cannot do that: the winner is
    # something the graph was going to keep anyway.
    v.relationships = _one_verb_per_evidence(
        v.relationships, builtins or set(), allowed, v)
    v.relationships = _break_cycles(v.relationships, mutual, v)

    # ---- an entity nothing connects to is reported, not hidden ------------- #
    #
    # `hybrid model`, `band` and `award` reached the reference model as
    # entities. None is a thing the business has instances of; each is a
    # fragment a sentence happened to contain, and each arrived connected to
    # nothing, because there is nothing true to connect it to.
    #
    # REPORTED, not dropped. A standalone entity is sometimes correct -- a
    # reference list nothing points at yet is still a real thing -- so refusing
    # it would delete work on a guess. What was wrong was that nobody could see
    # it: the prompt already asks the model to avoid islands and nothing ever
    # counted them, so the instruction was unenforced and unmeasured.
    linked = {str(r.get("from") or "").lower() for r in v.relationships}
    linked |= {str(r.get("to") or "").lower() for r in v.relationships}
    # `measures` is the field a VERIFIED metric carries; `entity` is what the
    # model proposes it as. Reading only one of them counted every
    # metric-backed entity as an island.
    linked |= {str(m.get("measures") or m.get("entity") or "").lower()
               for m in v.metrics}
    v.islands = sorted(
        str(e.get("name")) for e in v.entities
        if str(e.get("name") or "").lower() not in linked
    )

    return v

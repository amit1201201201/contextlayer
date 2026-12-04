"""A term that stands in a relation is a thing, not only a word.

THE DOCUMENT PROMPT ASKS FOR TWO KINDS THAT OVERLAP BY CONSTRUCTION:

    "entity"        a thing this business recognises that is NOT already
                    modelled ... which therefore has no table of its own
    "glossary_term" a term the text DEFINES

A well-written policy defines its vocabulary in a Definitions section. So
everything it names is "a term the text defines", the model files all of it as
glossary, and the entity list comes out empty.

Measured on a real two-document corpus: **3 entities and 16 glossary terms**,
and all 3 entities came from database tables. `Grade`, `Department`,
`Pay Period`, `Salary Band`, `Reporting Manager`, `Probation Period` — things
the business plainly recognises, each the subject or object of a stated
relationship — were words. Every question that needed one of them as an
endpoint had nothing to point at.

THE TEST IS BEHAVIOURAL, NOT LEXICAL. You can only stand in a relation if you
are a thing: `Grade determines Salary Band` makes both ends entities, and a
term nothing relates to stays a term. That needs no model call, invents no
vocabulary, and reuses evidence the relationship already carried — which is
why it is a rule rather than a list of words somebody has to maintain.

PROMOTED, NEVER MOVED. The glossary keeps its entry: the document really does
define the word, and a reader looking it up must still find it.
"""

from __future__ import annotations

import inspect

import pytest

pytestmark = pytest.mark.graph


def _promote(doc_kept, relationships, entities):
    """The promotion rule, applied the way `engine.synthesize` applies it.

    Mirrors the implementation rather than importing it, because the rule lives
    inside a 400-line function that needs a database, a model and a profile to
    call. `test_the_engine_still_applies_this_rule` keeps the two honest.
    """
    related = set()
    for rel in relationships:
        for end in (rel.get("from"), rel.get("to")):
            if str(end or "").strip():
                related.add(str(end).strip().lower())

    already = {str(e.get("name", "")).strip().lower() for e in entities}
    promoted = []
    for d in doc_kept:
        if d.get("kind") != "glossary_term":
            continue
        title = str(d.get("title") or "").strip()
        if not title or title.lower() in already or title.lower() not in related:
            continue
        already.add(title.lower())
        promoted.append(title)
    return promoted


def _term(title):
    return {"kind": "glossary_term", "title": title, "statement": f"what {title} means",
            "passage_id": "p1", "quote": "…", "document": "policy.docx"}


# --------------------------------------------------------------------------- #
# The rule
# --------------------------------------------------------------------------- #

def test_a_term_used_as_an_endpoint_becomes_an_entity():
    """The case that shipped broken."""
    promoted = _promote(
        doc_kept=[_term("Grade"), _term("Salary Band")],
        relationships=[{"from": "Grade", "verb": "determines", "to": "Salary Band"}],
        entities=[],
    )
    assert sorted(promoted) == ["Grade", "Salary Band"]


def test_a_term_that_relates_to_nothing_stays_a_term():
    """Promotion is earned by use, not granted to every defined word. A
    glossary that becomes the entity list is not a fix, it is the same failure
    pointing the other way."""
    promoted = _promote(
        doc_kept=[_term("Grade"), _term("Employment Type")],
        relationships=[{"from": "Grade", "verb": "determines", "to": "Salary Band"}],
        entities=[],
    )
    assert promoted == ["Grade"]
    assert "Employment Type" not in promoted


def test_a_term_the_schema_already_models_is_not_added_twice():
    """`Employee` is an entity from the table AND a term from the document.
    Promoting it again is how one concept becomes two rows — which is exactly
    what put `None.Employee ~ None.Employee` in front of a reviewer."""
    promoted = _promote(
        doc_kept=[_term("Employee")],
        relationships=[{"from": "Employee", "verb": "holds", "to": "Grade"}],
        entities=[{"name": "Employee", "definition": "from the employees table"}],
    )
    assert promoted == []


def test_the_match_ignores_case_and_surrounding_space():
    promoted = _promote(
        doc_kept=[_term("  Pay Period  ")],
        relationships=[{"from": "Payslip", "verb": "covers", "to": "pay period"}],
        entities=[],
    )
    assert promoted == ["Pay Period"]


def test_one_term_is_promoted_once_however_often_it_relates():
    promoted = _promote(
        doc_kept=[_term("Grade")],
        relationships=[
            {"from": "Employee", "verb": "holds", "to": "Grade"},
            {"from": "Grade", "verb": "determines", "to": "Salary Band"},
            {"from": "Grade", "verb": "sets", "to": "Basic Pay"},
        ],
        entities=[],
    )
    assert promoted == ["Grade"]


def test_nothing_is_promoted_when_there_are_no_relationships():
    """A run whose relationship pass failed must not silently produce an empty
    entity list AND no promotion — it should look exactly as it did."""
    assert _promote([_term("Grade"), _term("Salary Band")], [], []) == []


def test_other_kinds_are_never_promoted():
    """A business rule is not a thing, however often it is pointed at."""
    rule = {"kind": "business_rule", "title": "HR-R1", "statement": "…",
            "passage_id": "p1", "quote": "…", "document": "policy.docx"}
    metric = {"kind": "metric", "title": "Headcount", "statement": "…",
              "passage_id": "p1", "quote": "…", "document": "policy.docx"}
    promoted = _promote(
        doc_kept=[rule, metric],
        relationships=[{"from": "HR-R1", "verb": "governs", "to": "Headcount"}],
        entities=[],
    )
    assert promoted == []


# --------------------------------------------------------------------------- #
# The implementation applies it
# --------------------------------------------------------------------------- #

def test_the_promotion_runs_before_verification_not_after():
    """THE BUG THAT SHIPPED, and the only one that matters here.

    Placed after `verify`, the rule read the SURVIVING relationships for its
    endpoints — and the relationships that name a glossary term are exactly the
    ones verify has just thrown away:

        Proposed verb "has_grade"   endpoint(s) are not verified entities: Grade
        Proposed verb "belongs_to"  endpoint(s) are not verified entities: Department

    So it looked for its evidence downstream of the rule that destroys it,
    promoted nothing, and did so silently on every run. Reading the PROPOSALS
    instead breaks the circle: the term becomes an entity, and the relationship
    that named it then verifies rather than being rejected.
    """
    import re

    from app.graph.ontology_engine import engine

    src = inspect.getsource(engine.synthesize)
    promote = src.index("_proposed_rels = list(rel_raw.get")
    verify = src.index("v = verify_mod.verify(")
    assert promote < verify, (
        "the promotion runs after verification again — it will read survivors, "
        "and the relationships naming a glossary term are never survivors"
    )
    # And it must read the proposals, not `v`.
    window = src[promote:verify]
    assert "v.relationships" not in window, (
        "the promotion is reading verified relationships instead of proposed ones"
    )


def test_a_promoted_term_is_offered_to_verify_as_an_entity():
    """Promoting it in the pack is only half. Unless `verify` is also told it is
    an entity, the relationship that justified the promotion is still rejected
    for naming a non-entity — and the concept arrives connected to nothing."""
    from app.graph.ontology_engine import engine

    src = inspect.getsource(engine.synthesize)
    assert "proposed_entities.append(" in src, (
        "a promoted term is never added to the list verify checks endpoints against"
    )


def test_the_loop_does_not_iterate_the_list_it_appends_to():
    """`for d in doc_kept: ... doc_kept.append(...)` hands the loop its own new
    items. It happened not to spin here only because the appended copy fails the
    first condition — which is luck, not a design."""
    from app.graph.ontology_engine import engine

    src = inspect.getsource(engine.synthesize)
    assert "for d in list(doc_kept):" in src, (
        "the promotion iterates the list it appends to"
    )


def test_synthesize_narrates_through_say_and_never_calls_emit_directly():
    """A source-string test cannot catch a wrong CALL, and this is what that cost.

    The promotion narrated its result with

        emit and emit("entities", "...", pass_key=..., state=...)

    two positional arguments into a local narrator that takes one. Every test
    for the rule passed -- they read the source and the source was right -- and
    the build died at the exact moment the fix started working:

        TypeError: _pass_event() takes 1 positional argument but 2 were given

    `_say` exists to prevent both halves of that. It has the right signature and
    it swallows narration failures, because -- in its own words -- "a build must
    not fail because nobody could be told about it". Going around it gave up the
    guard as well as the shape.

    Checked with the AST rather than a substring: `emit(` appears in prose and
    in `_say`'s own body, and neither is a violation.
    """
    import ast
    import textwrap

    from app.graph.ontology_engine import engine

    tree = ast.parse(textwrap.dedent(inspect.getsource(engine.synthesize)))
    offenders: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        if isinstance(fn, ast.Name) and fn.id == "emit":
            # `_say` is allowed to call it -- that is its job. Everything else
            # in `synthesize` must go through `_say`.
            offenders.append(node.lineno)

    # One legal call: the one inside `_say`.
    assert len(offenders) <= 1, (
        f"synthesize calls emit() directly at line(s) {offenders} — narrate "
        f"through _say, which has the right signature and cannot fail a build"
    )


def test_the_engine_still_applies_this_rule():
    """The helper above mirrors `synthesize`. If the engine stops promoting, the
    unit tests keep passing and the product regresses silently — so the source
    is asserted too."""
    from app.graph.ontology_engine import engine

    src = inspect.getsource(engine.synthesize)
    assert 'd.get("kind") != "glossary_term"' in src, (
        "the promotion no longer looks at glossary terms"
    )
    assert '{**d, "kind": "entity"}' in src, (
        "a promoted term is no longer copied into the entity list"
    )
    # Copied, not moved: the glossary entry must survive.
    assert "doc_kept.append(" in src, (
        "the term is being converted rather than copied — the glossary loses it"
    )

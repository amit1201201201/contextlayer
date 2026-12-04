"""**The single most important test in the platform.**

The invariant: a governing rule attached to a concept in play is *always* in the
context, and is never ranked out for looking dissimilar to the question.

Every fixture pair below is chosen so the rule and the question share
essentially **no vocabulary**:

    question: "Can we hold this month's run while finance reconciles?"
    rule:     "Payroll runs may not be paused without approval"

*hold / run / reconciles* versus *paused / approval / Payroll Controller*.
Similarity search drops that rule every time, and the answer is then confidently
wrong — which is worse than no answer, because nothing signals the omission.

Three assertions per pair, and the third is the one that makes the test mean
something:

1. the rule is present in the package;
2. its ``inclusion_reason`` is ``constraint_completeness`` — it arrived by
   attachment, not by scoring;
3. **its similarity rank is worse than the seed cut** — proving ranking *would*
   have dropped it.

Without assertion 3 the test passes trivially whenever the ranker happens to
score the rule well, and stops testing anything the day the ranker improves.

The negative control matters as much: with attachment disabled, most of these
rules must **disappear**. If the control passes too, the test is not testing
attachment — it is testing that the ranker is good, which is a different claim.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text as sqltext

from app.db.session import Principal, request_session
from app.graph import api as graph_api
from app.graph.asof import TemporalCoordinate
from app.retrieval import pipeline
from app.retrieval.seed import LexicalSeeder
from tests.fixtures import hr_lake

pytestmark = pytest.mark.requires_db

ORG_ID = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000001")
LAKE_ID = uuid.UUID("aaaaaaaa-2222-4000-8000-000000000001")
STEWARD_ID = uuid.UUID("aaaaaaaa-3333-4000-8000-000000000001")


@pytest.fixture
def scoped(app_engine):
    principal = Principal(
        user_id=STEWARD_ID, org_id=ORG_ID, scope_paths=("org_a", "org_a.hr")
    )
    with request_session(principal) as s:
        yield s


@pytest.fixture(autouse=True)
def _require_seeded_lake(scoped):
    n = scoped.session.execute(
        sqltext(
            "SELECT count(*) FROM helix_concepts "
            "WHERE lake_id = :l AND recorded_to IS NULL"
        ),
        {"l": LAKE_ID},
    ).scalar_one()
    if not n:
        pytest.skip("HR fixture not seeded — run scripts/seed_lake.py")


def _paths_in(package) -> set[str]:
    return {item.node.path for item in package.items}


@pytest.mark.parametrize(
    "pair", hr_lake.CONSTRAINT_COMPLETENESS_PAIRS,
    ids=[p["must_include"].split("/")[-1] for p in hr_lake.CONSTRAINT_COMPLETENESS_PAIRS],
)
def test_attached_rule_is_always_in_context(scoped, pair) -> None:
    result = pipeline.retrieve(
        scoped, question=pair["question"], lake_id=LAKE_ID, depth=2
    )

    paths = _paths_in(result.package)
    assert pair["must_include"] in paths, (
        f"The governing rule {pair['must_include']!r} is missing from the context "
        f"for {pair['question']!r}.\n{pair['why']}\n"
        f"Present: {sorted(paths)}"
    )

    item = next(i for i in result.package.items if i.node.path == pair["must_include"])
    assert item.is_pinned, (
        "The rule is present but not pinned — it arrived by ranking, which means "
        "a different question or a retuned ranker would drop it."
    )
    assert item.inclusion_reason == "constraint_completeness"


@pytest.mark.parametrize(
    "pair", hr_lake.CONSTRAINT_COMPLETENESS_PAIRS,
    ids=[p["must_include"].split("/")[-1] for p in hr_lake.CONSTRAINT_COMPLETENESS_PAIRS],
)
def test_ranking_alone_would_have_dropped_the_rule(scoped, pair) -> None:
    """Assertion 3 — the one that stops this test being trivial.

    Run the seeder *alone*, with no attachment. The rule must not be in the top
    seeds; if it were, attachment would not be doing any work and the invariant
    would be unproven regardless of how green the first test is.
    """
    seeder = LexicalSeeder()
    seeds = seeder.seed(
        scoped, query=pair["question"], lake_id=LAKE_ID,
        coord=TemporalCoordinate.live(), limit=50,
    )

    target = scoped.session.execute(
        sqltext(
            "SELECT id FROM helix_concepts WHERE lake_id = :l AND path = :p "
            "AND recorded_to IS NULL"
        ),
        {"l": LAKE_ID, "p": pair["must_include"]},
    ).scalar_one_or_none()
    assert target is not None, f"fixture concept {pair['must_include']} is missing"

    seeded_ids = [s.concept_id for s in seeds]
    rank = seeded_ids.index(target) + 1 if target in seeded_ids else None

    assert rank is None or rank > 8, (
        f"{pair['must_include']!r} was seeded at rank {rank} for "
        f"{pair['question']!r}. Similarity found it, so this pair no longer "
        "demonstrates the invariant — replace it with a genuinely orthogonal one."
    )


def test_negative_control_rules_disappear_without_attachment(scoped) -> None:
    """**The control.** Without attachment, the rules must go missing.

    If this passes as well as the positive test, the suite proves the ranker is
    good rather than that attachment works — and the day the ranker changes,
    both would fail together with no way to tell which claim broke.
    """
    missing = 0
    for pair in hr_lake.CONSTRAINT_COMPLETENESS_PAIRS:
        seeder = LexicalSeeder()
        seeds = seeder.seed(
            scoped, query=pair["question"], lake_id=LAKE_ID,
            coord=TemporalCoordinate.live(), limit=8,
        )
        neighborhood = graph_api.neighborhood(
            scoped, lake_id=LAKE_ID, seeds=[s.concept_id for s in seeds], depth=2,
        )
        # Deliberately NOT calling always_include(): this is the "attachment
        # disabled" arm.
        if pair["must_include"] not in {n.path for n in neighborhood.nodes}:
            missing += 1

    total = len(hr_lake.CONSTRAINT_COMPLETENESS_PAIRS)
    assert missing >= max(1, total - 1), (
        f"Only {missing}/{total} rules went missing with attachment disabled. "
        "The walk is finding them anyway, so this suite is not exercising "
        "constraint completeness."
    )


def test_pinned_survives_a_hostile_token_budget(scoped) -> None:
    """Under budget pressure, prose is trimmed and the rule survives.

    The trimming loop iterates ``rankable`` only, so this is structural rather
    than a matter of ordering luck.
    """
    pair = hr_lake.CONSTRAINT_COMPLETENESS_PAIRS[0]

    full = pipeline.retrieve(scoped, question=pair["question"], lake_id=LAKE_ID, depth=2)
    pinned_tokens = sum(i.estimated_tokens() for i in full.package.items if i.is_pinned)
    assert pinned_tokens > 0, "nothing was pinned, so this test proves nothing"

    # Just enough for the mandatory set and almost nothing else, computed from
    # the fixture rather than hardcoded -- a fixed budget silently stops
    # exercising trimming the moment the fixture grows or shrinks.
    squeezed = pipeline.retrieve(
        scoped, question=pair["question"], lake_id=LAKE_ID, depth=2,
        token_budget=pinned_tokens + 5,
    )

    assert pair["must_include"] in _paths_in(squeezed.package), (
        "The governing rule was trimmed under budget pressure. The trimmer must "
        "be structurally incapable of reaching a pinned item."
    )
    assert squeezed.package.truncated, "expected trimming at this budget"
    assert len(squeezed.package.items) < len(full.package.items), (
        "nothing was actually dropped, so the trimmer was not exercised"
    )


def test_over_budget_pinned_set_refuses_rather_than_trims(scoped) -> None:
    """If the mandatory set alone exceeds budget: **422, never a partial package.**

    A failed answer is recoverable. A confidently ungoverned one is not.
    """
    from app.errors import HelixError

    pair = hr_lake.CONSTRAINT_COMPLETENESS_PAIRS[0]
    with pytest.raises(HelixError) as excinfo:
        pipeline.retrieve(
            scoped, question=pair["question"], lake_id=LAKE_ID, depth=2,
            token_budget=5,
        )
    assert "context_budget_exceeded" in excinfo.value.code
    assert excinfo.value.status == 422
    # The refusal LISTS what could not fit, so the caller can act on it.
    assert excinfo.value.details.get("pinned_concepts")


def test_no_flag_can_disable_the_invariant() -> None:
    """The env var that could switch this off **is not created**.

    A configurable invariant is not an invariant; it is a default. This greps
    the retrieval package for the shape of such a switch.
    """
    import re
    from pathlib import Path

    retrieval = Path(__file__).resolve().parents[2] / "app" / "retrieval"
    suspicious = re.compile(
        r"(getenv|environ)\s*[\(\[]\s*['\"][A-Z_]*"
        r"(CONSTRAINT|COMPLETENESS|PINNED|MANDATORY|SKIP_RULES)",
        re.IGNORECASE,
    )
    for path in retrieval.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert not suspicious.search(text), (
            f"{path.name} reads an environment variable that could disable "
            "constraint completeness. No such switch may exist."
        )


def test_anti_definitions_travel_with_their_concept(scoped) -> None:
    """``not:`` is never ranked out separately.

    *"Attrition is not turnover"* is exactly the correction a model needs and
    exactly what similarity search discards, because the two words are close in
    every embedding space.
    """
    result = pipeline.retrieve(
        scoped, question="what is our attrition rate", lake_id=LAKE_ID, depth=2
    )
    attrition = next(
        (i for i in result.package.items if i.node.path == "glossary/attrition"), None
    )
    if attrition is None:
        pytest.skip("attrition glossary term not seeded into this run")

    assert "NOT" in attrition.body and "turnover" in attrition.body.lower(), (
        "The anti-definition did not travel with its concept. It must render "
        "ABOVE the definition, because a reader who has absorbed the wrong "
        "definition is harder to correct than one who sees the correction first."
    )

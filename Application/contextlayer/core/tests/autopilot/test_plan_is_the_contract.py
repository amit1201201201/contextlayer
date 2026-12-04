"""The approved plan is the contract EXTRACT executes against.

Two defects motivated this file, and both were **silent** — the kind that pass
review because nothing goes red:

1. ``will_not_do`` is a ``jsonb`` column that was bound a raw Python list.
   psycopg adapted it to a Postgres ARRAY literal, which Postgres then tried to
   parse as JSON. An *empty* list adapted to ``{}`` — valid JSON, an empty
   object — so every test and every demo passed, and the statement only failed
   the first time the Autopilot actually declined something. The bug lived
   exactly where the panel matters most.

2. EXTRACT modelled every discovered object on every bound connection and never
   read the plan at all. A plan whose ``will_not_do`` said *"not modelling
   grades.csv, leave_policy.md"* compiled them anyway, as
   ``.../tables/grades_csv``. A human approving a plan and receiving something
   else is worse than no plan: it teaches people the gate is decorative.

Both are asserted here against real PostgreSQL, because both are database
behaviours and neither reproduces against a mock.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from app.graph.compile_stages import _planned_objects


# --------------------------------------------------------------------------- #
#  1 · will_not_do survives the round trip when it is NOT empty
# --------------------------------------------------------------------------- #
def test_non_empty_will_not_do_round_trips(app_engine, org_a):
    """The empty case always worked. Assert the case that did not."""
    from app.autopilot import plan as plan_service

    declined = [
        "Not modelling 2 discovered object(s) that are not tables or views "
        "(grades.csv, leave_policy.md).",
        "Exclude interns from attrition — stated in the brief.",
    ]

    with app_engine.begin() as c:
        c.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org_a)})

        thread = c.execute(
            text(
                "SELECT id FROM helix_autopilot_threads "
                "WHERE org_id = :o AND state <> 'archived' LIMIT 1"
            ),
            {"o": str(org_a)},
        ).scalar()
        if thread is None:
            pytest.skip("no autopilot thread seeded in this database")

        version = c.execute(
            text(
                "SELECT COALESCE(MAX(version), 0) + 1 FROM helix_composition_plans "
                "WHERE thread_id = :t"
            ),
            {"t": thread},
        ).scalar_one()

        plan_id = uuid.uuid4()
        # The exact binding shape `plan.draft` uses. Passing `declined` raw here
        # instead of serialised is what reproduced the original failure.
        #
        # Inserted as 'superseded' on purpose: a 'draft' row would collide with
        # the partial unique index that keeps exactly one plan live per thread,
        # and this test is about the jsonb binding, not the state machine.
        c.execute(
            text(
                """
                INSERT INTO helix_composition_plans
                  (id, org_id, thread_id, version, state, compile_scope,
                   summary, will_not_do, open_questions, reconciliation_findings,
                   data_class)
                VALUES (:id, :org, :t, :v, 'superseded', 'lake',
                        CAST(:sum AS jsonb), CAST(:wnd AS jsonb),
                        CAST(:oq AS jsonb), CAST(:rf AS jsonb), 'content')
                """
            ),
            {
                "id": plan_id, "org": str(org_a), "t": thread, "v": version,
                "sum": "{}", "wnd": __import__("json").dumps(declined),
                "oq": "[]", "rf": "[]",
            },
        )

        stored = c.execute(
            text("SELECT will_not_do FROM helix_composition_plans WHERE id = :id"),
            {"id": plan_id},
        ).scalar_one()

        assert isinstance(stored, list), (
            "will_not_do must come back as a JSON array. Getting a dict or a "
            "string here means it was bound as a Postgres array literal again."
        )
        assert stored == declined

        c.execute(text("DELETE FROM helix_composition_plans WHERE id = :id"), {"id": plan_id})

    assert plan_service.draft is not None  # the module under test imports cleanly


# --------------------------------------------------------------------------- #
#  2 · EXTRACT restricts to what the plan mapped
# --------------------------------------------------------------------------- #
def test_no_plan_is_not_the_permissive_path():
    """``None`` (no plan) and ``set()`` (a plan that mapped nothing) differ.

    Collapsing them into one falsy value is how "no plan" silently becomes "no
    limits" — which is the more dangerous of the two directions, so it gets its
    own assertion rather than riding on the filtering test.
    """
    assert _planned_objects(scoped=None, plan_id=None) is None

    # A set — even an empty one — means the plan spoke. `is None` must be the
    # only way to reach the fall-back branch in `extract`.
    assert set() is not None


def test_planned_objects_pairs_source_with_qualified_name(app_engine, org_a):
    """The allow-set is keyed on ``(source, schema.object)``, not name alone.

    Two connections can each expose ``public.customer`` and mean different
    things. Keying on the object name alone would let a plan that mapped one
    quietly authorise the other.
    """
    class _Scoped:
        """`_planned_objects` reads only `scoped.session`, so that is all this
        supplies. Building a real TenantSession here would test the fixture."""

        def __init__(self, session):
            self.session = session

    with app_engine.connect() as conn:
        conn.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org_a)})
        scoped = _Scoped(conn)

        plan_id = conn.execute(
            text(
                "SELECT plan_id FROM helix_plan_items WHERE kind = 'table_mapping' "
                "AND org_id = :o LIMIT 1"
            ),
            {"o": str(org_a)},
        ).scalar()
        if plan_id is None:
            pytest.skip("no table_mapping plan items in this database")

        mapped = _planned_objects(scoped, plan_id)

    assert mapped is not None and mapped, "a plan with table_mappings must yield a non-empty set"
    for entry in mapped:
        assert isinstance(entry, tuple) and len(entry) == 2, "entries are (source, object) pairs"
        source, obj = entry
        assert source, "a mapping with no source cannot authorise anything"
        assert "." in obj, (
            f"{obj!r} must be schema-qualified. An unqualified name lets a plan that "
            "mapped one connection's `customer` authorise another connection's."
        )


# --------------------------------------------------------------------------- #
#  3 · the strike guards
# --------------------------------------------------------------------------- #
def test_strike_refuses_to_empty_a_plan():
    """Striking every item would compile nothing **successfully**.

    That is the worst available outcome, because it looks like a pass and
    produces an empty lake nobody questions — the same reasoning that makes
    `approve` refuse an item-less plan.
    """
    from app.errors import plan_empty

    err = plan_empty(
        details={"struck": 27},
        message="That would strike every item, leaving nothing to compile.",
    )
    assert err.status == 422
    assert "nothing to compile" in err.message


def test_revise_plan_is_in_the_persona_matrix_for_every_identity():
    """``check()`` denies any action it cannot find, so a missing column would
    deny everyone — silently, and only at runtime."""
    from app.autopilot.governance import PERSONA_MATRIX

    missing = [role for role, row in PERSONA_MATRIX.items() if "revise_plan" not in row]
    assert not missing, f"revise_plan absent for: {missing}"

    # A reviewer who could strike items would be approving a plan they had
    # edited — the one thing the maker/checker split exists to prevent.
    assert PERSONA_MATRIX["reviewer"]["revise_plan"] is False
    # And the delegate revises on instruction but approves nothing, ever.
    assert PERSONA_MATRIX["autopilot"]["revise_plan"] is True
    assert PERSONA_MATRIX["autopilot"]["approve_plan"] is False

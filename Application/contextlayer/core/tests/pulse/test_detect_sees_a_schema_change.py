"""A structural change must be visible to detection.

`helix_change_events.observed_at` is when a change happened AT THE SOURCE. A
schema diff has no such moment — re-discovery compares two catalogues and can
only say when it looked — so every `schema_change` row carries a NULL
`observed_at` and a real `captured_at`. In this estate that is 78 rows out of 78.

`detect()` filtered and ordered on `observed_at`, which made it blind to every
structural change: the one class that earns a full rebuild. It was found by
adding a table to a live source, pressing Refresh now, and being told

    no_changes — nothing has moved under this product since the last run

while the `object_added` event sat in the table two lines away. Nothing failed.
The run was fast, confident and wrong, and a schema change would never have
rebuilt anything.

These run against real PostgreSQL: the defect was in SQL, and a fixture that
returned rows from a list would have passed either way.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text as T

from app.pulse import product as pulse_product


@pytest.fixture()
def a_connection(scoped_session):
    # `helix_connections` carries `workspace_id`, not `lake_id` — the lake is
    # on the EVENT, because one connection can feed several lakes.
    #
    # BOTH filtered by `helix_current_org()` explicitly, because this database
    # runs the suite as a superuser and superusers BYPASS row-level security.
    # Without it the fixture picks whichever org sorts first and the composite
    # foreign key `(org_id, connection_id)` refuses the insert.
    row = scoped_session.session.execute(
        T("SELECT id FROM helix_connections"
          " WHERE connector_kind = 'postgres' AND org_id = helix_current_org()"
          " LIMIT 1")
    ).mappings().first()
    lake = scoped_session.session.execute(
        T("SELECT id FROM helix_lakes WHERE org_id = helix_current_org() LIMIT 1")
    ).scalar()
    if row is None or lake is None:
        pytest.skip("No postgres connection or lake in this database.")
    return {"id": row["id"], "lake_id": lake}


def _event(scoped, *, connection, kind, entity, observed, captured):
    scoped.session.execute(
        T(
            """
            INSERT INTO helix_change_events
                (org_id, connection_id, lake_id, kind, entity, op,
                 observed_at, captured_at, idempotency_key, capture_tier)
            VALUES (helix_current_org(), :c, :l, :kind, :entity, 'object_added',
                    CAST(:observed AS timestamptz), CAST(:captured AS timestamptz),
                    :key, 'T4')
            """
        ),
        {"c": connection["id"], "l": connection["lake_id"], "kind": kind,
         "entity": entity, "observed": observed, "captured": captured,
         "key": str(uuid.uuid4())},
    )


def test_a_schema_change_with_no_source_time_is_still_detected(
    scoped_session, a_connection,
):
    """THE DEFECT, exactly as it occurred: `observed_at` NULL, `captured_at` set."""
    since = datetime.now(timezone.utc) - timedelta(minutes=10)
    _event(scoped_session, connection=a_connection, kind="schema_change",
           entity="training_certifications", observed=None,
           captured=datetime.now(timezone.utc))

    out = pulse_product.detect(
        scoped_session, lake_id=a_connection["lake_id"], product_id=uuid.uuid4(),
        connection_ids=[a_connection["id"]], since=since,
    )
    # By ENTITY, not by count. `detect` also reports a source bound to the
    # product but never compiled as structural, and this fixture's product id is
    # a fresh uuid — so the count legitimately includes that too. Asserting the
    # bare number made this test fail on a signal it was never about.
    seen = {e["entity"]: e for e in out["structural"]}
    assert "training_certifications" in seen, (
        "a schema change with no source timestamp was invisible to detection, "
        f"so nothing would ever rebuild for one; saw {sorted(seen)}"
    )
    assert seen["training_certifications"]["seen_at"], (
        "the event carries no time at all"
    )


def test_a_row_change_with_both_times_still_uses_the_source_time(
    scoped_session, a_connection,
):
    """The fallback must not become the rule.

    Row capture DOES know when a row moved, and that is the better answer —
    it is the time the change happened rather than the time a poll noticed.
    """
    now = datetime.now(timezone.utc)
    _event(scoped_session, connection=a_connection, kind="row_change",
           entity="public.employees", observed=now - timedelta(minutes=1),
           captured=now)

    out = pulse_product.detect(
        scoped_session, lake_id=a_connection["lake_id"], product_id=uuid.uuid4(),
        connection_ids=[a_connection["id"]],
        since=now - timedelta(minutes=10),
    )
    assert out["counts"]["row_level"] == 1
    seen = datetime.fromisoformat(out["row_level"][0]["seen_at"])
    assert abs((seen - (now - timedelta(minutes=1))).total_seconds()) < 2, (
        "the source's own timestamp was discarded in favour of the poll's"
    )


def test_the_watermark_still_excludes_what_was_already_answered(
    scoped_session, a_connection,
):
    """The widening must not turn into 'everything is always new'.

    A watermark that stopped excluding old events would make every run a full
    rebuild, which is the expensive failure this module exists to avoid.
    """
    now = datetime.now(timezone.utc)
    _event(scoped_session, connection=a_connection, kind="schema_change",
           entity="answered_already", observed=None,
           captured=now - timedelta(hours=2))

    out = pulse_product.detect(
        scoped_session, lake_id=a_connection["lake_id"], product_id=uuid.uuid4(),
        connection_ids=[a_connection["id"]], since=now - timedelta(minutes=5),
    )
    entities = [e["entity"] for e in out["structural"]]
    assert "answered_already" not in entities, (
        "an event older than the watermark was reported as new"
    )


def test_a_dead_lettered_event_is_not_a_change(scoped_session, a_connection):
    """It could not be processed. Counting it would plan a rebuild against
    something nobody can read."""
    now = datetime.now(timezone.utc)
    scoped_session.session.execute(
        T(
            """
            INSERT INTO helix_change_events
                (org_id, connection_id, lake_id, kind, entity, op,
                 captured_at, dead_lettered_at, idempotency_key, capture_tier)
            VALUES (helix_current_org(), :c, :l, 'schema_change', 'poisoned',
                    'object_added', now(), now(), :key, 'T4')
            """
        ),
        {"c": a_connection["id"], "l": a_connection["lake_id"],
         "key": str(uuid.uuid4())},
    )
    out = pulse_product.detect(
        scoped_session, lake_id=a_connection["lake_id"], product_id=uuid.uuid4(),
        connection_ids=[a_connection["id"]], since=now - timedelta(minutes=5),
    )
    assert "poisoned" not in [e["entity"] for e in out["structural"]]

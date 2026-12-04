"""The trend Atlas said it could not draw.

`helix_quality_snapshots` shipped with a unique key, a scope vocabulary and a
`denominator` column commented *"never a rate without its n"* — and no writer.
So the scorecard's own response body reported, accurately and for a long time,
that no trend was available because the deployment had no snapshot table. The
table was there; nothing filled it.

The properties worth holding are all about honesty over time: history is
recorded rather than recomputed, a re-run does not invent a second point, and a
percentage never appears without the count behind it.
"""
from __future__ import annotations

import datetime as dt
import uuid

import pytest
from sqlalchemy import text

from app.quality import scorecard, snapshot


class _Scoped:
    def __init__(self, session, org_id):
        self.session = session
        self.org_id = org_id


@pytest.fixture
def lake(owner_engine, org_a):
    """A product layer with two concepts — one described, one not."""
    ids = {k: uuid.uuid4() for k in ("lake", "prod", "good", "bare")}
    conn = owner_engine.connect()
    tx = conn.begin()
    conn.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org_a)})

    ws = conn.execute(text(
        "SELECT workspace_id FROM helix_lakes WHERE org_id = :o LIMIT 1"),
        {"o": org_a}).scalar()
    if ws is None:
        tx.rollback(); conn.close()
        pytest.skip("no workspace in this org")

    tag = ids["lake"].hex[:8]
    conn.execute(text(
        "INSERT INTO helix_lakes (id, org_id, workspace_id, key, name, scope_path) "
        "VALUES (:i, :o, :w, :k, 'snapshot fixture', :p)"),
        {"i": ids["lake"], "o": org_a, "w": ws, "k": f"snap-{tag}", "p": f"snap_{tag}"})
    conn.execute(text(
        "INSERT INTO helix_context_products (id, org_id, workspace_id, lake_id, key, name) "
        "VALUES (:i, :o, :w, :l, :k, 'Snapshot Product')"),
        {"i": ids["prod"], "o": org_a, "w": ws, "l": ids["lake"], "k": f"snapprod-{tag}"})

    nt = conn.execute(text(
        "SELECT id FROM helix_node_type_registry WHERE key = 'Entity'")).scalar()
    for key, desc in (("good", "A described concept, long enough to count."), ("bare", None)):
        conn.execute(text(
            "INSERT INTO helix_concepts (id, org_id, lake_id, product_id, path, title, "
            "  description, node_type_id, lifecycle) "
            "VALUES (:i, :o, :l, :p, :path, :t, :d, :nt, 'active')"),
            {"i": ids[key], "o": org_a, "l": ids["lake"], "p": ids["prod"],
             "path": f"t/{key}-{tag}", "t": key, "d": desc, "nt": nt})

    yield ids, _Scoped(conn, org_a)
    tx.rollback()
    conn.close()


def test_a_snapshot_records_what_the_scorecard_actually_said(lake):
    """One computation, so the point and the number cannot disagree."""
    ids, scoped = lake
    card = scorecard.scorecard_for(scoped, lake_id=ids["lake"], product_id=ids["prod"])
    described = next(m for m in card["metrics"] if m["key"] == "described")

    snapshot.capture(scoped, lake_id=ids["lake"], product_id=ids["prod"])
    points = snapshot.trend(
        scoped, lake_id=ids["lake"], product_id=ids["prod"], metric="described")

    assert len(points) == 1
    assert points[0]["pct"] == described["pct"]


def test_a_rate_never_appears_without_its_denominator(lake):
    """`denominator` carries the comment "never a rate without its n" — because
    50% of four concepts and 50% of four hundred are not the same claim, and a
    chart cannot tell them apart on its own."""
    ids, scoped = lake
    snapshot.capture(scoped, lake_id=ids["lake"], product_id=ids["prod"])
    for p in snapshot.trend(scoped, lake_id=ids["lake"], product_id=ids["prod"]):
        assert p["denominator"] == 2, p


def test_capturing_twice_in_one_day_updates_rather_than_duplicating(lake):
    """The unique key ends in a DATE.

    Without the upsert, a worker retrying after a transient failure turns one
    day into several points and the chart grows spikes that are entirely
    artefacts of the retry.
    """
    ids, scoped = lake
    snapshot.capture(scoped, lake_id=ids["lake"], product_id=ids["prod"])
    first = len(snapshot.trend(scoped, lake_id=ids["lake"], product_id=ids["prod"]))
    snapshot.capture(scoped, lake_id=ids["lake"], product_id=ids["prod"])
    assert len(snapshot.trend(scoped, lake_id=ids["lake"], product_id=ids["prod"])) == first


def test_the_second_capture_reflects_the_new_value(lake):
    """Updating must actually update — otherwise the day's point is frozen at
    whatever the first run of the day happened to see."""
    ids, scoped = lake
    snapshot.capture(scoped, lake_id=ids["lake"], product_id=ids["prod"])
    before = snapshot.trend(
        scoped, lake_id=ids["lake"], product_id=ids["prod"], metric="described")[0]["pct"]

    scoped.session.execute(text(
        "UPDATE helix_concepts SET description = 'Now it has one, and it is long enough.' "
        " WHERE id = :i"), {"i": ids["bare"]})
    snapshot.capture(scoped, lake_id=ids["lake"], product_id=ids["prod"])
    after = snapshot.trend(
        scoped, lake_id=ids["lake"], product_id=ids["prod"], metric="described")[0]["pct"]

    assert after > before, f"{before} -> {after}"


def test_history_is_recorded_never_recomputed(lake):
    """The property the whole table exists for.

    A trend derived from today's rows improves last month every time somebody
    writes a definition — a chart of the present, drawn backwards, which looks
    exactly like evidence of progress.
    """
    ids, scoped = lake
    yesterday = dt.date.today() - dt.timedelta(days=1)
    snapshot.capture(scoped, lake_id=ids["lake"], product_id=ids["prod"], on=yesterday)
    was = snapshot.trend(
        scoped, lake_id=ids["lake"], product_id=ids["prod"], metric="described")[0]["pct"]

    scoped.session.execute(text(
        "UPDATE helix_concepts SET description = 'Written today, not yesterday.' "
        " WHERE id = :i"), {"i": ids["bare"]})
    snapshot.capture(scoped, lake_id=ids["lake"], product_id=ids["prod"])

    points = snapshot.trend(
        scoped, lake_id=ids["lake"], product_id=ids["prod"], metric="described")
    assert len(points) == 2
    assert points[0]["pct"] == was, (
        "Yesterday's point moved. History was recomputed rather than recorded."
    )
    assert points[1]["pct"] > was


def test_a_product_snapshot_is_not_a_lake_snapshot(lake):
    """Two different rows, not two names for one.

    The scorecard scores one layer at a time, deliberately — a blended number
    belongs to nobody. The snapshot has to preserve that or the trend silently
    re-blends what the live number kept apart.
    """
    ids, scoped = lake
    snapshot.capture(scoped, lake_id=ids["lake"], product_id=ids["prod"])
    snapshot.capture(scoped, lake_id=ids["lake"], product_id=None)

    kinds = scoped.session.execute(text(
        "SELECT DISTINCT scope_kind FROM helix_quality_snapshots WHERE lake_id = :l"),
        {"l": ids["lake"]}).scalars().all()
    assert "product" in kinds
    assert snapshot.trend(scoped, lake_id=ids["lake"], product_id=ids["prod"]) != \
        snapshot.trend(scoped, lake_id=ids["lake"], product_id=None)


def test_an_empty_layer_records_nothing_rather_than_zero(lake):
    """A layer with no concepts has no coverage — not 0% coverage.

    Writing a zero puts a false floor in the chart on the day a product is
    created, and every point afterwards reads as recovery from a problem that
    never happened.
    """
    ids, scoped = lake
    empty = uuid.uuid4()
    ws = scoped.session.execute(text(
        "SELECT workspace_id FROM helix_lakes WHERE id = :l"), {"l": ids["lake"]}).scalar()
    scoped.session.execute(text(
        "INSERT INTO helix_context_products (id, org_id, workspace_id, lake_id, key, name) "
        "VALUES (:i, :o, :w, :l, :k, 'Empty')"),
        {"i": empty, "o": scoped.org_id, "w": ws, "l": ids["lake"],
         "k": f"empty-{empty.hex[:8]}"})

    out = snapshot.capture(scoped, lake_id=ids["lake"], product_id=empty)
    assert out["metrics"] == 0
    assert snapshot.trend(scoped, lake_id=ids["lake"], product_id=empty) == []


def test_the_scorecard_no_longer_claims_there_is_no_snapshot_table(lake):
    """It said so in its own response body while the table sat there empty."""
    ids, scoped = lake
    card = scorecard.scorecard_for(scoped, lake_id=ids["lake"], product_id=ids["prod"])

    assert isinstance(card["trend"], list), "trend must be a series, not None"
    assert "no snapshot table" not in card["trend_note"].lower()
    assert "never recomputed" in card["trend_note"].lower()

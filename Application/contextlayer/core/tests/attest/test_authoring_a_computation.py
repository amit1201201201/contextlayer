"""Authoring a sanctioned computation — the write side §10 never had.

`app/attest/` could judge a receipt before this: canonical SQL equality
including the join graph, a hermetic attester with adversarial tests. It had
nothing to judge, because `helix_attested_computations` had no writer and had
never held a row — so `gate.attest_or_refuse` raised "no such attested
computation" for every id anyone could pass it.

These tests cover the refusals, because a sanctioned computation is the one
artefact that says *run this exact SQL and trust the number*. What it declines
to accept matters more than what it stores.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from app.attest import author


class _Scoped:
    def __init__(self, session, org_id):
        self.session = session
        self.org_id = org_id


@pytest.fixture
def concepts(owner_engine, org_a):
    """One Attested Computation concept and one Metric, in a rolled-back tx."""
    conn = owner_engine.connect()
    tx = conn.begin()
    conn.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org_a)})

    lake = conn.execute(text(
        "SELECT id FROM helix_lakes WHERE org_id = :o LIMIT 1"), {"o": org_a}).scalar()
    if lake is None:
        tx.rollback()
        conn.close()
        pytest.skip("no lake in this org")

    made = {}
    for key, type_key in (("computation", "Attested Computation"), ("metric", "Metric")):
        nt = conn.execute(text(
            "SELECT id FROM helix_node_type_registry WHERE key = :k"), {"k": type_key}).scalar()
        made[key] = conn.execute(
            text("INSERT INTO helix_concepts "
                 "  (org_id, lake_id, path, title, node_type_id, lifecycle) "
                 "VALUES (:o, :l, :p, :t, :nt, 'draft') RETURNING id"),
            {"o": org_a, "l": lake, "p": f"t/{key}-{uuid.uuid4().hex[:8]}",
             "t": key, "nt": nt},
        ).scalar()

    yield made, lake, _Scoped(conn, org_a)
    tx.rollback()
    conn.close()


SQL = "SELECT sum(amount) FROM payslip_lines WHERE payslip_id = :payslip_id"


def test_a_computation_is_stored_with_its_contract(concepts):
    made, lake, scoped = concepts
    cid = author.create(
        scoped, lake_id=lake, product_id=None, concept_id=made["computation"],
        runtime="postgres", computation_inline=SQL,
        parameters=[{"name": "payslip_id", "type": "string", "required": True}],
        executor_resource="skills/run-on-pg.md",
        attester_resource="attesters/sql_equality.py",
    )
    row = scoped.session.execute(text(
        "SELECT runtime, parameters, computation_inline, receipt_fields "
        "  FROM helix_attested_computations WHERE id = :i"), {"i": cid}).first()

    assert row.runtime == "postgres"
    assert row.computation_inline == SQL
    assert "executed_sql" in row.receipt_fields, (
        "A receipt with no executed_sql can only be taken on trust — canonical "
        "equality is the entire mechanism."
    )


def test_both_a_path_and_inline_sql_is_refused(concepts):
    """§10.3. Two sanctioned SQLs is no sanctioned SQL.

    Resolving it by precedence would mean the platform quietly deciding which
    number is the true one — which is the decision this artefact exists to take
    away from the platform.
    """
    made, lake, scoped = concepts
    with pytest.raises(Exception) as exc:
        author.create(
            scoped, lake_id=lake, product_id=None, concept_id=made["computation"],
            runtime="postgres", computation_inline=SQL, computation_path="x.sql",
        )
    assert "exactly one source" in str(getattr(exc.value, "detail", exc.value))


def test_neither_a_path_nor_inline_sql_is_refused(concepts):
    made, lake, scoped = concepts
    with pytest.raises(Exception):
        author.create(
            scoped, lake_id=lake, product_id=None,
            concept_id=made["computation"], runtime="postgres",
        )


def test_an_unregistered_runtime_is_refused_by_name(concepts):
    """The registry is the guard, and the error names what IS registered.

    `gate.py` selects `runtime` and never branches on it, so an unregistered
    value would be stored, exported, and then fail at execution time with no
    indication that the runtime was the problem.
    """
    made, lake, scoped = concepts
    with pytest.raises(Exception) as exc:
        author.create(
            scoped, lake_id=lake, product_id=None, concept_id=made["computation"],
            runtime="snowflake", computation_inline=SQL,
        )
    assert "snowflake" in str(getattr(exc.value, "detail", exc.value))


def test_a_metric_cannot_itself_be_the_computation(concepts):
    """A Metric POINTS AT a computation; it never IS one.

    Letting the contract hang off any concept is how "the metric is the SQL"
    creeps back — which is precisely the conflation §10 exists to separate. The
    metric says what the number means; the computation says how it is produced,
    and only the second is executable.
    """
    made, lake, scoped = concepts
    with pytest.raises(Exception) as exc:
        author.create(
            scoped, lake_id=lake, product_id=None, concept_id=made["metric"],
            runtime="postgres", computation_inline=SQL,
        )
    assert "Metric" in str(getattr(exc.value, "detail", exc.value))


def test_a_parameter_without_a_type_is_refused(concepts):
    """`parameters` is the ONLY surface an agent may bind.

    An untyped hole is one nothing can validate a binding against, which makes
    the one agent-facing surface the unchecked one.
    """
    made, lake, scoped = concepts
    with pytest.raises(Exception):
        author.create(
            scoped, lake_id=lake, product_id=None, concept_id=made["computation"],
            runtime="postgres", computation_inline=SQL,
            parameters=[{"name": "payslip_id"}],
        )


def test_detaching_removes_it_from_the_sanctioned_set_but_keeps_the_row(concepts):
    """Deprecation must REMOVE the SQL, not merely mark the metric deprecated.

    A retired definition that stays attestable keeps producing numbers carrying
    a governance signal they no longer deserve. The row survives so an old
    receipt is still explainable.
    """
    made, lake, scoped = concepts
    cid = author.create(
        scoped, lake_id=lake, product_id=None, concept_id=made["computation"],
        runtime="postgres", computation_inline=SQL,
    )
    author.detach(scoped, computation_id=cid, reason="superseded by FY2027 policy")

    row = scoped.session.execute(text(
        "SELECT detached_at, detached_reason, computation_inline "
        "  FROM helix_attested_computations WHERE id = :i"), {"i": cid}).first()
    assert row.detached_at is not None
    assert row.detached_reason
    assert row.computation_inline == SQL, "the SQL stays, for reproducibility"

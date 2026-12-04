"""What a row said before, and what it says now.

Pulse could report that `employees` changed. It could not report that `E-1005`'s
`work_email` moved from one address to another — and that is the question people
actually ask when a figure moves.

**The information was already in hand and thrown away.** `poll_watermark` reads
every changed record in full and stored `{"schema_name": ...}` from it. The
delta existed at capture time; nothing kept it.

Two properties govern every test here.

**A shadow copy is the only way to have a "before".** A watermark poll returns
rows past a cursor and has no idea what they used to say, so the last seen value
of each captured row is kept and the delta is the difference. That copy holds
real source values, which is why retention is per connection and why deletes
remove the snapshot rather than leaving it to be re-reported later.

**Capture is complete; the POLICY IS A CHECK ON READING.** These rows hold
salaries and dates of birth, and the Context Layer already decides who may see
those. Redacting at capture would have built a second, weaker copy of the rules
that drifts from the one the product enforces — so the values are captured in
full and read through the product's own resolver, and a column a reader may not
see is NAMED rather than quietly dropped.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text as T


# --------------------------------------------------------------------------- #
#  Which columns moved
# --------------------------------------------------------------------------- #

class TestWhatChanged:
    def test_only_the_columns_that_moved_are_reported(self):
        from app.pulse.deltas import changed_between

        assert changed_between(
            {"a": 1, "b": "x", "c": True},
            {"a": 1, "b": "y", "c": True},
        ) == ["b"]

    def test_a_cursor_moving_is_not_a_change(self):
        """`updated_at` moving IS the poll. Counted as a change, every row in
        every batch looks edited and the feed becomes noise that hides the two
        rows somebody actually cares about."""
        from app.pulse.deltas import changed_between

        assert changed_between(
            {"id": "1", "updated_at": "2026-08-01T00:00:00"},
            {"id": "1", "updated_at": "2026-08-25T00:00:00"},
        ) == []

    def test_a_date_and_its_string_are_the_same_value(self):
        """Dates and decimals arrive as objects from one driver and strings from
        another. Compared raw, every row reads as changed on every pass."""
        from datetime import date

        from app.pulse.deltas import changed_between

        assert changed_between({"d": date(2026, 8, 25)}, {"d": "2026-08-25"}) == []

    def test_a_column_that_appears_is_a_change(self):
        """A new column with a value is a real difference, not an absence."""
        from app.pulse.deltas import changed_between

        assert changed_between({"a": 1}, {"a": 1, "b": 2}) == ["b"]


# --------------------------------------------------------------------------- #
#  Recording — against the real database, because the shape is a constraint
# --------------------------------------------------------------------------- #

ENTITY = "test_row_deltas_fixture"


@pytest.fixture()
def a_connection(scoped_session):
    """A connection, and a DECLARED entity on it.

    The declaration is not scenery. `rows_baselined_at` lives on the discovered
    object, because that is the only place the fact survives every row of the
    table being deleted — and an entity with no declaration row could never
    leave its baseline state, so a test without one would exercise a path real
    capture never takes. Rolled back with the session.
    """
    cid = scoped_session.session.execute(
        T("SELECT id FROM helix_connections WHERE connector_kind = 'postgres' LIMIT 1")
    ).scalar()
    if cid is None:
        pytest.skip("no postgres connection in this org")

    scoped_session.session.execute(
        T(
            """
            INSERT INTO helix_discovered_objects
                (org_id, connection_id, object_kind, schema_name, object_name,
                 capture_mode, key_column)
            VALUES (helix_current_org(), :c, 'table', 'public', :e,
                    'snapshot', 'k')
            """
        ),
        {"c": cid, "e": ENTITY},
    )
    return cid


def _deltas(scoped, connection_id, *, op: str | None = None):
    sql = ("SELECT row_key, op, before, after, changed_columns"
           "  FROM helix_row_deltas WHERE connection_id = :c AND entity = :e")
    if op:
        sql += " AND op = :op"
    return scoped.session.execute(
        T(sql + " ORDER BY captured_at"),
        {"c": connection_id, "e": ENTITY, "op": op},
    ).mappings().all()


class TestRecording:
    def test_the_first_pass_over_an_entity_asserts_nothing_happened(
        self, scoped_session, a_connection
    ):
        """Every row of a table nobody was watching is new TO THIS PLATFORM and
        not new to the business. Writing sixteen `insert` deltas the first time
        payroll is declared claims sixteen payslips were created that day —
        false, and it buries the one row that later actually moves."""
        from app.pulse import deltas

        out = deltas.record(
            scoped_session, connection_id=a_connection, lake_id=None,
            entity=ENTITY, schema_name="public", key_column="k",
            rows=[{"k": "r1", "email": "old@example.com"},
                  {"k": "r2", "email": "two@example.com"}],
        )
        assert out["baseline"] == 2
        assert out["insert"] == 0
        assert _deltas(scoped_session, a_connection) == []

        # And the shadow copy IS written, so the next change has a before.
        kept = scoped_session.session.execute(
            T("SELECT count(*) FROM helix_row_snapshots"
              " WHERE connection_id = :c AND entity = :e"),
            {"c": a_connection, "e": ENTITY},
        ).scalar()
        assert kept == 2

    def test_a_key_that_appears_after_the_baseline_is_a_real_insert(
        self, scoped_session, a_connection
    ):
        from app.pulse import deltas

        args = dict(connection_id=a_connection, lake_id=None, entity=ENTITY,
                    schema_name="public", key_column="k")
        deltas.record(scoped_session, rows=[{"k": "r1", "email": "a@x.com"}], **args)
        out = deltas.record(
            scoped_session,
            rows=[{"k": "r1", "email": "a@x.com"}, {"k": "r2", "email": "b@x.com"}],
            **args,
        )
        assert out["insert"] == 1
        assert out["baseline"] == 0

        row = _deltas(scoped_session, a_connection)[0]
        assert row["op"] == "insert" and row["row_key"] == "r2"
        assert row["before"] is None
        assert row["after"]["email"] == "b@x.com"

    def test_the_second_sighting_carries_what_it_used_to_say(self, scoped_session, a_connection):
        """THE WHOLE POINT. Without the shadow copy this is an `upsert` event
        with no before, which is what Pulse produced for a year."""
        from app.pulse import deltas

        args = dict(connection_id=a_connection, lake_id=None, entity=ENTITY,
                    schema_name="public", key_column="k")
        deltas.record(scoped_session, rows=[{"k": "r1", "email": "old@example.com"}], **args)
        out = deltas.record(scoped_session, rows=[{"k": "r1", "email": "new@example.com"}], **args)
        # The baseline pass wrote no delta, so the update below is the first row
        # in this table — which is the point.

        assert out["update"] == 1
        row = _deltas(scoped_session, a_connection, op="update")[0]
        assert row["changed_columns"] == ["email"]
        assert row["before"]["email"] == "old@example.com"
        assert row["after"]["email"] == "new@example.com"

    def test_a_row_that_did_not_move_writes_nothing(self, scoped_session, a_connection):
        """A poll that sees the same row again is not a delta. Recorded, the
        table fills with rows that say nothing and the feed is unreadable."""
        from app.pulse import deltas

        args = dict(connection_id=a_connection, lake_id=None, entity=ENTITY,
                    schema_name="public", key_column="k")
        deltas.record(scoped_session, rows=[{"k": "r1", "email": "same@example.com"}], **args)
        before = len(_deltas(scoped_session, a_connection))
        out = deltas.record(scoped_session, rows=[{"k": "r1", "email": "same@example.com"}], **args)

        assert out["unchanged"] == 1
        assert len(_deltas(scoped_session, a_connection)) == before

    def test_a_row_with_no_key_is_counted_not_dropped(self, scoped_session, a_connection):
        """A whole entity keyed on a column that is null in practice would
        otherwise look permanently quiet."""
        from app.pulse import deltas

        out = deltas.record(
            scoped_session, connection_id=a_connection, lake_id=None,
            entity=ENTITY, schema_name="public", key_column="k",
            rows=[{"k": None, "email": "x@example.com"}],
        )
        assert out["skipped"] == 1
        assert _deltas(scoped_session, a_connection) == []


class TestDeletes:
    def test_a_vanished_row_keeps_what_it_used_to_say(self, scoped_session, a_connection):
        from app.pulse import deltas

        deltas.record(
            scoped_session, connection_id=a_connection, lake_id=None,
            entity=ENTITY, schema_name="public", key_column="k",
            rows=[{"k": "r1", "email": "gone@example.com"}],
        )
        assert deltas.record_delete(
            scoped_session, connection_id=a_connection, lake_id=None,
            entity=ENTITY, schema_name="public", row_key="r1",
        ) is True

        row = _deltas(scoped_session, a_connection, op="delete")[0]
        assert row["after"] is None
        assert row["before"]["email"] == "gone@example.com"

    def test_deleting_removes_the_shadow_copy(self, scoped_session, a_connection):
        """Left behind, the next comparison believes the row is still present
        and reports its return as an update that never happened."""
        from app.pulse import deltas

        args = dict(connection_id=a_connection, lake_id=None, entity=ENTITY,
                    schema_name="public")
        deltas.record(scoped_session, key_column="k",
                      rows=[{"k": "r1", "email": "gone@example.com"}], **args)
        deltas.record_delete(scoped_session, row_key="r1", **args)

        left = scoped_session.session.execute(
            T("SELECT count(*) FROM helix_row_snapshots"
              " WHERE connection_id = :c AND entity = :e AND row_key = 'r1'"),
            {"c": a_connection, "e": ENTITY},
        ).scalar()
        assert left == 0

        # And the row coming back is an INSERT, not an update from a stale before.
        deltas.record(scoped_session, key_column="k",
                      rows=[{"k": "r1", "email": "back@example.com"}], **args)
        # No `insert` for the baseline pass; the delete, then a REAL insert for
        # the row coming back — not an update from a stale before.
        assert [d["op"] for d in _deltas(scoped_session, a_connection)] == [
            "delete", "insert",
        ]

    def test_a_key_never_captured_is_not_asserted_to_have_existed(
        self, scoped_session, a_connection
    ):
        """Recording a delete with no `before` would be a claim about a row this
        platform never saw."""
        from app.pulse import deltas

        assert deltas.record_delete(
            scoped_session, connection_id=a_connection, lake_id=None,
            entity=ENTITY, schema_name="public", row_key="never-seen",
        ) is False
        assert _deltas(scoped_session, a_connection, op="delete") == []


class TestTheDatabaseRefusesNoise:
    def test_an_update_that_changed_nothing_cannot_be_stored(
        self, scoped_session, a_connection
    ):
        """The CHECK is the backstop for every future writer, not only for
        `record`. An update with an empty `changed_columns` is a poll that saw
        the same row twice."""
        from sqlalchemy.exc import IntegrityError

        with pytest.raises(IntegrityError):
            scoped_session.session.execute(
                T(
                    """
                    INSERT INTO helix_row_deltas
                        (org_id, connection_id, entity, row_key, op,
                         before, after, changed_columns)
                    VALUES (helix_current_org(), :c, :e, 'r1', 'update',
                            '{}'::jsonb, '{}'::jsonb, '{}')
                    """
                ),
                {"c": a_connection, "e": ENTITY},
            )
        scoped_session.session.rollback()


# --------------------------------------------------------------------------- #
#  Reading — where the policy applies
# --------------------------------------------------------------------------- #

class TestThePolicyIsACheckOnReading:
    def test_a_denied_column_is_named_rather_than_silently_dropped(self, monkeypatch):
        """A delta that appears not to have touched a column is a lie. "This
        column changed and you may not see the values" is a true answer."""
        from app.context.resolve import Resolution
        from app.pulse import deltas

        monkeypatch.setattr(deltas, "artifacts_for", lambda *a, **k: {"art-1"})
        monkeypatch.setattr(
            "app.context.resolve.resolve",
            lambda *a, **k: Resolution(
                decision="deny", reason="Associates may not view compensation.",
                considered=[{"id": "art-1", "title": "Compensation denial",
                             "kind": "policy"}],
                applied=[{"id": "art-1", "title": "Compensation denial",
                          "kind": "policy"}],
                decided_by={"id": "art-1", "title": "Compensation denial",
                            "kind": "policy", "action": "deny"},
            ),
        )

        out = deltas.redact(
            None,
            [{"entity": "payslips", "changed_columns": ["gross_amount"],
              "before": {"gross_amount": "20000"}, "after": {"gross_amount": "20250"}}],
            lake_id=uuid.uuid4(), product_id=uuid.uuid4(), actor={"role": "associate"},
        )[0]

        assert out["before"] is None and out["after"] is None
        held = out["withheld_columns"][0]
        assert held["column"] == "gross_amount"
        assert held["artifact_title"] == "Compensation denial"

    def test_a_masked_verdict_does_not_pass_the_value_through(self, monkeypatch):
        """`Resolution.allowed` is `decision != "deny"`, so testing it alone let
        an `allow_masked` verdict through WITH THE VALUE INTACT — a check that
        ran, reported success, and did the opposite of what the policy said."""
        from app.context.resolve import Resolution
        from app.pulse import deltas

        verdict = Resolution(
            decision="allow_masked", mask=["gross_amount"],
            applied=[{"id": "a", "title": "Mask pay", "kind": "policy"}],
            decided_by={"id": "a", "title": "Mask pay", "kind": "policy",
                        "action": "mask"},
        )
        assert verdict.allowed is True          # the trap this test exists for

        monkeypatch.setattr(deltas, "artifacts_for", lambda *a, **k: {"a"})
        monkeypatch.setattr("app.context.resolve.resolve", lambda *a, **k: verdict)

        out = deltas.redact(
            None,
            [{"entity": "payslips", "changed_columns": ["gross_amount"],
              "before": {"gross_amount": "20000"}, "after": {"gross_amount": "20250"}}],
            lake_id=uuid.uuid4(), product_id=None, actor={},
        )[0]
        assert [w["column"] for w in out["withheld_columns"]] == ["gross_amount"]

    def test_an_unevaluable_condition_closes_rather_than_opens(self, monkeypatch):
        """A matched rule the engine could not evaluate is not permission.
        Unreadable is the safe direction for a value."""
        from app.context.resolve import Resolution
        from app.pulse import deltas

        monkeypatch.setattr(deltas, "artifacts_for", lambda *a, **k: {"a"})
        monkeypatch.setattr(
            "app.context.resolve.resolve",
            lambda *a, **k: Resolution(
                decision="allow",
                inconclusive=[{"id": "a", "title": "Unrankable role", "kind": "policy"}],
            ),
        )
        out = deltas.redact(
            None,
            [{"entity": "payslips", "changed_columns": ["gross_amount"],
              "before": {"gross_amount": "1"}, "after": {"gross_amount": "2"}}],
            lake_id=uuid.uuid4(), product_id=None, actor={},
        )[0]
        assert [w["column"] for w in out["withheld_columns"]] == ["gross_amount"]

    def test_a_resolver_that_raises_is_not_an_open_door(self, monkeypatch):
        from app.pulse import deltas

        def boom(*a, **k):
            raise RuntimeError("policy engine down")

        monkeypatch.setattr(deltas, "artifacts_for", lambda *a, **k: {"a"})
        monkeypatch.setattr("app.context.resolve.resolve", boom)

        out = deltas.redact(
            None,
            [{"entity": "payslips", "changed_columns": ["gross_amount"],
              "before": {"gross_amount": "1"}, "after": {"gross_amount": "2"}}],
            lake_id=uuid.uuid4(), product_id=None, actor={},
        )[0]
        assert [w["column"] for w in out["withheld_columns"]] == ["gross_amount"]

    def test_an_allowed_column_keeps_both_ends_of_the_change(self, monkeypatch):
        from app.context.resolve import Resolution
        from app.pulse import deltas

        monkeypatch.setattr(deltas, "artifacts_for", lambda *a, **k: set())
        monkeypatch.setattr("app.context.resolve.resolve",
                            lambda *a, **k: Resolution(decision="allow"))

        out = deltas.redact(
            None,
            [{"entity": "employees", "changed_columns": ["work_email"],
              "before": {"work_email": "a@x.com"}, "after": {"work_email": "b@x.com"}}],
            lake_id=uuid.uuid4(), product_id=None, actor={},
        )[0]
        assert out["withheld_columns"] == []
        assert out["before"]["work_email"] == "a@x.com"
        assert out["after"]["work_email"] == "b@x.com"

    def test_a_column_that_did_not_change_is_not_returned(self, monkeypatch):
        """A delta about one column must not carry every OTHER protected column
        of the row out with it."""
        from app.context.resolve import Resolution
        from app.pulse import deltas

        monkeypatch.setattr(deltas, "artifacts_for", lambda *a, **k: set())
        monkeypatch.setattr("app.context.resolve.resolve",
                            lambda *a, **k: Resolution(decision="allow"))

        out = deltas.redact(
            None,
            [{"entity": "employees", "changed_columns": ["work_email"],
              "before": {"work_email": "a@x.com", "date_of_birth": "1990-01-01"},
              "after": {"work_email": "b@x.com", "date_of_birth": "1990-01-01"}}],
            lake_id=uuid.uuid4(), product_id=None, actor={},
        )[0]
        assert set(out["after"]) == {"work_email"}
        assert "date_of_birth" not in out["before"]

    def test_scope_is_per_entity(self, monkeypatch):
        """One scope for the whole page would apply payroll policy to a
        directory table."""
        from app.context.resolve import Resolution
        from app.pulse import deltas

        asked: list[str] = []
        monkeypatch.setattr(
            deltas, "artifacts_for",
            lambda scoped, *, product_id, entity, schema_name=None: (
                asked.append(entity) or {f"art-for-{entity}"}
            ),
        )
        monkeypatch.setattr("app.context.resolve.resolve",
                            lambda *a, **k: Resolution(decision="allow"))

        deltas.redact(
            None,
            [{"entity": "payslips", "changed_columns": ["gross_amount"],
              "before": {}, "after": {}},
             {"entity": "employees", "changed_columns": ["work_email"],
              "before": {}, "after": {}}],
            lake_id=uuid.uuid4(), product_id=None, actor={},
        )
        assert asked == ["payslips", "employees"]


class TestScopeComesFromTheGraph:
    def test_the_resolver_can_be_narrowed_to_named_artifacts(self):
        """An artifact reading "an Associate may not view the compensation of
        another employee" is bound to *Associate* and *compensation*, never to
        `payslips`. Scope therefore comes from the approved `constrains` edge —
        and passing it must narrow which artifacts are considered, not decide
        the outcome."""
        import inspect

        from app.context import resolve as resolver

        assert "only_artifact_ids" in inspect.signature(resolver.resolve).parameters
        src = inspect.getsource(resolver.resolve)
        assert "only_artifact_ids is not None" in src

    def test_an_artifact_outside_the_scope_is_never_considered(self, scoped_session):
        """The narrowing property, stated as what must NOT happen. Compared
        against the unscoped call instead, this passes for the wrong reason:
        caller-established scope also waives the concept gate, so the scoped
        call legitimately considers MORE than the unscoped one and a `>` on the
        counts says nothing about narrowing at all."""
        from app.context import resolve as resolver

        pair = scoped_session.session.execute(
            T(
                """
                SELECT a.id AS a_id, b.id AS b_id, a.lake_id, a.product_id
                  FROM helix_context_artifacts a
                  JOIN helix_context_artifacts b
                    ON b.lake_id = a.lake_id
                   AND b.product_id IS NOT DISTINCT FROM a.product_id
                   AND b.id <> a.id
                   AND b.state = 'approved' AND b.recorded_to IS NULL
                 WHERE a.state = 'approved' AND a.recorded_to IS NULL
                 LIMIT 1
                """
            )
        ).mappings().first()
        if pair is None:
            pytest.skip("this org has no product with two approved artifacts")

        only_a = resolver.resolve(
            scoped_session, lake_id=pair["lake_id"], product_id=pair["product_id"],
            actor={}, only_artifact_ids={str(pair["a_id"])}, record=False,
        )
        seen = {c["id"] for c in only_a.considered}
        assert str(pair["b_id"]) not in seen
        assert seen <= {str(pair["a_id"])}

        # And widening the scope lets the second one back in — so the filter is
        # reading the set it was given, not refusing everything.
        both = resolver.resolve(
            scoped_session, lake_id=pair["lake_id"], product_id=pair["product_id"],
            actor={}, record=False,
            only_artifact_ids={str(pair["a_id"]), str(pair["b_id"])},
        )
        assert {c["id"] for c in both.considered} <= {
            str(pair["a_id"]), str(pair["b_id"])
        }
        assert len(both.considered) >= len(only_a.considered)

    def test_an_empty_scope_considers_nothing(self, scoped_session):
        """`None` is not an empty set. An empty set means the caller found no
        artifact about this, and the honest answer is that nothing was
        considered — not that everything was."""
        from app.context import resolve as resolver

        lake = scoped_session.session.execute(
            T("SELECT lake_id FROM helix_context_artifacts"
              " WHERE state = 'approved' AND recorded_to IS NULL LIMIT 1")
        ).scalar()
        if lake is None:
            pytest.skip("no approved artifact in this org")

        out = resolver.resolve(scoped_session, lake_id=lake, product_id=None,
                               actor={}, only_artifact_ids=set(), record=False)
        assert out.considered == []


class TestRetention:
    def test_a_shadow_copy_has_an_expiry(self, scoped_session):
        """A copy of source rows with no expiry is a second database nobody
        agreed to run. Per connection, because a payroll table's history is
        regulated and a reference table's is not."""
        column = scoped_session.session.execute(
            T("SELECT column_default FROM information_schema.columns"
              " WHERE table_name = 'helix_connections'"
              "   AND column_name = 'delta_retention_days'")
        ).scalar()
        assert column is not None

    def test_the_sweep_actually_calls_it(self, scoped_session, monkeypatch):
        """Retention that nothing calls is a comment. Asserted by CALL, not by
        finding the word `prune` in the source — the first version of this test
        passed with the call replaced, because the surrounding comment still
        said it."""
        from app.pulse import deltas, schedule, sweep

        called: list[bool] = []
        monkeypatch.setattr(deltas, "prune", lambda scoped, **k: called.append(True) or 7)
        monkeypatch.setattr(schedule, "due", lambda scoped, **k: [])

        out = sweep.capture_due(scoped_session)
        assert called == [True]
        assert out["deltas_pruned"] == 7

    def test_retention_failing_does_not_fail_the_capture(self, scoped_session, monkeypatch):
        """A source was read and its events stored. Losing that to a failed
        housekeeping pass would throw away work that succeeded."""
        from app.pulse import deltas, schedule, sweep

        def boom(*a, **k):
            raise RuntimeError("retention pass failed")

        monkeypatch.setattr(deltas, "prune", boom)
        monkeypatch.setattr(schedule, "due", lambda scoped, **k: [])

        out = sweep.capture_due(scoped_session)
        assert out["deltas_pruned"] == 0


class TestAttribution:
    def test_the_artifact_named_is_the_one_that_decided(self, monkeypatch):
        """`applied` is every artifact that fired, in precedence order, and its
        first entry is not necessarily the one that decided. Naming
        `applied[0]` pointed a steward at a TERMINOLOGY note as the reason a
        `work_email` was withheld — a sentence with nothing to do with it, and
        no way to tell from the screen that it was the wrong one.
        """
        from app.context.resolve import Resolution
        from app.pulse import deltas

        inform = {"id": "a1", "kind": "terminology", "title": "UNASSIGNED is a signal"}
        denier = {"id": "a2", "kind": "policy", "title": "Personal data stays in the UK"}

        monkeypatch.setattr(deltas, "artifacts_for", lambda *a, **k: {"a1", "a2"})
        monkeypatch.setattr(
            "app.context.resolve.resolve",
            lambda *a, **k: Resolution(
                decision="deny", reason="Personal data may not leave the UK.",
                applied=[inform, denier], decided_by=denier,
            ),
        )
        out = deltas.redact(
            None,
            [{"entity": "employees", "changed_columns": ["work_email"],
              "before": {"work_email": "a@x.com"}, "after": {"work_email": "b@x.com"}}],
            lake_id=uuid.uuid4(), product_id=None, actor={},
        )[0]
        held = out["withheld_columns"][0]
        assert held["artifact_id"] == "a2"
        assert held["artifact_title"] == "Personal data stays in the UK"

    def test_the_resolver_records_which_artifact_decided(self, scoped_session):
        """Asserted against the real engine, not a double — the field has to be
        set on the path a deny actually takes."""
        from app.context import resolve as resolver

        art = scoped_session.session.execute(
            T(
                """
                SELECT id, lake_id, product_id FROM helix_context_artifacts
                 WHERE state = 'approved' AND recorded_to IS NULL
                   AND effect->>'action' = 'deny'
                   AND (condition IS NULL OR condition = '{}'::jsonb)
                 LIMIT 1
                """
            )
        ).mappings().first()
        if art is None:
            pytest.skip("no unconditional deny in this org")

        out = resolver.resolve(
            scoped_session, lake_id=art["lake_id"], product_id=art["product_id"],
            actor={}, only_artifact_ids={str(art["id"])}, record=False,
        )
        assert out.decision == "deny"
        assert out.decided_by is not None
        assert out.decided_by["id"] == str(art["id"])
        assert out.decided_by["action"] == "deny"


class TestTheDeltaReadIsNeverMorePermissive:
    def test_narrowing_the_scope_cannot_turn_a_deny_into_an_allow(self, scoped_session):
        """The delta screen resolves against a NARROWER set of artifacts than a
        general question does — only those the graph says constrain this table.
        Narrower scope must never mean a wider answer.

        This is the property that makes reading deltas through the resolver
        safe. Without it, scoping by the `constrains` edge would be a way to
        drop the one artifact that refused, and every value would come back
        with an answer that looked policy-checked.
        """
        from app.context import resolve as resolver

        art = scoped_session.session.execute(
            T(
                """
                SELECT a.id, a.lake_id, a.product_id
                  FROM helix_context_artifacts a
                 WHERE a.state = 'approved' AND a.recorded_to IS NULL
                   AND a.kind = 'guardrail' AND a.effect->>'action' = 'deny'
                   AND (a.condition IS NULL OR a.condition = '{}'::jsonb)
                 LIMIT 1
                """
            )
        ).mappings().first()
        if art is None:
            pytest.skip("no unconditional deny guardrail in this org")

        scoped = resolver.resolve(
            scoped_session, lake_id=art["lake_id"], product_id=art["product_id"],
            actor={}, only_artifact_ids={str(art["id"])}, record=False,
        )
        assert scoped.decision == "deny"

        # An empty scope is the one case that legitimately allows — and it says
        # so by considering nothing, rather than by claiming a check passed.
        empty = resolver.resolve(
            scoped_session, lake_id=art["lake_id"], product_id=art["product_id"],
            actor={}, only_artifact_ids=set(), record=False,
        )
        assert empty.considered == []

    def test_an_entity_no_artifact_constrains_reports_that_plainly(self, monkeypatch):
        """Zero artifacts in scope must be visible. A screen promising
        policy-checked reading that withholds nothing is indistinguishable from
        one whose scope never matched — and the second is a defect."""
        from app.context.resolve import Resolution
        from app.pulse import deltas

        monkeypatch.setattr(deltas, "artifacts_for", lambda *a, **k: set())
        monkeypatch.setattr("app.context.resolve.resolve",
                            lambda *a, **k: Resolution(decision="allow"))

        out = deltas.redact(
            None,
            [{"entity": "reference_data", "changed_columns": ["label"],
              "before": {"label": "a"}, "after": {"label": "b"}}],
            lake_id=uuid.uuid4(), product_id=None, actor={},
        )[0]
        assert out["policy_in_scope"] == 0
        assert out["withheld_columns"] == []

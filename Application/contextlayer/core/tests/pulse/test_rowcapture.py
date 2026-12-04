"""Row-level capture: propose a cursor, let a steward declare it, then poll.

**The gap.** `poll_watermark` (T4) and `snapshot_diff` (T5) have been complete
since Pulse was written and neither ever had a caller, because nothing modelled a
per-entity cursor column. Migration 0035 models one; `rowcapture` is the missing
middle.

The property that governs every test here: **a wrong cursor fails silently.**
Rows change forever, the poll returns nothing, and the freshness tab still reports
the source as current. That is why proposing is separated from declaring, why the
database refuses a half-made declaration, and why "watermark cannot see deletes"
is stated on every declaration rather than left in a docstring.
"""

from __future__ import annotations

import ast
import inspect


def _body(fn) -> str:
    """Source with the docstring removed.

    These tests assert on what the code DOES. Several earlier tests in this
    suite passed by matching a word in a comment that explained the very bug
    they were meant to catch, so the prose is stripped before matching.
    """
    import textwrap

    # `textwrap.dedent`, NOT `inspect.cleandoc`: cleandoc ignores the first
    # line's indentation, so on a module-level function it dedents the body and
    # leaves `def f():` — an IndentationError. dedent uses the common prefix
    # across every line, which is right for both a function and a method.
    src = textwrap.dedent(inspect.getsource(fn))
    tree = ast.parse(src)
    node = tree.body[0]
    if (node.body and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)):
        node.body = node.body[1:]
    return ast.unparse(tree)


class TestCandidateRanking:
    def test_a_column_that_moves_on_update_outranks_one_that_does_not(self):
        """`created_at` and `updated_at` are both temporal and only one of them
        moves when a row is edited. Ranked wrongly, the poll sees inserts and
        misses every update — with no error anywhere."""
        from app.pulse.rowcapture import infer_candidates

        out = infer_candidates([
            {"name": "created_at", "type": "timestamp with time zone"},
            {"name": "updated_at", "type": "timestamp with time zone"},
        ])
        names = [c["column"] for c in out["cursors"]]
        assert names.index("updated_at") < names.index("created_at")

    def test_an_inserts_only_candidate_is_flagged_not_hidden(self):
        """A steward who picks `created_at` must be TOLD it will miss updates.
        Omitting it from the list would be worse: some tables genuinely are
        append-only and it is the correct choice there."""
        from app.pulse.rowcapture import infer_candidates

        out = infer_candidates([{"name": "created_at", "type": "timestamptz"}])
        c = out["cursors"][0]
        assert c["sees_updates"] is False
        assert "INSERTS ONLY" in c["why"]

    def test_a_column_that_moves_reports_that_it_does(self):
        from app.pulse.rowcapture import infer_candidates

        out = infer_candidates([{"name": "updated_at", "type": "timestamptz"}])
        assert out["cursors"][0]["sees_updates"] is True

    def test_an_unorderable_column_is_not_a_cursor(self):
        """A cursor is compared with `>`. A json or text column called
        `updated_at` matches the name hint and cannot serve."""
        from app.pulse.rowcapture import infer_candidates

        out = infer_candidates([{"name": "updated_at", "type": "jsonb"}])
        assert out["cursors"] == []

    def test_no_candidate_is_proposed_twice(self):
        from app.pulse.rowcapture import infer_candidates

        out = infer_candidates([{"name": "last_modified_at", "type": "timestamptz"}])
        assert len({c["column"] for c in out["cursors"]}) == len(out["cursors"])

    def test_a_declared_key_outranks_a_guessed_one(self):
        """A real key is a fact; `%_id` is a naming convention."""
        from app.pulse.rowcapture import infer_candidates

        out = infer_candidates(
            [{"name": "order_id", "type": "bigint"}, {"name": "tenant_id", "type": "bigint"}],
            declared_keys=[{"columns": ["tenant_id"]}],
        )
        assert out["keys"][0]["column"] == "tenant_id"
        assert out["keys"][0]["why"] == "part of a declared key"

    def test_the_proposal_says_it_is_only_a_proposal(self):
        """This note is the whole reason discovery is allowed to guess."""
        from app.pulse.rowcapture import infer_candidates

        note = infer_candidates([])["note"]
        assert "steward" in note and "silent" in note

    def test_candidates_are_bounded(self):
        """A wide table must not write a hundred-entry proposal into every row."""
        from app.pulse.rowcapture import infer_candidates

        cols = [{"name": f"updated_at_{i}", "type": "timestamptz"} for i in range(40)]
        cols += [{"name": f"x{i}_id", "type": "bigint"} for i in range(40)]
        out = infer_candidates(cols)
        assert len(out["cursors"]) <= 5 and len(out["keys"]) <= 5


class TestDeclarationIsADecision:
    def test_an_unknown_mode_is_refused(self):
        from app.pulse import rowcapture

        assert "if mode not in MODES" in _body(rowcapture.declare)

    def test_log_mode_is_refused_because_no_connector_implements_one(self):
        """The CHECK constraint admits `log` so a future connector needs no
        migration. Until one exists, accepting it would set an entity to a mode
        that polls nothing — the silent failure this module exists to prevent."""
        from app.pulse import rowcapture

        body = _body(rowcapture.declare)
        assert "if mode == 'log'" in body or 'if mode == "log"' in body

    def test_every_declaration_states_whether_deletes_are_seen(self):
        """The property people assume rather than read."""
        from app.pulse import rowcapture

        assert "detects_deletes" in _body(rowcapture.declare)

    def test_the_declaration_is_tenant_scoped(self):
        from app.pulse import rowcapture

        assert "helix_current_org()" in _body(rowcapture.declare)

    def test_a_missing_object_is_not_a_silent_no_op(self):
        """`UPDATE ... WHERE id = :id` affecting zero rows returns success. A
        declaration that quietly applied to nothing is indistinguishable from
        one that worked, until the poll never fires."""
        from app.pulse import rowcapture

        assert "not_found" in _body(rowcapture.declare)


class TestOnlyDeclaredEntitiesArePolled:
    def test_undeclared_entities_are_excluded(self):
        from app.pulse import rowcapture

        assert "capture_mode <> 'none'" in _body(rowcapture.declared)

    def test_a_vanished_entity_is_not_polled(self):
        """A tombstoned object still carries its declaration; polling it would
        raise against a table that no longer exists, every sweep, forever."""
        from app.pulse import rowcapture

        assert "disappeared_at IS NULL" in _body(rowcapture.declared)


class TestPollingAgainstTheRealSchema:
    def test_the_credential_column_is_the_one_that_exists(self):
        """REGRESSION. `poll` first read `secret_ref`, a column that does not
        exist — `helix_connections` carries `credential_ref` and the material
        lives in the vault. It raised `UndefinedColumn` against the real table
        while passing anything that stubbed the session, which is exactly how a
        capture runtime comes to report zero events forever."""
        from app.pulse import rowcapture

        body = _body(rowcapture.poll)
        assert "credential_ref" in body
        assert "secret_ref" not in body

    def test_the_secret_is_merged_from_the_vault_not_read_off_the_row(self):
        from app.pulse import rowcapture

        assert "vault.get(" in _body(rowcapture.poll)

    def test_an_unknown_connector_kind_does_not_raise(self):
        """`get_connector` returns None for a kind this build does not ship.
        Calling `.read` on None would abort the whole sweep for every other
        connection behind it."""
        from app.pulse import rowcapture

        assert "if connector is None" in _body(rowcapture.poll)

    def test_one_broken_entity_does_not_stop_the_others(self):
        """A table whose cursor column was dropped is a fact about that table."""
        from app.pulse import rowcapture

        assert "keep_going(" in _body(rowcapture.poll)

    def test_a_failure_is_counted_with_its_subject(self):
        """`failed: 3` with no names is a number nobody can act on."""
        from app.pulse import rowcapture

        body = _body(rowcapture.poll)
        assert "reasons" in body and "failed" in body

    def test_each_mode_calls_its_own_primitive(self):
        from app.pulse import rowcapture

        body = _body(rowcapture.poll)
        assert "poll_watermark(" in body
        assert "snapshot_diff(" in body

    def test_a_connection_with_nothing_declared_costs_one_query(self):
        """`none` is the overwhelming majority. Loading the connector and
        unsealing its credential for a connection that polls nothing would make
        the sweep's cost proportional to sources rather than to declarations."""
        from app.pulse import rowcapture

        body = _body(rowcapture.poll)
        assert body.index("if not entities") < body.index("vault.get(")


class TestWiredIntoTheSweep:
    def test_the_sweep_actually_calls_it(self):
        """The entire point. Both primitives were complete and callerless."""
        from app.pulse import sweep

        assert "rowcapture.poll(" in _body(sweep.capture_due)

    def test_row_capture_is_reported_separately_from_structural_re_reads(self):
        """They answer different questions: a source whose SHAPE is current can
        have rows that are hours stale. One conflated count hides that."""
        from app.pulse import sweep

        body = _body(sweep.capture_due)
        for key in ("row_entities", "row_events", "row_failed"):
            assert key in body


class TestDiscoveryProposesButNeverDecides:
    def test_rediscovery_cannot_undo_a_stewards_declaration(self):
        """Discovery runs on a timer. If its upsert wrote `capture_mode`, the
        next scheduled re-read would silently reset every declaration to
        `none` and row capture would stop with no event and no log line."""
        import pathlib

        src = pathlib.Path("app/api/build_routes.py").read_text(encoding="utf-8")
        assert "ON CONFLICT" in src
        # The SET list of the discovery upsert, with SQL comments removed — the
        # block explains in prose exactly which columns it omits, so matching
        # the raw text would find `capture_mode` in the comment that promises
        # it is absent. Same trap as the docstring stripping above.
        setlist = src[src.index("ON CONFLICT"):]
        setlist = setlist[:setlist.index("RETURNING")]
        code = "\n".join(
            ln for ln in setlist.splitlines() if not ln.strip().startswith("--")
        )
        assert "cursor_candidates = EXCLUDED" in code, "candidates DO refresh"
        for human in ("capture_mode", "cursor_column", "key_column"):
            assert human not in code, (
                f"a scheduled rediscovery must not overwrite {human} — "
                "that is a human's decision, and resetting it would stop row "
                "capture with no event and no log line"
            )


class TestTheMigrationRefusesAHalfMadeDeclaration:
    def test_watermark_without_a_cursor_cannot_be_stored(self):
        """Without this, a steward switches an entity to `watermark`, leaves the
        column null, and the poll silently does nothing forever."""
        import pathlib

        src = pathlib.Path(
            "alembic/versions/20260816_0035_capture_cursors.py"
        ).read_text(encoding="utf-8")
        assert "capture_mode <> 'watermark' OR cursor_column IS NOT NULL" in src

    def test_snapshot_without_a_key_cannot_be_stored(self):
        import pathlib

        src = pathlib.Path(
            "alembic/versions/20260816_0035_capture_cursors.py"
        ).read_text(encoding="utf-8")
        assert "capture_mode <> 'snapshot' OR key_column IS NOT NULL" in src

    def test_the_mode_vocabulary_is_constrained_and_matches_the_module(self):
        import pathlib

        from app.pulse.rowcapture import MODES

        src = pathlib.Path(
            "alembic/versions/20260816_0035_capture_cursors.py"
        ).read_text(encoding="utf-8")
        for mode in MODES:
            assert f"'{mode}'" in src

    def test_the_default_is_not_capturing(self):
        """Anything else would start polling tables nobody asked to poll, using
        a cursor nobody chose."""
        import pathlib

        src = pathlib.Path(
            "alembic/versions/20260816_0035_capture_cursors.py"
        ).read_text(encoding="utf-8")
        assert "capture_mode    text NOT NULL DEFAULT 'none'" in src

    def test_it_does_not_reapply_tenancy_to_an_existing_table(self):
        """`helix_apply_tenancy` CREATES the policy. `helix_discovered_objects`
        already has `tenant_isolation`, so calling it again raises
        DuplicateObject and fails the migration."""
        import pathlib

        src = pathlib.Path(
            "alembic/versions/20260816_0035_capture_cursors.py"
        ).read_text(encoding="utf-8")
        assert "helix_apply_tenancy" not in src.split('"""', 2)[-1].replace(
            "NO `helix_apply_tenancy` HERE", ""
        ) or "helix_reconcile_grants()" in src


class TestWhatEachModeHonestlyPromises:
    def test_watermark_declares_that_it_cannot_see_deletes(self):
        """Structural, not a limitation to be fixed: the row is gone, so no
        cursor value moves."""
        from app.pulse import rowcapture

        assert "cannot see a deleted row" in inspect.getsource(rowcapture.declare)

    def test_the_tier_is_reported_as_polled_never_as_live(self):
        """A fifteen-minute poll is T4. Claiming `live` would make the freshness
        SLO measure a promise nobody made."""
        from app.pulse import events

        assert 'capture_tier="T4"' in inspect.getsource(events.poll_watermark)

    def test_rows_and_shape_are_polled_on_different_cadences(self):
        """A shape changes when somebody deploys; rows change continuously."""
        from app.pulse.rowcapture import MODE_INTERVAL_SECONDS

        assert MODE_INTERVAL_SECONDS["watermark"] < MODE_INTERVAL_SECONDS["snapshot"]

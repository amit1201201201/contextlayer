"""The schema health check was inert in two ways. DECO-01.3.

    agentfabric/backend/.venv/Scripts/python -m pytest agentcore/tests -q

  1. It used a hardcoded map keyed on the PHYSICAL names "agent", "user" and
     "model_registry". Decision 008 renamed every table to agentcore_*, so all
     three raised NoSuchTableError and it returned False on every call since
     the rename.
  2. `check_schema_health` DISCARDED the return value, so the function could
     only ever signal by raising -- which it never did. A check computing
     "unhealthy" every time reported nothing.

The two hid each other, and that is why these tests drive the function with a
STUB INSPECTOR rather than reading the source. "agent" is a perfectly
plausible table name; no source check would flag it. Only asking something
"which tables do you have?" and seeing what the function does with the answer
finds the defect.

Not a real database: AgentCore's models use PostgreSQL JSONB, which SQLite
cannot compile ("SQLiteTypeCompiler has no attribute visit_JSONB"), and
Postgres is unavailable in this session. The inspector is the seam the
function actually depends on, so stubbing it tests the real logic rather than
a parallel implementation.
"""

from __future__ import annotations

from conftest import requires_agentcore


class StubInspector:
    """Answers the two questions `_check_schema_health` asks a database."""

    def __init__(self, tables: dict[str, set[str]]) -> None:
        self.tables = tables
        self.asked_for: list[str] = []

    def get_table_names(self) -> list[str]:
        return sorted(self.tables)

    def get_columns(self, name: str) -> list[dict[str, str]]:
        self.asked_for.append(name)
        return [{"name": c} for c in sorted(self.tables[name])]


def _run(monkeypatch, inspector) -> dict[str, list[str]]:
    import agentcore.services.database.service as svc
    monkeypatch.setattr(svc, "inspect", lambda _conn: inspector)
    return svc.DatabaseService._check_schema_health(object())


def _model_tables():
    from sqlmodel import SQLModel
    import agentcore.services.database.models  # noqa: F401  -- registers models
    return {t.name: {c.name for c in t.columns}
            for t in SQLModel.metadata.sorted_tables
            if not t.name.startswith("alembic_version")}


@requires_agentcore
def test_report_is_empty_when_the_database_matches_the_models(monkeypatch):
    report = _run(monkeypatch, StubInspector(_model_tables()))
    assert report["missing_tables"] == [], report["missing_tables"][:10]
    assert report["missing_columns"] == [], report["missing_columns"][:10]


@requires_agentcore
def test_a_missing_table_is_reported(monkeypatch):
    tables = _model_tables()
    del tables["agentcore_user"]
    report = _run(monkeypatch, StubInspector(tables))
    assert "agentcore_user" in report["missing_tables"], (
        f"a missing table was not detected; report={report}")


@requires_agentcore
def test_a_missing_column_is_reported(monkeypatch):
    tables = _model_tables()
    tables["agentcore_user"] = tables["agentcore_user"] - {"role"}
    report = _run(monkeypatch, StubInspector(tables))
    assert "agentcore_user.role" in report["missing_columns"], (
        f"a missing column was not detected; report={report}")


@requires_agentcore
def test_it_asks_for_the_real_table_names_not_the_pre_rename_ones(monkeypatch):
    """THE DEFECT. The names must come from the models, not from a literal.

    The old map looked up "agent", "user" and "model_registry". After the
    rename none of those exists, so every call reported unhealthy -- and the
    caller threw the answer away, so nobody saw it.
    """
    inspector = StubInspector(_model_tables())
    _run(monkeypatch, inspector)

    assert "agentcore_user" in inspector.asked_for, (
        "the check never asked about agentcore_user; it is not deriving table "
        "names from the models")
    for stale in ("user", "agent", "model_registry"):
        assert stale not in inspector.asked_for, (
            f"the check asked the database for {stale!r} -- a pre-rename name. "
            f"That is exactly the hardcoded map coming back, and it makes the "
            f"check report unhealthy forever.")


@requires_agentcore
def test_check_schema_health_returns_the_report_rather_than_discarding_it():
    """Half two: the answer has to reach the caller."""
    import inspect
    from agentcore.services.database.service import DatabaseService

    src = inspect.getsource(DatabaseService.check_schema_health)
    assert "return report" in src, (
        "check_schema_health discards the comparison result again. The "
        "function can then only signal by raising, which is how a check "
        "computing 'unhealthy' on every call reported nothing for months.")
    assert "logger.warning" in src, \
        "drift must be logged, or the report reaches nobody"


@requires_agentcore
def test_it_reports_rather_than_raises(monkeypatch):
    """Drift must not halt a live product's startup.

    utils.py turns any exception from this call into a RuntimeError BEFORE
    migrations run, so raising here on a column a pending migration is about
    to add would stop production booting.
    """
    tables = _model_tables()
    tables.pop("agentcore_user", None)
    report = _run(monkeypatch, StubInspector(tables))   # must not raise
    assert report["missing_tables"], "expected the drift to be reported"

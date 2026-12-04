"""The boot path must stop managing its own schema. DECO-01.1 / Gate DECO-G0.

    agentfabric/backend/.venv/Scripts/python -m pytest agentcore/tests -q

THREE HAZARDS, ONE FLAG.

`initialize_database` creates missing tables FIRST and runs migrations second
(utils.py:23 then :40). Backwards, and harmless only while AgentCore owned its
database alone — which stopped being true when 57 platform_ tables landed in it.

  1. `_create_db_and_tables` fires on the first boot of any release that adds a
     table, so the migration that would have created it fails "already exists".
  2. `init_alembic` answers that DuplicateTable by stamping to heads
     (service.py:271) — marking all 189 revisions applied WITHOUT RUNNING THEM,
     so any data step they carried silently never happens.
  3. A migration error matching "Can't locate revision" or "overlaps with other
     requested revisions" causes `DROP TABLE alembic_version` (utils.py:53),
     discarding the record of what was applied.

Hazard 3 is NOT in the DECO spec's list of five. It was found by reading the
boot path while implementing the flag, and it is the most destructive of the
three.

WHAT THESE TESTS ASSERT, AND WHAT THEY DELIBERATELY DO NOT.

They assert the flag exists, defaults to today's behaviour, and that when it is
off NONE of the three paths is reachable. They do NOT assert that the recovery
branches are gone: deleting them is Gate G0's contract step, and doing it while
the default still creates tables on boot would convert a silent skip into a
production outage. What is asserted now is that they cannot run silently.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from types import SimpleNamespace

from conftest import code_of, requires_agentcore

BACKEND = Path(__file__).resolve().parents[1] / "backend" / "base"
UTILS_PY = BACKEND / "agentcore" / "services" / "database" / "utils.py"
SERVICE_PY = BACKEND / "agentcore" / "services" / "database" / "service.py"
SETTINGS_PY = BACKEND / "agentcore" / "services" / "settings" / "base.py"


def test_the_flag_exists_and_defaults_to_todays_behaviour() -> None:
    """Default True means installing this release changes nothing."""
    src = code_of(SETTINGS_PY)
    assert "agentcore_manage_schema_on_boot: bool = True" in src, (
        "the flag must exist and default to True — anything else makes "
        "deploying this a behaviour change rather than a no-op")


def test_the_flag_gates_the_whole_schema_block() -> None:
    """Not just table creation: the recovery paths are the dangerous half."""
    src = code_of(UTILS_PY)
    assert "agentcore_manage_schema_on_boot" in src, \
        "initialize_database does not consult the flag at all"
    # The guard must come before the creation call, or it gates nothing.
    guard = src.index("agentcore_manage_schema_on_boot")
    create = src.index("create_db_and_tables")
    assert guard < create, (
        "the flag is read AFTER tables are created, so it cannot prevent "
        "hazard 1")


def test_the_stamp_recovery_path_is_deleted() -> None:
    """The plan's own words: "We replace that with a loud crash."

    A stamp marks every pending revision applied WITHOUT executing it, so any
    data step it carried never runs and no error is raised. There is no safe
    version of that, so the branch is gone rather than merely noisy.

    The DECO spec's acceptance criterion is literally
        grep -n "command.stamp" services/database/service.py   -> no matches
    and this is that check, asked of the CODE so a comment explaining the
    removal does not satisfy it.
    """
    service = code_of(SERVICE_PY)
    assert "command.stamp" not in service, (
        "command.stamp is back in the boot path. It marks 190 revisions "
        "applied without running them; there is no configuration under which "
        "that is preferable to failing.")
    assert "RuntimeError" in service, \
        "the DuplicateTable branch must raise, not fall through silently"


@requires_agentcore
def test_duplicate_table_raises_instead_of_stamping(monkeypatch) -> None:
    """The branch itself, driven. Not a source check.

    `init_alembic` is AgentCore's BOOT path, not alembic's CLI -- running
    `alembic upgrade heads` never reaches it, which is why this is exercised
    directly rather than through a database. A stubbed upgrade raises the same
    DuplicateTable the real one would, and the assertion is that nothing
    stamps.
    """
    from psycopg.errors import DuplicateTable
    from sqlalchemy.exc import ProgrammingError

    from agentcore.services.database import service as svc

    stamped: list[str] = []
    monkeypatch.setattr(svc.command, "ensure_version", lambda _c: None)

    def _boom(_cfg, _rev):
        raise ProgrammingError("CREATE TABLE agentcore_user", {}, None) \
            from DuplicateTable('relation "agentcore_user" already exists')

    monkeypatch.setattr(svc.command, "upgrade", _boom)
    monkeypatch.setattr(svc.command, "stamp",
                        lambda *a, **k: stamped.append("stamped"))

    try:
        svc.DatabaseService.init_alembic(object())
    except Exception as exc:                                    # noqa: BLE001
        assert not stamped, (
            "it stamped. Every pending revision is now marked applied without "
            "having run.")
        assert "already exists" in str(exc) or "Refusing" in str(exc), str(exc)
    else:
        raise AssertionError(
            "init_alembic swallowed a DuplicateTable. It must raise -- a "
            "silent recovery here is how a database ends up missing a data "
            "step with no error anywhere.")


MIGRATIONS = (BACKEND / "agentcore" / "alembic" / "versions")


def test_no_migration_creates_tables_from_live_models_unguarded() -> None:
    """A migration is a historical record. Building it from live models means
    it does something DIFFERENT every time the models change.

    That is not theoretical. `c6d7e8f9a0b1` called
    `table.create(bind, checkfirst=True)` on the model's `__table__`. Decision
    008 renamed every table, so at that point in the chain the database held
    `agent_deployment_uat` (literal DDL, migration 0009) while the model said
    `agentcore_agent_deployment_uat`. checkfirst looked for the MODEL's name,
    missed, and created a SECOND table carrying the SAME CONSTRAINT NAMES --
    and constraint names are schema-global:

        psycopg.errors.DuplicateTable:
        relation "uq_deployment_uat_agent_version" already exists

    AgentCore could not build a database from scratch. Existing deployments
    were fine, because they migrated incrementally BEFORE the rename, which is
    why nobody hit it -- and why it blocked every NEW environment.

    Any `.create(bind` on a model table must be guarded by an existence check
    that considers the pre-rename name too.
    """
    offenders = []
    for path in sorted(MIGRATIONS.glob("*.py")):
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        # `__table__` is what narrows this to MODEL TABLES. A first draft
        # matched any `.create(bind`, which flagged
        # c9d0e1f2a3b4_add_kb_visibility_column.py for
        # `kb_visibility_enum.create(bind, checkfirst=True)` -- an ENUM TYPE.
        # Enum names were untouched by the rename, so checkfirst is correct
        # there and the report was a false alarm. A guard that cries wolf is
        # the one that gets switched off.
        if "__table__" not in text or ".create(bind" not in text:
            continue
        # `removeprefix` SPECIFICALLY -- the pre-rename name is the whole
        # hazard, and only handling it counts. A first draft also accepted
        # `_table_exists` anywhere in the file, which the mutation walked
        # straight through: that helper appears elsewhere in this very
        # migration for unrelated column checks, so deleting the guard left
        # the check satisfied by a coincidence.
        if "removeprefix" not in text:
            offenders.append(path.name)
    assert not offenders, (
        f"{offenders} create tables from live model metadata with no guard for "
        f"the pre-rename name. On a fresh database that creates a duplicate "
        f"table whose constraint names collide with the literal-DDL migration "
        f"that already made it.")


def test_the_drop_alembic_version_path_is_loud() -> None:
    """The second recovery path is still present, and must not be quiet.

    Deliberately NOT deleted in the same change as the stamp. This one drops
    the table recording what has been applied and re-runs everything; removing
    both silent recoveries at once maximises the chance of a boot failure with
    two candidate causes. It is a separate decision, and it is flagged.
    """
    utils = code_of(UTILS_PY)
    drop_region = utils[utils.index("DROP TABLE alembic_version") - 1500:
                        utils.index("DROP TABLE alembic_version")]
    assert "logger.error" in drop_region, (
        "dropping alembic_version must log at ERROR — it discards the record "
        "of what was applied")


@requires_agentcore
def test_flag_off_skips_creation_migrations_and_recovery() -> None:
    """The behavioural one: with the flag off, nothing schema-related runs.

    Stubs the database service so a call to ANY of the three hazardous paths
    is recorded. The assertion is that none is called — which is the whole
    point of the flag, and the thing a source-level check cannot prove.
    """
    from agentcore.services.database import utils as u

    called: list[str] = []

    service = SimpleNamespace(
        settings_service=SimpleNamespace(settings=SimpleNamespace(
            agentcore_manage_schema_on_boot=False,
            database_connection_retry=False)),
    )

    async def _record(name):
        called.append(name)

    service.create_db_and_tables = lambda: _record("create_db_and_tables")
    service.create_db_and_tables_with_retry = lambda: _record("create_retry")
    service.check_schema_health = lambda: _record("check_schema_health")
    service.run_migrations = lambda **_: _record("run_migrations")

    async def _no_tags(_svc):
        called.append("seed_tags")

    original_seed = u._seed_predefined_tags
    original_dep = None
    try:
        u._seed_predefined_tags = _no_tags
        import agentcore.services.deps as deps
        original_dep = deps.get_db_service
        deps.get_db_service = lambda: service
        asyncio.run(u.initialize_database())
    finally:
        u._seed_predefined_tags = original_seed
        if original_dep is not None:
            import agentcore.services.deps as deps
            deps.get_db_service = original_dep

    for forbidden in ("create_db_and_tables", "create_retry", "run_migrations"):
        assert forbidden not in called, (
            f"{forbidden} ran with agentcore_manage_schema_on_boot=False. "
            f"The flag must make the serving pod incapable of touching the "
            f"schema; called={called}")
    assert "seed_tags" in called, (
        "tag seeding is not schema management and must still happen; "
        f"called={called}")


@requires_agentcore
def test_flag_on_is_todays_behaviour() -> None:
    """The inverse, so the test above cannot pass by the flag doing nothing."""
    from agentcore.services.database import utils as u

    called: list[str] = []

    service = SimpleNamespace(
        settings_service=SimpleNamespace(settings=SimpleNamespace(
            agentcore_manage_schema_on_boot=True,
            database_connection_retry=False)),
    )

    async def _record(name):
        called.append(name)

    service.create_db_and_tables = lambda: _record("create_db_and_tables")
    service.check_schema_health = lambda: _record("check_schema_health")
    service.run_migrations = lambda **_: _record("run_migrations")

    async def _no_tags(_svc):
        called.append("seed_tags")

    original_seed = u._seed_predefined_tags
    import agentcore.services.deps as deps
    original_dep = deps.get_db_service
    try:
        u._seed_predefined_tags = _no_tags
        deps.get_db_service = lambda: service
        asyncio.run(u.initialize_database())
    finally:
        u._seed_predefined_tags = original_seed
        deps.get_db_service = original_dep

    assert "create_db_and_tables" in called and "run_migrations" in called, (
        f"with the flag ON the boot path must behave exactly as it does "
        f"today; called={called}")


# --------------------------------------------------------------------------
# The other half of "the boot must not manage its own schema": if
# `alembic check` can never agree, get_lifespan(fix_migration=True) reacts to
# AutogenerateDiffsDetected by re-running migrations, on every single boot.
# Measured on a clone before acc2idxren01: 42.2s to ready, the exception seven
# times, and the table-rename migration running twice. After: 15.1s, zero.
# --------------------------------------------------------------------------

ENV_PY = BACKEND / "agentcore" / "alembic" / "env.py"
MIGRATIONS = BACKEND / "agentcore" / "alembic" / "versions"


def _include_name():
    """The real function, lifted out of env.py and executed.

    env.py cannot be imported outside alembic -- it does `config =
    context.config` at module level -- and asserting on its source only proves
    the source says something. Pulling the function out with ast and calling it
    tests the behaviour.
    """
    import ast

    tree = ast.parse(ENV_PY.read_text(encoding="utf-8"))
    fn = next(n for n in tree.body
              if isinstance(n, ast.FunctionDef) and n.name == "_include_name")
    ns: dict = {}
    exec(compile(ast.Module([fn], []), str(ENV_PY), "exec"), ns)
    return ns["_include_name"]


def test_agentcore_does_not_claim_another_lineages_version_table() -> None:
    """Three lineages stamp three version tables in one database.

    A prefix match on "alembic_version" pulls alembic_version_platform into
    AgentCore's comparison, where SQLModel.metadata has never heard of it, so
    every `alembic check` reports `remove_table alembic_version_platform` --
    the same AutogenerateDiffsDetected the filter exists to prevent.
    """
    include = _include_name()
    assert include("alembic_version", "table", None) is True
    for foreign in ("alembic_version_platform", "alembic_version_helix"):
        assert include(foreign, "table", None) is False, (
            f"{foreign} belongs to another lineage; AgentCore proposing to "
            f"drop it is what keeps `alembic check` failing forever")


def test_the_filter_still_admits_agentcore_and_nothing_else() -> None:
    include = _include_name()
    assert include("agentcore_user", "table", None) is True
    assert include("platform_orgs", "table", None) is False
    assert include("helix_concepts", "table", None) is False
    assert include("user", "table", None) is False       # pre-rename view
    assert include(None, "table", None) is True
    assert include("anything", "column", None) is True   # tables only


def _renames() -> list[list[str]]:
    import ast

    path = MIGRATIONS / "acc2idxren01_rename_agentcore_indexes.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    node = next(n for n in tree.body
                if isinstance(n, ast.Assign)
                and getattr(n.targets[0], "id", None) == "RENAMES")
    return ast.literal_eval(node.value)


def test_the_index_rename_map_is_a_bijection() -> None:
    """Renaming two indexes to one name, or an index to a name already in use,
    fails halfway through and leaves the schema in neither state."""
    pairs = _renames()
    olds = [o for o, _ in pairs]
    news = [n for _, n in pairs]
    assert len(set(olds)) == len(olds), "an index renamed twice"
    assert len(set(news)) == len(news), "two indexes renamed to one name"
    assert not set(olds) & set(news), "a target name is also a source name"
    assert all(o != n for o, n in pairs)


def test_the_index_rename_leaves_deliberately_short_names_alone() -> None:
    """134 indexes keep an unprefixed name because that is what the model
    declares (ix_agent_api_key_hash). Renaming those recreates the drift."""
    pairs = _renames()
    assert pairs, "the migration renames nothing"
    assert all(n.startswith("ix_agentcore_") for _, n in pairs)
    assert all(o.startswith("ix_") and not o.startswith("ix_agentcore_")
               for o, _ in pairs)


class _FakeSchema:
    """Just enough Postgres to run the migration: a set of index names.

    Asserting on the source only proves the source says something. This runs
    upgrade() and downgrade() and looks at what they did.
    """

    def __init__(self, names):
        self.names = set(names)
        self.statements: list[str] = []

    # op.get_bind() -> self ; .execute(text, params) -> self ; .scalar() -> bool
    def get_bind(self):
        return self

    def execute(self, clause, params=None):
        sql = str(clause)
        if params is not None:                    # the _exists() probe
            self._last = params["n"] in self.names
            return self
        self.statements.append(sql)
        m = re.match(r'ALTER INDEX public\."(.+?)" RENAME TO "(.+?)"$', sql)
        assert m, f"unexpected statement: {sql}"
        old, new = m.groups()
        assert old in self.names, f"renaming {old}, which does not exist"
        assert new not in self.names, f"renaming onto {new}, which exists"
        self.names.discard(old)
        self.names.add(new)
        return self

    def scalar(self):
        return self._last


def _migration(schema):
    import importlib.util

    path = MIGRATIONS / "acc2idxren01_rename_agentcore_indexes.py"
    spec = importlib.util.spec_from_file_location("acc2idxren01", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.op = schema
    return mod


def test_the_index_rename_actually_renames_every_one() -> None:
    pairs = _renames()
    schema = _FakeSchema(o for o, _ in pairs)
    _migration(schema).upgrade()
    assert schema.names == {n for _, n in pairs}
    assert len(schema.statements) == len(pairs)


def test_running_the_index_rename_twice_is_a_no_op() -> None:
    """A database built fresh from these migrations and one upgraded from a
    live install do not arrive here in the same state, and a boot that already
    applied this must not fail on the next one."""
    pairs = _renames()
    schema = _FakeSchema(o for o, _ in pairs)
    _migration(schema).upgrade()
    after_first = set(schema.names)
    schema.statements.clear()
    _migration(schema).upgrade()
    assert schema.statements == [], "second run issued DDL"
    assert schema.names == after_first


def test_the_index_rename_reverses_exactly() -> None:
    pairs = _renames()
    start = {o for o, _ in pairs}
    schema = _FakeSchema(start)
    mod = _migration(schema)
    mod.upgrade()
    mod.downgrade()
    assert schema.names == start


def test_the_index_rename_skips_what_it_does_not_recognise() -> None:
    """Half-migrated is the normal case on a shared database: some names
    already correct, some not. Neither may raise."""
    pairs = _renames()
    half = ({o for o, _ in pairs[: len(pairs) // 2]}
            | {n for _, n in pairs[len(pairs) // 2:]})
    schema = _FakeSchema(half)
    _migration(schema).upgrade()
    assert schema.names == {n for _, n in pairs}

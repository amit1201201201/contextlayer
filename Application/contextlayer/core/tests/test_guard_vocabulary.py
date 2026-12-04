"""Every route guard must be satisfiable by some role. Resolved, not compared.

    contextlayer/core/.venv/Scripts/python -m pytest \
        contextlayer/core/tests/test_guard_vocabulary.py -q

THIS TEST EXISTS BECAUSE AN ANALYSIS GOT IT WRONG, and the way it got it wrong
is the thing worth guarding against.

HELIX-RBAC-PLAN.md recorded a blocker, "D1: four guard keys no role can ever
satisfy", and put thirty-one routes behind it -- including compiling a lake.
The reasoning was: `requires("compile.run")` names `compile.run`, the
catalogue has no such action, therefore nobody can pass. Two vocabularies were
read and compared, and they genuinely do differ.

They are not compared at runtime. `require_capability` resolves the guard key
through `MANAGEMENT_CAPABILITIES` first:

    accepted = MANAGEMENT_CAPABILITIES.get(action, (action,))
    if any(cap in acting.capabilities for cap in accepted): return

`"compile.run": ("lake.compile",)` -- so the guard asks for a catalogue action
after all. NO ROUTE WAS EVER UNREACHABLE. The alias map is deliberate: its own
comment explains that each entry is ordered precise-first, broad-second, so a
control plane that has not learned the precise name still authorises on the
broad one and adding a check cannot lock an existing tenant out.

The near-miss is the lesson. "Fixing" D1 by renaming the guards to the
catalogue keys looks obviously right and is a REGRESSION: `proposal.decide`
accepts `("proposal.approve", "proposal.open")`, so renaming it to
`proposal.approve` drops `proposal.open` and takes six routes away from
`creator`, who holds only the latter.

So this test asserts the property that actually matters -- every guard is
SATISFIABLE -- by resolving each key the way the guard does, instead of
comparing two lists and inferring.
"""

from __future__ import annotations

import ast
import os
import pathlib
import re
import sys

import pytest

CORE = pathlib.Path(__file__).resolve().parents[1]
API = CORE / "app" / "api"
sys.path.insert(0, str(CORE))

#: The catalogue namespaces Helix actions (`helix.lake.compile`); the guards
#: and the alias map do not. Normalising both sides to the bare key is the
#: whole translation, and PR #115 fixed it once already in `resolve()`.
PREFIX = "helix."


def _bare(key: str) -> str:
    return key.removeprefix(PREFIX)


def _guard_keys() -> dict[str, list[str]]:
    """Every `requires("...")` in the API, by key, with its call sites.

    PARSED, NOT GREPPED. `deps.py` shows an example call in its docstring, and
    a grep counts it as a route -- which is how the first pass at this reported
    ninety-two guarded routes when there are ninety.
    """
    found: dict[str, list[str]] = {}
    for f in sorted(API.glob("*.py")):
        try:
            tree = ast.parse(f.read_text(encoding="utf-8-sig"))
        except SyntaxError:                                # pragma: no cover
            continue
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "requires"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)):
                found.setdefault(node.args[0].value, []).append(
                    f"{f.name}:{node.lineno}")
    return found


def _dsn() -> str | None:
    for var in ("HELIX_DATABASE_URL", "DATABASE_URL", "PLATFORM_DATABASE_URL"):
        if os.getenv(var):
            return os.environ[var]
    for env in (CORE / ".env",
                CORE.parents[1] / "agentfabric" / "backend" / ".env"):
        if env.exists():
            m = re.search(r'DATABASE_URL="?([^"\n]+)',
                          env.read_text(encoding="utf-8"))
            if m:
                return m.group(1)
    return None


def _capabilities_by_role() -> dict[str, set[str]] | None:
    dsn = _dsn()
    if not dsn:
        return None
    try:
        import psycopg
    except ImportError:                                    # pragma: no cover
        return None
    try:
        with psycopg.connect(
                dsn.replace("postgresql+psycopg://", "postgresql://"),
                connect_timeout=5) as conn, conn.cursor() as cur:
            cur.execute("""
                SELECT r.key, a.action_key
                  FROM platform_role_actions a
                  JOIN platform_roles r ON r.id = a.role_id
                 WHERE r.app = 'helix'
            """)
            held: dict[str, set[str]] = {}
            for role, action in cur.fetchall():
                held.setdefault(role, set()).add(_bare(action))
            return held or None
    except Exception:                                      # pragma: no cover
        return None


def test_every_guard_is_satisfiable_by_some_role() -> None:
    """THE GATE. A guard no role can satisfy is a route nobody can reach.

    Resolved through the alias map, exactly as `require_capability` does, so
    the answer is what a real request would get rather than what a reader
    comparing two lists would conclude.
    """
    held = _capabilities_by_role()
    if held is None:
        pytest.skip("no reachable control-plane database to read grants from")

    from app.autopilot.governance import MANAGEMENT_CAPABILITIES

    guards = _guard_keys()
    assert guards, "no requires() guards found -- has the seam moved?"

    unreachable = {}
    for key, sites in guards.items():
        accepted = {_bare(c) for c in MANAGEMENT_CAPABILITIES.get(key, (key,))}
        if not any(accepted & caps for caps in held.values()):
            unreachable[key] = (sorted(accepted), sites)

    if unreachable:
        detail = "\n".join(
            f"    requires({k!r}) guards {len(sites)} route(s); it resolves to "
            f"{acc} and no helix role holds any of them -- e.g. {sites[0]}"
            for k, (acc, sites) in sorted(unreachable.items()))
        total = sum(len(s) for _, s in unreachable.values())
        pytest.fail(
            f"{total} guarded route(s) refuse EVERY user, super_admin "
            f"included:\n{detail}")


def test_every_alias_target_is_a_real_catalogue_action() -> None:
    """The alias map is the translation; a typo in it denies silently.

    A guard key that resolves to a capability no role could ever hold is the
    same defect one level down, and it is invisible from the route.
    """
    held = _capabilities_by_role()
    if held is None:
        pytest.skip("no reachable control-plane database to read grants from")

    from app.autopilot.governance import MANAGEMENT_CAPABILITIES

    everything = set().union(*held.values())
    dangling = {
        guard: [t for t in targets if _bare(t) not in everything]
        for guard, targets in MANAGEMENT_CAPABILITIES.items()
    }
    dangling = {g: t for g, t in dangling.items() if t}

    # A guard is fine as long as ONE of its ordered targets is real -- that is
    # the point of the ordering. Only a guard with no real target at all fails.
    fatal = {
        g: t for g, t in dangling.items()
        if len(t) == len(MANAGEMENT_CAPABILITIES[g])
    }
    assert not fatal, (
        f"these guard keys resolve only to capabilities no role holds: {fatal}")


def test_renaming_a_guard_to_its_catalogue_key_is_not_silently_narrowing() -> None:
    """The near-miss, pinned so it cannot be made again.

    Renaming `requires("proposal.decide")` to `requires("proposal.approve")`
    reads like a cleanup -- the catalogue calls it that. But the alias entry is
    `("proposal.approve", "proposal.open")`, and the rename drops the second,
    taking six routes away from `creator`, who holds only `proposal.open`.

    Any guard whose alias entry lists MORE THAN ONE target is carrying a
    deliberate widening. Collapsing it to the first name is a permission
    change, and it must not be mistaken for a rename.
    """
    from app.autopilot.governance import MANAGEMENT_CAPABILITIES

    widened = {g: t for g, t in MANAGEMENT_CAPABILITIES.items() if len(t) > 1}
    guards = _guard_keys()

    for guard, targets in widened.items():
        if guard in guards:
            continue
        # The guard is gone from the API. If it was replaced by its own first
        # alias target, the widening was silently dropped.
        if _bare(targets[0]) in guards or targets[0] in guards:
            pytest.fail(
                f"requires({guard!r}) was replaced by requires({targets[0]!r}), "
                f"which drops {list(targets[1:])} -- a permission change, not "
                f"a rename. Roles holding only the dropped capability lose "
                f"those routes.")

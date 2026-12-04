"""Areas are derived from actions. D3, and the reason the matrix is gone.

    contextlayer/core/.venv/Scripts/python -m pytest \
        contextlayer/core/tests/test_areas_are_derived.py -q

HELIX-RBAC-PLAN.md PART 3.1 / D3. `_AREA_MATRIX` was a hand-maintained dict of
role -> area -> access, and nothing checked it against `platform_role_actions`.
The two drifted silently in BOTH directions, and both states were live:

  * SEEN BUT UNUSABLE -- `reviewer` was given `catalogue: scoped` while holding
    none of `source.manage`, `connection.create`, `model.manage` or
    `profile.manage`. A Reviewer opening Catalogue found a screen whose every
    control refused them.
  * USABLE BUT UNSEEN -- `consumer` holds `ledger.read`, and every area that
    could render a ledger was `none` for that role.

Every action added to a role needed a second manual edit there, and nothing
failed if it was forgotten.

THE FIX IS NOT A BETTER MATRIX, IT IS NO MATRIX. Areas are computed from the
actions the binding actually holds, so "can see" and "can do" cannot disagree:
they are the same fact asked twice. These tests pin that they stay the same
fact -- most of them would pass trivially against a dict, which is why the
first one measures the DRIFT that a dict makes possible.
"""

from __future__ import annotations

import os
import pathlib
import re

import pytest

CORE = pathlib.Path(__file__).resolve().parents[1]

APPROVER_TIER = {"super_admin", "workspace_admin", "reviewer"}


def _role_actions() -> dict[str, list[str]] | None:
    dsn = None
    for var in ("HELIX_DATABASE_URL", "DATABASE_URL", "PLATFORM_DATABASE_URL"):
        if os.getenv(var):
            dsn = os.environ[var]
            break
    if not dsn:
        env = CORE.parents[1] / "agentfabric" / "backend" / ".env"
        if env.exists():
            m = re.search(r'DATABASE_URL="?([^"\s]+)',
                          env.read_text(encoding="utf-8"))
            dsn = m.group(1) if m else None
    if not dsn:
        return None
    try:
        import psycopg
        with psycopg.connect(
                dsn.replace("postgresql+psycopg://", "postgresql://"),
                connect_timeout=5) as con, con.cursor() as q:
            q.execute("""SELECT r.key, array_agg(a.action_key)
                           FROM platform_roles r
                           LEFT JOIN platform_role_actions a ON a.role_id = r.id
                          WHERE r.app = 'helix' GROUP BY r.key""")
            return {k: [x for x in (v or []) if x] for k, v in q.fetchall()}
    except Exception:
        return None


def test_no_area_is_visible_without_an_action_behind_it() -> None:
    """THE DEFECT D3 NAMED, asserted against live grants.

    A screen offered to somebody every control on it would refuse is worse than
    one that is absent: it reads as a broken product rather than a closed door.
    Under a hand-maintained matrix this was true of `reviewer` and Catalogue;
    under derivation it cannot be true of anyone.
    """
    from app.api.platform_routes import _AREA_ACTIONS, _areas_for

    grants = _role_actions()
    if grants is None:
        pytest.skip("no reachable control-plane database")

    for role, actions in grants.items():
        held = {a.removeprefix("helix.") for a in actions}
        areas = _areas_for(actions, ("org.pwc.hr",))
        for area, access in areas.items():
            if access == "none":
                continue
            needed = set(_AREA_ACTIONS[area])
            assert held & needed, (
                f"{role} is shown {area!r} but holds none of {sorted(needed)}; "
                f"every control on that screen would refuse them")


def test_no_action_is_held_without_somewhere_to_use_it() -> None:
    """The mirror defect. `consumer` held `ledger.read` and saw no ledger.

    Only actions that an area is BUILT ON are checked -- a role may hold an
    action that no navigation area renders (`breakglass.invoke` has no screen)
    and that is not drift.
    """
    from app.api.platform_routes import _AREA_ACTIONS, _areas_for

    grants = _role_actions()
    if grants is None:
        pytest.skip("no reachable control-plane database")

    rendered = {a for actions in _AREA_ACTIONS.values() for a in actions}
    for role, actions in grants.items():
        held = {a.removeprefix("helix.") for a in actions} & rendered
        areas = _areas_for(actions, ("org.pwc.hr",))
        for action in held:
            homes = [area for area, needed in _AREA_ACTIONS.items()
                     if action in needed and areas[area] != "none"]
            assert homes, (
                f"{role} holds {action!r} and no area that renders it is "
                f"visible to them")


def test_breadth_comes_from_the_scope_not_the_role() -> None:
    """The endpoint's own note has always said this; now it is true.

    An org-scoped binding sees the whole organisation; a workspace-scoped one
    sees its corner. Under the matrix, breadth was a label somebody assigned to
    a role -- so `creator` was permanently `scoped` even at org level, and
    `workspace_admin` was `full` even inside one workspace.
    """
    from app.api.platform_routes import _areas_for

    actions = ["helix.lake.read"]
    assert _areas_for(actions, ("org.acme",))["dashboard"] == "full"
    assert _areas_for(actions, ("org.acme.hr",))["dashboard"] == "scoped"
    # Two bindings, the broader one winning, is the same rule applied twice.
    assert _areas_for(actions, ("org.acme.hr", "org.acme"))["dashboard"] == "full"


def test_no_binding_at_all_is_the_narrowest_answer() -> None:
    """Absent scope must not read as unlimited scope.

    A missing `scope_paths` is "we do not know where you stand", and the safe
    reading of that is the smallest one -- not `full`.
    """
    from app.api.platform_routes import _areas_for

    areas = _areas_for(["helix.lake.read"], ())
    assert areas["dashboard"] == "scoped"


def test_the_dev_wildcard_behaves_like_a_deployment() -> None:
    """`*` is the laptop capability map, and it must not read as the most
    closed persona -- a product that behaves differently before its control
    plane is seeded teaches the wrong rule to whoever is building it."""
    from app.api.platform_routes import _areas_for

    areas = _areas_for(["*"], ())
    assert set(areas.values()) == {"full"}, areas


def test_holding_nothing_reaches_nothing() -> None:
    from app.api.platform_routes import _areas_for

    assert set(_areas_for([], ("org.acme",)).values()) == {"none"}


def test_the_matrix_has_not_come_back() -> None:
    """A reintroduced dict would work, and drift again from the first edit.

    This is the whole of D3: not that the current mapping is right, but that
    there is no second place for it to be wrong in.
    """
    # PARSED, NOT GREPPED. Skipping the module docstring and `#` lines is not
    # enough: the name appears in the derived resolver's OWN docstrings, which
    # are neither. A line-based version of this test failed on prose explaining
    # why the matrix is gone -- and a test that fires on its own explanation
    # gets loosened by whoever hits it, which is how the check dies.
    import ast

    src = (CORE / "app" / "api" / "platform_routes.py").read_text(
        encoding="utf-8-sig")
    tree = ast.parse(src)
    live = [
        n for n in ast.walk(tree)
        if (isinstance(n, ast.Name) and n.id == "_AREA_MATRIX")
        or (isinstance(n, ast.Attribute) and n.attr == "_AREA_MATRIX")
    ]
    assert not live, (
        f"_AREA_MATRIX is back as live code at line(s) "
        f"{sorted({n.lineno for n in live})}. Areas must be derived, or "
        f"'can see' and 'can do' can disagree again.")


@pytest.mark.parametrize("role,area,expected", [
    # The three changes D3 predicted, now pinned as the intended behaviour.
    ("reviewer", "catalogue", "none"),      # was scoped; holds no catalogue action
    ("reviewer", "governance", "scoped"),   # was none; holds grant.manage
    ("consumer", "observability", "scoped"),  # was none; holds ledger.read
])
def test_the_three_changes_d3_predicted(role, area, expected) -> None:
    """Stated so a future reader knows these were intended, not regressions.

    The plan said applying §3.1 "changes today's behaviour in exactly the ways
    D3 predicts: reviewer loses Catalogue and gains Governance; consumer gains
    Observability. Those are the defects surfacing, not new regressions."
    """
    from app.api.platform_routes import _areas_for

    grants = _role_actions()
    if grants is None:
        pytest.skip("no reachable control-plane database")
    assert _areas_for(grants[role], ("org.pwc.hr",))[area] == expected


# --------------------------------------------------------------------------
# The regression this file did not catch the first time.
# --------------------------------------------------------------------------

def test_a_super_admin_reaches_every_area() -> None:
    """THE BUG A SUPER ADMIN SAW: an empty navigation rail.

    `_areas_for` used to take a ROLE. When it changed to take ACTIONS, one of
    its two call sites was left behind -- `auth_routes.my_capabilities`, which
    is the ONLY handler serving `/me/capabilities` and therefore the only
    source the rail reads.

    A string is iterable, so `_areas_for("super_admin")` read the CHARACTERS of
    the role as actions, matched nothing, and returned `none` for all nine
    areas. Nothing raised. The most privileged persona in the product signed in
    and saw no navigation at all.

    This calls the real handler rather than the helper, because the helper was
    correct the whole time -- the defect was entirely in how it was called.
    """
    import types
    import uuid as _uuid

    from app.api.auth_routes import my_capabilities

    principal = types.SimpleNamespace(
        _dev_role="super_admin", scope_paths=("org.pwc",),
        user_id=_uuid.uuid4(), org_id=_uuid.uuid4())
    areas = my_capabilities(principal, _offline_caps()).get("areas", {})

    unreachable = sorted(k for k, v in areas.items() if v == "none")
    assert not unreachable, (
        f"a super admin cannot reach {unreachable}; the navigation rail "
        f"renders from this and would be missing those sections")
    assert len(areas) == 9, f"expected nine areas, got {sorted(areas)}"


def test_passing_a_role_where_actions_belong_raises() -> None:
    """The old signature must fail loudly, not silently deny everything.

    Failing closed is right for an authorisation DECISION. It is wrong for a
    caller bug: "this code is out of date" and "this person may do nothing"
    are different facts, and returning the second for the first is how an
    empty rail reached a user with nothing in the logs.
    """
    from app.api.platform_routes import _areas_for

    with pytest.raises(TypeError, match="not a role"):
        _areas_for("super_admin", ("org.pwc",))


def _offline_caps():
    """A capability client for a process with no control plane.

    `/me/capabilities` USED to read `_ROLE_ACTIONS` directly, which is why
    these tests needed nothing. It resolves through `CapabilitiesClient` now --
    the same seam `requires()` uses -- because reading the constant meant the
    navigation was built from a second copy of the access model that had
    drifted from the catalogue: `workspace_admin` holds `role.grant` there and
    not in the constant, so a Workspace Admin was shown no Admin Page while the
    API would have served them.

    WHAT THIS STUB DOES AND DOES NOT PROVE. It returns the constant, so these
    tests still assert what they always asserted -- that `_areas_for` composes
    a persona's actions into a non-empty set of areas. They do NOT assert that
    the constant matches the catalogue; nothing here can, because the catalogue
    lives in the control plane. That agreement is now structural: production
    reads the catalogue and never this map.
    """
    from app.api.deps import CapabilitiesClient, _actions_for

    class _Offline(CapabilitiesClient):
        def capabilities_for(self, principal):  # noqa: D102
            role = getattr(principal, "_dev_role", None) or "creator"
            return {"role": role, "actions": _actions_for(role)}

    return _Offline()

@pytest.mark.parametrize("role,at_least", [
    ("super_admin", 9), ("workspace_admin", 5), ("creator", 4),
    ("reviewer", 3), ("consumer", 1),
])
def test_every_persona_reaches_something(role, at_least) -> None:
    """Nobody signs in to an empty product.

    `consumer` is the narrowest and still reaches the Copilot -- which is the
    whole of what a Consumer does. A persona reaching zero areas is a defect
    whatever its role, because there is then no page for it to land on.
    """
    import types
    import uuid as _uuid

    from app.api.auth_routes import my_capabilities

    principal = types.SimpleNamespace(
        _dev_role=role, scope_paths=("org.pwc",),
        user_id=_uuid.uuid4(), org_id=_uuid.uuid4())
    areas = my_capabilities(principal, _offline_caps()).get("areas", {})
    reachable = [k for k, v in areas.items() if v != "none"]
    assert len(reachable) >= at_least, (
        f"{role} reaches only {sorted(reachable)}")


# --------------------------------------------------------------------------
# Phase 2 item 6 -- the same resolver answers "why", not only "whether".
# --------------------------------------------------------------------------

def test_the_gaps_come_from_the_same_map_as_the_areas() -> None:
    """`area_actions` and `areas` must be two questions with one answer.

    If the gap list were built from its own dict, a control could be greyed for
    an action the area does not actually need, or offered for one it does --
    which is `_AREA_MATRIX` again with a different name.
    """
    from app.api.platform_routes import _AREA_ACTIONS, _area_actions_for

    gaps = _area_actions_for(["lake.read", "ledger.read"])
    assert set(gaps) == set(_AREA_ACTIONS), (
        "area_actions covers a different set of areas than the resolver does")
    for area, needed in _AREA_ACTIONS.items():
        assert set(gaps[area]["held"]) | set(gaps[area]["missing"]) == set(needed), (
            f"{area}: held + missing is not the area's action list")
        assert not set(gaps[area]["held"]) & set(gaps[area]["missing"])


def test_a_visible_area_reports_what_is_still_missing_in_it() -> None:
    """The whole point: a screen you can open with controls you cannot use.

    `consumer` reaches Observability on `ledger.read` alone. It should be told
    which of that area's actions it lacks rather than discovering it by
    pressing a button and reading a 403.
    """
    from app.api.platform_routes import _area_actions_for, _areas_for

    actions = ["ledger.read"]
    assert _areas_for(actions, ("org.pwc.hr",))["observability"] != "none"
    gap = _area_actions_for(actions)["governance"]
    assert "grant.manage" in gap["missing"]
    assert gap["held"] == []


def test_the_dev_wildcard_is_missing_nothing() -> None:
    """A laptop must not grey what a deployment renders.

    Reporting every action as missing under `*` would disable the product for
    whoever is developing it -- and the fix would then be applied in the UI,
    where it would ALSO disable it for a real consumer.
    """
    from app.api.platform_routes import _AREA_ACTIONS, _area_actions_for

    gaps = _area_actions_for(["*"])
    assert all(g["missing"] == [] for g in gaps.values())
    for area, needed in _AREA_ACTIONS.items():
        assert gaps[area]["held"] == sorted(needed)


def test_passing_a_role_to_the_gap_resolver_raises_too() -> None:
    """The same trap as `_areas_for`, and it fails the same way.

    A role string is iterable, so it would read as its own characters, match
    nothing, and report EVERY action missing -- greying the entire product for
    the most privileged persona, silently. That exact shape emptied the
    navigation rail once already.
    """
    from app.api.platform_routes import _area_actions_for

    with pytest.raises(TypeError):
        _area_actions_for("super_admin")


def test_every_rail_area_has_an_opinion_on_the_server() -> None:
    """A rail entry the resolver does not know about is PUBLIC, silently.

    The shell filters with `areaAccess[a.key] !== 'none'`. For a key the server
    never answers, that reads `undefined !== 'none'` -- true -- so the area is
    shown to everybody, including a consumer. Adding a section to `nav.ts` and
    forgetting the resolver is therefore not a missing-permission bug; it is an
    open door that looks like a working feature.

    The reverse direction is fine and deliberate: `governance` is a resolver
    area rendered as a tab inside Observability rather than a rail entry.
    """
    import re

    from app.api.platform_routes import _AREA_ACTIONS

    nav = (CORE.parents[1] / "frontend" / "src" / "contextlayer" / "shell" / "nav.ts")
    if not nav.exists():
        pytest.skip("frontend tree not present beside this checkout")

    # Only the `key:` lines inside the AREAS array, which are indented four
    # spaces -- `key` also appears in interfaces and in React props.
    rail = set(re.findall(r"^    key: '([a-z_]+)',$", nav.read_text(encoding="utf-8"),
                          re.MULTILINE))
    assert rail, "no area keys found in nav.ts; the pattern has drifted"
    assert rail <= set(_AREA_ACTIONS), (
        f"nav.ts renders {sorted(rail - set(_AREA_ACTIONS))}, which the area "
        f"resolver has no entry for. The shell shows an area it gets no "
        f"verdict on, which means it shows it to everyone.")

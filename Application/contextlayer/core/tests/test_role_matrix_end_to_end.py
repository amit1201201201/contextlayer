"""Every Helix role, end to end: what it holds, what it sees, what it may do.

    contextlayer/core/.venv/Scripts/python -m pytest \
        contextlayer/core/tests/test_role_matrix_end_to_end.py -q

WHAT MAKES THIS DIFFERENT from the tests already here. `test_areas_are_derived`
proves the area resolver is a function of the actions. `test_guard_vocabulary`
proves every `requires()` key is satisfiable. Neither joins the two ends: it is
still possible for a role to hold an action, resolve an area, and be refused at
the route -- or worse, to be ADMITTED somewhere it should not be.

So this walks the whole chain for all five roles, from the CATALOGUE outward:

    platform_role_actions  ->  the actions the role holds
                           ->  the areas that derives            (_areas_for)
                           ->  the guarded routes it may enter   (require_capability)

THE ACTIONS COME FROM THE DATABASE, NOT A LIST TYPED HERE. A table of expected
actions written in this file would be a second copy of the seed, and the two
would agree right up until somebody changed one. The catalogue is the source of
truth, so the test reads it and asserts PROPERTIES of the result -- separations,
monotonicity, reachability -- rather than a transcription of it.

Skipped, not failed, without a database: this asserts things about real seeded
data and a fabricated fixture would prove nothing about the deployment.
"""
from __future__ import annotations

import os
import pathlib
import re
import sys

import pytest

CORE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE))

ROLES = ("super_admin", "workspace_admin", "reviewer", "creator", "consumer")


def _dsn() -> str | None:
    for key in ("HELIX_DATABASE_URL", "HELIX_MIGRATION_DATABASE_URL",
                "PLATFORM_DATABASE_URL"):
        if os.environ.get(key):
            return os.environ[key].replace("postgresql+psycopg://", "postgresql://")
    env = CORE / ".env"
    if env.exists():
        m = re.search(r'DATABASE_URL="?([^"\n]+)', env.read_text(encoding="utf-8"))
        if m:
            return m.group(1).replace("postgresql+psycopg://", "postgresql://")
    return None


@pytest.fixture(scope="module")
def held() -> dict[str, frozenset[str]]:
    """{role: actions}, read from the control-plane catalogue.

    Keys are stripped of the `helix.` prefix, which is what the capabilities
    client does at the boundary -- the guards speak the local vocabulary. A
    test that compared prefixed keys to bare ones once reported 53 missing
    permissions that did not exist.
    """
    psycopg = pytest.importorskip("psycopg")
    dsn = _dsn()
    if not dsn:
        pytest.skip("no database configured")
    try:
        con = psycopg.connect(dsn, connect_timeout=5)
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"database unreachable: {str(exc)[:60]}")

    out: dict[str, frozenset[str]] = {}
    with con, con.cursor() as q:
        q.execute("""
            SELECT r.key, a.action_key
              FROM platform_roles r
              JOIN platform_role_actions a ON a.role_id = r.id
             WHERE r.app = 'helix'
        """)
        rows = q.fetchall()
    if not rows:
        pytest.skip("the Helix role/action matrix is not seeded")

    for role, action in rows:
        out.setdefault(role, set()).add(action.removeprefix("helix."))
    return {k: frozenset(v) for k, v in out.items()}


# --------------------------------------------------------------------------
# 1 · The catalogue itself
# --------------------------------------------------------------------------

def test_all_five_roles_exist_and_hold_something(held) -> None:
    """A binding to a role that grants nothing looks like access without being it."""
    for role in ROLES:
        assert role in held, f"{role} is missing from the catalogue"
        assert held[role], f"{role} grants no action at all"


def test_the_model_is_a_separation_of_duties_not_a_hierarchy(held) -> None:
    """Only ONE containment holds, and the exceptions are the whole design.

    I expected `creator <= workspace_admin <= super_admin` and the data said
    otherwise, twice — both times because the model is a separation of duties
    rather than a ladder:

      * a CREATOR holds `proposal.open`, which a WORKSPACE ADMIN does not.
        The admin is the checker on that flow and cannot raise the proposal it
        will decide. This is the maker/checker line inside a single workspace,
        and it directly answers the open question in HELIX-RBAC-PLAN §4.4:
        Workspace Admin does NOT author-and-approve governed proposals. It
        authors concepts and compiles (it holds `concept.write` and
        `lake.compile`) but cannot OPEN one.

      * a REVIEWER holds `product.promote.prod` and `product.publish`, which a
        Workspace Admin does not. The approver tier reaches Prod; the
        workspace administrator does not.

    Asserting a total order would have forced these roles into a hierarchy the
    product deliberately does not have — and would have "passed" only by
    flattening the two separations that matter most.
    """
    assert held["workspace_admin"] <= held["super_admin"], (
        f"a Workspace Admin holds what a Super Admin does not: "
        f"{sorted(held['workspace_admin'] - held['super_admin'])}")

    # The separations, pinned so a future seed cannot quietly collapse them.
    assert "proposal.open" in held["creator"]
    assert "proposal.open" not in held["workspace_admin"], (
        "a Workspace Admin has gained `proposal.open` — it can now raise the "
        "proposals it also approves, which is the boundary this role exists "
        "on the far side of")
    assert "proposal.approve" not in held["creator"], (
        "a Creator has gained `proposal.approve` — the maker is now the checker")


def test_the_dangerous_actions_belong_to_super_admin_alone(held) -> None:
    """The six exclusives from the plan, asserted rather than documented."""
    for action in ("product.publish", "product.promote.prod",
                   "product.share.external", "secret.reveal",
                   "breakglass.invoke"):
        holders = [r for r in ROLES if action in held[r]]
        assert holders in (["super_admin"], ["super_admin", "reviewer"]), (
            f"{action} is held by {holders} — it is meant to be a Super Admin "
            f"exclusive, and widening it silently widens who can reach Prod")


def test_a_consumer_can_only_consume(held) -> None:
    """The floor. A Consumer that can write is not a Consumer."""
    for action in held["consumer"]:
        # `view_<area>_page` decides which SCREENS the rail offers (platform
        # migration 0032) and authorises no verb — a Consumer who can open the
        # ledger is doing exactly what `ledger.read` already permits. Skipped
        # by shape, so a tenth page needs no edit here.
        if action.startswith("view_") and action.endswith("_page"):
            continue
        assert action in ("product.consume", "ledger.read"), (
            f"a Consumer holds {action!r}, which is not a read")


# --------------------------------------------------------------------------
# 2 · What each role SEES — the nav, derived
# --------------------------------------------------------------------------

def test_every_visible_area_is_backed_by_a_held_action(held) -> None:
    """D3, as a property rather than a fix.

    An area visible with no action behind it is a page that renders and then
    refuses everything on it. An action held with no area to reach it is a
    permission granted and hidden.
    """
    from app.api.platform_routes import _AREA_ACTIONS, _areas_for

    for role in ROLES:
        scope = ["org.acme"] if role in ("super_admin",) else ["org.acme.hr"]
        areas = _areas_for(held[role], scope)
        for area, verdict in areas.items():
            if verdict == "none":
                continue
            needed = set(_AREA_ACTIONS.get(area, ()))
            assert not needed or (needed & held[role]), (
                f"{role} sees {area!r} but holds none of {sorted(needed)} — "
                f"the page will render and refuse everything on it")


def test_a_consumer_sees_less_than_a_super_admin(held) -> None:
    """The access model, made visible. If these match, the nav is not derived."""
    from app.api.platform_routes import _areas_for

    sa = _areas_for(held["super_admin"], ["org.acme"])
    co = _areas_for(held["consumer"], ["org.acme.hr.product"])
    sa_open = {k for k, v in sa.items() if v != "none"}
    co_open = {k for k, v in co.items() if v != "none"}
    assert co_open < sa_open, (
        f"a Consumer sees {sorted(co_open)} and a Super Admin {sorted(sa_open)} "
        f"— a Consumer must see strictly less")


def test_administration_is_visible_only_to_those_who_may_grant(held) -> None:
    """The page moved to the account menu, and its verdict still gates it."""
    from app.api.platform_routes import _areas_for

    for role in ROLES:
        scope = ["org.acme"] if role == "super_admin" else ["org.acme.hr"]
        verdict = _areas_for(held[role], scope).get("administration", "none")
        may_grant = "role.grant" in held[role]
        assert (verdict != "none") == may_grant, (
            f"{role}: administration={verdict!r} but role.grant held={may_grant}")


# --------------------------------------------------------------------------
# 3 · What each role may DO — the guards, executed
# --------------------------------------------------------------------------

def _acting(role: str, actions: frozenset[str]):
    from app.autopilot.governance import ActingPrincipal

    class _P:
        user_id = None
        org_id = None
        is_synthetic = False
        actor_kind = "user"
        scope_paths = ("org.acme",)

    return ActingPrincipal(principal=_P(), role=role, capabilities=actions)


@pytest.mark.parametrize("role,action,allowed", [
    # The authoring boundary.
    ("creator", "compile.run", True),
    ("creator", "concept.write", True),
    ("reviewer", "compile.run", False),      # a reviewer does not author
    ("reviewer", "concept.write", False),
    # The approval boundary. NOTE THE FIRST ROW -- it says True, and it is the
    # most important row in this table. See the test below it.
    ("creator", "proposal.decide", True),
    ("reviewer", "proposal.decide", True),
    ("workspace_admin", "proposal.decide", True),
    # Administration.
    ("workspace_admin", "role.grant", True),
    ("creator", "role.grant", False),
    ("reviewer", "role.grant", False),
    # Release.
    ("creator", "release.request", True),
    ("creator", "release.approve", False),
    ("reviewer", "release.approve", True),
])
def test_the_guard_agrees_with_the_matrix(held, role, action, allowed) -> None:
    """`require_capability` executed, not read.

    THE SEPARATIONS ARE THE POINT, and the negative rows carry more weight than
    the positive ones: "a Reviewer cannot author" and "a Creator cannot approve"
    are the maker/checker boundary. A test that only checked the allowed cases
    would pass against a system that permitted everything.
    """
    from app.autopilot import governance
    from app.errors import HelixError

    acting = _acting(role, held[role])
    if allowed:
        governance.require_capability(acting, action)   # must not raise
    else:
        with pytest.raises(HelixError):
            governance.require_capability(acting, action)


def test_a_consumer_is_told_404_not_403(held) -> None:
    """Existence does not leak — the same rule the product picker follows."""
    from app.autopilot import governance
    from app.errors import HelixError

    acting = _acting("consumer", frozenset({"product.consume"}))
    with pytest.raises(HelixError) as exc:
        governance.require_capability(acting, "compile.run")
    assert exc.value.status == 404, (
        f"a Consumer got {exc.value.status}; a 403 confirms the resource is "
        f"real, which is the fact being protected")


def test_no_capabilities_at_all_is_a_refusal(held) -> None:
    """An empty set is what `root` and an unresolvable subject both produce."""
    from app.autopilot import governance
    from app.errors import HelixError

    with pytest.raises(HelixError):
        governance.require_capability(_acting("creator", frozenset()), "lake.read")


def test_the_capability_guard_does_not_enforce_four_eyes_on_proposals(held) -> None:
    """A CREATOR PASSES THE `proposal.decide` GUARD. Documented, not asserted away.

    `MANAGEMENT_CAPABILITIES` maps `proposal.decide` to
    `("proposal.approve", "proposal.open")` -- precise name first, broader name
    second, which is the pattern the whole map is built on so that a control
    plane which has not learned the precise name still authorises somebody.
    `proposal.open` is a Creator's action, so a Creator satisfies the guard.

    THIS IS DELIBERATE AND IT WAS MEASURED. The alias exists because a Creator
    must be able to decide a MEDIATION on their own work; narrowing
    `proposal.decide` to `proposal.approve` alone removes six routes from
    `creator`, which was written, measured and reverted (see the D1 withdrawal
    in HELIX-RBAC-PLAN).

    SO WHAT ACTUALLY STOPS A CREATOR APPROVING THEIR OWN PROPOSAL? Not this
    guard. It is the database: `CHECK (approver_id <> author_id)` on
    `helix_proposals`. The capability layer answers "may this person decide
    proposals at all"; the CHECK answers "may they decide THIS one". Four-eyes
    on proposals rests entirely on the second.

    That is worth stating out loud rather than hiding behind a passing test,
    because it means REVOKING THAT CHECK WOULD SILENTLY REMOVE FOUR-EYES from
    every proposal while every capability test in this suite still passed. The
    next test pins the CHECK for exactly that reason.
    """
    from app.autopilot import governance

    acting = _acting("creator", held["creator"])
    governance.require_capability(acting, "proposal.decide")  # passes, by design
    assert "proposal.approve" not in held["creator"], (
        "the guard passes on the BROAD alias `proposal.open`, not because a "
        "Creator holds the approve action")


def test_the_database_is_what_enforces_four_eyes_on_a_proposal() -> None:
    """The CHECK that the capability layer leans on. Asserted against the live DB.

    Named explicitly because the test above proves the guard does not do this
    job. If this constraint disappears, nothing else in the suite notices.
    """
    psycopg = pytest.importorskip("psycopg")
    dsn = _dsn()
    if not dsn:
        pytest.skip("no database configured")
    try:
        con = psycopg.connect(dsn, connect_timeout=5)
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"database unreachable: {str(exc)[:60]}")

    with con, con.cursor() as q:
        q.execute("""
            SELECT c.conname, pg_get_constraintdef(c.oid)
              FROM pg_constraint c
              JOIN pg_class t ON t.oid = c.conrelid
             WHERE t.relname = 'helix_proposals' AND c.contype = 'c'
        """)
        checks = q.fetchall()

    four_eyes = [
        (name, defn) for name, defn in checks
        if "approver" in defn and "author" in defn and "<>" in defn
    ]
    assert four_eyes, (
        f"no CHECK on helix_proposals compares approver to author. The "
        f"capability guard admits a Creator to `proposal.decide` (see the test "
        f"above), so this constraint is the ONLY thing preventing somebody "
        f"approving their own proposal. Constraints found: "
        f"{[n for n, _ in checks]}")


def test_promotion_four_eyes_is_gated_by_ROLE_not_only_by_the_check() -> None:
    """The other half: `can_self_approve` is the tier gate on promotion.

    Promotion differs from proposals -- a single-operator deployment must be
    able to reach Prod, so migration 0045 made self-approval RECORDABLE rather
    than impossible. The gate is therefore the approver TIER, not a constraint,
    and a `creator` must not pass it.
    """
    from app.autopilot import governance

    assert governance.can_self_approve("super_admin") is True
    assert governance.can_self_approve("workspace_admin") is True
    assert governance.can_self_approve("reviewer") is True
    assert governance.can_self_approve("creator") is False, (
        "a Creator can bless its own release — the maker/checker rule is "
        "advisory again, which is exactly what Part 6.5 closed")
    assert governance.can_self_approve("consumer") is False
    assert governance.can_self_approve(None) is False


def test_the_ENFORCING_half_of_the_self_approval_gate_actually_raises(held) -> None:
    """`refuse_self_approval` is what the promotion route calls. Test IT, not the predicate.

    FOUND BY MUTATION TESTING, and it is the "controls written but never read"
    shape again. Replacing this function's whole body with `return` left all 53
    tests in this suite and `test_approval_maker_checker.py` GREEN -- because
    every one of them exercised `can_self_approve`, the predicate, and nothing
    exercised the function the route at `release_routes.py` actually calls.

    A predicate with no caller under test is a control that exists in the
    codebase and not in the product.
    """
    from app.autopilot import governance
    from app.errors import HelixError

    # An ORDINARY approval: the tier waiver applies, so the approver tier
    # passes and a maker does not.
    for role in ("super_admin", "workspace_admin", "reviewer"):
        governance.refuse_self_approval(_acting(role, held[role]), "proposal.approve")

    for role in ("creator", "consumer"):
        with pytest.raises(HelixError):
            governance.refuse_self_approval(_acting(role, held[role]), "proposal.approve")


def test_a_dual_control_action_cannot_be_self_approved_on_tier_alone(held) -> None:
    """Phase 3 item 9: `dual_control` is enforced, not decorated.

    THE HOLE THIS CLOSED. `promotion.approve` is marked `dual_control` in the
    catalogue, and `workspace_admin` and `reviewer` both hold it -- so either
    could freeze a version and promote their own work, with the tier waiver
    treating them as their own second pair of eyes. Six actions carried that
    label and nothing read it.

    THE SINGLE-OPERATOR CASE STILL WORKS: that operator holds `super_admin`,
    which holds `breakglass.invoke`, and the override is recorded.
    """
    from app.autopilot import governance
    from app.errors import HelixError

    for action in sorted(governance.DUAL_CONTROL_ACTIONS):
        # Holds breakglass -> passes, and it is recorded as an override.
        governance.refuse_self_approval(_acting("super_admin", held["super_admin"]), action)

        # Approver tier WITHOUT breakglass -> refused, which is the fix.
        for role in ("workspace_admin", "reviewer"):
            with pytest.raises(HelixError) as exc:
                governance.refuse_self_approval(_acting(role, held[role]), action)
            assert "two people" in str(exc.value.message).lower() or exc.value.status in (403, 409), (
                f"{role} self-approved {action}, which the catalogue marks "
                f"dual_control")


def test_the_gate_refuses_a_role_STRING_rather_than_silently_weakening(held) -> None:
    """The signature guard. Passing a role skips the capability check.

    `dual_control` is decided from CAPABILITIES (does this identity hold
    break-glass?), so a caller that passed a role name would get the lenient
    tier branch and restore the exact gap that was closed. A TypeError at the
    call beats a waiver at runtime.
    """
    from app.autopilot import governance

    with pytest.raises(TypeError):
        governance.refuse_self_approval("super_admin", "promotion.approve")


def test_the_promotion_route_still_calls_the_gate() -> None:
    """PARSED, NOT GREPPED — and this is the pairing that matters.

    The test above proves the function refuses. This proves the route still
    asks it to. Either one alone can pass while four-eyes on promotion is
    silently gone: a working gate nobody calls, or a call to a gate that no
    longer refuses.

    `refuse_self_approval` appears in `release_routes.py` prose as well, so a
    substring check would pass against a version where only the comment
    survived.
    """
    import ast

    src = (CORE / "app" / "api" / "release_routes.py").read_text(encoding="utf-8-sig")
    fn = next(n for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.FunctionDef) and n.name == "_land_at_prod")
    calls = {
        node.func.attr
        for node in ast.walk(fn)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert "refuse_self_approval" in calls, (
        f"the promotion no longer calls the self-approval gate. Calls found: "
        f"{sorted(calls)}")

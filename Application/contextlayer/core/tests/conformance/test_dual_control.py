"""`dual_control` must be a control, not a label. HELIX-RBAC-PLAN Phase 3 · 9.

    contextlayer/core/.venv/Scripts/python -m pytest \
        contextlayer/core/tests/conformance/test_dual_control.py -q

WHAT WAS WRONG. `platform_action_catalogue.risk_class` admits four values, and
`dual_control` is the strongest -- the catalogue's way of saying "this needs two
people". Six Helix actions carry it: reveal a secret, promote to prod, publish,
share outside the org, approve a promotion, invoke break-glass.

**Nothing read the column.** The only `risk_class` references anywhere in the
product were Pulse's data-risk buckets, an unrelated concept that happens to
share the word. So the catalogue advertised two-person control on revealing a
secret and on promoting to production, and an auditor reading the catalogue
could not tell that apart from a control that worked.

WHY THE SET IS PINNED HERE RATHER THAN FETCHED. Helix never sees `risk_class`:
the capabilities seam returns action NAMES and nothing else. Adding a second
control-plane call to decide a question the first call already answered buys a
network dependency on the approval path, not a control -- and a dependency on
the approval path fails CLOSED, which means an outage in the control plane would
start refusing legitimate promotions.

So `governance.DUAL_CONTROL_ACTIONS` is a projection of the catalogue and this
file is the thing that keeps it honest. It is the same bargain `APPROVER_ROLES`
already makes with `platform_roles.can_approve`.
"""
from __future__ import annotations

import os
import pathlib
import re
import sys

import pytest

CORE = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CORE))


def _dsn() -> str | None:
    for var in ("PLATFORM_DATABASE_URL", "HELIX_DATABASE_URL", "DATABASE_URL"):
        if os.getenv(var):
            return os.environ[var]
    for env in (CORE / ".env", CORE.parents[1] / "agentfabric" / "backend" / ".env"):
        if env.exists():
            m = re.search(r'DATABASE_URL="?([^"\n]+)', env.read_text(encoding="utf-8"))
            if m:
                return m.group(1)
    return None


def _catalogue_dual_control() -> set[str] | None:
    """The live catalogue's answer, in Helix's LOCAL vocabulary."""
    dsn = _dsn()
    if not dsn:
        return None
    try:
        import psycopg
        con = psycopg.connect(
            dsn.replace("postgresql+psycopg://", "postgresql://"), connect_timeout=5)
    except Exception:
        return None
    with con, con.cursor() as q:
        q.execute("SELECT key FROM platform_action_catalogue "
                  " WHERE plane = 'helix' AND risk_class = 'dual_control'")
        # The client strips `helix.` at the seam, so the guards speak the local
        # name. Comparing qualified keys against local ones would produce a
        # green test on two disjoint sets.
        return {r[0].removeprefix("helix.") for r in q.fetchall()}


def test_the_pinned_set_matches_the_catalogue() -> None:
    from app.autopilot.governance import DUAL_CONTROL_ACTIONS

    live = _catalogue_dual_control()
    if live is None:
        pytest.skip("no reachable control-plane database")

    assert set(DUAL_CONTROL_ACTIONS) == live, (
        f"DUAL_CONTROL_ACTIONS is {sorted(DUAL_CONTROL_ACTIONS)} but the "
        f"catalogue marks {sorted(live)} dual_control. An action that gained "
        f"the risk class and not the constant is enforced by nothing, which is "
        f"the exact state this whole item existed to end.")


def test_the_set_is_not_emptied_to_make_the_equality_pass() -> None:
    """A guard against the cheapest way to green the test above.

    Equality with the catalogue is satisfied by BOTH being empty, and the
    catalogue is a table somebody can edit — so the set has to be pinned as
    non-trivial independently of what the table currently says.

    `promotion.approve` USED TO BE PINNED HERE and was removed by the owner
    (platform migration `0031_admin_promotes_own`), so that a Workspace Admin
    can promote their own product — matching AgentCore, where any admin
    publishes an agent to Prod alone. The tier still decides: `can_self_approve`
    refuses every role outside `APPROVER_ROLES`, so a Creator cannot. What
    survives is the RECORD — `self_approved` on the version, and the 0045 CHECK
    that admits the row only because it is set.
    """
    from app.autopilot.governance import DUAL_CONTROL_ACTIONS

    assert "secret.reveal" in DUAL_CONTROL_ACTIONS
    assert "product.promote.prod" in DUAL_CONTROL_ACTIONS
    assert "breakglass.invoke" in DUAL_CONTROL_ACTIONS
    assert len(DUAL_CONTROL_ACTIONS) >= 5


def test_a_creator_still_cannot_bless_their_own_release() -> None:
    """THE HALF THAT DID NOT MOVE, and the reason dropping the risk class was
    safe. Without the dual_control branch the decision falls to the tier, so
    the tier has to still refuse the role the whole gate exists for."""
    from app.autopilot.governance import APPROVER_ROLES, can_self_approve

    assert can_self_approve("creator") is False
    assert can_self_approve(None) is False
    assert can_self_approve("workspace_admin") is True
    assert "creator" not in APPROVER_ROLES


def test_the_gate_actually_reads_the_set() -> None:
    """PARSED, NOT GREPPED.

    A test that greps for `DUAL_CONTROL_ACTIONS` in the module passes while the
    name sits in a docstring and the branch has been deleted -- which is how two
    guards in this codebase passed against a mutation that removed them.
    """
    import ast

    src = (CORE / "app" / "autopilot" / "governance.py").read_text(encoding="utf-8")
    fn = next(n for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.FunctionDef) and n.name == "refuse_self_approval")
    reads = [n.id for n in ast.walk(fn)
             if isinstance(n, ast.Name) and n.id == "DUAL_CONTROL_ACTIONS"]
    assert reads, (
        "refuse_self_approval no longer reads DUAL_CONTROL_ACTIONS; the risk "
        "class is a label again")


def test_the_actions_with_no_surface_are_named_not_forgotten() -> None:
    """Three of the six are not reachable in Helix at all, and that is the truth.

    `secret.reveal`, `product.share.external` and `product.publish` are in the
    catalogue and granted to `super_admin`, and NO Helix route guards on any of
    them. They are not enforced here because there is nothing to enforce them
    on -- inventing a surface to satisfy a risk class would ship a feature to
    close an audit finding.

    This test exists so that the day one of them GETS a surface, the surface
    arrives with the gate rather than without it: it fails the moment a route
    starts guarding on one, which is the moment somebody has to decide.
    """
    from app.api import deps

    guarded = set(deps._ROLE_ACTIONS) if hasattr(deps, "_ROLE_ACTIONS") else set()
    src_dir = CORE / "app" / "api"
    reachable: set[str] = set()
    for f in src_dir.glob("*.py"):
        body = f.read_text(encoding="utf-8-sig")
        for action in ("secret.reveal", "product.share.external", "product.publish"):
            if f'requires("{action}")' in body:
                reachable.add(action)

    assert not reachable, (
        f"{sorted(reachable)} now has a route guard. It is `dual_control`, so "
        f"its write path needs `refuse_self_approval(acting, <action>)` before "
        f"it ships -- add it, then add the action to this test's allowance.")
    assert guarded is not None  # the import is the point: deps must still load

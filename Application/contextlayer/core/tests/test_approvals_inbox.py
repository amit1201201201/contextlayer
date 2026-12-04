"""The approvals inbox, and the two decisions Phase E closed out.

    contextlayer/core/.venv/Scripts/python -m pytest \
        contextlayer/core/tests/test_approvals_inbox.py -q

HELIX-RBAC-PLAN.md PART 6.7, PHASE E -- plus D2 and D4, which the plan said
"needs a nod" and which Phase E answers by giving `governance` a job.

WHAT THE INBOX IS FOR. Before `helix_approval_request`, Helix could answer
"what did I approve" but never "what is waiting for me": approval state lived
on nine tables and each recorded only `approved_by`, after the event. There was
no column naming the approver, so there was no query, so there was no screen.

D2 -- `domain_admin` deleted. The plan said "delete it from both files". It was
in EIGHT, including a live authorisation check in `model_routes.py` and the
`PERSONA_MATRIX`. Half-removing a role is worse than either extreme: gone from
one union and present in a live check is a branch nothing can reach and a
reader cannot rule out.

D4 -- `governance` assigned. It was declared in `AreaKey`, assigned to nobody,
and `pages/areas/Governance.tsx` shipped in the bundle regardless. It now holds
the inbox and the self-approved review, both approver-tier business.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

CORE = pathlib.Path(__file__).resolve().parents[1]
API = CORE / "app" / "api"
FRONTEND = CORE.parents[1] / "frontend" / "src" / "contextlayer"

APPROVER_TIER = {"super_admin", "workspace_admin", "reviewer"}
MAKER_TIER = {"creator", "consumer"}


def _src(p: pathlib.Path) -> str:
    return p.read_text(encoding="utf-8-sig")


# --------------------------------------------------------------------------
# Phase E -- the endpoint
# --------------------------------------------------------------------------

def test_the_inbox_endpoint_exists_and_is_mounted() -> None:
    routes = _src(API / "approval_routes.py")
    assert "/approvals/inbox" in routes
    assert "/approvals/self-approved" in routes
    main = _src(CORE / "app" / "main.py")
    assert "approval_router" in main, (
        "the approvals router is not registered; the endpoints exist and are "
        "unreachable")


def test_the_inbox_separates_the_three_queues() -> None:
    """One merged list buries the actionable half.

    "Awaiting you" is what you must decide, "unassigned" is what nobody owns,
    "you raised" is what you asked of somebody else. AgentCore's Approvals
    screen learned to separate them; this is the same lesson, not a new one.
    """
    src = _src(API / "approval_routes.py")
    for key in ("inbox", "unassigned", "raised"):
        assert f'"{key}"' in src, f"the inbox no longer returns a {key!r} list"


def test_unassigned_requests_are_surfaced_not_hidden() -> None:
    """A workspace mid-handover has no approver, so `request_to` is NULL.

    Hiding those makes the work invisible exactly when nobody owns it. The
    alternative -- refusing to record the request at all -- loses it outright.
    """
    src = _src(API / "approval_routes.py")
    assert "request_to IS NULL" in src, (
        "unassigned requests are no longer listed; work with no owner would "
        "vanish from every queue")


def test_the_queues_are_oldest_first_and_raised_is_newest_first() -> None:
    """A queue sorted newest-first hides what has waited longest."""
    src = _src(API / "approval_routes.py")
    assert "r.requested_at ASC" in src, "the pending queues are not oldest-first"
    assert "r.requested_at DESC" in src, "'you raised' is not newest-first"


def test_the_self_approved_review_is_approver_tier_only() -> None:
    """It lists, by name, everyone who blessed their own work.

    That is the approver tier's business. `grant.manage` is held by exactly
    reviewer, workspace_admin and super_admin.
    """
    src = _src(API / "approval_routes.py")
    block = src.split("def self_approved_review")[0].split("@router.get")[-1]
    assert 'requires("grant.manage")' in block, (
        "the self-approved review is not restricted to the approver tier")


def test_the_inbox_itself_is_not_approver_gated() -> None:
    """Every role can have RAISED something, and sees it in the same call.

    Gating the pair on an approver action would hide a person's own requests
    from them. Whose desk is decided by `request_to = :me`, which is an
    identity comparison, not a capability question.
    """
    src = _src(API / "approval_routes.py")
    block = src.split("def approvals_inbox")[0].split("@router.get")[-1]
    assert 'requires("lake.read")' in block, (
        "the inbox is gated on something other than basic read access; a "
        "creator would stop seeing what they raised")
    assert "request_to = :me" in src


# --------------------------------------------------------------------------
# D4 -- governance is a real area now
# --------------------------------------------------------------------------

def test_governance_is_reachable_by_the_approver_tier_and_nobody_else() -> None:
    """D4, now expressed against the DERIVED areas rather than a hand list.

    `_AREA_MATRIX` is gone (D3). Governance is reachable when the binding holds
    `grant.manage`, `access.recertify` or `role.grant` -- and asserting that
    against LIVE grants is what makes this a check rather than a restatement of
    the same dict from a second file.
    """
    from app.api.platform_routes import _areas_for

    grants = _role_actions()
    if grants is None:
        pytest.skip("no reachable control-plane database")

    for role in APPROVER_TIER:
        areas = _areas_for(grants[role], ("org.pwc.hr",))
        assert areas["governance"] != "none", (
            f"{role} cannot reach governance, where the approvals inbox and "
            f"the self-approved review live")
    for role in MAKER_TIER:
        areas = _areas_for(grants[role], ("org.pwc.hr",))
        assert areas["governance"] == "none", (
            f"{role} can reach governance; the self-approved review names "
            f"everyone who skipped review and is not theirs to read")


def test_every_area_the_frontend_declares_is_derivable() -> None:
    """An area with no actions behind it is a page nobody can ever reach.

    This is D4's general form and it survives D3: `governance` was declared in
    `AreaKey` and assigned to nobody, so `useAreaAccess` answered "none" for
    every persona while the page shipped in the bundle. Now the failure mode
    would be an area absent from `_AREA_ACTIONS`, which this catches.
    """
    from app.api.platform_routes import _AREA_ACTIONS

    types_ts = _src(FRONTEND / "lib" / "types.ts")
    block = types_ts.split("export type AreaKey =")[1].split("export")[0]
    declared = {line.strip().lstrip("| ").strip("'")
                for line in block.splitlines() if "'" in line}
    declared = {d for d in declared if d}

    missing = declared - set(_AREA_ACTIONS)
    assert not missing, (
        f"the frontend declares {sorted(missing)} but no actions make them "
        f"visible; they resolve to 'none' for every binding")


def _role_actions():
    """Every helix role's granted actions, from the control plane."""
    import os
    import re as _re

    dsn = None
    for var in ("HELIX_DATABASE_URL", "DATABASE_URL", "PLATFORM_DATABASE_URL"):
        if os.getenv(var):
            dsn = os.environ[var]
            break
    if not dsn:
        env = CORE.parents[1] / "agentfabric" / "backend" / ".env"
        if env.exists():
            # `[^"\s]` rather than `[^"\n]`: the DSN never contains
            # whitespace, and this avoids an escape that has to survive being
            # written through a shell heredoc.
            m = _re.search(r'DATABASE_URL="?([^"\s]+)',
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
            return {k: (v or []) for k, v in q.fetchall()}
    except Exception:
        return None


# --------------------------------------------------------------------------
# D2 -- domain_admin is gone, everywhere
# --------------------------------------------------------------------------

def test_domain_admin_is_gone_from_every_backend_surface() -> None:
    """It was in EIGHT files, not the two the plan named.

    A role that no binding can carry, left in a live authorisation check, is a
    branch that cannot be reached and cannot be ruled out by reading.
    """
    offenders = []
    for f in sorted((CORE / "app").rglob("*.py")):
        for i, line in enumerate(_src(f).splitlines(), 1):
            if "domain_admin" not in line:
                continue
            if any(m in line for m in ("IS GONE", "WAS IN", "WAS HERE")):
                continue          # the note explaining the removal
            offenders.append(f"{f.relative_to(CORE)}:{i}")
    assert not offenders, f"domain_admin is still live in: {offenders}"


def test_domain_admin_is_gone_from_the_frontend() -> None:
    offenders = []
    for f in sorted(FRONTEND.rglob("*.ts")) + sorted(FRONTEND.rglob("*.tsx")):
        for i, line in enumerate(_src(f).splitlines(), 1):
            if "domain_admin" in line and "WAS HERE" not in line:
                offenders.append(f"{f.relative_to(FRONTEND)}:{i}")
    assert not offenders, f"domain_admin is still declared in: {offenders}"


def test_the_persona_matrix_holds_only_roles_that_can_exist() -> None:
    from app.autopilot.governance import PERSONA_MATRIX

    # `root`, `service_account` and `autopilot` are actor kinds rather than
    # control-plane roles, and are legitimately here.
    personas = set(PERSONA_MATRIX) - {"root", "service_account", "autopilot"}
    assert personas == APPROVER_TIER | MAKER_TIER, (
        f"PERSONA_MATRIX describes {sorted(personas)}; the control plane's "
        f"helix roles are {sorted(APPROVER_TIER | MAKER_TIER)}")

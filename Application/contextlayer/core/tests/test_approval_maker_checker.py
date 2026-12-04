"""Maker/checker for Helix, following AgentCore. Phases A, B and C.

    contextlayer/core/.venv/Scripts/python -m pytest \
        contextlayer/core/tests/test_approval_maker_checker.py -q

HELIX-RBAC-PLAN.md PART 6. Three pieces, and each is a separate failure mode:

  A  helix_approval_request -- one record, with `request_to` naming the
     approver when the request is MADE. Helix could answer "what did I
     approve" but never "what awaits my decision".
  B  the approver resolver -- workspace admin of the scope, falling back to
     the org's super admin. AgentCore's rule, ported rather than re-derived.
  C  the self-approval gate -- only an approver-tier role may bless its own
     work. `self_approved` shipped gated by nothing.

WHAT IS DELIBERATELY NOT ASSERTED HERE. Nothing writes the table yet; Phase D
moves the nine surfaces onto it. These tests pin the record's CONSTRAINTS, the
resolver's ROUTING and the gate's TIER -- the three things Phase D will depend
on being true.
"""

from __future__ import annotations

import os
import pathlib
import re
import sys
import uuid

import pytest

CORE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE))

TABLE = "helix_approval_request"


# --------------------------------------------------------------------------
# Phase C -- the gate. No database, no control plane; it is a tier check.
# --------------------------------------------------------------------------

@pytest.mark.parametrize("role,allowed", [
    ("super_admin", True),
    ("workspace_admin", True),
    ("reviewer", True),
    ("creator", False),
    ("consumer", False),
    ("", False),
    (None, False),
    ("domain_admin", False),      # D2's phantom: never issuable, never allowed
])
def test_only_the_approver_tier_may_self_approve(role, allowed) -> None:
    from app.autopilot.governance import can_self_approve

    assert can_self_approve(role) is allowed


def test_the_gate_matches_the_control_planes_can_approve_flag() -> None:
    """The tier is not a second list; it is `platform_roles.can_approve`.

    A hand-maintained set here would drift from the catalogue the first time a
    role's approval rights changed -- which is D3's defect, one layer down.
    """
    from app.autopilot.governance import APPROVER_ROLES

    held = _can_approve_roles()
    if held is None:
        pytest.skip("no reachable control-plane database")
    assert set(APPROVER_ROLES) == held, (
        f"APPROVER_ROLES is {sorted(APPROVER_ROLES)} but platform_roles says "
        f"{sorted(held)} can approve; the gate and the catalogue disagree")


def _acting(role: str, *caps: str):
    """An ActingPrincipal with no request behind it -- the gate reads two fields."""
    from app.autopilot.governance import ActingPrincipal

    return ActingPrincipal(principal=None, role=role, capabilities=frozenset(caps))


def test_a_creator_is_refused_not_merely_discouraged() -> None:
    """The enforcing half raises; a caller cannot forget to check the boolean."""
    from app.autopilot.governance import refuse_self_approval

    # An ORDINARY approval -- the tier decides, as it always did.
    refuse_self_approval(_acting("workspace_admin"), "proposal.approve")
    with pytest.raises(Exception):
        refuse_self_approval(_acting("creator"), "proposal.approve")


def test_an_admin_may_promote_their_own_product() -> None:
    """THE OWNER'S RULE, matching AgentCore.

    This asserted the opposite. `promotion.approve` was `dual_control`, so an
    approver tier was not enough and a Workspace Admin could not ship work they
    had frozen themselves — while in AgentCore, on the same database, any admin
    publishes an agent to Prod with no request and no reviewer at all. Platform
    migration `0031_admin_promotes_own` drops the risk class and hands the
    decision back to the tier.

    Rewritten rather than deleted, because what the rule became still needs
    pinning: the tier decides, and the tier excludes the maker it was written
    for.
    """
    from app.autopilot.governance import refuse_self_approval

    # No exception: the approver tier is its own second pair of eyes now.
    refuse_self_approval(_acting("workspace_admin", "promotion.approve"),
                         "promotion.approve")
    refuse_self_approval(_acting("super_admin", "*"), "promotion.approve")

    # AND THE FLOOR HOLDS. A creator holds `promotion.request`, never
    # `promotion.approve` — the checker half is what they do not have.
    with pytest.raises(Exception):
        refuse_self_approval(_acting("creator", "promotion.request"),
                             "promotion.approve")


def test_the_tier_is_still_not_enough_for_the_actions_that_kept_it() -> None:
    """Dropping ONE action must not have emptied the branch.

    `secret.reveal` and `product.share.external` are still `dual_control`, and
    an approver tier alone must still be refused on them — otherwise the
    promotion change quietly disabled the rule for everything.
    """
    from app.autopilot.governance import refuse_self_approval

    for action in ("secret.reveal", "product.share.external"):
        with pytest.raises(Exception):
            refuse_self_approval(_acting("workspace_admin", "grant.manage"), action)

    # ...and break-glass is still the way through, because a gate nobody can
    # pass is an unreachable stage rather than a strong control. `super_admin`
    # holds `breakglass.invoke` and nothing else does.
    refuse_self_approval(_acting("super_admin", "breakglass.invoke"), "secret.reveal")
    # The dev capability map's wildcard, so a laptop behaves like a deployment.
    refuse_self_approval(_acting("super_admin", "*"), "secret.reveal")


def test_the_action_cannot_be_omitted() -> None:
    """Omitting it would silently take the lenient branch, so it is required."""
    from app.autopilot.governance import refuse_self_approval

    with pytest.raises(TypeError):
        refuse_self_approval(_acting("workspace_admin"))       # no action

    # And passing the ROLE where the principal goes -- the mistake that emptied
    # the nav rail once already -- is refused loudly rather than silently read
    # as an object with no capabilities.
    with pytest.raises(TypeError):
        refuse_self_approval("workspace_admin", "promotion.approve")


# --------------------------------------------------------------------------
# Phase B -- routing. The control plane is stubbed: what is under test is the
# ORDER and the EXACTNESS, not the HTTP call.
# --------------------------------------------------------------------------

def test_the_workspace_admin_wins_over_the_org_super_admin(monkeypatch) -> None:
    from app.api import approver as a

    ws_admin, org_admin = str(uuid.uuid4()), str(uuid.uuid4())

    def _holders(org_id, role, scope_path):
        if role == "workspace_admin" and scope_path == "org.acme.hr":
            return [{"subject_id": ws_admin}]
        if role == "super_admin" and scope_path == "org.acme":
            return [{"subject_id": org_admin}]
        return []

    monkeypatch.setattr(a, "_holders", _holders)
    assert a.resolve_approver("o", "org.acme.hr") == uuid.UUID(ws_admin)


def test_the_org_super_admin_is_the_fallback_not_the_default(monkeypatch) -> None:
    """A workspace with no admin routes upward. One with an admin never does."""
    from app.api import approver as a

    org_admin = str(uuid.uuid4())

    def _holders(org_id, role, scope_path):
        return [{"subject_id": org_admin}] if role == "super_admin" else []

    monkeypatch.setattr(a, "_holders", _holders)
    assert a.resolve_approver("o", "org.acme.hr") == uuid.UUID(org_admin)


def test_the_scope_asked_for_is_exact_never_an_ancestor(monkeypatch) -> None:
    """THE PROPERTY THAT MATTERS MOST.

    An ancestry match would route every workspace's approvals to the org's
    super admin and bury the queue. The fallback is a SECOND EXACT query at a
    higher scope; it is not a widening of the first.
    """
    from app.api import approver as a

    asked: list[tuple[str, str]] = []

    def _holders(org_id, role, scope_path):
        asked.append((role, scope_path))
        return []

    monkeypatch.setattr(a, "_holders", _holders)
    a.resolve_approver("o", "org.acme.hr")

    assert asked == [("workspace_admin", "org.acme.hr"),
                     ("super_admin", "org.acme")], asked
    for _, path in asked:
        assert "%" not in path and "*" not in path, "a wildcard scope was asked for"


def test_the_requester_is_never_their_own_approver(monkeypatch) -> None:
    """Excluded during resolution, not filtered afterwards.

    Filtering after the fact turns "there was a second admin" into None, and
    the request then looks unassignable when it was not.
    """
    from app.api import approver as a

    me, other = str(uuid.uuid4()), str(uuid.uuid4())

    def _holders(org_id, role, scope_path):
        return ([{"subject_id": me}, {"subject_id": other}]
                if role == "workspace_admin" else [])

    monkeypatch.setattr(a, "_holders", _holders)
    got = a.resolve_approver("o", "org.acme.hr", exclude_principal_id=me)
    assert got == uuid.UUID(other), "the second admin should have been chosen"


def test_an_outage_records_the_request_unassigned(monkeypatch) -> None:
    """None, not a raise, and not a guess.

    A request that cannot be routed is still a request. Refusing to record it
    loses the work; guessing an approver sends it to the wrong desk.
    """
    from app.api import approver as a

    def _down(org_id, role, scope_path):
        raise ConnectionError("control plane is down")

    monkeypatch.setattr(a, "_holders", _down)
    assert a.resolve_approver("o", "org.acme.hr") is None


def test_an_unprojected_scope_resolves_to_nobody(monkeypatch) -> None:
    from app.api import approver as a

    def _boom(org_id, role, scope_path):       # must never be reached
        raise AssertionError("the control plane was asked without a scope")

    monkeypatch.setattr(a, "_holders", _boom)
    assert a.resolve_approver("o", None) is None
    assert a.resolve_approver(None, "org.acme.hr") is None


def test_reviewer_is_not_an_automatic_addressee() -> None:
    """A reviewer APPROVES but is not the default desk -- Part 6.2.

    Running a workspace is the admin's job. If `reviewer` were in the routing
    order it would take precedence over the workspace admin at the same scope,
    and the admin would stop seeing their own queue.
    """
    from app.api.approver import _ROUTING_ORDER

    assert "reviewer" not in _ROUTING_ORDER
    assert _ROUTING_ORDER == ("workspace_admin", "super_admin")


# --------------------------------------------------------------------------
# Phase A -- the record. These need the database; the constraints are the
# point and only PostgreSQL can judge them.
# --------------------------------------------------------------------------

def _dsn() -> str | None:
    for var in ("HELIX_DATABASE_URL", "DATABASE_URL", "PLATFORM_DATABASE_URL"):
        if os.getenv(var):
            return os.environ[var]
    for env in (CORE / ".env", CORE.parents[1] / "agentfabric" / "backend" / ".env"):
        if env.exists():
            m = re.search(r'DATABASE_URL="?([^"\n]+)', env.read_text(encoding="utf-8"))
            if m:
                return m.group(1)
    return None


def _connect():
    dsn = _dsn()
    if not dsn:
        return None
    try:
        import psycopg
        return psycopg.connect(
            dsn.replace("postgresql+psycopg://", "postgresql://"), connect_timeout=5)
    except Exception:
        return None


def _can_approve_roles() -> set[str] | None:
    con = _connect()
    if con is None:
        return None
    with con, con.cursor() as q:
        q.execute("SELECT key FROM platform_roles "
                  " WHERE app = 'helix' AND can_approve")
        return {r[0] for r in q.fetchall()}


def _org() -> str | None:
    con = _connect()
    if con is None:
        return None
    with con, con.cursor() as q:
        q.execute("SELECT id FROM platform_organizations LIMIT 1")
        row = q.fetchone()
        return str(row[0]) if row else None


def _insert(q, org, **over):
    cols = dict(org_id=org, subject_type="product_version",
                subject_id=str(uuid.uuid4()), requested_by=str(uuid.uuid4()),
                request_to=str(uuid.uuid4()), decision="pending")
    cols.update(over)
    keys = ",".join(cols)
    vals = ",".join(f"%({c})s" for c in cols)
    q.execute(f"INSERT INTO {TABLE} ({keys}) VALUES ({vals})", cols)


@pytest.fixture()
def db():
    con = _connect()
    if con is None:
        pytest.skip("no reachable database")
    org = None
    with con.cursor() as q:
        q.execute("SELECT to_regclass(%s)", (f"public.{TABLE}",))
        if q.fetchone()[0] is None:
            con.close()
            pytest.skip(f"{TABLE} does not exist; run migration 0047")
        q.execute("SELECT id FROM platform_organizations LIMIT 1")
        row = q.fetchone()
        org = str(row[0]) if row else None
    if org is None:
        con.close()
        pytest.skip("no organisation to attach a request to")
    yield con, org
    con.rollback()
    con.close()


def test_a_request_addressed_to_its_own_maker_is_refused(db) -> None:
    """Four eyes, said ONCE in the record instead of nine times in nine tables."""
    con, org = db
    me = str(uuid.uuid4())
    with con.cursor() as q:
        with pytest.raises(Exception) as exc:
            _insert(q, org, requested_by=me, request_to=me)
        assert "four_eyes" in str(exc.value), str(exc.value)[:200]


def test_the_same_maker_may_self_approve_when_it_says_so(db) -> None:
    """The exception is representable, and the row records that it was used."""
    con, org = db
    me = str(uuid.uuid4())
    with con.cursor() as q:
        _insert(q, org, requested_by=me, request_to=me, self_approved=True)


def test_two_pending_requests_for_one_subject_are_refused(db) -> None:
    """Two people deciding the same thing independently; the second silently wins."""
    con, org = db
    subject = str(uuid.uuid4())
    with con.cursor() as q:
        _insert(q, org, subject_id=subject)
        with pytest.raises(Exception) as exc:
            _insert(q, org, subject_id=subject)
        assert "one_pending_per_subject" in str(exc.value), str(exc.value)[:200]


def test_an_unknown_subject_type_is_refused(db) -> None:
    """A typo'd subject is a row nobody can find and no query counts."""
    con, org = db
    with con.cursor() as q:
        with pytest.raises(Exception) as exc:
            _insert(q, org, subject_type="not_a_real_surface")
        assert "subject_type" in str(exc.value), str(exc.value)[:200]


def test_a_decided_request_must_name_its_reviewer(db) -> None:
    """Otherwise an access review cannot tell an approval from a default."""
    con, org = db
    with con.cursor() as q:
        with pytest.raises(Exception) as exc:
            _insert(q, org, decision="approved")
        assert "decided_has_reviewer" in str(exc.value), str(exc.value)[:200]


def test_the_record_is_tenant_isolated(db) -> None:
    """An approval queue that leaks across organisations is worse than none.

    Four helix tables carry no row-level security; this must not become the
    fifth.
    """
    con, _ = db
    with con.cursor() as q:
        q.execute("SELECT relrowsecurity, relforcerowsecurity "
                  "  FROM pg_class WHERE relname = %s", (TABLE,))
        enabled, forced = q.fetchone()
        assert enabled and forced, (
            f"{TABLE} RLS enabled={enabled} forced={forced}; both must be true")
        q.execute("SELECT qual FROM pg_policies WHERE tablename = %s", (TABLE,))
        quals = [str(r[0]) for r in q.fetchall()]
        assert any("helix_current_org()" in qq for qq in quals), quals


def test_the_subject_types_are_the_eleven_surfaces(db) -> None:
    """The CHECK list must not drift from the surfaces it exists to cover.

    Ten since migration 0058: `helix_pulse_runs` carries `requested_by` and a
    human decision, and this test firing at 10-vs-9 is exactly how that gate's
    absence from the approval spine was caught.

    Eleven since 0064: `helix_edge_type_registry` gained `approved_by`, because
    a verb the engine minted was live the instant it was inserted and could
    never be retired. This test caught that too — the column was added and the
    subject type was not, which would have left a surface approvable in the
    schema and absent from the spine.

    The count moves ONLY together with the CHECK list and `SUBJECT_TYPES`.
    """
    from app.api import approver  # noqa: F401  -- import guard only
    from app.api.approval_record import SUBJECT_TYPES

    con, _ = db
    with con.cursor() as q:
        q.execute("""
            SELECT count(DISTINCT table_name) FROM information_schema.columns
             WHERE table_name LIKE 'helix\\_%%' AND column_name IN
                   ('approved_by','requested_by','reviewed_by',
                    'self_approved','promoted_by')
               AND table_name <> %s
        """, (TABLE,))
        surfaces = q.fetchone()[0]
    assert surfaces == 11, (
        f"{surfaces} helix tables now carry approval columns, not 11; the "
        f"subject_type CHECK (0058/0059) and approval_record.SUBJECT_TYPES "
        f"need the same change")
    # ELEVEN subject types over TEN helix tables, and the difference is
    # deliberate: `model_registration` (0059) audits rows that live in
    # `platform_model_registry` — a shared, non-helix table this column
    # heuristic can never count.
    # THIRTEEN since 0084: `product_deletion` governs a product (and the versions
    # it names in `payload`), and adds no approval columns to any helix table --
    # the decision lives on the spine row alone -- so the table count stays 11.
    assert "product_deletion" in SUBJECT_TYPES and "lake_deletion" in SUBJECT_TYPES   # 0084, 0085
    assert len(SUBJECT_TYPES) == 14 and "model_registration" in SUBJECT_TYPES, (
        "approval_record.SUBJECT_TYPES has drifted from the surfaces the "
        "database carries")
    assert "pulse_run" in SUBJECT_TYPES
    # The twelfth (0064). `helix_edge_type_registry` IS helix-prefixed and so
    # IS counted above — which is why the table count moved to 11 and this one
    # to 12: the gap between them stays exactly one, and it is
    # `model_registration`.
    assert "edge_type" in SUBJECT_TYPES


# --------------------------------------------------------------------------
# D13 -- may a Workspace Admin author AND approve? Settled 2026-08-22.
# --------------------------------------------------------------------------

def test_a_workspace_admin_may_approve_its_own_work_and_it_is_recorded() -> None:
    """THE D13 DECISION, REOPENED BY THE OWNER — and what replaced it.

    §4.4 asked whether this role must be split because it can author and
    approve. It answered that the boundary is `product.publish`, which it does
    not hold. Migration 0023 grants it `promotion.approve` anyway, so it could
    freeze a version and promote its own — and `dual_control` was the answer to
    that: refused, whatever the tier.

    The owner has since decided the other way, against AgentCore as the
    reference: there, any admin publishes an agent to Prod with no request and
    no reviewer, and a Workspace Admin building a product in their own
    workspace is that same person. Platform migration `0031_admin_promotes_own`
    drops the risk class.

    THE ROLE IS STILL NOT SPLIT, and the control that remains is a RECORD
    rather than a refusal: the promotion writes `self_approved` on the version,
    the CHECK from 0045 admits the row only because it is set, and one query
    answers "which releases skipped review". AgentCore has no equivalent — four
    of its five Prod deployments carry no approval row at all.
    """
    from app.autopilot.governance import refuse_self_approval

    ws = _acting("workspace_admin", "promotion.approve", "lake.compile")

    # Approving another person's promotion never reaches this gate — the caller
    # only calls it when the identities match. What is pinned here is the case
    # that DOES reach it, and it is now allowed.
    refuse_self_approval(ws, "promotion.approve")

    # And an ordinary approval is still governed by the tier, unchanged.
    refuse_self_approval(ws, "proposal.approve")

    # THE RECORD IS THE CONTROL NOW, so the caller must still compute and store
    # the flag. A promotion that stopped writing it would leave the refusal
    # gone AND the audit gone.
    src = (CORE / "app" / "api" / "release_routes.py").read_text(encoding="utf-8")
    seg = src[src.index("def _land_at_prod("):]
    seg = seg[: seg.index(chr(10) + "@router.")]
    assert "version.created_by == scoped.principal.user_id" in seg, (
        "the promoter is no longer compared against the freezer, so "
        "`self_approved` cannot be true and the skipped-review query is empty"
    )
    assert "self_approved = :self" in seg, (
        "the promotion no longer writes self_approved onto the version"
    )


def test_the_single_operator_workspace_still_reaches_prod() -> None:
    """The consequence D13 accepts, asserted so it is not discovered as a bug.

    Migration 0045 exists because a one-person deployment could not promote
    anything. That case survives: the operator holds `super_admin`, which holds
    `breakglass.invoke`, and the promotion is recorded as a self-approval.
    """
    from app.autopilot.governance import refuse_self_approval

    refuse_self_approval(_acting("super_admin", "breakglass.invoke"),
                         "promotion.approve")

"""The maker/checker lines, asserted as REFUSALS. Phase 3 item 8.

    contextlayer/core/.venv/Scripts/python -m pytest \
        contextlayer/core/tests/test_separations_are_negative.py -q

WHY NEGATIVE. Every other test in this area asks "can the right person do the
thing", and a permission model that granted everything to everybody would pass
all of them. The separations are the product's actual claim, and a separation
is only ever visible as a refusal.

WHY THE LIVE CATALOGUE. `governance.check()` consults the persona matrix FIRST
and then lets the capability set overrule it -- deliberately, because in a
deployment with a control plane `acting.role` is `"consumer"` for everybody and
the matrix alone would 404 the entire product. So a test that hand-writes a
capability set is testing the matrix, not the system: it can assert a refusal
that the real grants overturn. These read `platform_role_actions` and use what
each role actually holds.

The plan's Phase 1 gate says this in as many words: "the permissive dev map is
why a wrong conclusion about D1 was plausible for three days."

WHAT THIS FOUND. `reviewer` holds `proposal.approve`, which is in
`_VERB_CAPABILITY["approve_plan"]`, so the capability vote overturns the
matrix's `approve_plan: False` -- see the test that pins it. That is the
intended design (a reviewer approving somebody else's plan is the job) and it
is asserted here so the interaction between the two layers is written down
rather than rediscovered.
"""
from __future__ import annotations

import os
import pathlib
import re
import sys

import pytest

CORE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE))


# --------------------------------------------------------------------------
# The real grants
# --------------------------------------------------------------------------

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


def _role_actions() -> dict[str, list[str]] | None:
    """`role -> the actions it holds`, in Helix's LOCAL vocabulary."""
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
        q.execute("""
            SELECT r.key, a.action_key FROM platform_role_actions a
              JOIN platform_roles r ON r.id = a.role_id
             WHERE r.app = 'helix'
        """)
        out: dict[str, list[str]] = {}
        for role, action in q.fetchall():
            out.setdefault(role, []).append(action.removeprefix("helix."))
    return out


def _acting(role: str, grants: dict[str, list[str]]):
    from app.autopilot.governance import ActingPrincipal

    return ActingPrincipal(principal=None, role=role,
                           capabilities=frozenset(grants.get(role, ())))


@pytest.fixture(scope="module")
def grants():
    g = _role_actions()
    if g is None:
        pytest.skip("no reachable control-plane database")
    return g


def _refuses(acting, action, **kw) -> bool:
    from app.autopilot import governance
    from app.errors import HelixError

    try:
        governance.check(acting, action, **kw)
    except HelixError:
        return True
    return False


# --------------------------------------------------------------------------
# Reviewer cannot author
# --------------------------------------------------------------------------

def test_a_reviewer_cannot_author(grants) -> None:
    """The separation the whole tier exists for.

    A reviewer who could reshape a plan would be approving one they had
    edited, which is the single thing this gate is for. `governance.py` says
    so in the persona matrix and the grants agree: `reviewer` holds no
    `lake.compile`, which is what authoring resolves to.
    """
    r = _acting("reviewer", grants)
    assert "lake.compile" not in r.capabilities, (
        "reviewer now holds lake.compile; it can author and approve the same "
        "plan, and the matrix's `revise_plan: False` no longer decides anything")
    assert _refuses(r, "revise_plan")
    assert _refuses(r, "post_brief")
    assert _refuses(r, "execute")


def test_a_reviewer_may_still_approve_somebody_elses_work(grants) -> None:
    """The counterpart. A separation that refuses the job is not a separation.

    THE TWO LAYERS INTERACT HERE and it is worth being explicit: the persona
    matrix says `approve_plan: False` for reviewer, and the capability vote
    overturns it because `proposal.approve` is in `_VERB_CAPABILITY`. That is
    the intended production behaviour -- the matrix is the dev expression of
    the policy and the grants are the deployed one -- and it is pinned so the
    override is a design, not a surprise found later.
    """
    r = _acting("reviewer", grants)
    assert "proposal.approve" in r.capabilities
    assert not _refuses(r, "approve_plan")
    assert not _refuses(r, "decide_mediation")


# --------------------------------------------------------------------------
# Creator cannot approve
# --------------------------------------------------------------------------

def test_a_creator_cannot_approve_a_promotion(grants) -> None:
    """The maker never signs off the release.

    `creator` holds `promotion.request` and not `promotion.approve` -- request
    and approve are two actions precisely so one identity can hold the first
    without the second.
    """
    c = _acting("creator", grants)
    assert "promotion.request" in c.capabilities
    assert "promotion.approve" not in c.capabilities
    assert _refuses(c, "approve_promotion")
    assert not _refuses(c, "request_promotion")


def test_a_creator_may_approve_its_own_PLAN_and_that_is_not_the_hole(grants) -> None:
    """Stated because it looks like one.

    `approve_plan: "own"` lets a creator bless its own compile. Dev is an
    ungated lake and the plan approval is the operator's own approval against
    it -- routing it through the approval engine would make `approver != actor`
    refuse every plan approval in the product. The gate that matters is
    promotion, and the test above is it.
    """
    c = _acting("creator", grants)
    assert not _refuses(c, "approve_plan", owns_resource=True)


# --------------------------------------------------------------------------
# Consumer cannot see a draft
# --------------------------------------------------------------------------

def test_a_consumer_is_told_404_not_403(grants) -> None:
    """Existence does not leak. A 403 confirms the resource is real.

    The same rule the product picker follows, where an unentitled product is
    omitted rather than greyed out.
    """
    from app.autopilot import governance
    from app.errors import HelixError

    c = _acting("consumer", grants)
    for verb in ("open_thread", "post_brief", "revise_plan", "approve_plan",
                 "execute", "request_promotion", "approve_promotion"):
        with pytest.raises(HelixError) as exc:
            governance.check(c, verb)
        assert exc.value.status == 404, (
            f"a consumer asking to {verb} got {exc.value.status}, which confirms "
            f"the draft exists")


def test_a_consumer_holds_only_consumption(grants) -> None:
    """The 404 above is only honest while the grants agree with it.

    `not_found` is raised from the matrix BEFORE the capability vote, so
    granting a consumer an authoring action would not change the refusal at
    all -- the test above would keep passing while the grant made the product's
    claim untrue. The grant is therefore asserted separately from the refusal.
    """
    c = _acting("consumer", grants)
    # PAGE PERMISSIONS ARE NOT VERBS, and this assertion is about verbs.
    #
    # `view_<area>_page` (platform migration 0032) decides which screens the
    # rail offers, the way Agent Fabric's `view_*_page` actions always have.
    # A consumer holding `view_observability_page` can OPEN the ledger — which
    # is exactly what `ledger.read` already let them do — and it authorises no
    # verb, so it cannot make the 404 below dishonest. Excluded by shape rather
    # than by name, so the tenth page needs no edit here.
    verbs = {a for a in c.capabilities
             if not (a.startswith("view_") and a.endswith("_page"))}
    assert verbs <= {"product.consume", "ledger.read"}, (
        f"consumer now holds the verbs {sorted(verbs)}; the matrix still answers "
        f"404 to every verb, so the extra grant is unreachable and misleading")


# --------------------------------------------------------------------------
# The identities that may not act at all
# --------------------------------------------------------------------------

def test_a_service_account_is_refused_before_any_resource_is_touched() -> None:
    """Machines consume through the Gateway; they do not brief.

    Refused in `resolve()`, ahead of every lookup, so an identity that may not
    act at all cannot produce a partial side effect first.
    """
    import uuid

    from app.autopilot import governance
    from app.db.session import Principal
    from app.errors import HelixError

    p = Principal(user_id=uuid.uuid4(), org_id=uuid.uuid4(),
                  actor_kind="service_account")

    class _Caps:
        def capabilities_for(self, principal):        # noqa: ARG002
            raise AssertionError("capabilities were resolved for a service account")

    with pytest.raises(HelixError):
        governance.resolve(p, capabilities_client=_Caps())


def test_the_synthetic_superuser_cannot_act_through_a_delegate() -> None:
    """An identity with no row in the person directory cannot be attributed.

    AgentCore mints an all-zeros principal for `root`. Dual attribution is the
    guarantee, so this is a hard refusal rather than a permission check.
    """
    import uuid

    from app.autopilot import governance
    from app.db.session import Principal
    from app.errors import HelixError

    p = Principal(user_id=uuid.UUID(int=0), org_id=uuid.uuid4())
    assert p.is_synthetic

    class _Caps:
        def capabilities_for(self, principal):        # noqa: ARG002
            raise AssertionError("capabilities were resolved for the synthetic root")

    with pytest.raises(HelixError):
        governance.resolve(p, capabilities_client=_Caps())


# --------------------------------------------------------------------------
# The gate: every refusal above must be a refusal, not an empty set
# --------------------------------------------------------------------------

def test_no_role_is_refused_everything(grants) -> None:
    """A separation suite passes trivially against a role that holds nothing.

    If a lookup broke and every capability set came back empty, every negative
    assertion in this file would still pass -- and the suite would report the
    separations as proven while the product was simply denying everybody.
    """
    for role in ("super_admin", "workspace_admin", "creator", "reviewer", "consumer"):
        assert grants.get(role), f"{role} holds no actions at all; the grants did not load"

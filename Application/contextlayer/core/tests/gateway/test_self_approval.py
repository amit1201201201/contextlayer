"""Maker is not checker — and the one identity allowed to be both.

`approve_service_account` refuses an owner approving their own robot, so
registration cannot approve itself. That rule had **no test at all**: the suite
was green with 1518 passing while nothing exercised either branch, which is how
a governance control comes to be quietly removed by an edit that looks
unrelated.

The exception is the workspace-wide capability (`*`). A single-operator
workspace has nobody else to ask, and a control that cannot be satisfied stops
being a control -- it becomes a product that cannot register an agent, and it
gets worked around somewhere nobody is recording. So it is permitted to the one
identity that could grant itself the capability anyway, and it is written down.

These use a fake session rather than a database, because what is being tested is
the DECISION, and a test that needs Postgres to assert a policy branch is a test
that gets skipped on the machine where somebody changes the policy.
"""

from __future__ import annotations

import inspect
import uuid

import pytest

from app.gateway import identity

ORG = uuid.uuid4()
OWNER = uuid.uuid4()
SOMEBODY_ELSE = uuid.uuid4()
ACCOUNT = uuid.uuid4()


class FakeSession:
    """The two statements `approve_service_account` runs, and nothing else."""

    def __init__(self, owner_user_id):
        self.owner_user_id = owner_user_id
        self.activated_by: uuid.UUID | None = None

    def execute(self, statement, params=None):
        sql = " ".join(str(statement).split())
        params = params or {}
        if sql.startswith("SELECT owner_user_id"):
            row = type("Row", (), {"owner_user_id": self.owner_user_id,
                                   "status": "pending_approval"})()
            return type("R", (), {"first": staticmethod(lambda: row)})()
        if sql.startswith("UPDATE helix_service_accounts"):
            self.activated_by = params.get("by")
            return type("R", (), {"rowcount": 1})()
        raise AssertionError(f"unexpected statement: {sql[:70]}")


def _scoped(owner_user_id):
    session = FakeSession(owner_user_id)
    return type("Scoped", (), {"session": session, "org_id": ORG})()


class TestTheRuleStillHolds:
    def test_an_owner_cannot_approve_their_own(self):
        scoped = _scoped(OWNER)
        with pytest.raises(identity.ConsumerDenied) as exc:
            identity.approve_service_account(
                scoped, account_id=ACCOUNT, approved_by=OWNER)

        assert exc.value.code == "consumption.self_approval"
        # And nothing was activated on the way to refusing.
        assert scoped.session.activated_by is None

    def test_grant_manage_alone_does_not_unlock_it(self):
        """`workspace_admin` and `reviewer` hold `grant.manage` as well.

        If the override were keyed on the capability that already reaches these
        routes, every admin would self-approve and the rule would apply to
        nobody. It is keyed on `breakglass.invoke`, which in the platform's
        role catalogue belongs to `super_admin` alone.
        """
        from app.autopilot import governance

        assert "breakglass.invoke" in governance.BREAKGLASS_CAPABILITIES
        assert "grant.manage" not in governance.BREAKGLASS_CAPABILITIES
        assert "promotion.approve" not in governance.BREAKGLASS_CAPABILITIES

    def test_the_wildcard_is_accepted_too_but_is_not_the_only_key(self):
        """The laptop path and the real one must both work.

        The dev capability map gives `super_admin` a wildcard; a control plane
        returns an ENUMERATED list with no wildcard in it. Checking only `*`
        works on a developer machine and silently fails against a real control
        plane -- the worse failure, because it looks fixed.
        """
        from app.autopilot import governance

        assert governance.BREAKGLASS_CAPABILITIES == ("breakglass.invoke", "*")

    def test_every_gate_reads_the_same_rule(self):
        """Three gates now carry this exception. They must not drift.

        Copy the condition into each and one of them gets updated alone -- which
        is the defect that produced a filter on the async model reader and not
        the sync one, in this same codebase, this same week.
        """
        from app.api import consumer_routes

        for fn in (consumer_routes.approve_consumer,
                   consumer_routes.request_grant,
                   consumer_routes.approve_grant):
            src = inspect.getsource(fn)
            assert "_override_authority(" in src, f"{fn.__name__} re-implements the rule"
            assert '"breakglass.invoke"' not in src, (
                f"{fn.__name__} names the capability itself instead of asking "
                f"the one helper -- that is how three gates come to disagree"
            )

    def test_somebody_else_approving_is_not_a_self_approval(self):
        scoped = _scoped(OWNER)
        assert identity.approve_service_account(
            scoped, account_id=ACCOUNT, approved_by=SOMEBODY_ELSE) is False
        assert scoped.session.activated_by == SOMEBODY_ELSE


class TestTheException:
    def test_the_owner_may_approve_when_it_is_allowed(self):
        scoped = _scoped(OWNER)
        assert identity.approve_service_account(
            scoped, account_id=ACCOUNT, approved_by=OWNER,
            allow_self_approval=True) is True
        assert scoped.session.activated_by == OWNER

    def test_it_reports_the_self_approval_rather_than_succeeding_silently(self):
        """The return value is the whole point.

        An exception to a control that leaves no trace is not an exception, it
        is a hole. The caller writes this into the ledger; if it returned None
        there would be nothing to write.
        """
        assert identity.approve_service_account(
            _scoped(OWNER), account_id=ACCOUNT, approved_by=OWNER,
            allow_self_approval=True) is True
        assert identity.approve_service_account(
            _scoped(OWNER), account_id=ACCOUNT, approved_by=SOMEBODY_ELSE,
            allow_self_approval=True) is False


class TestItIsRecorded:
    def test_the_route_ledgers_every_approval_not_only_the_exceptional_one(self):
        from app.api import consumer_routes

        src = inspect.getsource(consumer_routes.approve_consumer)
        assert 'event_type="consumer.approved"' in src
        assert '"self_approved": self_approved' in src
        # Not inside a conditional: recording only the exceptions would leave
        # the ordinary path -- the one the control was written for -- untraced.
        assert "if self_approved:\n        ledger.write" not in src

    def test_a_consumer_approval_chains_synchronously(self):
        """It is a governance decision, so it must not be fire-and-forget.

        Written off the request path it could be the entry that is missing, and
        this is precisely the entry an auditor comes looking for.
        """
        from app import ledger

        assert ledger.is_governance_event("consumer.approved")


class TestGrantsFollowTheSameRule:
    """Raising a grant is the second gate, and it had the same dead end.

    A super administrator could create a grant and then be refused permission to
    approve it -- so the console could reach `pending_approval` and no further,
    which is the state the consumer cannot use.
    """

    def test_a_super_admins_grant_is_active_on_arrival(self):
        from app.api import consumer_routes

        src = inspect.getsource(consumer_routes.request_grant)
        assert 'state = "active" if authority else "pending_approval"' in src

    def test_the_approver_is_stamped_in_the_same_statement(self):
        """Not by a follow-up UPDATE.

        A grant that is briefly `active` with no approver recorded is a row an
        auditor cannot explain, and a crash between the two writes leaves one
        permanently.
        """
        src = inspect.getsource(
            __import__("app.api.consumer_routes", fromlist=["request_grant"]).request_grant
        )
        assert "approved_by, approved_at, self_approved)" in src
        assert "CASE WHEN :approved THEN :by END" in src

    def test_the_activation_flag_is_its_own_parameter(self):
        """`:state` is not re-read inside the CASE.

        One parameter in two type contexts is what PostgreSQL refuses with
        "inconsistent types deduced", and it has broken a statement in this
        codebase twice already.
        """
        src = inspect.getsource(
            __import__("app.api.consumer_routes", fromlist=["request_grant"]).request_grant
        )
        assert '"approved": bool(authority)' in src
        assert "CASE WHEN :state" not in src

    def test_raising_and_approving_are_both_ledgered(self):
        from app.api import consumer_routes

        assert 'event_type="grant.raised"' in inspect.getsource(
            consumer_routes.request_grant)
        assert 'event_type="grant.approved"' in inspect.getsource(
            consumer_routes.approve_grant)

    def test_a_grant_event_chains_synchronously(self):
        from app import ledger

        assert ledger.is_governance_event("grant.raised")
        assert ledger.is_governance_event("grant.approved")


class TestTheDatabaseStillEnforcesFourEyes:
    """The application check is the second line, not the only one.

    `helix_consumption_grants` carries the rule as a CHECK constraint, which is
    why the route-level change alone failed at the first INSERT instead of
    quietly writing a row. Relaxing it was necessary; deleting it was not.
    """

    def test_both_write_paths_set_the_flag(self):
        """Without it the database refuses the write outright.

        `self_approved` is not a label applied after the fact -- it is what
        makes the statement legal, so a path that forgets it does not produce an
        unaudited grant, it produces an error.
        """
        from app.api import consumer_routes

        insert = inspect.getsource(consumer_routes.request_grant)
        assert "self_approved)" in insert
        assert ":approved)" in insert

        update = inspect.getsource(consumer_routes.approve_grant)
        assert "self_approved = :self_approved" in update

    def test_the_migration_widens_the_constraint_rather_than_dropping_it(self):
        """Dropping it would remove the guarantee for every grant to permit one.

        Nothing on the row would then separate a deliberate override from a bug
        that wrote `approved_by = requested_by`, which is the case the
        constraint exists to catch.
        """
        from pathlib import Path

        src = (Path(__file__).resolve().parents[2] / "alembic" / "versions"
               / "20260820_0043_grant_self_approval.py").read_text(encoding="utf-8")

        assert "OR self_approved" in src, "the widened form must still carry the rule"
        assert "approved_by <> requested_by" in src
        # The original is kept so `downgrade` restores the exact condition.
        assert "ORIGINAL" in src

    def test_the_downgrade_un_applies_the_policy(self):
        """A downgrade that only works where nobody used the feature is not one.

        Rows written under the exception violate the original constraint, so
        they have to be returned to `pending_approval` before it is restored.
        """
        from pathlib import Path

        src = (Path(__file__).resolve().parents[2] / "alembic" / "versions"
               / "20260820_0043_grant_self_approval.py").read_text(encoding="utf-8")
        down = src[src.index("def downgrade"):]
        assert "SET state = 'pending_approval'" in down
        assert "WHERE {COLUMN}" in down or "WHERE self_approved" in down

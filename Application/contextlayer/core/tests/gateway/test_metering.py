"""Two limits: one that was never enforced, and one that charged for refusals.

**`qps_cap` was stored and never read.** It sits on every grant and is selected
by `identity.py`. Nothing consulted it, so a grant could say "10 calls per
second", the owner could see that in the API, and a consumer could issue a
thousand — the DAILY quota was the only real limit, and a runaway agent loop
exhausted a whole day's allowance in seconds rather than being slowed at the
door.

**And metering counted refusals.** Both quota queries excluded `outcome <>
'rate_limited'` — a value nothing writes, because every refusal is recorded as
`'refused'`. So a consumer denied for ANY policy reason burned a call from its
allowance, and a client retrying a refusal in a loop consumed the day's quota
without ever being served anything.

That second bug is what makes the first one dangerous to fix naively: a
rate-limited caller retries immediately, so counting its 403s would hold it above
the cap forever — a limit nobody can get back under.
"""

from __future__ import annotations

import ast
import inspect
import textwrap


def _body(fn) -> str:
    src = textwrap.dedent(inspect.getsource(fn))
    tree = ast.parse(src)
    node = tree.body[0]
    if (node.body and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)):
        node.body = node.body[1:]
    return ast.unparse(tree)


class TestTheBurstCapIsEnforced:
    def test_qps_cap_is_actually_read(self):
        """REGRESSION: it was selected by `identity.py` and consulted by
        nothing."""
        from app.gateway import pep

        assert "qps_cap" in _body(pep._burst)

    def test_authorise_consults_it(self):
        from app.gateway import pep

        assert "_burst(" in _body(pep.authorise)

    def test_a_grant_without_a_cap_costs_no_query(self):
        """The overwhelmingly common case. A per-request count for every
        consumer that never set a cap would tax the door for nothing."""
        from app.gateway import pep

        body = _body(pep._burst)
        i = body.index("if cap is None")
        assert body.index("return (0, None)") > i
        assert i < body.index("SELECT count(*)")

    def test_the_daily_quota_is_checked_first(self):
        """'You are out of calls for today' is more useful than 'slow down',
        and a consumer that is out of quota must not be told to retry in a
        second."""
        from app.gateway import pep

        body = _body(pep.authorise)
        assert body.index("_quota(") < body.index("_burst(")

    def test_the_retry_hint_matches_the_window(self):
        """The window is one second, so a longer back-off would punish a caller
        for a limit they have already cleared."""
        from app.gateway import pep

        assert "retry_after_seconds=1" in _body(pep.authorise)

    def test_it_has_its_own_denial_code(self):
        """A burst refusal and a daily-quota refusal need different responses
        from a client; one code for both makes them indistinguishable."""
        from app.gateway import pep

        body = _body(pep.authorise)
        assert "consumption.rate_limited" in body
        assert "consumption.quota_exceeded" in body


class TestTheCounterIsSharedNotPerReplica:
    def test_it_counts_from_the_ledger(self):
        """An in-process counter would be per-replica, so a two-replica
        deployment would enforce twice the stated cap and a rolling restart
        would reset it. A limit that depends on which pod answered is not a
        limit."""
        from app.gateway import pep

        assert "helix_consumption_calls" in _body(pep._burst)

    def test_the_window_is_a_trailing_second(self):
        from app.gateway import pep

        assert "interval '1 second'" in _body(pep._burst)

    def test_the_query_matches_an_existing_index(self):
        """`ix_helix_consumption_calls_meter` is (org_id, service_account_id,
        created_at DESC). A count that could not use it would put a sequential
        scan on the hot path of every consumer request."""
        from app.gateway import pep

        body = _body(pep._burst)
        for col in ("org_id", "service_account_id", "created_at"):
            assert col in body


class TestMeteringCountsServedCallsOnly:
    def test_the_daily_quota_excludes_refusals(self):
        """REGRESSION: it excluded only `rate_limited`, which nothing writes.
        Every refusal — wrong scope, revoked grant, expired key — consumed a
        call from the consumer's daily allowance."""
        from app.gateway import pep

        assert "NOT IN ('refused', 'rate_limited')" in _body(pep._quota)

    def test_the_burst_count_excludes_refusals(self):
        """It matters more here: a rate-limited caller retries immediately, and
        counting those 403s keeps it above the cap forever."""
        from app.gateway import pep

        assert "NOT IN ('refused', 'rate_limited')" in _body(pep._burst)

    def test_neither_still_uses_the_dead_predicate(self):
        """`outcome <> 'rate_limited'` names a value no writer produces."""
        from app.gateway import pep

        for fn in (pep._quota, pep._burst):
            assert "<> 'rate_limited'" not in _body(fn), fn.__name__

    def test_refused_is_what_the_routes_actually_record(self):
        """The premise of the fix. If routes stopped writing `refused`, both
        predicates would silently start counting refusals again."""
        from app.api import gateway_routes

        src = inspect.getsource(gateway_routes)
        assert 'outcome="refused"' in src


class TestTheCapCanActuallyBeSet:
    def test_grant_creation_accepts_a_burst_cap(self):
        """REGRESSION (found by the adversarial pass on the fix itself): the
        limiter was added while `qps_cap` still had NO write path — the column
        existed, `identity.py` selected it, and no route ever set it. So the
        limiter read NULL for every grant and was permanently inert. A limit
        nothing can turn on is not a limit."""
        from app.api.consumer_routes import GrantBody

        assert "qps_cap" in GrantBody.model_fields

    def test_new_grants_are_protected_by_default(self):
        """The consumer who most needs stopping is the one nobody thought to
        configure."""
        from app.api.consumer_routes import GrantBody

        default = GrantBody.model_fields["qps_cap"].default
        assert default is not None and default > 0

    def test_the_default_bites_before_the_daily_quota(self):
        """A daily quota of 1,000 is exhausted in under a minute at the burst
        cap, so the burst refusal arrives first and says something actionable."""
        from app.api.consumer_routes import GrantBody

        qps = GrantBody.model_fields["qps_cap"].default
        daily = GrantBody.model_fields["quota_per_day"].default
        assert qps * 60 >= daily, "a loop must hit the burst cap, not grind out the day"

    def test_the_insert_actually_writes_it(self):
        """A field on the request model that the INSERT ignores is the same
        defect wearing a different hat."""
        import inspect

        from app.api import consumer_routes

        src = inspect.getsource(consumer_routes.request_grant)
        assert "qps_cap" in src
        assert '"qps": body.qps_cap' in src

    def test_the_owner_can_see_it(self):
        """An owner who cannot see a limit cannot reason about a 429 their
        consumer reports."""
        import inspect

        from app.api import consumer_routes

        assert '"qps_cap": r.qps_cap' in inspect.getsource(consumer_routes)


class TestARefusalCarriesItsOwnStatus:
    def test_a_rate_limit_is_429_not_403(self):
        """Both routes hard-coded 403 and dropped `retry_after_seconds`, so a
        client that had merely exceeded a rate limit was told "forbidden" with
        no indication that waiting would help — the one refusal where waiting is
        exactly the remedy."""
        from app.gateway.pep import Decision

        e = Decision(allowed=False, denial_code="consumption.rate_limited",
                     denial_message="slow down", remediation="wait",
                     retry_after_seconds=1).as_error()
        assert e.status == 429
        assert e.details["retry_after_seconds"] == 1

    def test_a_permission_failure_is_still_403(self):
        """A limit and a permission failure are different problems; a client
        must tell them apart without parsing prose."""
        from app.gateway.pep import Decision

        e = Decision(allowed=False, denial_code="consumption.scope_denied",
                     denial_message="no", remediation="ask").as_error()
        assert e.status == 403
        assert "retry_after_seconds" not in e.details

    def test_the_daily_quota_hint_reaches_the_client(self):
        """`_seconds_to_midnight()` was computed on every quota refusal and
        seen by nobody."""
        from app.gateway.pep import Decision

        e = Decision(allowed=False, denial_code="consumption.quota_exceeded",
                     denial_message="x", retry_after_seconds=3600).as_error()
        assert e.details["retry_after_seconds"] == 3600

    def test_the_routes_no_longer_hard_code_the_status(self):
        import inspect

        from app.api import gateway_routes

        src = inspect.getsource(gateway_routes)
        assert "decision.as_error()" in src
        assert "code=decision.denial_code, status=403" not in src

"""The policy door, and the ways a consumption gateway leaks quietly.

Every test here is a case where the obvious implementation returns a plausible
result that discloses something it should not, or refuses something it should
not — and where the failure is invisible from the response.
"""

from __future__ import annotations

import pytest

from app.gateway.identity import ConsumerDenied, ConsumerPrincipal, SCOPES
from app.gateway.pep import (
    Grant,
    MaskingPolicy,
    PolicyAction,
    answer_envelope,
    apply_masking,
    sql_predicate,
)

pytestmark = pytest.mark.gateway


def _principal(scopes: set[str], stage: str = "prod", grants=None) -> ConsumerPrincipal:
    import uuid

    return ConsumerPrincipal(
        service_account_id=uuid.uuid4(), org_id=uuid.uuid4(),
        client_id="hlx_test", name="test-agent", token_id=uuid.uuid4(),
        scopes=frozenset(scopes), stage=stage, grants=grants or [],
    )


# --------------------------------------------------------------------------
#  Scopes
# --------------------------------------------------------------------------
def test_a_missing_scope_is_refused_and_lists_what_is_held():
    """A refusal that does not say what the token DOES carry sends a developer
    to the wrong person with the wrong question."""
    p = _principal({"answer:read"})

    with pytest.raises(ConsumerDenied) as exc:
        p.require("data:query")

    assert "data:query" in exc.value.message
    assert "answer:read" in exc.value.remediation


def test_the_refusal_says_a_token_never_widens_on_its_own():
    """The commonest support question after a grant is broadened. Answering it
    in the error saves the ticket."""
    p = _principal({"answer:read"})
    with pytest.raises(ConsumerDenied) as exc:
        p.require("search:read")
    assert "re-authenticate" in exc.value.remediation


def test_query_and_answer_are_separate_scopes():
    """An agent that may ask questions is not thereby allowed to run governed
    SQL against a customer's warehouse. Bundling them would make the narrower
    grant unexpressible."""
    assert "answer:read" in SCOPES and "data:query" in SCOPES
    p = _principal({"answer:read"})
    assert p.may("answer:read")
    assert not p.may("data:query")


def test_feedback_is_the_only_write_scope():
    """A consumer proposes nothing and edits nothing. If a second write scope
    ever appears, this test should be the thing that argues about it."""
    writes = {s for s in SCOPES if s.endswith(":write")}
    assert writes == {"feedback:write"}


# --------------------------------------------------------------------------
#  Masking
# --------------------------------------------------------------------------
def test_sensitivity_fails_closed_on_an_unknown_class():
    """A tag nobody registered must not read as permitted. Failing open on a
    new class is how a new tag becomes a leak on the day it is introduced."""
    policy = MaskingPolicy({"max_sensitivity": "confidential"})

    class Unknown:
        sensitivity = "martian"

    assert policy.may_read(Unknown()) is False


def test_a_policy_admitting_a_class_admits_everything_below_it():
    policy = MaskingPolicy({"max_sensitivity": "confidential"})

    class Node:
        def __init__(self, s):
            self.sensitivity = s

    assert policy.may_read(Node("public")) is True
    assert policy.may_read(Node("internal")) is True
    assert policy.may_read(Node("confidential")) is True
    assert policy.may_read(Node("pii")) is False


def test_generalize_reports_a_band_not_the_figure():
    """The distinction the whole policy language turns on: redacting a salary
    hides it, generalising it still answers 'is this within policy?'."""
    actions: list[PolicyAction] = []
    out = apply_masking(
        {"annual_ctc": 2_600_000}, {"fields": {"annual_ctc": "generalize"}},
        actions=actions)

    assert out["annual_ctc"] != 2_600_000
    assert "20L" in out["annual_ctc"] or "50L" in out["annual_ctc"]
    assert actions and actions[0].action == "generalize"


def test_redact_removes_and_says_so():
    actions: list[PolicyAction] = []
    out = apply_masking({"aadhaar": "1234 5678 9012"},
                        {"fields": {"aadhaar": "redact"}}, actions=actions)
    assert out["aadhaar"] == "[redacted]"
    assert actions[0].action == "redact"


def test_mask_keeps_the_last_four_and_nothing_else():
    """Enough to reconcile against a record the consumer already holds, useless
    for identifying anyone who does not."""
    actions: list[PolicyAction] = []
    out = apply_masking({"email": "karthik.raman@pwc.example"},
                        {"fields": {"email": "mask"}}, actions=actions)
    assert out["email"].endswith("mple")
    assert "karthik" not in out["email"]


def test_a_pattern_rule_matches_by_name():
    """`~salary` should catch `annual_salary` and `salary_band` without the
    policy author enumerating every column in the estate."""
    actions: list[PolicyAction] = []
    out = apply_masking(
        {"annual_salary": 1_500_000, "salary_band": "G6", "grade": "G6"},
        {"fields": {"~salary": "redact"}}, actions=actions)

    assert out["annual_salary"] == "[redacted]"
    assert out["salary_band"] == "[redacted]"
    assert out["grade"] == "G6", "a non-matching field must pass through untouched"


def test_masking_reaches_nested_structures():
    """A regex over serialised JSON would miss this and would corrupt any string
    that merely resembled a match."""
    actions: list[PolicyAction] = []
    out = apply_masking(
        {"employee": {"profile": {"aadhaar": "1234"}, "grade": "G6"}},
        {"fields": {"aadhaar": "redact"}}, actions=actions)

    assert out["employee"]["profile"]["aadhaar"] == "[redacted]"
    assert out["employee"]["grade"] == "G6"


def test_masking_reaches_into_lists():
    actions: list[PolicyAction] = []
    out = apply_masking(
        {"people": [{"aadhaar": "1"}, {"aadhaar": "2"}]},
        {"fields": {"aadhaar": "redact"}}, actions=actions)
    assert all(p["aadhaar"] == "[redacted]" for p in out["people"])
    assert len(actions) == 2


def test_an_empty_policy_changes_nothing():
    """The negative control: every assertion above passes vacuously if masking
    silently rewrote payloads regardless of policy."""
    payload = {"annual_ctc": 2_600_000, "grade": "G6"}
    assert apply_masking(payload, {}, actions=[]) == payload


# --------------------------------------------------------------------------
#  Row filters
# --------------------------------------------------------------------------
def test_row_filter_values_are_bound_never_interpolated():
    sql, params = sql_predicate([{"field": "region", "op": "=", "value": "EU"}])
    assert ":rf_0" in sql
    assert "EU" not in sql, "the value must not appear in the statement text"
    assert params["rf_0"] == "EU"


def test_a_hostile_column_name_is_refused_not_quoted():
    """A row filter we cannot express safely must produce NO data rather than
    unfiltered data. Silently dropping the filter is the disclosure it existed
    to prevent."""
    with pytest.raises(ConsumerDenied, match="unusable column"):
        sql_predicate([{"field": "region; DROP TABLE x --", "op": "=", "value": "EU"}])


def test_an_unsupported_operator_is_refused_with_the_valid_set():
    with pytest.raises(ConsumerDenied, match="unsupported operator"):
        sql_predicate([{"field": "region", "op": "REGEXP", "value": "EU"}])


def test_no_filters_produces_no_predicate():
    """An empty predicate must be empty, not `TRUE` or `1=1` — a caller that
    concatenates it should get nothing to concatenate."""
    assert sql_predicate([]) == ("", {})


def test_several_filters_are_conjoined():
    sql, params = sql_predicate([
        {"field": "region", "op": "=", "value": "EU"},
        {"field": "grade", "op": "in", "value": ["G5", "G6"]},
    ])
    assert " AND " in sql
    assert len(params) == 2


# --------------------------------------------------------------------------
#  The answer contract
# --------------------------------------------------------------------------
def test_the_envelope_always_carries_lifecycle():
    """A retirement announced only by email is not a retirement: the consumer
    reading this is a machine and email is not its inbox."""
    e = answer_envelope(answer="x", citations=[], confidence=1.0,
                        product_version="v1", ledger_id=None)
    assert e["lifecycle"] == {"state": "active"}


def test_a_deprecated_product_says_so_in_the_answer_itself():
    e = answer_envelope(
        answer="x", citations=[], confidence=1.0, product_version="v1",
        ledger_id=None,
        lifecycle={"state": "deprecated", "sunset_date": "2026-12-31",
                   "successor": "workforce-qa-v2"})
    assert e["lifecycle"]["state"] == "deprecated"
    assert e["lifecycle"]["successor"]


def test_the_outcome_has_three_values_not_two():
    """A question ambiguous between Annual Bonus and Joining Bonus deserves a
    question back rather than a guess. A wrong answer costs trust; a good
    question earns it."""
    e = answer_envelope(
        answer=None, citations=[], confidence=0.2, product_version="v1",
        ledger_id=None, outcome="clarification_needed",
        clarification={"candidates": ["Annual Bonus", "Joining Bonus"]})
    assert e["outcome"] == "clarification_needed"
    assert e["clarification"]["candidates"]


def test_the_envelope_discloses_policy_actions():
    """A masked answer that does not disclose the masking looks like a complete
    answer, and a consumer will treat it as one."""
    e = answer_envelope(answer="x", citations=[], confidence=1.0,
                        product_version="v1", ledger_id=None,
                        policy_actions=["salary generalized to a band"])
    assert e["policy_actions"] == ["salary generalized to a band"]


def test_the_wire_field_is_product_version_and_stays_that_way():
    """Renaming a published response field breaks every consumer that parses
    it. The prose says stage; the wire says what it has always said."""
    e = answer_envelope(answer="x", citations=[], confidence=1.0,
                        product_version="v1.3", ledger_id=None)
    assert e["product_version"] == "v1.3"


# --------------------------------------------------------------------------
#  Grants
# --------------------------------------------------------------------------
def test_grant_lookup_is_by_product():
    import uuid

    a, b = uuid.uuid4(), uuid.uuid4()
    p = _principal({"answer:read"}, grants=[
        {"id": uuid.uuid4(), "product_id": a, "lake_id": uuid.uuid4(), "stage": "prod"},
    ])
    assert p.grant_for(a) is not None
    assert p.grant_for(b) is None, "a product with no grant must not resolve"


def test_a_grant_carries_the_lake_so_retrieval_can_run():
    """`modes.py` reads `grant.lake_id`. A grant resolved without it fails deep
    in retrieval with a KeyError rather than at the door with a refusal."""
    import uuid

    g = Grant(id=uuid.uuid4(), product_id=uuid.uuid4(), lake_id=uuid.uuid4())
    assert g.lake_id is not None
    assert g.stage == "prod"

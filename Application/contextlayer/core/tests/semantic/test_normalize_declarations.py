"""What NORMALIZE declares, and — more importantly — what it refuses to.

`classify` is pure, so the entire decision surface is assertable without a
database, a model or a build. That is deliberate: the two refusals below are the
stage's reason for existing, and a rule only reachable through a nine-minute
end-to-end run is a rule nobody re-checks.
"""
from __future__ import annotations

import datetime as dt

import pytest

from app.semantic.normalize import (
    MONEY_TOKENS,
    apply_form,
    classify,
)


# --------------------------------------------------------------------------- #
#  The refusals
# --------------------------------------------------------------------------- #
def test_a_naive_timestamp_is_ambiguous_rather_than_assumed_utc():
    """The one that silently moves payroll into the wrong period.

    A cut-off written `2026-03-31 23:30` by a source in IST, read as UTC, lands
    a payslip in the following month. Nothing errors; a number is simply wrong,
    and it is wrong consistently enough to look like policy.
    """
    d = classify("processed_at", "timestamp without time zone")

    assert d.state == "ambiguous"
    assert d.source_timezone is None, "No zone may be invented for a naive column."
    assert d.warnings[0]["code"] == "naive_timestamp"
    assert d.question and "time zone" in d.question


def test_a_zoned_timestamp_is_settled():
    """The offset is carried in the value, so there is nothing to ask."""
    for t in ("timestamp with time zone", "timestamptz"):
        d = classify("processed_at", t)
        assert d.state == "declared", t
        assert d.canonical_form == "iso8601_utc"


def test_a_date_is_settled_because_a_date_has_no_instant():
    """A calendar date carries no zone BY DESIGN — that is not ambiguity.

    Treating it as ambiguous would open a review item for every `hire_date` in
    the estate, and a queue of unanswerable questions is how a real one stops
    being read.
    """
    d = classify("hire_date", "date")
    assert d.state == "declared"
    assert d.canonical_form == "iso8601_date"
    assert d.dimension == "time_point"


def test_money_with_no_resolvable_currency_goes_to_review():
    d = classify("gross", "numeric", sibling_names=["employee_id", "pay_month"])

    assert d.dimension == "money"
    assert d.state == "ambiguous"
    assert d.currency_evidence == "column_name", (
        "The evidence kind must record how weak the signal actually is."
    )
    assert d.canonical_currency is None


def test_money_with_a_sibling_currency_column_is_settled_and_says_where():
    """Resolved, but the caveat survives: the currency is PER ROW.

    Declaring it settled and stopping there would license `sum(gross_amount)`
    across a mixed-currency table — the same wrong answer, reached politely.
    """
    d = classify(
        "gross_amount", "numeric",
        sibling_names=["payslip_id", "currency", "net_amount"],
    )

    assert d.dimension == "money"
    assert d.state == "declared"
    assert d.currency_evidence == "sibling_column"
    assert d.warnings[0]["evidence"]["column"] == "currency"
    assert "adds different currencies" in d.warnings[0]["message"]


# --------------------------------------------------------------------------- #
#  What it must NOT flag
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("name", ["payslip_id", "employee_no", "absence_id", "grade_code"])
def test_an_identifier_is_never_money_however_it_is_spelled(name):
    """`payslip_id` contains `pay`.

    Substring matching would make it monetary and open a review item asking
    which currency a primary key is denominated in. Token equality plus the
    identifier-suffix guard is what stops it.
    """
    d = classify(name, "integer")
    assert d.dimension != "money"
    assert d.state == "declared"


@pytest.mark.parametrize("name", ["net_days", "payment_date", "taxable", "rating"])
def test_a_substring_of_a_money_word_is_not_a_money_word(name):
    d = classify(name, "integer")
    assert d.dimension != "money", f"{name} matched a money token by substring"


@pytest.mark.parametrize(
    "name,is_money",
    [
        # Standing alone, or qualifying each other — this is money.
        ("gross", True), ("net", True), ("net_pay", True), ("gross_pay", True),
        # Qualifying something that is not money — it is not.
        ("net_days", False), ("pay_grade", False), ("pay_frequency", False),
    ],
)
def test_a_qualifier_only_means_money_when_nothing_else_claims_the_column(name, is_money):
    """`net` and `gross` and `pay` are adjectives about half the time.

    `sal_register.gross` is a real payroll amount and `net_days` is payment
    terms, and both are numeric columns whose names share a token. Treating the
    qualifier as a noun flags the second; ignoring it misses the first. The rule
    is that a qualifier counts alone or beside a real money noun, and this is
    the case that forced it — the first version of this module got `net_days`
    wrong.
    """
    assert (classify(name, "numeric").dimension == "money") is is_money


def test_an_unsignalled_numeric_is_declared_with_an_unknown_dimension():
    """Settled form, unclaimed dimension — and NOT a review item.

    `decimal` is fully determined by the declared type. Whether the number is a
    count, a ratio or money is not, and saying `unknown` is the honest record.
    Opening a review item for every integer in the estate would train a steward
    to clear the queue without reading it, which costs more than it buys.
    """
    d = classify("days_taken", "numeric")
    assert d.canonical_form == "decimal"
    assert d.dimension == "unknown"
    assert d.state == "declared"


def test_the_money_token_set_has_no_bare_ambiguous_words():
    """`total`, `value`, `balance`, `rate` mean money about half the time.

    A token that is wrong half the time produces a queue that is wrong half the
    time. Kept out deliberately, and asserted so a later edit is a decision.
    """
    for risky in ("total", "value", "balance", "rate", "number", "count"):
        assert risky not in MONEY_TOKENS


# --------------------------------------------------------------------------- #
#  Applying the declared form
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "form,value,expected",
    [
        ("decimal", "1234.50", "1234.50"),
        ("decimal", " 42 ", "42"),
        ("decimal", "not a number", None),
        ("boolean", "TRUE", "true"),
        ("boolean", "f", "false"),
        ("boolean", "maybe", None),
        ("iso8601_date", "2026-03-31", "2026-03-31"),
        ("iso8601_date", "31/03/2026", None),
        ("nfc_text", "Kármen", "Kármen"),
        ("identity", "{\"a\": 1}", "{\"a\": 1}"),
    ],
)
def test_apply_form_canonicalises_or_says_it_could_not(form, value, expected):
    assert apply_form(form, value) == expected


def test_an_unparsed_value_is_none_and_never_a_pass_through():
    """None becomes `unparsed_rows`. Returning the input would be the exact
    shape of Semantica's `convert_currency` — a transform that reports success
    and changes nothing."""
    assert apply_form("decimal", "13/04/2026") is None
    assert apply_form("iso8601_date", "yesterday") is None


def test_a_naive_value_is_refused_by_the_utc_form_too():
    """The declaration and the exemplar must not disagree.

    If `classify` refuses to assume a zone but `apply_form` stamps UTC anyway,
    the row's own evidence contradicts its `ambiguous` state — and the exemplar
    is what a reviewer trusts.
    """
    assert apply_form("iso8601_utc", "2026-03-31T23:30:00") is None
    assert apply_form("iso8601_utc", "2026-03-31T23:30:00+05:30") == (
        dt.datetime(2026, 3, 31, 18, 0, tzinfo=dt.timezone.utc).isoformat()
    )


def test_the_same_input_declares_identically_twice():
    """The P3 exit criterion, at the level it is actually decided."""
    a = classify("gross_amount", "numeric", sibling_names=["currency"])
    b = classify("gross_amount", "numeric", sibling_names=["currency"])
    assert (a.family, a.dimension, a.canonical_form, a.state, a.warnings) == (
        b.family, b.dimension, b.canonical_form, b.state, b.warnings
    )

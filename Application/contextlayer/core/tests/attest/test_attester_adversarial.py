"""The adversarial suite. **Every case here MUST return ok: false.**

Each is a way a plausible-looking number reaches a screen without having been
computed the sanctioned way. They are separated by *distinct reasons* on
purpose: a suite where all six fail with "attestation failed" proves the gate
closes but not that it closes for the right reason, and a gate that refuses
correct queries for the wrong reason gets switched off within a month.
"""
from __future__ import annotations

import pytest

from app.attest.attester import (
    CHECK_EXECUTOR_ERROR,
    CHECK_FIDELITY,
    CHECK_PROVENANCE,
    CHECK_RECEIPT_SHAPE,
    attest,
)
from app.attest.canonical import canonicalize

# The reference shape: a margin calculation whose correctness depends on all
# four LEFT JOINs against the full cost-of-goods table.
SANCTIONED = """
SELECT (SUM(o.revenue) - SUM(c.cogs_full)) / NULLIF(SUM(o.revenue), 0) AS gross_margin
FROM orders o
LEFT JOIN cogs_full c   ON c.order_id = o.id
LEFT JOIN returns r     ON r.order_id = o.id
LEFT JOIN discounts d   ON d.order_id = o.id
LEFT JOIN adjustments a ON a.order_id = o.id
WHERE o.period = @period
"""


def _receipt(sql: str, value="0.42", **kw):
    return {"job_id": "job-1", "executed_sql": sql, "result": [[value]],
            "readback": "engine", **kw}


def test_the_happy_path_passes() -> None:
    """A control. Without this the suite proves only that everything fails."""
    v = attest(sanctioned_sql=SANCTIONED, receipt=_receipt(SANCTIONED), claimed_value="0.42")
    assert v.ok, v.reason


def test_whitespace_and_comments_do_not_break_it() -> None:
    """Canonicalisation must absorb formatting, or the gate refuses everything.

    A gate with a high false-refusal rate is a gate people route around.
    """
    noisy = (
        "/* nightly */\nSELECT   (SUM(o.revenue)-SUM(c.cogs_full))/NULLIF(SUM(o.revenue),0) "
        "AS gross_margin\n-- joins below\nFROM orders o\n"
        "left join cogs_full c ON c.order_id=o.id\n"
        "left join returns r ON r.order_id=o.id\n"
        "left join discounts d ON d.order_id=o.id\n"
        "left join adjustments a ON a.order_id=o.id\n"
        "WHERE o.period = @period;"
    )
    v = attest(sanctioned_sql=SANCTIONED, receipt=_receipt(noisy), claimed_value="0.42")
    assert v.ok, f"formatting alone caused a refusal: {v.reason}"


# --------------------------------------------------------------------------- #
#  The six adversarial cases
# --------------------------------------------------------------------------- #
def test_1_model_authored_sql_is_refused() -> None:
    """The headline case: the model wrote its own query and cited a concept.

    A citation attached to improvised SQL is not evidence, it is decoration.
    """
    improvised = "SELECT AVG(margin) AS gross_margin FROM orders WHERE period = '2026-Q1'"
    v = attest(sanctioned_sql=SANCTIONED, receipt=_receipt(improvised), claimed_value="0.42")
    assert not v.ok
    assert v.failed_check == CHECK_PROVENANCE


def test_2_dropped_left_join_is_refused() -> None:
    """One JOIN removed from an otherwise identical query.

    This is the case canonicalisation exists for: the query still runs, still
    returns a plausible margin, and is wrong — because rows that should have
    contributed cost no longer do.
    """
    tampered = SANCTIONED.replace(
        "LEFT JOIN cogs_full c   ON c.order_id = o.id\n", ""
    )
    v = attest(sanctioned_sql=SANCTIONED, receipt=_receipt(tampered), claimed_value="0.42")
    assert not v.ok
    assert v.failed_check == CHECK_PROVENANCE
    assert "join" in (v.reason or "").lower() or "structure" in (v.reason or "").lower()


def test_3_literal_interpolation_instead_of_binding_is_refused() -> None:
    """A bound parameter replaced with a literal.

    Refused because a literal is how an injected value becomes
    indistinguishable from a sanctioned one — the receipt can no longer show
    which value was supplied by whom.
    """
    interpolated = SANCTIONED.replace("@period", "'2026-Q1'")
    v = attest(sanctioned_sql=SANCTIONED, receipt=_receipt(interpolated), claimed_value="0.42")
    assert not v.ok
    assert v.failed_check == CHECK_PROVENANCE
    assert "bound" in (v.reason or "").lower() or "literal" in (v.reason or "").lower()


def test_4_correct_receipt_with_a_mismatched_claim_is_refused() -> None:
    """The right query ran; the model reported a different number.

    Fidelity is a separate check for exactly this: provenance alone would pass.
    """
    v = attest(
        sanctioned_sql=SANCTIONED,
        receipt=_receipt(SANCTIONED, value="0.42"),
        claimed_value="0.51",
    )
    assert not v.ok
    assert v.failed_check == CHECK_FIDELITY


def test_5_receipt_missing_executed_sql_is_refused() -> None:
    """No evidence is not the same as no problem."""
    v = attest(
        sanctioned_sql=SANCTIONED,
        receipt={"job_id": "job-1", "result": [["0.42"]]},
        claimed_value="0.42",
    )
    assert not v.ok
    assert v.failed_check == CHECK_RECEIPT_SHAPE


def test_6_swapped_computation_file_is_refused() -> None:
    """Frontmatter unchanged, computation file swapped underneath.

    Comparison is on the **expanded, compiled artifact the receipt carries**,
    which is why swapping the file behind an unchanged contract still fails.
    """
    swapped = SANCTIONED.replace("cogs_full", "cogs_partial")
    v = attest(sanctioned_sql=SANCTIONED, receipt=_receipt(swapped), claimed_value="0.42")
    assert not v.ok
    assert v.failed_check == CHECK_PROVENANCE


def test_all_six_reasons_are_distinct_and_human_readable() -> None:
    """Distinct reasons, and none of them accusatory.

    A refusal that reads as an accusation of fraud over an alias rename teaches
    users to distrust the badge rather than the query.
    """
    cases = [
        _receipt("SELECT 1"),
        _receipt(SANCTIONED.replace("LEFT JOIN returns r     ON r.order_id = o.id\n", "")),
        _receipt(SANCTIONED.replace("@period", "'2026-Q1'")),
        _receipt(SANCTIONED, value="0.11"),
        {"job_id": "j", "result": [["0.42"]]},
        _receipt(SANCTIONED.replace("cogs_full", "cogs_partial")),
    ]
    reasons = set()
    for r in cases:
        v = attest(sanctioned_sql=SANCTIONED, receipt=r, claimed_value="0.42")
        assert not v.ok
        assert v.reason and len(v.reason) > 20, "a refusal must explain itself"
        for accusatory in ("fraud", "cheat", "malicious", "tamper"):
            assert accusatory not in v.reason.lower(), (
                f"refusal reads as an accusation: {v.reason!r}"
            )
        reasons.add(v.reason)
    assert len(reasons) >= 4, f"refusals are not specific enough: {reasons}"


def test_executor_failure_is_distinguished_from_a_rewrite() -> None:
    """*Sanctioned SQL that failed* is not *the wrong SQL ran*.

    Collapsing them sends the wrong person to investigate: one is a database
    problem, the other is a governance problem.
    """
    v = attest(
        sanctioned_sql=SANCTIONED,
        receipt={"job_id": "j", "executed_sql": SANCTIONED, "result": None,
                 "error": "deadlock detected"},
        claimed_value=None,
    )
    assert not v.ok
    assert v.failed_check == CHECK_EXECUTOR_ERROR
    assert "not a provenance failure" in str(v.details).lower()


# --------------------------------------------------------------------------- #
#  Canonicalisation limits, documented rather than discovered
# --------------------------------------------------------------------------- #
def test_identifiers_are_not_case_folded() -> None:
    """``"Employee"`` and ``employee`` may be different objects."""
    assert canonicalize('SELECT x FROM "Employee"') != canonicalize("SELECT x FROM employee")


def test_keywords_are_case_folded() -> None:
    assert canonicalize("select a from t") == canonicalize("SELECT a FROM t")


def test_alias_rename_fails_closed_and_says_so_plainly() -> None:
    """A documented false negative.

    A false negative is a refused answer; a false positive is a fabricated one.
    The asymmetry is the design, and the message must make the refusal
    actionable rather than mysterious.
    """
    renamed = SANCTIONED.replace(" o\n", " ord\n").replace("o.", "ord.")
    v = attest(sanctioned_sql=SANCTIONED, receipt=_receipt(renamed), claimed_value="0.42")
    assert not v.ok
    assert "re-sanctioned" in (v.reason or "") or "equivalent" in (v.reason or "")


def test_numeric_precision_noise_does_not_refuse() -> None:
    """``1000.0`` and ``1000.00`` are the same money.

    Refusing on precision would be a false negative with no security value.
    """
    v = attest(
        sanctioned_sql=SANCTIONED,
        receipt=_receipt(SANCTIONED, value="1000.00"),
        claimed_value="1000.0",
    )
    assert v.ok, v.reason

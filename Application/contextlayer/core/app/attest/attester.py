"""The attester — deterministic, sandboxed, **no LLM, no network**.

It is the only thing between a governed answer and a plausible fabrication, so
it is the one component in the platform that must be boring: pure functions over
a receipt, no I/O, no model, no clock it can be fooled by.

Two checks:

* **Provenance** — canonicalise the sanctioned computation and
  ``receipt.executed_sql`` and compare. Equality includes the join graph.
* **Fidelity** — the value about to be displayed equals the first cell of
  ``receipt.result``, **re-read from the receipt, never taken from the model's
  text**. A model that reports a number it did not compute is the failure mode
  this exists to catch, so trusting its own account of the number would be
  circular.

Hermeticity is asserted by a test that fails the build if this module can reach
the network or a model, rather than by a comment asking people not to.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from .canonical import canonicalize, differences

#: Every failure names its check, so a refusal message can be specific. A
#: generic "attestation failed" teaches stewards to ignore the badge.
CHECK_RECEIPT_SHAPE = "receipt_shape"
CHECK_EXECUTOR_ERROR = "executor_error"
CHECK_PROVENANCE = "provenance"
CHECK_FIDELITY = "fidelity"


@dataclass
class Verdict:
    ok: bool
    reason: str | None = None
    failed_check: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok, "reason": self.reason,
            "failed_check": self.failed_check, "details": self.details,
        }


def attest(
    *,
    sanctioned_sql: str,
    receipt: dict[str, Any],
    claimed_value: Any,
) -> Verdict:
    """Judge one run. Signature matches the reference implementation.

    Returns a verdict; never raises on a bad receipt, because a malformed
    receipt is itself a failure to report rather than an exception to propagate.
    """
    # ---- 0 · the receipt must be a receipt -------------------------------
    if not isinstance(receipt, dict):
        return Verdict(False, "The receipt is missing or malformed.", CHECK_RECEIPT_SHAPE)

    if "executed_sql" not in receipt:
        return Verdict(
            False,
            "The receipt carries no executed_sql, so there is nothing to compare "
            "the sanctioned computation against.",
            CHECK_RECEIPT_SHAPE,
        )

    # ---- 1 · distinguish "sanctioned SQL that failed" from "wrong SQL ran"
    #
    # These are genuinely different events and collapsing them would send the
    # wrong person to investigate: the first is a database problem, the second
    # is a governance problem.
    if receipt.get("error"):
        return Verdict(
            False,
            f"The sanctioned computation ran and failed: {receipt['error']}",
            CHECK_EXECUTOR_ERROR,
            {
                "error": receipt["error"],
                "note": (
                    "This is a runtime failure of the correct query, not a "
                    "provenance failure. The computation was not rewritten."
                ),
            },
        )

    executed_sql = receipt.get("executed_sql") or ""

    # ---- 2 · provenance --------------------------------------------------
    canon_sanctioned = canonicalize(sanctioned_sql)
    canon_executed = canonicalize(executed_sql)

    if canon_sanctioned != canon_executed:
        diff = differences(sanctioned_sql, executed_sql)
        return Verdict(
            False,
            "The query that ran is not the sanctioned computation. "
            + str(diff.get("hint", "")),
            CHECK_PROVENANCE,
            {
                "diff": diff,
                "readback": receipt.get("readback"),
                "job_id": receipt.get("job_id"),
            },
        )

    # ---- 3 · fidelity ----------------------------------------------------
    #
    # Re-read from the receipt. The claimed value is what is ABOUT to be shown;
    # the receipt is what the engine returned. Taking the number from the
    # model's text would make this check assert only that the model is
    # self-consistent.
    result = receipt.get("result")
    if result is None:
        return Verdict(
            False,
            "The receipt carries no result, so the value cannot be confirmed.",
            CHECK_FIDELITY,
        )

    first_cell = _first_cell(result)
    if first_cell is None:
        return Verdict(
            False,
            "The receipt's result set is empty; there is no value to confirm.",
            CHECK_FIDELITY,
        )

    if not _values_match(first_cell, claimed_value):
        return Verdict(
            False,
            "The value about to be displayed does not match what the query "
            "returned.",
            CHECK_FIDELITY,
            {
                "receipt_value": str(first_cell),
                "claimed_value": str(claimed_value),
                "note": (
                    "The number shown must be the number computed. This check "
                    "reads the receipt, not the model's account of it."
                ),
            },
        )

    return Verdict(
        True,
        None,
        None,
        {
            "job_id": receipt.get("job_id"),
            "readback": receipt.get("readback"),
            # Success links the verdict to the engine's own log, so a reader can
            # go one level deeper than our word for it.
            "canonical_sql": canon_sanctioned[:2000],
        },
    )


def _first_cell(result: Any) -> Any:
    """The first row's first cell, in declared select-order."""
    if isinstance(result, dict):
        rows = result.get("rows")
        if rows:
            first = rows[0]
            if isinstance(first, (list, tuple)):
                return first[0] if first else None
            if isinstance(first, dict):
                return next(iter(first.values()), None)
            return first
        if "value" in result:
            return result["value"]
        return next(iter(result.values()), None) if result else None
    if isinstance(result, (list, tuple)):
        if not result:
            return None
        first = result[0]
        if isinstance(first, (list, tuple)):
            return first[0] if first else None
        if isinstance(first, dict):
            return next(iter(first.values()), None)
        return first
    return result


def _values_match(receipt_value: Any, claimed: Any) -> bool:
    """Compare numerically where both are numbers, textually otherwise.

    ``Decimal`` matters: ``1000.0`` and ``1000.00`` are the same money and
    different strings, and refusing on that would be a false negative with no
    security value — the asymmetry argument cuts both ways, and precision noise
    is not evidence of rewriting.
    """
    if receipt_value is None or claimed is None:
        return receipt_value == claimed

    try:
        return Decimal(str(receipt_value)) == Decimal(str(claimed))
    except (InvalidOperation, ValueError, ArithmeticError):
        pass

    return str(receipt_value).strip() == str(claimed).strip()

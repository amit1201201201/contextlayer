"""The display gate — **refusal is the default path, not an option**.

The whole attestation loop is worthless if a failing verdict is logged and the
number shown anyway. So this is a **fail-closed wrapper**: a value from an
Attested Computation cannot reach a response payload except through
:func:`attest_or_refuse`, and there is no second path.

Two rules that look like details and are not:

**On failure, a structured refusal — never a fallback number, never a hedge.**
Not "approximately", not "per an unverified query". The number appears nowhere
in the payload, *including debug fields*, because a debug field is one
serialisation away from a screen.

**Verification and attestation are distinct, and both appear.** A concept with a
stale definition can still attest cleanly, and a freshly-verified definition
still requires attestation on each run. Collapsing them into one tick tells a
reader that a green badge means both, and it does not.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import text as sqltext

from .. import ledger
from ..db.session import TenantSession
from ..errors import attestation_failed, attestation_stale, computation_unavailable
from ..okf import trust
from .attester import Verdict, attest


@dataclass
class GatedValue:
    """A value that has passed the gate, plus what the UI must render.

    ``verification`` and ``attestation`` are separate fields deliberately.
    """

    value: Any
    attestation: dict[str, Any]
    verification: dict[str, Any]
    warnings: list[str]


def attest_or_refuse(
    scoped: TenantSession,
    *,
    computation_id: uuid.UUID,
    receipt: dict[str, Any],
    claimed_value: Any,
    actor: ledger.Actor,
    request_id: str | None = None,
    lake_id: uuid.UUID | None = None,
) -> GatedValue:
    """The only way a computed value reaches a payload.

    Raises rather than returning a degraded result: a caller that wanted to
    "handle the failure gracefully" by showing the number anyway cannot, because
    there is nothing to show.
    """
    row = scoped.session.execute(
        sqltext(
            """
            SELECT ac.id, ac.runtime, ac.computation_inline, ac.computation_path,
                   ac.parameters, ac.detached_at, ac.lake_id,
                   c.frontmatter, c.sensitivity, c.title, c.path
            FROM helix_attested_computations ac
            JOIN helix_concepts c
              ON c.org_id = ac.org_id AND c.id = ac.concept_id
             AND c.recorded_to IS NULL
            WHERE ac.id = :id
            """
        ),
        {"id": computation_id},
    ).first()

    if row is None:
        raise attestation_failed(
            message="No such attested computation.",
            details={"computation_id": str(computation_id)},
        )

    # Deprecation REMOVES the sanctioned computation. A deprecated metric must
    # not remain attestable, or a retired definition keeps producing numbers
    # that still look governed.
    if row.detached_at is not None:
        raise computation_unavailable(
            details={"computation_id": str(computation_id), "detached_at": str(row.detached_at)}
        )

    sanctioned_sql = row.computation_inline or _load_computation_file(row.computation_path)

    verdict: Verdict = attest(
        sanctioned_sql=sanctioned_sql or "",
        receipt=receipt,
        claimed_value=claimed_value,
    )

    # EVERY verdict reaches the ledger, pass or fail. A loop that records only
    # failures cannot answer "how often does this pass?", and a loop that
    # records only successes is not an audit trail.
    verdict_id = _record(
        scoped, computation_id=computation_id, lake_id=lake_id or row.lake_id,
        verdict=verdict, receipt=receipt, claimed_value=claimed_value,
        actor=actor, request_id=request_id,
    )

    if not verdict.ok:
        # The number is not in this payload. Not in `details`, not in a debug
        # field, not "for reference".
        raise attestation_failed(
            message=verdict.reason or "Attestation failed.",
            details={
                "failed_check": verdict.failed_check,
                "verdict_id": str(verdict_id),
                "concept": row.path,
                "diff": verdict.details.get("diff"),
            },
        )

    warnings: list[str] = []
    frontmatter = row.frontmatter or {}

    # ---- staleness ------------------------------------------------------
    if trust.is_stale(frontmatter):
        stale_on = trust.stale_after(frontmatter)
        # Confidential and pii concepts REFUSE by default. Lowering that is an
        # approval, not a config toggle -- the whole point is that the riskiest
        # content fails safe without anyone having to remember to configure it.
        if row.sensitivity in ("confidential", "pii"):
            raise attestation_stale(
                message=(
                    f"'{row.title}' is {row.sensitivity} and went stale on "
                    f"{stale_on}. Stale sensitive content is refused by default."
                ),
                details={"concept": row.path, "stale_after": str(stale_on),
                         "sensitivity": row.sensitivity},
            )
        policy = _staleness_policy(scoped, row.lake_id)
        if policy == "refuse":
            raise attestation_stale(
                message=f"'{row.title}' went stale on {stale_on}.",
                details={"concept": row.path, "stale_after": str(stale_on)},
            )
        # The warning names the DATE and the CONCEPT, so the reader knows what
        # to re-verify rather than being told something vague is old.
        warnings.append(
            f"'{row.title}' was marked stale after {stale_on}. The number is "
            f"attested; the definition behind it may need re-verification."
        )

    return GatedValue(
        value=claimed_value,
        attestation={
            "ok": True,
            "verdict_id": str(verdict_id),
            "job_id": verdict.details.get("job_id"),
            "readback": verdict.details.get("readback"),
            "checks": ["provenance", "fidelity"],
            "explain": (
                "The query that ran was compared to the sanctioned computation "
                "after canonicalisation (including the join graph), and the "
                "displayed value was re-read from the engine's receipt."
            ),
        },
        # A SEPARATE indicator. Doc-level, slow, stored -- versus attestation,
        # which is per-call, runtime and not stored on the concept.
        verification={
            "tier": trust.trust_tier(frontmatter),
            "last_verified_at": (
                lv.isoformat() if (lv := trust.last_verified_at(frontmatter)) else None
            ),
            "status": trust.okf_status(frontmatter),
            "stale_after": (sa.isoformat() if (sa := trust.stale_after(frontmatter)) else None),
            "explain": (
                "Verification confirms the DEFINITION still matches policy. "
                "Attestation confirms THIS RUN produced the value the sanctioned "
                "way. They are independent and are never collapsed into one tick."
            ),
        },
        warnings=warnings,
    )


def _record(
    scoped: TenantSession,
    *,
    computation_id: uuid.UUID,
    lake_id: uuid.UUID | None,
    verdict: Verdict,
    receipt: dict[str, Any],
    claimed_value: Any,
    actor: ledger.Actor,
    request_id: str | None,
) -> uuid.UUID:
    verdict_id = uuid.uuid4()
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_attestation_verdicts
              (id, org_id, computation_id, lake_id, request_id, ok, reason,
               failed_check, details, executed_sql, readback, job_id,
               receipt_result, claimed_value, attested_by, data_class)
            VALUES
              (:id, :org, :comp, :lake, :req, :ok, :reason, :check,
               CAST(:details AS jsonb), :sql, :readback, :job,
               CAST(:result AS jsonb), :claimed, :by, 'content')
            """
        ),
        {
            "id": verdict_id, "org": scoped.org_id, "comp": computation_id,
            "lake": lake_id, "req": request_id, "ok": verdict.ok,
            "reason": verdict.reason, "check": verdict.failed_check,
            "details": _json(verdict.details), "sql": receipt.get("executed_sql"),
            "readback": receipt.get("readback"), "job": receipt.get("job_id"),
            "result": _json(receipt.get("result")),
            # Recorded on the verdict row (which lives under ledger retention),
            # never echoed into a response when the verdict fails.
            "claimed": str(claimed_value) if claimed_value is not None else None,
            "by": actor.actor_id,
        },
    )

    ledger.write(
        scoped,
        event_type="attest.verdict",
        actor=actor,
        subject_kind="attested_computation",
        subject_id=computation_id,
        lake_id=lake_id,
        payload={
            "ok": verdict.ok,
            "failed_check": verdict.failed_check,
            "reason": verdict.reason,
            "job_id": receipt.get("job_id"),
            "verdict_id": str(verdict_id),
        },
        correlation_id=request_id,
    )
    return verdict_id


def _staleness_policy(scoped: TenantSession, lake_id: uuid.UUID | None) -> str:
    if lake_id is None:
        return "warn"
    row = scoped.session.execute(
        sqltext("SELECT staleness_policy FROM helix_lake_retrieval_config WHERE lake_id = :l"),
        {"l": lake_id},
    ).first()
    return (row.staleness_policy if row else "warn") or "warn"


def _load_computation_file(path: str | None) -> str | None:
    if not path:
        return None
    from pathlib import Path

    p = Path(path)
    return p.read_text(encoding="utf-8") if p.exists() else None


def _json(value: Any) -> str:
    import json

    return json.dumps(value or {}, default=str)

"""Creating a sanctioned computation — the write side §10 never had.

`helix_attested_computations` has been fully modelled since it was written and
has never held a row. `app/attest/` can *judge* a receipt — canonical SQL
equality including the join graph, a hermetic attester with adversarial tests —
and there has never been anything for it to judge, because nothing could author
the subject.

**Why this is not a route.** A sanctioned computation is the one artefact in the
platform that says "run this exact SQL and trust the number". Standing rule 2
forbids extraction, reasoning, an MCP tool or a plugin from writing certified
truth, and sanctioned SQL is the strongest form of it: an agent that could
author one could author the number. So this is a service function a steward
path calls, never a tool an agent reaches, and `parameters` — the typed holes —
stays the only surface an agent may bind.

The refusals here are deliberate duplicates of database constraints. The CHECKs
are the guarantee; these are the sentence a person reads instead of a constraint
violation naming a constraint they have never heard of.
"""

from __future__ import annotations

import json
import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

from ..models.attest import RUNTIMES

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: What a receipt must carry for `attester.attest` to have anything to check.
#: `executed_sql` is the load-bearing one — canonical equality is the whole
#: mechanism, and a receipt without it can only be taken on trust.
DEFAULT_RECEIPT = ["job_id", "executed_sql", "result"]


def create(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None,
    concept_id: uuid.UUID,
    runtime: str,
    parameters: list[dict[str, Any]] | None = None,
    computation_inline: str | None = None,
    computation_path: str | None = None,
    executor_resource: str | None = None,
    receipt_fields: list[str] | None = None,
    attester_resource: str | None = None,
    connection_id: uuid.UUID | None = None,
) -> uuid.UUID:
    """Attach a sanctioned computation to a concept. Returns its id."""
    from ..errors import invalid_action  # noqa: PLC0415

    if runtime not in RUNTIMES:
        raise invalid_action(
            message=f"`{runtime}` is not a registered computation runtime.",
            remediation=f"Use one of: {', '.join(RUNTIMES)}.",
            details={"registered": list(RUNTIMES)},
        )

    if bool(computation_inline) == bool(computation_path):
        # §10.3. Both is ambiguous about which SQL is sanctioned, and resolving
        # it by precedence would mean the platform quietly picking which number
        # is the true one.
        raise invalid_action(
            message=(
                "A computation needs exactly one source: inline SQL, or a path "
                "to it — not both, and not neither."
            ),
            remediation=(
                "Inline a short computation that is reviewed alongside its "
                "contract; use a path for one that is long, generated, or "
                "already shared with something else."
            ),
        )

    node_type = scoped.session.execute(
        sqltext(
            "SELECT t.key FROM helix_concepts c "
            "  JOIN helix_node_type_registry t ON t.id = c.node_type_id "
            " WHERE c.org_id = :org AND c.id = :c AND c.recorded_to IS NULL"
        ),
        {"org": scoped.org_id, "c": concept_id},
    ).scalar()
    if node_type is None:
        raise invalid_action(message="No such concept in this tenant.")
    if node_type != "Attested Computation":
        # A Metric may POINT AT a computation; it may not BE one. Letting the
        # contract hang off an arbitrary concept is how "the metric is the SQL"
        # creeps back, which is exactly what §10 separates.
        raise invalid_action(
            message=(
                f"A sanctioned computation attaches to an Attested Computation "
                f"concept, and this one is a {node_type}."
            ),
            remediation=(
                "Create an Attested Computation concept for the SQL, then have "
                "the metric reference it. The metric says what the number "
                "means; the computation says how it is produced."
            ),
        )

    params = parameters or []
    for p in params:
        if not isinstance(p, dict) or not p.get("name") or not p.get("type"):
            raise invalid_action(
                message="Every parameter needs a name and a type.",
                details={"parameter": p},
            )

    new_id = uuid.uuid4()
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_attested_computations
                (id, org_id, lake_id, product_id, concept_id, runtime,
                 parameters, computation_inline, computation_path,
                 executor_resource, receipt_fields, attester_resource,
                 connection_id, data_class)
            VALUES (:id, :org, :lake, :pid, :cid, :rt, CAST(:params AS jsonb),
                    :inline, :path, :exec, CAST(:receipt AS jsonb), :attester,
                    :conn, 'operational_metadata')
            """
        ),
        {
            "id": new_id, "org": scoped.org_id, "lake": lake_id, "pid": product_id,
            "cid": concept_id, "rt": runtime, "params": json.dumps(params),
            "inline": computation_inline, "path": computation_path,
            "exec": executor_resource,
            "receipt": json.dumps(receipt_fields or DEFAULT_RECEIPT),
            "attester": attester_resource, "conn": connection_id,
        },
    )
    return new_id


def detach(
    scoped: "TenantSession", *, computation_id: uuid.UUID, reason: str
) -> None:
    """Remove a computation from the sanctioned set.

    Deprecating a metric must REMOVE its computation, not merely mark the metric
    deprecated: a retired definition that stays attestable keeps producing
    numbers that carry a governance signal they no longer deserve. The row stays
    for reproducibility — an old receipt must still be explainable — but the
    renderer stops exporting it and the gate stops accepting it.
    """
    scoped.session.execute(
        sqltext(
            "UPDATE helix_attested_computations "
            "   SET detached_at = now(), detached_reason = :why, updated_at = now() "
            " WHERE org_id = :org AND id = :i AND detached_at IS NULL"
        ),
        {"org": scoped.org_id, "i": computation_id, "why": reason},
    )

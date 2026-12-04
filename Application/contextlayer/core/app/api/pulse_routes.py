"""Pulse — freshness, and the line between data and meaning.

The tab this serves has one job: make *"data flows; meaning waits for a human"*
something an operator can watch happen, rather than a slogan in a doc.

So the numbers it returns are deliberately paired. **Flowed** and **gated** sit
next to each other, because either one alone is misleading: a high flowed count
with nothing gated looks like the platform is asleep, and a high gated count
with nothing flowing looks like it is blocking everything.

**Capture tier is reported as it is, never as `live`.** A connector polling a
watermark every five minutes is T4, and badging it `live` because the word tests
better is how a team stops trusting every other badge on the screen.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import text as sqltext

from ..db.session import Principal, TenantSession
from ..pulse import derive
from .deps import get_principal, get_scoped, requires
from ..connect.object_counts import OBJECT_COUNT_SQL

# `k` is this query's helix_connections alias, not `c`.
OBJ_COUNT = OBJECT_COUNT_SQL.format(conn="k")

router = APIRouter(prefix="/helix/api/v1", tags=["pulse"])


#: What each tier actually does, in an operator's words. Served rather than
#: hardcoded in the frontend so the honesty lives in one place.
TIERS: dict[str, dict[str, str]] = {
    "T1": {"label": "Log-based CDC", "detail": "Reads the database's own change log.",
           "latency": "seconds", "honest": "genuinely live"},
    "T2": {"label": "Trigger", "detail": "A database trigger the DBA installed and can read.",
           "latency": "seconds", "honest": "live, at the cost of a trigger on your table"},
    "T3": {"label": "Webhook", "detail": "The SaaS provider notifies on write via HTTP webhook.",
           "latency": "seconds", "honest": "live, push-based"},
    "T4": {"label": "Watermark polling", "detail": "Polls for rows newer than the last high-water mark.",
           "latency": "minutes", "honest": "NOT live — changes are seen at the next poll"},
    "T5": {"label": "Snapshot diff", "detail": "Compares a fresh listing against the last one.",
           "latency": "hours", "honest": "NOT live, and deletes may be invisible"},
    "T6": {"label": "Object events", "detail": "The object store notifies on write.",
           "latency": "seconds", "honest": "live for files, silent for their contents"},
}


@router.get("/lakes/{lake_id}/pulse")
def pulse_overview(
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Freshness, capture tiers, and what the derivation loop has gated.

    **Product-scoped as a lens, not as a second capture.** A change event is one
    physical fact about a source; three products reading that source do not each
    get their own copy of it. What differs is *which* sources are in view and
    which gated items belong to whose meaning — so `product_id` filters, and the
    underlying events stay single-writer.

    The connection list used to be `WHERE k.org_id = :org` — every source in the
    organisation, on a screen titled with one lake's name. It now resolves
    through the same ladder the compile uses, so Pulse shows exactly what this
    scope actually reads.
    """
    from .product_routes import resolve_sources  # noqa: PLC0415

    rows, selection = resolve_sources(scoped, lake_id=lake_id, product_id=product_id)
    bound = selection["bound_ids"]

    connections = scoped.session.execute(
        sqltext(
            f"""
            SELECT k.id, k.name, k.connector_kind, k.capture_tier, k.status,
                   k.capabilities, k.last_tested_at,
                   -- app/connect/object_counts: a bucket is ONE row holding
                   -- its files, so count(*) reports folders. This one also
                   -- gains `disappeared_at IS NULL`, which every other count
                   -- of this table already had -- without it a source whose
                   -- objects have all vanished still reports its old total.
                   {OBJ_COUNT} AS objects
              FROM helix_connections k
             WHERE k.org_id = :org AND k.id = ANY(:ids)
             ORDER BY k.name
            """
        ),
        {"org": scoped.org_id, "ids": list(bound) or [None]},
    ).all() if bound else []

    gated = scoped.session.execute(
        sqltext(
            """
            SELECT id, title, summary, state, created_at, evidence_refs
              FROM helix_review_queue_items
             WHERE org_id = :org AND lake_id = :lake AND channel = 'pulse'
               AND product_id IS NOT DISTINCT FROM :pid
             ORDER BY created_at DESC
             LIMIT 25
            """
        ),
        {"org": scoped.org_id, "lake": lake_id, "pid": product_id},
    ).all()

    failed = scoped.session.execute(
        sqltext(
            "SELECT id, trigger_kind, attempts, error, dead_lettered_at, updated_at "
            "  FROM helix_derivation_jobs "
            " WHERE org_id = :org AND lake_id = :lake "
            "   AND product_id IS NOT DISTINCT FROM :pid AND state = 'failed' "
            " ORDER BY updated_at DESC LIMIT 25"
        ),
        {"org": scoped.org_id, "lake": lake_id, "pid": product_id},
    ).all()

    return {
        "connections": [
            {
                "id": str(c.id), "name": c.name, "kind": c.connector_kind,
                "capture_tier": c.capture_tier, "status": c.status,
                "objects": c.objects,
                "capabilities": c.capabilities or {},
                # The flag teams forget, surfaced by name. A source whose
                # deletes are invisible will silently accumulate concepts
                # grounded in rows that no longer exist.
                "deletes_detectable": bool((c.capabilities or {}).get("deletes_detectable")),
                "tier_meaning": TIERS.get(c.capture_tier or "", {}),
                "last_tested_at": c.last_tested_at.isoformat() if c.last_tested_at else None,
            }
            for c in connections
        ],
        "gated": [
            {
                "id": str(g.id), "title": g.title, "summary": g.summary,
                "state": g.state,
                "created_at": g.created_at.isoformat() if g.created_at else None,
                # Named, not counted. "3 concepts affected" is a notification;
                # the list is a task somebody can act on.
                "concepts": (g.evidence_refs or {}).get("concepts", []),
                "kinds": (g.evidence_refs or {}).get("kinds", []),
                "event_count": (g.evidence_refs or {}).get("event_count"),
            }
            for g in gated
        ],
        "failed_derivations": [
            {
                "id": str(item.id),
                "trigger_kind": item.trigger_kind,
                "attempts": item.attempts,
                "error": item.error,
                "dead_lettered_at": (
                    item.dead_lettered_at.isoformat()
                    if item.dead_lettered_at else None
                ),
                "updated_at": item.updated_at.isoformat() if item.updated_at else None,
            }
            for item in failed
        ],
        "tiers": TIERS,
        "scope": {
            "kind": "product" if product_id else "lake",
            "sources_watched": len(bound),
            "sources_available": len(rows),
            "note": selection["note"],
        },
    }


@router.get("/lakes/{lake_id}/pulse/events")
def pulse_events(
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
    limit: int = 50,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """The Change Event Stream — a row changing, made visible.

    **Scoped through the lake's bound connections, not `helix_change_events
    .lake_id`.** T1 capture runs from the workers' cross-org sweep, which has
    no lake in view when it captures — only a connection — so every T1 event
    lands with `lake_id NULL`. Filtering on it here would show an empty stream
    over a pipeline that is actually running. Resolving through
    `resolve_sources()`, the same ladder `pulse_overview` already uses, is
    what makes this consistent with the rest of the tab.

    Newest first, capped at 200 — this is a live console, not an export.
    """
    from .product_routes import resolve_sources

    _rows, selection = resolve_sources(scoped, lake_id=lake_id, product_id=product_id)
    bound = selection["bound_ids"]
    capped = max(1, min(int(limit), 200))

    events = scoped.session.execute(
        sqltext(
            """
            SELECT e.id, e.connection_id, k.name AS connection_name,
                   k.connector_kind, e.entity, e.op, e.capture_tier,
                   e.observed_at, e.captured_at, e.cursor
              FROM helix_change_events e
              JOIN helix_connections k
                ON k.org_id = e.org_id AND k.id = e.connection_id
             WHERE e.org_id = :org AND e.connection_id = ANY(:ids)
             ORDER BY e.captured_at DESC
             LIMIT :limit
            """
        ),
        {"org": scoped.org_id, "ids": list(bound) or [None], "limit": capped},
    ).all() if bound else []

    return {
        "events": [
            {
                "id": str(e.id),
                "connection_id": str(e.connection_id),
                "connection_name": e.connection_name,
                "connector_kind": e.connector_kind,
                "entity": e.entity,
                "op": e.op,
                "capture_tier": e.capture_tier,
                "observed_at": e.observed_at.isoformat() if e.observed_at else None,
                "captured_at": e.captured_at.isoformat() if e.captured_at else None,
                "cursor": e.cursor,
            }
            for e in events
        ],
    }


class DeriveBody(BaseModel):
    """A batch of change events to run the loop over.

    Accepting events on the request rather than only draining a queue is what
    makes this testable and demonstrable: an operator can show a colleague the
    difference between a row change and a column change without waiting for one
    to happen.
    """

    events: list[dict[str, Any]] = Field(default_factory=list)
    dry_run: bool = True


@router.post("/lakes/{lake_id}/pulse:derive", dependencies=[Depends(requires("pulse.operate"))])
def run_derivation(
    lake_id: uuid.UUID,
    body: DeriveBody,
    product_id: uuid.UUID | None = None,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Run one derivation pass. Data flows; meaning is gated to review."""
    result = derive.derive(scoped, lake_id=lake_id, events=body.events,
                           dry_run=body.dry_run, product_id=product_id)
    out = result.as_dict()
    out["dry_run"] = body.dry_run
    out["rule"] = "data flows; meaning waits for a human"
    return out


@router.get("/pulse/meaning-level-kinds")
def meaning_level_kinds() -> dict[str, Any]:
    """Which change kinds stop and ask, and why.

    Exposed because it is the platform's most consequential single decision and
    an operator is entitled to audit it — not to discover it by watching which
    changes happen to raise a task.
    """
    return {
        "meaning_level": derive.MEANING_LEVEL,
        "data_level_note": (
            "Anything not listed flows silently. A changed row is the source "
            "being the source — the graph never held that value, so nothing in "
            "it can now be wrong."
        ),
        "debounce_seconds": derive.DEBOUNCE_SECONDS,
        "max_depth": derive.MAX_DEPTH,
    }


@router.post("/pulse/webhooks/{connection_id}")
async def ingest_webhook(
    connection_id: uuid.UUID,
    request: Request,
) -> dict[str, Any]:
    """Inbound webhook receiver — verifies signature and lands ChangeEvent (Pulse Tier 3)."""
    import json
    from fastapi import HTTPException, status
    from ..connect import vault
    from ..connect.webhook import normalize_webhook_payload, verify_webhook_signature
    from ..db.session import Principal, unit_of_work, unscoped_session
    from ..pulse import events as pulse_events

    with unscoped_session() as session:
        conn_row = session.execute(
            sqltext(
                """
                SELECT id, org_id, connector_kind, config, credential_ref
                  FROM helix_connections
                 WHERE id = :id
                """
            ),
            {"id": connection_id},
        ).mappings().first()

    if not conn_row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Connection {connection_id} not found")
    from ..org_status import GONE, org_is_active  # noqa: PLC0415

    with unscoped_session() as s:
        if not org_is_active(s, conn_row["org_id"]):      # deletion plan U3
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=GONE)

    # `actor_kind="system"`, not a `roles=` kwarg: `Principal` has no such
    # field and the call raised TypeError the moment the import above was
    # fixed. A webhook has no human behind it, so `user_id` is None rather
    # than a placeholder that would fail the UUID annotation.
    principal = Principal(
        org_id=conn_row["org_id"],
        user_id=None,
        actor_kind="system",
    )
    # `unit_of_work`, the job form -- its own docstring names Pulse
    # ingestion as the caller. `open_session` has never existed.
    with unit_of_work(principal) as scoped:
        config = conn_row.get("config") or {}
        secret = ""
        cred_ref = conn_row.get("credential_ref")
        if cred_ref:
            try:
                creds = vault.get(scoped, cred_ref)
                secret = creds.get("secret") or creds.get("token") or ""
            except Exception:
                secret = ""

        # Enforce 5 MB payload size limit for DoS protection
        content_length = request.headers.get("content-length")
        if content_length and int(content_length) > 5 * 1024 * 1024:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail="Webhook payload exceeds 5 MB size limit",
            )

        body_bytes = await request.body()
        if len(body_bytes) > 5 * 1024 * 1024:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail="Webhook payload exceeds 5 MB size limit",
            )

        sig_header = (
            request.headers.get("x-hub-signature-256")
            or request.headers.get("x-signature")
            or request.headers.get("webhook-signature")
            or request.headers.get("authorization")
        )

        valid, reason = verify_webhook_signature(
            body_bytes,
            sig_header,
            secret,
            signature_format=config.get("signature_format", "hex"),
        )
        if not valid:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=f"Webhook authentication failed: {reason}")

        try:
            payload_data = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}
        except Exception:
            payload_data = {"raw": body_bytes.decode("utf-8", errors="replace")}

        change_event = normalize_webhook_payload(payload_data, connection_id)
        written = pulse_events.emit(scoped, [change_event])

        return {
            "ok": True,
            "emitted": written,
            "event_id": change_event.idempotency_key(),
            "entity": change_event.entity,
            "op": change_event.op,
            "rule": "data flows; meaning waits for a human",
        }



# =========================================================================== #
#  Product Pulse — the standing policy, and the runs it produces
#
#  Connection Pulse answers "what changed in this source". These answer the
#  question a steward has: "is my product still true, and if not, make it true."
#  Both live in this file because they are one feature at two scopes, and a
#  second `product_pulse_routes.py` would be two places to look for one word.
# =========================================================================== #

def _pulse_product(scoped: TenantSession, product_id: uuid.UUID):
    """The product, or a typed 404. Same shape the context routes use."""
    from ..errors import HelixError  # noqa: PLC0415

    row = scoped.session.execute(
        sqltext(
            "SELECT id, lake_id, name, key FROM helix_context_products WHERE id = :p"
        ),
        {"p": product_id},
    ).mappings().first()
    if row is None:
        raise HelixError(
            status=404, code="product.not_found",
            message="No such context product.",
            reason_code="PRODUCT_NOT_FOUND",
            remediation="Open the product from the catalogue and retry.",
        )
    return row


class PulsePolicyBody(BaseModel):
    enabled: bool | None = None
    trigger_mode: str | None = Field(default=None, pattern="^(manual|interval|cron|api)$")
    interval_days: int | None = Field(default=None, ge=1, le=365)
    cron: str | None = None
    scopes: dict[str, bool] | None = None
    require_approval: bool | None = None
    # `min_stage` IS NOT SETTABLE HERE ANY MORE. Where Pulse applies is decided
    # by the release console — a product is in UAT or in Prod — and asking an
    # operator to restate that on this tab produced a second, per-product answer
    # that could disagree with the first. `pulse_product.save_policy` still
    # takes the argument, because the enforcement tests need to construct a
    # policy at each stage; nothing reachable from a client does.


def _run_json(row: dict[str, Any]) -> dict[str, Any]:
    """One run, in the shape the review screen needs.

    `plan` and `skipped` are both returned, always. The skipped list is the cost
    argument — it is the difference between "nothing changed" and "nothing was
    allowed to change" — and an endpoint that returned only the work done would
    make a misconfigured policy indistinguishable from a quiet estate.
    """
    return {
        "id": str(row["id"]),
        "product_id": str(row["product_id"]),
        "lake_id": str(row["lake_id"]),
        "state": row["state"],
        "trigger": row["trigger"],
        "detected": row["detected"] or {},
        "plan": row["plan"] or [],
        "skipped": row["skipped"] or [],
        "narration": row["narration"] or [],
        "job_ids": row["job_ids"] or [],
        "generation_before": row["generation_before"],
        "generation_after": row["generation_after"],
        # Only a blocked run has either. The count is what the screen shows
        # instead of the word "failed", and the checkpoint is where it links to.
        "checkpoint_id": str(row["checkpoint_id"]) if row.get("checkpoint_id") else None,
        "blocked_on": row.get("blocked_on"),
        "requested_by": str(row["requested_by"]) if row["requested_by"] else None,
        "decided_by": str(row["decided_by"]) if row["decided_by"] else None,
        "decided_at": row["decided_at"].isoformat() if row["decided_at"] else None,
        "decision_note": row["decision_note"],
        "started_at": row["started_at"].isoformat() if row["started_at"] else None,
        "finished_at": row["finished_at"].isoformat() if row["finished_at"] else None,
        "error": row["error"],
    }


@router.get("/products/{product_id}/pulse", dependencies=[Depends(requires("lake.read"))])
def product_pulse(
    product_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """This product's policy, the run in flight, and what came before it.

    One call because the screen is one screen. Three round trips to render a
    panel is how a status page ends up showing a policy from one moment and a
    run from another.
    """
    from ..pulse import product as pulse_product  # noqa: PLC0415

    product = _pulse_product(scoped, product_id)
    policy = pulse_product.policy_for(scoped, product_id=product_id)
    configured = policy is not None
    if policy is None:
        policy = pulse_product.default_policy(product["lake_id"], product_id)

    rows = scoped.session.execute(
        sqltext(
            """
            SELECT * FROM helix_pulse_runs
             WHERE product_id = :p
             ORDER BY started_at DESC
             LIMIT 20
            """
        ),
        {"p": product_id},
    ).mappings().all()
    runs = [_run_json(dict(r)) for r in rows]

    # `blocked` IS ACTIVE. It is in the single-flight index, it holds the
    # watermark, and it is the state most in need of a person — leaving it out
    # meant the screen rendered the run in its history and never showed the card
    # that says nine questions are waiting and offers Resume.
    active = next(
        (r for r in runs if r["state"] in
         ("detecting", "planning", "running", "blocked", "awaiting_approval",
          "applying")),
        None,
    )
    generation = scoped.session.execute(
        sqltext("SELECT coalesce(max(generation), 0) FROM helix_okf_bundles "
                " WHERE product_id = :p"),
        {"p": product_id},
    ).scalar() or 0

    # The sources THIS PRODUCT reads. Resolved through `scope_connection_ids`,
    # which is the same resolution a compile uses, so the screen and the run
    # cannot disagree about what is bound.
    from .product_routes import scope_connection_ids  # noqa: PLC0415

    try:
        connection_ids = scope_connection_ids(
            scoped, lake_id=product["lake_id"], product_id=product_id
        )
    except Exception:  # noqa: BLE001 — refuses when nothing is bound
        connection_ids = []
    sources = pulse_product.sources_for(
        scoped, lake_id=product["lake_id"], product_id=product_id,
        connection_ids=connection_ids,
    )

    return {
        "product": {"id": str(product_id), "name": product["name"],
                    "lake_id": str(product["lake_id"])},
        "configured": configured,
        # Derived the same way the release console derives it. Returned so the
        # Pulse tab can say "this product is at dev and your policy runs from
        # uat" rather than leaving the operator to work out why nothing fires.
        "stage": pulse_product.stage_of(scoped, product_id=product_id),
        "policy": {
            **{k: (str(v) if isinstance(v, uuid.UUID) else v)
               for k, v in policy.items() if k not in ("created_at", "updated_at")},
            "last_run_at": policy["last_run_at"].isoformat()
                           if policy.get("last_run_at") else None,
            "next_run_at": policy["next_run_at"].isoformat()
                           if policy.get("next_run_at") else None,
        },
        "serving_generation": generation,
        # PER SOURCE, because one schedule over four sources is a half-truth.
        # The product cannot be fresher than the slowest thing it reads, and
        # `slowest` says which that is beside the schedule that claims two days.
        "sources": sources,
        "slowest_tier": pulse_product.slowest_tier(sources),
        "active_run": active,
        "runs": runs,
    }


def _candidates(raw: Any) -> list[dict[str, Any]]:
    """Candidate columns in one shape, whatever discovery stored."""
    out: list[dict[str, Any]] = []
    for c in (raw if isinstance(raw, list) else []):
        if isinstance(c, dict) and c.get("column"):
            out.append({"column": str(c["column"]), "type": c.get("type"),
                        "why": c.get("why"), "sees_updates": c.get("sees_updates")})
        elif isinstance(c, str) and c:
            out.append({"column": c, "type": None, "why": None,
                        "sees_updates": None})
    return out


@router.get("/products/{product_id}/pulse/capture",
            dependencies=[Depends(requires("lake.read"))])
def product_pulse_capture(
    product_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Per source, what its rows are captured by — and what they COULD be.

    The Pulse schedule fires whatever this says; row capture is a separate,
    per-entity, human decision, and until now the only way to make it was a PUT
    nobody could reach from a screen. A product whose schedule runs every two
    days and whose entities are all `capture_mode = 'none'` looks configured and
    records no delta at all — a successful-looking nothing, which is the shape
    of defect this platform keeps producing.

    Shaped BY CONNECTOR, not by one fixed form: `cursor_candidates` come from
    discovery, so a Postgres table offers its timestamp columns, a blob
    container offers what a blob actually has, and an entity with no monotonic
    column is told it must use `snapshot` rather than offered a mode that would
    silently poll nothing.
    """
    from ..pulse import product as pulse_product  # noqa: PLC0415
    from .product_routes import scope_connection_ids  # noqa: PLC0415

    product = _pulse_product(scoped, product_id)
    try:
        connection_ids = scope_connection_ids(
            scoped, lake_id=product["lake_id"], product_id=product_id
        )
    except Exception:  # noqa: BLE001
        connection_ids = []
    if not connection_ids:
        return {"sources": []}

    rows = scoped.session.execute(
        sqltext(
            """
            SELECT o.id, o.connection_id, o.object_name, o.schema_name,
                   o.object_kind, o.capture_mode, o.cursor_column, o.key_column,
                   o.cursor_candidates, o.capture_declared_at,
                   c.name AS connection_name, c.connector_kind, c.capture_tier,
                   (SELECT count(*) FROM helix_row_deltas d
                     WHERE d.connection_id = o.connection_id
                       AND d.entity = o.object_name)         AS deltas
              FROM helix_discovered_objects o
              JOIN helix_connections c ON c.id = o.connection_id
             WHERE o.connection_id = ANY(CAST(:ids AS uuid[]))
               AND o.disappeared_at IS NULL
             ORDER BY c.name, o.schema_name NULLS FIRST, o.object_name
            """
        ),
        {"ids": [str(i) for i in connection_ids]},
    ).mappings().all()

    by_source: dict[str, dict[str, Any]] = {}
    for r in rows:
        cid = str(r["connection_id"])
        src = by_source.setdefault(cid, {
            "connection_id": cid,
            "name": r["connection_name"],
            "connector_kind": r["connector_kind"],
            "capture_tier": r["capture_tier"],
            "tier_promise": pulse_product.TIER_PROMISE.get(
                r["capture_tier"] or "", ""),
            "objects": [],
        })
        # `infer_candidates` returns {"cursors": [...], "keys": [...]}, but
        # older rows hold a bare list. Tolerated rather than assumed: a shape
        # mismatch here would 500 the whole screen over one stale row.
        candidates = r["cursor_candidates"]
        if isinstance(candidates, dict):
            cursors = candidates.get("cursors") or candidates.get("cursor") or []
            keys = candidates.get("keys") or candidates.get("key") or []
        else:
            cursors, keys = list(candidates or []), []
        src["objects"].append({
            "id": str(r["id"]),
            "object": r["object_name"],
            "schema": r["schema_name"],
            "type": r["object_kind"],
            "mode": r["capture_mode"] or "none",
            "cursor_column": r["cursor_column"],
            "key_column": r["key_column"],
            "declared_at": r["capture_declared_at"].isoformat()
                           if r["capture_declared_at"] else None,
            "deltas": r["deltas"],
            # Passed through WITH their reasons. `sees_updates: false` is the
            # difference between a cursor that catches an edit and one that
            # only ever catches an insert, and a bare column name hides it.
            "cursor_candidates": _candidates(cursors),
            "key_candidates": _candidates(keys),
            # SAID, not implied. Watermark is the cheaper mode and the one a
            # steward reaches for first; that it can never report a deletion is
            # the property people assume rather than read.
            "detects_deletes": r["capture_mode"] == "snapshot",
        })

    sources = list(by_source.values())
    for s_ in sources:
        s_["declared"] = sum(1 for o in s_["objects"] if o["mode"] != "none")
    return {"sources": sources}


@router.get("/products/{product_id}/pulse/deltas",
            dependencies=[Depends(requires("lake.read"))])
def product_pulse_deltas(
    product_id: uuid.UUID,
    entity: str | None = None,
    row_key: str | None = None,
    op: str | None = None,
    since: str | None = None,
    limit: int = 100,
    as_role: str | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """What each row said before, and what it says now.

    Scoped to THE CONNECTIONS THIS PRODUCT READS, resolved the same way a
    compile resolves them. A lake is a holder; a delta belongs to the product
    that reads the source, and a product-level screen that quietly widened to
    the lake would show a steward rows from a source their product never touches.

    Read through the product's own resolver. The capture is complete — full
    before and after, every column — and the POLICY IS THE CHECK ON READING.
    A column the reader may not see is named, with the reason, rather than
    dropped: "gross_amount changed and you may not see the values" is true;
    a delta that looks untouched is not.

    `as_role` previews what a business role would be shown. It can only ever
    remove columns — there is no role that opens one the caller's own verdict
    closed, because the resolver decides on the role passed, and a steward
    testing "what does an Associate see" is asking to see LESS.
    """
    from ..pulse import deltas as row_deltas  # noqa: PLC0415
    from .product_routes import scope_connection_ids  # noqa: PLC0415

    product = _pulse_product(scoped, product_id)
    try:
        connection_ids = scope_connection_ids(
            scoped, lake_id=product["lake_id"], product_id=product_id
        )
    except Exception:  # noqa: BLE001 — refuses when nothing is bound
        connection_ids = []
    if not connection_ids:
        return {"deltas": [], "entities": [], "total": 0,
                "reason": "This product reads no sources yet."}

    where = ["connection_id = ANY(CAST(:ids AS uuid[]))"]
    params: dict[str, Any] = {"ids": [str(i) for i in connection_ids],
                              "limit": max(1, min(limit, 500))}
    if entity:
        where.append("entity = :entity"); params["entity"] = entity
    if row_key:
        where.append("row_key = :key"); params["key"] = row_key
    if op:
        where.append("op = :op"); params["op"] = op
    if since:
        where.append("captured_at >= CAST(:since AS timestamptz)")
        params["since"] = since
    clause = " AND ".join(where)

    rows = scoped.session.execute(
        sqltext(
            f"""
            SELECT d.id, d.connection_id, c.name AS connection_name,
                   d.entity, d.schema_name, d.row_key, d.op,
                   d.before, d.after, d.changed_columns,
                   d.observed_at, d.captured_at
              FROM helix_row_deltas d
              LEFT JOIN helix_connections c ON c.id = d.connection_id
             WHERE {clause}
             ORDER BY d.captured_at DESC, d.id
             LIMIT :limit
            """
        ),
        params,
    ).mappings().all()

    # What the estate holds, not what this page shows. A steward filtering to
    # one entity still needs to know the other three exist.
    facets = scoped.session.execute(
        sqltext(
            """
            SELECT entity, op, count(*) AS n, max(captured_at) AS latest
              FROM helix_row_deltas
             WHERE connection_id = ANY(CAST(:ids AS uuid[]))
             GROUP BY entity, op
             ORDER BY entity, op
            """
        ),
        {"ids": params["ids"]},
    ).mappings().all()

    actor = {
        "role": (as_role or "").strip().lower(),
        "actor_kind": "user",
    }
    payload = [
        {
            "id": str(r["id"]),
            "connection_id": str(r["connection_id"]),
            "connection_name": r["connection_name"],
            "entity": r["entity"],
            "schema_name": r["schema_name"],
            "row_key": r["row_key"],
            "op": r["op"],
            "before": r["before"],
            "after": r["after"],
            "changed_columns": list(r["changed_columns"] or []),
            "observed_at": r["observed_at"].isoformat() if r["observed_at"] else None,
            "captured_at": r["captured_at"].isoformat() if r["captured_at"] else None,
        }
        for r in rows
    ]
    payload = row_deltas.redact(
        scoped, payload, lake_id=product["lake_id"], product_id=product_id,
        actor=actor,
    )

    entities: dict[str, dict[str, Any]] = {}
    for f in facets:
        e = entities.setdefault(
            f["entity"], {"entity": f["entity"], "insert": 0, "update": 0,
                          "delete": 0, "latest": None}
        )
        e[f["op"]] = f["n"]
        latest = f["latest"].isoformat() if f["latest"] else None
        if latest and (e["latest"] is None or latest > e["latest"]):
            e["latest"] = latest

    return {
        "deltas": payload,
        "entities": sorted(entities.values(), key=lambda e: e["entity"]),
        "total": sum(e["insert"] + e["update"] + e["delete"]
                     for e in entities.values()),
        "as_role": actor["role"] or None,
    }


@router.put("/products/{product_id}/pulse", dependencies=[Depends(requires("pulse.operate"))])
def set_product_pulse(
    product_id: uuid.UUID,
    body: PulsePolicyBody,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Set the standing policy. `next_run_at` is derived, never supplied.

    A caller-supplied next time can disagree with the mode that produced it —
    a policy switched to `manual` whose old due time survived would fire once
    more, unattended, after somebody had explicitly turned scheduling off.
    """
    from ..pulse import product as pulse_product  # noqa: PLC0415

    product = _pulse_product(scoped, product_id)
    saved = pulse_product.save_policy(
        scoped, lake_id=product["lake_id"], product_id=product_id,
        actor=principal.user_id, **body.model_dump(exclude_unset=True),
    )
    scoped.session.commit()
    scoped.renew_context()
    return {
        **{k: (str(v) if isinstance(v, uuid.UUID) else v)
           for k, v in saved.items() if k not in ("created_at", "updated_at")},
        "next_run_at": saved["next_run_at"].isoformat() if saved.get("next_run_at") else None,
        "last_run_at": saved["last_run_at"].isoformat() if saved.get("last_run_at") else None,
    }


@router.post("/products/{product_id}/pulse:run",
             dependencies=[Depends(requires("pulse.operate"))])
def run_product_pulse(
    product_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Start a refresh now. The manual and API triggers are the same call.

    Refused while one is in flight. `uq_helix_pulse_runs_single_flight` is the
    real guard — this read is the courtesy that turns a constraint violation
    into a sentence — and it matters more here than on a build: a second run
    would be approving a diff the first had already moved.
    """
    from ..errors import invalid_action  # noqa: PLC0415
    from ..pulse import refresh as pulse_refresh  # noqa: PLC0415

    product = _pulse_product(scoped, product_id)
    live = scoped.session.execute(
        sqltext(
            """
            SELECT id, state FROM helix_pulse_runs
             WHERE product_id = :p
               AND state IN ('detecting', 'planning', 'running',
                             'awaiting_approval', 'applying')
             LIMIT 1
            """
        ),
        {"p": product_id},
    ).mappings().first()
    if live is not None:
        raise invalid_action(
            message=f"A Pulse refresh for this product is already {live['state']}.",
            remediation=(
                "Approve or reject the run that is waiting before starting "
                "another. Two refreshes would write the same layer twice, and "
                "the second would be deciding on a diff the first had moved."
            ),
            details={"run_id": str(live["id"]), "state": live["state"]},
        )

    try:
        run_id = pulse_refresh.start_run(
            scoped, lake_id=product["lake_id"], product_id=product_id,
            trigger="manual", actor=principal.user_id,
        )
    except pulse_refresh.StageTooEarly as exc:
        # A 4xx with both stages named. The policy is doing exactly what it was
        # set to do, so this is a precondition and not a defect.
        raise invalid_action(
            message=str(exc),
            remediation=(
                "Promote the product, or lower 'Only refresh from' on its Pulse "
                "tab. A refresh of a draft is just a build, and it is cheaper to "
                "start from Compose where its cost is visible."
            ),
        ) from exc
    scoped.session.commit()
    scoped.renew_context()
    return {"run_id": str(run_id), "state": "detecting"}


def _stage_detail(scoped, narration: list) -> list[dict[str, Any]]:
    """Each stage of a run, with what its child job reported.

    ONE QUERY FOR EVERY STAGE, not one per stage. A run has four or five of
    them and each has tens of events; asking per stage is the same data in N
    round trips, and the trace is opened while somebody is waiting.

    Events are returned in `seq` order and trimmed to what a reader can use:
    the phase, the message, and any payload that carries counts. A progress
    line repeated three times as a job retries is collapsed to its last
    occurrence -- the trace is for understanding what happened, and the same
    sentence three times says nothing the first one did not.

    THE COUNTS ARE NOT ROLLED UP TO THE STAGE, deliberately. Merging them gave
    a stage a bag of forty keys -- `money`, `ocr`, `truncated`, `dead` -- with
    nothing to say which pass each came from or what it counted. A number means
    something beside the sentence that produced it: "Read 3 table(s), 3
    document(s) and 10 existing passage(s)" is a trace line; `tables: 3` in a
    list of thirty-nine others is not. The stage keeps only what `stage_done`
    reported about itself.
    """
    stages: list[dict[str, Any]] = []
    by_job: dict[str, dict[str, Any]] = {}
    for step in narration:
        if not isinstance(step, dict):
            continue
        if step.get("phase") == "stage_start" and step.get("stage"):
            entry = {
                "stage": step["stage"],
                "job_id": step.get("job_id"),
                "started_at": step.get("at"),
                "finished_at": None,
                "outcome": "running",
                "counts": {},
                "events": [],
            }
            stages.append(entry)
            if step.get("job_id"):
                by_job[str(step["job_id"])] = entry
        elif step.get("phase") == "stage_done" and step.get("stage"):
            for entry in reversed(stages):
                if entry["stage"] == step["stage"] and entry["outcome"] == "running":
                    entry["finished_at"] = step.get("at")
                    entry["outcome"] = "done"
                    # `context:resync` reports its own counts inline; keep them.
                    entry["counts"].update({
                        k: v for k, v in step.items()
                        if k not in ("phase", "stage", "at") and v is not None
                    })
                    break
        elif step.get("phase") == "failed":
            for entry in reversed(stages):
                if entry["outcome"] == "running":
                    entry["outcome"] = "failed"
                    entry["error"] = step.get("why")
                    break

    if not by_job:
        return stages

    rows = scoped.session.execute(
        sqltext(
            """
            SELECT job_id, seq, phase, event_type, level, message, payload
              FROM helix_job_events
             WHERE job_id = ANY(:ids)
             ORDER BY job_id, seq
            """
        ),
        {"ids": [uuid.UUID(j) for j in by_job]},
    ).mappings().all()

    for r in rows:
        entry = by_job.get(str(r["job_id"]))
        if entry is None:
            continue
        payload = r["payload"] if isinstance(r["payload"], dict) else {}
        entry["events"].append({
            "phase": r["phase"],
            "event_type": r["event_type"],
            "level": r["level"],
            "message": r["message"],
            # NUMBERS ONLY, AND `bool` IS NOT A NUMBER HERE.
            #
            # `isinstance(True, int)` is True in Python, so a plain int test let
            # `implemented: true` through as a count and the trace printed
            # "implemented 1" beside real figures. A flag is not a measurement.
            "counts": {
                k: v for k, v in payload.items()
                if isinstance(v, int) and not isinstance(v, bool)
            },
            "pass_key": payload.get("pass_key"),
        })

    for entry in stages:
        # LAST OCCURRENCE WINS for a repeated progress line. A job that retries
        # emits the same sentence again; three identical rows in a trace is
        # noise that hides the rows that differ.
        seen: dict[tuple, dict] = {}
        for ev in entry["events"]:
            seen[(ev["phase"], ev["message"])] = ev
        entry["events"] = list(seen.values())
    return stages


@router.get("/products/{product_id}/pulse/runs/{run_id}",
            dependencies=[Depends(requires("lake.read"))])
def product_pulse_run(
    product_id: uuid.UUID,
    run_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """One run in full, including everything it decided not to do."""
    from ..errors import HelixError  # noqa: PLC0415

    row = scoped.session.execute(
        sqltext("SELECT * FROM helix_pulse_runs WHERE id = :r AND product_id = :p"),
        {"r": run_id, "p": product_id},
    ).mappings().first()
    if row is None:
        raise HelixError(
            status=404, code="pulse.run_not_found",
            message="No such Pulse run for this product.",
            reason_code="PULSE_RUN_NOT_FOUND",
            remediation="Open the Pulse tab and pick a run from the history.",
        )
    out = _run_json(dict(row))
    # WHAT EACH STAGE ACTUALLY DID, not only that it ran.
    #
    # The narration records the outer pipeline -- queued, captured, detected,
    # planned, stage_start, stage_done -- and each `stage_start` carries the
    # `job_id` of the child that does the work. Everything a person opens a
    # trace to see (how many entities, which passes ran, what was refused) is
    # in THAT job's events, and nothing joined the two. So a trace could say
    # `stage_done stage=meaning:synthesize` and not one number about what the
    # synthesis produced.
    out["stages"] = _stage_detail(scoped, out.get("narration") or [])
    out["pending_artifacts"] = scoped.session.execute(
        sqltext(
            "SELECT count(*) FROM helix_context_artifacts "
            " WHERE product_id = :p AND state = 'proposed' AND recorded_to IS NULL"
        ),
        {"p": product_id},
    ).scalar() or 0
    return out


class PulseDecisionBody(BaseModel):
    note: str | None = None


@router.post("/products/{product_id}/pulse/runs/{run_id}:resume",
             dependencies=[Depends(requires("pulse.operate"))])
def resume_product_pulse(
    product_id: uuid.UUID,
    run_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Carry a blocked refresh on, once its identity questions are answered.

    Refused while the checkpoint is still open, by name and with the count —
    a resume that quietly stops at the same gate is a button that does nothing.
    """
    from ..errors import invalid_action  # noqa: PLC0415
    from ..pulse import refresh as pulse_refresh  # noqa: PLC0415

    _pulse_product(scoped, product_id)
    try:
        out = pulse_refresh.resume_run(
            scoped, run_id=run_id, actor=principal.user_id,
        )
    except ValueError as exc:
        raise invalid_action(
            message=str(exc),
            remediation=(
                "Open Atlas and settle the identity questions this rebuild "
                "raised, then resume."
            ),
        ) from exc
    scoped.session.commit()
    scoped.renew_context()
    return out


@router.post("/products/{product_id}/pulse/runs/{run_id}:approve",
             # `proposal.gate`, not `pulse.operate`: operating the refresh is
             # the maker's job (Creator holds it), deciding what it produced is
             # the checker's (Reviewer / Workspace Admin / Super Admin). With
             # the operate guard, the person who ran the refresh approved it.
             dependencies=[Depends(requires("proposal.gate"))])
def approve_product_pulse(
    product_id: uuid.UUID,
    run_id: uuid.UUID,
    body: PulseDecisionBody | None = None,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """**The one human decision.** Approve everything, and let the new bundle serve.

    Every context artifact this refresh proposed is approved and published here,
    so the reviewer is not sent to a second screen to finish what they just
    agreed to. Before this call the product answers exactly as it did yesterday;
    after it, it answers from the refreshed model.
    """
    from ..errors import invalid_action  # noqa: PLC0415
    from ..pulse import refresh as pulse_refresh  # noqa: PLC0415

    _pulse_product(scoped, product_id)
    try:
        out = pulse_refresh.apply_run(
            scoped, run_id=run_id, actor=principal.user_id,
            note=(body.note if body else None),
        )
    except ValueError as exc:
        raise invalid_action(
            message=str(exc),
            remediation="Reload the Pulse tab — this run has already been decided.",
        ) from exc
    scoped.session.commit()
    scoped.renew_context()
    return out


@router.post("/products/{product_id}/pulse/runs/{run_id}:reject",
             # Same guard as :approve — reject is the other half of the same
             # decision, and a decision gate with a weaker "no" than "yes"
             # invites refusing-by-proxy.
             dependencies=[Depends(requires("proposal.gate"))])
def reject_product_pulse(
    product_id: uuid.UUID,
    run_id: uuid.UUID,
    body: PulseDecisionBody | None = None,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Keep serving what was being served before this run.

    Discards the bundle generations the run produced. The refreshed model stays
    RECORDED and UNSERVED — it is not un-written, because the model is
    bitemporal and deleting revisions to simulate an undo would destroy the
    history that makes it defensible.
    """
    from ..errors import invalid_action  # noqa: PLC0415
    from ..pulse import refresh as pulse_refresh  # noqa: PLC0415

    _pulse_product(scoped, product_id)
    try:
        out = pulse_refresh.reject_run(
            scoped, run_id=run_id, actor=principal.user_id,
            note=(body.note if body else None),
        )
    except ValueError as exc:
        raise invalid_action(
            message=str(exc),
            remediation="Reload the Pulse tab — this run has already been decided.",
        ) from exc
    scoped.session.commit()
    scoped.renew_context()
    return out


@router.get("/pulse/products", dependencies=[Depends(requires("lake.read"))])
def pulse_fleet(
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Every product with a Pulse policy, and where its latest run stands.

    The Operations view. A per-product screen answers "is THIS product fresh";
    an operator's question is "which of my thirty need me", and answering it by
    opening thirty tabs is how the one awaiting approval waits a week.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT p.product_id, p.lake_id, p.enabled, p.trigger_mode,
                   p.interval_days, p.cron, p.require_approval,
                   p.last_run_at, p.next_run_at,
                   cp.name AS product_name, l.name AS lake_name,
                   r.id AS run_id, r.state AS run_state, r.started_at,
                   r.generation_before, r.generation_after
              FROM helix_pulse_policies p
              JOIN helix_context_products cp ON cp.id = p.product_id
              LEFT JOIN helix_lakes l ON l.id = p.lake_id
              LEFT JOIN LATERAL (
                    SELECT id, state, started_at, generation_before,
                           generation_after
                      FROM helix_pulse_runs
                     WHERE product_id = p.product_id
                     ORDER BY started_at DESC
                     LIMIT 1
              ) r ON true
             ORDER BY
                   -- Awaiting approval first: it is the only state that is
                   -- waiting on a person, and it is the reason to open this
                   -- screen at all.
                   (r.state = 'awaiting_approval') DESC,
                   (r.state = 'blocked') DESC,
                   (r.state = 'failed') DESC,
                   p.next_run_at NULLS LAST
            """
        )
    ).mappings().all()

    products = [{
        "product_id": str(r["product_id"]),
        "product_name": r["product_name"],
        "lake_id": str(r["lake_id"]),
        "lake_name": r["lake_name"],
        "enabled": r["enabled"],
        "trigger_mode": r["trigger_mode"],
        "interval_days": r["interval_days"],
        "cron": r["cron"],
        "require_approval": r["require_approval"],
        "last_run_at": r["last_run_at"].isoformat() if r["last_run_at"] else None,
        "next_run_at": r["next_run_at"].isoformat() if r["next_run_at"] else None,
        "run": ({
            "id": str(r["run_id"]), "state": r["run_state"],
            "started_at": r["started_at"].isoformat() if r["started_at"] else None,
            "generation_before": r["generation_before"],
            "generation_after": r["generation_after"],
        } if r["run_id"] else None),
    } for r in rows]

    return {
        "products": products,
        "counts": {
            "configured": len(products),
            "enabled": sum(1 for p in products if p["enabled"]),
            "awaiting_approval": sum(
                1 for p in products
                if (p["run"] or {}).get("state") == "awaiting_approval"
            ),
            #: Counted separately from `awaiting_approval` because they need
            #: different things: one needs a yes, the other needs answers.
            "blocked": sum(
                1 for p in products if (p["run"] or {}).get("state") == "blocked"
            ),
            "failed": sum(
                1 for p in products if (p["run"] or {}).get("state") == "failed"
            ),
        },
    }

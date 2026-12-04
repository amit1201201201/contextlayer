"""Context Pulse — change capture and incremental derivation.

Most "AI knowledge bases" rot the moment they are built. Pulse is what stops
that, and the whole design reduces to one sentence:

> **Data flows; meaning waits for a human.**

A salary row changes at 09:14 and by 09:16 the watermarks, counts and freshness
badge are current — nobody was asked anything, because nothing *meant* anything
new. At 11:02 IT adds a column and that opens a review task, because a new
column is new meaning and applying it unreviewed is how a lake silently starts
answering differently.

Capture is a **ladder**, not a mechanism, and every connection sits visibly on
the highest rung its source and its owner allow. The three tricks below are the
entire industry's answer to *"how do you find out what changed?"* — push,
ask-since, and compare — and all three converge on the same normalized envelope,
after which Pulse neither knows nor cares where a change came from.
"""
from __future__ import annotations

import logging

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable, Sequence

from sqlalchemy import text as sqltext

from . import risk
from .. import ledger
from ..db.session import TenantSession

#: Kinds a schema change can take. `schema_change` is the one that gates.
DATA_LEVEL = {"row_change"}
MEANING_LEVEL = {"schema_change", "doc_added", "doc_modified", "doc_removed"}
DOCUMENT_OBJECT_KINDS = {"document", "spreadsheet", "text"}
MAX_DOCUMENT_EVENTS_PER_JOB = 25


@dataclass
class ChangeEvent:
    """The one envelope every tier emits.

    ``payload_ref`` is a **pointer to staged detail, never inline bulk data**:
    an event carrying a megabyte of rows turns the queue into a data store and
    the first replay into an outage.
    """

    connection_id: uuid.UUID
    kind: str
    entity: str
    op: str | None = None
    cursor: str | None = None
    observed_at: datetime | None = None
    payload_ref: str | None = None
    capture_tier: str | None = None
    lake_id: uuid.UUID | None = None
    detail: dict[str, Any] = field(default_factory=dict)

    def idempotency_key(self) -> str:
        """Dedupe on redelivery.

        Every tier delivers at least once, and at-least-once delivery without
        an idempotency key is at-least-once *derivation* — which double-counts
        and is very hard to notice, because the numbers stay plausible.
        """
        # `detail` is part of the key, and has to be.
        #
        # A snapshot-diff tier carries no cursor and no observed_at, so without
        # it every structural change to one table hashed identically: a column
        # added today and a DIFFERENT column added next month produced the same
        # key, and the second was dropped as a duplicate forever. Dedupe is
        # meant to absorb REDELIVERY of one change, not to collapse distinct
        # ones — and the failure was silent, which is the worst property a
        # dropped governance event can have.
        #
        # Sorted keys so the same change always hashes the same way; an empty
        # detail contributes nothing, so every other tier's keys are unchanged.
        material = "|".join(
            [str(self.connection_id), self.kind, self.entity, self.op or "",
             self.cursor or "", (self.observed_at or datetime.min).isoformat(),
             json.dumps(self.detail, sort_keys=True, default=str) if self.detail else ""]
        )
        return hashlib.sha256(material.encode()).hexdigest()[:40]

    @property
    def is_meaning_level(self) -> bool:
        return self.kind in MEANING_LEVEL


def emit(scoped: TenantSession, events: Sequence[ChangeEvent]) -> int:
    """Land events on the durable queue. Duplicates are dropped silently.

    Silently is correct here: a redelivered event is the transport working as
    designed, not an error worth surfacing.
    """
    written = 0
    for e in events:
        result = scoped.session.execute(
            sqltext(
                """
                INSERT INTO helix_change_events
                  (id, org_id, connection_id, lake_id, kind, entity, op, cursor,
                   observed_at, captured_at, payload_ref, idempotency_key,
                   capture_tier, detail, data_class)
                VALUES (:id, :org, :conn, :lake, :kind, :entity, :op, :cursor,
                        :observed, now(), :ref, :idem, :tier,
                        CAST(:detail AS jsonb), 'operational_metadata')
                ON CONFLICT (org_id, connection_id, idempotency_key) DO NOTHING
                """
            ),
            {
                "id": uuid.uuid4(), "org": scoped.org_id, "conn": e.connection_id,
                "lake": e.lake_id, "kind": e.kind, "entity": e.entity, "op": e.op,
                "cursor": e.cursor, "observed": e.observed_at, "ref": e.payload_ref,
                "idem": e.idempotency_key(), "tier": e.capture_tier,
                # PERSISTED at last. `detail` has been on this dataclass since
                # Pulse was written and is hashed into `idempotency_key`, so it
                # was already load-bearing for dedupe -- and there was no column
                # to write it to, so discovery computed exactly which columns
                # changed and threw it away at the INSERT.
                "detail": json.dumps(e.detail or {}, default=str),
            },
        )
        written += result.rowcount or 0
    return written


# --------------------------------------------------------------------------- #
#  The three tricks — T4 poll, T5 snapshot diff, T2 trigger drain
# --------------------------------------------------------------------------- #
log = logging.getLogger(__name__)


def poll_watermark(
    scoped: TenantSession,
    *,
    connection_id: uuid.UUID,
    connector,
    config: dict[str, Any],
    entity: str,
    schema_name: str | None = None,
    cursor_column: str,
    lake_id: uuid.UUID | None = None,
    key_column: str | None = None,
) -> list[ChangeEvent]:
    """**T4 · ask-since.** *"Anything new since 3pm?"*

    The framework owns the cursor, not the connector — which is what makes this
    uniform across dialects that spell "changed since" five different ways.

    `key_column` turns the poll into a DELTA. Each record is already read in
    full here; without a key there is nothing to compare it against and the only
    honest answer is "this entity changed". With one, the row's last seen values
    are on hand and the answer becomes "E-1005's work_email went from X to Y".
    """
    watermark_entity = f"{schema_name}.{entity}" if schema_name else entity
    row = scoped.session.execute(
        sqltext(
            "SELECT cursor FROM helix_capture_watermarks "
            "WHERE connection_id = :c AND entity = :e"
        ),
        {"c": connection_id, "e": watermark_entity},
    ).first()
    cursor = row.cursor if row else None

    events: list[ChangeEvent] = []
    latest = cursor
    # KEPT, NOT DISCARDED. Every record is read in full below; holding them lets
    # `deltas.record` say what each row changed FROM rather than only that the
    # entity moved. Bounded by the poll's own batch, which the connector caps.
    batch: list[dict[str, Any]] = []
    for record in connector.read(
        config, {"object": entity, "schema_name": schema_name,
                 "cursor_column": cursor_column, "cursor": cursor}
    ):
        value = record.get(cursor_column)
        batch.append(dict(record))
        events.append(
            ChangeEvent(
                connection_id=connection_id, kind="row_change", entity=entity,
                op="upsert", cursor=str(value), observed_at=_as_dt(value),
                capture_tier="T4", lake_id=lake_id,
                detail={"schema_name": schema_name},
            )
        )
        if value is not None and (latest is None or str(value) > str(latest)):
            latest = str(value)

    if batch and key_column:
        from . import deltas  # noqa: PLC0415

        counts = deltas.record(
            scoped, connection_id=connection_id, lake_id=lake_id,
            entity=entity, schema_name=schema_name, key_column=key_column,
            rows=batch,
        )
        log.info("deltas for %s: %s", entity, counts)
    elif batch and not key_column:
        # Said out loud. Without a declared key this entity can only ever report
        # "something changed", and a steward reading the Pulse tab should know
        # that is a missing declaration rather than a quiet table.
        log.info("deltas for %s skipped: no key column declared", entity)

    if latest and latest != cursor:
        _set_watermark(scoped, connection_id, watermark_entity, latest)

    return events


def snapshot_diff(
    scoped: TenantSession,
    *,
    connection_id: uuid.UUID,
    connector,
    config: dict[str, Any],
    entity: str,
    schema_name: str | None = None,
    key_column: str,
    lake_id: uuid.UUID | None = None,
) -> list[ChangeEvent]:
    """**T5 · compare.** For sources with no change signal at all.

    Photograph the shelf, compare with yesterday's photograph. Expensive and
    slow — and the **only** tier that detects deletions on a source without a
    change feed, which is why it exists rather than being written off as crude.
    """
    watermark_entity = f"{schema_name}.{entity}" if schema_name else entity
    previous_row = scoped.session.execute(
        sqltext(
            "SELECT content_hash FROM helix_capture_watermarks "
            "WHERE connection_id = :c AND entity = :e"
        ),
        {"c": connection_id, "e": watermark_entity},
    ).first()
    previous: dict[str, str] = json.loads(previous_row.content_hash) if (
        previous_row and previous_row.content_hash
    ) else {}

    current: dict[str, str] = {}
    # THE ROWS, NOT ONLY THEIR HASHES. This loop already reads every record in
    # full and kept sixteen hex characters of each. The hash answers "did this
    # change"; the row answers "from what to what", which is the question people
    # actually ask. Bounded by the same 100k limit as the read.
    rows_by_key: dict[str, dict[str, Any]] = {}
    for record in connector.read(
        config, {"object": entity, "schema_name": schema_name, "limit": 100_000}
    ):
        key = str(record.get(key_column))
        rows_by_key[key] = dict(record)
        current[key] = hashlib.sha256(
            json.dumps(record, sort_keys=True, default=str).encode()
        ).hexdigest()[:16]

    events: list[ChangeEvent] = []
    for key, digest in current.items():
        if key not in previous:
            events.append(_snap(connection_id, entity, key, "insert", lake_id,
                                schema_name))
        elif previous[key] != digest:
            events.append(_snap(connection_id, entity, key, "update", lake_id,
                                schema_name))

    # The half a watermark poll cannot see.
    vanished = previous.keys() - current.keys()
    for key in vanished:
        events.append(_snap(connection_id, entity, key, "delete", lake_id,
                            schema_name))

    from . import deltas  # noqa: PLC0415

    if rows_by_key:
        counts = deltas.record(
            scoped, connection_id=connection_id, lake_id=lake_id,
            entity=entity, schema_name=schema_name, key_column=key_column,
            rows=list(rows_by_key.values()),
        )
        log.info("deltas for %s (snapshot): %s", entity, counts)

    # A DELETE IS A DELTA TOO, and this is the only tier that can produce one.
    # `before` comes from the shadow copy; there is no `after`, which is the
    # whole point. The snapshot row goes with it — keeping it would make the
    # next poll believe the row is still there and re-insert it.
    for key in vanished:
        deltas.record_delete(
            scoped, connection_id=connection_id, lake_id=lake_id,
            entity=entity, schema_name=schema_name, row_key=key,
        )

    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_capture_watermarks
              (id, org_id, connection_id, entity, content_hash, last_captured_at, data_class)
            VALUES (:id, :org, :c, :e, :hash, now(), 'operational_metadata')
            ON CONFLICT (org_id, connection_id, entity)
            DO UPDATE SET content_hash = EXCLUDED.content_hash,
                          last_captured_at = now()
            """
        ),
        {"id": uuid.uuid4(), "org": scoped.org_id, "c": connection_id,
         "e": watermark_entity,
         "hash": json.dumps(current)},
    )
    return events


def _snap(connection_id, entity, key, op, lake_id, schema_name=None) -> ChangeEvent:
    return ChangeEvent(
        connection_id=connection_id, kind="row_change", entity=entity, op=op,
        cursor=key, observed_at=datetime.now(timezone.utc), capture_tier="T5",
        lake_id=lake_id, detail={"key": key, "schema_name": schema_name},
    )


def _set_watermark(scoped, connection_id, entity, cursor) -> None:
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_capture_watermarks
              (id, org_id, connection_id, entity, cursor, last_captured_at, data_class)
            VALUES (:id, :org, :c, :e, :cur, now(), 'operational_metadata')
            ON CONFLICT (org_id, connection_id, entity)
            DO UPDATE SET cursor = EXCLUDED.cursor, last_captured_at = now()
            """
        ),
        {"id": uuid.uuid4(), "org": scoped.org_id, "c": connection_id,
         "e": entity, "cur": cursor},
    )


# --------------------------------------------------------------------------- #
#  Incremental derivation
# --------------------------------------------------------------------------- #
def plan_derivation(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID,
    connection_id: uuid.UUID | None = None,
    product_id: uuid.UUID | None = None,
) -> list[uuid.UUID]:
    """Map → plan → gate. **Debounced.**

    Ten thousand row-changes in one table collapse into **one** refresh job.
    Without that, a bulk load produces ten thousand jobs, each re-deriving the
    same concept, and the queue never drains.

    The gate is the important half: *data-level* changes are planned to run
    automatically, *meaning-level* ones are planned as **gated** and open a
    review task. A new column is new meaning, and applying it unreviewed is how
    a lake starts answering differently with nobody having decided that.
    """
    pending = scoped.session.execute(
        sqltext(
            """
            -- `detail` is selected because the capture side ALREADY records
            -- which columns changed (`build_routes.py:409,416` writes
            -- {"columns": [...]} and {"added": [...], "removed": [...]}) and
            -- this planner used to discard it. Reading it is the difference
            -- between "something about that object changed" and "that object
            -- lost this column" — and therefore between re-deriving every
            -- concept grounded in the table and re-deriving the ones that
            -- actually read the column that moved.
            SELECT id, kind, entity, connection_id, detail
            FROM helix_change_events
            WHERE lake_id = :lake
              AND (CAST(:conn AS uuid) IS NULL OR connection_id = CAST(:conn AS uuid))
              AND processed_at IS NULL AND dead_lettered_at IS NULL
            ORDER BY captured_at
            LIMIT 50000
            """
        ),
        {"lake": lake_id, "conn": connection_id},
    ).all()

    if not pending:
        return []

    # Debounce: one job per (connection, entity, meaning-level?) rather than one
    # per event.
    buckets: dict[tuple, list[uuid.UUID]] = {}
    #: Per bucket: the changed column names, or None the moment ANY event in it
    #: names none. Narrowing on a partial answer would under-report the blast
    #: radius, and an under-reported radius ships a stale definition — strictly
    #: worse than re-deriving too much.
    bucket_cols: dict[tuple, set[str] | None] = {}
    #: Per bucket: the risk class, escalated across its events. MAXIMUM and not
    #: majority — one dropped column inside ten thousand row changes decides the
    #: batch, and any other rule is a mechanism for hiding it.
    bucket_risk: dict[tuple, tuple[str, list[str]]] = {}
    document_counts: dict[uuid.UUID, int] = {}
    for e in pending:
        cls, why = risk.classify(str(e.kind), e.detail)
        schema_name = str((e.detail or {}).get("schema_name") or "")
        entity = e.entity
        # New files are proposal-only and independent, so group them into
        # bounded source batches.  A 1,000-file directory previously created
        # 1,000 derivation jobs and took hours to drain at 20 jobs per sweep.
        # Modified files are NOT grouped with additions: they are review-gated
        # and one automatic addition must never carry changed evidence through
        # that human gate.
        if (
            cls == risk.PROPOSAL_ONLY
            and str((e.detail or {}).get("object_kind") or "").lower()
            in DOCUMENT_OBJECT_KINDS
        ):
            offset = document_counts.get(e.connection_id, 0)
            batch = offset // MAX_DOCUMENT_EVENTS_PER_JOB
            document_counts[e.connection_id] = offset + 1
            schema_name = ""
            entity = f"__new_documents_batch_{batch}__"
        key = (e.connection_id, schema_name, entity,
               e.kind in MEANING_LEVEL)
        buckets.setdefault(key, []).append(e.id)

        prev_cls, prev_why = bucket_risk.get(key, (risk.SAFE_REFRESH, []))
        bucket_risk[key] = (
            risk.escalate(prev_cls, cls),
            prev_why if why in prev_why else [*prev_why, why],
        )

        named = _changed_columns(e.detail)
        if key not in bucket_cols:
            bucket_cols[key] = set(named) if named else None
        elif bucket_cols[key] is not None:
            if named:
                bucket_cols[key].update(named)
            else:
                bucket_cols[key] = None

    job_ids: list[uuid.UUID] = []
    for (conn_id, schema_name, entity, meaning), event_ids in buckets.items():
        job_id = uuid.uuid4()
        cols = bucket_cols.get((conn_id, schema_name, entity, meaning))
        risk_class, risk_reasons = bucket_risk.get(
            (conn_id, schema_name, entity, meaning), (risk.SAFE_REFRESH, [])
        )
        affected = _affected_concepts(
            scoped, lake_id=lake_id, connection_id=conn_id,
            schema_name=schema_name or None, entity=entity,
            product_id=product_id,
            columns=sorted(cols) if cols else None,
        )

        scoped.session.execute(
            sqltext(
                """
                INSERT INTO helix_derivation_jobs
                  (id, org_id, lake_id, product_id, connection_id, trigger_kind,
                   event_count, trigger_event_ids, affected_concept_ids,
                   meaning_level, state,
                   data_class)
                VALUES (:id, :org, :lake, :prod, :conn, :trig, :n,
                        CAST(:events AS jsonb), CAST(:aff AS jsonb), :meaning, :state,
                        'operational_metadata')
                """
            ),
            {
                "id": job_id, "org": scoped.org_id, "lake": lake_id,
                "prod": product_id, "conn": conn_id,
                "trig": "schema_drift" if meaning else "change_event",
                "n": len(event_ids),
                "events": json.dumps([str(value) for value in event_ids]),
                "aff": json.dumps([str(a) for a in affected]),
                # `meaning_level` stays the stored boolean the column declares,
                # and is now DERIVED from the risk class rather than being the
                # decision itself. The class is the finer answer; the flag
                # remains for every reader written against it.
                "meaning": risk_class not in risk.AUTOMATIC,
                # The gate, from the class rather than from a flag.
                #
                # `safe_refresh` and `proposal_only` run — the second writes
                # CANDIDATES, which is the whole reason it is allowed to run
                # unattended. `review_required` and `blocked` wait for a human,
                # and the difference between them is what the review item says,
                # not whether one is raised.
                "state": "queued" if risk_class in risk.AUTOMATIC else "gated",
            },
        )

        if risk_class not in risk.AUTOMATIC:
            item_id = _open_review(
                scoped, lake_id=lake_id, job_id=job_id,
                entity=(f"{schema_name}.{entity}" if schema_name else entity),
                affected=affected, event_count=len(event_ids),
                product_id=product_id,
                risk_class=risk_class, reasons=risk_reasons,
            )
            # LINK IT BACK. `ck_helix_derivation_jobs_meaning_waits_for_a_human`
            # refuses to complete a meaning-level job whose `queue_item_id` is
            # NULL — the schema enforcing the module's own rule. The link was
            # never written, so the constraint held (nothing could complete a
            # gated job) while the job could not name the decision it was
            # waiting on, and a steward resolving the item had no way back to
            # the work it unblocked.
            if item_id is not None:
                scoped.session.execute(
                    sqltext(
                        "UPDATE helix_derivation_jobs SET queue_item_id = :q, "
                        "       updated_at = now() "
                        " WHERE org_id = :o AND id = :j"
                    ),
                    {"q": item_id, "o": scoped.org_id, "j": job_id},
                )

        scoped.session.execute(
            sqltext("UPDATE helix_change_events SET processed_at = now() WHERE id = ANY(:ids)"),
            {"ids": event_ids},
        )
        job_ids.append(job_id)

    return job_ids


def _changed_columns(detail) -> list[str]:
    """The column names a change event names, across the shapes we emit.

    `object_added` writes ``{"columns": [...]}``; `columns_changed` writes
    ``{"added": [...], "removed": [...]}``. A REMOVED column matters most: its
    mappings still exist and point at something the source no longer has, which
    is precisely the concept that must be re-derived.

    Returns `[]` — not None — for an event that names no columns, so the caller
    treats "no columns mentioned" as "the whole object" rather than "nothing".
    """
    if not isinstance(detail, dict):
        return []
    out: list[str] = []
    for key in ("columns", "added", "removed", "changed"):
        v = detail.get(key)
        if isinstance(v, list):
            out.extend(str(x) for x in v if isinstance(x, (str, int)))
        elif isinstance(v, dict):
            out.extend(str(k) for k in v)
    return out


def _affected_concepts(
    scoped, *, lake_id: uuid.UUID, connection_id: uuid.UUID,
    entity: str, schema_name: str | None = None,
    product_id: uuid.UUID | None = None,
    columns: list[str] | None = None,
) -> list[uuid.UUID]:
    """Which concepts a change to this source object touches.

    Walks the dependency closure the lake already encodes rather than
    re-deriving everything: that is what makes derivation *incremental* instead
    of a nightly rebuild wearing a different name.

    **The seed now comes from `helix_semantic_mappings`.** It used to be
    ``title = :entity OR path LIKE '%' || :entity`` — a leading-wildcard scan
    matching a *business title* against a *table name*, which by construction
    could not see the rename the ontology engine exists to make. Wherever a
    source object is called one thing and its concept another — which is the
    normal outcome of modelling — the match found nothing. So the impact planner
    reported an empty blast radius for the common case and a coincidental one
    for the rest.

    `columns` narrows it further when the event carries them: from *everything
    reading this table* to *everything reading what actually changed*.

    The name match is KEPT as a union, not replaced. Mappings only exist for
    concepts synthesised since P3, and a partially-mapped lake must not silently
    report a smaller blast radius than the one it had before — under-reporting
    impact is the failure mode that ships a stale definition.

    **Narrowing subtracts; it never restricts the walk.** The obvious
    implementation — seed the closure from the column-matched concepts only —
    was measured against the reference lake and dropped five metrics on a
    `employees.full_name` change. Those metrics ground in the *table*, at table
    granularity, with no column-level evidence anywhere, so nothing knows
    whether they read `full_name` or not. Assuming they do not is precisely the
    under-reporting above.

    So the closure is always walked in full, and a concept is removed only when
    the index can affirmatively say it is unaffected:

        excluded = {concepts with column mappings on this object}
                 − {concepts whose mappings match the changed columns}

    A concept with no mapping on this object is never excluded, because there is
    no evidence to exclude it with. Today that keeps metrics in every radius;
    they narrow for free once metric attributes carry mappings too, with no
    change here.
    """
    mapped = scoped.session.execute(
        sqltext(
            """
            SELECT DISTINCT concept_id FROM helix_semantic_mappings
             WHERE org_id = :org AND lake_id = :lake
               AND product_id IS NOT DISTINCT FROM :pid
               AND connection_id = :conn
               AND schema_name IS NOT DISTINCT FROM :schema
               AND object_name = :entity
               AND state = 'active'
               AND (CAST(:cols AS text[]) IS NULL OR column_name = ANY(CAST(:cols AS text[])))
            """
        ),
        {"org": scoped.org_id, "lake": lake_id, "pid": product_id,
         "conn": connection_id, "schema": schema_name,
         "entity": entity, "cols": columns or None},
    ).scalars().all()

    named = scoped.session.execute(
        sqltext(
            """
            SELECT id FROM helix_concepts
            WHERE lake_id = :lake AND recorded_to IS NULL
              -- EXACT LAYER. A derivation rewrites ONE layer, so the blast
              -- radius written into the job must not name concepts belonging
              -- to another product. Without this the job row was correctly
              -- scoped while its payload listed every layer's concepts, and an
              -- executor reading that payload would rewrite them all.
              AND product_id IS NOT DISTINCT FROM :pid
              AND (
                   (frontmatter->'physical_source'->>'connection_id' = :conn_text
                    AND frontmatter->'physical_source'->>'object' = :entity
                    AND COALESCE(frontmatter->'physical_source'->>'schema', '')
                        = COALESCE(:schema, ''))
                   OR (frontmatter->'physical_source' IS NULL
                       AND title = :entity)
              )
            """
        ),
        {"lake": lake_id, "entity": entity, "pid": product_id,
         "conn_text": str(connection_id), "schema": schema_name},
    ).scalars().all()

    roots = list({*mapped, *named})
    if not roots:
        return []

    dependents = (
        scoped.session.execute(
            sqltext(
                """
                WITH RECURSIVE up AS (
                    SELECT e.from_concept_id AS id, 1 AS d,
                           ARRAY[e.to_concept_id, e.from_concept_id] AS seen
                    FROM helix_edges e
                    JOIN helix_edge_type_registry et ON et.id = e.edge_type_id
                    -- The concept join is NOT cosmetic. Without it the walk
                    -- returned SUPERSEDED revisions (52 exist in the reference
                    -- lake, and one reached a real blast radius) and concepts
                    -- from other layers -- the exact leak the roots query above
                    -- has a filter and a comment to prevent, reintroduced one
                    -- query later. A superseded revision must not even be a
                    -- BRIDGE, so the filter is in the recursive step too.
                    JOIN helix_concepts c ON c.id = e.from_concept_id
                     AND c.recorded_to IS NULL AND c.lake_id = :lake
                     AND c.product_id IS NOT DISTINCT FROM :pid
                    WHERE e.to_concept_id = ANY(:roots)
                      AND et.family IN ('grounding','governance')
                      AND e.recorded_to IS NULL AND e.proposal_state = 'accepted'
                    UNION ALL
                    SELECT e.from_concept_id, up.d + 1, up.seen || e.from_concept_id
                    FROM up
                    JOIN helix_edges e ON e.to_concept_id = up.id
                    JOIN helix_edge_type_registry et ON et.id = e.edge_type_id
                    JOIN helix_concepts c ON c.id = e.from_concept_id
                     AND c.recorded_to IS NULL AND c.lake_id = :lake
                     AND c.product_id IS NOT DISTINCT FROM :pid
                    WHERE up.d < 5
                      AND NOT (e.from_concept_id = ANY(up.seen))
                      AND et.family IN ('grounding','governance')
                      AND e.recorded_to IS NULL AND e.proposal_state = 'accepted'
                )
                SELECT DISTINCT id FROM up
                """
            ),
            {"roots": roots, "lake": lake_id, "pid": product_id},
        ).scalars().all()
        if roots else []
    )

    radius = {*roots, *dependents}
    if not columns:
        return list(radius)

    # Subtract only what the index can affirmatively clear. `have_evidence` is
    # every concept with a column mapping on this object; `mapped` is those
    # whose mapping matches what changed. The difference is the set we KNOW is
    # untouched. Everything else stays, evidence-free and therefore in.
    have_evidence = set(
        scoped.session.execute(
            sqltext(
                "SELECT DISTINCT concept_id FROM helix_semantic_mappings "
                " WHERE org_id = :org AND lake_id = :lake "
                "   AND product_id IS NOT DISTINCT FROM :pid "
                "   AND connection_id = :conn "
                "   AND schema_name IS NOT DISTINCT FROM :schema "
                "   AND object_name = :entity AND state = 'active'"
            ),
            {"org": scoped.org_id, "lake": lake_id, "pid": product_id,
             "conn": connection_id, "schema": schema_name,
             "entity": entity},
        ).scalars().all()
    )
    return list(radius - (have_evidence - set(mapped)))


def _open_review(scoped, *, lake_id, job_id, entity, affected, event_count,
                 product_id=None, risk_class=None, reasons=None) -> uuid.UUID | None:
    """Open the steward's task, and return its id so the job can name it.

    Returns None when `ON CONFLICT DO NOTHING` found an existing open item for
    this (layer, entity) — the dedupe working — in which case the id of the
    EXISTING item is looked up rather than losing the link entirely. A second
    derivation waiting on the same unanswered question should point at that
    question, not at nothing.
    """
    item_id = uuid.uuid4()
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_review_queue_items
              (id, org_id, lake_id, product_id, kind, dedupe_key, subject_kind,
               subject_id, title, summary, origin_signal, channel, evidence_refs,
               confidence, state, data_class)
            VALUES (:id, :org, :lake, :pid, 'schema_drift', :dedupe,
                    'derivation_job', :job, :title, :summary, 'drift',
                    'pulse',
                    CAST(:ev AS jsonb), 0.95, 'open', 'operational_metadata')
            ON CONFLICT DO NOTHING
            """
        ),
        {
            "id": item_id, "org": scoped.org_id, "lake": lake_id,
            "pid": product_id,
            # The key is built from an entity NAME, which is genuinely identical
            # across two products watching one table -- so without product_id in
            # the key, `ON CONFLICT DO NOTHING` discarded the second product's
            # task with no row and no error.
            "dedupe": f"schema_drift:{product_id or ''}:{entity}", "job": job_id,
            # The class is in the TITLE, because "blocked" and "review required"
            # are different things to be told. A queue where every row says
            # "meaning-level change" is a queue that has to be opened row by row
            # to find the one that matters.
            "title": (
                f"{entity}: grounding is gone"
                if risk_class == risk.BLOCKED
                else f"{entity}: a definition may no longer hold"
            ),
            "summary": (
                # The reasons, verbatim from the classifier — they name the
                # column or the document that changed, which is the difference
                # between a task and a notification.
                " ".join(reasons or [])
                + f" {len(affected)} concept(s) depend on this source. "
                + (
                    "Re-deriving cannot fix it: the evidence itself is gone, so "
                    "the definitions need a decision, not a refresh."
                    if risk_class == risk.BLOCKED
                    else "Safe changes flowed automatically; this one waits for you."
                )
            ),
            "ev": json.dumps({
                "job_id": str(job_id), "entity": entity,
                "risk_class": risk_class,
                "kinds": [risk_class] if risk_class else [],
                "event_count": event_count,
                "reasons": reasons or [],
                "affected": [str(a) for a in affected],
                "concepts": [{"id": str(a)} for a in affected],
            }),
        },
    )

    # `ON CONFLICT DO NOTHING` means the insert may have found an existing open
    # item for this (layer, entity) — the dedupe working as designed. The link
    # must then point at the EXISTING question, not at a row that was never
    # written: a second derivation waiting on the same unanswered decision
    # should name that decision.
    return scoped.session.execute(
        sqltext(
            "SELECT id FROM helix_review_queue_items "
            " WHERE org_id = :o AND lake_id = :l "
            "   AND product_id IS NOT DISTINCT FROM :p AND dedupe_key = :d "
            "   AND state IN ('open','claimed','parked') "
            " ORDER BY created_at DESC LIMIT 1"
        ),
        {"o": scoped.org_id, "l": lake_id, "p": product_id,
         "d": f"schema_drift:{product_id or ''}:{entity}"},
    ).scalar()


def measure_freshness(
    scoped: TenantSession, *, connection_id: uuid.UUID, lake_id: uuid.UUID | None = None
) -> dict[str, Any]:
    """Declared tier vs **achieved** lag, side by side.

    Publishing both is the point. A declared tier alone is a promise; the
    observed p95 is whether it was kept, and a connection that claims "live" and
    delivers hourly should say so on its own page rather than be discovered.
    """
    # THE TIER IS THE CONNECTION'S, NOT THE EVENT'S. Grouping by the event's
    # tier and taking `.first()` returned an ARBITRARY group whenever a
    # connection had events at more than one tier — which every real connection
    # does, since a schema re-read is T5 and a row poll on the same source is
    # T4. The SLO row was then written for whichever group the planner happened
    # to return first, so a source promising T4 could be recorded as breaching
    # a T3 target it never declared. Nothing errored; the number was simply
    # about a different promise than the one on the page.
    row = scoped.session.execute(
        sqltext(
            """
            SELECT c.capture_tier,
                   percentile_disc(0.5) WITHIN GROUP (
                       ORDER BY EXTRACT(EPOCH FROM (e.captured_at - e.observed_at))) AS p50,
                   percentile_disc(0.95) WITHIN GROUP (
                       ORDER BY EXTRACT(EPOCH FROM (e.captured_at - e.observed_at))) AS p95
            FROM helix_change_events e
            JOIN helix_connections c ON c.id = e.connection_id
            WHERE e.connection_id = :c AND e.observed_at IS NOT NULL
              AND e.captured_at > now() - interval '7 days'
            GROUP BY c.capture_tier
            """
        ),
        {"c": connection_id},
    ).first()

    if row is None:
        return {"measured": False, "note": "no observed events in the last 7 days"}

    target = {"T1": 60, "T2": 120, "T3": 60, "T4": 3600, "T5": 86400, "T6": 300}.get(
        row.capture_tier or "T5", 86400
    )
    p95 = int(row.p95 or 0)

    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_freshness_slos
              (id, org_id, connection_id, lake_id, declared_tier, target_seconds,
               observed_p50_seconds, observed_p95_seconds, measured_at, breaching,
               data_class)
            VALUES (:id, :org, :c, :lake, :tier, :target, :p50, :p95, now(), :breach,
                    'operational_metadata')
            """
        ),
        {
            "id": uuid.uuid4(), "org": scoped.org_id, "c": connection_id, "lake": lake_id,
            "tier": row.capture_tier or "T5", "target": target,
            "p50": int(row.p50 or 0), "p95": p95, "breach": p95 > target,
        },
    )

    return {
        "measured": True, "declared_tier": row.capture_tier,
        "target_seconds": target, "observed_p95_seconds": p95,
        "breaching": p95 > target,
        "label": (
            f"{row.capture_tier} · achieved p95 {p95}s against a {target}s target"
        ),
    }


def _as_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return None

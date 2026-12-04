"""What a row said before, and what it says now.

Pulse could say `employees` changed. It could not say that `E-1005`'s
`work_email` went from `sunita.kapoor@example.com` to
`sunita.kapoor@northwind.example.com`, which is the question people actually ask
when a number moves.

The information was already there. `events.poll_watermark` reads each changed
record in full and kept `{"schema_name": ...}` out of it — the delta was in hand
and thrown away.

**"Before" needs a shadow copy, and there is no way around that.** Watermark
polling returns rows past a cursor; it has no idea what they used to say. So the
last seen value of each captured row is kept in `helix_row_snapshots`, and the
delta is the difference between that and what arrived.

Nothing is copied that a steward has not declared for capture. `capture_mode`
defaults to `none`, and an entity nobody declared costs one indexed lookup and
writes nothing.

**Capture is not the access control.** These rows hold real salaries and dates
of birth, and the Context Layer already decides who may read those: "an
Associate may not view the compensation of another employee" is an approved
artifact with a condition the resolver evaluates. Deltas are READ through that
same resolver — see `redact` — so a policy is a check on reading rather than a
reason to capture less. Redacting at capture would have created a second, weaker
copy of the rules, drifting from the one the product enforces.
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Iterable

from sqlalchemy import text as sqltext

log = logging.getLogger(__name__)

#: Columns whose movement is never interesting on its own. A cursor moving IS
#: the poll; recording it as a change would make every row look edited.
_NOISE = frozenset({"updated_at", "last_modified", "modified_at", "_etag"})


def _norm(value: Any) -> Any:
    """Comparable, and JSON-safe. Dates and decimals arrive as objects."""
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def changed_between(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    """Which columns actually moved, ignoring the ones that always do."""
    keys = (set(before) | set(after)) - _NOISE
    return sorted(k for k in keys if _norm(before.get(k)) != _norm(after.get(k)))


def record(scoped, *, connection_id: uuid.UUID, lake_id: uuid.UUID | None,
           entity: str, schema_name: str | None, key_column: str,
           rows: Iterable[dict[str, Any]],
           observed_at: datetime | None = None) -> dict[str, int]:
    """Compare each row against its last seen value and write the difference.

    Returns counts by operation, with `baseline` counting rows recorded on the
    FIRST pass over an entity — those are new to this platform, not to the
    business, and are seeded without claiming anything happened.

    Deletes are NOT inferred here: a watermark poll never sees them, and
    treating "absent from this batch" as deleted would delete the whole table
    every time the cursor advanced. `snapshot_diff` is the tier that can see a
    delete, and it says so explicitly.
    """
    out = {"insert": 0, "update": 0, "unchanged": 0, "skipped": 0, "baseline": 0}
    now = observed_at or datetime.now(timezone.utc)

    # THE FIRST CAPTURE IS A BASELINE, NOT AN INSERTION. Every row of a table
    # that has never been watched is new TO THIS PLATFORM and not new to the
    # business — writing 16 `insert` deltas the first time payroll is declared
    # claims sixteen payslips were created that day, which is false, and buries
    # the one row that actually moved under sixteen that did not. Nothing is
    # lost: the shadow copy is still written, so the very next change reports a
    # real before and a real after.
    # Read from the DECLARATION, not inferred from the snapshot count.
    # "This entity has no snapshots yet" is also true after its last row is
    # deleted, and after any table that is emptied and refilled — both would
    # re-baseline and swallow the very next real insertion.
    seeding = scoped.session.execute(
        sqltext(
            "SELECT rows_baselined_at FROM helix_discovered_objects"
            " WHERE connection_id = :c AND object_name = :e"
            " ORDER BY rows_baselined_at NULLS LAST LIMIT 1"
        ),
        {"c": connection_id, "e": entity},
    ).scalar() is None

    for row in rows:
        key = row.get(key_column)
        if key is None:
            # A row with no key cannot be compared with itself later. Counted
            # rather than dropped silently — a whole entity keyed on a column
            # that is null in practice would otherwise look quiet forever.
            out["skipped"] += 1
            continue
        row_key = str(key)

        previous = scoped.session.execute(
            sqltext(
                "SELECT id, values FROM helix_row_snapshots "
                " WHERE connection_id = :c AND entity = :e AND row_key = :k"
            ),
            {"c": connection_id, "e": entity, "k": row_key},
        ).mappings().first()

        clean = {k: _norm(v) for k, v in row.items()}

        if previous is None:
            if not seeding:
                _write_delta(scoped, connection_id=connection_id,
                             lake_id=lake_id, entity=entity,
                             schema_name=schema_name, row_key=row_key,
                             op="insert", before=None, after=clean,
                             changed=sorted(clean), observed_at=now)
            _upsert_snapshot(scoped, connection_id=connection_id, entity=entity,
                             schema_name=schema_name, row_key=row_key,
                             values=clean)
            out["baseline" if seeding else "insert"] += 1
            continue

        before = dict(previous["values"] or {})
        moved = changed_between(before, clean)
        if not moved:
            out["unchanged"] += 1
            continue

        _write_delta(scoped, connection_id=connection_id, lake_id=lake_id,
                     entity=entity, schema_name=schema_name, row_key=row_key,
                     op="update", before=before, after=clean, changed=moved,
                     observed_at=now)
        _upsert_snapshot(scoped, connection_id=connection_id, entity=entity,
                         schema_name=schema_name, row_key=row_key, values=clean)
        out["update"] += 1

    # Recorded once the pass has actually written the shadow copy, so a run that
    # failed part-way does not leave the entity marked as baselined with half
    # its rows unseen — the next pass would then report the rest as insertions.
    if seeding and out["baseline"]:
        scoped.session.execute(
            sqltext(
                "UPDATE helix_discovered_objects SET rows_baselined_at = now()"
                " WHERE connection_id = :c AND object_name = :e"
                "   AND rows_baselined_at IS NULL"
            ),
            {"c": connection_id, "e": entity},
        )

    return out


def record_delete(scoped, *, connection_id: uuid.UUID,
                  lake_id: uuid.UUID | None, entity: str,
                  schema_name: str | None, row_key: str) -> bool:
    """A row that vanished. `before` from the shadow copy, and no `after`.

    Only `snapshot_diff` can produce this — a watermark poll never sees an
    absence. The snapshot row is removed with it: leaving it would make the next
    comparison believe the row is still present and report its return as an
    update that never happened.
    """
    previous = scoped.session.execute(
        sqltext(
            "SELECT values FROM helix_row_snapshots "
            " WHERE connection_id = :c AND entity = :e AND row_key = :k"
        ),
        {"c": connection_id, "e": entity, "k": row_key},
    ).mappings().first()
    if previous is None:
        # Nothing was ever captured for this key, so there is nothing to say it
        # used to be. Recording a delete with no `before` would be an assertion
        # about a row this platform never saw.
        return False

    before = dict(previous["values"] or {})
    _write_delta(scoped, connection_id=connection_id, lake_id=lake_id,
                 entity=entity, schema_name=schema_name, row_key=row_key,
                 op="delete", before=before, after=None,
                 changed=sorted(before), observed_at=datetime.now(timezone.utc))
    scoped.session.execute(
        sqltext(
            "DELETE FROM helix_row_snapshots "
            " WHERE connection_id = :c AND entity = :e AND row_key = :k"
        ),
        {"c": connection_id, "e": entity, "k": row_key},
    )
    return True


def _write_delta(scoped, *, connection_id, lake_id, entity, schema_name,
                 row_key, op, before, after, changed, observed_at) -> None:
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_row_deltas
                (org_id, connection_id, lake_id, entity, schema_name, row_key,
                 op, before, after, changed_columns, observed_at)
            VALUES (helix_current_org(), :c, :l, :e, :s, :k, :op,
                    CAST(:before AS jsonb), CAST(:after AS jsonb), :cols, :at)
            """
        ),
        {"c": connection_id, "l": lake_id, "e": entity, "s": schema_name,
         "k": row_key, "op": op,
         "before": json.dumps(before) if before is not None else None,
         "after": json.dumps(after) if after is not None else None,
         "cols": changed, "at": observed_at},
    )


def _upsert_snapshot(scoped, *, connection_id, entity, schema_name, row_key,
                     values) -> None:
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_row_snapshots
                (org_id, connection_id, entity, schema_name, row_key, values,
                 seen_at)
            VALUES (helix_current_org(), :c, :e, :s, :k, CAST(:v AS jsonb), now())
            ON CONFLICT (org_id, connection_id, entity, row_key) DO UPDATE
               SET values = EXCLUDED.values, seen_at = now(),
                   updated_at = now()
            """
        ),
        {"c": connection_id, "e": entity, "s": schema_name, "k": row_key,
         "v": json.dumps(values)},
    )


# --------------------------------------------------------------------------- #
#  Reading — where the policy applies
# --------------------------------------------------------------------------- #

def artifacts_for(scoped, *, product_id: uuid.UUID | None, entity: str,
                  schema_name: str | None = None) -> set[str]:
    """Which approved artifacts are ABOUT a change to this table.

    **The resolver decides whether a policy fires; the GRAPH decides whether a
    policy is about this table at all.** An artifact is scoped by
    `bindings.concept_id` — the concepts its sentence mentions — so "an
    Associate may not view the compensation of another employee" is bound to
    *Associate* and *compensation*, and never to `payslips`. Resolving a delta
    on `payslips.gross_amount` through subjects alone matched nothing, allowed
    everything, and looked exactly like a policy check that passed.

    Widening the subject set instead — every concept one hop out, plus every
    concept those artifacts bind to — swung it the other way: an anti-pattern
    about inferring grade from `job_title` came into scope and denied
    `gross_amount`. Denying everything is no more correct than denying nothing;
    both are answers nobody can act on.

    So scope comes from the one link that is precise AND approved: synthesis
    writes each artifact as a concept carrying `context_artifact_id`, and the
    graph records `context/policies/… -constrains-> …/tables/public--payslips`.
    That edge was proposed, reviewed and accepted by a person. Twenty artifacts
    constrain `payslips`, all of them payroll; none of them is about job titles.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            WITH tbl AS (
                SELECT id FROM helix_concepts
                 WHERE recorded_to IS NULL
                   AND product_id IS NOT DISTINCT FROM :pid
                   AND path LIKE '%/tables/%'
                   AND (path LIKE '%--' || :entity
                        OR path LIKE '%--' || :qualified)
            ),
            hop AS (
                SELECT DISTINCT CASE
                         WHEN e.from_concept_id IN (SELECT id FROM tbl)
                         THEN e.to_concept_id ELSE e.from_concept_id END AS id
                  FROM helix_edges e
                 WHERE e.recorded_to IS NULL
                   AND (e.from_concept_id IN (SELECT id FROM tbl)
                     OR e.to_concept_id IN (SELECT id FROM tbl))
            )
            SELECT DISTINCT a.id::text AS aid
              FROM helix_concepts k
              JOIN helix_context_artifacts a
                ON a.id = (k.frontmatter->>'context_artifact_id')::uuid
             WHERE k.recorded_to IS NULL
               AND k.id IN (SELECT id FROM hop)
               AND k.frontmatter->>'context_artifact_id' IS NOT NULL
               AND a.state = 'approved'
               AND a.recorded_to IS NULL
            """
        ),
        {"pid": product_id, "entity": entity,
         "qualified": f"{schema_name}--{entity}" if schema_name else entity},
    ).all()
    return {r.aid for r in rows if r.aid}


def _verdict_for(scoped, column: str, *, lake_id, product_id, actor,
                 subject_concept_ids, only_artifact_ids) -> tuple[bool, str, int, dict[str, Any] | None]:
    """May this reader see this column, and why not if not.

    Three ways a column is withheld, and only the first is obvious:

    * `deny` — a prohibition matched.
    * `allow_masked` — a rule said the value may be seen only masked. The old
      test here was `Resolution.allowed`, which is `decision != "deny"`, so a
      masked verdict passed straight through WITH THE VALUE INTACT. That is the
      failure mode this platform keeps producing: a successful-looking answer
      that quietly did the opposite of what the policy said.
    * `inconclusive` — a rule matched and the engine could not evaluate its
      condition. Unreadable is the safe direction for a value; the resolver
      surfaces these rather than guessing, and so does this.
    """
    from ..context import resolve as resolver  # noqa: PLC0415

    try:
        out = resolver.resolve(
            scoped, lake_id=lake_id, product_id=product_id, actor=actor,
            subject_concept_ids=subject_concept_ids or set(), attribute=column,
            question=f"What did {column} change from and to?",
            only_artifact_ids=only_artifact_ids,
            record=False,
        )
    except Exception:  # noqa: BLE001
        # A resolver that cannot answer must not become an open door.
        log.warning("delta redaction could not resolve %s", column, exc_info=True)
        return False, "the policy engine could not answer for this column", 0, None

    considered = len(out.considered)
    # WHICH artifact decided — as the resolver reports it, not the first entry
    # in `applied`. Those are every artifact that fired, in precedence order,
    # and the first can easily be an `inform`: the delta screen named a
    # terminology note as the reason a work_email was withheld, sending a
    # steward to fix a sentence that had nothing to do with it.
    decided = out.decided_by
    if out.decision == "deny":
        return False, out.reason or "a policy denies this column", considered, decided
    if out.decision == "allow_masked":
        return (False, out.reason or "this column may only be seen masked",
                considered, decided)
    if out.inconclusive:
        return (False,
                "a policy matched but its condition could not be evaluated",
                considered, out.inconclusive[0])
    return True, "", considered, None


def redact(scoped, deltas: list[dict[str, Any]], *, lake_id: uuid.UUID,
           product_id: uuid.UUID | None, actor: dict[str, Any],
           subject_concept_ids: set[str] | None = None) -> list[dict[str, Any]]:
    """Apply the product's OWN policies to what a reader may see.

    THE POLICY IS A CHECK ON READING, not a reason to capture less. The Context
    Layer already holds the approved rules — "an Associate may not view the
    compensation of another employee" — with conditions the resolver evaluates
    against the person asking. Running deltas through the same resolver means
    there is exactly one place those rules live.

    A column is withheld by NAME, with the reason. A reader who cannot see
    `gross_amount` is told that `gross_amount` changed and why they may not see
    the values — which is a true answer, and very different from a delta that
    appears not to have touched it.
    """
    out: list[dict[str, Any]] = []
    #: One verdict per (entity, column), not per row. The policy is about the
    #: attribute and the reader, neither of which changes down the page.
    verdicts: dict[tuple[str, str], tuple[bool, str, int]] = {}
    #: Scope is per ENTITY — a change to `payslips` is about different policy
    #: than a change to `employees`, and one set for the whole page would apply
    #: payroll policy to a directory table.
    scope: dict[str, set[str]] = {}
    considered_total = 0

    for d in deltas:
        withheld: list[dict[str, Any]] = []
        before = dict(d.get("before") or {})
        after = dict(d.get("after") or {})
        entity = str(d.get("entity") or "")

        if entity not in scope:
            scope[entity] = artifacts_for(
                scoped, product_id=product_id, entity=entity,
                schema_name=d.get("schema_name"),
            )

        for column in list(d.get("changed_columns") or []):
            key = (entity, column)
            if key not in verdicts:
                verdicts[key] = _verdict_for(
                    scoped, column, lake_id=lake_id, product_id=product_id,
                    actor=actor, subject_concept_ids=subject_concept_ids,
                    only_artifact_ids=scope[entity],
                )
            allowed, why, seen, decided = verdicts[key]
            considered_total = max(considered_total, seen)
            if not allowed:
                withheld.append({
                    "column": column, "reason": why,
                    "artifact_id": (decided or {}).get("id"),
                    "artifact_title": (decided or {}).get("title"),
                    "artifact_kind": (decided or {}).get("kind"),
                })
                before.pop(column, None)
                after.pop(column, None)

        # Columns that did not change are not part of the answer either way.
        # Returning the whole row would leak every OTHER protected column
        # through a delta about one that moved.
        moved = set(d.get("changed_columns") or [])
        out.append({
            **d,
            "before": {k: v for k, v in before.items() if k in moved} or None,
            "after": {k: v for k, v in after.items() if k in moved} or None,
            "withheld_columns": withheld,
        })
    # SAID OUT LOUD. Zero artifacts considered means no approved policy is
    # about this entity at all — which is a true and useful answer, and the
    # opposite of "the check ran and everything passed". Left unsaid, a screen
    # that promises policy-checked reading and withholds nothing is
    # indistinguishable from one whose subjects never matched.
    for row in out:
        row["policy_considered"] = considered_total
        row["policy_in_scope"] = len(scope.get(str(row.get("entity") or ""), ()))
    return out


def prune(scoped, *, now: datetime | None = None) -> int:
    """Drop deltas past their connection's retention. A shadow copy with no
    expiry is a second database nobody agreed to run."""
    return scoped.session.execute(
        sqltext(
            """
            DELETE FROM helix_row_deltas d
             USING helix_connections c
             WHERE c.id = d.connection_id
               AND d.captured_at < now()
                   - (c.delta_retention_days || ' days')::interval
            """
        )
    ).rowcount or 0

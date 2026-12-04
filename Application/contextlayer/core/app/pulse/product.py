"""Product Pulse — keeping one product true to its sources, on a schedule.

Connection-level Pulse answers "what changed in this source". This answers the
question a steward actually has: **"is my product still true, and if not, make
it true without me clicking through four screens."**

Building a Context Product by hand is four acts on three tabs — Compose →
Generate for the technical layer, Semantic Model → Build for meaning, upload and
sync for context, and an approval pass over what came out. Doing that every time
a column appears is how products stop being rebuilt at all, and a product that
stopped being rebuilt is one that answers yesterday's questions with today's
confidence.

**The plan is the whole point, and it is a cost argument.**

A full run profiles every source, re-plans, re-compiles, re-synthesises meaning
and re-embeds everything. On a real estate that is minutes of model time, and
almost all of it is redundant: a thousand rows changing in `payslips` does not
change what a payslip MEANS. So `plan()` maps what actually moved onto the
smallest set of stages that can be correct, and records what it SKIPPED and why
in the same shape it records what it will run. Both halves are reported —
without the skipped list, a run that did nothing because nothing changed is
indistinguishable from one that did nothing because it was misconfigured.

The mapping, and the reasoning behind each row:

    row-level data only     INDEX             values moved; meaning did not.
                                              Concepts are unchanged, so the
                                              only thing that can be stale is
                                              what was embedded FROM them.

    schema change           PROFILE..COMPILE  a new or retyped column is new
                            + SYNTHESIZE      structure, and structure is what
                                              the technical layer models. The
                                              meaning layer reads that layer,
                                              so it follows.

    new documents           CONTEXT           prose is read by the nine readers
                                              and nothing else; no amount of it
                                              changes a table's shape.

    nothing                 (none)            the run ends `no_changes`, having
                                              spent one query. This is the
                                              common case and it must be cheap.

**Where the human stands.** One gate, before the swap. Everything above writes
into the product — concepts are bitemporal, artifacts land `proposed` — but the
SERVED bundle is the highest `helix_okf_bundles.generation`, and nothing here
cuts a new one until somebody approves. That is what makes "Approve All" a real
decision rather than a notification: before it, the product answers exactly as
it did yesterday; after it, it answers from the refreshed model.

**No version is cut.** A version is a freeze — a promise that a consumer can
pin. A Pulse refresh is the same version with newer content underneath, which is
the whole reason it is allowed to happen unattended. Nothing in this module
writes `helix_product_versions`, and nothing that calls it may.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import text as sqltext
from ..connect.object_counts import OBJECT_COUNT_SQL

# The objects-count subquery with `c` as the helix_connections alias.
# One rule for every surface -- see app/connect/object_counts.py.
OBJ_COUNT = OBJECT_COUNT_SQL.format(conn="c")

log = logging.getLogger(__name__)

#: The three layers a product is made of, in the order a refresh must touch
#: them. Order is not cosmetic: meaning reads the technical layer, and context
#: binds to both, so refreshing context first would bind it to the model it was
#: about to replace.
LAYERS: tuple[str, ...] = ("technical", "meaning", "context")

#: Stage keys a plan may contain. These are Pulse's own vocabulary, mapped onto
#: the build's `STAGES` and the two job kinds by `refresh.py` — kept separate so
#: a rename in the build pipeline is one translation to fix, not a plan format
#: that silently stops matching.
STAGE_TECHNICAL_FULL = "technical:rebuild"
STAGE_TECHNICAL_INDEX = "technical:reindex"
STAGE_MEANING = "meaning:synthesize"
STAGE_CONTEXT = "context:resync"
STAGE_PUBLISH = "publish:recompile"

#: Change kinds that mean STRUCTURE moved. Read from `helix_change_events.kind`.
#: A schema change is the only class that can invalidate what a concept SAYS,
#: which is why it is the only one that earns a rebuild.
_STRUCTURAL = frozenset({"schema_change", "object_added", "object_removed"})

#: Change kinds that mean VALUES moved. Cheap to answer and never a rebuild.
_ROW_LEVEL = frozenset({"row_change", "rowcount", "watermark", "snapshot_diff"})


# --------------------------------------------------------------------------- #
#  Policy
# --------------------------------------------------------------------------- #

#: Release stages, least advanced first. POSITION IS THE COMPARISON — a policy
#: with `min_stage = "uat"` runs on a UAT or a Prod product and on neither of
#: the two below it.
STAGES: tuple[str, ...] = ("draft", "dev", "uat", "prod")

#: WHERE PULSE STARTS APPLYING, and it is a rule rather than a preference.
#:
#: This was a per-product control on the Pulse tab — "only refresh from", four
#: buttons — and it asked the operator to restate something the release console
#: already knows. A product is in UAT or it is in Prod; a refresh belongs to
#: whichever of those it is released in, and nobody chooses that here.
#:
#: Below it, a "refresh" is not a refresh. There is no served bundle to replace
#: on a draft, so the same work is a BUILD, and Compose is where its cost is
#: visible before it is spent.
RELEASED: str = "uat"


def stage_of(scoped, *, product_id: uuid.UUID) -> str:
    """Where this product sits on the release track.

    DERIVED, not stored, and derived the same way the release console derives
    it — `platform_routes._stage`. A fifth column recording a state implied by
    four others is a column that drifts from them, and a Pulse policy gated on a
    stage that disagrees with the console is a refresh that refuses for a reason
    the operator can see is wrong.

    The vocabulary is the console's, so `min_stage: "uat"` means what somebody
    means when they say "once it is in UAT" — a product has reached UAT once a
    candidate has been frozen for it, decided or not, and only this function
    should have to know how the versions table records that.
    """
    row = scoped.session.execute(
        sqltext(
            """
            SELECT p.current_prod_version_id, p.dev_published_at,
                   EXISTS (
                       SELECT 1 FROM helix_product_versions v
                        WHERE v.product_id = p.id
                          -- STAGE ONLY, AND APPROVAL-BLIND. Two changes met
                          -- here and each had half of it right.
                          --
                          -- 'test' is gone: 0072 narrowed the domain to
                          -- dev/uat/prod, so naming it is dead text.
                          --
                          -- But the predicate must stay `promoted_at IS NULL`,
                          -- not `approved_at IS NULL`. The docstring above is
                          -- explicit -- a product has reached UAT once a
                          -- candidate is frozen for it, DECIDED OR NOT -- and
                          -- keying on approval would exclude the ordinary case
                          -- of a version approved into UAT and not yet
                          -- promoted. That derives 'draft', and Pulse then
                          -- refuses every run with "this product is at
                          -- 'draft'" about a product the console shows in UAT:
                          -- the exact failure main-platform fixed here, coming
                          -- back by another route.
                          AND v.stage = 'uat'
                          AND v.promoted_at IS NULL
                   ) AS has_candidate
              FROM helix_context_products p
             WHERE p.id = :p
            """
        ),
        {"p": product_id},
    ).mappings().first()
    if row is None:
        return "draft"
    if row["current_prod_version_id"]:
        return "prod"
    if row["has_candidate"]:
        return "uat"
    if row["dev_published_at"]:
        return "dev"
    return "draft"


def stage_permits(*, current: str, minimum: str) -> bool:
    """Whether a product at `current` is far enough along for `minimum`.

    An unknown value on either side permits the run. Refusing on a stage this
    module has not heard of would turn a vocabulary change somewhere else into
    schedules that silently stop firing.
    """
    try:
        return STAGES.index(current) >= STAGES.index(minimum)
    except ValueError:
        return True


#: What a capture tier actually promises, in an operator's words. The product's
#: schedule cannot be fresher than the slowest source it reads, and this is the
#: sentence that says so per source rather than making somebody infer it.
TIER_PROMISE: dict[str, str] = {
    "T1": "reads the database's own log — seconds",
    "T2": "a trigger the DBA installed — seconds",
    "T3": "the source pushes on write — seconds",
    "T4": "polled for rows past a watermark — minutes to hours",
    "T5": "a fresh listing compared against the last — hours",
    "T6": "the object store notifies on write — seconds for files",
}


def sources_for(scoped, *, lake_id: uuid.UUID, product_id: uuid.UUID,
                connection_ids: list[uuid.UUID]) -> list[dict[str, Any]]:
    """Each source this product reads, and what its Pulse can actually see.

    **One schedule over several sources is a half-truth**, and this is the other
    half. A product bound to two Postgres databases, a folder and a blob
    container has FOUR capture stories: T4 watermark polling, a snapshot diff
    that cannot see a delete, and so on. The product-level "every 2 days" is a
    ceiling, not a guarantee — a T5 source that has not been listed since
    yesterday is a day stale whatever the product's schedule says.

    So the Pulse screen shows the sources, each with its own tier, its own
    capabilities as the CONNECTOR declares them, whether it has ever been
    compiled into this product, and — the part nobody thinks to ask — what it
    cannot see at all.
    """
    if not connection_ids:
        return []

    rows = scoped.session.execute(
        sqltext(
            f"""
            SELECT c.id, c.name, c.connector_kind, c.capture_tier, c.status,
                   c.capabilities,
                   -- app/connect/object_counts: a bucket is ONE row
                   -- holding its files, so count(*) reports folders.
                   {OBJ_COUNT} AS objects,
                   (SELECT count(*) FROM helix_discovered_objects o
                     WHERE o.connection_id = c.id
                       AND o.disappeared_at IS NULL
                       AND o.capture_mode IS NOT NULL
                       AND o.capture_mode <> 'none')          AS captured,
                   EXISTS (SELECT 1 FROM helix_sub_ontologies s
                            WHERE s.connection_id = c.id
                              AND s.lake_id = :lake
                              AND s.product_id IS NOT DISTINCT FROM :pid)
                                                              AS compiled,
                   (SELECT max(COALESCE(e.observed_at, e.captured_at))
                      FROM helix_change_events e
                     WHERE e.connection_id = c.id)            AS last_change
              FROM helix_connections c
             WHERE c.id = ANY(CAST(:ids AS uuid[]))
             ORDER BY c.name
            """
        ),
        {"ids": [str(i) for i in connection_ids], "lake": lake_id,
         "pid": product_id},
    ).mappings().all()

    out: list[dict[str, Any]] = []
    for r in rows:
        caps = dict(r["capabilities"] or {})
        blind: list[str] = []
        # DECLARED, NOT ASSUMED. `deletes_detectable` is the flag teams forget
        # and the one that silently corrupts a lake — a row that vanishes at the
        # source stays in the graph forever. Said out loud, per source.
        if caps.get("deletes_detectable") is False:
            blind.append("a deleted row or file stays in the model")
        if caps.get("schema_evolution") is False:
            blind.append("a changed shape is not reported as a schema change")
        if caps.get("change_feed") is False and str(r["capture_tier"]) >= "T4":
            blind.append("changes are seen when it is next looked at, not when "
                         "they happen")

        out.append({
            "connection_id": str(r["id"]),
            "name": r["name"],
            "connector_kind": r["connector_kind"],
            "status": r["status"],
            "capture_tier": r["capture_tier"],
            "tier_promise": TIER_PROMISE.get(str(r["capture_tier"] or ""), ""),
            "capabilities": caps,
            "objects": int(r["objects"] or 0),
            "objects_with_capture": int(r["captured"] or 0),
            "compiled_into_product": bool(r["compiled"]),
            "last_change_at": r["last_change"].isoformat() if r["last_change"] else None,
            "blind_to": blind,
        })
    return out


def slowest_tier(sources: list[dict[str, Any]]) -> str | None:
    """The tier that bounds the whole product. T6 is fast, T5 is the slowest.

    Returned so the screen can say "this product cannot be fresher than T5"
    beside a schedule that says two days — the two numbers mean different
    things and a reader should not have to reconcile them.
    """
    tiers = [str(s.get("capture_tier") or "") for s in sources]
    ranked = [t for t in tiers if t in TIER_PROMISE]
    if not ranked:
        return None
    # T5 (snapshot diff) is the weakest promise; T1 the strongest. Ordering by
    # the number is right for every tier except T6, which is push-based for
    # files and belongs with the fast end.
    order = {"T1": 1, "T2": 2, "T3": 3, "T6": 3, "T4": 4, "T5": 5}
    return max(ranked, key=lambda t: order.get(t, 0))


def policy_for(scoped, *, product_id: uuid.UUID) -> dict[str, Any] | None:
    """This product's standing Pulse intent, or None if never configured."""
    row = scoped.session.execute(
        sqltext(
            """
            SELECT id, lake_id, product_id, enabled, trigger_mode, interval_days,
                   cron, scopes, require_approval, min_stage, last_run_at,
                   next_run_at, created_by, created_at, updated_at
              FROM helix_pulse_policies
             WHERE product_id = :p
            """
        ),
        {"p": product_id},
    ).mappings().first()
    return dict(row) if row else None


def default_policy(lake_id: uuid.UUID, product_id: uuid.UUID) -> dict[str, Any]:
    """What a product's policy looks like before anybody sets one.

    Returned rather than written. A row created on first READ would make every
    product that was ever looked at appear configured, and the Operations list
    would fill with policies nobody chose.
    """
    return {
        "id": None, "lake_id": lake_id, "product_id": product_id,
        # ENABLED, AND THAT FIRES NOTHING ON ITS OWN. `due_policies` requires
        # `enabled` AND `trigger_mode IN ('interval','cron')` AND a non-null
        # `next_run_at`; this default is `manual` with no next run, so an
        # unconfigured product is switched on and still waits to be asked.
        # It was False, which meant the Pulse tab opened with its own control
        # off and "Refresh now" refusing — a product that had never been
        # configured looked broken rather than idle.
        "enabled": True, "trigger_mode": "manual", "interval_days": None,
        "cron": None, "scopes": {layer: True for layer in LAYERS},
        # NO GATE BY DEFAULT. A refresh re-reads sources the product is
        # already bound to and publishes under the SAME version -- it cuts
        # nothing and promotes nothing -- so a person had to approve every run
        # to confirm a decision they had already made when they connected the
        # source. Runs parked at the gate for hours and their content reached
        # no release. Still switchable per product, and still recorded either
        # way: `decided_by` stays null when the policy waives it, so the ledger
        # can tell an approval from a waiver.
        "require_approval": False, "min_stage": RELEASED,
        "last_run_at": None, "next_run_at": None,
    }


def next_run_from(policy: dict[str, Any], *, after: datetime | None = None) -> datetime | None:
    """When this policy should next fire.

    `interval` is arithmetic. `cron` is delegated to `croniter` when it is
    installed and falls back to a daily tick when it is not — a schedule that
    fires DAILY when it was asked for hourly is wrong in a way somebody notices
    and corrects; one that never fires at all is wrong in the way this whole
    module exists to prevent.
    """
    if not policy.get("enabled"):
        return None
    base = after or datetime.now(timezone.utc)
    mode = policy.get("trigger_mode")

    if mode == "interval":
        days = int(policy.get("interval_days") or 1)
        return base + timedelta(days=max(1, days))

    if mode == "cron":
        expression = str(policy.get("cron") or "").strip()
        if not expression:
            return None
        try:
            from croniter import croniter  # noqa: PLC0415

            return croniter(expression, base).get_next(datetime)
        except Exception:  # noqa: BLE001 — bad expression or no croniter
            log.warning(
                "pulse: cron %r could not be evaluated; falling back to daily",
                expression,
            )
            return base + timedelta(days=1)

    # `manual` and `api` are not scheduled. They have no next time, and giving
    # them one would make the sweep fire work nobody asked for.
    return None


def save_policy(scoped, *, lake_id: uuid.UUID, product_id: uuid.UUID,
                actor: uuid.UUID | None, **fields: Any) -> dict[str, Any]:
    """Create or update the policy, and recompute when it next fires.

    `next_run_at` is derived here rather than by the caller so it can never
    disagree with the mode that produced it — a policy switched from `interval`
    to `manual` whose old due time survived would fire once more, unattended,
    after somebody had explicitly turned scheduling off.
    """
    current = policy_for(scoped, product_id=product_id) or default_policy(
        lake_id, product_id
    )
    merged = {**current, **{k: v for k, v in fields.items() if v is not None}}
    # `enabled` and `require_approval` are booleans: False is a real value and
    # must survive the `is not None` filter above, which it does — but only if
    # the caller passed it. Explicitly re-read them so a False is never lost.
    for flag in ("enabled", "require_approval"):
        if flag in fields and fields[flag] is not None:
            merged[flag] = bool(fields[flag])

    merged["next_run_at"] = next_run_from(merged)

    row = scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_pulse_policies
                (org_id, lake_id, product_id, enabled, trigger_mode,
                 interval_days, cron, scopes, require_approval, min_stage,
                 next_run_at, created_by)
            VALUES (helix_current_org(), :lake, :p, :on, :mode, :days, :cron,
                    CAST(:scopes AS jsonb), :approve, :stage, :next, :by)
            ON CONFLICT (org_id, product_id) DO UPDATE
               SET enabled          = EXCLUDED.enabled,
                   trigger_mode     = EXCLUDED.trigger_mode,
                   interval_days    = EXCLUDED.interval_days,
                   cron             = EXCLUDED.cron,
                   scopes           = EXCLUDED.scopes,
                   require_approval = EXCLUDED.require_approval,
                   min_stage        = EXCLUDED.min_stage,
                   next_run_at      = EXCLUDED.next_run_at,
                   updated_at       = now()
            RETURNING id
            """
        ),
        {
            "lake": lake_id, "p": product_id,
            "on": bool(merged.get("enabled")),
            "mode": merged.get("trigger_mode") or "manual",
            # Cleared rather than carried. An interval left behind on a policy
            # switched to cron is a number the UI would show and nothing would
            # honour.
            "days": merged.get("interval_days") if merged.get("trigger_mode") == "interval" else None,
            "cron": merged.get("cron") if merged.get("trigger_mode") == "cron" else None,
            "scopes": _json(merged.get("scopes") or {layer: True for layer in LAYERS}),
            "approve": bool(merged.get("require_approval", False)),
            "stage": merged.get("min_stage") or "dev",
            "next": merged.get("next_run_at"),
            "by": actor,
        },
    ).first()
    log.info("pulse: policy saved for product %s (%s)", product_id, merged.get("trigger_mode"))
    return {**merged, "id": row.id if row else None}


# --------------------------------------------------------------------------- #
#  Detection
# --------------------------------------------------------------------------- #

def watermark_for(scoped, *, product_id: uuid.UUID) -> datetime | None:
    """The instant the last run looked at. Changes before it are already answered.

    Taken from the last run that REACHED a terminal state, not the last run of
    any kind. A run that failed halfway has not answered the changes it saw, and
    moving the watermark past them would lose them permanently — the failure
    would be silent and the product would be quietly stale.
    """
    return scoped.session.execute(
        sqltext(
            """
            SELECT max(watermark) FROM helix_pulse_runs
             WHERE product_id = :p
               AND state IN ('complete', 'no_changes')
            """
        ),
        {"p": product_id},
    ).scalar()


def detect(scoped, *, lake_id: uuid.UUID, product_id: uuid.UUID,
           connection_ids: list[uuid.UUID], since: datetime | None) -> dict[str, Any]:
    """What has moved under this product since `since`.

    Scoped to the product's OWN sources. A lake carries connections several
    products read, and refreshing product A because product B's source moved is
    how a schedule turns into a stampede.
    """
    now = datetime.now(timezone.utc)
    out: dict[str, Any] = {
        "since": since.isoformat() if since else None,
        "watermark": now.isoformat(),
        "structural": [], "row_level": [], "documents": [],
        "counts": {"structural": 0, "row_level": 0, "documents": 0},
    }
    if not connection_ids:
        out["note"] = "This product has no sources bound."
        return out

    # COALESCE, and it is not a nicety.
    #
    # `observed_at` is when the change happened AT THE SOURCE, and a schema diff
    # has no such moment — re-discovery compares two catalogues and can only say
    # when it looked. Every one of the 78 `schema_change` rows in this estate
    # carries a NULL `observed_at` and a real `captured_at`.
    #
    # Filtering and ordering on `observed_at` alone therefore made this query
    # blind to EVERY structural change — the one class that earns a rebuild —
    # and the run reported "nothing has moved" with total confidence over an
    # `object_added` event sitting in the table.
    #
    # `captured_at` is also the right fallback rather than merely an available
    # one: the watermark asks "what have I already answered", which is a
    # question about when this platform SAW a change, not about when a database
    # somewhere decided to have it.
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT e.kind, e.entity, e.op, e.connection_id,
                   COALESCE(e.observed_at, e.captured_at) AS seen_at,
                   c.name AS connection
              FROM helix_change_events e
              JOIN helix_connections c ON c.id = e.connection_id
             WHERE e.connection_id = ANY(CAST(:ids AS uuid[]))
               AND (CAST(:since AS timestamptz) IS NULL
                    OR COALESCE(e.observed_at, e.captured_at)
                       > CAST(:since AS timestamptz))
               AND e.dead_lettered_at IS NULL
             ORDER BY COALESCE(e.observed_at, e.captured_at) DESC
             LIMIT 500
            """
        ),
        {"ids": [str(c) for c in connection_ids], "since": since},
    ).mappings().all()

    for row in rows:
        kind = str(row["kind"] or "")
        item = {
            "kind": kind, "entity": row["entity"], "op": row["op"],
            "connection": row["connection"],
            "connection_id": str(row["connection_id"]),
            "seen_at": row["seen_at"].isoformat() if row["seen_at"] else None,
        }
        if kind in _STRUCTURAL:
            out["structural"].append(item)
        elif kind in _ROW_LEVEL:
            out["row_level"].append(item)
        else:
            # UNRECOGNISED IS STRUCTURAL, not ignored. A connector that starts
            # emitting a kind this module has not heard of is more likely to
            # have found new structure than new rows, and treating the unknown
            # as cheap is how a real change gets answered with a re-embed.
            item["unrecognised"] = True
            out["structural"].append(item)

    # Documents are the context layer's input and do not pass through change
    # capture — they arrive by upload. A Document concept written since the
    # watermark is a document this product has not read into its context yet.
    out["documents"] = [
        {"title": r["title"], "path": r["path"],
         "recorded_from": r["recorded_from"].isoformat() if r["recorded_from"] else None}
        for r in scoped.session.execute(
            sqltext(
                """
                SELECT title, path::text AS path, recorded_from
                  FROM helix_concepts
                 WHERE product_id = :p
                   AND recorded_to IS NULL
                   AND path LIKE 'context/documents/%'
                   AND (CAST(:since AS timestamptz) IS NULL
                        OR recorded_from > CAST(:since AS timestamptz))
                 ORDER BY recorded_from DESC
                 LIMIT 100
                """
            ),
            {"p": product_id, "since": since},
        ).mappings().all()
    ]

    # SOURCES BOUND BUT NEVER COMPILED.
    #
    # Adding a source to a product is the largest structural change there is,
    # and it raised nothing. Change events only exist for a source something has
    # already compiled — `discover` skips emitting where no sub-ontology reads
    # it, correctly, because there is nothing downstream to re-derive yet. So a
    # newly bound source sat in the product, invisible to every refresh, until
    # somebody happened to press Generate by hand.
    #
    # That is the exact case a steward hits: connect a blob container, bind it,
    # wait for the schedule, and watch nothing happen forever.
    #
    # `helix_sub_ontologies` is the record of "this source has been compiled
    # into this product", so its ABSENCE is the signal.
    out["new_sources"] = [
        {"connection": r["name"], "connector_kind": r["connector_kind"],
         "connection_id": str(r["id"])}
        for r in scoped.session.execute(
            sqltext(
                """
                SELECT c.id, c.name, c.connector_kind
                  FROM helix_connections c
                 WHERE c.id = ANY(CAST(:ids AS uuid[]))
                   AND NOT EXISTS (
                         SELECT 1 FROM helix_sub_ontologies s
                          WHERE s.connection_id = c.id
                            AND s.lake_id = :lake
                            AND s.product_id IS NOT DISTINCT FROM :pid)
                 ORDER BY c.name
                """
            ),
            {"ids": [str(c) for c in connection_ids], "lake": lake_id,
             "pid": product_id},
        ).mappings().all()
    ]
    for item in out["new_sources"]:
        # Reported as structural because that is what it is — a whole source's
        # shape arriving at once — and because the planner already knows what to
        # do with structure.
        out["structural"].append({
            "kind": "source_added",
            "entity": item["connection"],
            "op": "source_added",
            "connection": item["connection"],
            "connection_id": item["connection_id"],
            "seen_at": now.isoformat(),
        })

    # Context artifacts approved since the watermark but never published. These
    # are a change too — somebody approved a policy and the model has not been
    # told. Without this, approving in the registry and waiting for Pulse would
    # wait forever, because no SOURCE moved.
    out["unpublished_context"] = scoped.session.execute(
        sqltext(
            """
            SELECT count(*) FROM helix_context_artifacts a
             WHERE a.product_id = :p
               AND a.state = 'approved'
               AND a.recorded_to IS NULL
               AND NOT EXISTS (
                     SELECT 1 FROM helix_concepts c
                      WHERE c.product_id = a.product_id
                        AND c.recorded_to IS NULL
                        AND c.frontmatter->>'context_artifact_id' = a.id::text)
            """
        ),
        {"p": product_id},
    ).scalar() or 0

    out["counts"] = {
        "structural": len(out["structural"]),
        "row_level": len(out["row_level"]),
        "documents": len(out["documents"]),
        "unpublished_context": int(out["unpublished_context"]),
        "new_sources": len(out["new_sources"]),
    }
    return out


# --------------------------------------------------------------------------- #
#  The plan — and the cost argument
# --------------------------------------------------------------------------- #

#: Stage keys for a product whose meaning lives in a GRAPH rather than in a
#: bundle of concept files. Separate vocabulary from the OKF stages above,
#: deliberately: they are not cheaper variants of the same work, they run
#: different code against a different store, and naming them alike would make
#: `_ORDER` and the narration lie about what happened.
STAGE_GRAPH_SCHEMA = "graph:remerge"
STAGE_GRAPH_RECORDS = "graph:records"
STAGE_GRAPH_PRUNE = "graph:prune"

#: Methods whose product is a graph, and therefore plan graph stages.
#:
#: A SET rather than a `!= okf_files` test. `pg_edges` and `fuseki_rdf` are also
#: not OKF and neither is driven by this pipeline; treating "not the one I know"
#: as "the other one I know" is how a third method silently gets a fourth
#: method's plan.
GRAPH_METHODS = frozenset({"neo4j_graphrag"})


def method_for(scoped, *, product_id: uuid.UUID) -> str:
    """The compilation method this product actually compiles with.

    Resolved through the registry rather than read raw, because the column is
    NULLABLE and NULL means *"has not chosen, take the platform default"* — a
    product that never opened the picker must still be planned correctly, and
    reading the raw value would plan it as though it had no method at all.
    """
    from ..compile.registry import resolve_method  # noqa: PLC0415

    stored = scoped.session.execute(
        sqltext("SELECT compilation_method FROM helix_context_products "
                " WHERE org_id = helix_current_org() AND id = :p"),
        {"p": product_id},
    ).scalar()
    return resolve_method(stored).key


def plans_a_graph(method: str | None) -> bool:
    """Whether `method` gets the graph stage vocabulary."""
    return (method or "") in GRAPH_METHODS


def _plan_graph(
    detected: dict[str, Any], scopes: dict[str, Any]
) -> tuple[list[dict], list[dict]]:
    """The same cost argument as `plan()`, against a graph instead of a bundle.

    The shape of the reasoning is deliberately identical, because the economics
    are: answer what moved with the smallest correct amount of work, and record
    what was NOT done and why, so a run that finished in nine seconds can be
    told apart from one that was misconfigured.

    Where it differs is what each change class costs:

      · Structure moved  -> re-project the ontology over the live graph. Every
                            write underneath is a MERGE, so this converges
                            without a window in which the graph is empty. No
                            model calls at all.
      · A document moved -> retract and re-read that document. The only stage
                            here that spends model time.
      · Something went   -> delete it, and only on explicit evidence.
      · Rows moved       -> NOTHING, and this is the important one. The graph
                            holds what the estate MEANS and where its data
                            lives, never the data itself; a billion-row table
                            is one node. Row movement is the most common change
                            class in any estate and it cannot make this graph
                            wrong, so it must cost nothing.
    """
    counts = detected.get("counts") or {}
    structural = int(counts.get("structural") or 0)
    row_level = int(counts.get("row_level") or 0)
    documents = int(counts.get("documents") or 0)

    # Removals are filed under `structural` by `detect()`, so the two are
    # separated here rather than counted apart — the delta module owns that
    # reading and is the one place it should live.
    from ..graph import graph_delta  # noqa: PLC0415

    removals = graph_delta.removed_objects(detected)
    reshaped = graph_delta.structural_moved(detected)

    chosen: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    def allowed(layer: str) -> bool:
        return bool((scopes or {}).get(layer, True))

    # ---- schema ------------------------------------------------------------
    if not allowed("technical"):
        skipped.append({
            "stage": STAGE_GRAPH_SCHEMA, "layer": "technical",
            "why": "this policy does not refresh the technical layer",
        })
    elif reshaped:
        first = next(
            (s for s in (detected.get("structural") or [])
             if str(s.get("kind")) not in graph_delta.REMOVAL_KINDS),
            {},
        )
        chosen.append({
            "stage": STAGE_GRAPH_SCHEMA, "layer": "technical",
            "why": (
                f"{structural} structural change(s), including "
                f"{first.get('entity') or 'an object'} on "
                f"{first.get('connection') or 'a source'} — the ontology is "
                f"re-projected over the live graph"
            ),
            "evidence": (detected.get("structural") or [])[:5],
        })
    elif row_level:
        skipped.append({
            "stage": STAGE_GRAPH_SCHEMA, "layer": "technical",
            "why": (
                f"{row_level} row-level change(s) and no structural change — "
                f"this graph holds schema and meaning, never row values, so "
                f"nothing in it can have gone stale"
            ),
        })
    else:
        skipped.append({
            "stage": STAGE_GRAPH_SCHEMA, "layer": "technical",
            "why": "no source change since the last run",
        })

    # ---- records from documents --------------------------------------------
    #
    # Under `meaning`, not `context`. What a document contributes to this graph
    # is extracted records — the instance layer — and that is the layer a policy
    # turning off "meaning" is asking not to pay a model for.
    if not allowed("meaning"):
        skipped.append({
            "stage": STAGE_GRAPH_RECORDS, "layer": "meaning",
            "why": "this policy does not refresh the meaning layer",
        })
    elif documents:
        chosen.append({
            "stage": STAGE_GRAPH_RECORDS, "layer": "meaning",
            "why": (
                f"{documents} document(s) written since the last run — each is "
                f"retracted and re-read, so a second reading does not "
                f"double-count what it already stated"
            ),
            "evidence": (detected.get("documents") or [])[:5],
        })
    else:
        skipped.append({
            "stage": STAGE_GRAPH_RECORDS, "layer": "meaning",
            "why": "no document has been written since the last run",
        })

    # ---- removals ------------------------------------------------------------
    if not allowed("technical"):
        skipped.append({
            "stage": STAGE_GRAPH_PRUNE, "layer": "technical",
            "why": "this policy does not refresh the technical layer",
        })
    elif removals:
        chosen.append({
            "stage": STAGE_GRAPH_PRUNE, "layer": "technical",
            "why": (
                f"{len(removals)} object(s) reported removed — "
                f"{', '.join(removals[:3])}"
            ),
            "evidence": removals[:5],
        })
    else:
        skipped.append({
            "stage": STAGE_GRAPH_PRUNE, "layer": "technical",
            "why": "nothing was reported as removed",
        })

    # NO PUBLISH STAGE, and this is a real difference rather than an omission.
    #
    # An OKF refresh ends by recompiling a bundle and swapping it in. A graph
    # product has nothing to swap: dev writes into the live graph, and UAT and
    # prod read a version-scoped COPY that `snapshot_graph` made at freeze time.
    # So the delta reaches exactly what dev reads and nothing that a released
    # consumer reads, and a publish stage here would either do nothing or
    # silently move a released version.
    return chosen, skipped

def plan(
    detected: dict[str, Any], scopes: dict[str, Any], *, method: str | None = None,
) -> tuple[list[dict], list[dict]]:
    """Map what moved onto the smallest set of stages that can be correct.

    `method` is the product's compilation method. A graph product plans graph
    stages; everything else plans the OKF stages below. It defaults to None --
    meaning OKF -- so a caller that predates the graph path is unchanged, which
    is what keeps this a branch rather than a migration.

    Returns `(plan, skipped)`. Both are lists of `{stage, layer, why}`, and the
    second is not decoration: it is the answer to "why did my two-day refresh
    take nine seconds", and its absence is what makes a misconfigured policy
    look exactly like a quiet estate.

    A stage appears in `skipped` for one of two reasons and says which: nothing
    changed that would justify it, or the policy does not allow that layer.
    """
    if plans_a_graph(method):
        return _plan_graph(detected, scopes)

    counts = detected.get("counts") or {}
    structural = int(counts.get("structural") or 0)
    row_level = int(counts.get("row_level") or 0)
    documents = int(counts.get("documents") or 0)
    unpublished = int(counts.get("unpublished_context") or 0)

    chosen: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    def allowed(layer: str) -> bool:
        return bool((scopes or {}).get(layer, True))

    # ---- technical ---------------------------------------------------------
    if not allowed("technical"):
        skipped.append({
            "stage": STAGE_TECHNICAL_FULL, "layer": "technical",
            "why": "this policy does not refresh the technical layer",
        })
    elif structural:
        new_sources = int(counts.get("new_sources") or 0)
        if new_sources:
            names = ", ".join(
                s["connection"] for s in (detected.get("new_sources") or [])[:3]
            )
            why = (
                f"{new_sources} source(s) bound to this product have never been "
                f"compiled into it — {names}"
            )
        else:
            first = (detected.get("structural") or [{}])[0]
            why = (
                f"{structural} structural change(s), including "
                f"{first.get('entity') or 'an object'} on "
                f"{first.get('connection') or 'a source'}"
            )
        chosen.append({
            "stage": STAGE_TECHNICAL_FULL, "layer": "technical", "why": why,
            "evidence": (detected.get("structural") or [])[:5],
        })
    elif row_level:
        chosen.append({
            "stage": STAGE_TECHNICAL_INDEX, "layer": "technical",
            "why": (
                f"{row_level} row-level change(s) and no structural change — "
                f"values moved, so what was embedded from them is stale, but "
                f"nothing a concept SAYS is"
            ),
            "evidence": (detected.get("row_level") or [])[:5],
        })
        skipped.append({
            "stage": STAGE_TECHNICAL_FULL, "layer": "technical",
            "why": "no structural change; re-profiling would re-derive the "
                   "same shape at full cost",
        })
    else:
        skipped.append({
            "stage": STAGE_TECHNICAL_FULL, "layer": "technical",
            "why": "no source change since the last run",
        })

    # ---- meaning -----------------------------------------------------------
    #
    # Follows STRUCTURE only. The semantic model reads the technical layer, so a
    # rebuild of that layer can change what it should say — but a thousand rows
    # moving cannot, and re-synthesising over them is the single most expensive
    # thing this pipeline can do for no result.
    if not allowed("meaning"):
        skipped.append({
            "stage": STAGE_MEANING, "layer": "meaning",
            "why": "this policy does not refresh the meaning layer",
        })
    elif structural:
        chosen.append({
            "stage": STAGE_MEANING, "layer": "meaning",
            "why": f"the technical layer is being rebuilt from {structural} "
                   f"structural change(s), and meaning reads it",
        })
    else:
        skipped.append({
            "stage": STAGE_MEANING, "layer": "meaning",
            "why": "no structural change — row movement cannot alter what an "
                   "entity means",
        })

    # ---- context -----------------------------------------------------------
    if not allowed("context"):
        skipped.append({
            "stage": STAGE_CONTEXT, "layer": "context",
            "why": "this policy does not refresh the context layer",
        })
    elif documents or unpublished or structural:
        reasons = []
        if documents:
            reasons.append(f"{documents} new document(s)")
        if unpublished:
            reasons.append(f"{unpublished} approved artifact(s) not yet published")
        if structural and not documents and not unpublished:
            reasons.append("the model it binds to is being rebuilt")
        chosen.append({
            "stage": STAGE_CONTEXT, "layer": "context",
            "why": ", ".join(reasons),
            "evidence": (detected.get("documents") or [])[:5],
        })
    else:
        skipped.append({
            "stage": STAGE_CONTEXT, "layer": "context",
            "why": "no new documents and nothing approved awaiting publication",
        })

    # ---- the swap ----------------------------------------------------------
    #
    # Only if something upstream ran. A recompile over an unchanged model
    # produces an identical bundle at a new generation number, which is a
    # version history that grows while nothing happens.
    if chosen:
        chosen.append({
            "stage": STAGE_PUBLISH, "layer": "publish",
            "why": "replace the served bundle with the refreshed one",
        })

    return chosen, skipped


def _json(value: Any) -> str:
    import json
    return json.dumps(value, default=str)

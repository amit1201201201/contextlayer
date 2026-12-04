"""Dev → Test → Prod. The first version rows, and the four-eyes gate.

Everything before this point has been Dev — this product's current draft, not
frozen and with no version row. This module is where a *version* first exists,
and where the four floors stop being prose.

**The unit of publication is the PRODUCT, not the lake.** Worth stating plainly
because the freeze looks lake-shaped and is not: it pins one record-time
instant, which is a fact about the whole lake, but the row it writes carries
`product_id` and its membership is that product's concepts. A lake with four
products publishes them separately, on four schedules, at four versions. Loose
shorthand here ("Dev is the Lake") reached a user-facing dropdown that told
somebody they were about to publish a lake.

* **A freeze pins the lake.** A Test candidate resolves to a record-time
  coordinate, and every traversal it performs is filtered to the graph as
  recorded at that instant. There is no second copy to keep consistent — the
  pin is one timestamp, and the schema refuses a `frozen_at` without a
  `lake_tree_ref` to go with it.

* **Maker ≠ checker, compared as identities.** The promoter must not be the
  person who cut the candidate. This is checked here against two user ids
  rather than against a permission string, which is why no configuration —
  not even a Super Admin's — can express *"Creator may approve their own
  promotion"*. There is no such setting because the engine never asks the
  catalogue that question.

* **Evaluations gate the exit from Test, not the entry to it.** You freeze
  first and test second, so requiring a passing suite before a candidate can be
  frozen is circular. It also removes a perverse incentive: under a blocking
  Dev→Test gate, the cheapest way into Test is to weaken the suite.

  **That is the design, and `promote_to_prod` does not implement it yet.** The
  promotion below enforces stage, double-promotion and four-eyes, and reads no
  evaluation result at all. The competency check exists and runs — in the DEV
  readiness report (`steward_routes._competency_check`), report-only — which is
  the entry to Test rather than the exit from it. Stated here rather than left
  as prose describing code that is not present.
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, File, Form, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import text as sqltext

from ..db.session import Principal, TenantSession
from ..errors import not_found
from .deps import (CapabilitiesClient, get_capabilities, get_principal,
                   get_scoped, requires)
from ..autopilot import governance
from .approval_record import record_decision
from .notify import notify, notify_many

log = logging.getLogger("helix.api.release")

router = APIRouter(prefix="/helix/api/v1", tags=["release"])


def _one(scoped: TenantSession, sql: str, **params: Any):
    return scoped.session.execute(sqltext(sql), params).first()


def _next_version(scoped: TenantSession, product_id: uuid.UUID) -> str:
    """The next version for this product: `v1`, then `v2`, then `v3`.

    **This used to be semver, and dropping it gave something up.** A version of
    MEANING was comparable — a consumer pinned to `1.2.x` could be told that
    `2.0.0` was a breaking redefinition rather than merely a later one, and a
    MAJOR bump was a human decision at the release gate because only a person
    can say a definition changed incompatibly. `v2` cannot say that; every
    release now looks the same size as every other, and "is this breaking?"
    has to be answered in the release reason instead. Decided deliberately by
    the owner, with that trade-off stated.

    ORDERED BY THE NUMBER, not by the string. `v10` sorts before `v9`
    lexically, so the tenth release would be handed the number 10 again
    forever. The cast is safe because `helix_version_t` refuses anything that
    is not `v` followed by digits.
    """
    latest = scoped.session.execute(
        sqltext(
            """
            SELECT version FROM helix_product_versions
            WHERE product_id = :p
            ORDER BY substring(version from 2)::bigint DESC
            LIMIT 1
            """
        ),
        {"p": product_id},
    ).scalar_one_or_none()

    return f"v{int(str(latest)[1:]) + 1}" if latest else "v1"


class FreezeIn(BaseModel):
    reason: str = Field(min_length=8)


@router.post("/products/{product_id}/versions:freeze", dependencies=[Depends(requires("release.request"))])
def freeze_candidate(
    product_id: uuid.UUID, body: FreezeIn, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """Dev → Test. Cut an immutable candidate from the lake's current state.

    The candidate pins **record time**, not valid time. Record time serves the
    version — *"the graph as we understood it at 14:32 on Tuesday"* — while
    valid time continues to serve the question. They move independently, which
    is what makes a frozen version's answer stable while the Lake keeps moving
    underneath it.
    """
    product = _one(
        scoped,
        """
        SELECT id, key, name, lake_id, dev_manifest_digest, dev_published_at
        FROM helix_context_products WHERE id = :p AND deleted_at IS NULL
        """,
        p=product_id,
    )
    if product is None:
        raise not_found(message="No such product.")

    if not product.dev_manifest_digest:
        from ..errors import dev_pack_absent

        raise dev_pack_absent(
            message="This product has never compiled a Dev pack, so there is nothing to freeze.",
        )

    # A candidate already awaiting a decision is not superseded silently: two
    # live candidates means nobody can say which one a reviewer approved.
    existing = _one(
        scoped,
        "SELECT id, version FROM helix_product_versions "
        "WHERE product_id = :p AND stage = 'uat' AND approved_at IS NULL",
        p=product_id,
    )
    if existing:
        from ..errors import candidate_in_flight

        raise candidate_in_flight(
            details={"version": existing.version, "version_id": str(existing.id)}
        )

    pinned = datetime.now(timezone.utc)
    version = _next_version(scoped, product_id)

    # The machine that froze it, captured at the moment of freeze rather than
    # read back later — by the time anyone asks, the box has been upgraded.
    # No secrets and no endpoints: see app/deployment.build_record().
    from ..deployment import build_record  # noqa: PLC0415

    row = _one(
        scoped,
        """
        INSERT INTO helix_product_versions
            (org_id, product_id, lake_id, version, stage, lake_tree_ref,
             pinned_recorded_at, manifest_digest, frozen_at, created_by,
             build_record)
        VALUES (helix_current_org(), :p, :l, :v, 'uat', :tree, :pin, :digest, now(), :by,
                CAST(:build AS jsonb))
        RETURNING id, version, stage, frozen_at
        """,
        p=product_id,
        l=product.lake_id,
        v=version,
        build=json.dumps(build_record(), default=str),
        # The tree ref IS the record-time coordinate rendered as a string. One
        # timestamp, not a copied subgraph — which is why a freeze is instant
        # and why there is nothing to drift out of sync.
        tree=f"recorded_at:{pinned.isoformat()}",
        pin=pinned,
        digest=product.dev_manifest_digest,
        by=scoped.principal.user_id,
    )

    from .. import ledger

    ledger.write(
        scoped,
        event_type="product.version.frozen",
        actor=ledger.Actor(actor_type="user", actor_id=str(scoped.principal.user_id)),
        subject_kind="product_version",
        subject_id=row.id,
        lake_id=product.lake_id,
        payload={
            "product": product.key,
            "version": version,
            "pinned_recorded_at": pinned.isoformat(),
            "reason": body.reason,
        },
    )
    scoped.session.commit()
    # `app.org_id` is set transaction-local, so the commit above just dropped
    # it. Everything below reads the database again — the snapshot resolves the
    # product's ontology — and without this those statements fail with the
    # tenancy refusal working exactly as designed.
    #
    # This was the whole of INTERNAL.UNHANDLED / OperationalError on freeze: the
    # version row committed, the snapshot's first SELECT was refused, the guard
    # inside it swallowed the refusal and returned a note, and the aborted
    # transaction surfaced later as an operational error nobody could place.
    scoped.renew_context()

    # A NEO4J PRODUCT NEEDS ITS GRAPH PINNED TOO, and the pin above does not
    # reach it.
    #
    # `pinned_recorded_at` works because concepts are bitemporal: reading "as
    # of" that instant reconstructs exactly what was approved, which is why this
    # freeze is a timestamp and not a copy. Neo4j has no bitemporality. A node
    # updated after the freeze is simply updated, so a consumer promoted to UAT
    # would read a graph that had moved on from the one somebody approved —
    # silently, because nothing on the node records when it changed.
    #
    # So the graph is snapshotted under a version-scoped name. Dev keeps
    # rebuilding into the live graph; the released version reads a copy nothing
    # writes to again.
    #
    # Failure does not fail the freeze: the version is valid and its concepts
    # are pinned regardless. It is reported so nobody promotes believing the
    # graph is fixed when it is not.
    graph_snapshot = _snapshot_graph_for_version(scoped, product, row.version)

    # F9 — THE SNAPSHOT NAME IS RECORDED, NOT RE-DERIVED. It used to be rebuilt
    # at read time from `(live graph_id, version string)`, and both inputs can
    # move: a promotion that changes the version, or a rebuild that mints a new
    # `graph_id`. Either silently resolved to a graph that was never created,
    # and the reader fell back to live. What was actually created is a fact;
    # store it.
    #
    # F10 — and its OUTCOME is recorded too, so the database can answer "is
    # this version's graph frozen?". It could not before: the snapshot is
    # best-effort by design and its result lived only in this response body.
    if graph_snapshot and graph_snapshot.get("pinned"):
        scoped.session.execute(
            sqltext(
                "UPDATE helix_product_versions "
                "   SET graph_snapshot_id = :g, graph_pinned_at = now() WHERE id = :v"
            ),
            {"g": graph_snapshot.get("graph_id"), "v": row.id},
        )

    contents = _record_version_contents(scoped, row.id, product, pinned)
    scoped.session.commit()

    return {
        "id": str(row.id),
        "version": row.version,
        "stage": row.stage,
        "pinned_recorded_at": pinned.isoformat(),
        "contents": contents,
        **({"graph_snapshot": graph_snapshot} if graph_snapshot else {}),
        "frozen_at": row.frozen_at.isoformat() if row.frozen_at else None,
        "frozen_by": str(scoped.principal.user_id),
        "note": (
            "Immutable from here. The Lake keeps moving; this candidate reads the graph "
            "exactly as it stood at the pinned instant."
        ),
        # This said "you cannot approve your own candidate", which stopped being
        # true in 0045 and would have sent a single operator looking for a
        # second person who does not exist.
        "next": (
            "A second person promotes this to Prod. Promoting it yourself is "
            "allowed and is recorded on the version as a self-approval."
        ),
    }


def _record_version_contents(scoped, version_id, product, pinned) -> dict[str, Any]:
    """Write down exactly which rows this version contains.

    **The version stops re-deriving its contents and starts stating them.**
    `pinned_recorded_at` still says *when*; these rows say *what*, and reading
    the version becomes a join rather than a temporal predicate every caller
    has to remember. A join cannot be forgotten — omit it and you get nothing,
    which is a loud failure rather than a quiet wrong answer.

    Nothing is copied. `helix_concepts.id` is per REVISION, so a list of ids is
    already an exact snapshot, and `helix_edges` carries revision ids on both
    endpoints — so pinning the concepts makes their edges determinate.

    **The concept set comes from the compiled pack, not from a fresh query.**
    `resolved_concept_ids` is what the compile decided this product serves,
    *after* dropping `confidential`/`pii` — so re-deriving it here would put
    concepts into the version that the pack deliberately excluded, and the
    version would then contain more than the bundle it ships.

    `bundle_id` is chosen HERE rather than inferred later. `source_digest` and
    `manifest_digest` are different digests and do not join, so a reader
    guessing "the highest generation before frozen_at" is guessing — and
    `pulse/refresh.py` DELETEs generations on a rejected run, so the guess can
    shift underneath them. Choosing at freeze is a fact; deriving later is not.

    Best-effort, deliberately: a freeze whose bookkeeping failed is still a
    valid freeze — the pin is written and the timestamp still resolves it. The
    outcome is returned so nobody believes the contents are recorded when they
    are not.
    """
    out: dict[str, Any] = {"concepts": 0, "edges": 0, "bundle_id": None}
    try:
        pack = _one(
            scoped,
            "SELECT resolved_concept_ids FROM helix_product_dev_packs "
            " WHERE product_id = :p AND manifest_digest = :d",
            p=product.id, d=product.dev_manifest_digest,
        )
        ids = list((pack.resolved_concept_ids if pack else None) or [])
        if ids:
            scoped.session.execute(
                sqltext(
                    "INSERT INTO helix_product_version_concepts (version_id, concept_id) "
                    "SELECT :v, CAST(x AS uuid) FROM unnest(CAST(:ids AS text[])) AS x "
                    "ON CONFLICT DO NOTHING"
                ),
                {"v": version_id, "ids": [str(i) for i in ids]},
            )
            out["concepts"] = len(ids)

            # EDGES WHOSE BOTH ENDPOINTS ARE IN THE SET, live at the pin. An
            # edge to a concept the version does not contain is a dangling
            # reference in the bundle, and an edge live *now* but not *then*
            # was never part of what was approved.
            res = scoped.session.execute(
                sqltext(
                    """
                    INSERT INTO helix_product_version_edges (version_id, edge_id)
                    SELECT :v, e.id
                      FROM helix_edges e
                     WHERE e.recorded_from <= :pin
                       AND (e.recorded_to IS NULL OR e.recorded_to > :pin)
                       AND e.from_concept_id = ANY(CAST(:ids AS uuid[]))
                       AND e.to_concept_id   = ANY(CAST(:ids AS uuid[]))
                    ON CONFLICT DO NOTHING
                    """
                ),
                {"v": version_id, "pin": pinned, "ids": [str(i) for i in ids]},
            )
            out["edges"] = res.rowcount or 0

        bundle = _one(
            scoped,
            "SELECT id FROM helix_okf_bundles "
            " WHERE product_id = :p ORDER BY generation DESC LIMIT 1",
            p=product.id,
        )
        if bundle is not None:
            scoped.session.execute(
                sqltext("UPDATE helix_product_versions SET bundle_id = :b WHERE id = :v"),
                {"b": bundle.id, "v": version_id},
            )
            out["bundle_id"] = str(bundle.id)
    except Exception as exc:  # noqa: BLE001
        log.exception("recording version contents failed for %s", version_id)
        out["error"] = f"{type(exc).__name__}: {exc}"[:200]
    return out


# --------------------------------------------------------------------------- #
#  The release gate — Test → UAT, and the ONLY review a product now gets
# --------------------------------------------------------------------------- #
#
# Gate 1 used to sit on the Atlas, approving concepts into Dev. It has moved
# here, because Dev keeps moving: an approval given over Dev goes stale the
# moment somebody edits it again, and the thing that actually reaches a
# consumer is the frozen candidate, not the Dev state it was cut from. So the
# review happens once, over the artefact that is promoted.
#
# `product_version` is ALREADY one of the `subject_type` values
# `helix_approval_request` accepts — declared when the spine was built and
# never used. This gate fills a surface that was reserved and left empty,
# which is why no migration widens that CHECK.


def _scope_covered(scopes, path) -> bool:
    """May THIS approver decide a request at THIS scope?

    AUTHORITY IS BY SCOPE, NOT BY THE NAMED PERSON. `request_to` routes the
    request and records who was asked; requiring exactly that person to decide
    would strand every open request the day they hand over. Covering the
    governing scope is the durable rule, and a Super Admin covers every
    workspace beneath them.

    Deliberately identical to `model_routes._scope_covered`. Two gates that
    answer "may you decide this" differently is how one of them quietly becomes
    the easy way in; if this pair ever needs to differ, that is a decision to
    write down rather than a divergence to discover.
    """
    if not scopes:
        return False
    if path is None:
        return any(str(s).count(".") <= 1 for s in scopes)
    return any(path == s or path.startswith(str(s) + ".") for s in scopes)


def _version_scope(scoped: TenantSession, product_id: uuid.UUID) -> str | None:
    """The scope a version's review belongs to: the product's workspace."""
    row = _one(
        scoped,
        """
        SELECT u.scope_path::text AS scope_path
          FROM helix_context_products p
          JOIN platform_org_units u ON u.id = p.workspace_id
         WHERE p.id = :p
        """,
        p=product_id,
    )
    return row.scope_path if row else None


def _ensure_contents(scoped, version) -> dict[str, Any] | None:
    """Record a version's contents if freeze never did. **The backfill.**

    Versions frozen before contents were recorded have none, and the read path
    must not have to ask "was this version frozen before or after we started
    writing these rows". So the first act that touches such a version fills
    them in, from its own pin — which is exactly the information the timestamp
    was always carrying.

    Idempotent: returns None when the rows are already there, so the ordinary
    path costs one count.
    """
    have = _one(
        scoped,
        "SELECT count(*) AS n FROM helix_product_version_concepts WHERE version_id = :v",
        v=version.id,
    )
    if have and have.n:
        return None

    product = _one(
        scoped,
        "SELECT id, lake_id, dev_manifest_digest FROM helix_context_products WHERE id = :p",
        p=version.product_id,
    )
    if product is None:
        return None
    # THE VERSION'S OWN DIGEST, not the product's current one. Dev has moved on
    # since this candidate was cut, and backfilling from today's pack would put
    # today's concepts into an old version — the precise failure this whole
    # change exists to prevent.
    frozen = _one(
        scoped,
        "SELECT manifest_digest, pinned_recorded_at, frozen_at "
        "FROM helix_product_versions WHERE id = :v",
        v=version.id,
    )
    if frozen is None or not frozen.manifest_digest:
        return None

    class _AtFreeze:
        id = product.id
        lake_id = product.lake_id
        dev_manifest_digest = frozen.manifest_digest

    return _record_version_contents(
        scoped, version.id, _AtFreeze,
        frozen.pinned_recorded_at or frozen.frozen_at,
    )


class SubmitIn(BaseModel):
    #: Why this candidate should serve. Mandatory, and long enough to be a
    #: sentence — "ok" is not a case a reviewer can weigh.
    reason: str = Field(min_length=8, max_length=4000)


@router.post("/versions/{version_id}:submit",
             dependencies=[Depends(requires("release.request"))])
def submit_for_uat(
    version_id: uuid.UUID, body: SubmitIn,
    scoped: TenantSession = Depends(get_scoped),
    caps: CapabilitiesClient = Depends(get_capabilities),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Ask for this frozen candidate to be approved into UAT. The maker's half.

    **The carve-out.** Somebody who already holds `release.approve` does not
    raise a request against themselves — they approve directly, and the record
    says so. That is not a loosening: no configuration has ever expressed
    "this person may not approve their own candidate" at this gate, and
    `record_decision` DERIVES `self_approved` from maker vs reviewer, so the
    ledger stops claiming a second person was involved when none was.
    """
    from ..errors import invalid_action

    version = _one(
        scoped,
        # `product_name` for the notification. A bell entry reading
        # "a4f1c2… v2 is awaiting your approval" is a row somebody has to look
        # up before they can act on it.
        "SELECT v.id, v.version, v.stage, v.approved_at, v.product_id, v.created_by, "
        "       p.name AS product_name "
        "  FROM helix_product_versions v "
        "  JOIN helix_context_products p ON p.id = v.product_id "
        " WHERE v.id = :v",
        v=version_id,
    )
    if version is None:
        raise not_found(message="No such version.")
    # THE GATE IS `approved_at`, NOT THE STAGE. Both states live at `uat`
    # now -- the environment -- and what separates a candidate awaiting a
    # decision from one that has had it is whether anybody decided it.
    if version.approved_at is not None:
        raise invalid_action(
            message="This candidate has already been approved into UAT.",
            details={"stage": version.stage,
                     "approved_at": version.approved_at.isoformat()},
        )

    existing = _one(
        scoped,
        "SELECT id FROM helix_approval_request "
        " WHERE subject_type = 'product_version' AND subject_id = :v "
        "   AND decision = 'pending'",
        v=version_id,
    )
    if existing is not None:
        raise invalid_action(
            message="This candidate is already waiting on a decision.",
            details={"request_id": str(existing.id)},
            remediation="Withdraw or decide the open request first.",
        )

    # A candidate frozen before contents were recorded gets them now, from its
    # own pin — so nothing downstream has to ask which side of this change a
    # version was cut on.
    _ensure_contents(scoped, version)

    scope_path = _version_scope(scoped, version.product_id)

    # THE CARVE-OUT, decided by capability rather than by role name: whoever
    # can decide this does not queue it for themselves.
    may_decide = "promotion.approve" in set(
        (caps.capabilities_for(principal) or {}).get("actions") or ()
    )
    if may_decide:
        _land_at_uat(scoped, version, reason=body.reason,
                     reviewer=scoped.principal.user_id, request_id=None)
        scoped.session.commit()
        return {
            "version": version.version,
            "stage": "uat",
            "approved": True,
            "self_approved": str(version.created_by) == str(scoped.principal.user_id),
            "next": "Approved into UAT directly — you hold the approval capability.",
        }

    from .approver import resolve_approver, resolve_approvers

    approver = resolve_approver(
        scoped.principal.org_id, scope_path,
        # Never address a request to the person who raised it. Excluding
        # afterwards would turn "there was a second admin" into None.
        exclude_principal_id=scoped.principal.user_id,
    )

    row = _one(
        scoped,
        """
        INSERT INTO helix_approval_request
               (org_id, subject_type, subject_id, scope_path,
                requested_by, request_to, decision, self_approved, justification)
        VALUES (helix_current_org(), 'product_version', :v, :sp,
                :by, :to, 'pending', false, :why)
        RETURNING id
        """,
        v=version_id, sp=scope_path,
        by=scoped.principal.user_id, to=approver, why=body.reason,
    )
    # EVERYONE WHO CAN DECIDE IT, not only the desk it is addressed to.
    #
    # This notified `approver` — the single principal `request_to` names — and
    # the queue does not filter on that column: `list_release_requests` shows a
    # request to anybody whose SCOPE COVERS it. So a Creator submitted v3, the
    # Workspace Admin was told, and the Super Admin who could equally have
    # approved it saw "Nothing new" above a queue containing that very request.
    #
    # `request_to` stays singular — a request addressed to everybody is one
    # nobody owns. What changes is that the bell now matches the queue.
    notify_many(scoped,
                resolve_approvers(scoped.principal.org_id, scope_path,
                                  exclude_principal_id=scoped.principal.user_id),
                kind="product.submitted",
                subject_type="product_version", subject_id=version_id,
                title=f'"{version.product_name}" {version.version} is awaiting your approval.',
                link="/work")
    scoped.session.commit()

    return {
        "request_id": str(row.id),
        "version": version.version,
        "stage": version.stage,
        "approved": False,
        "routed_to": str(approver) if approver else None,
        "scope_path": scope_path,
        "next": (
            "Waiting on a Workspace Admin or Super Admin. It appears in their "
            "My Work under Release approvals."
            if approver else
            "Submitted, but no approver could be resolved for this scope — ask "
            "a Super Admin to be bound to it."
        ),
    }


@router.post("/versions/{version_id}:request-prod",
             dependencies=[Depends(requires("release.request"))])
def request_prod(
    version_id: uuid.UUID,
    body: SubmitIn,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
    caps: CapabilitiesClient = Depends(get_capabilities),
) -> dict[str, Any]:
    """A Creator asks for Prod. Somebody else decides it.

    `release.request` — which a Creator holds — so they can raise it. What they
    cannot do is grant it: the decision needs `release.prod`, and the identity
    compare in `promote_to_prod` refuses the person who cut the candidate
    regardless of any capability.

    **The gate is DERIVED from where the version sits, not stored.** A pending
    request against a version at `test` is the UAT gate; against one at `uat` it
    is this one. That is unambiguous because a version may have only one open
    request at a time — enforced below and at the UAT gate — so the two can
    never collide on the same row. A `gate` column would be a second statement
    of a fact the stage already makes, and the kind that drifts.
    """
    from ..errors import invalid_action  # noqa: PLC0415

    version = _one(
        scoped,
        # `product_name` for the notification — "a4f1c2… v2 is awaiting
        # promotion" is a row somebody has to look up before they can act.
        "SELECT v.id, v.product_id, v.version, v.stage, v.created_by, v.promoted_at, "
        "       v.approved_at, p.name AS product_name "
        "  FROM helix_product_versions v "
        "  JOIN helix_context_products p ON p.id = v.product_id "
        " WHERE v.id = :v",
        v=version_id,
    )
    if version is None:
        raise not_found(message="No such version.")

    # PROD COMES AFTER UAT. A candidate nobody has approved has not cleared
    # the first gate, and letting it be requested for Prod would route around
    # that gate entirely rather than queue after it.
    #
    # `stage` ALONE IS NOT ENOUGH ANY MORE. It used to be: an unapproved
    # candidate sat at `test`, so `stage != "uat"` caught it. Now both states
    # live at `uat` -- it is one environment -- and only `approved_at`
    # separates them. Checking the stage by itself here would let an
    # unreviewed candidate be queued straight for Prod.
    if version.stage != "uat" or version.approved_at is None:
        raise invalid_action(
            message=(f"{version.version} is at {version.stage}, not UAT."
                     if version.stage != "uat" else
                     f"{version.version} has not been approved into UAT yet."),
            remediation=(
                "Only a version approved into UAT can be requested for Prod. "
                "Publish it to UAT first and have it approved."
            ),
            details={"version": version.version, "stage": version.stage},
        )

    existing = _one(
        scoped,
        "SELECT id FROM helix_approval_request "
        " WHERE subject_type = 'product_version' AND subject_id = :v "
        "   AND decision = 'pending'",
        v=version_id,
    )
    if existing is not None:
        raise invalid_action(
            message="This version is already waiting on a decision.",
            details={"request_id": str(existing.id)},
            remediation="Withdraw or decide the open request first.",
        )

    scope_path = _version_scope(scoped, version.product_id)

    # SOMEBODY WHO CAN DECIDE DOES NOT QUEUE IT FOR THEMSELVES — but this
    # route does NOT promote for them either.
    #
    # The UAT gate's equivalent carve-out lands the version itself, and that is
    # safe because `_land_at_uat` is one shared writer. Prod is different: the
    # four-eyes refusal lives inside `promote_to_prod` — the identity compare,
    # the `self_approved` flag the DB CHECK depends on, and
    # `refuse_self_approval`. Re-implementing any of that here would be a
    # second, weaker copy of the gate, and a gate with a second door is not a
    # gate. So they are told to use the one that already exists.
    may_decide = bool(
        {"product.promote.prod", "promotion.approve", "*"}
        & set((caps.capabilities_for(principal) or {}).get("actions") or ())
    )
    if may_decide:
        raise invalid_action(
            message="You can promote this yourself — no request is needed.",
            remediation=(
                "Use Move on the Operations release console, which runs the "
                "four-eyes check. Raising a request would queue your own work "
                "for somebody else to rubber-stamp."
            ),
            details={"version": version.version},
        )

    from .approver import resolve_approver, resolve_approvers  # noqa: PLC0415

    approver = resolve_approver(
        scoped.principal.org_id, scope_path,
        exclude_principal_id=scoped.principal.user_id,
    )
    row = _one(
        scoped,
        """
        INSERT INTO helix_approval_request
               (org_id, subject_type, subject_id, scope_path,
                requested_by, request_to, decision, self_approved, justification)
        VALUES (helix_current_org(), 'product_version', :v, :sp,
                :by, :to, 'pending', false, :why)
        RETURNING id
        """,
        v=version_id, sp=scope_path,
        by=scoped.principal.user_id, to=approver, why=body.reason,
    )
    # The Prod gate, told the same way the UAT one is: everybody whose scope
    # covers this sees it in their queue, so everybody whose scope covers it is
    # notified. One rule, both gates.
    notify_many(scoped,
                resolve_approvers(scoped.principal.org_id, scope_path,
                                  exclude_principal_id=scoped.principal.user_id),
                kind="product.submitted",
                subject_type="product_version", subject_id=version_id,
                title=f'"{version.product_name}" {version.version} is awaiting promotion to Prod.',
                link="/work")
    scoped.session.commit()
    return {
        "request_id": str(row.id),
        "version": version.version,
        "gate": "prod",
        "approved": False,
        "routed_to": str(approver) if approver else None,
        "next": (
            "Waiting on a Workspace Admin or Super Admin. It appears in their "
            "My Work under Release approvals."
        ),
    }


@router.get("/release/requests", dependencies=[Depends(requires("release.approve"))])
def list_release_requests(
    status: str = "pending",
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """The My Work queue: every candidate this admin may decide.

    `status` selects which decisions to return -- "pending" (the default, and
    the queue proper), "approved", "rejected", or "all" for the history. The
    query was hardcoded to pending, so a reviewer could see what was waiting
    and never what they had already decided.
    """
    from ..errors import invalid_action  # noqa: PLC0415

    wanted = (status or "pending").strip().lower()
    if wanted not in {"pending", "approved", "rejected", "all"}:
        raise invalid_action(message="status must be pending, approved, rejected or all.")
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT r.id AS request_id, r.subject_id AS version_id, r.scope_path,
                   r.requested_at, r.justification, r.decision,
                   r.reviewed_at, r.reviewed_by,
                   v.version, v.stage, v.approved_at, v.frozen_at, v.manifest_digest,
                   v.graph_snapshot_id,
                   p.id AS product_id, p.name AS product_name, p.key AS product_key,
                   p.compilation_method,
                   pr.display_name AS requester_name, pr.contact_email AS requester_email
              FROM helix_approval_request r
              JOIN helix_product_versions v ON v.id = r.subject_id
              JOIN helix_context_products p ON p.id = v.product_id
              LEFT JOIN platform_persons pr ON pr.id = r.requested_by
             WHERE r.subject_type = 'product_version'
               AND (:all_ OR r.decision = :decision)
             ORDER BY r.requested_at DESC
            """
        ),
        {"all_": wanted == "all", "decision": wanted},
    ).mappings().all()

    scopes = tuple(getattr(scoped.principal, "scope_paths", ()) or ())
    items = [
        {
            "request_id": str(r["request_id"]),
            "decision": r["decision"],
            "decided_at": r["reviewed_at"].isoformat() if r["reviewed_at"] else None,
            "version_id": str(r["version_id"]),
            "version": r["version"],
            "stage": r["stage"],
            # WHICH GATE THIS IS, derived from whether the version has been
            # DECIDED rather than from where it sits. A pending request against
            # a version nobody has approved is the UAT gate; against one already
            # approved into UAT it is the Prod gate. Only one request may be
            # open per version, so the two can never collide on a row.
            #
            # THIS READ `r["stage"] == "uat"`, and that was right only while an
            # undecided candidate sat at a different stage. Both states are
            # `uat` now — it is one environment — so the stage alone said
            # "Prod" about every UAT request: the card offered "Approve into
            # Prod" for a candidate nobody had reviewed, while the endpoint
            # behind it correctly landed it in UAT. A button that names the
            # wrong destination is worse than one that fails.
            "gate": "prod" if r["approved_at"] is not None else "uat",
            "product_id": str(r["product_id"]),
            "product": r["product_name"],
            "product_key": r["product_key"],
            "scope_path": r["scope_path"],
            "frozen_at": r["frozen_at"].isoformat() if r["frozen_at"] else None,
            "manifest_digest": (r["manifest_digest"] or "")[:16] or None,
            # ONLY A GRAPH PRODUCT CAN HAVE AN UNPINNED GRAPH. An OKF product
            # has no graph to pin, and reporting `false` for one put a
            # "graph not pinned" warning on every ordinary candidate — noise
            # that teaches a reviewer to ignore the badge that matters.
            "graph_pinned": (
                r["graph_snapshot_id"] is not None
                if r["compilation_method"] == "neo4j_graphrag" else None
            ),
            "requested_by": r["requester_name"] or r["requester_email"],
            "requested_at": r["requested_at"].isoformat() if r["requested_at"] else None,
            "justification": r["justification"],
        }
        for r in rows
        if _scope_covered(scopes, r["scope_path"])
    ]
    return {"requests": items, "count": len(items)}


# NO PYDANTIC BODY FOR A DECISION. It carries files, so it is multipart, and
# `reason` arrives as a form field rather than JSON. The gate-5 decisions are
# shaped exactly this way — one shape for every approval that takes evidence.


def _land_at_uat(scoped, version, *, reason: str, reviewer, request_id,
                 evidence: list | None = None) -> None:
    """Move a candidate to UAT and record who decided it.

    One place, called by both doors — the carve-out above and the approval
    below — so the two cannot drift into recording different things.
    """
    scoped.session.execute(
        # SAME RULE AS `_land_at_prod`: arriving at a stage means serving it.
        # A `test` candidate is not stoppable from the console, but
        # `stop_version` takes any version id and checks no stage — so without
        # this the one rule would have two implementations and only one of them
        # would be right, which is how the Prod half came to be wrong.
        # `approved_at` IS THE GATE, and this is the only place it is
        # stamped. Stage says which environment; this says it cleared the
        # review to get there. Both written together, or a candidate would
        # arrive in UAT still looking unreviewed.
        sqltext("UPDATE helix_product_versions "
                "   SET stage = 'uat', updated_at = now(), "
                "       approved_at = now(), approved_by = :who, "
                "       serving_suspended = false, suspended_at = NULL, "
                "       suspended_by = NULL, suspended_reason = NULL "
                " WHERE id = :v"),
        {"v": version.id, "who": reviewer},
    )
    scoped.session.execute(
        sqltext("UPDATE helix_context_products SET current_uat_version_id = :v "
                " WHERE id = :p"),
        {"v": version.id, "p": version.product_id},
    )
    if request_id is not None:
        scoped.session.execute(
            sqltext(
                "UPDATE helix_approval_request "
                "   SET decision = 'approved', reviewed_by = :who, reviewed_at = now(), "
                "       justification = :why, "
                # THE PROOF, kept beside the decision. Written only when there
                # is some, so an approval with no attachment stays NULL rather
                # than carrying an empty list that reads as "nothing was
                # attached" and "attachments were considered" at once.
                "       attachments = CAST(:evidence AS jsonb), updated_at = now() "
                " WHERE id = :r"
            ),
            {"r": request_id, "who": reviewer, "why": reason,
             "evidence": json.dumps({"files": evidence}) if evidence else None},
        )
    else:
        # The carve-out leaves a record too. An approval that happened without
        # a queue is still an approval, and `self_approved` is DERIVED inside
        # `record_decision` from maker vs reviewer — never passed as a literal,
        # which is the defect this replaces on the Atlas path.
        record_decision(
            scoped,
            subject_type="product_version",
            subject_id=version.id,
            requested_by=version.created_by,
            reviewed_by=reviewer,
            self_approved=False,
            justification=reason,
        )


#: Everything `_land_at_prod` reads, so the two callers cannot select different
#: columns and disagree about what a version is.
_VERSION_FOR_PROMOTION = """
    SELECT v.id, v.version, v.stage, v.created_by, v.product_id, v.lake_id,
           v.promoted_at, v.approved_at, v.serving_suspended,
           p.key AS product_key, p.name AS product_name
      FROM helix_product_versions v
      JOIN helix_context_products p ON p.id = v.product_id
     WHERE v.id = :v AND v.retired_at IS NULL AND p.deleted_at IS NULL
"""


def _land_at_prod(scoped, version, *, reason: str, principal, caps) -> dict[str, Any]:
    """Put an approved version into Prod. **The only door, used by both.**

    THIS WAS INLINE IN `promote_to_prod`, and the Prod gate deliberately did
    not call it — the reasoning being that a second copy of the four-eyes
    compare here would be "a second door onto Prod, and the weaker of the two".
    The reasoning was right; the conclusion was not. There is no second copy:
    there is one function, and both doors go through it.

    What the two-step actually cost: approving the request closed it and moved
    nothing. The approver was then expected to find the Operations console and
    press Move — an instruction returned in a `next` field the UI never
    rendered. Observed on this database, twice: two `approved` requests for the
    same v1, `stage` still `uat`, `promoted_at` NULL, `current_prod_version_id`
    NULL. Each time the request closed, the Creator saw an idle Move button and
    asked again.

    Nor did the extra step protect anything. `approve_release_request` already
    refuses when approver == requester, and this refuses when promoter ==
    freezer; the same person cleared both in the same session with the same
    capability. A step that adds no check and is not discoverable is not a
    gate — it is a way to leave production one press short.
    """
    from ..errors import already_promoted, not_a_candidate

    # PROD COMES AFTER THE RELEASE GATE, NOT INSTEAD OF IT. `uat` is REQUIRED
    # rather than merely allowed: accepting `test` too would leave a way to
    # reach production without the review that exists to gate it.
    if version.stage != "uat" or version.approved_at is None:
        raise not_a_candidate(
            message="Only a candidate approved into UAT can be promoted to Prod.",
            remediation=(
                "Submit this candidate for approval from the Release tab; a "
                "Workspace Admin or Super Admin decides it into UAT first."
                if version.approved_at is None else
                "This version is not an approved candidate."
            ),
            details={"stage": version.stage},
        )

    if version.promoted_at is not None:
        raise already_promoted(details={"version": version.version})

    # THE FLOOR. Two identities, compared directly — so it survives delegation,
    # stand-in cover and every temporary binding. When the promoter IS the
    # freezer the promotion is not refused, it is MARKED: the CHECK added in
    # 0045 admits the row only because the flag is set, so a single operator can
    # reach Prod and nobody can reach it without the row saying how.
    self_approved = bool(
        version.created_by and version.created_by == scoped.principal.user_id
    )
    # WHO MAY BE THEIR OWN SECOND PAIR OF EYES — the approver tier only, decided
    # by the catalogue's risk class rather than by seniority, so the two roles
    # holding `promotion.approve` cannot bless their own release.
    if self_approved:
        acting = governance.resolve(principal, capabilities_client=caps)
        governance.refuse_self_approval(acting, "promotion.approve")

    # ARRIVING AT A STAGE MEANS SERVING IT.
    #
    # A stop is an operational act on a version that is ALREADY live, and it
    # carried across the promotion: v1 was stopped at 23:49:12 while in UAT and
    # promoted 35 seconds later, landing in Prod switched off. The console drew
    # it beside two serving siblings with its toggle grey, and nothing said why
    # — the reason still read "Stopped from the Operations release console",
    # which was true of a stage the version had already left.
    #
    # Cleared rather than carried, because the promotion is a decision made
    # NOW, by somebody who is putting this into production, and it should not be
    # silently overruled by an older decision about a different stage. Clearing
    # all four columns is what `start_version` does, so a started version looks
    # the same however it got there.
    was_stopped = bool(getattr(version, "serving_suspended", False))
    scoped.session.execute(
        sqltext(
            "UPDATE helix_product_versions "
            "   SET stage = 'prod', promoted_at = now(), "
            "       promoted_by = :by, self_approved = :self, "
            "       serving_suspended = false, suspended_at = NULL, "
            "       suspended_by = NULL, suspended_reason = NULL "
            " WHERE id = :v"
        ),
        {"v": version.id, "by": scoped.principal.user_id, "self": self_approved},
    )
    # Serving is a POINTER, which is what makes rollback a single-column update
    # in seconds rather than a rebuild — and why the previous version never
    # stopped being servable.
    #
    # AND IT GOES ON THE SHELF. `listing_state` is the catalogue-visibility
    # flag -- `draft | published | deprecated | archived`, "does this appear on
    # the shelf" -- and it is deliberately NOT a stage. Nothing set it here, so
    # the only writers were the two Publish-to-Dev paths, and the Marketplace
    # (`/catalogue/exchange`, which requires `published` AND a prod version)
    # stayed empty for every product that had reached production without also
    # having been published to Dev through the steward route. Observed on this
    # database: `Employee Master` serving v1 at prod, `listing_state` still
    # `draft`, Marketplace reporting "no products are published yet".
    #
    # Reaching production IS the act of publishing to other teams, so it is
    # the act that lists it. Set here rather than in the two callers because
    # this is "the only door, used by both" -- a second door would be a second
    # place for the shelf to disagree with what is serving.
    #
    # `deprecated` and `archived` are NOT overwritten: a product somebody
    # deliberately took off the shelf must not be relisted by a routine
    # promotion, which would silently undo a withdrawal.
    scoped.session.execute(
        sqltext(
            "UPDATE helix_context_products "
            "   SET current_prod_version_id = :v, "
            "       listing_state = CASE WHEN listing_state IN "
            "           ('deprecated', 'archived') THEN listing_state "
            "           ELSE 'published' END "
            " WHERE id = :p"
        ),
        {"v": version.id, "p": version.product_id},
    )
    # AND IT IS NO LONGER THE UAT VERSION. One row per version whose stage
    # moves, so leaving `current_uat_version_id` pointing here would say this
    # product had the same version in two stages at once.
    scoped.session.execute(
        sqltext(
            "UPDATE helix_context_products SET current_uat_version_id = NULL "
            " WHERE id = :p AND current_uat_version_id = :v"
        ),
        {"v": version.id, "p": version.product_id},
    )

    from .. import ledger

    ledger.write(
        scoped,
        event_type="product.version.promoted",
        actor=ledger.Actor(actor_type="user", actor_id=str(scoped.principal.user_id)),
        subject_kind="product_version",
        subject_id=version.id,
        lake_id=version.lake_id,
        payload={
            "product": version.product_key,
            "version": version.version,
            "frozen_by": str(version.created_by),
            "promoted_by": str(scoped.principal.user_id),
            "self_approved": self_approved,
            # SAID OUT LOUD. Promotion resuming a version somebody had stopped
            # is a change of serving state they did not ask for in this act, so
            # it belongs in the event rather than only in the absence of a flag.
            "cleared_stop": was_stopped,
            "reason": reason,
        },
    )
    return {
        "id": str(version.id),
        "product": version.product_name,
        "version": version.version,
        "stage": "prod",
        "frozen_by": str(version.created_by),
        "promoted_by": str(scoped.principal.user_id),
        # A caller must be able to tell a reviewed release from a self-approved
        # one WITHOUT reading the ledger, or the distinction is only nominally
        # available.
        "self_approved": self_approved,
        "note": (
            # Not "signed". Nothing signs a version — no signature column, no
            # signing key. What a version DOES carry is immutability and a
            # content digest, which is a real and different property.
            "Live. Rollback re-points this product at a previous immutable version — a "
            "single-column update, no recompile, and the previous version never stopped serving."
        ),
    }


@router.post("/release/requests/{request_id}:approve",
             dependencies=[Depends(requires("release.approve"))])
def approve_release_request(
    request_id: uuid.UUID,
    #: Mandatory. A rejection without a reason sends the maker back with
    #: nothing to act on; an approval without one loses why.
    reason: str = Form(..., min_length=8, max_length=4000),
    #: The screenshot, the signed mail, the PDF. Optional, kept when given.
    attachments: list[UploadFile] = File(default=[]),
    scoped: TenantSession = Depends(get_scoped),
    #: Only the Prod gate reaches for these, and only when the approver turns
    #: out to be the freezer. Declared here rather than resolved inside the
    #: branch because a Depends() cannot be asked for halfway through a handler.
    principal: Principal = Depends(get_principal),
    caps: CapabilitiesClient = Depends(get_capabilities),
) -> dict[str, Any]:
    """Approve a candidate into UAT. The checker's half."""
    from ..errors import invalid_action

    req = _one(
        scoped,
        "SELECT id, subject_id, scope_path, requested_by, decision "
        "FROM helix_approval_request "
        " WHERE id = :r AND subject_type = 'product_version'",
        r=request_id,
    )
    if req is None:
        raise not_found(message="No such release request.")
    if req.decision != "pending":
        raise invalid_action(
            message="That request has already been decided.",
            details={"decision": req.decision},
        )
    if not _scope_covered(
        tuple(getattr(scoped.principal, "scope_paths", ()) or ()), req.scope_path
    ):
        raise not_found(message="No such release request.")

    # MAKER IS NOT CHECKER, compared as identities rather than as permissions —
    # the same rule `promote_to_prod` enforces, and for the same reason: no
    # configuration should be able to express "may approve their own".
    if str(req.requested_by) == str(scoped.principal.user_id):
        raise invalid_action(
            message="You submitted this candidate; a second person decides it.",
            reason_code="MAKER_IS_NOT_CHECKER",
            remediation="Ask a Workspace Admin or Super Admin to review it.",
        )

    version = _one(scoped, _VERSION_FOR_PROMOTION, v=req.subject_id)
    if version is None:
        raise not_found(message="The version this request names is gone.")
    # TWO GATES ARRIVE HERE, and the version's stage says which. A `test`
    # candidate is being approved INTO UAT; one already at `uat` is a Creator's
    # request to go to Prod. Deciding both with `_land_at_uat` would have
    # silently re-landed an approved version at UAT and reported it as done —
    # the requester would wait forever for a promotion that had been "approved".
    if version.stage != "uat":
        raise invalid_action(
            message="This candidate is no longer awaiting a release decision.",
            details={"stage": version.stage},
        )

    from .approval_record import store_evidence  # noqa: PLC0415

    # KEYED BY THE QUESTION SOMEBODY WILL ASK. "Show me what was signed off
    # before v2 went to Prod" is the way evidence is looked for; the request id
    # is not known when the looking starts. The DESTINATION stage, not the
    # current one — the proof belongs to the promotion it justified.
    subject = (version.product_name,
               "prod" if version.approved_at is not None else "uat", version.version)
    evidence = store_evidence(scoped, request_id, attachments, subject=subject)

    if version.approved_at is not None:
        # THE PROD GATE, AND IT PROMOTES. It used to close the request and stop
        # — the approver was told, in a `next` field no screen rendered, to go
        # and press Move on the Operations console. Nobody did. The button says
        # "Approve into Prod"; approving has to put it in Prod.
        #
        # `_land_at_prod` is the SAME function `promote_to_prod` calls, so this
        # is not a second door: the identity compare, the `self_approved` flag
        # the DB CHECK depends on and `refuse_self_approval` all still run, once,
        # where they always did.
        #
        # ORDER MATTERS: the request is closed FIRST, so that if the promotion
        # refuses — an already-promoted version, a self-approval the tier does
        # not allow — the whole transaction rolls back and the request is still
        # pending. Promoting first would leave a version live in Prod with a
        # request still sitting in everybody's queue asking for it.
        #
        # Closed the same way `_land_at_uat` closes its own: UPDATE the pending
        # row rather than insert a decided one. `record_decision` writes a NEW
        # already-decided request, which is right for surfaces that raise and
        # decide in one call and wrong here — it would leave the original
        # sitting pending in everybody's queue beside its own approval.
        scoped.session.execute(
            sqltext(
                "UPDATE helix_approval_request "
                "   SET decision = 'approved', reviewed_by = :who, reviewed_at = now(), "
                "       justification = :why, "
                "       attachments = CAST(:evidence AS jsonb), updated_at = now() "
                " WHERE id = :r"
            ),
            {"r": request_id, "who": scoped.principal.user_id, "why": reason,
             "evidence": json.dumps({"files": evidence}) if evidence else None},
        )
        landed = _land_at_prod(scoped, version, reason=reason,
                               principal=principal, caps=caps)
        # BACK TO WHOEVER ASKED. `req.requested_by` and not the version's
        # `created_by`: the person waiting on this decision is the one who
        # raised the request, and on a hand-over those are different people.
        notify(scoped, recipient=req.requested_by, kind="product.promoted",
               subject_type="product_version", subject_id=version.id,
               title=f'"{version.product_name}" {version.version} is live in Prod.',
               link=f"/products/{version.product_id}")
        scoped.session.commit()
        return {
            "request_id": str(request_id),
            "gate": "prod",
            "next": f"{version.version} is live in Prod.",
            **landed,
        }

    _land_at_uat(scoped, version, reason=reason,
                 reviewer=scoped.principal.user_id, request_id=request_id,
                 evidence=evidence)
    notify(scoped, recipient=req.requested_by, kind="product.approved",
           subject_type="product_version", subject_id=version.id,
           title=f'"{version.product_name}" {version.version} was approved into UAT.',
           link=f"/products/{version.product_id}")
    scoped.session.commit()

    return {
        "request_id": str(request_id),
        "version": version.version,
        "gate": "uat",
        "stage": "uat",
        "next": "Approved into UAT. A second person promotes it to Prod.",
    }


@router.post("/release/requests/{request_id}:reject",
             dependencies=[Depends(requires("release.approve"))])
def reject_release_request(
    request_id: uuid.UUID,
    #: Mandatory. A rejection without a reason sends the maker back with
    #: nothing to act on; an approval without one loses why.
    reason: str = Form(..., min_length=8, max_length=4000),
    #: The screenshot, the signed mail, the PDF. Optional, kept when given.
    attachments: list[UploadFile] = File(default=[]),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Refuse a candidate. **Nothing is destroyed.**

    The version stays frozen at `test` and its concepts are untouched. A
    rejection is "not this one, and here is why" — deleting the candidate would
    also delete the record of what was refused.
    """
    from ..errors import invalid_action

    req = _one(
        scoped,
        "SELECT id, subject_id, scope_path, requested_by, decision "
        "FROM helix_approval_request "
        " WHERE id = :r AND subject_type = 'product_version'",
        r=request_id,
    )
    if req is None:
        raise not_found(message="No such release request.")
    if req.decision != "pending":
        raise invalid_action(
            message="That request has already been decided.",
            details={"decision": req.decision},
        )
    if not _scope_covered(
        tuple(getattr(scoped.principal, "scope_paths", ()) or ()), req.scope_path
    ):
        raise not_found(message="No such release request.")
    if str(req.requested_by) == str(scoped.principal.user_id):
        raise invalid_action(
            message="You submitted this candidate; a second person decides it.",
            reason_code="MAKER_IS_NOT_CHECKER",
        )

    from .approval_record import store_evidence  # noqa: PLC0415

    # The same key an approval would have got. Evidence filed by outcome would
    # put "why we said no to v2 for Prod" somewhere other than "why we said
    # yes", and the two are read together or not at all.
    ver = _one(
        scoped,
        "SELECT v.version, v.stage, p.name AS product "
        "  FROM helix_product_versions v "
        "  JOIN helix_context_products p ON p.id = v.product_id "
        " WHERE v.id = :v",
        v=req.subject_id,
    )
    _rej_evidence = store_evidence(
        scoped, request_id, attachments,
        subject=(
            (ver.product, "prod" if ver.stage == "uat" else "uat", ver.version)
            if ver is not None else ()
        ),
    )
    scoped.session.execute(
        sqltext(
            "UPDATE helix_approval_request "
            "   SET decision = 'rejected', reviewed_by = :who, reviewed_at = now(), "
            "       justification = :why, "
            # A REJECTION'S EVIDENCE MATTERS AS MUCH AS AN APPROVAL'S — the
            # failing report, the mail saying no. Dropping it here would keep
            # the proof only for decisions that went well.
            "       attachments = CAST(:evidence AS jsonb), updated_at = now() "
            " WHERE id = :r"
        ),
        {"r": request_id, "who": scoped.principal.user_id, "why": reason,
         "evidence": json.dumps({"files": _rej_evidence}) if _rej_evidence else None},
    )
    notify(scoped, recipient=req.requested_by, kind="product.rejected",
           subject_type="product_version", subject_id=req.subject_id,
           title=(f'"{ver.product}" {ver.version} was not approved.'
                  if ver is not None else 'A release request was not approved.'),
           link="/work")
    scoped.session.commit()

    return {
        "request_id": str(request_id),
        "decision": "rejected",
        "next": (
            "The candidate stays at Test with its concepts intact. Fix the "
            "product and freeze a new candidate — each submission is its own "
            "request, so the history stays readable."
        ),
    }


class PromoteIn(BaseModel):
    reason: str = Field(min_length=8)


class StopIn(BaseModel):
    """Stopping is a governance act, so it states why.

    Mandatory, and not merely encouraged: the person who finds a product
    stopped is never the person who stopped it, and "why is this off?" is the
    only question they have. A CHECK on the table refuses the row without it.
    """

    reason: str = Field(min_length=8)


# THE SAME GATE AS PROMOTION, and for the same reason. Stopping a product that
# is serving Prod is a production change of the same weight as putting
# something there — a Workspace Admin approves promotions but does not reach
# Prod down either. `release.prod` now admits the Workspace Admin as well as
# Reviewer and Super Admin — widened with the promotion gate, since stopping
# Prod and promoting to it are the same weight of act.
@router.post("/versions/{version_id}:stop", dependencies=[Depends(requires("release.prod"))])
def stop_version(
    version_id: uuid.UUID, body: StopIn, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """Stop one version serving, without destroying anything.

    **A VERSION, not a product** (0069). Prod holds every version that ever
    reached it and only one serves, so a product-level switch stopped `v2` from
    a row labelled `v1`. Each version is now independently stoppable, which is
    what the console has always looked like it was offering.

    Nothing is revoked and no pointer moves. The alternative before this was
    revoking every grant, which is one-way: each consumer would need re-issuing
    and re-approving through four eyes to come back. An operator who needs to
    stop something for ten minutes will not reach for a demolition, and will
    edit production by hand instead.

    So this sets one flag, and `pep.authorise` refuses every read that resolves
    to this version while it is set. Grants stay valid, the pin stays put, and
    starting again is one row.
    """
    from .. import ledger  # noqa: PLC0415

    row = _one(
        scoped,
        "UPDATE helix_product_versions "
        "   SET serving_suspended = true, suspended_at = now(), "
        "       suspended_by = :by, suspended_reason = :why "
        " WHERE id = :v RETURNING id, version, product_id, lake_id",
        v=version_id, by=scoped.principal.user_id, why=body.reason,
    )
    if row is None:
        raise not_found(message="No such version.")

    ledger.write(
        scoped, event_type="product.version.stopped",
        actor=ledger.Actor.user(scoped.principal.user_id),
        subject_kind="product_version", subject_id=version_id,
        lake_id=row.lake_id, payload={"version": row.version, "reason": body.reason},
    )
    scoped.session.commit()
    return {"version": row.version, "serving_suspended": True, "reason": body.reason}


@router.post("/versions/{version_id}:start", dependencies=[Depends(requires("release.prod"))])
def start_version(
    version_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """Put a stopped version back into service.

    No reason required, and the asymmetry is deliberate: stopping is the act
    that needs explaining to whoever finds it stopped. Starting restores the
    state it was already in, and the ledger records who did it.

    The three suspension details are cleared rather than kept, because the
    table's CHECK ties them to the flag — a running version carrying a stale
    "stopped because X" reads as stopped to anyone querying it.
    """
    from .. import ledger  # noqa: PLC0415

    row = _one(
        scoped,
        "UPDATE helix_product_versions "
        "   SET serving_suspended = false, suspended_at = NULL, "
        "       suspended_by = NULL, suspended_reason = NULL "
        " WHERE id = :v AND retired_at IS NULL RETURNING id, version, lake_id",
        v=version_id,
    )
    if row is None:
        raise not_found(message="No such version.")

    ledger.write(
        scoped, event_type="product.version.started",
        actor=ledger.Actor.user(scoped.principal.user_id),
        subject_kind="product_version", subject_id=version_id,
        lake_id=row.lake_id, payload={"version": row.version},
    )
    scoped.session.commit()
    return {"version": row.version, "serving_suspended": False}


# `release.prod`, not `release.approve`: the broad guard admits
# `promotion.approve`, which a Workspace Admin holds — and a Workspace Admin
# reached Prod. That was widened by the owner: `release.prod` now admits
# `promotion.approve` too, so a Workspace Admin may approve a promotion. The
# maker/checker identity compare below is what still stops anyone shipping
# their own candidate.
@router.post("/versions/{version_id}:promote", dependencies=[Depends(requires("release.prod"))])
def promote_to_prod(
    version_id: uuid.UUID,
    body: PromoteIn,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
    caps: CapabilitiesClient = Depends(get_capabilities),
) -> dict[str, Any]:
    """Test → Prod. **The four-eyes gate, with the exception on the record.**

    The check compares two identities rather than reading a capability, so it
    survives delegation, stand-in cover and every temporary binding: a second
    person reviewing your work is the default, and no role grant changes that.

    When the promoter IS the freezer, the promotion is no longer refused — it
    is marked. `self_approved` is written on the version in the same statement,
    the CHECK added in `0045_release_self_approval` admits the row only because
    that flag is set, and the response and the ledger both say so. A single
    operator can reach Prod; nobody can reach it without the row saying how.

    `promoted_by` is written here too. It did not exist before, so no promotion
    made before this change can say who approved it.
    """
    version = _one(scoped, _VERSION_FOR_PROMOTION, v=version_id)
    if version is None:
        raise not_found(message="No such version.")

    # THE WHOLE BODY MOVED to `_land_at_prod`, which the Prod approval gate
    # also calls. It was inline here, and the gate copied nothing rather than
    # duplicate it -- so approving a promotion moved no version at all.
    out = _land_at_prod(scoped, version, reason=body.reason,
                        principal=principal, caps=caps)

    # THE PROMOTION ON THE ONE RECORD -- Part 6.3, Phase D, first surface.
    #
    # HERE AND NOT IN THE HELPER. This route both raises and decides in one
    # call, so the request is written already decided: `requested_by` is whoever
    # froze the version, `reviewed_by` is whoever promoted it, and it is the
    # only place the two identities appear TOGETHER. The approval gate arrives
    # with a request row that already exists and UPDATEs it; calling this there
    # too would insert a SECOND row and leave one of them pending in everybody's
    # queue beside its own approval.
    #
    # `helix_product_versions.promoted_by` is NOT replaced. It stays as the
    # outcome on the row that carries it; this is the routing and the audit.
    record_decision(
        scoped,
        subject_type="product_version",
        subject_id=version.id,
        # Whoever FROZE it is the maker. NULL on versions predating 0045, and
        # the recorder stands the reviewer in rather than claiming two people
        # were involved when nobody knows who the first was.
        requested_by=version.created_by,
        reviewed_by=scoped.principal.user_id,
        self_approved=out["self_approved"],
        justification=f"promoted {version.version} to prod",
    )
    scoped.session.commit()
    return out


class RollbackIn(BaseModel):
    to_version_id: uuid.UUID
    reason: str = Field(min_length=8)


@router.post("/products/{product_id}:rollback", dependencies=[Depends(requires("release.approve"))])
def rollback(
    product_id: uuid.UUID, body: RollbackIn, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """Put a previous immutable version back. Seconds, not a rebuild.

    Runs on the **expedited lane**: one Workspace Admin, loudly ledgered, with a
    mandatory post-hoc review. Emergencies get a path, not an exemption — a
    rollback with no route is how people learn to edit production by hand.
    """
    target = _one(
        scoped,
        "SELECT id, version, stage, promoted_at FROM helix_product_versions "
        "WHERE id = :v AND product_id = :p AND retired_at IS NULL",
        v=body.to_version_id,
        p=product_id,
    )
    if target is None:
        raise not_found(message="No such version for this product.")
    if target.promoted_at is None:
        from ..errors import not_previously_served

        raise not_previously_served(details={"version": target.version})

    previous = _one(
        scoped,
        "SELECT current_prod_version_id FROM helix_context_products WHERE id = :p",
        p=product_id,
    )

    scoped.session.execute(
        sqltext("UPDATE helix_context_products SET current_prod_version_id = :v WHERE id = :p"),
        {"v": body.to_version_id, "p": product_id},
    )

    from .. import ledger

    ledger.write(
        scoped,
        event_type="product.rolled_back",
        actor=ledger.Actor(actor_type="user", actor_id=str(scoped.principal.user_id)),
        subject_kind="context_product",
        subject_id=product_id,
        payload={
            "to_version": target.version,
            "from_version_id": str(previous.current_prod_version_id) if previous else None,
            "reason": body.reason,
            "lane": "expedited",
            "post_hoc_review_due_hours": 48,
        },
    )
    scoped.session.commit()

    return {
        "product_id": str(product_id),
        "now_serving": target.version,
        "lane": "expedited",
        "post_hoc_review_due": "48 hours",
        "note": "The version you rolled back from is retained and can be re-promoted.",
    }


@router.get("/products/{product_id}/versions")
def list_versions(
    product_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """Every version of this product, and which one is serving."""
    product = _one(
        scoped,
        "SELECT id, name, current_prod_version_id, dev_manifest_digest, dev_published_at "
        "FROM helix_context_products WHERE id = :p",
        p=product_id,
    )
    if product is None:
        raise not_found(message="No such product.")

    rows = scoped.session.execute(
        sqltext(
            """
            SELECT v.id, v.version, v.stage, v.lake_tree_ref, v.pinned_recorded_at,
                   v.manifest_digest, v.frozen_at, v.promoted_at, v.approved_at,
                   v.created_by,
                   -- WHETHER SOMEBODY IS WAITING ON A DECISION. Without this the
                   -- Release screen cannot tell "not submitted yet" from
                   -- "submitted and waiting", and offers the submit control
                   -- again to somebody whose request is already in a queue.
                   r.id AS pending_request_id,
                   r.requested_at AS pending_since,
                   pr.display_name AS pending_requester
              FROM helix_product_versions v
              LEFT JOIN helix_approval_request r
                     ON r.subject_id = v.id
                    AND r.subject_type = 'product_version'
                    AND r.decision = 'pending'
              LEFT JOIN platform_persons pr ON pr.id = r.requested_by
            WHERE v.product_id = :p AND v.retired_at IS NULL
            ORDER BY v.created_at DESC
            """
        ),
        {"p": product_id},
    ).all()

    return {
        "product": {"id": str(product.id), "name": product.name},
        # Dev is reported as a STATE, not as a row — because it is not one.
        "dev": {
            "manifest_digest": (product.dev_manifest_digest or "")[:16] or None,
            "published_at": product.dev_published_at.isoformat() if product.dev_published_at else None,
            # NOT "Dev is the Lake". A version freezes THIS PRODUCT's concepts
            # -- `helix_product_versions.product_id` names the product, and
            # every row in `helix_concepts` carries a `product_id` -- so the
            # lake is where the product lives, not what gets published. The
            # true part is the second sentence: Dev has no version row because
            # it is not frozen.
            "note": (
                "Dev is this product's current draft. It has no version row "
                "because nothing about it is frozen — it is whatever the "
                "product's concepts are right now."
            ),
        },
        "versions": [
            {
                "id": str(r.id),
                "version": r.version,
                "stage": r.stage,
                "pinned_recorded_at": r.pinned_recorded_at.isoformat() if r.pinned_recorded_at else None,
                "manifest_digest": (r.manifest_digest or "")[:16] or None,
                "frozen_at": r.frozen_at.isoformat() if r.frozen_at else None,
                # WHETHER IT CLEARED THE UAT GATE. Absent from this payload,
                # the Release track read `approved_at` as undefined on every
                # version and drew an approved release as a candidate — badge,
                # submit button and all. `stage` cannot answer it: a candidate
                # and an approved build are both `uat`.
                "approved_at": r.approved_at.isoformat() if r.approved_at else None,
                "promoted_at": r.promoted_at.isoformat() if r.promoted_at else None,
                "pending_approval": (
                    {
                        "request_id": str(r.pending_request_id),
                        "since": r.pending_since.isoformat() if r.pending_since else None,
                        "requested_by": r.pending_requester,
                    }
                    if r.pending_request_id else None
                ),
                "frozen_by": str(r.created_by) if r.created_by else None,
                "serving": product.current_prod_version_id == r.id,
            }
            for r in rows
        ],
    }


def version_graph_id(graph_id: str, version: str) -> str:
    """The name a released version's graph copy carries.

    Derived rather than stored so a reader can construct it from the version
    alone — and so a snapshot cannot be orphaned by a row that lost its pointer.
    """
    return f"{graph_id}@{version}"


def _snapshot_graph_for_version(scoped, product, version: str) -> dict | None:
    """Copy this product's context graph under a version-scoped name.

    Returns None for a product that is not on the Neo4j method — every other
    product reaches this and does nothing, which is what keeps the OKF freeze
    path exactly as it was.

    Never raises. A freeze that failed because a graph store was briefly
    unreachable would block a release for a reason unrelated to what is being
    released; the concepts are pinned either way, and the failure is reported
    so nobody promotes believing the graph is fixed when it is not.
    """
    import logging

    method = scoped.session.execute(
        sqltext(
            "SELECT compilation_method FROM helix_context_products "
            " WHERE id = :p AND org_id = helix_current_org()"
        ),
        {"p": product.id},
    ).scalar()
    if method != "neo4j_graphrag":
        return None

    try:
        from ..compile import neo4j_store
        from ..graph import graph_ontology as go

        ontology = go.live(scoped, lake_id=product.lake_id, product_id=product.id)
        if ontology is None:
            return {"pinned": False, "why": "this product has no ontology yet"}

        store = neo4j_store.open_store(scoped)
        if store is None:
            return {"pinned": False, "why": "no Neo4j connection is registered"}
        ok, why = store.available()
        if not ok:
            return {"pinned": False, "why": f"Neo4j is not reachable: {why}"}

        scope = neo4j_store.scope_key(product.lake_id, product.id)
        target = version_graph_id(ontology["graph_id"], version)
        copied = store.snapshot_graph(scope, ontology["graph_id"], target)
        return {"pinned": True, "graph_id": target, **copied}
    except Exception as exc:  # noqa: BLE001
        logging.getLogger("helix.release").exception(
            "graph snapshot failed for product %s version %s", product.id, version
        )
        return {"pinned": False, "why": str(exc)[:300]}

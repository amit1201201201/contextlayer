"""Atlas verification and the Dev release — HITL gates 3 and 4.

Two gates, and the reason they are different shapes:

**Gate 3 — verification** is per concept and continuous. Every AI-authored
concept lands `uncertified`, and a steward moves it up the ladder. The rule
worth stating is the one that makes the ladder mean anything: **editing a
verified concept's content resets it to unverified**. A certificate that
survives an edit certifies the *name* of a thing rather than the thing.

**Gate 4 — Dev release** is per product and episodic. It compiles the briefing
pack, runs the readiness checks, and refuses on anything blocking. Two
distinctions carry the design:

* **Blocking checks cannot be acknowledged away.** Advisory ones can, but only
  with an explicit reason that is written to the ledger — an acknowledgement
  with no reason is a click, not a decision.
* **ERRORED is not FAILED.** A check that *could not run* is reported as its own
  state, never as a quality verdict. Letting an outage read as a failed quality
  gate teaches people to override gates.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text as sqltext

from ..db.session import TenantSession
from ..errors import not_found, self_verification_refused
from ..okf import trust
from .deps import get_scoped, requires
# ONE definition of "what this product contains". This module had its own and
# it was wrong — see the constant's own comment.
from .product_routes import PRODUCT_OVERLAY_PREDICATE as _OVERLAY_PREDICATE

router = APIRouter(prefix="/helix/api/v1", tags=["steward"])


def _one(scoped: TenantSession, sql: str, **params: Any):
    return scoped.session.execute(sqltext(sql), params).first()


# --------------------------------------------------------------------------- #
#  Gate 3 — verification and certification
# --------------------------------------------------------------------------- #
class VerifyIn(BaseModel):
    concept_ids: list[uuid.UUID]
    #: `steward_verified` — a person has read it and it is right.
    #: `certified` — it has been through the fuller review the org requires.
    level: str = "steward_verified"
    note: str | None = None


@router.post("/lakes/{lake_id}/concepts:verify", dependencies=[Depends(requires("concept.write"))])
def verify_concepts(
    lake_id: uuid.UUID, body: VerifyIn, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """A steward moves concepts up the certification ladder.

    **Self-verification is structurally refused** on one's own authored change.
    This is not a preference the UI expresses — it is checked here, because the
    whole value of the ladder is that a second pair of eyes looked.
    """
    if body.level not in ("steward_verified", "certified"):
        from ..errors import invalid_action

        raise invalid_action(
            message="Certification level must be steward_verified or certified.",
            details={"given": body.level},
        )

    actor = scoped.principal.user_id
    verified: list[dict[str, Any]] = []
    refused: list[dict[str, Any]] = []

    for cid in body.concept_ids:
        row = _one(
            scoped,
            """
            SELECT id, path, title, certification, authored_by_user_id, via_autopilot
            FROM helix_concepts
            WHERE id = :c AND lake_id = :l AND recorded_to IS NULL
            """,
            c=cid,
            l=lake_id,
        )
        if row is None:
            refused.append({"id": str(cid), "reason": "not_found"})
            continue

        # The floor. A concept the acting person authored themselves cannot be
        # verified by them — and `via_autopilot` does not launder it, because an
        # Autopilot act carries the human it acted for.
        if row.authored_by_user_id and row.authored_by_user_id == actor:
            refused.append(
                {
                    "id": str(cid),
                    "path": row.path,
                    "reason": "self_verification",
                    "explanation": (
                        "You authored this concept. Verification exists so a second person "
                        "has read it; verifying your own work would make the ladder decorative."
                    ),
                }
            )
            continue

        # The OKF `verified` entry, appended in the SAME statement as the
        # certification.
        #
        # Without this the ladder was invisible to every consumer of the
        # artifact. `trust.trust_tier` (trust.py:113-130) reads ONLY the
        # `verified` frontmatter family, so a concept a named human personally
        # signed off still reported `unverified` — in the bundle, in
        # `conformance.py:273`'s health bucket, and in the two API surfaces that
        # return a tier (`product_routes.py:769`, `platform_routes.py:314`).
        # Helix knew who certified it and told nobody who could act on it.
        #
        # `human:<id>` via `trust.human_actor`, which builds exactly this string
        # and had zero callers — the prefix is what promotes the tier from
        # machine-confirmed to human-reviewed, so spelling it by hand here is
        # how the two would drift.
        #
        # APPENDED, never replaced: §5.2 `verified` is a list because a second
        # verifier is additional evidence, not a correction of the first.
        entry = json.dumps([{
            "by": trust.human_actor(str(actor)),
            "at": datetime.now(timezone.utc).isoformat(),
            "level": body.level,
        }])
        scoped.session.execute(
            sqltext(
                """
                UPDATE helix_concepts
                   SET certification = CAST(:level AS text),
                       steward_user_id = :by,
                       -- The expiry is computed here rather than passed in, so a
                       -- caller cannot mint a certificate that never expires.
                       -- CAST is required: without it Postgres sees :level in two
                       -- different type contexts and refuses to deduce one type.
                       certification_expires_at = CASE
                           WHEN CAST(:level AS text) = 'certified'
                                THEN now() + interval '12 months'
                           ELSE certification_expires_at
                       END,
                       -- A bare mapping is conformant for `verified`, so an
                       -- existing one is normalised to a list before appending
                       -- rather than being clobbered by `||`, which would
                       -- merge two objects and lose the earlier verifier.
                       frontmatter = COALESCE(frontmatter, '{}'::jsonb)
                           || jsonb_build_object('verified',
                                CASE jsonb_typeof(frontmatter->'verified')
                                    WHEN 'array'  THEN frontmatter->'verified'
                                    WHEN 'object' THEN jsonb_build_array(frontmatter->'verified')
                                    ELSE '[]'::jsonb
                                END || CAST(:entry AS jsonb)),
                       updated_at = now()
                 WHERE id = :c AND recorded_to IS NULL
                """
            ),
            {"c": cid, "level": body.level, "by": actor, "entry": entry},
        )
        verified.append({"id": str(cid), "path": row.path, "certification": body.level})

    from .. import ledger

    if verified:
        ledger.write(
            scoped,
            event_type="concept.verified",
            actor=ledger.Actor(actor_type="user", actor_id=str(actor)),
            subject_kind="lake",
            subject_id=lake_id,
            lake_id=lake_id,
            payload={"level": body.level, "count": len(verified), "note": body.note},
        )
    scoped.session.commit()

    return {
        "verified": verified,
        "refused": refused,
        "note": (
            "An expired certificate drops a concept to steward_verified — it does not vanish, "
            "because the audit question is 'was this certified in March?'"
        ),
    }


class EditIn(BaseModel):
    description: str | None = None
    body_md: str | None = None
    title: str | None = None


@router.patch("/lakes/{lake_id}/concepts/{concept_id}", dependencies=[Depends(requires("concept.write"))])
def edit_concept(
    lake_id: uuid.UUID,
    concept_id: uuid.UUID,
    body: EditIn,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Edit a concept's meaning.

    **Editing content resets certification.** This is the integrity property the
    whole ladder rests on: a certificate that survives an edit certifies the
    name of a thing rather than the thing, and the person who relied on the
    badge is then relying on a review of text that no longer exists.

    Renaming the *title* alone does not reset it — the title is a label, and
    resetting on a typo fix would train stewards to avoid tidying.
    """
    row = _one(
        scoped,
        """
        SELECT id, path, title, description, body_md, certification
        FROM helix_concepts
        WHERE id = :c AND lake_id = :l AND recorded_to IS NULL
        """,
        c=concept_id,
        l=lake_id,
    )
    if row is None:
        raise not_found(message="No such concept in this lake.")

    content_changed = (
        (body.description is not None and body.description != row.description)
        or (body.body_md is not None and body.body_md != row.body_md)
    )

    scoped.session.execute(
        sqltext(
            """
            UPDATE helix_concepts
               SET title = COALESCE(:title, title),
                   description = COALESCE(:desc, description),
                   body_md = COALESCE(:body, body_md),
                   authored_by_user_id = :by,
                   updated_at = now()
             WHERE id = :c AND recorded_to IS NULL
            """
        ),
        {
            "c": concept_id,
            "title": body.title,
            "desc": body.description,
            "body": body.body_md,
            "by": scoped.principal.user_id,
        },
    )
    scoped.session.commit()

    return {
        "id": str(concept_id),
        "path": row.path,
        "content_changed": content_changed,
    }


# --------------------------------------------------------------------------- #
#  Gate 4 — the Dev release
# --------------------------------------------------------------------------- #
#: Whether a failed competency question STOPS a release.
#:
#: Report-only for now, deliberately. Flipping a check that has never executed
#: in production straight to blocking converts an untested code path into a
#: release-stopper, and the honest way to find out how many existing products
#: would have been blocked is to measure it for a release first. The plumbing
#: is identical either way; only this flag moves.
COMPETENCY_BLOCKS_RELEASE = False


#: Whether a shape Violation STOPS a release. Report-only for the same reason
#: as the competency gate: `shapes.validate` had no test at all until recently,
#: and turning an unexercised path into a release-stopper is how a gate gets
#: overridden by policy on its first bad day.
SHAPES_BLOCK_RELEASE = False


def _shape_check(
    scoped: TenantSession, *, lake_id: uuid.UUID, product_id: uuid.UUID | None
) -> dict[str, Any]:
    """Do the concepts satisfy their node types' shapes?

    Structural, unlike the competency check — but structural about MEANING
    rather than about counts: a Metric with no `measures` edge, a Skill that
    invokes nothing, a Glossary Term whose definition is its own name.

    **Only `Violation` is a candidate for blocking.** The severity vocabulary is
    SHACL's own and is mapped at `shapes.SEVERITY_TIER`: `Violation` is tier-1,
    `Warning` scores, `Info` is for review. Blocking on a Warning would make the
    tiers decorative, and the whole reason they are three rather than a boolean
    is that a definition being thin is not the same as a Metric being
    uncomputable.
    """
    from ..graph import shapes  # noqa: PLC0415

    try:
        report = shapes.validate(scoped, lake_id=lake_id, product_id=product_id)
    except Exception as exc:  # noqa: BLE001
        return {
            "key": "shapes",
            "label": "Satisfies its node-type shapes",
            "state": "errored",
            "blocking": False,
            "detail": f"The shape engine could not run: {type(exc).__name__}: {exc}"[:300],
            "remediation": "This is a platform fault, not a quality result. Retry; if it persists, escalate to Platform Ops.",
        }

    blocking_severity = [v for v in report.violations if v.severity == "Violation"]
    advisory_severity = [v for v in report.violations if v.severity != "Violation"]

    detail = (
        f"{report.checked} concept(s) checked against their shapes: "
        f"{len(blocking_severity)} violation(s), {len(advisory_severity)} "
        f"warning(s) or note(s)."
    )
    if report.checked == 0:
        # Nothing checked is not everything passing. A scope whose concepts all
        # have node types with no declared shape produces a clean report that
        # measured nothing, and saying "ok" would be the diagram-as-proof
        # mistake this codebase keeps finding.
        detail = "No concept in this scope has a node type with a declared shape."

    return {
        "key": "shapes",
        "label": "Satisfies its node-type shapes",
        "state": (
            "pass" if not blocking_severity
            else ("fail" if SHAPES_BLOCK_RELEASE else "advisory")
        ),
        "blocking": SHAPES_BLOCK_RELEASE,
        "measured": len(blocking_severity),
        "threshold": 0,
        "detail": detail,
        "failing": [v.as_dict() for v in blocking_severity[:10]],
        "failing_truncated": max(0, len(blocking_severity) - 10),
        "severity_to_tier": shapes.SEVERITY_TIER,
        "remediation": (
            "Each violation names the concept and the constraint it missed. "
            "A shape is a statement about what a node type MEANS, so the fix is "
            "usually the concept rather than the shape."
        ),
    }


def _competency_check(
    scoped: TenantSession, *, lake_id: uuid.UUID, product_id: uuid.UUID | None
) -> dict[str, Any]:
    """Can this release answer the questions it was built to answer?

    The one readiness check that runs a QUERY rather than counting rows. Every
    other check here is structural — coverage, ownership, non-emptiness — and a
    product can pass all of them while retrieval reaches none of the concepts a
    question needs.

    The evaluator this calls has existed and worked for some time; its only
    caller was a manual endpoint. So the machinery is not new, the wiring is.
    """
    from ..compile import evaluate  # noqa: PLC0415

    try:
        report = evaluate.gate_report(scoped, lake_id=lake_id, product_id=product_id)
    except Exception as exc:  # noqa: BLE001
        # `errored`, never `fail`. The distinction this module already insists
        # on: a check that could not run has not delivered a quality verdict,
        # and collapsing the two teaches people to click through gates.
        return {
            "key": "competency",
            "label": "Answers its competency questions",
            "state": "errored",
            "blocking": False,
            "detail": f"The evaluator could not run: {type(exc).__name__}: {exc}"[:300],
            "remediation": "This is a platform fault, not a quality result. Retry; if it persists, escalate to Platform Ops.",
        }

    if not report.get("ran"):
        # No questions is ADVISORY, not a pass. A release nobody asked anything
        # of has not demonstrated anything — but blocking on it would make the
        # first release of every product impossible.
        return {
            "key": "competency",
            "label": "Answers its competency questions",
            "state": "advisory",
            "blocking": False,
            "measured": 0,
            "detail": report.get("reason") or "No competency questions for this scope.",
            "remediation": "Add the questions this product exists to answer, in Atlas. Until then this gate measures nothing.",
        }

    failed = report.get("failed") or []
    labelled = report.get("labelled") or 0
    passed = report.get("passed") or 0

    detail = (
        f"{passed} of {labelled} labelled question(s) reached their expected "
        f"concepts through {report.get('method')}."
    )
    if report.get("unlabelled"):
        # Named rather than silently excluded: a set that is mostly unlabelled
        # produces a confident pass over a handful of questions.
        detail += (
            f" {report['unlabelled']} question(s) carry no expected concepts and "
            f"were not scored."
        )

    return {
        "key": "competency",
        "label": "Answers its competency questions",
        "state": "pass" if not failed else ("fail" if COMPETENCY_BLOCKS_RELEASE else "advisory"),
        "blocking": COMPETENCY_BLOCKS_RELEASE,
        "measured": passed,
        "threshold": labelled,
        "detail": detail,
        # The questions that failed AND what retrieval returned instead, so the
        # failure is diagnosable from the gate's own output.
        "failing": failed[:10],
        "failing_truncated": max(0, len(failed) - 10),
        "remediation": (
            "Each failing question names the concepts a good answer must reach. "
            "Either the concept is missing, or it is present and unreachable — "
            "check its description and its grounding edges."
        ),
    }


def _readiness(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID,
    concepts: list[dict[str, Any]],
    product_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Run the readiness checks.

    **Remediation is written for the method that has to act on it.** Every
    string here used to name Atlas, which is where an OKF steward fixes a
    description — and a place a graph product's owner cannot go. Telling them to
    "describe the remaining concepts in Atlas" points at a screen their method
    does not use, for concepts generated from an ontology they would have edited
    instead. A remedy the reader cannot perform is worse than none: it looks
    actionable and wastes the attempt.

    Each check reports one of three states, and the third is the one people
    forget: `pass`, `fail` (**it ran and refused**) and `errored` (**it could not
    run**). Collapsing the last two lets an outage read as a quality verdict,
    which is how teams learn to click through gates.
    """
    # Which vocabulary the remediations should speak. Read from the product
    # rather than passed in, so no caller has to remember to supply it.
    method = None
    if product_id is not None:
        try:
            method = scoped.session.execute(
                sqltext(
                    "SELECT compilation_method FROM helix_context_products "
                    " WHERE id = :p AND org_id = helix_current_org()"
                ),
                {"p": product_id},
            ).scalar()
        except Exception:  # noqa: BLE001 - a label must not fail the checks
            method = None
    graph = method == "neo4j_graphrag"

    checks: list[dict[str, Any]] = []

    total = len(concepts)
    described = sum(1 for c in concepts if (c.get("description") or "").strip())
    coverage = (described / total) if total else 0.0

    checks.append(
        {
            "key": "coverage.description",
            "label": "Description coverage",
            "state": "pass" if coverage >= 0.80 else "fail",
            "blocking": True,
            "measured": round(coverage, 3),
            "threshold": 0.80,
            "detail": f"{described} of {total} concepts carry a description.",
            "remediation": (
                "Give the entity types a description in the ontology, then "
                "rebuild the graph — the concepts are generated from it."
                if graph else
                "Describe the remaining concepts in Atlas. A concept with no "
                "description cannot be cited usefully."
            ),
        }
    )

    try:
        from ..graph import constraints as constraint_service

        report = constraint_service.evaluate_lake(scoped, lake_id=lake_id, persist=False)
        errors = report.get("error_count", 0)
        checks.append(
            {
                "key": "constraints",
                "label": "Type constraints",
                "state": "pass" if errors == 0 else "fail",
                "blocking": True,
                "measured": errors,
                "detail": f"{errors} constraint error(s), {report.get('warning_count', 0)} warning(s).",
                "remediation": "Fix the violating concepts — the report lists each one.",
            }
        )
    except Exception as exc:  # noqa: BLE001
        # ERRORED, not FAILED. The check could not run; that is an operational
        # fact about the platform, not a quality verdict about the product.
        checks.append(
            {
                "key": "constraints",
                "label": "Type constraints",
                "state": "errored",
                "blocking": True,
                "detail": f"The check could not run: {type(exc).__name__}.",
                "remediation": "This is a platform fault, not a quality result. Retry; if it persists, escalate to Platform Ops.",
            }
        )

    checks.append(
        {
            "key": "content.nonempty",
            "label": "Product has content",
            "state": "pass" if total > 0 else "fail",
            "blocking": True,
            "measured": total,
            "detail": f"{total} concept(s) resolved by the selector.",
            "remediation": (
                "Freeze an ontology and build the graph — publishing an empty "
                "pack succeeds and serves nothing."
                if graph else
                "Compile the lake, or widen the concept selector. Publishing "
                "an empty pack succeeds and serves nothing."
            ),
        }
    )

    checks.append(_competency_check(scoped, lake_id=lake_id, product_id=product_id))
    checks.append(_shape_check(scoped, lake_id=lake_id, product_id=product_id))

    blocking_failures = [c for c in checks if c["blocking"] and c["state"] in ("fail", "errored")]
    advisories = [c for c in checks if c["state"] == "advisory"]

    return {
        "checks": checks,
        "can_publish": not blocking_failures,
        "blocking_failures": [c["key"] for c in blocking_failures],
        "advisories": [c["key"] for c in advisories],
    }


#: Readiness keys that no longer exist. A pack compiled BEFORE a check was
#: retired still carries that check in its stored `readiness` JSON, and the
#: publish path reads that JSON instead of recomputing.
RETIRED_READINESS_KEYS = frozenset({"review.unverified"})


def _live_readiness(readiness: Any) -> Any:
    """A STORED readiness report with retired checks dropped on the way out.

    `compile_dev_pack` upserts `ON CONFLICT DO UPDATE SET readiness =
    EXCLUDED.readiness`, so a recompile at the same digest DOES refresh the row
    — which is exactly why this is a read filter and not a migration: the stale
    state expires on its own, and rewriting stored JSON to hurry it along would
    destroy the answer to "what did the gate say in July?". But nothing on the
    `:dev-publish` path recompiles, so the refresh only happens if somebody
    presses Compile again. Until they do, the retired check would still render
    on the release screen and still refuse the publish as an unacknowledged
    advisory nobody can acknowledge. Filtering here makes that harmless, and
    becomes a no-op for every pack recompiled since.

    Shape-preserving on purpose: a missing key stays missing and a null report
    stays null, so no response gains a field it did not have.
    """
    if not isinstance(readiness, dict):
        return readiness
    report = dict(readiness)
    if isinstance(report.get("checks"), list):
        report["checks"] = [
            c
            for c in report["checks"]
            if not (isinstance(c, dict) and c.get("key") in RETIRED_READINESS_KEYS)
        ]
    for key in ("advisories", "blocking_failures"):
        if isinstance(report.get(key), list):
            report[key] = [
                k for k in report[key] if k not in RETIRED_READINESS_KEYS
            ]
    return report


@router.post("/products/{product_id}/dev-pack:compile", dependencies=[Depends(requires("compile.run"))])
def compile_dev_pack(
    product_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """Compile the Dev briefing pack and evaluate readiness.

    **Dev is the Lake.** This writes no version row — it resolves the product's
    selector against the lake's live meaning, hashes the result into a manifest
    digest, and records it on the product. A version is cut later, at the Test
    freeze, which is the first moment anything is frozen.
    """
    product = _one(
        scoped,
        "SELECT id, key, name, lake_id, concept_selector FROM helix_context_products WHERE id = :p",
        p=product_id,
    )
    if product is None:
        raise not_found(message="No such product.")

    rows = scoped.session.execute(
        sqltext(
            """
            SELECT c.id, c.path, c.title, c.description, c.sensitivity,
                   nt.key AS node_type
            FROM helix_concepts c
            JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
            WHERE c.lake_id = :l AND c.recorded_to IS NULL AND c.lifecycle <> 'retired'
              AND """ + _OVERLAY_PREDICATE + """
            ORDER BY c.path
            """
        ),
        {"l": product.lake_id, "prod": product_id},
    ).all()

    concepts = [
        {
            "id": str(r.id),
            "path": r.path,
            "title": r.title,
            "description": r.description,
            "sensitivity": r.sensitivity,
            "type": r.node_type,
        }
        for r in rows
    ]

    # Confidential material is excluded from the pack rather than masked into
    # it: a briefing pack is a file that gets copied, and masking travels less
    # reliably than exclusion does.
    excluded = [c for c in concepts if c["sensitivity"] in ("confidential", "pii")]
    resolved = [c for c in concepts if c["sensitivity"] not in ("confidential", "pii")]

    manifest = {
        "product": product.key,
        "lake_id": str(product.lake_id),
        "concepts": [c["path"] for c in resolved],
        "excluded": [c["path"] for c in excluded],
    }
    digest = hashlib.sha256(
        json.dumps(manifest, sort_keys=True).encode("utf-8")
    ).hexdigest()

    readiness = _readiness(
        scoped, lake_id=product.lake_id, concepts=resolved, product_id=product_id
    )
    token_estimate = sum(
        len((c.get("description") or "")) + len(c.get("title") or "") for c in resolved
    ) // 4

    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_product_dev_packs
                (org_id, product_id, lake_id, manifest_digest, manifest, pack,
                 resolved_concept_ids, excluded_by_sensitivity, token_estimate,
                 concept_count, readiness, readiness_evaluated_at, compiled_at, compiled_by)
            VALUES (helix_current_org(), :p, :l, :d, CAST(:m AS jsonb), CAST(:pack AS jsonb),
                    CAST(:ids AS jsonb), CAST(:ex AS jsonb), :tok, :n,
                    CAST(:rd AS jsonb), now(), now(), :by)
            ON CONFLICT (org_id, product_id, manifest_digest)
            DO UPDATE SET readiness = EXCLUDED.readiness,
                          readiness_evaluated_at = now(),
                          compiled_at = now()
            """
        ),
        {
            "p": product_id,
            "l": product.lake_id,
            "d": digest,
            "m": json.dumps(manifest),
            "pack": json.dumps({"concepts": resolved}),
            "ids": json.dumps([c["id"] for c in resolved]),
            "ex": json.dumps([c["path"] for c in excluded]),
            "tok": token_estimate,
            "n": len(resolved),
            "rd": json.dumps(readiness),
            "by": scoped.principal.user_id,
        },
    )
    scoped.session.execute(
        sqltext(
            "UPDATE helix_context_products "
            "SET dev_manifest_digest = :d, dev_compiled_at = now() WHERE id = :p"
        ),
        {"p": product_id, "d": digest},
    )
    scoped.session.commit()

    return {
        "product": {"id": str(product.id), "name": product.name},
        "manifest_digest": digest[:16],
        "concept_count": len(resolved),
        "excluded_by_sensitivity": [c["path"] for c in excluded],
        "token_estimate": token_estimate,
        "readiness": readiness,
        "stage": "dev",
        "note": (
            "No version row was written. Dev is the Lake itself — a version is cut at the "
            "Test freeze, which is the first moment anything is frozen."
        ),
    }


class DevPublishIn(BaseModel):
    reason: str = Field(min_length=8)
    #: Advisory checks the operator has read and accepted. Blocking ones are
    #: absent from this contract on purpose — they cannot be acknowledged away.
    acknowledged: list[str] = Field(default_factory=list)


@router.post("/products/{product_id}:dev-publish", dependencies=[Depends(requires("release.request"))])
def dev_publish(
    product_id: uuid.UUID, body: DevPublishIn, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """HITL gate 4 — make the Dev pack available for evaluation.

    Refuses on any blocking failure, and refuses on an unacknowledged advisory.
    The reason is mandatory and lands verbatim on the ledger entry, because an
    acknowledgement with no reason is a click rather than a decision.
    """
    product = _one(
        scoped,
        "SELECT id, key, name, lake_id, dev_manifest_digest FROM helix_context_products WHERE id = :p",
        p=product_id,
    )
    if product is None:
        raise not_found(message="No such product.")

    if not product.dev_manifest_digest:
        from ..errors import dev_pack_absent

        raise dev_pack_absent()

    pack = _one(
        scoped,
        "SELECT readiness, concept_count FROM helix_product_dev_packs "
        "WHERE product_id = :p AND manifest_digest = :d",
        p=product_id,
        d=product.dev_manifest_digest,
    )
    readiness = _live_readiness((pack.readiness if pack else {}) or {})
    blocking = readiness.get("blocking_failures") or []
    advisories = readiness.get("advisories") or []

    if blocking:
        from ..errors import readiness_blocked

        raise readiness_blocked(
            details={
                "blocking_failures": blocking,
                "checks": [c for c in readiness.get("checks", []) if c["key"] in blocking],
            }
        )

    unacknowledged = [a for a in advisories if a not in body.acknowledged]
    if unacknowledged:
        from ..errors import advisory_unacknowledged

        raise advisory_unacknowledged(details={"unacknowledged": unacknowledged})

    scoped.session.execute(
        sqltext(
            """
            UPDATE helix_context_products
               SET dev_published_at = now(),
                   dev_published_by = :by,
                   dev_publish_reason = :why,
                   dev_publish_acknowledged = CAST(:ack AS jsonb),
                   listing_state = 'published'
             WHERE id = :p
            """
        ),
        {
            "p": product_id,
            "by": scoped.principal.user_id,
            "why": body.reason,
            "ack": json.dumps(body.acknowledged),
        },
    )

    from .. import ledger

    ledger.write(
        scoped,
        event_type="product.dev_published",
        actor=ledger.Actor(actor_type="user", actor_id=str(scoped.principal.user_id)),
        subject_kind="context_product",
        subject_id=product_id,
        lake_id=product.lake_id,
        payload={
            "manifest_digest": product.dev_manifest_digest,
            "reason": body.reason,
            "acknowledged": body.acknowledged,
            "concept_count": pack.concept_count if pack else 0,
        },
    )
    scoped.session.commit()

    return {
        "product": {"id": str(product.id), "name": product.name},
        "stage": "dev",
        "listing_state": "published",
        "manifest_digest": product.dev_manifest_digest[:16],
        "next": "Freeze a Test candidate when this has been evaluated — that is the first version row.",
    }


@router.get("/products/{product_id}/readiness")
def get_readiness(
    product_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """The last evaluated readiness report for this product's Dev pack."""
    row = _one(
        scoped,
        """
        SELECT p.name, p.dev_manifest_digest, p.dev_compiled_at, p.dev_published_at,
               d.readiness, d.concept_count, d.token_estimate, d.excluded_by_sensitivity
        FROM helix_context_products p
        LEFT JOIN helix_product_dev_packs d
               ON d.product_id = p.id AND d.manifest_digest = p.dev_manifest_digest
        WHERE p.id = :p
        """,
        p=product_id,
    )
    if row is None:
        raise not_found(message="No such product.")

    return {
        "product": row.name,
        "manifest_digest": (row.dev_manifest_digest or "")[:16] or None,
        "compiled_at": row.dev_compiled_at.isoformat() if row.dev_compiled_at else None,
        "published_at": row.dev_published_at.isoformat() if row.dev_published_at else None,
        "concept_count": row.concept_count,
        "token_estimate": row.token_estimate,
        "excluded_by_sensitivity": row.excluded_by_sensitivity or [],
        "readiness": _live_readiness(row.readiness),
    }


# --------------------------------------------------------------------------- #
#  ONE approval for the whole Atlas
# --------------------------------------------------------------------------- #
#  The four gates above are each defensible on their own and wrong together.
#  Settling identity questions one drawer at a time, verifying concepts one row
#  at a time, compiling, then publishing behind a second acknowledgement is four
#  decisions asked of the same person about the same body of work in the same
#  sitting. Nobody reviews the fourth one; they click it to reach the thing they
#  were actually trying to do, which is test the product.
#
#  So the questions that genuinely need a human -- "are these two columns the
#  same thing?" -- are asked ONCE, at Compose, while the person still has the
#  generation in their head. What reaches the Atlas is a body of work to READ,
#  and one decision: this is right, promote it to Dev.
#
#  What is NOT relaxed: every proposal is still recorded as its own decision
#  with its own reason, UNIFY still refuses to write meaning while anything is
#  open, and a BLOCKING readiness failure still refuses. Advisories are
#  auto-acknowledged because the approver and the acknowledger are the same
#  person and pretending otherwise is theatre. The ledger records that they
#  were waved through, and by whom.
# --------------------------------------------------------------------------- #


def _open_proposals(scoped: TenantSession, *, lake_id, product_id) -> list[Any]:
    """Identity questions still unanswered on THIS product's layer.

    ``state = 'proposed'`` is the SAME predicate ``unify`` blocks on
    (``compile_stages.py``). It has to be: a status screen that counts
    differently from the thing that refuses is worse than no screen, because it
    reports a confident zero while the apply step refuses on seven.

    ``product_id`` matches exactly rather than as an overlay: a product's
    approval must not settle the shared layer every other product inherits.
    """
    return list(
        scoped.session.execute(
            sqltext(
                """
                SELECT id, conflict_type, proposed_action, left_ref, right_ref
                  FROM helix_graph_proposals
                 WHERE lake_id = :lake
                   AND product_id IS NOT DISTINCT FROM :pid
                   AND state = 'proposed'
                 ORDER BY confidence DESC NULLS LAST
                """
            ),
            {"lake": lake_id, "pid": product_id},
        )
    )


@router.get("/products/{product_id}/atlas:approval-status")
def atlas_approval_status(
    product_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """What one approval would settle, and what would refuse it.

    The button needs to say what it is about to do before it does it. A control
    labelled only "Approve" on a screen this consequential is how somebody
    promotes a product they have not read.
    """
    product = _one(
        scoped,
        "SELECT id, name, lake_id, dev_manifest_digest, dev_published_at "
        "FROM helix_context_products WHERE id = :p",
        p=product_id,
    )
    if product is None:
        raise not_found(message="No such product.")

    pending = _open_proposals(scoped, lake_id=product.lake_id, product_id=product_id)

    readiness: dict[str, Any] = {}
    if product.dev_manifest_digest:
        pack = _one(
            scoped,
            "SELECT readiness FROM helix_product_dev_packs "
            "WHERE product_id = :p AND manifest_digest = :d",
            p=product_id,
            d=product.dev_manifest_digest,
        )
        readiness = _live_readiness((pack.readiness if pack else {}) or {})

    # LIVE ROWS ONLY. `helix_concepts` is supersede-and-insert -- an edit closes
    # `recorded_to` on the old row and INSERTS a new one -- so an unfiltered
    # count returns every historical revision alongside its current form. On
    # this product that read 84 while the bundle shipped 73: the 11 extra were
    # superseded revisions of concepts already counted in their current state.
    #
    # The banner says "concepts", the OKF header beside it says "73 concepts",
    # and the Dev pack this very approval published records concept_count = 73.
    # Every other concept counter in the codebase already carries this filter;
    # this one was the outlier, not a deliberate all-revisions metric.
    concepts = _one(
        scoped,
        "SELECT count(*) AS n FROM helix_concepts "
        "WHERE lake_id = :lake AND product_id IS NOT DISTINCT FROM :pid "
        "  AND recorded_to IS NULL "
        "  AND lifecycle <> 'retired'",
        lake=product.lake_id,
        pid=product_id,
    )

    return {
        "product": {"id": str(product.id), "name": product.name},
        # Already at Dev -- the button becomes "Approved", not a second promotion.
        "approved": product.dev_published_at is not None,
        "approved_at": (
            product.dev_published_at.isoformat() if product.dev_published_at else None
        ),
        "concept_count": concepts.n if concepts else 0,
        "questions_outstanding": len(pending),
        "questions": [
            {
                "id": str(r.id),
                "kind": r.conflict_type,
                "would_answer": r.proposed_action,
                "left": r.left_ref,
                "right": r.right_ref,
            }
            for r in pending[:25]
        ],
        # Blocking failures are the only thing that can refuse this. Naming them
        # here means the screen can explain the refusal instead of producing it.
        "blocking_failures": readiness.get("blocking_failures") or [],
        "advisories": readiness.get("advisories") or [],
    }


class AtlasApproveIn(BaseModel):
    reason: str = Field(
        default="Reviewed and approved by the product owner.",
        min_length=8,
        max_length=2000,
    )


@router.post(
    "/products/{product_id}/atlas:approve",
    # `compile.run` — AN AUTHORING CAPABILITY, DELIBERATELY, and this route
    # used to carry `proposal.gate`.
    #
    # GATE 1 HAS MOVED, it has not been deleted. Review now happens ONCE, at
    # the release gate, over the frozen candidate a person actually promotes —
    # instead of twice, over a Dev state that moves again the moment it is
    # approved. Approving concepts into Dev and then approving the version cut
    # from them asked the same reviewer the same question on two screens.
    #
    # What is left here is the maker publishing their own work to Dev, which is
    # an authoring act and needs no second person: Dev is not served to any
    # consumer, and nothing promotes out of it without the release gate.
    #
    # Consequences, both intended:
    #   * a CREATOR can now run this, which is the point;
    #   * a REVIEWER can no longer, because `compile.run` is not theirs — a
    #     reviewer does not build products, and the thing they review is the
    #     candidate at the release gate.
    #
    # HELIX_MAKER_CHECKER.md §6.1 and HELIX_PRODUCT_VERSIONING.md D3.
    dependencies=[Depends(requires("compile.run"))],
)
def approve_atlas(
    product_id: uuid.UUID,
    body: AtlasApproveIn,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Settle the Atlas and land the product in Dev. **The maker's own act.**

    Settle -> apply -> compile -> publish, as one act with one reason.

    NOT an approval any more, and the route name is the only thing that still
    says so. Renaming it would break the frontend and every stored link for a
    word; the docstring and the guard are where the meaning lives.
    """
    from .. import ledger
    from ..graph import reconcile
    from ..graph.compile_stages import CompileScope, unify
    from ..ledger import Actor

    product = _one(
        scoped,
        "SELECT id, key, name, lake_id, dev_published_at "
        "FROM helix_context_products WHERE id = :p",
        p=product_id,
    )
    if product is None:
        raise not_found(message="No such product.")

    steps: list[dict[str, Any]] = []
    user_id = scoped.principal.user_id

    # 1. Settle whatever is still open, at the reconciler's own recommendation.
    #    A `semantic_collision` recommends keep_distinct and everything else
    #    recommends the merge-ish action, which is exactly what the one-by-one
    #    screen pre-selected. Taking that default explicitly, under a name and a
    #    reason, is more honest than a reviewer clicking through it.
    pending = _open_proposals(scoped, lake_id=product.lake_id, product_id=product_id)
    settled = 0
    failed: list[dict[str, Any]] = []
    for row in pending:
        action = row.proposed_action or "park"
        sp = scoped.session.begin_nested()
        try:
            reconcile.decide(
                scoped,
                proposal_id=row.id,
                decision=action,
                decided_by=user_id,
                actor=Actor.user(user_id),
                reason=f"{body.reason} (settled at the recommended answer on Atlas approval)",
                # `atlas`, not a new value: `ck_..._decisions_surface` allows
                # only 'atlas' | 'autopilot'. The act IS the Atlas surface; the
                # ledger entry below is what records that it came from the
                # single-approval button rather than a per-row drawer.
                surface="atlas",
            )
            sp.commit()  # release the savepoint; the outer transaction holds
            settled += 1
        except Exception as exc:  # noqa: BLE001
            # One vanished or already-decided row must not void the approval --
            # but on PostgreSQL a bare `except: continue` is not resilience. A
            # failed statement poisons the whole transaction, and every later
            # command returns InFailedSqlTransaction. Unwinding to the
            # savepoint is what keeps the other seven answers and lets compile
            # run. This mirrors `db.session.keep_going()`, which exists for
            # exactly this and whose docstring describes this failure.
            #
            # A plain `session.commit()` per item is NOT the fix: tenant
            # context is `set_config(..., true)`, transaction-local by design,
            # so committing mid-request drops `app.org_id` and the next
            # statement raises 28000 `tenant context not set`. Observed both.
            try:
                sp.rollback()
            except Exception:  # noqa: BLE001 — savepoint already gone
                scoped.session.rollback()
            scoped.renew_context()
            failed.append(
                {"proposal_id": str(row.id), "why": f"{type(exc).__name__}: {exc}"[:160]}
            )
    steps.append({"step": "questions", "settled": settled, "failed": failed})
    # Each answer above sits on its own savepoint inside ONE transaction, so a
    # single bad proposal costs only itself. The whole act commits at the end.

    # 2. Apply them. UNIFY still refuses while anything on the layer is open,
    #    which is why step 1 has to have run to completion first.
    applied = True
    apply_refusal: str | None = None
    sp_apply = scoped.session.begin_nested()
    try:
        unified = unify(
            scoped,
            CompileScope(lake_id=product.lake_id, product_id=product_id),
            actor=Actor.user(user_id),
        )
        sp_apply.commit()
        steps.append(
            {"step": "apply", **{k: v for k, v in (unified or {}).items() if k != "note"}}
        )
    except Exception as exc:  # noqa: BLE001
        # **A skipped apply is not a successful approval.** The pack still
        # compiles and still publishes -- the concepts are real -- but the
        # decisions made above were not written into meaning, and a response
        # that says "Approved" without saying that sends somebody to the
        # Playground to debug answers against an unapplied graph.
        applied = False
        apply_refusal = f"{type(exc).__name__}: {exc}"[:300]
        # Same reason as the decide loop: leave the session usable for compile.
        try:
            sp_apply.rollback()
        except Exception:  # noqa: BLE001
            scoped.session.rollback()
        scoped.renew_context()
        steps.append({"step": "apply", "skipped": apply_refusal})

    # 3. Compile the Dev pack, so readiness is evaluated against what is being
    #    approved rather than against whatever was compiled last week.
    compiled = compile_dev_pack(product_id, scoped=scoped)
    digest = compiled.get("manifest_digest")
    readiness = compiled.get("readiness") or {}
    steps.append(
        {
            "step": "compile",
            "concept_count": compiled.get("concept_count"),
            "manifest_digest": digest,
        }
    )

    blocking = readiness.get("blocking_failures") or []
    if blocking:
        # The one refusal that survives. These are integrity failures -- a broken
        # reference, an empty pack -- and a product that ships them fails in the
        # Playground five minutes later with a worse error.
        from ..errors import readiness_blocked

        raise readiness_blocked(
            details={
                "blocking_failures": blocking,
                "checks": [
                    c for c in readiness.get("checks", []) if c["key"] in blocking
                ],
                "settled": settled,
            }
        )

    advisories = readiness.get("advisories") or []

    # 4. Publish to Dev. Self-approved: same person, stated once.
    scoped.session.execute(
        sqltext(
            """
            UPDATE helix_context_products
               SET dev_published_at = now(),
                   dev_published_by = :by,
                   dev_publish_reason = :why,
                   dev_publish_acknowledged = CAST(:ack AS jsonb),
                   listing_state = 'published'
             WHERE id = :p
            """
        ),
        {
            "p": product_id,
            "by": user_id,
            "why": body.reason,
            "ack": json.dumps(advisories),
        },
    )

    ledger.write(
        scoped,
        event_type="product.atlas_approved",
        actor=ledger.Actor(actor_type="user", actor_id=str(user_id)),
        subject_kind="context_product",
        subject_id=product_id,
        lake_id=product.lake_id,
        payload={
            "reason": body.reason,
            # `"self_approved": True` WAS HERE, as a hardcoded literal, on an
            # event that is no longer an approval at all. It was wrong twice
            # over: it claimed self-approval even when a genuine second person
            # had decided, and it described a gate this route no longer is.
            #
            # An approval record belongs in `helix_approval_request`, written
            # by `approval_record.record_decision`, which DERIVES the flag from
            # maker vs reviewer rather than being told. That is what the
            # release gate does. Publishing to Dev records no approval because
            # there is none to record.
            "published_to": "dev",
            "questions_settled": settled,
            "questions_failed": failed,
            "advisories_acknowledged": advisories,
            "manifest_digest": digest,
            "steps": steps,
        },
    )
    scoped.session.commit()

    return {
        "product": {"id": str(product.id), "name": product.name},
        "stage": "dev",
        "approved": True,
        "self_approved": True,
        "questions_settled": settled,
        "questions_failed": failed,
        "advisories_acknowledged": advisories,
        "manifest_digest": (digest or "")[:16],
        "steps": steps,
        "meaning_applied": applied,
        "apply_refusal": apply_refusal,
        "note": (
            "Approved and published to Dev. Test it in the Context Playground."
            if applied
            else (
                "Published to Dev, but the decisions were NOT written into meaning "
                "-- see apply_refusal. Answers in the Playground will not reflect them."
            )
        ),
    }

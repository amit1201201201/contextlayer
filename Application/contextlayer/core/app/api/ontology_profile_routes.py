"""Authoring the Ontology Profile — the write path it never had.

`helix_ontology_profiles` has existed since migration 0033, with a full
lifecycle encoded in its constraints: `draft → active`, active requires an
approval, one active profile per layer. `app/ontology/profile.py` reads it and
`graph/ontology_engine/engine.py` narrows the proposable verb list with it.

**Nothing could write it.** A repo-wide search found exactly one production
statement touching the table — a SELECT — and INSERTs only in tests. So the
feature was reachable only by hand-written SQL against production, and the
`profile.manage` capability existed while being spent on two unrelated
pack-import routes.

**Product-scoped, per the standing rule.** Every route here is
`/products/{product_id}/…`. A lake-shared profile remains READABLE — the overlay
in `active_profile` falls back to it — but it is authored by pack import, not
here: a steward working on a product should not be able to change what every
other product in the lake proposes as a side effect.

**This adds no input to the build.** The build reads whatever profile is active
and asks nothing; a product that never opens this surface behaves exactly as
before. That is the same contract the engine already documents.

**Nothing domain-specific lives here.** Every field is a container the customer
fills — `domain` is a string they type, `allowed_predicates` is a subset of
their own registry, `naming_conventions` is their vocabulary. This module knows
the shape and never the content.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text as sqltext

from .. import ledger
from ..db.session import Principal, TenantSession
from ..errors import invalid_action, not_found
from .approval_record import record_decision
from .deps import get_principal, get_scoped, requires

router = APIRouter(prefix="/helix/api/v1", tags=["ontology"])

#: The columns a steward may author. `state`, `approved_by`, `approved_at` are
#: deliberately absent: a caller that could set its own state could activate a
#: profile without approval, which is the one thing the table's CHECK exists to
#: prevent.
_AUTHORABLE = (
    "domain", "subdomain", "purpose", "scope",
    "intended_decisions", "stakeholders", "reference_standards",
    "allowed_predicates", "naming_conventions", "identity_rules",
    "associative_policy", "default_language", "locales", "privacy_policy",
)

#: Which of those are stored as jsonb and must be serialised.
_JSON_FIELDS = {
    "intended_decisions", "stakeholders", "reference_standards",
    "allowed_predicates", "naming_conventions", "identity_rules",
    "locales", "privacy_policy",
}


class ProfileBody(BaseModel):
    """A draft profile. Every field optional — this is authored incrementally.

    Types mirror `ontology.OntologyProfile` exactly, because a shape that
    diverges from what the reader hydrates is a field that round-trips through
    the API and is then ignored by the engine.
    """

    domain: str | None = None
    subdomain: str | None = None
    purpose: str | None = None
    scope: str | None = None
    intended_decisions: list[dict[str, Any]] | None = None
    stakeholders: list[Any] | None = None
    reference_standards: list[dict[str, Any]] | None = None
    #: A SUBSET of the tenant's own edge-type registry. Validated against it on
    #: write, because a predicate that does not exist would narrow the engine to
    #: nothing and present as "the model proposed no relationships".
    allowed_predicates: list[str] | None = None
    naming_conventions: dict[str, Any] | None = None
    identity_rules: list[dict[str, Any]] | None = None
    associative_policy: str | None = Field(default=None, pattern="^(auto|manual|off)$")
    default_language: str | None = None
    locales: list[str] | None = None
    privacy_policy: dict[str, Any] | None = None


def _lake_of(scoped: TenantSession, product_id: uuid.UUID) -> uuid.UUID:
    # `helix_context_products`, the name the rest of the API uses
    # (`product_routes.py:326` is the same statement). There is no
    # `helix_products`.
    row = scoped.session.execute(
        sqltext("SELECT lake_id FROM helix_context_products WHERE id = :p"),
        {"p": product_id},
    ).first()
    if row is None:
        raise not_found(message="No such context product.")
    return row.lake_id


def _row(scoped: TenantSession, *, lake_id: uuid.UUID, product_id: uuid.UUID,
         state: str | None = None):
    """This product's OWN profile row — never the lake's.

    `product_id = :p`, not the overlay predicate. Authoring must not silently
    edit the lake-shared profile just because this product has no profile of its
    own; that would let a steward change what every other product proposes.
    """
    clause = " AND state = :state" if state else ""
    return scoped.session.execute(
        sqltext(
            "SELECT * FROM helix_ontology_profiles "
            " WHERE org_id = helix_current_org() AND lake_id = :l "
            f"   AND product_id = :p{clause} "
            " ORDER BY created_at DESC LIMIT 1"
        ),
        {"l": lake_id, "p": product_id, **({"state": state} if state else {})},
    ).first()


def _as_dict(row) -> dict[str, Any]:
    if row is None:
        return {}
    out = {k: getattr(row, k, None) for k in _AUTHORABLE}
    out |= {
        "id": str(row.id),
        "state": row.state,
        "approved_at": row.approved_at.isoformat() if row.approved_at else None,
        "approved_by": str(row.approved_by) if row.approved_by else None,
    }
    return out


@router.get("/products/{product_id}/ontology/profile", tags=["ontology"])
def get_profile(
    product_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """This product's profile: its own draft, its own active, and what is in force.

    Three separate answers on purpose. `effective` is what the ENGINE will
    actually use, which may be the lake's shared profile — so a steward who has
    authored nothing still sees what is constraining their build, rather than an
    empty screen implying nothing is.
    """
    from ..ontology import active_profile  # noqa: PLC0415

    lake_id = _lake_of(scoped, product_id)
    effective = active_profile(scoped, lake_id=lake_id, product_id=product_id)
    own_active = _row(scoped, lake_id=lake_id, product_id=product_id, state="active")

    return {
        "product_id": str(product_id),
        "draft": _as_dict(_row(scoped, lake_id=lake_id, product_id=product_id,
                               state="draft")),
        "active": _as_dict(own_active),
        "effective": (
            {
                "id": str(effective.id),
                "domain": effective.domain,
                "allowed_predicates": effective.allowed_predicates,
                "associative_policy": effective.associative_policy,
                # Whose profile is actually in force. Without this a steward
                # cannot tell "my product's" from "the lake's" and will edit the
                # wrong one.
                "source": ("this product" if own_active is not None
                           and effective.id == own_active.id else "the lake"),
            }
            if effective is not None else None
        ),
        "note": (
            "A profile only constrains the build once it is ACTIVE, and it can "
            "only become active through approval. Until then the engine "
            "proposes from the full registry."
        ),
        # WHAT EACH FIELD ACTUALLY DOES, stated on the surface that accepts it.
        #
        # Six of these were stored, hydrated and read by nothing. That was
        # survivable while the table had no writer; it became a real honesty
        # problem the moment a steward could fill them in and watch them
        # persist. A field that is recorded and inert must SAY it is recorded
        # and inert, or the next person to look assumes it is policy.
        "effect": {
            "constrains_the_build": [
                "allowed_predicates",      # intersected with the registry
                "associative_policy",      # governs associative-class detection
                "naming_conventions",      # money vocabulary, opposing terms, titles
            ],
            "instructs_the_model": [
                "domain", "subdomain", "purpose", "scope",
                "intended_decisions", "reference_standards",
                "identity_rules", "privacy_policy",
                "default_language", "locales",
            ],
            "documentation_only": ["stakeholders"],
            "note": (
                "`constrains_the_build` fields are enforced deterministically. "
                "`instructs_the_model` fields are sent to the proposing passes "
                "as instructions — real, but advisory: a model may still "
                "propose something they discourage, and a steward reviews every "
                "proposal in Atlas either way. `documentation_only` fields are "
                "recorded and reach no decision."
            ),
        },
    }


@router.put(
    "/products/{product_id}/ontology/profile",
    tags=["ontology"],
    dependencies=[Depends(requires("profile.manage"))],
)
def put_profile(
    product_id: uuid.UUID,
    body: ProfileBody,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Create or update this product's DRAFT profile.

    Always a draft. A route that could write an active profile directly would
    make the approval optional in the one place it has teeth — the engine reads
    `state='active'` and nothing else.
    """
    lake_id = _lake_of(scoped, product_id)

    # PREDICATES ARE VALIDATED AGAINST THE TENANT'S OWN REGISTRY.
    #
    # `narrow_verbs` INTERSECTS, so a predicate that does not exist silently
    # narrows the engine — in the worst case to nothing — and the build then
    # reports "no relationships proposed", which reads as a modelling result
    # rather than a typo in a profile.
    if body.allowed_predicates:
        known = {
            r[0] for r in scoped.session.execute(
                sqltext("SELECT key FROM helix_edge_type_registry"
                    " WHERE org_id = helix_current_org()")
            ).all()
        }
        unknown = [p for p in body.allowed_predicates if p not in known]
        if unknown:
            raise invalid_action(
                message=f"Unknown predicate(s): {', '.join(sorted(unknown))}.",
                remediation="Use keys from this organisation's edge-type "
                            "registry, or register the predicate first.",
                details={"known": sorted(known)},
            )

    supplied = {k: v for k, v in body.model_dump().items() if v is not None}
    existing = _row(scoped, lake_id=lake_id, product_id=product_id, state="draft")

    if existing is not None:
        if not supplied:
            return {"id": str(existing.id), "state": "draft", "changed": []}
        sets = ", ".join(f"{k} = :{k}" for k in supplied)
        params = {
            k: (json.dumps(v) if k in _JSON_FIELDS else v) for k, v in supplied.items()
        }
        scoped.session.execute(
            sqltext(
                f"UPDATE helix_ontology_profiles SET {sets}, updated_at = now() "
                " WHERE org_id = helix_current_org() AND id = :id"
            ),
            {**params, "id": existing.id},
        )
        profile_id = existing.id
    else:
        profile_id = uuid.uuid4()
        cols = list(supplied)
        scoped.session.execute(
            sqltext(
                "INSERT INTO helix_ontology_profiles "
                "  (id, org_id, lake_id, product_id, state, created_by"
                + ("".join(f", {c}" for c in cols))
                + ") VALUES (:id, helix_current_org(), :lake, :prod, 'draft', :by"
                + ("".join(f", :{c}" for c in cols))
                + ")"
            ),
            {
                "id": profile_id, "lake": lake_id, "prod": product_id,
                "by": principal.user_id,
                **{k: (json.dumps(v) if k in _JSON_FIELDS else v)
                   for k, v in supplied.items()},
            },
        )

    ledger.write(
        scoped,
        event_type="ontology.profile.drafted",
        actor=ledger.Actor(actor_type="user", actor_id=str(principal.user_id)),
        subject_kind="product",
        subject_id=product_id,
        lake_id=lake_id,
        payload={"profile_id": str(profile_id), "fields": sorted(supplied)},
    )
    return {
        "id": str(profile_id),
        "state": "draft",
        "changed": sorted(supplied),
        "note": "Saved as a draft. It does not constrain the build until it is "
                "activated.",
    }


@router.post(
    "/products/{product_id}/ontology/profile:activate",
    tags=["ontology"],
    dependencies=[Depends(requires("profile.manage"))],
)
def activate_profile(
    product_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Approve this product's draft and put it in force.

    Supersedes the previously active profile in the same layer, because the
    table permits exactly one — `uq_helix_ontology_profiles_active` is a partial
    unique index on `(org_id, lake_id, product_id) WHERE state = 'active'`, so
    activating without superseding would raise a constraint violation rather
    than a useful message.
    """
    lake_id = _lake_of(scoped, product_id)
    draft = _row(scoped, lake_id=lake_id, product_id=product_id, state="draft")
    if draft is None:
        raise not_found(
            message="This product has no draft profile to activate.",
            remediation="Save a profile first.",
        )

    # SUPERSEDE FIRST, then activate — the reverse order trips the partial
    # unique index inside the same statement batch.
    superseded = scoped.session.execute(
        sqltext(
            "UPDATE helix_ontology_profiles SET state = 'superseded', updated_at = now() "
            " WHERE org_id = helix_current_org() AND lake_id = :l "
            "   AND product_id = :p AND state = 'active' "
            " RETURNING id"
        ),
        {"l": lake_id, "p": product_id},
    ).first()

    scoped.session.execute(
        sqltext(
            "UPDATE helix_ontology_profiles "
            "   SET state = 'active', approved_by = :by, approved_at = now(), "
            "       updated_at = now() "
            " WHERE org_id = helix_current_org() AND id = :id"
        ),
        {"by": principal.user_id, "id": draft.id},
    )

    # THE ONE RECORD -- Part 6.3, Phase D. The profile row keeps `approved_by`;
    # this is the surface-independent copy the inbox and an access review read.
    #
    # A profile has no separate maker: the steward who authored the draft is
    # named on it as `created_by` where that column exists, and activating your
    # own draft is the ordinary case for this surface rather than an override.
    # The recorder therefore stands the reviewer in when there is no maker, and
    # the row reads as a self-approval -- which is what it is.
    record_decision(
        scoped,
        subject_type="ontology_profile",
        subject_id=draft.id,
        requested_by=getattr(draft, "created_by", None),
        reviewed_by=principal.user_id,
        self_approved=False,
        justification="ontology profile activated",
    )

    ledger.write(
        scoped,
        event_type="ontology.profile.activated",
        actor=ledger.Actor(actor_type="user", actor_id=str(principal.user_id)),
        subject_kind="product",
        subject_id=product_id,
        lake_id=lake_id,
        payload={"profile_id": str(draft.id),
                 "superseded": str(superseded.id) if superseded else None},
    )
    return {
        "id": str(draft.id),
        "state": "active",
        "superseded": str(superseded.id) if superseded else None,
        "note": (
            "In force from the next build. It narrows what the engine may "
            "propose; it never widens it — a profile cannot authorise a "
            "predicate the registry does not have."
        ),
    }

"""Reading the governed profile, and the defaults it overrides.

**The profile carries no domain knowledge and this module supplies none.** Every
value here is either what a steward wrote or what the engine already did. The
point of the table is not to gather new information — the frontend grows no
inputs and the build asks nothing — but to let one product override a decision
the platform is currently making silently and identically for everybody.

So `active_profile` returning `None` is the normal case, and every consumer must
behave exactly as it did before when it does. A profile that changes nothing
until somebody writes one is the only version of this that can ship without
asking a user for anything.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession


@dataclass
class OntologyProfile:
    """One layer's requirements specification, as the engine consumes it."""

    id: uuid.UUID
    domain: str | None = None
    subdomain: str | None = None
    purpose: str | None = None
    scope: str | None = None
    intended_decisions: list[dict[str, Any]] = field(default_factory=list)
    stakeholders: list[Any] = field(default_factory=list)
    reference_standards: list[dict[str, Any]] = field(default_factory=list)
    allowed_predicates: list[str] = field(default_factory=list)
    naming_conventions: dict[str, Any] = field(default_factory=dict)
    identity_rules: list[dict[str, Any]] = field(default_factory=list)
    associative_policy: str = "auto"
    default_language: str = "en"
    locales: list[str] = field(default_factory=list)
    privacy_policy: dict[str, Any] = field(default_factory=dict)

    def narrow_verbs(self, registry_verbs: list[str]) -> list[str]:
        """Intersect the registry's legal verbs with what this product allows.

        An EMPTY `allowed_predicates` means "everything the registry permits",
        which is today's behaviour — not "nothing". Reading an unset list as a
        prohibition would make writing a profile at all silently mute the
        engine, and the failure would look like a model that stopped proposing
        relationships.

        Intersected, never substituted: a profile cannot authorise a verb the
        registry forbids between two node types. The type system stays the
        floor; the profile can only be stricter.
        """
        if not self.allowed_predicates:
            return registry_verbs
        allowed = {str(p).strip() for p in self.allowed_predicates if str(p).strip()}
        # The registry hands back "key — description" strings; match on the key.
        return [v for v in registry_verbs if v.split(" — ")[0] in allowed]

    def as_prompt(self) -> str:
        """The profile as instruction text, or empty when nothing was authored.

        Only the fields a steward actually filled. A prompt containing
        `Domain: None` teaches the model that the domain is unknown, which is
        worse than not raising the subject.
        """
        parts: list[str] = []
        if self.domain:
            parts.append(f"Domain: {self.domain}"
                         + (f" / {self.subdomain}" if self.subdomain else ""))
        if self.purpose:
            parts.append(f"Purpose: {self.purpose}")
        if self.scope:
            parts.append(f"In scope: {self.scope}")
        for d in self.intended_decisions[:6]:
            q = d.get("decision") if isinstance(d, dict) else d
            if q:
                parts.append(f"Must support the decision: {q}")
        for s in self.reference_standards[:4]:
            n = s.get("name") if isinstance(s, dict) else s
            if n:
                parts.append(f"Follow the vocabulary of: {n}")
        conv = self.naming_conventions or {}
        if conv.get("singular_titles"):
            parts.append("Name entities in the singular.")
        if conv.get("expand_acronyms"):
            parts.append("Expand acronyms in titles; keep the acronym as an alias.")

        # ---- FIELDS THAT WERE STORED AND READ BY NOTHING ------------------ #
        #
        # `identity_rules`, `privacy_policy`, `default_language` and `locales`
        # were hydrated here and referenced nowhere else in `app/`. A steward
        # could author all four, activate the profile, and none of it reached a
        # single decision — which became worse once they were authorable through
        # an API, because then the belief that they applied was reasonable.
        #
        # They join the SAME channel `domain`, `purpose` and `intended_decisions`
        # already use: instruction text the proposing passes receive. That is a
        # real effect, and it is deliberately not overstated — the model is
        # INSTRUCTED by these, not constrained by them. A hard constraint would
        # need a deterministic gate, and inventing one that half-works is how a
        # policy field comes to be trusted further than it deserves.
        if self.default_language and self.default_language.lower() not in ("en", "en-us"):
            parts.append(
                f"Write every name and definition in {self.default_language}."
            )
        if self.locales:
            parts.append(
                "Data may carry these locales, so read formats and spellings "
                f"accordingly: {', '.join(str(x) for x in self.locales[:6])}."
            )
        for rule in (self.identity_rules or [])[:6]:
            # A rule is `{"entity": ..., "identified_by": [...]}` or free text.
            if isinstance(rule, dict):
                ent = rule.get("entity") or rule.get("concept")
                by = rule.get("identified_by") or rule.get("keys") or []
                if ent and by:
                    parts.append(
                        f"One {ent} is identified by "
                        f"{', '.join(str(k) for k in by)} — treat two rows "
                        f"agreeing on those as the same {ent}."
                    )
                    continue
            if isinstance(rule, str) and rule.strip():
                parts.append(f"Identity rule: {rule.strip()}")

        privacy = self.privacy_policy or {}
        if privacy.get("never_propose"):
            parts.append(
                "Do NOT propose concepts or attributes for: "
                + ", ".join(str(x) for x in privacy["never_propose"][:8])
                + ". If the schema evidences them, leave them unmodelled."
            )
        if privacy.get("note"):
            parts.append(f"Privacy constraint: {privacy['note']}")

        return "\n".join(parts)


def active_profile(
    scoped: "TenantSession", *, lake_id: uuid.UUID, product_id: uuid.UUID | None
) -> OntologyProfile | None:
    """The approved profile for this layer, or the lake's, or None.

    Overlay, like everything else: a product uses its own approved profile if it
    has one, otherwise the lake's shared one, otherwise nothing. `state='active'`
    rather than merely present, because an unapproved profile constraining what
    the engine proposes would make the review optional in the one place it has
    teeth.
    """
    row = scoped.session.execute(
        sqltext(
            """
            SELECT id, domain, subdomain, purpose, scope, intended_decisions,
                   stakeholders, reference_standards, allowed_predicates,
                   naming_conventions, identity_rules, associative_policy,
                   default_language, locales, privacy_policy
              FROM helix_ontology_profiles
             WHERE org_id = :org AND lake_id = :lake AND state = 'active'
               AND (product_id IS NULL OR product_id = :pid)
             -- The product's own first; the lake's shared one as the fallback.
             ORDER BY (product_id IS NULL)
             LIMIT 1
            """
        ),
        {"org": scoped.org_id, "lake": lake_id, "pid": product_id},
    ).first()

    if row is None:
        return None

    return OntologyProfile(
        id=row.id,
        domain=row.domain, subdomain=row.subdomain,
        purpose=row.purpose, scope=row.scope,
        intended_decisions=list(row.intended_decisions or []),
        stakeholders=list(row.stakeholders or []),
        reference_standards=list(row.reference_standards or []),
        allowed_predicates=list(row.allowed_predicates or []),
        naming_conventions=dict(row.naming_conventions or {}),
        identity_rules=list(row.identity_rules or []),
        associative_policy=row.associative_policy or "auto",
        default_language=row.default_language or "en",
        locales=list(row.locales or []),
        privacy_policy=dict(row.privacy_policy or {}),
    )

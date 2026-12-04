"""The typed error envelope.

**Every denial is typed, and every empty state is designed.** No bare 403, no
500, no spinner that never resolves. A caller must be able to tell *what* was
refused, *why*, and *what to do next* without reading our logs::

    { "error": { "code": "autopilot.plan.stale",
                 "message": "The plan was revised after you opened it.",
                 "reason_code": "PLAN_SUPERSEDED",
                 "remediation": "Reload the plan to see version 3.",
                 "correlation_id": "...", "ledger_id": null } }

Two status choices here are deliberate and look wrong at first glance:

* **A Consumer asking for a lake they cannot see gets ``404``, not ``403``.**
  Existence does not leak — the same rule the product picker follows, where an
  unentitled product is *omitted*, never greyed out. A 403 confirms the resource
  is real, which is exactly the fact being protected.

* **A missing tenant context is a ``500``, not a ``403``.** It is a bug in us,
  not a decision about the caller, and dressing it as an authorization failure
  sends whoever debugs it looking in the wrong place.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class HelixError(Exception):
    """The base of every typed refusal."""

    code: str
    message: str
    status: int = 400
    reason_code: str | None = None
    remediation: str | None = None
    correlation_id: str | None = None
    ledger_id: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def __str__(self) -> str:  # pragma: no cover - trivial
        return f"{self.code}: {self.message}"

    def to_envelope(self) -> dict[str, Any]:
        body: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "reason_code": self.reason_code,
            "remediation": self.remediation,
            "correlation_id": self.correlation_id,
            "ledger_id": self.ledger_id,
        }
        if self.details:
            body["details"] = self.details
        return {"error": body}


def _err(code: str, status: int, message: str, remediation: str | None = None,
         reason_code: str | None = None):
    """Build a factory for one typed error, so call sites stay one line."""

    def make(**kw: Any) -> HelixError:
        details = kw.pop("details", {}) or {}
        return HelixError(
            code=code,
            status=status,
            message=kw.pop("message", None) or message,
            reason_code=kw.pop("reason_code", None) or reason_code or code.upper().replace(".", "_"),
            remediation=kw.pop("remediation", None) or remediation,
            details={**details, **kw},
        )

    return make


# --------------------------------------------------------------------------- #
#  Identity — the three refusals that are not ordinary permission failures
# --------------------------------------------------------------------------- #

#: The all-zeros principal AgentCore mints for `root`. An identity with no row
#: in the person directory cannot be dual-attributed, so it cannot act through a
#: delegate at all. This is a hard refusal, not a permission check.
synthetic_principal = _err(
    "identity.synthetic_principal", 403,
    "A synthetic superuser principal cannot act through the Autopilot.",
    "Sign in as a named user. Every Autopilot act must name the human it acted for.",
)

#: A service account reaching an interactive surface. Machines do not brief.
not_interactive = _err(
    "identity.not_interactive", 403,
    "This identity is not interactive.",
    "Service accounts consume products through the Gateway, not the Autopilot.",
)

#: Existence does not leak.
not_found = _err(
    "resource.not_found", 404,
    "Not found.",
    "Check the identifier, or request access from the workspace admin.",
)

capability_denied = _err(
    "capability.denied", 403,
    "The acting principal lacks the capability this action requires.",
    "Request the capability from a workspace admin.",
)

#: You hold the capability; you do not hold THIS asset.
#:
#: A SECOND AXIS, and the reason it needs its own code. `capability.denied`
#: means "your role cannot do this at all" and is fixed by a workspace admin
#: granting something. This means "your role can do this, on your own work" —
#: nothing about the caller's role is wrong, and asking for more capability
#: would not help. Collapsing the two would send people to an admin who has
#: nothing to give them.
#:
#: 403 rather than 404: the asset is one the caller can already SEE. Hiding it
#: after listing it would be the confirmation-by-omission problem in reverse.
not_your_asset = _err(
    "capability.not_owner", 403,
    "This belongs to someone else.",
    "You may edit the lakes and products you own. Ask the owner to make the "
    "change, or to hand the asset over.",
)

#: Signed in at the platform, but holding no Helix binding anywhere.
#:
#: A DISTINCT CODE, AND THAT IS THE ENTIRE POINT. This case used to fall
#: through as 401 `identity.no_session` -- the same answer as "you are not
#: signed in" -- so the SPA cleared the session and redirected to sign-in. The
#: person signed in again, arrived with a perfectly valid token, got the same
#: 401, and bounced again: an infinite loop that looks like broken
#: authentication and is actually correct authorisation with no way to say so.
#:
#: 403, not 401: re-authenticating cannot fix it. Somebody has to put them in
#: an organisation, which is an operator's act and not theirs.
no_product_access = _err(
    "identity.no_product_access", 403,
    "You are signed in, but you have no access to Context Helix yet.",
    "Access here comes from a role binding at an organisation. Ask a platform "
    "operator or a workspace administrator to add you to one -- signing in "
    "again will not change it.",
)

tenant_context_missing = _err(
    "internal.tenant_context_missing", 500,
    "No tenant context was established for this operation.",
    "This is a defect in Helix, not a permission problem. Include the "
    "correlation id when reporting it.",
)


# --------------------------------------------------------------------------- #
#  Graph and ontology
# --------------------------------------------------------------------------- #
edge_type_unregistered = _err(
    "graph.edge_type.unregistered", 422,
    "That edge type is not registered.",
    "Register the type through the approval engine, or use one of the valid "
    "types listed in details.valid_types.",
)

edge_direction_invalid = _err(
    "graph.edge.direction_invalid", 422,
    "That relationship is not permitted in this direction.",
)

edge_crosses_product = _err(
    "graph.edge.crosses_product", 422,
    "An edge cannot cross a product boundary.",
    "A product may reference lake-shared concepts or its own, never another "
    "product's layer.",
)

sweep_refused = _err(
    "rules.sweep.refused", 422,
    "The sweep could not honestly run.",
    "Fix the rule's sweep binding — it is data, so this needs an edit, not a "
    "deploy.",
)

depth_cap_exceeded = _err(
    "graph.depth_cap_exceeded", 400,
    "Traversal depth is capped at 3 for retrieval.",
    "Use impacted_by() for blast radius, which is deliberately unbounded.",
)

type_registration_unapproved = _err(
    "graph.type.unapproved", 403,
    "Registering a type is an approved act.",
    "Raise an approval request; the approver will see how many existing "
    "concepts the change would invalidate before deciding.",
)

constraint_violated = _err(
    "graph.constraint_violated", 422,
    "The concept violates a constraint of its type.",
)


# --------------------------------------------------------------------------- #
#  Retrieval and the attestation gate
# --------------------------------------------------------------------------- #

#: The invariant refusing to degrade. If the mandatory constraint set alone
#: exceeds the budget we refuse rather than trim: a failed answer is
#: recoverable, a confidently ungoverned one is not.
context_budget_exceeded = _err(
    "retrieval.context_budget_exceeded_by_mandatory_constraints", 422,
    "The governing rules and Skills attached to this question exceed the "
    "context budget on their own.",
    "Raise the lake's token budget, or split the question. Helix will not "
    "answer by dropping a governing rule.",
)

conflicting_temporal_coordinate = _err(
    "retrieval.conflicting_temporal_coordinate", 400,
    "A pinned product version and an explicit recorded_at cannot both be given.",
    "Drop recorded_at: the version's pin already fixes the record-time coordinate.",
)

#: The display gate. Never a fallback number, never a hedge.
attestation_failed = _err(
    "attest.refused", 422,
    "This value could not be shown: attestation failed.",
    "The sanctioned computation and the query that ran do not match. The value "
    "is withheld rather than displayed with a caveat.",
)

attestation_stale = _err(
    "attest.stale", 422,
    "The concept behind this value is past its stale_after date.",
    "Re-verify the concept, or lower the lake's staleness policy to warn "
    "(not permitted for confidential or pii concepts without approval).",
)

computation_ambiguous = _err(
    "attest.computation_ambiguous", 422,
    "A computation may be inline or at a path, never both.",
    "Remove one: which of the two is sanctioned would otherwise be a guess.",
)

computation_unavailable = _err(
    "attest.computation_unavailable", 409,
    "This computation was detached when its concept was deprecated.",
    "A deprecated definition must not keep producing attestable numbers.",
)


# --------------------------------------------------------------------------- #
#  Atlas
# --------------------------------------------------------------------------- #
requires_proposal = _err(
    "atlas.requires_proposal", 409,
    "This concept is load-bearing for a live Prod version, so the edit rides a "
    "proposal.",
    "Create a change proposal. The edit does not change what Prod serves — the "
    "next promotion does — so reviewing it now, while the diff is one concept, "
    "beats discovering it at release.",
)

self_approval_refused = _err(
    "atlas.self_approval_refused", 403,
    "You cannot approve your own proposal.",
    "A second reviewer must approve. Maker is never checker.",
)

self_verification_refused = _err(
    "atlas.self_verification_refused", 403,
    "You cannot verify a change you authored.",
)

stale_preview = _err(
    "atlas.bulk.stale_preview", 409,
    "This preview is more than ten minutes old and the selection has changed.",
    "Regenerate the preview. A bulk operation is exactly where a wrong filter "
    "does the most damage.",
)

four_eyes_immutable = _err(
    "atlas.four_eyes_immutable", 403,
    "requires_four_eyes is set at creation and cannot be changed.",
)


# --------------------------------------------------------------------------- #
#  Autopilot
# --------------------------------------------------------------------------- #
thread_exists = _err(
    "autopilot.thread.exists", 409,
    "A live thread already exists for this lake.",
    "Open the existing thread, or archive it first.",
)

brief_no_sources = _err(
    "autopilot.brief.no_sources", 422,
    "This lake has no bound connection, so the Autopilot cannot ask informed "
    "questions about it.",
    "Connect a source first. Clarifying questions without a discovered schema "
    "are what make an Autopilot feel like a chatbot.",
)

retained_by_privilege = _err(
    "delete.retained_by_privilege", 409,
    "Some of what this object holds cannot be deleted, by design.",
    "Concepts and their revisions are retained by GRANT rather than by "
    "convention — the application role has no DELETE on them, so retention "
    "cannot be undone by a careless statement. Retire the concepts first, or "
    "keep the object and stop publishing from it.",
)

sources_unchosen = _err(
    "compile.sources.unchosen", 422,
    "This scope has not chosen any sources, so there is nothing to compile.",
    "Open the lake or product overview and pick from the sources your Catalogue "
    "offers. Approving a connector for a workspace does not bind it to a lake — "
    "compiling everything approved would make that distinction meaningless.",
)

brief_unsupported_media = _err(
    "autopilot.brief.unsupported_media", 422,
    "That file type is not supported.",
    "Accepted: .xlsx, .docx, .pdf, .csv, .txt.",
)

plan_stale = _err(
    "autopilot.plan.stale", 409,
    "The plan was revised after you opened it.",
    "Reload the plan to see the current version.",
)

plan_not_approved = _err(
    "autopilot.plan.not_approved", 409,
    "Execute was called on a plan that has not been approved.",
    "Approve the plan from the Compose tab. Approval is the ledger entry that "
    "makes the run attributable, so it cannot be skipped by executing directly.",
)

#: A plan drafted for one Context Product, executed as another.
#:
#: Its own typed code rather than `invalid_action`, which is
#: `reconciliation.invalid_action` and remediates with *"Choose map,
#: keep_distinct or park"* — nonsense from another subsystem for someone whose
#: actual problem is that they are compiling Product A's plan into Product B.
#:
#: The layer a plan was drafted against decides which concepts it writes, so
#: executing it elsewhere does not produce a wrong answer that a review would
#: catch; it silently writes the right answer into the wrong product.
plan_scope_mismatch = _err(
    "autopilot.plan.scope_mismatch", 409,
    "This plan was drafted for a different Context Product than the one being compiled.",
    "Draft a plan from the product you intend to build. A plan carries the "
    "layer it was approved against, and compiling it elsewhere would write "
    "that product's concepts into this one.",
)

plan_empty = _err(
    "autopilot.plan.empty", 422,
    "A plan with no items cannot be approved.",
    "Compiling nothing successfully is the worst available outcome, because it "
    "looks like a pass.",
)

checkpoint_unresolved = _err(
    "autopilot.checkpoint.unresolved", 409,
    "Unification cannot run while reconciliation proposals are unresolved.",
    "Settle or park each proposal. Nothing unresolved is ever guessed.",
)

approval_not_permitted = _err(
    "autopilot.approval.not_permitted", 403,
    "The Autopilot prepares; it never approves.",
    "A human must approve. Promotion is request-only, permanently.",
)


# --------------------------------------------------------------------------- #
#  Catalogue
# --------------------------------------------------------------------------- #
judge_carveout = _err(
    "catalogue.slot.judge_carveout", 403,
    "Mapping the eval.judge slot is carved out from the Creator role.",
    "A Reviewer or Workspace Admin who is not the requester must map it.",
)

judge_family_collision = _err(
    "catalogue.slot.judge_family_collision", 409,
    "The judge and answer slots resolve to the same model family.",
    "A model cannot mark its own homework. This is checked on fallbacks too, "
    "not only the primary — the fallback is exactly the path that runs when "
    "the primary is down.",
)

budget_exhausted = _err(
    "catalogue.budget.exhausted", 429,
    "The budget for this scope is exhausted.",
)


__all__ = ["HelixError"]


# --------------------------------------------------------------------------- #
#  Build path — creating a connection, a lake, a product
# --------------------------------------------------------------------------- #

#: A slug collides with something already in the tenant. Keys are load-bearing:
#: they appear in scope paths and git trees, so a duplicate is refused at
#: creation rather than silently suffixed into something nobody recognises.
key_taken = _err(
    "resource.key_taken", 409,
    "That key is already in use in this organisation.",
    "Choose a different name — the key is derived from it and must be unique.",
)

#: A connector kind the deployment does not have installed. Offering one in a
#: wizard that will fail at the test step is worse than not offering it.
connector_unknown = _err(
    "connector.unknown", 400,
    "No connector of that kind is registered in this deployment.",
    "GET /helix/api/v1/connectors lists what is actually available.",
)

#: There is no workspace to create into. This is a real state on a fresh
#: organisation, and it has a specific remedy rather than a generic 400.
workspace_absent = _err(
    "workspace.absent", 409,
    "This organisation has no workspace yet.",
    "Every organisation is given a default workspace when it is created, and "
    "platform migration 0025 backfilled the ones that predate that -- so this "
    "means neither ran. Create one with "
    "POST /platform/v1/orgs/{org_id}/workspaces.",
)

#: Discovery returned nothing. Reported as a WARNING on a 200, never as a
#: failure and never as "connected successfully" — an empty result almost
#: always means the technical user lacks metadata grants, not that the source
#: is empty, and the two must never be confused.
discovery_empty = _err(
    "connect.discovery_empty", 200,
    "The source was reachable but exposed no objects.",
    "Verify metadata grants for the technical user, then discover again.",
)


#: A mediation decision that is not one of the three the taxonomy allows.
#: The valid set is listed in details, because "invalid action" without it is a
#: refusal the caller cannot act on.
invalid_action = _err(
    "reconciliation.invalid_action", 400,
    "That is not a decision this conflict accepts.",
    "Choose map, keep_distinct or park. Park blocks nothing and guesses nothing.",
)


# --------------------------------------------------------------------------- #
#  Release path — imported last so `_err` is defined. One import path for callers.
# --------------------------------------------------------------------------- #
from .errors_release import (  # noqa: E402,F401
    advisory_unacknowledged,
    already_promoted,
    auth_method_unavailable,
    candidate_in_flight,
    dev_pack_absent,
    judge_carveout as judge_slot_carveout,
    not_a_candidate,
    no_grant,
    not_previously_served,
    session_expired,
    unknown_identity,
    readiness_blocked,
)


# --------------------------------------------------------------------------- #
#  Structured editors
# --------------------------------------------------------------------------- #

#: A preview may only read. Distinct from a generic 400 because the remediation
#: is specific and actionable: send the aggregate, not a statement.
preview_not_read_only = _err(
    "atlas.preview.not_read_only", 422,
    "A metric preview may only read.",
    "Send the aggregate expression alone — `avg(months_of_service)` — not a full "
    "SQL statement. The SELECT, the FROM and the LIMIT are supplied by the platform.",
)

#: A required field on the type's editor schema was left empty. Named per field
#: rather than as one blanket message, because "validation failed" on a form
#: with eleven inputs tells the author nothing.
editor_field_required = _err(
    "atlas.editor.field_required", 422,
    "A required field on this concept type was left empty.",
    "Complete the highlighted field. The type registry defines which fields a "
    "concept of this type must carry before it can be saved.",
)


#: An upload the platform will not store. Refused at the door with the reason
#: and the accepted set — a file accepted here and found unreadable three
#: screens later moves the bad news away from the person who could fix it.
upload_rejected = _err(
    "connect.upload_rejected", 422,
    "That upload could not be accepted.",
    "Check the file types and size caps shown on the upload panel.",
)

#: The evidence store refused the bytes. 503 and NOT 422: the approver attached
#: a perfectly good file and the object store is unreachable, so the one thing
#: they must not be told is to change the file. It fails the whole decision
#: rather than recording one whose proof was dropped — see `_put`.
evidence_not_stored = _err(
    "approval.evidence_not_stored", 503,
    "The decision was not recorded: its evidence could not be stored.",
    "Nothing was written. Try again, and raise it with your platform team if "
    "it persists — the attachment is fine, the evidence store is not.",
)


#: The platform is up; the database is not answering. A DISTINCT failure from
#: "the request failed inside the platform", because the remediation is
#: completely different — nobody should be restarting a healthy API because its
#: serverless database scaled to zero.
database_unreachable = _err(
    "infrastructure.database_unreachable", 503,
    "The platform could not reach its database.",
    "The API is running and answering; the database behind it is not. If this is a "
    "serverless Postgres it may have scaled to zero or exhausted its quota — check the "
    "provider's console. Nothing needs restarting here.",
)

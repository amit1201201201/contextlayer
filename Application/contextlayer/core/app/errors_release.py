"""Release-path errors, appended to the typed error table.

Kept in its own module so the release vocabulary is readable in one place — and
so a reader can see that the three refusals below are *different kinds of no*
rather than one error with three messages.
"""
from __future__ import annotations

from .errors import _err

#: Nothing has been compiled, so there is nothing to publish. Distinct from a
#: readiness failure: the pack does not exist rather than existing and failing.
dev_pack_absent = _err(
    "release.dev_pack_absent", 409,
    "This product has no compiled Dev pack.",
    "Compile the Dev pack first. Publishing without one would publish an empty product, "
    "which succeeds and serves nothing — the worst available outcome because it looks like a pass.",
)

#: A blocking check failed or could not run. Deliberately has NO acknowledgement
#: parameter anywhere in the contract: a blocking gate that can be waved through
#: is a suggestion, and teams learn within a week which gates are real.
readiness_blocked = _err(
    "release.readiness_blocked", 409,
    "A blocking readiness check did not pass.",
    "Fix what the checks report and compile again. Blocking checks cannot be acknowledged away. "
    "An ERRORED check means the check could not run — that is a platform fault, not a quality "
    "verdict, and it still blocks because an unknown is not a pass.",
)

#: Advisories CAN be accepted, but only deliberately and with a reason on the
#: record. Silent acceptance is how an advisory becomes decorative.
advisory_unacknowledged = _err(
    "release.advisory_unacknowledged", 409,
    "An advisory check has not been acknowledged.",
    "Acknowledge each advisory explicitly and give a reason. The reason is written verbatim to "
    "the ledger entry, so the decision is attributable months later.",
)


#: A candidate is already frozen and awaiting a decision. Refused rather than
#: superseded silently: two live candidates means nobody can say afterwards
#: which one a reviewer actually approved.
candidate_in_flight = _err(
    "release.candidate_in_flight", 409,
    "A Test candidate for this product is already awaiting a decision.",
    "Promote or discard the existing candidate first. Two live candidates make an approval ambiguous.",
)

#: Promotion attempted on something that is not a Test candidate.
not_a_candidate = _err(
    "release.not_a_candidate", 409,
    "Only a Test candidate can be promoted to Prod.",
    "Freeze a candidate from Dev first — that is the moment a version comes into existence.",
)

already_promoted = _err(
    "release.already_promoted", 409,
    "This version is already live.",
    "Freeze a new candidate to ship a change.",
)

#: Rollback target that has never served. Rolling back to something untested in
#: production is not a rollback; it is an unreviewed release wearing the word.
not_previously_served = _err(
    "release.not_previously_served", 409,
    "That version has never served production, so it is not a rollback target.",
    "Roll back only to a version that was previously promoted. Shipping something that never "
    "served is a release, and it goes through the release gate.",
)


#: Testing as a consumer who holds no grant against this product. Refused
#: rather than falling back to an unmasked read: silently answering as yourself
#: when you asked to be someone else is the one failure mode that makes a
#: testing instrument actively misleading.
no_grant = _err(
    "playground.no_grant", 404,
    "That consumer holds no live grant against this product.",
    "Issue a grant first, or choose a consumer that has one. Falling back to your own view would "
    "report a pass for a consumer who cannot actually read this.",
)


# --------------------------------------------------------------------------- #
#  Authentication
# --------------------------------------------------------------------------- #

#: A sign-in method this deployment does not offer. The available set is
#: returned, because "unavailable" without saying what IS available leaves the
#: caller guessing at a closed door.
auth_method_unavailable = _err(
    "auth.method_unavailable", 400,
    "That sign-in method is not available on this deployment.",
    "GET /helix/api/v1/auth/config reports which methods this deployment accepts.",
)

#: No such identity. In dev the configured set is listed; in production this
#: would deliberately say nothing, because a login endpoint that confirms which
#: emails exist is an account-enumeration oracle.
unknown_identity = _err(
    "auth.unknown_identity", 401,
    "No such identity on this deployment.",
    "Choose one of the configured development identities.",
)

session_expired = _err(
    "auth.session_expired", 401,
    "This session is no longer valid.",
    "Sign in again. Sessions are time-boxed on purpose — one that never expires is one nobody revisits.",
)


#: Repointing the evaluation judge, by someone who can also request a
#: promotion. Refused so a builder cannot quietly choose the model that grades
#: their own work — and refused on FALLBACKS too, since the fallback is exactly
#: what runs when the primary is unavailable.
judge_carveout = _err(
    "catalogue.slot.judge_carveout", 403,
    "The evaluation judge cannot be repointed by someone who can request a promotion.",
    "Ask a Domain or Super Admin to change this slot. The carve-out covers fallbacks as well as "
    "the primary, because the fallback is the path that runs when the primary is down.",
)

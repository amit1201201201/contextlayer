"""Create a person once, in both products. DECO-04 / Gate DECO-G2.

    USERS_CREATE_VIA_CONTROL_PLANE=false   AgentCore only (today, default)
    USERS_CREATE_VIA_CONTROL_PLANE=true    AgentCore AND the control plane

THE PROBLEM THIS SOLVES, in the plan's own example: Priya is created in
AgentCore. Helix has never heard of her, so somebody creates her again. Now
there are two Priyas, two role settings, and two places to revoke. In March she
moves to Risk, AgentCore is updated, Helix is not -- and she keeps Finance
access in a product nobody was looking at.

THE ENDPOINT DOES NOT CHANGE SHAPE. Same URL, same request body, same response.
The UI cannot tell the difference. That is deliberate: this is a writer flip,
not an API change.

IT DOES NOT FAIL USER CREATION, AND THAT IS THE LOAD-BEARING DECISION.

The DECO spec says the call is made "synchronously inside AgentCore's existing
transaction". Taken literally that makes the control plane a HARD DEPENDENCY of
creating a user in AgentCore: control plane down, nobody can be onboarded.
That would be a real availability regression in a live product, and it
contradicts the plan's own promise that AgentCore keeps working exactly as it
does today.

So the control plane is told AFTER AgentCore has committed, and a failure is
recorded rather than raised.

WHAT MAKES THAT SAFE RATHER THAN SLOPPY: the reconciliation query needs no
extra bookkeeping, because the projection column IS the record.

    SELECT id FROM agentcore_user WHERE platform_person_id IS NULL

Every user the control plane does not know about is exactly a user whose
`platform_person_id` was never filled in -- which is also precisely what the
backfill job selects. A failed sync and a not-yet-backfilled user are the same
state and are fixed by the same job. There is no outbox to drain and no second
source of truth about what synced.
"""

from __future__ import annotations

import os
from collections import Counter
from uuid import UUID

from loguru import logger

_counters: Counter[str] = Counter()

SYNCED = "agentcore_user_sync_ok"
FAILED = "agentcore_user_sync_failed"
SKIPPED = "agentcore_user_sync_skipped"


def user_sync_counters() -> dict[str, int]:
    return dict(_counters)


def reset_user_sync_counters() -> None:
    _counters.clear()


def create_via_control_plane_enabled() -> bool:
    """False unless deliberately turned on."""
    return os.getenv("USERS_CREATE_VIA_CONTROL_PLANE", "false").strip().lower() in {
        "1", "true", "yes", "on"}


def subject_for(email: str, entra_object_id: str | None) -> str:
    """HOW A PERSON IS KEYED. Policy, so it lives here and not in the transport.

    The IMMUTABLE Entra object id where AgentCore has one. Decision 010 keys on
    that rather than on an email precisely because addresses are reassignable:
    a leaver's mailbox recycled to a new joiner would otherwise merge two
    different humans into one person record.

    Where there is no oid -- a local account -- the email is used with an
    explicit `agentcore:` prefix, so the two kinds of subject can never collide
    and a later reconciliation can tell them apart.

    A separate function because it was originally computed inside the HTTP call
    below, which made the single most important rule in this module reachable
    only by making a network request. A test that mocked the transport could
    not see it at all.
    """
    return entra_object_id or f"agentcore:{email.strip().lower()}"


async def create_identity(org_id: UUID, *, email: str, display_name: str | None,
                          subject: str) -> UUID | None:
    """POST the person + principal to the control plane. Transport only."""
    from agentcore.services import http_client as _http

    base = os.getenv("PLATFORM_CONTROL_PLANE_URL", "http://localhost:8007")
    timeout = float(os.getenv("AUTHZ_CONTROL_PLANE_TIMEOUT", "2.0"))

    # THE SHARED CLIENT. `async with httpx.AsyncClient()` builds a whole
    # client per call -- 154.5 ms against the control plane on this
    # machine, of which about 3 ms was the request. See
    # agentcore/services/http_client.py.
    r = await _http.client().post(
        f"{base.rstrip('/')}/platform/v1/orgs/{org_id}/identities",
        timeout=timeout,
        json={"person": {"primary_idp_subject": subject,
                         "display_name": display_name,
                         "contact_email": email},
              "email": email,
              "display_name": display_name})
    r.raise_for_status()
    body = r.json()
    return UUID(body["person_id"]) if body.get("person_id") else None


async def sync_new_user(user) -> UUID | None:
    """Tell the control plane about a user AgentCore has just committed.

    Returns the platform person id when it worked, None otherwise. NEVER
    raises: a failure here must not undo a user who already exists.
    """
    if not create_via_control_plane_enabled():
        return None
    if getattr(user, "platform_person_id", None):
        # Already a person (POST /users/ makes one in its own transaction since usr0001): telling the control
        # plane again would key a SECOND person on `agentcore:<email>` for the same human.
        _counters[SKIPPED] += 1
        return user.platform_person_id

    org_id = getattr(user, "org_id", None)
    email = getattr(user, "email", None) or getattr(user, "username", None)
    if not org_id or not email:
        # No org yet means nothing to create the person under. Counted rather
        # than ignored, because a persistently rising SKIPPED means the
        # backfill that fills org_id has not run.
        _counters[SKIPPED] += 1
        return None

    try:
        person_id = await create_identity(
            org_id, email=email,
            display_name=getattr(user, "display_name", None),
            subject=subject_for(email, getattr(user, "entra_object_id", None)))
    except Exception as exc:  # noqa: BLE001 -- a user already exists; never undo it
        _counters[FAILED] += 1
        logger.warning(
            "Could not create {} in the control plane: {}: {}. The user exists "
            "in AgentCore and platform_person_id stays NULL, which is exactly "
            "what the reconciliation job selects.",
            email, type(exc).__name__, str(exc)[:160])
        return None

    _counters[SYNCED] += 1
    return person_id

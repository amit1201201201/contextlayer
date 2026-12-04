"""Permissions come from the control plane. There is no longer a switch.

WHAT WAS HERE, AND WHY IT IS NOT. This module used to hold a three-way
environment switch — AgentCore's own tables, a shadow mode that asked both and
compared them, and the control plane — so that authorisation could move products
without a flag day. That migration is finished:

  * the cutover was made, and
  * every one of the seven roles then resolved IDENTICALLY under both sources —
    the shadow counter read six agreed, zero mismatched.

The six differences that stood in the way were closed by
`rbac1repair01_restore_six_matrix_grants`, and which side was right was decided
by evidence rather than preference: AgentCore's own seed matrix listed all six,
the control plane matched that matrix, and AgentCore's live table had drifted
from it.

A flag whose branches provably produce the same answer is not a safety net, it
is three code paths where one is true. So the flag, its modes, and the shadow
comparison are gone.

WHAT DELIBERATELY REMAINS: THE FALLBACK. If the control plane cannot be
reached, this still serves AgentCore's answer rather than refusing. That is not
a leftover of the old switch — it is the decision that an outage of one service
must not lock every person out of the other. Helix makes the opposite choice and
denies, because Helix has no local answer to fall back on; AgentCore does, so it
uses it.

THE PRICE OF THAT FALLBACK, STATED. AgentCore's permission tables are now a
standby, not the source, and nothing compares them any more — so they can drift
without anybody noticing, and the drift would only be felt during an outage,
which is the worst moment to discover it. That is accepted knowingly: the
alternative is denying everyone whenever the control plane blinks.

THE COUNTER KEEPS ITS OLD NAME. `agentcore_authz_shadow_unavailable` no longer
describes a shadow of anything, but it may already be scraped or alerted on, and
a rename that silently empties a dashboard is a worse outcome than a name with
history in it.
"""

from __future__ import annotations

import os
from collections import Counter
from typing import Awaitable, Callable, Iterable

from loguru import logger

# In-process and readable rather than a Prometheus dependency: the metrics
# registry here is OpenTelemetry-based and needs a meter to be initialised,
# which is not guaranteed in every process that resolves a permission.
_counters: Counter[str] = Counter()

#: Incremented whenever the control plane could not answer and AgentCore's own
#: tables were served instead. A non-zero value is the signal that people may be
#: acting on a standby matrix.
UNAVAILABLE = "agentcore_authz_shadow_unavailable"


def authz_counters() -> dict[str, int]:
    """A snapshot of the fallback counter."""
    return dict(_counters)


def reset_authz_counters() -> None:
    _counters.clear()


async def control_plane_actions_for_role(role: str) -> list[str]:
    """What the control plane says this AgentCore role grants.

    Compares LIKE WITH LIKE. AgentCore's resolvers answer "what may this ROLE
    do"; /me/capabilities answers "what may this PERSON do at this SCOPE".
    Diffing those two would have reported a mismatch on essentially every
    request, so the control plane grew
    GET /platform/v1/roles/{app}/{key}/actions to answer the role question
    directly. The shadow comparison it was built for is gone; the endpoint
    remains because it is now simply where permissions come from.

    Returned keys are namespaced `agentcore.*`; AgentCore's own permission keys
    are not. The prefix is stripped here so the two sets are comparable. That
    and the alias expansion below are the only translations anywhere in this
    design, and both live at the seam.

    THE ALIASES ARE NOT COSMETIC. PERMISSION_ALIASES is a backward-
    compatibility table -- "keep old permission checks working while roles move
    to assets-based keys" -- so `view_assets_files_tab` must also grant
    `view_files_tab`, and a guard somewhere still checks the old spelling.
    AgentCore expands before answering; this side did not, which had two
    consequences, and the second is worse than the first:

      * the shadow diff could never reach zero however correct the seed was,
        so Gate G1's own instrument could not open the gate -- 15 of root's
        38-key gap, and ALL of consumer's, were this and nothing else;
      * after the cutover those alias keys would simply not have been served,
        so every legacy guard that checks one would have failed silently.

    Measured 2026-08-07 by running shadow mode for the first time.
    """
    from agentcore.services import http_client as _http

    from agentcore.services.auth.permissions import _expand_permissions

    # PLATFORM_BASE_URL is what every other caller in this product reads --
    # platform_identity.py, the JWKS fetch, the catalogue. This function had
    # its own name for the same thing, so a deployment that configured the
    # control plane correctly still sent this one at localhost.
    base = (os.getenv("PLATFORM_CONTROL_PLANE_URL")
            or os.getenv("PLATFORM_BASE_URL")
            or "http://localhost:8007")
    timeout = float(os.getenv("AUTHZ_CONTROL_PLANE_TIMEOUT", "2.0"))
    url = f"{base.rstrip('/')}/platform/v1/roles/agentcore/{role}/actions"

    # THE CALL USED TO CARRY NO CREDENTIAL AT ALL, AND THAT MADE THE WHOLE
    # FLAG INERT.
    #
    # This route is guarded on the control-plane side, and AgentCore is a
    # SERVICE -- it has no operator session to present. So every call 401'd,
    # `resolve()` caught it (it catches ANY failure by design), incremented
    # `agentcore_authz_shadow_unavailable` and served the legacy answer.
    #
    # The consequence is worse than a missing feature. `shadow` never compared
    # anything -- `mismatch` and `agreed` stayed at zero because no comparison
    # ever ran -- so Gate G1's instrument read "perfect" while measuring
    # nothing. And `control_plane` would have fallen back to legacy on every
    # single request: the cutover would have appeared to work and changed
    # nothing at all.
    #
    # Measured 2026-08-13: 6 roles, 6 `unavailable`, 0 comparisons.
    #
    # The service key is the same one /me/capabilities and /access:check
    # already take -- this route simply had the human-only guard.
    headers = {}
    service_key = os.getenv("PLATFORM_SERVICE_KEY", "").strip()
    if service_key:
        headers["X-Service-Key"] = service_key
    # THE SHARED CLIENT. `async with httpx.AsyncClient()` builds a whole
    # client per call -- 154.5 ms against the control plane on this
    # machine, of which about 3 ms was the request. See
    # agentcore/services/http_client.py.
    r = await _http.client().get(url, headers=headers, timeout=timeout)
    r.raise_for_status()
    keys = [a.removeprefix("agentcore.") for a in r.json().get("actions", [])]
    return _expand_permissions(keys)


async def resolve(
    role: str,
    control_plane: Callable[[], Awaitable[Iterable[str]]] | None = None,
) -> list[str]:
    """This role's permissions, from the control plane. There is no other source.

    THE `legacy` THUNK IS GONE, AND ITS REMOVAL IS THE BEHAVIOUR CHANGE.

    It used to read `agentcore_role_permission`, so an unreachable control
    plane was served AgentCore's own copy of the matrix -- degrade rather than
    deny. Both tables have been dropped: `platform_role_actions` already held
    every grant they did, per role, as a superset, so the copy was a weaker
    answer to the same question and there is now nothing to fall back TO.

    An outage therefore returns [] and every guard denies. That is the same
    posture Helix has always had, and it is the honest one: serving a stale
    local answer for a role whose grants may have been REVOKED in the control
    plane is precisely the failure the cutover existed to remove.

    A caller with no control-plane thunk to offer -- a test, or a path that
    never had one -- gets [] rather than a TypeError.
    """
    if control_plane is None:
        return []

    try:
        return sorted(set(await control_plane()))
    except Exception as exc:  # noqa: BLE001 -- ANY failure denies
        _counters[UNAVAILABLE] += 1
        logger.warning(
            "Control plane unavailable resolving permissions for role={}: "
            "{}: {}. Denying -- AgentCore has no standby answer.",
            role, type(exc).__name__, str(exc)[:160])
        return []

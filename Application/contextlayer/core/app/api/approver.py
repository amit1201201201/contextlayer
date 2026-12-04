"""Who must decide this? The approver for a scope, from the control plane.

HELIX-RBAC-PLAN.md PART 6.4, PHASE B. `helix_approval_request.request_to` names
the approver when the request is MADE, which is the whole reason that table
exists -- Helix could previously answer "what did I approve" but never "what
awaits my decision". This module answers the question that fills the column.

THE RULE, and it is AgentCore's, not a new one:

    the WORKSPACE ADMIN of the scope the change sits in,
    falling back to the ORG's SUPER ADMIN when that workspace has none.

AgentCore reaches it through `services/auth/dept_admin.py` and
`services/auth/super_admin.py`. Helix cannot share that code -- different
service, different process -- but it must not re-derive the rules, because
each one below was learned from a defect rather than designed:

* EXACT SCOPE, NOT ANCESTRY. An org-level super admin inherits authority over
  every workspace, so an ancestry match would route every workspace's approvals
  to one person and bury the queue. The fallback is deliberate and ordered; it
  is not the same thing as matching a prefix.
* DETERMINISTIC. Two admins must not mean two answers on retry: the same
  request has to reach the same desk, or the queue splits and neither holder
  sees all of it.
* NONE IS AN ANSWER. A workspace mid-handover has no admin. Returning None lets
  the caller record an unassigned request -- which the inbox can show -- rather
  than refuse to record the request at all.
* THE ANSWER IS A BINDING, NEVER A COLUMN. This is the mistake that made a
  department's admin invisible to the console: the fact was written where one
  product could read it and the control plane could not.

WHY HTTP AND NOT SQL. `helix_app_rw` has no privilege on
`platform_role_bindings`, `platform_principals` or `platform_org_units` -- none
at all, deliberately, and the same is true of `agentcore_app`. The control
plane exposes `GET /platform/v1/orgs/{org}/bindings`, which takes the service
key Helix already presents for `/me/capabilities`.
"""

from __future__ import annotations

import logging
import os
from uuid import UUID

import httpx

log = logging.getLogger("helix.api.approver")

#: The approver tier, in the order an approval should be offered to it.
#: `reviewer` is deliberately NOT here: a reviewer judges the content of a
#: proposal, but running a workspace -- and being the default desk for its
#: approvals -- is the admin's job. A reviewer still APPROVES; they are just
#: not the automatic addressee. Part 6.2.
_ROUTING_ORDER = ("workspace_admin", "super_admin")

#: Reuses the module client in `deps` rather than building one per call: a
#: fresh `httpx.Client` measured 154.5 ms against the control plane on this
#: machine, of which about 3 ms was the request.
def _client() -> httpx.Client:
    from .deps import _http

    return _http


def _settings():
    from ..config import get_settings

    return get_settings()


def _base_url() -> str:
    """The control plane's origin, from SETTINGS -- not from os.getenv.

    `.env` is loaded by pydantic settings, NOT into `os.environ`, so an
    `os.getenv` here returns empty on a correctly configured deployment and the
    call falls back to localhost with no credential. That is exactly how this
    surfaced: the admin page rendered "no_credential" while
    `HELIX_PLATFORM_SERVICE_KEY` was set in `.env` the whole time.
    """
    base = (_settings().platform_base_url or "http://127.0.0.1:8007").rstrip("/")
    if base.endswith("/platform/v1"):
        base = base[: -len("/platform/v1")]
    return base


def _service_key() -> str:
    return (_settings().platform_service_key or "").strip()


def _holders(org_id: UUID | str, role: str, scope_path: str) -> list[dict]:
    """Principals holding `role` AT `scope_path`. Exact scope; never ancestry."""
    url = f"{_base_url()}/platform/v1/orgs/{org_id}/bindings"
    headers = {"X-Platform-Contract-Version": "1"}
    key = _service_key()
    if key:
        headers["X-Service-Key"] = key

    res = _client().get(
        url, headers=headers,
        params={"app": "helix", "role": role, "scope_path": scope_path},
        timeout=float(os.getenv("HELIX_APPROVER_TIMEOUT", "2.0")),
    )
    res.raise_for_status()
    return list(res.json().get("holders", []))


def resolve_approver(
    org_id: UUID | str,
    scope_path: str | None,
    *,
    exclude_principal_id: UUID | str | None = None,
) -> UUID | None:
    """The principal who should decide a change at `scope_path`, or None.

    `exclude_principal_id` keeps a request from being addressed to the person
    who raised it. It is a parameter rather than the caller's job to filter
    afterwards: excluding after the fact turns "there was a second admin" into
    None, and the request then looks unassignable when it was not.

    Returns a PRINCIPAL id, which is what `platform_role_bindings.subject_id`
    holds and what the control plane's own screens use. Helix stores principal
    ids on approvals, so unlike AgentCore there is no translation back to a
    product user.
    """
    if not org_id or not scope_path:
        # No scope means the change has not been placed in the tree yet. Not an
        # error -- an unprojected workspace is a real state -- and not
        # something to guess an approver for.
        return None

    excluded = str(exclude_principal_id) if exclude_principal_id else None

    for role in _ROUTING_ORDER:
        # The org root is the parent of every workspace path: `org.acme.hr`
        # -> `org.acme`. The FALLBACK is a second exact query at a higher
        # scope, not a widening of the first -- see the module docstring.
        path = scope_path if role == "workspace_admin" else _org_root(scope_path)
        if not path:
            continue
        try:
            holders = _holders(org_id, role, path)
        except Exception as exc:  # noqa: BLE001 -- any failure is "unknown"
            log.warning(
                "Control plane unavailable resolving the %s of %s: %s: %s. "
                "The request will be recorded unassigned.",
                role, path, type(exc).__name__, str(exc)[:160])
            return None

        # Deterministic: the control plane returns holders ordered by grant
        # time; the first that is not the requester is the desk.
        for holder in holders:
            subject = holder.get("subject_id")
            if subject and subject != excluded:
                return UUID(subject)

    return None


def resolve_approvers(
    org_id: UUID | str,
    scope_path: str | None,
    *,
    exclude_principal_id: UUID | str | None = None,
) -> list[UUID]:
    """EVERYONE who could decide this, not just the desk it is addressed to.

    `resolve_approver` above answers a different question and both are needed.
    `helix_approval_request.request_to` names ONE person, deterministically,
    because a request addressed to everybody is a request nobody owns — and
    the queue's ordering, the inbox count and "what awaits MY decision" all
    rest on that column being singular.

    The QUEUE does not filter on it. `list_release_requests` shows a request to
    anybody whose scope covers it, so a Super Admin at `org.pwc` sees a request
    at `org.pwc.finance` in My Work — correctly, since they can decide it.

    THE BELL WAS USING THE SINGULAR ONE, and that is the defect this exists to
    close: a Creator submitted `product demo` v3, the Workspace Admin was
    notified, and the Super Admin who could equally have approved it saw
    "Nothing new" above a queue containing exactly that request. The screen and
    the notification disagreed about who needed telling.

    Same roles and the same scopes as `resolve_approver`, so the set is the one
    the queue itself would show — derived from one `_holders` call per role
    rather than a second idea of who an approver is.
    """
    if not org_id or not scope_path:
        return []

    excluded = str(exclude_principal_id) if exclude_principal_id else None
    out: list[UUID] = []
    seen: set[str] = set()

    for role in _ROUTING_ORDER:
        path = scope_path if role == "workspace_admin" else _org_root(scope_path)
        if not path:
            continue
        try:
            holders = _holders(org_id, role, path)
        except Exception as exc:  # noqa: BLE001 -- any failure is "unknown"
            # NOT a hard failure. This feeds a notification, and a bell nobody
            # rang is a smaller loss than a submission refused because the
            # control plane was slow. The request is still recorded and still
            # appears in everybody's queue.
            log.warning(
                "Control plane unavailable listing the %s of %s: %s: %s. "
                "Some approvers will not be notified.",
                role, path, type(exc).__name__, str(exc)[:160])
            continue

        for holder in holders:
            subject = holder.get("subject_id")
            if subject and subject != excluded and subject not in seen:
                seen.add(subject)
                out.append(UUID(subject))

    return out


def _org_root(scope_path: str) -> str | None:
    """`org.acme.hr` -> `org.acme`. The organisation's own node.

    Derived from the path rather than rebuilt from the organisation's name:
    the slug rules live in `org_slug_from_name` on the control plane, and a
    second copy here would drift the first time a name contained something the
    copy did not handle.
    """
    parts = [p for p in (scope_path or "").split(".") if p]
    return ".".join(parts[:2]) if len(parts) >= 2 else None

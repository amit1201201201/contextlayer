"""Is this organisation still there? (docs/agent-product-deletion-plan.md, phase U3)

Root deletes an organisation by setting `platform_organizations.status` to `soft_deleted` and restores it by setting it
back; nothing in Helix changes state. So every path that SERVES or WORKS for an organisation without a person in the
loop -- consumer tokens (issuing and every call), the job queue, the Pulse sweep, inbound webhooks -- asks here and
holds off while it is gone. Restoring it resumes exactly what was serving and queued before. Cached for 30 seconds.
"""
from __future__ import annotations

import time
import uuid

from sqlalchemy import text

GONE = "This organisation has been deleted."
LIVE_SQL = "('active', 'provisioning')"
_TTL = 30.0
_cache: dict[str, tuple[float, bool]] = {}


def org_is_active(session, org_id: uuid.UUID | str | None) -> bool:
    if not org_id:
        return True
    key = str(org_id)
    hit = _cache.get(key)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    status = session.execute(text("SELECT status FROM platform_organizations WHERE id = :o"), {"o": key}).scalar()
    active = status in (None, "active", "provisioning")
    _cache[key] = (time.monotonic() + _TTL, active)
    return active

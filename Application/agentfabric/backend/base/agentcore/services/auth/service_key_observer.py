"""What does the service API key ACTUALLY reach? DECO-10 / Gate DECO-G4.

`backend_service_api_key` resolves to a synthetic
`User(id=0000…, role="root", is_superuser=True)` -- a full administrator of the
product, minted from a static shared secret.

It was written for five region-gateway routes. But `_validate_service_api_key`
is called from the GENERIC `get_current_user` dependency (utils.py:144), not
from those five routes, so it works on every module that depends on
`get_current_user` -- roughly 40 of them. A long-lived shared secret with
administrator reach across 40 API modules, which also lands in access logs,
proxy logs and Referer headers wherever it is passed as a query parameter.

SCOPING IT CANNOT BE GUESSED. Grant too little and a release breaks in a way
that only shows up at release cadence; grant too much and nothing has been
fixed. So this module OBSERVES first: it records every (method, path_template)
the key actually reaches, changing no behaviour at all.

Gate G4 opens on ONE FULL TRAFFIC CYCLE -- seven days, not one, because the
release and package proxies are exercised per release rather than
continuously. A quiet week is not the same as a closed set.

`path_template` NOT `path`: the raw path carries ids, so recording it would
produce an unbounded set that never closes and can leak identifiers into a
log. FastAPI's route object gives the template.
"""

from __future__ import annotations

import threading
from collections import Counter

from loguru import logger

_lock = threading.Lock()
_uses: Counter[str] = Counter()

MAX_TRACKED = 500          # a bound, so an unrouted path cannot grow this forever


def record_service_key_use(request) -> None:
    """Record one use. Never raises -- observation must not break a request."""
    try:
        route = request.scope.get("route")
        template = getattr(route, "path", None) or "<unrouted>"
        key = f"{request.method} {template}"
        with _lock:
            if key not in _uses and len(_uses) >= MAX_TRACKED:
                # Do not silently stop counting: say so once per overflow.
                logger.warning(
                    "service-key observation is at its %d-entry bound; %s not "
                    "tracked. The observed set is no longer complete.",
                    MAX_TRACKED, key)
                return
            _uses[key] += 1
    except Exception as exc:  # noqa: BLE001
        logger.debug("service-key observation failed (ignored): {}", exc)


def service_key_observations() -> dict[str, int]:
    """The evidence Gate G4 opens on: the observed (method, template) set."""
    with _lock:
        return dict(_uses)


def reset_service_key_observations() -> None:
    with _lock:
        _uses.clear()

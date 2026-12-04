"""What the service API key is ALLOWED to reach. DECO-10 / Gate DECO-G4.

`backend_service_api_key` resolves to a synthetic
`User(id=0000..., role="root", is_superuser=True)` -- a full administrator of
the product, minted from one static shared secret. It is validated inside the
GENERIC `get_current_user` dependency, not on the handful of routes it was
written for, so until this module existed it authorised every route that
depends on `get_current_user`: 332 routes on this deployment.

THE SET IS DERIVED FROM THE ONLY CALLER, NOT SAMPLED. The observer alongside
this module records what the key reaches, but it counts in memory and resets
with the process, so a restart is indistinguishable from a quiet week -- and
"nothing was observed" would read as "nothing is needed", which is how a
release path exercised at release cadence gets locked out. So the allowlist is
read off `services/region-gateway`, which is the only sender of this key in the
repository, and every entry below names the function that sends it.

PREFIXES, NOT ROUTE TEMPLATES, because the gateway forwards arbitrary
sub-paths: `/api/regions/{code}/packages/{package_path:path}` becomes
`/api/packages/{whatever the caller asked for}`. An exact-template allowlist
would have to enumerate routes the gateway does not know about, and would break
the moment a new sub-path was added upstream. A prefix bounds the key to a
SUBTREE, which is the actual shape of the grant.

`/api/releases` is here and does not exist on this deployment -- the module is
not mounted. It stays because the gateway is written to call it, and an
allowlist entry for an absent route grants nothing; discovering the omission at
the next release would be the expensive way to learn this.
"""

from __future__ import annotations

#: (method, path prefix). A request matches when the method is equal and the
#: path is the prefix exactly, or continues past it at a path separator -- so
#: `/api/packages` matches `/api/packages` and `/api/packages/managed`, and
#: never `/api/packages-admin`.
ALLOWED_PREFIXES: tuple[tuple[str, str], ...] = (
    # proxy.check_health -- liveness probe for each spoke region.
    ("GET", "/health"),
    # main.proxy_dashboard -> /api/dashboard/sections/{section}
    ("GET", "/api/dashboard/sections"),
    # main.proxy_releases -> /api/releases[/{release_path}]
    ("GET", "/api/releases"),
    # main.proxy_release_create -> /api/releases/bump-with-document
    ("POST", "/api/releases/bump-with-document"),
    # main.proxy_packages_get -> /api/packages[/{package_path}]
    ("GET", "/api/packages"),
    # main.proxy_packages_post -> /api/packages/{package_path}
    ("POST", "/api/packages"),
)


def is_in_scope(method: str, path: str) -> bool:
    """May the service key act on this request?

    Compares the REQUEST path, not the route template: a template carries
    `{placeholders}` and would never match a real path.
    """
    method = (method or "").upper()
    path = path or ""
    # A trailing slash is the same resource; strip it so `/api/packages/` does
    # not fall outside a grant that `/api/packages` is inside.
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    for allowed_method, prefix in ALLOWED_PREFIXES:
        if method != allowed_method:
            continue
        if path == prefix or path.startswith(prefix + "/"):
            return True
    return False

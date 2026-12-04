"""Put bytes somewhere durable, get them back, prove they did not change.

The whole surface is `put`, `get`, `available` and `describe`. Everything else
here exists to make those four honest.

**Why content addressing.** The object key is `sha256(bytes)`, so:

* storing the same artefact twice costs one object, and a re-render that changed
  nothing cannot leave a second copy behind;
* a read is self-verifying — the digest of what came back must equal the key it
  was fetched by, and a mismatch is corruption that gets raised rather than
  served;
* the key carries no tenant-guessable structure, but the ROW does, and the row
  is the only way to reach it (see `_scoped_prefix`).

**Why not an SDK.** This moves opaque bytes to one endpoint with one credential.
SigV4 is about forty lines of `hmac` and `hashlib`, both standard library, and
the request itself is one `httpx.put`. An SDK would be a large dependency, a
credential-chain surprise (environment, profile, IMDS — none of which this
deployment wants consulted implicitly) and a second retry policy.

**Tenancy.** `helix_object_store_refs` carries `org_id` and is RLS-protected
like every other table, so a reference is only reachable inside its tenant's
session. The object key itself is a digest and is prefixed with the org, so two
tenants storing identical bytes still get separate objects — deduplication
across a tenant boundary would leak the fact that another tenant holds the same
artefact.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import uuid
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

log = logging.getLogger("helix.store")


class ObjectStoreError(RuntimeError):
    """The store was asked to do something and could not.

    Deliberately not swallowed anywhere: a bundle that was not stored must not
    produce a release row claiming it was.
    """


def _settings() -> Any:
    from ..config import get_settings  # noqa: PLC0415

    return get_settings()


def _backend() -> str:
    """Which backend, from configuration alone.

    NEVER inferred from what happens to be reachable. A store that silently
    fell back to the local filesystem because S3 was unreachable would put one
    replica's releases on one replica's disk, and the failure would only appear
    when a different replica served the download.
    """
    return str(getattr(_settings(), "object_store_backend", "fs") or "fs").lower()


def available() -> bool:
    """Whether a `put` could succeed right now, without attempting one."""
    try:
        return bool(describe().get("ready"))
    except Exception:  # noqa: BLE001
        return False


def describe() -> dict[str, Any]:
    """What the store is and whether it is usable. For the capability matrix."""
    s = _settings()
    backend = _backend()
    if backend == "fs":
        root = _fs_root()
        return {
            "backend": "fs",
            "location": str(root),
            "ready": bool(root),
            "note": (
                "A directory on this node. Correct for a single-node "
                "deployment; a multi-replica one needs `s3`, or two replicas "
                "will disagree about which artefacts exist."
            ),
        }
    if backend == "s3":
        ready = bool(
            getattr(s, "object_store_endpoint", None)
            and getattr(s, "object_store_bucket", None)
            and getattr(s, "object_store_access_key", None)
            and getattr(s, "object_store_secret_key", None)
        )
        return {
            "backend": "s3",
            "location": f"{getattr(s, 'object_store_endpoint', '')}/"
                        f"{getattr(s, 'object_store_bucket', '')}",
            "ready": ready,
            "note": ("Endpoint, bucket and credentials are all required."
                     if not ready else "Configured."),
        }
    return {"backend": backend, "ready": False,
            "note": f"{backend!r} is not a backend this build implements."}


def _fs_root():
    import pathlib  # noqa: PLC0415

    s = _settings()
    configured = getattr(s, "object_store_root", None)
    if configured:
        return pathlib.Path(str(configured))
    # Beside the database's own data is wrong; beside the app is wrong on a
    # container. An explicit default under the working tree keeps a developer
    # deployment working with no configuration, and `describe()` says where.
    return pathlib.Path("var") / "objects"


def _scoped_prefix(org_id: uuid.UUID, purpose: str) -> str:
    """`org/purpose` — the part of the key that is not the digest.

    Two tenants storing identical bytes get separate objects. Deduplicating
    across a tenant boundary would mean one tenant's write silently satisfied
    another's read, and the shared key would leak that they hold the same file.
    """
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in (purpose or "artifact"))
    return f"{org_id}/{safe}"


def put(
    scoped: "TenantSession",
    *,
    data: bytes,
    purpose: str,
    content_type: str = "application/octet-stream",
    original_filename: str | None = None,
    uploaded_by: uuid.UUID | None = None,
) -> uuid.UUID:
    """Store bytes and return the `helix_object_store_refs` row id.

    Idempotent on content: storing identical bytes for the same org and purpose
    returns the existing reference rather than writing a second object.
    """
    if not data:
        raise ObjectStoreError("Refusing to store zero bytes.")

    digest = hashlib.sha256(data).hexdigest()
    prefix = _scoped_prefix(scoped.org_id, purpose)
    key = f"{prefix}/{digest}"
    bucket = str(getattr(_settings(), "object_store_bucket", "helix") or "helix")

    # An existing reference to the SAME bytes is the same artefact. Returning it
    # is what makes a re-render of unchanged content free rather than a slow
    # duplicate — and `sha256` is the natural key for that, not the row id.
    existing = scoped.session.execute(
        sqltext(
            "SELECT id FROM helix_object_store_refs "
            " WHERE org_id = helix_current_org() AND bucket = :b AND object_key = :k"
        ),
        {"b": bucket, "k": key},
    ).scalar_one_or_none()
    if existing is not None:
        return existing

    backend = _backend()
    if backend == "fs":
        _fs_put(bucket, key, data)
    elif backend == "s3":
        _s3_put(bucket, key, data, content_type)
    else:
        raise ObjectStoreError(
            f"{backend!r} is not a backend this build implements. "
            f"Set `object_store_backend` to 'fs' or 's3'."
        )

    # The ROW LANDS AFTER THE BYTES. A reference to an object that was never
    # written is worse than no reference: the release looks complete and the
    # download 404s.
    return scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_object_store_refs
                (org_id, bucket, object_key, content_type, size_bytes, sha256,
                 original_filename, uploaded_by, purpose, scoped_prefix)
            VALUES (helix_current_org(), :b, :k, :ct, :sz, :sha, :fn, :by, :p, :pre)
            RETURNING id
            """
        ),
        {"b": bucket, "k": key, "ct": content_type, "sz": len(data),
         "sha": digest, "fn": original_filename, "by": uploaded_by,
         "p": purpose, "pre": prefix},
    ).scalar_one()


def get(scoped: "TenantSession", ref_id: uuid.UUID) -> bytes:
    """Read an artefact back, verifying it is the one that was stored."""
    row = scoped.session.execute(
        sqltext(
            "SELECT bucket, object_key, sha256, size_bytes FROM helix_object_store_refs "
            " WHERE org_id = helix_current_org() AND id = :i"
        ),
        {"i": ref_id},
    ).first()
    if row is None:
        raise ObjectStoreError("No such stored object in this tenant.")

    backend = _backend()
    if backend == "fs":
        data = _fs_get(row.bucket, row.object_key)
    elif backend == "s3":
        data = _s3_get(row.bucket, row.object_key)
    else:
        raise ObjectStoreError(f"{backend!r} is not a backend this build implements.")

    # SELF-VERIFYING. The key IS the digest, so a mismatch means the bytes
    # changed underneath the reference — silent corruption, which must be raised
    # rather than handed to a consumer who will treat it as a release.
    actual = hashlib.sha256(data).hexdigest()
    if actual != row.sha256:
        raise ObjectStoreError(
            f"The stored object no longer matches its digest "
            f"(expected {row.sha256[:12]}…, found {actual[:12]}…). "
            f"This artefact is corrupt and was not returned."
        )
    return data


# --------------------------------------------------------------------------- #
#  fs
# --------------------------------------------------------------------------- #
def _fs_path(bucket: str, key: str):
    root = _fs_root() / bucket
    p = (root / key).resolve()
    # Containment, after resolving. `key` is built from a uuid and a hex digest
    # so it cannot traverse today — but this function is the one a future caller
    # will hand a filename to.
    if root.resolve() not in p.parents:
        raise ObjectStoreError("Refusing to write outside the store root.")
    return p


def _fs_put(bucket: str, key: str, data: bytes) -> None:
    p = _fs_path(bucket, key)
    p.parent.mkdir(parents=True, exist_ok=True)
    # Write to a temporary name and rename: a reader must never observe a
    # half-written artefact, and rename is atomic within a filesystem.
    tmp = p.with_suffix(p.suffix + ".partial")
    tmp.write_bytes(data)
    tmp.replace(p)


def _fs_get(bucket: str, key: str) -> bytes:
    p = _fs_path(bucket, key)
    if not p.is_file():
        raise ObjectStoreError(
            "The reference exists but its bytes are not on this node. "
            "With the `fs` backend an artefact lives on the replica that wrote "
            "it; use `s3` for a multi-replica deployment."
        )
    return p.read_bytes()


# --------------------------------------------------------------------------- #
#  s3 — SigV4 over httpx, no SDK
# --------------------------------------------------------------------------- #
def _sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _sigv4_headers(
    method: str, bucket: str, key: str, payload: bytes, content_type: str
) -> tuple[str, dict[str, str]]:
    """A signed request URL and headers. Path-style, which every S3-compatible
    store supports; virtual-host style does not work against a bare IP or a
    MinIO default install."""
    from urllib.parse import quote, urlparse  # noqa: PLC0415

    s = _settings()
    endpoint = str(s.object_store_endpoint).rstrip("/")
    region = str(getattr(s, "object_store_region", "us-east-1") or "us-east-1")
    access = str(getattr(s, "object_store_access_key", "") or "")
    secret = str(getattr(s, "object_store_secret_key", "") or "")
    if not (endpoint and access and secret):
        raise ObjectStoreError(
            "The S3 backend needs `object_store_endpoint`, "
            "`object_store_access_key` and `object_store_secret_key`."
        )

    parsed = urlparse(endpoint)
    host = parsed.netloc
    # Each path SEGMENT is encoded; the separators are not. `quote(key, safe="/")`
    # would leave an embedded `/` in a segment unescaped, and the signature would
    # then cover a different canonical URI than the one sent.
    canonical_uri = "/" + quote(bucket, safe="") + "/" + "/".join(
        quote(seg, safe="") for seg in key.split("/")
    )
    url = f"{parsed.scheme}://{host}{canonical_uri}"

    payload_hash = hashlib.sha256(payload).hexdigest()
    now = datetime.now(timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")

    headers = {
        "host": host,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    if method == "PUT":
        headers["content-type"] = content_type

    signed_headers = ";".join(sorted(headers))
    canonical_headers = "".join(
        f"{k}:{headers[k]}\n" for k in sorted(headers)
    )
    canonical_request = "\n".join([
        method, canonical_uri, "", canonical_headers, signed_headers, payload_hash,
    ])

    scope = f"{date_stamp}/{region}/s3/aws4_request"
    string_to_sign = "\n".join([
        "AWS4-HMAC-SHA256", amz_date, scope,
        hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
    ])

    k_date = _sign(f"AWS4{secret}".encode("utf-8"), date_stamp)
    k_region = _sign(k_date, region)
    k_service = _sign(k_region, "s3")
    k_signing = _sign(k_service, "aws4_request")
    signature = hmac.new(
        k_signing, string_to_sign.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    headers["authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={access}/{scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    return url, headers


def _s3_put(bucket: str, key: str, data: bytes, content_type: str) -> None:
    import httpx  # noqa: PLC0415

    url, headers = _sigv4_headers("PUT", bucket, key, data, content_type)
    try:
        r = httpx.put(url, content=data, headers=headers, timeout=120.0)
    except Exception as exc:  # noqa: BLE001
        raise ObjectStoreError(f"The object store is unreachable: {exc}") from exc
    if r.status_code >= 300:
        raise ObjectStoreError(
            f"The object store refused the write ({r.status_code}): {r.text[:300]}"
        )


def _s3_get(bucket: str, key: str) -> bytes:
    import httpx  # noqa: PLC0415

    url, headers = _sigv4_headers("GET", bucket, key, b"", "")
    try:
        r = httpx.get(url, headers=headers, timeout=120.0)
    except Exception as exc:  # noqa: BLE001
        raise ObjectStoreError(f"The object store is unreachable: {exc}") from exc
    if r.status_code >= 300:
        raise ObjectStoreError(
            f"The object store refused the read ({r.status_code}): {r.text[:300]}"
        )
    return r.content

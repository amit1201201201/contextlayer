"""`aws-iam` — sign in to Amazon RDS or Aurora with a short-lived, SigV4-signed
auth token instead of a password.

Unlike Azure's Entra flow (`cloud_iam.py`), an RDS auth token is not fetched
over the network — it is a presigned URL that boto3 signs locally with the
caller's AWS credentials, using the same SigV4 algorithm as any other signed
AWS request. Those credentials are either supplied explicitly (an IAM user's
access key) or resolved from boto3's own ambient credential chain (an EC2
instance profile, an EKS pod's IRSA role, an ECS task role) when none are
supplied. That single call already covers both cases, which is why this is
ONE auth method rather than the `cloud_iam` vs `managed_identity` split Azure
needed — Azure's client-credentials grant has no equivalent to "ask whatever
identity this compute environment already has."
"""
from __future__ import annotations

import re
import threading
import time
from typing import Any

from .errors import AuthFailed

#: `us-east-1`, `eu-west-2`, `us-gov-west-1`, `ap-southeast-3` — a real AWS
#: region code, never free text. A malformed region fails the SigV4 signature
#: rather than reaching AWS at all, so validating here turns that into an
#: immediate, readable refusal instead of an opaque "could not connect".
REGION_RE = re.compile(r"[a-z]{2}(-gov)?-[a-z]+-\d")

#: RDS IAM auth tokens are valid 15 minutes from mint time. Refresh well
#: before that so a slow connect never presents an already-expired token.
TOKEN_TTL_SECONDS = 900
EXPIRY_MARGIN_SECONDS = 300

_CACHE: dict[tuple[str, str, int, str, str], tuple[str, float]] = {}
_LOCK = threading.Lock()


def _now() -> float:
    return time.monotonic()


def clear_cache() -> None:
    """For tests, and for a connection whose access key has just been rotated."""
    with _LOCK:
        _CACHE.clear()


def fetch_rds_token(values: dict[str, Any], *, port: int) -> str:
    """Generate an RDS/Aurora IAM auth token, used as the DB password.

    Cached per (region, host, port, username, credential identity) until
    shortly before the token's own 15-minute validity window ends. The
    identity in the cache key is the access key id when explicit credentials
    are supplied, or the literal string `"ambient"` when none are — a rotated
    access key therefore gets its own cache entry rather than silently
    reusing a token minted under the key it replaced.
    """
    region = str(values.get("region") or "").strip()
    if not region or not REGION_RE.fullmatch(region):
        raise AuthFailed(
            f"{region!r} is not an AWS region (expected e.g. 'us-east-1'). AWS "
            "IAM authentication needs the region the RDS/Aurora instance runs in "
            "— the signature is invalid for any other region, which surfaces at "
            "the database as an opaque authentication failure otherwise."
        )
    host = str(values.get("host") or "").strip()
    username = str(values.get("username") or "").strip()
    if not (host and username):
        raise AuthFailed("AWS IAM authentication needs host and username.")

    access_key = values.get("aws_access_key_id")
    secret_key = values.get("aws_secret_access_key")
    session_token = values.get("aws_session_token")

    key = (region, host, port, username, str(access_key or "ambient"))
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and hit[1] > _now():
            return hit[0]

    try:
        import boto3
    except ImportError as exc:  # pragma: no cover - deployment dependent
        raise AuthFailed(
            "AWS IAM authentication requires boto3. Install the connectors extra."
        ) from exc

    session_kwargs: dict[str, Any] = {"region_name": region}
    if access_key and secret_key:
        session_kwargs["aws_access_key_id"] = access_key
        session_kwargs["aws_secret_access_key"] = secret_key
        if session_token:
            session_kwargs["aws_session_token"] = session_token
    # Omitting the credential kwargs entirely (rather than passing None) is
    # what lets boto3 fall through to its ambient chain — passing explicit
    # Nones short-circuits that chain and fails closed instead.
    session = boto3.Session(**session_kwargs)
    client = session.client("rds")
    try:
        token = client.generate_db_auth_token(
            DBHostname=host, Port=port, DBUsername=username, Region=region,
        )
    except Exception as exc:  # noqa: BLE001
        raise AuthFailed(f"could not generate an RDS IAM auth token: {exc}") from exc

    with _LOCK:
        _CACHE[key] = (token, _now() + TOKEN_TTL_SECONDS - EXPIRY_MARGIN_SECONDS)
    return token

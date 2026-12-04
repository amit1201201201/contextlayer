"""A signed-in platform operator, for tests. Import and use as headers.

    import _as_operator
    with TestClient(app, headers=_as_operator.headers()) as c:

NAMED `_as_operator`, NOT `_operator`: `_operator` is a BUILT-IN module (the C
accelerator behind the stdlib `operator`), so `import _operator` silently
resolves to that instead of to this file, and every call fails with
"module '_operator' has no attribute 'headers'".

Every write route on the control plane is behind `require_operator`. That is
the point -- before it, `POST /orgs` created organisations for anyone who could
reach the port. It means a test posting as nobody gets 401, and the honest fix
is for the test to authenticate, not for the route to stop checking.

The token is minted by the APPLICATION'S OWN `mint()`, signed with the keyring
it verifies against. A test that built its own token from its own idea of the
claim set would keep passing after a change that rejected every real one.
"""
from __future__ import annotations

import os
import uuid

from sqlalchemy import create_engine, text

# The operator this suite authenticates as. `.invalid` is reserved by RFC 2606
# and can never be a real address, so these rows are obviously the suite's.
EMAIL = "platform-test-operator@example.invalid"

_cached: dict[str, str] | None = None


def _admin_dsn() -> str:
    dsn = (os.environ.get("PLATFORM_ADMIN_DSN")
           or os.environ.get("PLATFORM_DATABASE_URL") or "")
    if dsn.startswith("postgresql://"):
        dsn = dsn.replace("postgresql://", "postgresql+psycopg://", 1)
    return dsn


def ensure_operator() -> str:
    """Return the person id of an operator, creating the rows if absent.

    Three rows, because `require_operator` can reach the answer two ways and
    both are worth having present:
      * platform_persons  -- the human the token's `sub` names
      * platform_credentials -- so current_principal finds an active account
      * agentcore_user with role='root' -- the second route to operator, the
        one that keeps existing administrators working after cutover
    """
    engine = create_engine(_admin_dsn(), future=True)
    with engine.begin() as conn:
        person_id = conn.execute(
            text("SELECT id FROM platform_persons WHERE contact_email = :e"),
            {"e": EMAIL}).scalar()
        if person_id is None:
            # Two placeholders for one value: primary_idp_subject is TEXT and
            # contact_email is CITEXT, and one placeholder cannot be deduced as
            # both (AmbiguousParameter: text versus citext).
            person_id = conn.execute(text("""
                INSERT INTO platform_persons
                  (primary_idp_subject, display_name, contact_email)
                VALUES (:subject, 'Test Operator', :email_ci) RETURNING id
            """), {"subject": EMAIL, "email_ci": EMAIL}).scalar()

        conn.execute(text("""
            INSERT INTO platform_credentials (person_id, email, password_hash)
            VALUES (:p, :e, '!test-operator-no-password')
            ON CONFLICT (person_id) DO NOTHING
        """), {"p": person_id, "e": EMAIL})

        existing = conn.execute(
            text("SELECT id, role FROM agentcore_user WHERE lower(email) = :e"),
            {"e": EMAIL}).mappings().first()
        if existing is None:
            conn.execute(text("""
                INSERT INTO agentcore_user
                  (id, username, email, password, role, is_superuser, is_active,
                   create_at, updated_at)
                VALUES (:id, :e, :e, '!no-login', 'root', true, true, now(), now())
            """), {"id": uuid.uuid4(), "e": EMAIL})
        elif existing["role"] != "root":
            conn.execute(
                text("UPDATE agentcore_user SET role = 'root', is_active = true"
                     " WHERE id = :i"), {"i": existing["id"]})
        return str(person_id)


def token() -> str:
    """An access token, minted by the application's own signer."""
    from app.api.auth import mint

    access, _refresh, _ttl = mint(ensure_operator(), EMAIL)
    return access


def headers() -> dict[str, str]:
    """Authorization header for every request a TestClient makes.

    Cached: ensure_operator opens a connection, and a suite that walks twenty
    endpoints should not open twenty of them.
    """
    global _cached
    if _cached is None:
        _cached = {"Authorization": f"Bearer {token()}"}
    return _cached


def available() -> tuple[bool, str]:
    """Can this suite authenticate at all? Reported, never skipped silently."""
    if not _admin_dsn():
        return False, "PLATFORM_ADMIN_DSN / PLATFORM_DATABASE_URL is not set"
    return True, ""

"""Reset a platform sign-in password locally.

Uses the SAME hasher the login path verifies with, read out of app.api.auth,
so this cannot drift from what the service expects.

    cd Core-Platform/platform/backend
    ..\\..\\.venv\\Scripts\\python.exe reset_password.py <email> <new-password>
"""
from __future__ import annotations

import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

if len(sys.argv) != 3:
    sys.exit(f"usage: python {pathlib.Path(__file__).name} <email> <new-password>")

email, new_password = sys.argv[1], sys.argv[2]
if len(new_password) < 8:
    sys.exit("pick a password of at least 8 characters")

dsn = None
for line in (HERE / ".env").read_text(encoding="utf-8").splitlines():
    if line.startswith("PLATFORM_DATABASE_URL="):
        dsn = line.split("=", 1)[1].strip().strip('"').strip("'")
if not dsn:
    sys.exit("PLATFORM_DATABASE_URL not found in .env")
dsn = dsn.replace("postgresql+psycopg://", "postgresql://")

# The service's own hasher, not a reimplementation of it.
from app.api.auth import hash_password  # noqa: E402

import psycopg  # noqa: E402

with psycopg.connect(dsn) as conn:
    row = conn.execute(
        "SELECT id, is_active FROM platform_credentials WHERE lower(email) = lower(%s)",
        (email,),
    ).fetchone()
    if row is None:
        rows = conn.execute("SELECT email FROM platform_credentials ORDER BY email").fetchall()
        sys.exit(f"no credential for {email!r}. Known: {[r[0] for r in rows]}")

    conn.execute(
        "UPDATE platform_credentials "
        "   SET password_hash = %s, failed_attempts = 0, is_active = TRUE, "
        "       reset_token_hash = NULL, reset_token_expires_at = NULL, "
        "       updated_at = now() "
        " WHERE id = %s",
        (hash_password(new_password), row[0]),
    )
    conn.commit()

print(f"password reset for {email}")
print("failed_attempts cleared, account left active")

"""/platform/v1/settings — what the Platform Configurations page edits.

Backed by `platform_timeout_settings`. NOT `platform_settings`: that name
belongs to a feature-flag table in the baseline (kind, default_on,
rollout_pct) and shares nothing with this but an English word.

These are read by `app/api/auth.py` on every token mint. That is the whole
point: a settings page whose values nothing consults saves, reloads, shows the
new number, and changes nothing -- and it is indistinguishable from one that
works until somebody times a session.
"""
from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.api.tenancy import _engine, fail
from app.db.session import operator_tx
from app.deps.auth import require_operator

router = APIRouter(prefix="/platform/v1/settings", tags=["settings"])

# Seconds per unit, for the page's unit dropdown. `bool` and `count` are not
# durations and are handled by the reader, not converted here.
SECONDS = {"sec": 1, "min": 60, "hours": 3600, "days": 86400}

# What a caller is allowed to change. An allowlist rather than "any key",
# because this endpoint writes a table that the token issuer reads: a typo
# creating `sesion_timeout` would leave the real setting untouched and the page
# looking correct.
EDITABLE = {"session_timeout", "refresh_timeout", "persistent_cookie", "redis_ttl"}

# Floors and ceilings. A session timeout of 0 logs everybody out on the next
# request; one of a year makes revocation meaningless. Refused here rather
# than discovered.
BOUNDS = {
    "session_timeout": (60, 86400),
    "refresh_timeout": (300, 90 * 86400),
    "redis_ttl": (1, 30 * 86400),
}


class SettingOut(BaseModel):
    key: str
    value: str
    unit: str | None = None
    description: str | None = None
    updated_at: Any = None


class SettingIn(BaseModel):
    key: str
    value: str = Field(min_length=1, max_length=64)
    unit: str | None = None


class SettingsIn(BaseModel):
    settings: list[SettingIn]


def _to_seconds(value: str, unit: str | None) -> int:
    return int(float(value)) * SECONDS.get(unit or "sec", 1)


@router.get("", response_model=list[SettingOut])
async def list_settings(request: Request,
                        operator: dict = Depends(require_operator)) -> Any:
    async with operator_tx(_engine(request)) as conn:
        rows = (await conn.execute(text(
            "SELECT key, value, unit, description, updated_at"
            "  FROM platform_timeout_settings ORDER BY key"))).mappings().all()
    return [dict(r) for r in rows]


@router.put("", response_model=list[SettingOut])
async def update_settings(body: SettingsIn, request: Request,
                          operator: dict = Depends(require_operator)) -> Any:
    """Apply a set of settings, in one transaction.

    Validated BEFORE anything is written, so a page that submits four values
    with one bad number changes none of them rather than two.
    """
    for item in body.settings:
        if item.key not in EDITABLE:
            raise fail(422, "unprocessable", "unknown_setting",
                       f"'{item.key}' is not an editable setting.")
        if item.key in BOUNDS:
            try:
                seconds = _to_seconds(item.value, item.unit)
            except ValueError:
                raise fail(422, "unprocessable", "not_a_number",
                           f"{item.key} must be a number, got '{item.value}'.")
            low, high = BOUNDS[item.key]
            if not low <= seconds <= high:
                raise fail(422, "unprocessable", "out_of_range",
                           f"{item.key} resolves to {seconds}s; allowed "
                           f"{low}s to {high}s.")
        elif item.value.lower() not in {"true", "false"}:
            raise fail(422, "unprocessable", "not_a_boolean",
                       f"{item.key} must be true or false.")

    async with operator_tx(_engine(request)) as conn:
        for item in body.settings:
            await conn.execute(text("""
                UPDATE platform_timeout_settings
                   SET value = :v, unit = COALESCE(:u, unit),
                       updated_by = :by, updated_at = now()
                 WHERE key = :k
            """), {"v": item.value, "u": item.unit, "k": item.key,
                   "by": uuid.UUID(str(operator["person_id"]))})
        rows = (await conn.execute(text(
            "SELECT key, value, unit, description, updated_at"
            "  FROM platform_timeout_settings ORDER BY key"))).mappings().all()
    return [dict(r) for r in rows]


# --------------------------------------------------------------------------
#  The reader. This is what makes the page mean something.
# --------------------------------------------------------------------------
async def effective(conn, key: str, fallback: int) -> int:
    """A setting in seconds, or the fallback.

    Falls back rather than raising: the token issuer must keep working on a
    database that predates 0003, and an auth path that fails closed on a
    missing CONFIGURATION row locks everybody out over a cosmetic setting.
    """
    try:
        row = (await conn.execute(
            text("SELECT value, unit FROM platform_timeout_settings WHERE key = :k"),
            {"k": key})).mappings().first()
    except Exception:  # noqa: BLE001
        return fallback
    if row is None:
        return fallback
    try:
        return _to_seconds(row["value"], row["unit"])
    except (TypeError, ValueError):
        return fallback


async def flag(conn, key: str, fallback: bool) -> bool:
    try:
        value = (await conn.execute(
            text("SELECT value FROM platform_timeout_settings WHERE key = :k"),
            {"k": key})).scalar()
    except Exception:  # noqa: BLE001
        return fallback
    if value is None:
        return fallback
    return str(value).strip().lower() == "true"

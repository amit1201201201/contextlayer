"""create timeout settings table

Revision ID: j7e8f9a0b1c2
Revises: i6d7e8f9a0b1
Create Date: 2026-02-20 15:20:00.000000
"""

from __future__ import annotations
from typing import Union

import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = "j7e8f9a0b1c2"
down_revision: Union[str, Sequence[str], None] = "i6d7e8f9a0b1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _table_exists(bind, table_name: str) -> bool:
    return table_name in sa.inspect(bind).get_table_names()


def _has_index(bind, table_name: str, index_name: str) -> bool:
    if not _table_exists(bind, table_name):
        return False
    return any(idx["name"] == index_name for idx in sa.inspect(bind).get_indexes(table_name))


def _seed_defaults(bind) -> None:
    defaults = [
        {
            "setting_key": "session_timeout",
            "label": "Session Timeout",
            "value": "30",
            "unit": "min",
            "units": '["min", "hr"]',
            "description": "Session expiration duration",
            "setting_type": "input",
            "checked": None,
        },
        {
            "setting_key": "cookie_timeout",
            "label": "Cookie Timeout",
            "value": "7",
            "unit": "days",
            "units": '["days", "hr"]',
            "description": "Cookie lifetime",
            "setting_type": "input",
            "checked": None,
        },
        {
            "setting_key": "persistent_cookie",
            "label": "Persistent Cookie",
            "value": "",
            "unit": "",
            "units": "[]",
            "description": "Keep user logged in",
            "setting_type": "switch",
            "checked": True,
        },
        {
            "setting_key": "redis_ttl",
            "label": "Redis TTL",
            "value": "3600",
            "unit": "sec",
            "units": '["sec", "min"]',
            "description": "Default Redis object expiry",
            "setting_type": "input",
            "checked": None,
        },
    ]

    for item in defaults:
        exists = bind.execute(
            sa.text("SELECT 1 FROM timeout_settings WHERE setting_key = :setting_key LIMIT 1"),
            {"setting_key": item["setting_key"]},
        ).fetchone()
        if exists:
            continue

        bind.execute(
            sa.text(
                """
                INSERT INTO timeout_settings (
                    id, setting_key, label, value, unit, units, description,
                    setting_type, checked, created_at, updated_at
                ) VALUES (
                    :id, :setting_key, :label, :value, :unit, CAST(:units AS JSON), :description,
                    :setting_type, :checked, now(), now()
                )
                """
            ),
            {
                "id": uuid.uuid4(),
                "setting_key": item["setting_key"],
                "label": item["label"],
                "value": item["value"],
                "unit": item["unit"],
                "units": item["units"],
                "description": item["description"],
                "setting_type": item["setting_type"],
                "checked": item["checked"],
            },
        )


def upgrade() -> None:
    # NO-OP SINCE acc4/acc5. This revision built timeout_settings, which
    # acc4droprel1 removes. A fresh database never creates it, so there is
    # nothing here to run -- the revision ID stays because an existing
    # database may record it and alembic must still be able to walk the
    # chain through it.
    pass


def downgrade() -> None:
    # NO-OP SINCE acc4/acc5. This revision built timeout_settings, which
    # acc4droprel1 removes. A fresh database never creates it, so there is
    # nothing here to run -- the revision ID stays because an existing
    # database may record it and alembic must still be able to walk the
    # chain through it.
    pass


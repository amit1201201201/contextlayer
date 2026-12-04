"""An "already exists" refusal names who made the existing item, with their role and date.

Names are unique across scopes people do not all see (an MCP server name across the whole platform), so the bare
refusal sent people looking for something they could not find.
"""
import asyncio
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace as NS

from agentcore.api.utils import created_by_note

CORE = Path(__file__).resolve().parents[1] / "backend" / "base" / "agentcore"


class _Session:
    def __init__(self, user, person_name=None):
        self.user, self.person_name = user, person_name

    async def get(self, _model, _id):
        return self.user

    async def execute(self, *_a, **_k):
        return NS(scalar=lambda: self.person_name)


def _note(user, person_name=None, when=datetime(2026, 10, 27, tzinfo=timezone.utc)):
    return asyncio.run(created_by_note(_Session(user, person_name), uuid.uuid4(), when))


def test_the_note_names_the_creator_their_role_and_the_date():
    u = NS(display_name="aditya singh", role="department_admin", email="a@x.io", username="a", platform_person_id=None)
    assert _note(u) == " — created by aditya singh (Department Admin) on 27 Oct 2026"


def test_a_user_row_without_a_name_borrows_the_directorys():
    u = NS(display_name=None, role="developer", email="a@x.io", username="a", platform_person_id=uuid.uuid4())
    assert _note(u, "aditya singh").startswith(" — created by aditya singh (Developer)")
    assert _note(u, None).startswith(" — created by a@x.io (Developer)")


def test_nobody_recorded_adds_nothing():
    assert asyncio.run(created_by_note(_Session(None), None)) == ""


def test_every_name_clash_says_who():
    for rel, count in (("api/mcp_registry.py", 1), ("api/approvals.py", 1), ("api/connector_catalogue.py", 1),
                       ("api/tags.py", 1), ("api/cost_limits.py", 1), ("api/validate.py", 1)):
        assert (CORE / rel).read_text(encoding="utf-8").count("await created_by_note(") == count, rel

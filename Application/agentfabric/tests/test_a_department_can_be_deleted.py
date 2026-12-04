"""Deleting a department empties it and archives it -- never deletes its people (deletion plan U2).

The old route hard-deleted every member of the department, then usually failed on what was left. The full flow is
checked against the real schema in a rolled-back transaction; these pin the rules.
"""
from pathlib import Path

CORE = Path(__file__).resolve().parents[1] / "backend" / "base" / "agentcore"
SRC = (CORE / "api" / "departments.py").read_text(encoding="utf-8")


def test_the_member_deleting_route_is_gone():
    assert "hard_delete_department" not in SRC and "delete_member_users" not in SRC


def test_super_admin_only_and_the_name_typed_and_default_kept():
    assert 'normalize_role(user.role) != "super_admin"' in SRC
    assert 'body.confirm_name.strip() != dept.name' in SRC
    assert 'DEFAULT_KEYS = ("default", "default_workspace")' in SRC


def test_agents_go_the_d1_way_and_the_unit_is_archived_not_deleted():
    body = SRC[SRC.index("async def delete_department("):]
    assert "_remove_version(" in body and "_delete_agent(" in body
    assert ":archive" in SRC and "DELETE FROM platform_org_units" not in SRC


def test_nothing_is_archived_while_something_inside_could_not_be_deleted():
    body = SRC[SRC.index("async def delete_department("):]
    assert body.index("if failed:") < body.index("await archive_unit(")


def test_a_department_with_coded_apps_is_not_deleted():
    """Coded apps run in Azure and are never deleted with a department; the dialog lists them as the reason."""
    departments = (CORE / "api" / "departments.py").read_text(encoding="utf-8")
    assert '"coded_apps": inside["coded_apps"]' in departments
    assert "has coded apps (" in departments and "Move them to a project in another department first." in departments

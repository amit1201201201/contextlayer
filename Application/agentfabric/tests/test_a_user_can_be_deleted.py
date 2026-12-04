"""Deleting a user hands their work over or deletes it -- never silently (deletion plan U1).

The old delete removed every agent, project, knowledge base and MCP server a person had made, and moving someone to
another department ran the same code. Both now go through `api/user_removal.py`. The full flow is checked against the
real schema in a rolled-back transaction; these pin the rules that must not quietly come back.
"""
from pathlib import Path

CORE = Path(__file__).resolve().parents[1] / "backend" / "base" / "agentcore"


def _src(rel):
    return (CORE / rel).read_text(encoding="utf-8")


def test_the_old_destructive_delete_is_gone():
    users = _src("api/users.py")
    for gone in ("_hard_delete_user_assets", "_hard_delete_user_dependencies", "async def delete_user("):
        assert gone not in users, gone


def test_moving_department_hands_the_work_over_instead_of_deleting_it():
    users = _src("api/users.py")
    move = users[users.index("async def _move_user_to_department("):]
    assert "hand_over_on_move(" in move[:4000]
    assert "agents published in UAT or PROD" not in users


def test_the_user_row_is_a_tombstone_not_a_deletion():
    removal = _src("api/user_removal.py")
    assert "session.delete(target" not in removal
    tomb = removal[removal.index("async def _tombstone("):]
    assert "deleted_at" in tomb and "#deleted-" in tomb and "email = None" in tomb


def test_the_admin_chooses_and_prod_needs_the_email():
    removal = _src("api/user_removal.py")
    assert 'body.mode not in ("handover", "delete")' in removal
    assert "Type the user's email to delete their agents in PROD." in removal
    assert "Choose who gets the work in" in removal


def test_roles_go_through_the_control_plane_for_this_product_only():
    removal = _src("api/user_removal.py")
    assert ':remove"' in removal and '"apps": ["agentcore"]' in removal
    # it runs before the commit, so a refusal there leaves nothing half-done
    body = removal[removal.index("async def remove("):]
    assert body.index("await _remove_in_control_plane(") < body.index("await session.commit()")


def test_a_cache_outage_cannot_break_a_delete():
    inval = _src("services/auth/invalidation.py")
    clear = inval[inval.index("async def clear_user_caches("):]
    assert "except Exception" in clear


def test_a_department_admin_is_recognised_by_their_agent_fabric_id():
    dept = _src("services/auth/dept_admin.py")
    fn = dept[dept.index("async def scopes_administered_by("):dept.index("async def grant_role_binding(")]
    assert "au.platform_person_id = p.person_id" in fn


def test_a_removed_person_can_be_added_back():
    mig = _src("alembic/versions/usr0002_a_removed_person_can_come_back.py")
    assert "status = 'active', deprovisioned_at = NULL" in mig and "is_active = true" in mig


def test_coded_apps_are_handed_over_and_never_deleted():
    """Coded apps run in Azure: they go to the new owner in both modes, and a project holding one is not deleted."""
    removal = _src("api/user_removal.py")
    assert 'Kind("coded_apps", "coded apps", "agentcore_coded_app", "created_by", "name")' in removal
    assert "These projects hold coded apps, so they can't be deleted." in removal

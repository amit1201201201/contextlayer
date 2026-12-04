"""Deleting a person from Helix hands their work over or deletes it -- never leaves it owned by nobody (plan U1).

Helix keeps no user table, so removing someone's roles used to leave their lakes and products owned by a person who
was gone -- and only an owner may edit them. The full flow runs against the real schema in a rolled-back transaction;
these pin the rules that must not quietly come back.
"""
from pathlib import Path

SRC = (Path(__file__).resolve().parents[1] / "app" / "api" / "person_removal_routes.py").read_text(encoding="utf-8")


def _fn(name):
    start = SRC.index(f"def {name}(")
    nxt = SRC.find("\ndef ", start + 1)
    return SRC[start:nxt if nxt > 0 else None]


def test_the_admin_chooses_and_prod_needs_the_email():
    rm = _fn("remove")
    assert 'body.mode not in ("handover", "delete")' in rm
    assert "Type the person's email to delete their products in Prod." in rm


def test_deleting_reuses_the_lake_and_product_deletions():
    rm = _fn("remove")
    assert "ld._delete_lake(" in rm and "pd._tombstone(" in rm and "pd._retire(" in rm


def test_a_tombstone_keeps_the_owner_it_was_deleted_with():
    assert "{live}" in _fn("_hand_over")


def test_an_admin_must_cover_the_person_and_their_work():
    assert "outside your workspaces" in _fn("_authorise")
    assert "places you don't administer" in _fn("preview")


def test_roles_go_through_the_control_plane_for_helix_only():
    cp = _fn("_remove_in_control_plane")
    assert ':remove"' in cp and '"apps": ["helix"]' in cp


def test_waiting_work_goes_back_to_the_pool_and_claims_are_released():
    rm = _fn("remove")
    assert "SET request_to = NULL" in rm and "decision = 'withdrawn'" in rm and "assignee_id = NULL" in rm


def test_a_deleted_person_stays_listed_to_be_activated():
    """Removed people stay on the people list, as "Removed", so Activate can bring them back with their roles."""
    admin = (Path(__file__).resolve().parents[1] / "app" / "api" / "admin_routes.py").read_text(encoding="utf-8")
    people = admin[admin.index("def list_helix_people("):]
    assert 'row.get("status") == "deprovisioned"' not in people[:6000]
    removal = (Path(__file__).resolve().parents[1] / "app" / "api" / "person_removal_routes.py").read_text(encoding="utf-8")
    assert '"/admin/people/{principal_id}/activation"' in removal and '":activate"' in removal
    assert '"/admin/people/{principal_id}/deactivation"' in removal and '":suspend" if deactivate' in removal


WS = (Path(__file__).resolve().parents[1] / "app" / "api" / "workspace_deletion_routes.py").read_text(encoding="utf-8")


def test_a_workspace_is_emptied_then_archived_by_a_super_admin_only():
    assert "Only a super admin can delete a workspace." in WS
    assert "ld._delete_lake(" in WS and "delete_connection(" in WS and "revoke_service_account(" in WS
    assert ":archive" in WS and 'DEFAULT_KEYS = ("default", "default_workspace")' in WS


def test_connections_go_last_because_their_delete_commits():
    body = WS[WS.index("def delete_workspace("):]
    assert body.index("ld._delete_lake(") < body.index("delete_connection(uuid.UUID")
    assert "scoped.renew_context()" in body


def _app(rel):
    return (Path(__file__).resolve().parents[1] / "app" / rel).read_text(encoding="utf-8")


def test_a_deleted_organisation_is_not_served_and_its_work_waits():
    assert _app("gateway/identity.py").count("org_is_active(scoped.session, scoped.org_id)") == 2   # mint + resolve
    assert "o.status NOT IN ('active', 'provisioning')" in _app("jobs/dispatch.py")
    assert "WHERE status NOT IN ('active', 'provisioning')" in _app("jobs/worker.py")
    assert "org_is_active(s, conn_row[\"org_id\"])" in _app("api/pulse_routes.py")

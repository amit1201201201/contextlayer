"""Create-in-both-products: the Helix half, pinned.

A workspace and an AgentCore department are one `platform_org_units` row;
"create in both" mints a SECOND role binding (`agentcore.department_admin`)
for the same person at the same scope. Two properties matter enough to pin:

* the `products` field is DECLARED on the input model — the model-registry
  `products` field was silently dropped by Pydantic at three layers
  (ee6ad4b7), and this is the same field name on the same kind of form;
* the cross-product half is SUPER ADMIN ONLY, enforced in the handler and not
  merely hidden in the UI, because the control plane authenticates Helix as a
  service and re-checks nothing.
"""
from __future__ import annotations

import uuid

import pytest

from app.api import admin_routes
from app.db.session import Principal
from app.errors import HelixError


def _principal(role: str, scope: str) -> Principal:
    p = Principal(user_id=uuid.uuid4(), org_id=uuid.uuid4(),
                  scope_paths=(scope,), actor_kind="user")
    object.__setattr__(p, "_dev_role", role)
    return p


class _StubResponse:
    def __init__(self) -> None:
        self.status_code = 201

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return {"id": str(uuid.uuid4()), "created": True, "binding": None}


class _StubClient:
    """Captures every POST the handler makes to the control plane."""

    def __init__(self) -> None:
        self.posts: list[dict] = []

    def post(self, url, headers=None, json=None, timeout=None):
        self.posts.append({"url": url, "json": json})
        return _StubResponse()


@pytest.fixture()
def stub_control_plane(monkeypatch):
    stub = _StubClient()
    monkeypatch.setattr(admin_routes, "_client", lambda: stub)
    monkeypatch.setattr(admin_routes, "_base_url", lambda: "http://cp")
    monkeypatch.setattr(admin_routes, "_headers", lambda: {})
    return stub


def test_the_products_field_is_declared():
    """Undeclared, Pydantic drops it silently and the tick does nothing."""
    assert "products" in admin_routes.NewPersonIn.model_fields


def test_a_super_admin_mints_both_bindings(stub_control_plane):
    body = admin_routes.NewPersonIn(
        email="new.admin@example.test", role="workspace_admin",
        scope_path="org.acme.finance", products=["helix", "agentcore"])
    out = admin_routes.add_helix_person(
        body, principal=_principal("super_admin", "org.acme"))

    apps = [p["json"].get("app") for p in stub_control_plane.posts]
    roles = [p["json"].get("role") for p in stub_control_plane.posts]
    assert apps == ["helix", "agentcore"], apps
    assert roles == ["workspace_admin", "department_admin"], roles
    # Same person, same scope — a second binding, never a second workspace.
    scopes = {p["json"].get("scope_path") for p in stub_control_plane.posts}
    emails = {p["json"].get("email") for p in stub_control_plane.posts}
    assert scopes == {"org.acme.finance"} and emails == {"new.admin@example.test"}
    assert "agentcore" in out


def test_unticked_means_helix_only(stub_control_plane):
    body = admin_routes.NewPersonIn(
        email="solo@example.test", role="workspace_admin",
        scope_path="org.acme.finance", products=["helix"])
    admin_routes.add_helix_person(
        body, principal=_principal("super_admin", "org.acme"))
    assert [p["json"].get("app") for p in stub_control_plane.posts] == ["helix"]


def test_a_workspace_admin_cannot_cross_products(stub_control_plane):
    """The server rule, not the UI's. Grant ranks are STRICTLY-BELOW, so a
    Workspace Admin cannot appoint a peer at all — the refusal lands before
    any control-plane call, and the cross-product half is unreachable for
    everyone but a Super Admin. The handler's own super-admin check stays as
    defence in depth should the rank rule ever loosen."""
    body = admin_routes.NewPersonIn(
        email="sneaky@example.test", role="workspace_admin",
        scope_path="org.acme.finance", products=["helix", "agentcore"])
    with pytest.raises(HelixError) as exc:
        admin_routes.add_helix_person(
            body, principal=_principal("workspace_admin", "org.acme.finance"))
    assert exc.value.code == "capability.denied"
    # Nothing was written anywhere — neither half was asked for.
    assert stub_control_plane.posts == []


def test_the_flag_is_ignored_for_other_roles(stub_control_plane):
    """`products` means something only when appointing a workspace_admin —
    a reviewer appointment with a stray flag must not mint a department admin."""
    body = admin_routes.NewPersonIn(
        email="rev@example.test", role="reviewer",
        scope_path="org.acme.finance", products=["helix", "agentcore"])
    admin_routes.add_helix_person(
        body, principal=_principal("super_admin", "org.acme"))
    assert [p["json"].get("app") for p in stub_control_plane.posts] == ["helix"]


class TestTheMemberRolesMirrorToo:
    """A member added in one product becomes the matching member in the other.

    The ADMIN twin is a Super Admin's act; staffing a workspace is the
    workspace administrator's own. Both halves are asserted here because the
    difference is the whole rule.
    """

    def test_the_pairing_is_stated_not_inferred(self):
        assert admin_routes.AGENTCORE_EQUIVALENT == {
            "workspace_admin": "department_admin",
            "creator": "developer",
            "consumer": "consumer",
        }
        # Agent Fabric has no reviewer, so there is nothing honest to map it
        # to — an over-grant or an under-grant, either way a guess.
        assert "reviewer" not in admin_routes.AGENTCORE_EQUIVALENT
        # `business_user` is a real Agent Fabric role but no longer a target:
        # it collided with `consumer`/`consumer` matching by name, and a
        # business user's 22 permissions are not a consumer's. It has no
        # Helix twin now, same as `reviewer` has none in Agent Fabric.
        assert "business_user" not in admin_routes.AGENTCORE_EQUIVALENT.values()

    def test_a_workspace_admin_may_mirror_a_creator(self, stub_control_plane):
        """The case the tick exists for: their own workspace, their own staff."""
        body = admin_routes.NewPersonIn(
            email="dev@example.test", role="creator",
            scope_path="org.acme.finance", products=["helix", "agentcore"])
        admin_routes.add_helix_person(
            body, principal=_principal("workspace_admin", "org.acme.finance"))

        posts = [(p["json"]["app"], p["json"]["role"]) for p in stub_control_plane.posts]
        assert posts == [("helix", "creator"), ("agentcore", "developer")]
        scopes = {p["json"]["scope_path"] for p in stub_control_plane.posts}
        assert scopes == {"org.acme.finance"}, "one scope, one org unit"

    def test_a_workspace_admin_may_mirror_a_consumer(self, stub_control_plane):
        """`consumer` now lands on Agent Fabric's OWN `consumer`, not the
        unrelated `business_user` — a name match, not a permission guess."""
        body = admin_routes.NewPersonIn(
            email="viewer@example.test", role="consumer",
            scope_path="org.acme.finance", products=["helix", "agentcore"])
        admin_routes.add_helix_person(
            body, principal=_principal("workspace_admin", "org.acme.finance"))

        posts = [(p["json"]["app"], p["json"]["role"]) for p in stub_control_plane.posts]
        assert posts == [("helix", "consumer"), ("agentcore", "consumer")]

    def test_a_workspace_admin_still_may_not_mirror_an_admin(self, stub_control_plane):
        """The ceiling that stays: appointing the other product's ADMIN is a
        Super Admin's act. The rank rule refuses the peer appointment first."""
        body = admin_routes.NewPersonIn(
            email="peer@example.test", role="workspace_admin",
            scope_path="org.acme.finance", products=["helix", "agentcore"])
        with pytest.raises(HelixError):
            admin_routes.add_helix_person(
                body, principal=_principal("workspace_admin", "org.acme.finance"))
        assert stub_control_plane.posts == []

    def test_unticked_stays_helix_only(self, stub_control_plane):
        body = admin_routes.NewPersonIn(
            email="solo.dev@example.test", role="creator",
            scope_path="org.acme.finance", products=["helix"])
        admin_routes.add_helix_person(
            body, principal=_principal("workspace_admin", "org.acme.finance"))
        assert [p["json"]["app"] for p in stub_control_plane.posts] == ["helix"]

    def test_the_admin_ceiling_holds_on_its_own(self, stub_control_plane, monkeypatch):
        """The SECOND layer, tested without the first.

        The rank rule refuses a peer appointment before the handler's own
        super-admin check is ever reached, so that check is defence in depth —
        and defence in depth nothing exercises is defence in depth that can be
        deleted without a single test noticing. This one neutralises the rank
        rule and asserts the handler still refuses on its own.
        """
        monkeypatch.setattr(admin_routes, "_guard_grant", lambda *a, **k: None)
        body = admin_routes.NewPersonIn(
            email="peer2@example.test", role="workspace_admin",
            scope_path="org.acme.finance", products=["helix", "agentcore"])
        with pytest.raises(HelixError) as exc:
            admin_routes.add_helix_person(
                body, principal=_principal("workspace_admin", "org.acme.finance"))
        assert exc.value.code == "capability.denied"
        # The Helix half was written before the refusal — the message says so,
        # and this pins that the AgentCore half was NOT.
        assert [p["json"]["app"] for p in stub_control_plane.posts] == ["helix"]

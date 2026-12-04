"""The admin directory: who an administrator may see, and grant to.

    contextlayer/core/.venv/Scripts/python -m pytest \
        contextlayer/core/tests/test_admin_people.py -q

WHY THE PAGE NEEDED THIS. Helix's admin page was built on `/admin/bindings`
alone, which answers "who holds a role". Granting one therefore meant typing a
principal UUID into a free-text box — nobody knows a UUID by heart, so the one
action the page exists for was effectively unusable. AgentCore's admin page has
listed PEOPLE since it shipped.

A person with NO binding is invisible to `/admin/bindings` by definition, and
is exactly who an administrator opened the page to find.

WHAT IS ACTUALLY UNDER TEST. Not the HTTP call — the narrowing. A Workspace
Admin must not be handed the organisation's directory, and a Super Admin must
not lose people. Both are decided by `_covers`, and the unbound case is decided
separately because an unbound person has no scope to compare against.
"""
from __future__ import annotations

import pathlib
import sys

import pytest

CORE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE))


# --------------------------------------------------------------------------
# Ancestry
# --------------------------------------------------------------------------

@pytest.mark.parametrize("held,path,seen", [
    (("org.acme",),          "org.acme",           True),   # itself
    (("org.acme",),          "org.acme.hr",        True),   # beneath
    (("org.acme",),          "org.acme.hr.pay",    True),   # further beneath
    (("org.acme.hr",),       "org.acme",           False),  # ABOVE -- not covered
    (("org.acme.hr",),       "org.acme.finance",   False),  # sibling
    (("org.acme.hr",),       "org.acme.hr",        True),
    (("org.acme.hr",),       "org.acme.hrx",       False),  # prefix, NOT ancestor
    (("org.acme", "org.b"),  "org.b.x",            True),   # any of them
    ((),                     "org.anything",       True),   # no scope: no narrowing
])
def test_who_covers_whom(held, path, seen) -> None:
    """`org.acme.hrx` is the one that catches a naive `startswith`.

    A label is not a prefix of another label. Comparing raw strings makes
    `hrx` look like a child of `hr`, which hands one workspace's administrator
    a different workspace's people.
    """
    from app.api.admin_routes import _covers

    assert _covers(held, path) is seen


def test_an_unbound_person_is_never_covered_by_a_workspace_scope() -> None:
    """They have no scope, so ancestry cannot answer. The caller decides.

    Handled outside `_covers` deliberately: a `None` path silently matching
    would leak the whole directory to every workspace admin, and it would look
    like ancestry doing its job.
    """
    from app.api.admin_routes import _covers

    assert _covers(("org.acme.hr",), None) is False
    assert _covers((), None) is True          # no scope at all is not narrowing


# --------------------------------------------------------------------------
# The route
# --------------------------------------------------------------------------

_PEOPLE = [
    {"id": "1", "display_name": "Org Admin", "email": "a@x.com",
     "bindings": [{"id": "b1", "app": "helix", "role": "super_admin",
                   "scope_path": "org.acme"}]},
    {"id": "2", "display_name": "HR Creator", "email": "b@x.com",
     "bindings": [{"id": "b2", "app": "helix", "role": "creator",
                   "scope_path": "org.acme.hr"}]},
    {"id": "3", "display_name": "Finance Creator", "email": "c@x.com",
     "bindings": [{"id": "b3", "app": "helix", "role": "creator",
                   "scope_path": "org.acme.finance"}]},
    {"id": "4", "display_name": "Nobody Yet", "email": "d@x.com", "bindings": []},
]


def _call(scope_paths, *, acting="super_admin"):
    """Drive the route with the control plane stubbed out."""
    import uuid

    from app.api import admin_routes
    from app.db.session import Principal

    class _Res:
        status_code = 200

        def raise_for_status(self): return None
        def json(self): return _PEOPLE

    class _Client:
        def get(self, *a, **kw): return _Res()

    real = admin_routes._client
    admin_routes._client = lambda: _Client()
    try:
        p = Principal(user_id=uuid.uuid4(), org_id=uuid.uuid4(),
                      scope_paths=tuple(scope_paths))
        object.__setattr__(p, "_dev_role", acting)
        return admin_routes.list_helix_people(principal=p)
    finally:
        admin_routes._client = real


def test_an_org_admin_sees_everyone_beneath_them_including_the_unbound() -> None:
    """The unbound person is the whole reason the endpoint exists.

    THIS USED TO ASSERT ALL FOUR. The directory now lists only those STRICTLY
    beneath the caller -- the same ceiling that decides what they may grant --
    so a Super Admin sees the two creators and the unbound person, and NOT the
    other Super Admin. Listing somebody an administrator cannot act on is an
    invitation to try.
    """
    out = _call(["org.acme"])
    names = [p["display_name"] for p in out["people"]]
    assert "Nobody Yet" in names, (
        "an unbound person is invisible to /admin/bindings; if they are "
        "invisible here too there is no way to grant them anything by name")
    assert "Org Admin" not in names, (
        "a Super Admin is listed to a Super Admin -- peers are no longer shown")
    assert sorted(names) == ["Finance Creator", "HR Creator", "Nobody Yet"]


def test_an_administrator_does_not_see_their_own_row() -> None:
    """The clearest case of the peer rule, and the one people notice first.

    You hold your own role, so you rank level with yourself and drop out of
    your own directory. That is intended: the page lists who you may act on,
    and you are not somebody you may grant to or revoke from.
    """
    names = [p["display_name"] for p in _call(["org.acme"])["people"]]
    assert "Org Admin" not in names


def test_a_workspace_admin_does_not_see_other_workspace_admins() -> None:
    """The same rule one level down.

    A Workspace Admin staffs their workspace with reviewers, creators and
    consumers. Another Workspace Admin is the Super Admin's decision, so they
    are neither listed nor offered.
    """
    peers = [
        {"id": "9", "display_name": "Other WS Admin", "email": "e@x.com",
         "bindings": [{"id": "b9", "app": "helix", "role": "workspace_admin",
                       "scope_path": "org.acme.hr"}]},
        {"id": "2", "display_name": "HR Creator", "email": "b@x.com",
         "bindings": [{"id": "b2", "app": "helix", "role": "creator",
                       "scope_path": "org.acme.hr"}]},
    ]
    # `_call`'s stub reads this module global when the route asks, so swapping
    # it swaps the estate the endpoint sees.
    saved = globals()["_PEOPLE"]
    globals()["_PEOPLE"] = peers
    try:
        names = [p["display_name"]
                 for p in _call(["org.acme.hr"], acting="workspace_admin")["people"]]
    finally:
        globals()["_PEOPLE"] = saved
    assert names == ["HR Creator"], f"a workspace admin sees {names}"


def test_a_workspace_admin_does_not_get_the_company_directory() -> None:
    """The disclosure this narrowing exists to prevent.

    `role.grant` at one workspace is not a licence to enumerate everyone in
    the organisation, and an unbound person carries no scope that would put
    them inside the workspace.
    """
    out = _call(["org.acme.hr"])
    names = [p["display_name"] for p in out["people"]]
    assert names == ["HR Creator"], f"a workspace admin saw {names}"
    assert "Finance Creator" not in names          # another workspace
    assert "Org Admin" not in names                # bound ABOVE them
    assert "Nobody Yet" not in names               # no scope to place them in


def test_a_person_keeps_only_the_bindings_in_scope() -> None:
    """Someone bound in two workspaces must not reveal the other one.

    Real data has this: a department admin bound at both `org.acme` and
    `org.acme.hr`. Returning the person because ONE binding matched, with all
    their bindings attached, discloses authority held elsewhere.
    """
    import uuid

    from app.api import admin_routes
    from app.db.session import Principal

    two = [{"id": "9", "display_name": "Both", "email": "e@x.com", "bindings": [
        {"id": "x", "app": "helix", "role": "creator", "scope_path": "org.acme.hr"},
        {"id": "y", "app": "helix", "role": "reviewer", "scope_path": "org.acme.finance"},
    ]}]

    class _Res:
        def raise_for_status(self): return None
        def json(self): return two

    real = admin_routes._client
    admin_routes._client = lambda: type("C", (), {"get": lambda *a, **k: _Res()})()
    try:
        p = Principal(user_id=uuid.uuid4(), org_id=uuid.uuid4(),
                      scope_paths=("org.acme.hr",))
        object.__setattr__(p, "_dev_role", "workspace_admin")
        out = admin_routes.list_helix_people(principal=p)
    finally:
        admin_routes._client = real

    assert len(out["people"]) == 1
    scopes = [b["scope_path"] for b in out["people"][0]["bindings"]]
    assert scopes == ["org.acme.hr"], (
        f"the finance binding leaked to an HR administrator: {scopes}")


def test_the_route_is_guarded_on_role_grant() -> None:
    """PARSED, NOT GREPPED.

    `role.grant` appears in this module's docstrings and comments, so a
    substring check passes against a version where the dependency was removed
    and only the prose survived.
    """
    import ast

    src = (CORE / "app" / "api" / "admin_routes.py").read_text(encoding="utf-8-sig")
    fn = next(n for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.FunctionDef) and n.name == "list_helix_people")
    guards = [
        c.args[0].value
        for d in fn.decorator_list if isinstance(d, ast.Call)
        for kw in d.keywords if kw.arg == "dependencies"
        for dep in getattr(kw.value, "elts", [])
        for c in ast.walk(dep)
        if isinstance(c, ast.Call) and getattr(c.func, "id", None) == "requires"
        and c.args and isinstance(c.args[0], ast.Constant)
    ]
    assert "role.grant" in guards, (
        f"the directory is guarded by {guards}; anyone reaching Helix could "
        f"enumerate the organisation's people")


# --------------------------------------------------------------------------
# Adding a person — the escalation guard
# --------------------------------------------------------------------------

def _add(scope_paths, *, scope_path, role="creator", acting="super_admin"):
    """Drive POST /admin/people with the control plane stubbed out.

    `acting` is WHO IS GRANTING. It defaults to `super_admin` so the existing
    cases keep testing the scope ceiling rather than tripping the role one --
    a Super Admin may grant anything, so scope stays the only variable.
    """
    import uuid

    from app.api import admin_routes
    from app.db.session import Principal

    sent = {}

    class _Res:
        status_code = 201

        def raise_for_status(self): return None
        def json(self): return {"id": "new", "created": True}

    class _Client:
        def post(self, url, **kw):
            sent.update(kw.get("json") or {})
            return _Res()

    real = admin_routes._client
    admin_routes._client = lambda: _Client()
    try:
        p = Principal(user_id=uuid.uuid4(), org_id=uuid.uuid4(),
                      scope_paths=tuple(scope_paths))
        # The same attribute `get_principal` stamps from the control
        # plane's `roles_by_app["helix"]`. Written through object.__setattr__
        # because Principal is frozen -- exactly as deps.py does it.
        object.__setattr__(p, "_dev_role", acting)
        body = admin_routes.NewPersonIn(email="new@x.com", role=role,
                                        scope_path=scope_path)
        out = admin_routes.add_helix_person(body=body, principal=p)
        return out, sent
    finally:
        admin_routes._client = real


def test_a_workspace_admin_cannot_mint_authority_above_itself() -> None:
    """THE ESCALATION THIS GUARD EXISTS FOR.

    `role.grant` is held at a SCOPE. Without the check, a workspace-scoped
    administrator could add somebody as `super_admin` at `org.acme` -- creating
    authority above their own through an ordinary-looking form. Scope is the
    ceiling.
    """
    from app.errors import HelixError

    for scope, role in (("org.acme", "super_admin"),
                        ("org.acme", "creator"),
                        ("org.acme.finance", "creator")):
        try:
            _add(["org.acme.hr"], scope_path=scope, role=role,
                 acting="workspace_admin")
        except HelixError:
            continue
        raise AssertionError(
            f"a workspace admin at org.acme.hr placed someone at {scope} as {role}")


def test_a_workspace_admin_cannot_appoint_another_workspace_admin() -> None:
    """PEER APPOINTMENT IS REFUSED. This test asserted the opposite.

    It read "delegation is not escalation... the ceiling is the scope, not the
    seniority of the role", and that was the rule until the ceiling became
    STRICTLY below. Appointing your own rank is how one compromised holder
    becomes two, and the holder who would notice is the one doing it. A second
    Workspace Admin is the Super Admin's decision, one level up -- exactly as a
    second Super Admin is the control plane's.
    """
    from app.errors import HelixError

    try:
        _add(["org.acme.hr"], scope_path="org.acme.hr",
             role="workspace_admin", acting="workspace_admin")
    except HelixError as exc:
        assert "workspace admin" in str(exc).lower()
        return
    raise AssertionError("a workspace admin appointed a peer")


def test_a_workspace_admin_still_staffs_its_own_workspace() -> None:
    """The ceiling must not make the role useless.

    Everything BENEATH it is still theirs to grant, at their own scope, which
    is the whole job: reviewers and creators are how a workspace gets work
    done.
    """
    for role in ("reviewer", "creator", "consumer"):
        out, sent = _add(["org.acme.hr"], scope_path="org.acme.hr",
                         role=role, acting="workspace_admin")
        assert out["created"] is True
        assert sent["role"] == role
        assert sent["scope_path"] == "org.acme.hr"
        assert sent["app"] == "helix", "the grant must be scoped to Helix"


def test_the_person_is_created_with_their_role_not_without_one() -> None:
    """One call, one transaction. A person with no role can sign in and do nothing."""
    _, sent = _add(["org.acme"], scope_path="org.acme", role="reviewer")
    assert sent["role"] == "reviewer"
    assert sent["scope_path"] == "org.acme"
    assert sent["acting_person_id"], (
        "an unattributed creation is refused by the control plane; sending "
        "nothing would make every add fail with a 422 nobody can act on")


def test_adding_is_guarded_on_role_grant() -> None:
    """PARSED, NOT GREPPED — `role.grant` appears in this module's prose."""
    import ast

    src = (CORE / "app" / "api" / "admin_routes.py").read_text(encoding="utf-8-sig")
    fn = next(n for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.FunctionDef) and n.name == "add_helix_person")
    guards = [
        c.args[0].value
        for d in fn.decorator_list if isinstance(d, ast.Call)
        for kw in d.keywords if kw.arg == "dependencies"
        for dep in getattr(kw.value, "elts", [])
        for c in ast.walk(dep)
        if isinstance(c, ast.Call) and getattr(c.func, "id", None) == "requires"
        and c.args and isinstance(c.args[0], ast.Constant)
    ]
    assert "role.grant" in guards, f"adding a person is guarded by {guards}"


# --------------------------------------------------------------------------
# The ROLE ceiling
#
# Scope was the only ceiling, and the docstring on `add_helix_person` said so
# outright: "THE ROLE IS NOT CHECKED against the caller's own." That leaves a
# Workspace Admin able to grant `super_admin` AT THEIR OWN SCOPE -- which
# passes the scope check -- and `super_admin` holds six dangerous actions
# (`helix.secret.reveal` among them) that `workspace_admin` does not. Granting
# it to yourself at your own workspace is granting yourself what your role
# withholds.
# --------------------------------------------------------------------------

def test_a_workspace_admin_cannot_appoint_a_super_admin_even_at_its_own_scope() -> None:
    """The hole scope alone did not close.

    `org.acme.hr` covers `org.acme.hr`, so the scope check passes and the grant
    went through. This is the self-promotion path: nothing stops the workspace
    admin naming THEMSELVES.
    """
    from app.errors import HelixError

    try:
        _add(["org.acme.hr"], scope_path="org.acme.hr", role="super_admin",
             acting="workspace_admin")
    except HelixError as exc:
        assert "super admin" in str(exc).lower()
        return
    raise AssertionError(
        "a workspace admin minted a super_admin at their own scope -- the "
        "scope check passes here, which is exactly why a role ceiling is needed")


def test_a_super_admin_may_appoint_a_workspace_admin() -> None:
    """The ordinary case the page exists for, and it must keep working.

    A ceiling that also refuses the legitimate grant is not a safer product,
    it is a broken one.
    """
    out, sent = _add(["org.acme"], scope_path="org.acme.hr",
                     role="workspace_admin", acting="super_admin")
    assert out["created"] is True
    assert sent["role"] == "workspace_admin"


def test_a_workspace_admin_may_appoint_creators() -> None:
    """The other half: the same page, used by a workspace admin."""
    out, sent = _add(["org.acme.hr"], scope_path="org.acme.hr",
                     role="creator", acting="workspace_admin")
    assert out["created"] is True
    assert sent["role"] == "creator"


def test_an_unresolved_role_grants_nothing() -> None:
    """FAIL CLOSED.

    `capabilities_for` defaults a missing role to "consumer" for DISPLAY. A
    ceiling that inherited that default would be a ceiling that guesses, and it
    would guess in the direction of letting the grant through.
    """
    from app.errors import HelixError

    for acting in (None, "", "not_a_role"):
        try:
            _add(["org.acme"], scope_path="org.acme", role="consumer",
                 acting=acting)
        except HelixError:
            continue
        raise AssertionError(f"acting role {acting!r} was allowed to grant")


def test_the_ceiling_is_a_rank_not_the_display_tuple() -> None:
    """`reviewer` and `creator` are PEERS -- maker and checker.

    Reading seniority off `HELIX_ROLES` position would make `reviewer` senior
    to `creator`, and the day somebody sorts that tuple alphabetically the
    ceiling silently changes. The rank is declared separately for that reason.
    """
    from app.api.admin_routes import _GRANT_RANK, grantable_roles

    assert _GRANT_RANK["reviewer"] == _GRANT_RANK["creator"], (
        "maker and checker are peers; ranking one above the other lets it "
        "grant the other's role")
    assert "super_admin" not in grantable_roles("workspace_admin")
    assert "workspace_admin" in grantable_roles("super_admin")


def test_super_admin_is_not_grantable_from_the_product_at_all() -> None:
    """NOT EVEN BY A SUPER ADMIN, which is stricter than the rank alone.

    Rank would let a Super Admin appoint a peer, and for every other role that
    is ordinary delegation. `super_admin` is different: it is the only role
    holding the six dangerous actions, there is nothing above it to notice a
    second one appearing, and peer appointment is exactly how one compromised
    holder becomes two. `/admin/matrix` already refuses to EDIT roles for the
    same reason -- "a product surface that could widen a role would let its
    holder widen their own".

    It stays grantable in the control-plane console, which owns roles. This is
    a statement about the PRODUCT surface, not about the model.
    """
    from app.api.admin_routes import grantable_roles

    for actor in ("super_admin", "workspace_admin", "reviewer", "creator", "consumer"):
        assert "super_admin" not in grantable_roles(actor), (
            f"{actor} may grant super_admin from the Helix admin page")


def test_a_super_admin_cannot_appoint_another_super_admin() -> None:
    """The write path agrees with the dropdown.

    A list narrowed only in the UI is the "controls written but never read"
    shape: the page teaches a rule the API does not hold anybody to.
    """
    from app.errors import HelixError

    try:
        _add(["org.acme"], scope_path="org.acme", role="super_admin",
             acting="super_admin")
    except HelixError as exc:
        assert "super admin" in str(exc).lower()
        return
    raise AssertionError("a super admin minted another super admin")


def test_BOTH_write_paths_call_the_same_guard() -> None:
    """PARSED, NOT GREPPED.

    This is the defect's actual shape: the scope check was written inline on
    `add_helix_person` and simply ABSENT from `grant_helix_role`, while the
    docstring claimed scope was the ceiling "everywhere else in this model".
    Two inline copies are what let one of them go missing, so the assertion is
    that both call the shared guard -- not that both mention it.
    """
    import ast

    src = (CORE / "app" / "api" / "admin_routes.py").read_text(encoding="utf-8-sig")
    tree = ast.parse(src)
    for name in ("add_helix_person", "grant_helix_role"):
        fn = next(n for n in ast.walk(tree)
                  if isinstance(n, ast.FunctionDef) and n.name == name)
        calls = {getattr(c.func, "id", None) for c in ast.walk(fn)
                 if isinstance(c, ast.Call)}
        assert "_guard_grant" in calls, (
            f"{name} does not call _guard_grant -- it either has its own copy "
            f"of the rule or, as grant_helix_role did, none at all")

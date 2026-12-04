"""AgentCore stopped issuing tokens. These pin that it stays that way.

Login, signup and SSO moved into the control plane, which is now the sole
issuer for both products. The failure mode to guard against is not a crash --
it is a well-meaning restoration: someone adds `/api/login` back "for
convenience", and there are quietly two issuers again, one of which Helix
cannot verify.

So the assertions are mostly negative. That AgentCore has no login route. That
it does not verify with its own SECRET_KEY any more. That the one place a user
token is decoded goes to the control plane.
"""

from __future__ import annotations

import ast
from pathlib import Path

from conftest import code_of, requires_agentcore

BACKEND = Path(__file__).resolve().parents[1] / "backend" / "base"
API = BACKEND / "agentcore" / "api"
AUTH = BACKEND / "agentcore" / "services" / "auth"
UTILS_PY = AUTH / "utils.py"
IDENTITY_PY = AUTH / "platform_identity.py"


def test_agentcore_has_no_login_module() -> None:
    """api/login.py is gone, not emptied.

    A module that still exists is a module someone re-populates. The routes it
    held are served by the control plane at /platform/v1/auth/*.
    """
    assert not (API / "login.py").exists(), (
        "agentcore/api/login.py is back. Login belongs to the control plane.")


def test_no_router_serves_an_auth_route() -> None:
    """Checked across every api module, not just the one that used to hold them.

    Pinning this to login.py would pass the moment someone recreated /login in
    users.py, which is exactly how a moved endpoint comes back.
    """
    offenders: list[str] = []
    for path in API.rglob("*.py"):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for dec in node.decorator_list:
                if not (isinstance(dec, ast.Call)
                        and getattr(dec.func, "attr", "") in {"post", "get"}):
                    continue
                if not dec.args or not isinstance(dec.args[0], ast.Constant):
                    continue
                route = str(dec.args[0].value).rstrip("/")
                if route in {"/login", "/signup", "/refresh", "/logout",
                             "/azure/sso", "/request-password-reset",
                             "/reset-password", "/direct-password-reset"}:
                    offenders.append(f"{path.name}:{node.lineno} {route}")
    assert not offenders, (
        "AgentCore is issuing credentials again: " + ", ".join(offenders))


def test_the_only_token_decode_goes_to_the_control_plane() -> None:
    """`get_current_user_by_jwt` is the single chokepoint every guarded route
    reaches its user through. It must verify the control plane's RS256 token,
    not a token this service signed itself."""
    src = code_of(UTILS_PY)
    fn = src.split("async def get_current_user_by_jwt")[1].split("\nasync def ")[0]
    assert "verify_platform_token" in fn
    assert "resolve_local_user" in fn
    # The old path: HS256 against auth_settings.SECRET_KEY.
    assert "SECRET_KEY" not in fn, (
        "get_current_user_by_jwt is verifying with AgentCore's own secret again")
    assert "jwt.decode" not in fn, (
        "verification belongs in platform_identity, behind one function")


def test_a_refresh_token_cannot_call_the_api() -> None:
    """Access and refresh are both RS256 and both verify against the same key.
    Only `typ` separates them, so it has to be checked -- otherwise a
    seven-day refresh token reaches every endpoint a ten-minute one does."""
    fn = code_of(UTILS_PY).split("async def get_current_user_by_jwt")[1]
    fn = fn.split("\nasync def ")[0]
    assert "'refresh'" in fn or '"refresh"' in fn


def _identity_helpers():
    """The pure helpers from platform_identity, lifted out and executed.

    Importing the module pulls in httpx, the settings service and the User
    model. These two functions touch none of it, and asserting on their source
    would only prove the source says something.
    """
    tree = ast.parse(IDENTITY_PY.read_text(encoding="utf-8"))
    wanted = {"control_plane_base"}
    fns = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in wanted]
    assert {f.name for f in fns} == wanted
    # `os` is supplied because the lifted function reads the environment; it
    # is the only name it needs from its module scope.
    import os

    from fastapi import HTTPException, status

    # The two names the lifted function needs from its module scope: it reads
    # the environment and it raises rather than guessing.
    ns: dict = {"os": os, "HTTPException": HTTPException, "status": status}
    exec(compile(ast.Module(fns, []), str(IDENTITY_PY), "exec"), ns)
    return ns


def test_it_refuses_to_guess_where_the_control_plane_is(monkeypatch) -> None:
    """A wrong or missing PLATFORM_BASE_URL does not fail loudly -- it fails as
    "every login is rejected", which gets debugged as a password problem. So
    unset must raise rather than default to a guessed host."""
    from fastapi import HTTPException

    ns = _identity_helpers()
    monkeypatch.delenv("PLATFORM_BASE_URL", raising=False)
    monkeypatch.delenv("AGENTCORE_PLATFORM_BASE_URL", raising=False)
    try:
        ns["control_plane_base"]()
    except HTTPException as exc:
        assert exc.status_code == 503
        assert "PLATFORM_BASE_URL" in str(exc.detail)
    else:
        raise AssertionError("unset PLATFORM_BASE_URL must refuse, not guess")

    monkeypatch.setenv("PLATFORM_BASE_URL", "http://localhost:8007/")
    assert ns["control_plane_base"]() == "http://localhost:8007"


def test_every_decode_checks_the_audience_and_the_issuer() -> None:
    """One issuer serves both products. A token minted for Helix verifies
    perfectly against the same key -- audience is the only thing that stops it
    authenticating here.

    Checked per CALL, not by searching the file. There are two verification
    paths now (the shared key and the JWKS fetch), and a substring test passes
    while one of them silently stops checking -- which is exactly what a
    mutation proved.
    """
    tree = ast.parse(IDENTITY_PY.read_text(encoding="utf-8"))
    decodes = [n for n in ast.walk(tree)
               if isinstance(n, ast.Call)
               and getattr(n.func, "attr", "") == "decode"
               and getattr(getattr(n.func, "value", None), "id", "") == "jwt"]
    assert len(decodes) >= 2, f"expected both verification paths, found {len(decodes)}"
    for call in decodes:
        kwargs = {k.arg for k in call.keywords}
        assert "audience" in kwargs, f"jwt.decode at line {call.lineno} ignores audience"
        assert "issuer" in kwargs, f"jwt.decode at line {call.lineno} ignores issuer"
        # options={"verify_aud": False} would satisfy the keyword check while
        # disabling it, so the escape hatch is refused outright.
        for k in call.keywords:
            if k.arg == "options":
                raise AssertionError(
                    f"jwt.decode at line {call.lineno} passes options=, which can "
                    f"switch off the very checks above")


def test_provisioning_does_not_take_the_role_from_the_token() -> None:
    """The control plane authenticates; AgentCore decides what you may do.

    A role claim honoured here would make two sources of truth for authority
    with no way to reconcile them -- and the token is issued by a service that
    does not know AgentCore's permission matrix.
    """
    src = code_of(IDENTITY_PY)
    fn = src.split("async def resolve_local_user")[1]
    assert 'claims.get("role")' not in fn and "claims['role']" not in fn
    assert 'claims.get("permissions")' not in fn
    # The role a new local user gets is decided here, from the root rule --
    # and this asserts THAT, not one spelling of it.
    #
    # It used to pin the exact source text `'root' if is_root else 'consumer'`.
    # The condition was later renamed from `is_root` to `root` so it would stop
    # shadowing the `is_root()` function beside it -- a strictly better name,
    # and this test failed against it while the behaviour was unchanged. That
    # is a false alarm against correct code, which is the corrosive kind: the
    # next person switches the check off. `code_of`'s own docstring records
    # three earlier instances of exactly this in this repository.
    #
    # What matters is that both roles are decided HERE, from the root rule
    # rather than from the token.
    assert '"root"' in fn or "'root'" in fn, (
        'the root role is no longer assigned in resolve_local_user')
    assert '"consumer"' in fn or "'consumer'" in fn, (
        'the default role is no longer assigned in resolve_local_user')
    assert 'is_root(' in fn, (
        'resolve_local_user no longer consults the root rule -- if the role '
        'is decided elsewhere now, this test must follow it')


def test_root_is_reasserted_on_every_request_not_only_at_creation() -> None:
    """PLATFORM_ROOT_EMAIL is meant to answer "who owns this deployment", not
    to seed a row once. An administrator can demote any row, including that
    one, and the owner would have no way back in."""
    fn = code_of(IDENTITY_PY).split("async def resolve_local_user")[1]
    # code_of unparses the AST, which normalises string quotes -- the source
    # says "root" and this sees 'root'.
    assert "normalize_role(user.role) != 'root'" in fn


@requires_agentcore
def test_consumer_can_reach_the_dashboard_it_is_promised() -> None:
    """Self-signup lands on `consumer`, and the shell promises chat AND a
    dashboard. If the matrix loses view_dashboard, the promise silently becomes
    false for every new account."""
    from agentcore.services.auth.permissions import ROLE_PERMISSIONS

    consumer = set(ROLE_PERMISSIONS["consumer"])
    assert {"view_dashboard", "view_orchastration_page", "interact_agents"} <= consumer


@requires_agentcore
def test_consumer_is_still_the_narrowest_role() -> None:
    """Adding a key is one edit away from adding twenty. `consumer` exists to
    be the floor; it must not quietly acquire admin surface."""
    from agentcore.services.auth.permissions import ROLE_PERMISSIONS

    consumer = set(ROLE_PERMISSIONS["consumer"])
    forbidden = {"view_admin_page", "view_access_control_page", "publish_release",
                 "view_control_panel", "delete_project", "retire_model"}
    assert not (consumer & forbidden), consumer & forbidden
    assert len(consumer) <= 8, f"consumer has grown to {len(consumer)} keys"


def test_the_runtime_matrix_change_carries_a_migration() -> None:
    """ROLE_PERMISSIONS and agentcore_role_permission are two copies of one
    fact, and Gate G1 measures the distance between them."""
    versions = BACKEND / "agentcore" / "alembic" / "versions"
    grants = [p for p in versions.glob("*.py")
              if "view_dashboard" in p.read_text(encoding="utf-8")
              and "consumer" in p.read_text(encoding="utf-8")]
    assert grants, ("consumer gained view_dashboard in permissions.py with no "
                    "migration granting it in the database")
    body = grants[0].read_text(encoding="utf-8")
    assert "def downgrade" in body and "DELETE FROM agentcore_role_permission" in body
    assert "NOT EXISTS" in body, "the grant must be idempotent"


# --------------------------------------------------------------------------
# The shared signing key.
#
# PLATFORM_SIGNING_KEY_FILE points AgentCore at the control plane's PRIVATE
# key so it can verify offline. That was chosen deliberately, over fetching the
# published JWKS, and it means the exposure is real: whoever reads that file
# can mint a token for any person in either product.
#
# What these pin is the one mitigation that IS in the code -- AgentCore keeps
# the public half and nothing else. It does not undo the exposure. It means
# forging a token requires reading the file rather than calling something
# AgentCore already carries.
# --------------------------------------------------------------------------
def test_agentcore_keeps_only_the_public_half() -> None:
    src = code_of(IDENTITY_PY)
    fn = src.split("def _shared_public_key")[1].split("\nasync def ")[0]
    assert "public_key()" in fn, "the private key must be reduced immediately"
    assert "PublicFormat.SubjectPublicKeyInfo" in fn
    # The private key must never leave the function. Serialising it is the way
    # that would happen, so those are the names to look for -- "return private"
    # is NOT one of them, because `return private.public_key()...` is exactly
    # what correct code says.
    for leak in ("private_bytes", "PrivateFormat", "NoEncryption"):
        assert leak not in fn, f"_shared_public_key exposes the private key: {leak}"
    returns = [ln.strip() for ln in fn.splitlines() if ln.strip().startswith("return ")]
    assert returns, "no return statement found"
    assert all(r == "return None" or "public_key()" in r for r in returns), returns


def test_agentcore_has_no_way_to_sign_a_platform_token() -> None:
    """A verifier that can also sign is an issuer.

    AgentCore still signs its OWN api-key tokens with its own HS256 secret --
    that is a different mechanism and out of scope here. What must not exist is
    any path that signs with the CONTROL PLANE's key.
    """
    src = code_of(IDENTITY_PY)
    assert "jwt.encode" not in src, (
        "platform_identity signs something. It verifies; the control plane issues.")
    assert "sign(" not in src


def test_an_unreadable_key_file_refuses_rather_than_falling_back() -> None:
    """Silently falling through to the JWKS fetch would mean the same token
    verifies against different keys depending on whether a file happened to be
    readable that day, and nobody would know which."""
    fn = code_of(IDENTITY_PY).split("def _shared_public_key")[1].split("\nasync def ")[0]
    assert "HTTPException" in fn and "503" in fn


def test_the_jwks_path_survives_as_the_fallback() -> None:
    """Deleting it would make the shared key mandatory, and the shared key is
    the thing we would like to be able to stop using."""
    src = code_of(IDENTITY_PY)
    assert "_jwks(" in src and "well-known/jwks.json" in src
    verify = src.split("async def verify_platform_token")[1].split("\nasync def ")[0]
    assert "_shared_public_key()" in verify and "await _jwks()" in verify

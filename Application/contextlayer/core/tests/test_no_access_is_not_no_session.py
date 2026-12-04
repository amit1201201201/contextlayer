"""Signed in but not entitled here must NOT look like signed out.

    contextlayer/core/.venv/Scripts/python -m pytest \
        contextlayer/core/tests/test_no_access_is_not_no_session.py -q

THE DEFECT, reported as "when i try to signin in helix then it throwing back to
sign in page".

`_principal_from_platform_cookie` decodes the platform token, checks its
audience and issuer, confirms the session is live, asks the control plane where
this person acts -- and when the answer is "nowhere", returned None. None means
"not our session", so the request fell through and ended as

    401 identity.no_session      "Not signed in."

which is the same answer given to somebody with no cookie at all. The SPA reads
401 as an expired session, clears it and redirects to sign-in. The person signs
in again -- successfully, because their credentials are fine -- arrives with a
fresh valid token, holds no binding, and gets the same 401. Round it goes.

An infinite sign-in loop that reads as broken authentication and is in fact
correct authorisation with no vocabulary to express itself.

WHAT MUST BE TRUE INSTEAD:

  * the two cases carry DIFFERENT codes, or no client can tell them apart;
  * the entitlement case is 403, because re-authenticating cannot fix it --
    somebody has to add them to an organisation, which is an operator's act;
  * the original refusal is unchanged. Helix still must not invent a tenant to
    put them in. Only how it SAYS so has changed.
"""
from __future__ import annotations

import pathlib
import sys

import pytest

CORE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE))


def test_the_two_refusals_do_not_share_a_code() -> None:
    """The property the whole fix rests on."""
    from app.errors import no_product_access

    err = no_product_access()
    assert err.code == "identity.no_product_access"
    assert err.code != "identity.no_session", (
        "a client cannot distinguish 'sign in again' from 'ask an operator' "
        "when both arrive under one code -- which is the loop")


def test_it_is_403_not_401() -> None:
    """401 invites a retry that cannot possibly succeed.

    The status IS the instruction: 401 means "authenticate", and this person
    already did. 403 means "you are known and still may not", which is the
    truth and is what stops the SPA clearing a perfectly good session.
    """
    from app.errors import no_product_access

    assert no_product_access().status == 403


def test_the_message_says_who_can_fix_it() -> None:
    """A refusal nobody can act on is a dead end with better manners."""
    from app.errors import no_product_access

    text = f"{no_product_access().message} {no_product_access().remediation}".lower()
    assert "organisation" in text or "organization" in text
    assert "again will not" in text or "operator" in text, (
        "the remediation must say that signing in again changes nothing, "
        "because trying that is exactly what the person will do next")


def test_the_resolver_raises_rather_than_returning_none() -> None:
    """PARSED, NOT GREPPED.

    `no_product_access` also appears in this module's prose. A substring check
    would pass against a version where the raise had been reverted to `return
    None` and only the comment survived -- which is precisely the shape of the
    original bug.
    """
    import ast

    src = (CORE / "app" / "api" / "deps.py").read_text(encoding="utf-8-sig")
    fn = next(n for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.FunctionDef)
              and n.name == "_principal_from_platform_cookie")

    # Find `if not orgs:` and assert its body RAISES.
    for node in ast.walk(fn):
        if (isinstance(node, ast.If)
                and isinstance(node.test, ast.UnaryOp)
                and isinstance(node.test.op, ast.Not)
                and getattr(node.test.operand, "id", None) == "orgs"):
            raises = [n for n in ast.walk(node) if isinstance(n, ast.Raise)]
            assert raises, (
                "`if not orgs:` returns instead of raising — an entitlement "
                "refusal is falling through to 401 identity.no_session again")
            names = {
                n.func.id for r in raises for n in ast.walk(r)
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
            }
            assert "no_product_access" in names, f"raises {names} instead"
            return
    pytest.fail("`if not orgs:` is gone from _principal_from_platform_cookie")


def test_the_spa_checks_the_new_code_before_treating_it_as_expired() -> None:
    """Order matters, and getting it wrong restores the loop silently.

    `isUnauthenticated` is true for the 401 family. If the generic check runs
    first, the specific one is unreachable and the session is cleared exactly
    as before -- with the new error code sitting unused in the codebase.
    """
    ts = (CORE.parents[1] / "frontend" / "src" / "contextlayer" / "lib"
          / "session.ts")
    if not ts.exists():
        pytest.skip("frontend not present in this checkout")
    src = ts.read_text(encoding="utf-8")

    assert "identity.no_product_access" in src, (
        "the SPA never looks for the code, so every no-access response is "
        "still handled as an expired session")
    specific = src.index("identity.no_product_access")
    generic = src.index("error.isUnauthenticated")
    assert specific < generic, (
        "`isUnauthenticated` is checked first and swallows the 403 family's "
        "sibling — the specific branch is dead code and the loop is back")


def test_the_shell_renders_rather_than_redirects() -> None:
    """The redirect is the loop. It must not fire for this state."""
    shell = (CORE.parents[1] / "frontend" / "src" / "contextlayer" / "shell"
             / "AppShell.tsx")
    if not shell.exists():
        pytest.skip("frontend not present in this checkout")
    src = shell.read_text(encoding="utf-8")

    assert "status === 'no_access'" in src, (
        "the shell has no branch for no_access, so it falls through to the "
        "anonymous path and redirects to sign-in")

    # The guard that leaves the application must cover ONLY the two states
    # that signing in can actually fix.
    line = next(ln for ln in src.splitlines()
                if "status !== 'anonymous'" in ln and "return" in ln)
    assert "no_access" not in line, (
        "the sign-in redirect fires for no_access — that is the loop itself")

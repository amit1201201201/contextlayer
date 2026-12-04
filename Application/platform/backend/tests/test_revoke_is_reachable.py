"""A product that can GRANT a role must be able to take it back.

    PLATFORM_DATABASE_URL=... PYTHONPATH=platform/backend \
      python platform/backend/tests/test_revoke_is_reachable.py

THE DEFECT. `POST /orgs/{id}/bindings` was widened to
`require_service_or_operator` so products could grant roles. Its sibling
`DELETE /orgs/{id}/bindings/{binding_id}` was left on `require_operator` -- a
HUMAN session. A service key is not one, so every revocation attempted by a
product returned 401 `no_credential`.

The effect was one-way access: Helix's admin page could hand out a role and
never remove it, and its Revoke button failed every single time it was
pressed. Removing access meant opening the control-plane console.

Found by pressing the button in a browser. No test covered it, and no test
could have been expected to: the surface that reaches this route did not exist
when the route was written.

THIS IS THE THIRD INSTANCE OF THE SAME SHAPE:

  * `GET /orgs/{id}/bindings` -- services got 401 forever, so AgentCore
    resolved EVERY department to "no admin";
  * `GET /rbac/matrix` -- would have 401'd the console that reads it;
  * this one.

The pattern is a route whose only imagined caller was an operator console,
guarded accordingly, and later reached by a product. So this file asserts the
GUARD across the whole binding lifecycle rather than only on the route that was
broken -- the next one added should fail here before it ships.

WHY ATTRIBUTION IS PART OF THE SAME CHANGE. `revoked_by` was read from
`operator["person_id"]`, which a service caller does not have. Widening the
guard without addressing that would have raised KeyError on the first service
call, or -- worse, if written defensively -- recorded an anonymous revocation.
`revoked_by` is the half of the record an access review reads, so an
unattributed revocation is REFUSED, exactly as an unattributed grant is.
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _loop_policy  # noqa: F401,E402  -- psycopg + Windows

PASS = FAIL = 0

SRC = (Path(__file__).resolve().parents[1] / "app" / "api" / "tenancy.py").read_text(
    encoding="utf-8")
TREE = ast.parse(SRC)

#: Every route that reads or writes a binding. A console is not the only caller
#: of any of them any more.
LIFECYCLE = {
    "create_binding": "grant a role",
    "revoke_binding": "take it back",
    "list_bindings": "list what is held",
    "bindings_at_scope": "resolve who administers a scope",
    "list_principals": "find the person to grant to",
}


def chk(cond: bool, m: str, d: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok    {m}")
    else:
        FAIL += 1
        print(f"  FAIL  {m}")
        if d:
            print(f"        {d}")


def _guard_of(fn_name: str) -> str | None:
    """The dependency a handler is guarded by. **Parsed, not grepped.**

    `require_operator` appears in this module's prose and in the imports, so a
    substring check reports it present on a handler that no longer uses it.
    """
    fn = next((n for n in ast.walk(TREE)
               if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
               and n.name == fn_name), None)
    if fn is None:
        return None
    for arg, default in zip(
        fn.args.args[-len(fn.args.defaults):] if fn.args.defaults else [],
        fn.args.defaults,
    ):
        if (isinstance(default, ast.Call)
                and getattr(default.func, "id", None) == "Depends"
                and default.args):
            name = getattr(default.args[0], "id", None)
            if name and name.startswith("require_"):
                return name
    for arg in fn.args.kwonlyargs:
        pass
    return None


def main() -> int:
    print("=== every binding route admits the product that calls it ===")
    for fn, what in LIFECYCLE.items():
        guard = _guard_of(fn)
        chk(guard == "require_service_or_operator",
            f"{fn} ({what}) admits a service",
            f"guarded by {guard!r}. A product using a service key gets 401 on "
            f"every call, and the failure looks like 'nothing is there' rather "
            f"than 'you may not'.")

    print("=== ...and an unattributed write is refused, not written as NULL ===")
    for fn, field in (("create_binding", "no_grantor"), ("revoke_binding", "no_revoker")):
        node = next(n for n in ast.walk(TREE)
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and n.name == fn)
        codes = {c.value for c in ast.walk(node)
                 if isinstance(c, ast.Constant) and isinstance(c.value, str)}
        chk(field in codes,
            f"{fn} refuses an unattributed write ({field})",
            "a governed act with nobody's name on it is what an access review "
            "cannot answer")

    print("=== the acting person actually reaches the column ===")
    node = next(n for n in ast.walk(TREE)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                and n.name == "revoke_binding")
    body = ast.get_source_segment(SRC, node) or ""
    chk("acting_person_id" in body and "revoked_by" in body,
        "revoked_by is written from the acting person",
        "the guard was widened but the attribution was not, so a service call "
        "either raises KeyError or records an anonymous revocation")
    chk('operator["person_id"]' not in body,
        "the handler no longer indexes a key a service caller lacks",
        "require_service_or_operator returns {'kind': 'service'} with no "
        "person_id; indexing it is a 500 on the first real call")

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())

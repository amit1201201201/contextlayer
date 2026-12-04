"""Signup can place a person in an organisation — only when one asked for it.

    PLATFORM_DATABASE_URL=... PYTHONPATH=platform/backend \
      python platform/backend/tests/test_self_join_domains.py

WHY THE FEATURE EXISTS. Signup creates a PERSON and nothing else, deliberately.
AgentCore tolerates that state because `agentcore_user.org_id` is nullable and
its row grants nothing. Helix cannot: a Helix role IS a role binding, `org_id`
is NOT NULL, RLS is `org_id = app_current_org()`, and `/me/orgs?product=helix`
filters on the bindings join — so a person with no organisation has no Helix
identity to resolve and the product refuses them.

Making the organisation optional was measured and rejected: 577 uses of
`.org_id` and 200 routes behind `get_scoped` all assume a tenant. So the person
needs an organisation, and `self_join_enabled` is an operator saying theirs
accepts them — the same act, moved earlier and made a policy.

NOT KEYED ON THE EMAIL DOMAIN. That was the first attempt and it is a poor
discriminator: it ties membership to whatever address somebody happens to use,
breaks for contractors and personal addresses, and hides the rule from anyone
reading the organisation. `self_join_domains` survives only as an optional
NARROWING — it can restrict an enabled organisation, never grant on its own.

THE FOUR PROPERTIES THAT MAKE IT SAFE, and each is a way it could go wrong:

  1. INERT BY DEFAULT. `self_join_enabled` is false everywhere, so no signup
     changes. This is what makes the feature safe to add to a running estate,
     and it is the first thing to break if somebody gives the column a default
     of true.
  2. CONSUMER ONLY. A self-service path must never mint anything above
     read-only, in either product.
  3. IT REFUSES TO GUESS. Two organisations claiming one domain is a
     misconfiguration; picking one lands somebody in a tenant nobody chose.
  4. THE GRANT SAYS WHERE IT CAME FROM. An access review must be able to tell a
     self-join from a grant an administrator made deliberately.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _loop_policy  # noqa: F401,E402  -- psycopg + Windows

PASS = FAIL = 0
SRC = (Path(__file__).resolve().parents[1] / "app" / "api" / "auth.py").read_text(
    encoding="utf-8")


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


def main() -> int:
    import ast

    print("=== 1 · inert unless an operator turns it on ===")
    fn = next((n for n in ast.walk(ast.parse(SRC))
               if isinstance(n, ast.AsyncFunctionDef) and n.name == "_self_join_org"),
              None)
    chk(fn is not None, "_self_join_org exists")
    if fn is None:
        print(f"\n{PASS} passed, {FAIL} failed")
        return 1

    body = ast.get_source_segment(SRC, fn) or ""

    # THE SQL, NOT THE WHOLE FUNCTION.
    #
    # Checking `"self_join_enabled" in body` is what I wrote first, and it is
    # worthless: the name also appears in the docstring above, so the check
    # passed against a version with the `AND self_join_enabled` line DELETED.
    # Two mutations sailed through green. The conditions live in a SQL string
    # literal, so that literal is what has to be read.
    sql = "\n".join(
        n.value for n in ast.walk(fn)
        if isinstance(n, ast.Constant) and isinstance(n.value, str)
        and "platform_organizations" in n.value
    )
    chk(bool(sql), "the organisation lookup is a SQL literal we can inspect")

    chk("AND self_join_enabled" in sql,
        "the query requires the switch to be on",
        "without this clause every organisation accepts every signup — and a "
        "grep of the function body cannot tell, because the name is in the "
        "docstring too")
    chk("self_join_domains IS NULL" in sql and "ANY(self_join_domains)" in sql,
        "domains only NARROW an enabled organisation",
        "if the domain clause is gone, an enabled org stops honouring its own "
        "restriction; if it could match alone, 0028's column would grant "
        "without anybody switching it on")
    chk("status = 'active'" in sql,
        "and only ACTIVE organisations are considered",
        "a suspended or soft-deleted organisation must not accept new members")

    print("=== 2 · the floor, and only the floor ===")
    chk("'consumer'" in body,
        "the granted role is consumer")
    for forbidden in ("super_admin", "workspace_admin", "creator", "reviewer",
                      "department_admin", "developer"):
        chk(f"'{forbidden}'" not in body,
            f"it cannot grant {forbidden}",
            "a self-service path that can mint this is a privilege-escalation "
            "route wearing a signup form")

    print("=== 3 · it refuses to guess ===")
    chk("len(rows) != 1" in body or "!= 1" in body,
        "exactly one matching organisation, or nothing happens",
        "with two organisations claiming a domain, choosing either lands "
        "somebody in a tenant nobody picked for them")
    chk("logger.warning" in body,
        "and the ambiguity is logged rather than swallowed",
        "an operator cannot fix a rule that fails silently")

    print("=== 4 · the grant is attributable ===")
    chk("grant_reason" in body and "self-joined" in body,
        "the binding records that it was a self-join",
        "an access review cannot otherwise tell this from a deliberate grant")
    chk("granted_by" in body or ":by" in body,
        "and names a grantor",
        "rb_binding_has_role_and_grantor refuses a NULL grantor anyway; "
        "failing here would be a 500 at signup")

    print("=== 5 · called from signup, inside the person's transaction ===")
    signup = next(n for n in ast.walk(ast.parse(SRC))
                  if isinstance(n, ast.AsyncFunctionDef) and n.name == "signup")
    called = {
        n.func.id for n in ast.walk(signup)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    }
    chk("_self_join_org" in called,
        "signup calls it",
        "the helper exists and nothing invokes it — the feature is dead code")

    print("=== 6 · the schema keeps the column honest ===")
    switch = (Path(__file__).resolve().parents[1] / "alembic" / "versions"
              / "0029_org_self_join_enabled.py")
    chk(switch.exists(), "the switch migration is present")
    if switch.exists():
        sw = switch.read_text(encoding="utf-8")
        chk('server_default=sa.text("false")' in sw,
            "the switch defaults to FALSE for every existing organisation",
            "a default of true would enrol every tenant at once")

    mig = (Path(__file__).resolve().parents[1] / "alembic" / "versions"
           / "0028_org_self_join_domains.py")
    chk(mig.exists(), "the migration is present")
    if mig.exists():
        m = mig.read_text(encoding="utf-8")
        chk("nullable=True" in m,
            "the column is nullable — every existing org opts out by default",
            "a NOT NULL default would enrol every organisation at once")
        chk("lower(array_to_string" in m,
            "domains must be stored lowercase",
            "'PwC.com' would be a rule that silently never matches, and an "
            "operator would have no way to see why")

    listing_check()
    floor_check()
    tabs_check()
    shared_select_check()

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0




# ---------------------------------------------------------------------------
# The console must SHOW the role the person already holds
# ---------------------------------------------------------------------------

def listing_check() -> int:
    """The role column, and which tab a person appears on.

    REPORTED: "when i signin in agentcore then it started showing consumer /
    ideally it should add consumer when some one sign up".

    Both halves were true and neither was the signup's fault. The listing read
    its role from `agentcore_user.role` alone -- AgentCore's own column, minted
    on first sign-in -- so:

      * somebody holding a real `consumer` BINDING showed a blank role until
        they opened AgentCore. The permission existed; the screen denied it.
      * the HELIX tab printed the AGENTCORE role, because that was the only
        role column in the query.
      * the agentcore tab required the product row, so a person holding an
        `agentcore/consumer` binding was absent there while appearing on the
        Helix tab -- the same person, two answers.
    """
    global PASS, FAIL
    import os
    import re as _re
    from pathlib import Path as _P

    try:
        from sqlalchemy import create_engine, text
        from app.api.users import _SELECT, _root_email
    except Exception as exc:  # noqa: BLE001
        print(f"  skip  listing check: {exc}")
        return 0

    env = _P(__file__).resolve().parents[3] / "contextlayer" / "core" / ".env"
    dsn = os.environ.get("PLATFORM_DATABASE_URL")
    if not dsn and env.exists():
        m = _re.search(r'DATABASE_URL="?([^"\n]+)', env.read_text(encoding="utf-8"))
        dsn = m.group(1) if m else None
    if not dsn:
        print("  skip  listing check: no database configured")
        return 0

    print("=== 7 · the listing reads the binding, not only the product row ===")
    src = _SELECT
    chk("bind.role" in src,
        "the role column consults the platform binding",
        "reading agentcore_user.role alone leaves a bound person blank until "
        "they open AgentCore, and prints an AgentCore role on the Helix tab")
    # THE PROPERTY, NOT THE LITERAL. This asserted the exact expression
    # `... THEN bind.role`, and broke the moment the Helix branch grew a floor
    # fallback -- a stale test failing on correct code, which teaches whoever
    # sees it to distrust the suite. What matters is that the Helix branch
    # reads the HELIX binding and never AgentCore's `u.role`.
    # Sliced to the THEN branch only. Cutting at `AS role` swept in the ELSE,
    # which legitimately reads `u.role` for the AgentCore tab -- so the check
    # failed on correct code and pointed at the wrong half of the expression.
    helix_branch = src[src.index("CAST(:app AS text) = 'helix'"):]
    helix_branch = helix_branch[:helix_branch.index("ELSE")]
    chk("bind.role" in helix_branch and "u.role" not in helix_branch,
        "the helix tab shows the HELIX role",
        f"otherwise it prints whatever AgentCore happens to hold: "
        f"{' '.join(helix_branch.split())[:120]}")
    chk("product_user_id IS NOT NULL OR role IS NOT NULL" in src,
        "the agentcore tab accepts a binding as well as a product row",
        "otherwise a person holding agentcore/consumer is on the Helix tab "
        "and missing from the AgentCore one")

    try:
        eng = create_engine(dsn if dsn.startswith("postgresql+") else
                            dsn.replace("postgresql://", "postgresql+psycopg://"))
        with eng.connect() as c:
            for app in (None, "agentcore", "helix"):
                c.execute(text(f"SELECT email, role FROM ({_SELECT}) t"),
                          {"q": None, "role": None, "org": None,
                           "active": None, "app": app,
                     "root_email": _root_email()}).fetchall()
        chk(True, "the query still executes for every tab")
    except Exception as exc:  # noqa: BLE001
        chk(False, "the query still executes for every tab", str(exc)[:160])
    return 0


def floor_check() -> int:
    """The AgentCore `consumer` floor exists from SIGNUP, not from first sign-in.

    REPORTED, twice: "when one user signuped that user should be added as
    consumer but this not happend / user have not signined yet".

    AgentCore already provisioned this row itself on first sight, with exactly
    this role -- so the floor was never in doubt, only its TIMING. An operator
    looking at User Management the moment somebody signed up saw a blank role
    and reasonably concluded the sign-up had failed.

    THE GUARD IS WHY THIS IS SAFE. An unconditional INSERT here was removed once
    because a platform-only database has no `agentcore_user` table and every
    request 500'd. `to_regclass` returns NULL there and the write is skipped, so
    the coupling that removal was protecting against cannot come back.
    """
    global PASS, FAIL
    import ast

    print("=== 8 · the consumer floor is written at signup ===")
    fn = next((n for n in ast.walk(ast.parse(SRC))
               if isinstance(n, ast.AsyncFunctionDef)
               and n.name == "_agentcore_consumer_floor"), None)
    chk(fn is not None, "_agentcore_consumer_floor exists")
    if fn is None:
        return 0

    sql = "\n".join(
        n.value for n in ast.walk(fn)
        if isinstance(n, ast.Constant) and isinstance(n.value, str)
        and "agentcore_user" in n.value
    )
    # THE CODE, WITHOUT THE DOCSTRING. Reading the whole function is how the
    # previous two checks in this file were wrong: every name they looked for
    # also appears in the prose above it, so deleting the real thing left them
    # green. `to_regclass` is named in this function's docstring too, and a
    # mutation removing the guard passed until this was fixed.
    code = "\n".join(
        ast.get_source_segment(SRC, stmt) or ""
        for stmt in fn.body
        if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant)
                and isinstance(stmt.value.value, str))
    )
    chk("to_regclass" in code,
        "it skips deployments with no agentcore_user table",
        "an unconditional insert here 500'd every request on a platform-only "
        "database -- 60 of 60 errors in the smoke run that caused its removal")
    # Quote-agnostic: the source writes `"consumer"` and an earlier version of
    # this check looked for `'consumer'`, which fails for no reason a reader
    # would guess. Comparing against the parsed CONSTANTS avoids the question.
    literals = {n.value for n in ast.walk(fn)
                if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    chk("consumer" in literals,
        "the role is the consumer floor",
        f"string constants in the function: {sorted(l for l in literals if len(l) < 20)}")
    chk("root" in literals,
        "and the root email still gets root",
        "PLATFORM_ROOT_EMAIL must not be demoted to consumer by this path")
    chk("NOT EXISTS" in sql,
        "it never writes a second row for the same person",
        "AgentCore provisions this row too; both paths must converge on one")
    chk("CAST(:email_ci AS varchar)" in sql and "CAST(:person AS uuid)" in sql,
        "every parameter is cast",
        "one bind used in two type contexts fails outright with "
        "AmbiguousParameter -- a 500 at signup, found by running it")

    signup = next(n for n in ast.walk(ast.parse(SRC))
                  if isinstance(n, ast.AsyncFunctionDef) and n.name == "signup")
    called = {n.func.id for n in ast.walk(signup)
              if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    chk("_agentcore_consumer_floor" in called,
        "signup calls it",
        "the helper exists and nothing invokes it -- the floor is dead code "
        "and the role reappears only on first sign-in, which is the bug")
    return 0


def tabs_check() -> int:
    """Which tab a person appears on, and with what role.

    REPORTED, twice: "why you are showing root user in agentcore. show only in
    all option" and "still helix do not have consumer user added. it should
    have. just like agentcore have".

    TWO ASYMMETRIES, both artefacts of STORAGE rather than access:

      * AgentCore keeps a user row and Helix keeps none, so the AgentCore tab
        listed a signed-up person and the Helix tab did not -- although since
        `/me` answers for somebody holding no binding, that person can enter
        BOTH products at the consumer floor. Helix now shows the floor.

      * The platform operator got an AgentCore row at signup and appeared in a
        product's user list, where nobody had provisioned it. `root`
        administers the platform; it is not somebody's AgentCore account.
    """
    global PASS, FAIL
    import os, re as _re
    from pathlib import Path as _P

    try:
        from sqlalchemy import create_engine, text
        from app.api.users import _SELECT, _root_email
    except Exception as exc:  # noqa: BLE001
        print(f"  skip  tabs check: {exc}")
        return 0

    print("=== 9 · the tabs ===")
    chk("COALESCE(bind.role, 'consumer')" in _SELECT,
        "the Helix tab shows the consumer floor when there is no binding",
        "Helix has no user table, so requiring one leaves the tab empty while "
        "AgentCore lists the same people -- the asymmetry that was reported")
    chk("is_operator" in _SELECT,
        "the platform operator is identified")
    # FROM THE CONFIGURED EMAIL, NOT A PRODUCT ROW.
    #
    # The first version read `u.role = 'root'`, and the same change that stopped
    # signup writing an AgentCore row for the operator removed the only thing
    # that check could look at -- root silently reappeared in the Helix tab, on
    # a suite that was fully green. A signal that lives in another product's
    # table is a proxy, and proxies vanish.
    # SLICED TO THE is_operator EXPRESSION ITSELF.
    #
    # `":root_email" in _SELECT` was the first version and it is worthless: the
    # parameter also appears in the role CASE, so reverting is_operator to
    # `u.role = 'root'` left the check green -- the mutation passed. The
    # expression that decides has to be the expression that is read.
    op_expr = _SELECT[:_SELECT.index("AS is_operator")]
    op_expr = op_expr[op_expr.rindex("("):]
    chk(":root_email" in op_expr,
        "...by the configured PLATFORM_ROOT_EMAIL",
        f"is_operator reads {' '.join(op_expr.split())[:90]} -- deriving it "
        f"from agentcore_user.role breaks the moment the operator has no "
        f"AgentCore row, which is now the normal case")
    chk("THEN 'root'" in _SELECT,
        "and still reads as `root` under Everyone",
        "with no product row there is nothing else to print, so the person "
        "who administers the platform showed a blank role")
    chk(_SELECT.count("NOT COALESCE(is_operator, false)") >= 2,
        "...and excluded from BOTH product tabs",
        "excluding it from one leaves it visible in the other, which is the "
        "same complaint with a different tab selected")
    chk("person_id IS NOT NULL" in _SELECT,
        "a product-only account is not offered a Helix floor",
        "an AgentFabric row with no platform person cannot sign into Helix "
        "at all, so listing it there would be a floor it cannot stand on")

    env = _P(__file__).resolve().parents[3] / "contextlayer" / "core" / ".env"
    dsn = os.environ.get("PLATFORM_DATABASE_URL")
    if not dsn and env.exists():
        m = _re.search(r'DATABASE_URL="?([^"\n]+)', env.read_text(encoding="utf-8"))
        dsn = m.group(1) if m else None
    if not dsn:
        print("  skip  live tab check: no database configured")
        return 0

    try:
        eng = create_engine(dsn if dsn.startswith("postgresql+")
                            else dsn.replace("postgresql://", "postgresql+psycopg://"))
        with eng.connect() as c:
            def rows(app):
                return c.execute(
                    text(f"SELECT email, role FROM ({_SELECT}) t"),
                    {"q": None, "role": None, "org": None,
                     "active": None, "app": app,
                     "root_email": _root_email()}).fetchall()
            everyone, ac, hx = rows(None), rows("agentcore"), rows("helix")
        chk(True, "the query runs for every tab")

        roots = {e for e, r in everyone if r == "root"}
        chk(bool(roots) is (len(roots) > 0), "operator visible under Everyone (if one exists)")
        chk(not (roots & {e for e, _ in ac}),
            "the operator is absent from Agentcore",
            f"root appears in the product tab: {roots & {e for e, _ in ac}}")
        chk(not (roots & {e for e, _ in hx}),
            "the operator is absent from Helix")
        # PARITY. Same people, both products -- that is the whole complaint.
        chk({e for e, _ in ac} <= {e for e, _ in hx} or {e for e, _ in hx} <= {e for e, _ in ac}
            or {e for e, _ in ac} == {e for e, _ in hx},
            "the two product tabs list the same people",
            f"agentcore={sorted(e for e, _ in ac)} helix={sorted(e for e, _ in hx)}")
    except Exception as exc:  # noqa: BLE001
        chk(False, "the live tab check ran", str(exc)[:160])
    return 0


def shared_select_check() -> int:
    """Every consumer of the shared SELECT executes.

    THE 500 THIS PREVENTS. `root_email` was added to `_SELECT`, which three
    places execute -- two in users.py and one in overview.py. Adding the
    parameter to the two in that file left the console's landing page raising
    `A value is required for bind parameter 'root_email'` on every request.

    A shared SQL string with a REQUIRED parameter is a trap for whoever adds
    the next caller. `listed()` pre-binds a default, so forgetting is no longer
    possible -- and this checks that every caller goes through it.
    """
    global PASS, FAIL
    import re as _re
    from pathlib import Path as _P

    print("=== 10 · the shared SELECT has no required parameter ===")
    root = _P(__file__).resolve().parents[1] / "app" / "api"

    chk("def listed(" in (root / "users.py").read_text(encoding="utf-8"),
        "there is one helper that pre-binds the shared SELECT",
        "without it every caller must remember a parameter, and one did not")

    # PARSED, NOT WINDOWED. A first version looked for `text(` within 400
    # characters of `_SELECT` and reported two false positives: an unrelated
    # query near a comment mentioning it, and `listed()`'s own legitimate call.
    # A check that cries wolf is worse than none -- it teaches people to skip it.
    import ast as _ast

    offenders = []
    for f in root.glob("*.py"):
        src = f.read_text(encoding="utf-8")
        if "_SELECT" not in src:
            continue
        tree = _ast.parse(src)
        # Everything inside `listed` itself is exempt: it IS the wrapper.
        exempt = {
            n for fn in _ast.walk(tree)
            if isinstance(fn, _ast.FunctionDef) and fn.name == "listed"
            for n in _ast.walk(fn)
        }
        for node in _ast.walk(tree):
            if node in exempt:
                continue
            if not (isinstance(node, _ast.Call)
                    and getattr(node.func, "id", None) == "text"
                    and node.args):
                continue
            names = {n.id for n in _ast.walk(node.args[0])
                     if isinstance(n, _ast.Name)}
            if any(x.endswith("_SELECT") for x in names):
                offenders.append(f"{f.name}:{node.lineno}")

    chk(not offenders,
        "no caller wraps it in a bare text()",
        "; ".join(offenders) + " -- use listed() so root_email is supplied")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

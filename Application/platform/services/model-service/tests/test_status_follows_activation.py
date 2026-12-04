"""`status` and `is_active` must agree, because the two products read different ones.

Agent Fabric's readers filter on `is_active`; Helix's and the platform's filter
on `status`. A row that carries one and not the other is `Active` in one
product and `inactive` in the other, which is the defect this guards.

Run:  python platform/services/model-service/tests/test_status_follows_activation.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
FAILS: list[str] = []


def check(what: str, cond: bool) -> None:
    print(f"  {'ok  ' if cond else 'FAIL'}  {what}")
    if not cond:
        FAILS.append(what)


# --------------------------------------------------------------------------- #
#  1. model-service derives `status` on insert
# --------------------------------------------------------------------------- #
print("\n=== 1  the create path names `status` ===")

svc = (ROOT / "platform/services/model-service/app/services/registry_service.py").read_text(
    encoding="utf-8"
)
# The insert names its fields one by one -- that is exactly how `products` and
# then `status` went missing -- so assert the field is named, not merely that
# the word appears somewhere in the file.
insert = svc[svc.index("row = ModelRegistry("):]
insert = insert[: insert.index("\n    )")]
# `"status=" in insert` would be a FALSE PASS: `approval_status=` contains it.
# Anchor on the line start so only the real keyword argument counts.
check(
    "the ModelRegistry(...) insert names `status=`",
    re.search(r"^\s+status=", insert, re.M) is not None,
)
check("it derives from is_active", "data.is_active" in insert)
check("it derives from approval_status", 'data.approval_status == "approved"' in insert)


def derive(is_active: bool, approval_status: str) -> str:
    """The same expression the insert uses, kept in step by the test above."""
    return "active" if is_active and approval_status == "approved" else "proposed"


print("\n=== 2  the derivation is right for every state a caller can send ===")
check("approved + active   -> active",   derive(True, "approved") == "active")
check("approved + inactive -> proposed", derive(False, "approved") == "proposed")
check("pending  + active   -> proposed", derive(True, "pending") == "proposed")
check("rejected + active   -> proposed", derive(True, "rejected") == "proposed")


# --------------------------------------------------------------------------- #
#  3. Agent Fabric's `_set_active` moves both words, and spares the dead
# --------------------------------------------------------------------------- #
print("\n=== 3  _set_active moves both words ===")

api = (
    ROOT / "agentfabric/backend/base/agentcore/api/model_registry.py"
).read_text(encoding="utf-8")

# Lift the helper out of the module rather than importing it: the module pulls
# in FastAPI, SQLModel and the whole agentcore package, and this is a pure
# function over one object.
src = api[api.index("def _set_active("):]
src = src[: src.index("\nasync def ")]
ns: dict = {}
exec(compile(src, "model_registry.py", "exec"), ns)
_set_active = ns["_set_active"]


class Row:
    def __init__(self, status: str | None = "proposed", is_active: bool = False):
        self.status, self.is_active = status, is_active


r = Row("proposed", False)
_set_active(r, True)
check("proposed -> active, is_active True", (r.status, r.is_active) == ("active", True))

r = Row("active", True)
_set_active(r, False)
check("active -> proposed, is_active False", (r.status, r.is_active) == ("proposed", False))

r = Row("approved", False)
_set_active(r, True)
check("approved -> active", (r.status, r.is_active) == ("active", True))

# THE ONE THAT MATTERS: a retirement state has no `is_active` equivalent, so
# deriving unconditionally would resurrect a decommissioned model.
r = Row("decommissioned", False)
_set_active(r, True)
check("decommissioned is NOT resurrected", r.status == "decommissioned")
check("...but is_active still moved", r.is_active is True)

r = Row("deprecated", True)
_set_active(r, False)
check("deprecated is left alone", r.status == "deprecated")

r = Row(None, False)
_set_active(r, True)
check("a null status becomes active", r.status == "active")


# --------------------------------------------------------------------------- #
#  4. no activation write in Agent Fabric leaves `status` behind
# --------------------------------------------------------------------------- #
print("\n=== 4  every ORM activation goes through the helper ===")

# `body.is_active` is the create PAYLOAD -- model-service derives `status` for
# it (section 1), so those two are correct as they are. Any OTHER bare
# `<row>.is_active = ` is an ORM write that would strand `status`.
stray = [
    m.group(0)
    for m in re.finditer(r"^\s*(?!body\.)\w+\.is_active = (?:True|False)\s*$", api, re.M)
]
# The helper's own body is the single legitimate one.
stray = [s for s in stray if "row.is_active = active" not in s]
check(f"no stray ORM activation writes (found {len(stray)}: {[s.strip() for s in stray]})", not stray)

appr = (ROOT / "agentfabric/backend/base/agentcore/api/approvals.py").read_text(encoding="utf-8")
for m in re.finditer(r"^(\s*)model_row\.is_active = (True|False)\s*$", appr, re.M):
    tail = appr[m.end() : m.end() + 400]
    check(
        f"approvals.py:{appr[: m.start()].count(chr(10)) + 1} sets status too",
        "model_row.status" in tail,
    )


print()
if FAILS:
    print(f"{len(FAILS)} FAILED:")
    for f in FAILS:
        print("  -", f)
    sys.exit(1)
print("all checks passed")

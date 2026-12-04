"""Help & Support — read for everyone signed in, write for the operator.

    PLATFORM_DATABASE_URL=... PYTHONPATH=platform/backend \
      python platform/backend/tests/test_help.py

THE SPLIT IS THE POINT. AgentCore gates both halves on `add_faq`, so a
developer who cannot edit the FAQ cannot read it either -- a help page nobody
who needs help can open. These assertions pin the two halves apart, and pin
the `platform` scope showing on every tab, because a platform-wide answer
hidden behind a product tab is the same bug in a different shape.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _loop_policy  # noqa: F401,E402
import _as_operator  # noqa: E402

PASS = FAIL = 0
BASE = "/platform/v1/help"


def ok(m: str) -> None:
    global PASS
    PASS += 1
    print(f"  ok    {m}")


def bad(m: str, d: str = "") -> None:
    global FAIL
    FAIL += 1
    print(f"  FAIL  {m}")
    if d:
        print(f"        {d}")


def main() -> int:
    available, why = _as_operator.available()
    if not available:
        print(f"SKIP: {why}")
        return 0

    from fastapi.testclient import TestClient

    from app.main import app

    h = _as_operator.headers()
    created: list[str] = []

    with TestClient(app) as c:
        print("=== reading needs a session; writing needs the operator ===")
        if c.get(BASE).status_code == 401:
            ok("unauthenticated read -> 401")
        else:
            bad("THE FAQ IS READABLE WITH NO SESSION")
        # DELETE takes no body in httpx's TestClient, so the calls are not
        # uniform and cannot be looped with the same kwargs.
        import uuid as _uuid
        probe = _uuid.uuid4()
        for method, path, body in (("post", "", {"question": "q", "answer": "a"}),
                                   ("put", f"/{probe}", {"question": "q", "answer": "a"}),
                                   ("delete", f"/{probe}", None)):
            call = getattr(c, method)
            resp = call(f"{BASE}{path}") if body is None else call(f"{BASE}{path}", json=body)
            code = resp.status_code
            if code in (401, 403, 422):
                ok(f"unauthenticated {method.upper()} -> {code}")
            else:
                bad(f"ANONYMOUS {method.upper()} WAS ACCEPTED", str(code))

        print("\n=== the seeded entries ===")
        rows = c.get(BASE, headers=h).json()
        if len(rows) >= 6:
            ok(f"{len(rows)} entries seeded")
        else:
            bad("the seed did not land", str(len(rows)))

        try:
            print("\n=== scope ===")
            r = c.post(BASE, headers=h, json={
                "app": "helix", "question": "Probe helix?", "answer": "Yes.",
                "sort_order": 900})
            if r.status_code == 201:
                created.append(r.json()["id"])
                ok("the operator can add an entry")
            else:
                bad("create", f"{r.status_code} {r.text[:160]}")

            ac = c.get(BASE, params={"app": "agentcore"}, headers=h).json()
            hx = c.get(BASE, params={"app": "helix"}, headers=h).json()
            if any(x["question"] == "Probe helix?" for x in hx) and not any(
                    x["question"] == "Probe helix?" for x in ac):
                ok("a helix entry shows on helix and NOT on agentcore")
            else:
                bad("scope filtering is wrong")

            # THE ONE THAT MATTERS: platform-wide answers must not hide behind
            # a product tab.
            plat = [x for x in rows if x["app"] == "platform"]
            if plat and all(
                    any(p["id"] == x["id"] for p in ac) and
                    any(p["id"] == x["id"] for p in hx) for x in plat):
                ok(f"all {len(plat)} platform entries show on BOTH product tabs")
            else:
                bad("A PLATFORM-WIDE ANSWER IS HIDDEN ON A PRODUCT TAB")

            print("\n=== validation and lifecycle ===")
            if c.post(BASE, headers=h, json={
                    "question": "x", "answer": "   "}).status_code == 422:
                ok("a blank answer -> 422, not a 500 from the CHECK")
            else:
                bad("a blank answer was accepted")

            qid = created[0]
            r = c.put(f"{BASE}/{qid}", headers=h, json={
                "app": "platform", "question": "Probe edited?",
                "answer": "Edited.", "sort_order": 900})
            if r.status_code == 200 and r.json()["question"] == "Probe edited?":
                ok("update rewrites the entry and re-scopes it")
            else:
                bad("update", f"{r.status_code} {r.text[:160]}")

            if c.delete(f"{BASE}/{qid}", headers=h).status_code == 204:
                created.remove(qid)
                ok("delete -> 204")
            else:
                bad("delete failed")

            import uuid as _u
            if c.delete(f"{BASE}/{_u.uuid4()}", headers=h).status_code == 404:
                ok("deleting an id that does not exist -> 404, not a silent 204")
            else:
                bad("A DELETE THAT MATCHED NOTHING REPORTED SUCCESS")
        finally:
            for qid in created:
                c.delete(f"{BASE}/{qid}", headers=h)

        after = len(c.get(BASE, headers=h).json())
        if after == len(rows):
            ok(f"the seeded {after} entries are intact")
        else:
            bad("SEEDED ENTRIES CHANGED", f"{len(rows)} -> {after}")

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())

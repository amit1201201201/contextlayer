"""A revocation check that cannot run must be counted, and must honour the flag.

    PLATFORM_DATABASE_URL=... PYTHONPATH=platform/backend \
      python platform/backend/tests/test_revocation_fail_open.py

Standalone, like its siblings here, and it touches no database at all -- it
drives `is_revoked` with Redis deliberately absent.

WHAT F18 IS, AND WHAT THIS DOES NOT CHANGE. Revocation fails OPEN by default:
if Redis cannot answer, the request is served rather than refused. That is a
deliberate trade -- this Redis is a single node, and making every authenticated
request in three products depend on it is a larger outage than the one it
prevents. Flipping the default is an operations decision that belongs with
Redis replication, not a code change, so the default is untouched here.

WHAT WAS ACTUALLY BROKEN. `is_required()` was only consulted on the path where
Redis was configured and FAILED. When Redis was merely not configured,
`client()` returned None and `is_revoked` returned False immediately -- before
the try block, so the flag was never read and nothing was logged. An operator
who set `PLATFORM_REDIS_REQUIRED=true` had been promised that a token could not
outlive its revocation, and got the opposite, silently, with no signal in any
log. Turning Redis off was a way to switch revocation off.

So: the flag now governs BOTH paths, and every unchecked request is counted so
that "how many requests were served without this guarantee" has an answer after
the fact, which a rotated log file cannot give.
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

PASS = FAIL = 0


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


def chk(cond: bool, m: str, d: str = "") -> None:
    ok(m) if cond else bad(m, d)


async def run() -> None:
    # Redis deliberately absent for the whole module.
    os.environ["PLATFORM_REDIS_HOST"] = ""
    os.environ["PLATFORM_REDIS_REQUIRED"] = "false"

    from app import redis_support as r

    print("\n=== default: fail OPEN, because a single-node Redis outage is worse ===")
    before = r.revocation_health()["unchecked_revocations"]
    served = await r.is_revoked("person-1", "sess-1", 1)
    chk(served is False, "an unanswerable check serves the request")

    print("=== but it is no longer silent ===")
    h = r.revocation_health()
    chk(h["unchecked_revocations"] == before + 1,
        f"the unchecked request is counted ({before} -> {h['unchecked_revocations']})")
    chk(h["last_reason"] is not None, f"a reason is recorded ({h['last_reason']!r})")
    chk(h["redis_configured"] is False, "health reports Redis as unconfigured")
    chk(h["fail_closed"] is False, "health reports the fail-open posture")

    print("=== PLATFORM_REDIS_REQUIRED=true must REFUSE, not pass ===")
    os.environ["PLATFORM_REDIS_REQUIRED"] = "true"
    try:
        await r.is_revoked("person-1", "sess-1", 1)
        bad("a required check passed while Redis was unconfigured",
            "this is the defect: turning Redis off disabled revocation silently")
    except r.RedisUnavailable as exc:
        ok("RedisUnavailable raised instead of serving the request")
        chk("not configured" in str(exc).lower(),
            "the error says which of the two failures it was",
            f"got {str(exc)[:80]!r}")

    chk(r.revocation_health()["fail_closed"] is True,
        "health reports the fail-closed posture once the flag is set")

    print("=== the counter is cumulative, so a flapping Redis cannot hide ===")
    n1 = r.revocation_health()["unchecked_revocations"]
    os.environ["PLATFORM_REDIS_REQUIRED"] = "false"
    await r.is_revoked("person-2", "sess-2", 1)
    n2 = r.revocation_health()["unchecked_revocations"]
    chk(n2 > n1, f"count kept rising across posture changes ({n1} -> {n2})")


def main() -> int:
    asyncio.run(run())
    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())

"""`EXPECTED_HEAD` must equal the lineage's actual head on disk.

    PYTHONPATH=platform/backend python platform/backend/tests/test_expected_head.py

/readyz compares the DATABASE's stamped revision against `EXPECTED_HEAD` in
`app/main.py`, so a pod running an old image reports NOT ready instead of
quietly serving an older contract. The cost of that design is a constant which
has to be edited every time a migration is added, and the comment beside it
says what happens when somebody forgets: every instance leaves the load
balancer.

Somebody forgot. Two migrations landed on the same parent in a merge, ours was
renumbered to sit behind theirs, and this constant kept naming the revision
that had stopped being the head. Nothing failed loudly -- the service booted,
served traffic, and answered /readyz with 503, which only a load balancer would
have noticed.

So the constant is checked against the files rather than against memory. This
reads the migration directory and computes the head the same way alembic does:
the one revision that nothing else declares as its `down_revision`.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
VERSIONS = BACKEND / "alembic" / "versions"

REV = re.compile(r"^revision(?::\s*str)?\s*=\s*[\"']([^\"']+)[\"']", re.M)
DOWN = re.compile(r"^down_revision[^=]*=\s*(.+)$", re.M)


def _lineage() -> tuple[set[str], set[str]]:
    """Every revision id, and every id named as somebody's parent."""
    revisions: set[str] = set()
    parents: set[str] = set()
    for f in VERSIONS.glob("*.py"):
        src = f.read_text(encoding="utf-8")
        m = REV.search(src)
        if not m:
            continue
        revisions.add(m.group(1))
        d = DOWN.search(src)
        if d:
            # Covers "x", ("x", "y") and None alike.
            parents.update(re.findall(r"[\"']([^\"']+)[\"']", d.group(1)))
    return revisions, parents


def main() -> int:
    revisions, parents = _lineage()
    heads = revisions - parents

    src = (BACKEND / "app" / "main.py").read_text(encoding="utf-8")
    m = re.search(r"^EXPECTED_HEAD\s*=\s*[\"']([^\"']+)[\"']", src, re.M)
    if not m:
        print("  FAIL  EXPECTED_HEAD not found in app/main.py")
        return 1
    declared = m.group(1)

    print(f"  migrations on disk : {len(revisions)}")
    print(f"  computed head(s)   : {sorted(heads)}")
    print(f"  EXPECTED_HEAD      : {declared}")

    fail = 0
    if len(heads) != 1:
        print(f"  FAIL  the lineage has {len(heads)} heads, not 1: {sorted(heads)}")
        print("        two migrations share a parent -- alembic upgrade head "
              "will refuse with 'Multiple head revisions are present'")
        fail = 1
    elif declared not in heads:
        print(f"  FAIL  EXPECTED_HEAD is {declared!r} but the head is "
              f"{sorted(heads)[0]!r}")
        print("        /readyz will answer 503 migration_mismatch on every "
              "instance, which takes them all out of the load balancer")
        fail = 1
    else:
        print("  ok    EXPECTED_HEAD names the single head of the lineage")

    print(f"\n{'0 passed, 1 failed' if fail else '1 passed, 0 failed'}")
    return fail


if __name__ == "__main__":
    raise SystemExit(main())

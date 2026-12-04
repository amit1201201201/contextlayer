"""Reading the database after a commit, without re-establishing the tenant.

`app.org_id` is set with `set_config(..., true)` — TRANSACTION-LOCAL, so a
pooled connection cannot carry one tenant's identity into another's request.
The consequence is that committing drops it, and the next statement is refused.

That refusal is the tenancy model working. `renew_context()` is the sanctioned
answer to it, and forgetting it turns a correct security control into an
`INTERNAL.UNHANDLED / OperationalError` that names nothing.

It happened on `versions:freeze`: the version row committed, the graph snapshot
added afterwards read the ontology, its SELECT was refused, the guard inside the
snapshot swallowed the refusal and returned a note, and the aborted transaction
surfaced later as an operational error with no visible cause. The release looked
broken; the version had in fact been cut.
"""

from __future__ import annotations

import inspect
import re

from app.api import release_routes


def _statements(src: str) -> list[tuple[int, str]]:
    """Every commit, renew, and database read, in source order."""
    out = []
    for i, line in enumerate(src.splitlines()):
        bare = line.split("#")[0]
        if "session.commit()" in bare:
            out.append((i, "commit"))
        elif "renew_context()" in bare:
            out.append((i, "renew"))
        elif re.search(r"session\.execute\(|go\.live\(|_one\(", bare):
            out.append((i, "read"))
    return out


class TestFreezeRenewsBeforeReadingAgain:
    def test_no_read_follows_a_commit_without_a_renew(self) -> None:
        """The invariant, checked over the whole freeze route."""
        src = inspect.getsource(release_routes.freeze_candidate)
        stale = False
        for _, kind in _statements(src):
            if kind == "commit":
                stale = True
            elif kind == "renew":
                stale = False
            elif kind == "read" and stale:
                raise AssertionError(
                    "freeze_candidate reads the database after a commit without "
                    "calling renew_context(). `app.org_id` is transaction-local, "
                    "so that statement is refused and the aborted transaction "
                    "surfaces later as an unplaceable OperationalError."
                )

    def test_the_snapshot_runs_after_a_renew(self) -> None:
        src = inspect.getsource(release_routes.freeze_candidate)
        renew = src.rindex("renew_context()")
        snapshot = src.index("_snapshot_graph_for_version(")
        assert renew < snapshot


class TestTheSnapshotCannotFailTheFreeze:
    def test_it_never_raises(self) -> None:
        """A version is valid and its concepts are pinned whether or not Neo4j
        answered. A freeze that failed because a graph store was briefly away
        would be a worse outcome than an unpinned graph that says so."""
        src = inspect.getsource(release_routes._snapshot_graph_for_version)
        assert "except Exception" in src
        assert "return" in src.split("except Exception")[1]

    def test_it_reports_why_rather_than_going_quiet(self) -> None:
        """Nobody should promote believing the graph is fixed when it is not."""
        src = inspect.getsource(release_routes._snapshot_graph_for_version)
        assert '"pinned": False' in src
        assert '"why"' in src

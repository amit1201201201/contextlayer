"""Two renders of one product do not collide on the generation number.

`method_okf.render` reads `max(generation) + 1`, builds the archive — several
hundred milliseconds — and only then inserts. Two renders of one product can
overlap: COMPILE renders as part of the build, and `compile_routes`'
`render_projection` is a separate HTTP call the studio also makes. Both read the
same max, both compute the same generation, and the second insert dies on
`uq_helix_okf_bundles_generation`.

What the user sees is `INTERNAL.UNHANDLED / IntegrityError — the request failed
inside the platform`, with a correlation id and no hint that anything raced.

A transaction-scoped advisory lock, not a retry: two concurrent renders of ONE
product are not a race to resolve, they are work that belongs in sequence.
"""
from __future__ import annotations

import re
import uuid

import pytest

pytestmark = pytest.mark.okf


def test_the_generation_is_claimed_under_a_lock():
    """The read and the insert are a check-then-act with a slow middle, so the
    lock has to be taken BEFORE the read — after it, both renders have already
    chosen the same number and the lock only serialises the collision."""
    import inspect

    from app.compile import method_okf

    src = inspect.getsource(method_okf.OkfFiles.render)
    lock = src.find("pg_advisory_xact_lock")
    read = src.find("coalesce(max(generation), 0) + 1")
    insert = src.find("INSERT INTO helix_okf_bundles")

    assert lock != -1, "the render no longer serialises; concurrent renders will collide"
    assert lock < read < insert, (
        "the lock must be taken before the generation is read — taking it after "
        "serialises nothing that matters"
    )


def test_the_lock_is_scoped_to_one_product():
    """A lock on the whole table would serialise every product's render in the
    estate, which turns a correctness fix into a throughput bug."""
    import inspect

    from app.compile import method_okf

    src = inspect.getsource(method_okf.OkfFiles.render)
    key = re.search(r'"okf-bundle:\{([^}]+)\}:\{([^}]+)', src)
    assert key, "the advisory key no longer names the lake and the product"
    assert "lake_id" in key.group(1)
    assert "product_id" in key.group(2)


@pytest.mark.requires_db
def test_two_concurrent_renders_both_succeed(scoped_session):
    """The property itself, run rather than read.

    Skipped where the estate has nothing to render — a product with no compiled
    concepts produces no bundle and the test would pass without exercising the
    lock, which is the failure mode this file is otherwise written to avoid.
    """
    import threading

    from sqlalchemy import text as T

    from app.compile import registry
    from app.db.session import Principal, unit_of_work

    row = scoped_session.session.execute(
        T("SELECT p.id, p.lake_id, p.compilation_method "
          "  FROM helix_context_products p "
          "  JOIN helix_concepts c ON c.product_id = p.id AND c.recorded_to IS NULL "
          " WHERE p.org_id = :o AND p.dev_compiled_at IS NOT NULL "
          " GROUP BY p.id, p.lake_id, p.compilation_method "
          " ORDER BY count(c.id) DESC LIMIT 1"),
        {"o": scoped_session.org_id},
    ).first()
    if row is None:
        pytest.skip("no compiled product in this database to render")

    org = scoped_session.org_id
    user = scoped_session.principal.user_id
    done: list[str] = []
    failed: list[str] = []

    def render() -> None:
        try:
            with unit_of_work(Principal(user_id=user, org_id=org,
                                        scope_paths=("org",))) as s:
                method = registry.resolve_method(row.compilation_method)
                out = method.render(s, lake_id=row.lake_id, product_id=row.id)
                s.session.commit()
                done.append(out.location)
        except Exception as exc:  # noqa: BLE001
            failed.append(f"{type(exc).__name__}: {exc}"[:160])

    threads = [threading.Thread(target=render) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not failed, failed
    assert len(set(done)) == 2, f"both renders claimed the same generation: {done}"

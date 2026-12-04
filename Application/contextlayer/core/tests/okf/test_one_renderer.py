"""One bundle, one renderer — asserted on bytes, not on intent.

Helix has rendered OKF two independent ways: `compile/method_okf._render` for
the downloaded ZIP, and `okf/exporter.bundle_for_lake` for the Repository
browser the user actually clicks. Two implementations of one format do not stay
equal, and these did not: measured against the reference lake before the
collapse, **all 46 concept files differed** — on `sensitivity`, on `domain`, on
the `generated` trust block, and on whether the body carried a `# Definition`
heading at all.

That is worse than a cosmetic split. `generated` is an OKF §5 trust family: the
browser declared machine provenance for concepts the downloaded release did not.
A reader auditing the release and a reader auditing the screen would reach
different conclusions about the same concept.

These tests do not describe the fix; they define it. Byte equality is the only
assertion that cannot drift back.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

pytestmark = pytest.mark.okf


def _scoped(conn, org_id):
    class _S:
        session = conn
        org_id = None
    s = _S()
    s.session = conn
    s.org_id = org_id
    return s


@pytest.fixture
def rendered(owner_engine, org_a):
    """Both renderers, over whatever real lake this database has.

    Deliberately run against real data rather than a fixture: the divergences
    that mattered were all in fields a synthetic two-concept bundle would not
    have populated — namespaces, certifications, edges, authored bodies.
    """
    from app.compile.method_okf import OkfFiles
    from app.okf import exporter, writer

    conn = owner_engine.connect()
    tx = conn.begin()
    conn.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org_a)})

    row = conn.execute(text(
        "SELECT c.lake_id, c.product_id, count(*) n "
        "  FROM helix_concepts c "
        " WHERE c.org_id = :o AND c.recorded_to IS NULL AND c.product_id IS NOT NULL "
        " GROUP BY 1, 2 ORDER BY n DESC LIMIT 1"), {"o": org_a}).first()
    if row is None or row.n < 2:
        tx.rollback()
        conn.close()
        pytest.skip("no product layer with concepts in this database to render")

    scoped = _scoped(conn, org_a)
    concepts, _digest, _edges = OkfFiles()._render(
        scoped, lake_id=row.lake_id, product_id=row.product_id
    )
    zip_files = {c.path: writer.to_markdown(c) for c in concepts}

    bundle = exporter.bundle_for_lake(
        scoped, lake_id=row.lake_id, product_id=row.product_id
    )
    browser_files = {c.path: writer.to_markdown(c) for c in bundle.concepts}

    yield zip_files, browser_files
    tx.rollback()
    conn.close()


def test_both_renderers_select_the_same_concepts(rendered):
    """Scope first: they must at least agree on WHAT is in the bundle.

    They did not, at lake scope — the browser's predicate short-circuited TRUE
    on a NULL product and listed every product's private concepts, 46 against
    the ZIP's 18. That one is fixed; this holds it fixed.
    """
    zip_files, browser_files = rendered
    assert set(zip_files) == set(browser_files), (
        "The two renderers disagree about which concepts belong in the bundle.\n"
        f"  only in the ZIP:     {sorted(set(zip_files) - set(browser_files))[:5]}\n"
        f"  only in the browser: {sorted(set(browser_files) - set(zip_files))[:5]}"
    )


def test_every_concept_renders_to_identical_bytes(rendered):
    """The invariant. One format, one output.

    If this fails, the diff below names exactly which family drifted — that is
    the whole reason it compares text rather than a parsed structure.
    """
    zip_files, browser_files = rendered
    shared = sorted(set(zip_files) & set(browser_files))
    assert shared, "nothing to compare"

    differing = [p for p in shared if zip_files[p] != browser_files[p]]
    if differing:
        import difflib
        p = differing[0]
        diff = "\n".join(difflib.unified_diff(
            browser_files[p].splitlines(), zip_files[p].splitlines(),
            "browser (exporter)", "release (method_okf)", lineterm="", n=1,
        )[:40])
        pytest.fail(
            f"{len(differing)} of {len(shared)} concept files differ between the "
            f"two renderers.\n\nFirst — {p}:\n{diff}"
        )


def test_the_trust_families_are_never_renderer_dependent(rendered):
    """A narrower assertion that survives even if bodies are allowed to differ.

    `generated`, `verified` and `status` are OKF §5 trust signals. A consumer
    deciding whether to rely on a concept reads exactly these, so the browser
    and the release disagreeing about them is the difference between "an AI
    proposed this" and silence.
    """
    import yaml

    zip_files, browser_files = rendered
    for path in sorted(set(zip_files) & set(browser_files)):
        a = yaml.safe_load(browser_files[path].split("---", 2)[1]) or {}
        b = yaml.safe_load(zip_files[path].split("---", 2)[1]) or {}
        for family in ("generated", "verified", "status"):
            assert a.get(family) == b.get(family), (
                f"{path}: `{family}` differs between renderers — "
                f"browser={a.get(family)!r} release={b.get(family)!r}"
            )

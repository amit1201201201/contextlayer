"""Conformance and health, checked against the reference bundles themselves.

The strongest available test of an OKF implementation is Google's own four
reference bundles: a validator that fails them is wrong about the spec, not the
other way round. That is not hypothetical — the first version of this checker
reported all four as non-conformant because it treated an index file's raw text
as parsed frontmatter.

Where the bundles are absent (a machine without them checked out) those tests
skip rather than pass, because a conformance suite that silently passes with
nothing to check is the failure mode the whole idea exists to prevent.
"""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path

import pytest

from app.okf import conformance
from app.okf.reader import Bundle, OKFConcept

pytestmark = pytest.mark.okf

#: The four official OKF reference bundles. The path was hardcoded to one
#: developer's Downloads folder, so every test below passed on that machine and
#: skipped silently everywhere else — which means "Helix conforms to the
#: reference bar" was asserted by a test almost nobody ran. `OKF_REFERENCE_DIR`
#: makes it settable; the literal stays as the local default so nothing that
#: works today stops working.
REFERENCE = Path(
    os.environ.get(
        "OKF_REFERENCE_DIR",
        "C:/Users/durej/Downloads/knowledge-catalog-main (1)/knowledge-catalog-main/okf/bundles",
    )
)


def _concept(path: str, body: str = "", **fm) -> OKFConcept:
    return OKFConcept(path=path, frontmatter=fm, body=body, warnings=[])


def _bundle(*concepts: OKFConcept, indexes=None, version="0.2") -> Bundle:
    return Bundle(concepts=list(concepts), okf_version=version,
                  indexes=indexes or {}, log=None, warnings=[])


# --------------------------------------------------------------------------
#  §11 — the three rules, and ONLY the three rules
# --------------------------------------------------------------------------
def test_a_concept_carrying_only_type_is_conformant():
    """§4.1: `type` is the only always-required key. A concept carrying just
    `type` is fully conformant — anything stricter is our opinion, not OKF."""
    report = conformance.check_conformance(_bundle(_concept("a.md", type="Entity")))
    assert report.conformant
    assert report.errors == []


def test_a_missing_type_is_the_one_frontmatter_error():
    report = conformance.check_conformance(_bundle(_concept("a.md", title="No type")))
    assert not report.conformant
    assert [e.code for e in report.errors] == ["type_missing"]


def test_an_empty_type_counts_as_missing():
    report = conformance.check_conformance(_bundle(_concept("a.md", type="   ")))
    assert not report.conformant


@pytest.mark.parametrize("unknown", ["Wombat", "vendor:CustomThing", "métrique"])
def test_an_unknown_type_is_never_an_error(unknown):
    """§11: consumers MUST NOT reject a bundle for unknown `type` values."""
    report = conformance.check_conformance(_bundle(_concept("a.md", type=unknown)))
    assert report.conformant


def test_unknown_frontmatter_keys_are_never_an_error():
    """§4.1: producers MAY include any additional keys."""
    report = conformance.check_conformance(_bundle(
        _concept("a.md", type="Entity", vendor_specific={"x": 1}, weird=[1, 2])))
    assert report.conformant


def test_a_broken_link_is_never_a_conformance_error():
    """§6.1 in as many words: a link whose target does not exist is not
    malformed; it may simply represent not-yet-written knowledge."""
    report = conformance.check_conformance(_bundle(
        _concept("a.md", "See [gone](/nowhere.md).", type="Entity")))
    assert report.conformant


def test_a_bundle_root_index_may_carry_okf_version():
    """§12: the only place frontmatter is permitted in an index."""
    report = conformance.check_conformance(_bundle(
        _concept("a.md", type="Entity"),
        indexes={"": '---\nokf_version: "0.2"\n---\n\n# Contents\n'}))
    assert report.conformant


def test_an_index_carrying_other_frontmatter_is_an_error():
    report = conformance.check_conformance(_bundle(
        _concept("a.md", type="Entity"),
        indexes={"sub": "---\ntitle: Nope\n---\n\n# Contents\n"}))
    assert not report.conformant
    assert report.errors[0].code == "index_frontmatter"


def test_an_ordinary_index_with_no_frontmatter_is_fine():
    """The case that first produced a false positive across every bundle:
    `indexes` maps to RAW TEXT, and non-empty text is not frontmatter."""
    report = conformance.check_conformance(_bundle(
        _concept("a.md", type="Entity"),
        indexes={"": "# Subdirectories\n\n* [tables](tables/index.md) - the tables\n"}))
    assert report.conformant


def test_an_unfamiliar_version_warns_rather_than_refusing():
    """§12: a consumer that does not understand the declared version SHOULD
    attempt best-effort consumption rather than refusing the bundle."""
    report = conformance.check_conformance(
        _bundle(_concept("a.md", type="Entity"), version="0.9"))
    assert report.conformant
    assert [w.code for w in report.warnings] == ["version_mismatch"]


# --------------------------------------------------------------------------
#  Health — everything §11 forbids rejecting for
# --------------------------------------------------------------------------
def test_a_broken_link_is_reported_as_health_not_conformance():
    b = _bundle(_concept("a.md", "See [gone](/nowhere.md).", type="Entity"))
    assert conformance.check_conformance(b).conformant
    assert len(conformance.health(b).broken_links) == 1


def test_links_inside_a_code_fence_are_examples_not_assertions():
    """A `# Examples` section showing how to write a link is not asserting the
    link exists, and counting it produces a report nobody trusts."""
    body = "Real: [x](/x.md)\n\n```\n[example](/does-not-exist.md)\n```\n"
    b = _bundle(_concept("a.md", body, type="Entity"), _concept("x.md", type="Entity"))
    assert conformance.health(b).broken_links == []


def test_an_image_is_not_a_concept_link():
    b = _bundle(_concept("a.md", "![diagram](/img/x.png)", type="Entity"))
    assert conformance.health(b).broken_links == []


def test_a_relative_link_resolves_against_its_own_directory():
    b = _bundle(
        _concept("tables/a.md", "See [b](./b.md) and [up](../top.md).", type="Entity"),
        _concept("tables/b.md", type="Entity"),
        _concept("top.md", type="Entity"),
    )
    assert conformance.health(b).broken_links == []


def test_a_link_to_a_directory_means_its_index():
    """§8 progressive disclosure writes exactly this: `[Sub](subdir/)`."""
    b = _bundle(
        _concept("a.md", "See [sub](sub/).", type="Entity"),
        _concept("sub/index.md", type="Entity"),
    )
    assert conformance.health(b).broken_links == []


def test_an_external_url_is_never_a_broken_link():
    b = _bundle(_concept("a.md", "See [docs](https://example.com/x).", type="Entity"))
    assert conformance.health(b).broken_links == []


def test_stale_uses_the_authors_own_expiry():
    b = _bundle(_concept("a.md", type="Entity", stale_after="2026-01-01"))
    assert len(conformance.health(b, as_of=date(2026, 6, 1)).stale) == 1
    assert conformance.health(b, as_of=date(2025, 6, 1)).stale == []


def test_a_declared_expiry_suppresses_the_aging_heuristic():
    """Somebody who wrote `stale_after` has already said when this goes off.
    Second-guessing that with our own year-old rule overrides them."""
    old = {"generated": {"by": "human:x", "at": "2020-01-01T00:00:00Z"}}
    with_expiry = _bundle(_concept("a.md", type="Entity",
                                   stale_after="2099-01-01", **old))
    without = _bundle(_concept("a.md", type="Entity", **old))

    assert conformance.health(with_expiry, as_of=date(2026, 6, 1)).aging == []
    assert len(conformance.health(without, as_of=date(2026, 6, 1)).aging) == 1


def test_undated_is_distinct_from_aging():
    """Three different conversations with three different owners: no date at
    all, past its declared expiry, and untouched for a year."""
    b = _bundle(_concept("a.md", type="Entity"))
    h = conformance.health(b)
    assert len(h.undated) == 1
    assert h.aging == []
    assert h.stale == []


def test_a_lone_concept_is_not_an_orphan():
    """With one concept there is nothing that could link to it, and reporting
    it is noise on every new bundle."""
    assert conformance.health(_bundle(_concept("a.md", type="Entity"))).orphans == []


def test_an_unlinked_concept_among_others_is_an_orphan():
    b = _bundle(
        _concept("a.md", "See [b](/b.md).", type="Entity"),
        _concept("b.md", type="Entity"),
        _concept("lonely.md", type="Entity"),
    )
    orphans = [f.concept for f in conformance.health(b).orphans]
    assert "lonely.md" in orphans
    assert "b.md" not in orphans


# --------------------------------------------------------------------------
#  The link graph
# --------------------------------------------------------------------------
def test_backlinks_are_derived_not_stored():
    """The body is always the truth, because that is where a human wrote the
    link. A stored backlinks field goes wrong the first time somebody edits a
    document without re-running the tool that maintains it."""
    b = _bundle(
        _concept("a.md", "See [b](/b.md).", type="Entity"),
        _concept("b.md", type="Entity"),
    )
    graph = conformance.link_graph(b)
    assert graph["a.md"]["links"] == ["b.md"]
    assert graph["b.md"]["backlinks"] == ["a.md"]


def test_a_link_is_not_double_counted():
    b = _bundle(
        _concept("a.md", "[b](/b.md) and again [b](/b.md)", type="Entity"),
        _concept("b.md", type="Entity"),
    )
    assert conformance.link_graph(b)["b.md"]["backlinks"] == ["a.md"]


# --------------------------------------------------------------------------
#  The reference bundles — the test that matters most
# --------------------------------------------------------------------------
def _reference_bundles():
    if not REFERENCE.is_dir():
        pytest.skip("the OKF reference bundles are not on this machine")
    return sorted(p for p in REFERENCE.iterdir() if p.is_dir())


def test_every_reference_bundle_is_conformant():
    """Google's own bundles, against Google's own spec. A validator that fails
    these is wrong about the spec."""
    from app.okf import reader

    failures = []
    for path in _reference_bundles():
        report = conformance.check_conformance(reader.read_bundle(path))
        if not report.conformant:
            failures.append(
                f"{path.name}: " + "; ".join(f"{e.code} at {e.concept}"
                                             for e in report.errors[:4]))
    assert not failures, "\n  ".join(["reference bundles reported non-conformant:", *failures])


def test_every_reference_concept_parses_without_warnings():
    from app.okf import reader

    noisy = []
    for path in _reference_bundles():
        for c in reader.read_bundle(path).concepts:
            if c.warnings:
                noisy.append(f"{path.name}/{c.path}: {c.warnings}")
    assert not noisy, "\n  ".join(["reference concepts produced warnings:", *noisy])


def test_the_reference_attested_computations_carry_the_full_contract():
    """§10.2 — the fields that make "did the sanctioned thing run" mechanical."""
    from app.okf import reader

    found = 0
    for path in _reference_bundles():
        for c in reader.read_bundle(path).concepts:
            if (c.frontmatter or {}).get("type") != "Attested Computation":
                continue
            found += 1
            fm = c.frontmatter
            assert fm.get("runtime"), f"{c.path} has no runtime"
            assert fm.get("executor"), f"{c.path} has no executor"
            assert fm.get("attester"), f"{c.path} has no attester"
            # Inline fence OR a `computation` path — never both, never neither.
            assert bool(fm.get("computation")) ^ ("# Computation" in (c.body or "")), (
                f"{c.path} must have exactly one of a computation path or a body fence")
    if not found:
        pytest.skip("no Attested Computation in the reference bundles")

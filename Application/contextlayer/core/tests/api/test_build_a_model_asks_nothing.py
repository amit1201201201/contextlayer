"""Building the model IS the decision — it must not stop to ask for approval.

The Semantic Model build used to finish by setting `phase = 'review'` and
handing the person an item-by-item strike list with a single Accept at the
bottom. That is a second decision about the same act, in the same sitting, by
the same person who just asked for it: the shape nobody reads and everybody
clicks through. The product now asks for approval exactly ONCE, on the Atlas,
for the whole product.

So the build writes what it proposed and lands in the Atlas as drafts.

**Two properties have to hold together**, which is why they are asserted
together rather than left to a code review:

1. The build path accepts without asking.
2. The review screen still EXISTS as a fallback. The server caps `predicates`
   at 40 — accepting one widens the lake's type system rather than its
   contents — and that cap is a Pydantic `max_length`, i.e. a 422, never a
   silent truncation. When it fires, somebody has to choose what to drop.
   Being asked because the machine genuinely could not finish is a different
   thing from being asked for approval on every build, and losing the second
   property would turn a refusal into a dead end.

Source-level: the behaviour lives in a React component, and no backend test can
see it.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

CAPS = (
    Path(__file__).resolve().parents[2] / "app" / "api" / "ontology_routes.py"
).read_text(encoding="utf-8")


# `frontend_src` is the session fixture in conftest, which resolves the path in
# ONE place and skips on a backend-only checkout. Computing it here is how the
# two tests conftest's own docstring describes came to point at a directory that
# had moved -- one raising FileNotFoundError and one silently skipping.
@pytest.fixture(scope="module")
def studio(frontend_src: Path) -> str:
    return (frontend_src / "pages" / "product" / "OntologyStudio.tsx").read_text(
        encoding="utf-8"
    )


def test_the_build_accepts_without_asking(studio: str) -> None:
    """A completed build must write, not queue a review."""
    # The pack is fetched, then accepted in the same block.
    m = re.search(
        r"const r = await api\.productSynthesis\(productId\).*?\n\s*\}", studio, re.S
    )
    assert m, "the build's completion block has moved; re-read this test"
    block = m.group(0)
    assert "acceptPack(" in block, (
        "the build no longer accepts what it produced. Requirement (d) is that "
        "Build a Model asks for NO approvals -- everything is built and visible "
        "in the Atlas."
    )
    assert "setPhase('review')" not in block, (
        "the build stops at a review gate again. That is the approval this "
        "screen is supposed to have stopped asking for."
    )


def test_the_review_screen_survives_as_the_refusal_path(studio: str) -> None:
    """Auto-accept makes the server's cap the only brake. It must land somewhere."""
    assert "setPhase('review')" in studio, (
        "the review screen is gone entirely. When accept-synthesis refuses -- "
        "the 40-predicate cap is the expected case -- there is now nowhere for "
        "the person to strike items and retry, so the build is a dead end."
    )
    assert "function save()" in studio, "the manual retry from the fallback is gone"


def test_the_predicate_cap_is_still_a_refusal_not_a_truncation() -> None:
    """The property the fallback depends on."""
    m = re.search(r"predicates:\s*list\[dict\[str,\s*Any\]\]\s*=\s*Field\([^)]*\)", CAPS)
    assert m and "max_length=40" in m.group(0), (
        "the predicate cap changed. It is deliberately far lower than the other "
        "lists because accepting a predicate widens the lake's TYPE SYSTEM, and "
        "as a Pydantic max_length it 422s rather than silently dropping verbs."
    )


def test_no_screen_still_claims_nothing_is_written_until_you_accept(
    frontend_src: Path,
) -> None:
    """Copy that describes a gate which no longer exists is worse than no copy."""
    for name in ("OntologyStudio.tsx", "ProductOntology.tsx"):
        text = (frontend_src / "pages" / "product" / name).read_text(encoding="utf-8")
        assert "written until you accept" not in text, (
            f"{name} still tells the reader nothing is written until they "
            "accept. The build writes immediately."
        )

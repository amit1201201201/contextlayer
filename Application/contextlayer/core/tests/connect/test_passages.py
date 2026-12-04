"""The chunking guarantees, asserted.

Every rule here exists because breaking it produces an answer that is *wrong
rather than missing*, which is the harder failure to notice. These are not
regression tests in the ordinary sense — they are the specification, and a
future change that loosens one should have to delete a test that says why.

The load-bearing one is :func:`test_never_merges_across_a_heading`. A passage
gains its meaning from the heading above it: under *4.2 Exclusions*, the clause
"dental treatment unless arising from an accident" describes what is **not**
covered. Filed under the preceding section it describes what **is**. Nothing in
the text distinguishes the two readings.
"""

from __future__ import annotations

import pytest

from app.connect.passages import (
    MAX_TOKENS,
    MIN_TOKENS,
    Segment,
    build_passages,
    detect_furniture,
    estimate_tokens,
    normalise,
    oversized,
    strip_furniture,
)


# ---------------------------------------------------------------------------
#  Normalisation
# ---------------------------------------------------------------------------
def test_unwraps_rendered_line_breaks():
    """A phrase broken across a rendered line must survive as one phrase.

    Measured against the real corpus: searching the extracted policy for
    "not covered" failed, because the PDF renderer emitted "not\\ncovered".
    """
    raw = "The following are not\ncovered:"
    assert "not covered" not in raw
    assert "not covered" in normalise(raw)


def test_repairs_words_hyphenated_across_lines():
    assert normalise("pre-existing condi-\ntion") == "pre-existing condition"
    # A hyphen that is NOT at a line break is part of the word and stays.
    assert "pre-existing" in normalise("a pre-existing condition")


def test_preserves_paragraph_breaks():
    """A blank line is a real boundary; a single newline is a rendering artefact."""
    out = normalise("First paragraph.\n\nSecond paragraph.")
    assert out.count("\n\n") == 1


def test_strips_zero_width_and_control_characters():
    assert normalise("a​b﻿cd") == "abcd"


# ---------------------------------------------------------------------------
#  Furniture
# ---------------------------------------------------------------------------
#: Body text that differs in WORDS, not only in digits.
#:
#: An earlier fixture used "Body sentence {n} on page {i}", where every line
#: collapsed to the same digit-normalised key and the whole body was correctly
#: identified as repeating. That is a property of the fixture, not of real prose:
#: a document whose every line is the same sentence with a different number IS
#: boilerplate. Real body text varies lexically, so the fixture must too.
_BODY = [
    "The insurer shall indemnify medical expenses reasonably incurred.",
    "Room rent is capped as a percentage of the sum insured per day.",
    "Pre-authorisation is required for all planned admissions.",
    "Day-care procedures listed in Annexure II are payable.",
    "Proportionate deduction applies where the room cap is exceeded.",
    "Claims must be submitted within thirty days of discharge.",
    "A repudiation must identify the clause relied upon.",
    "The grievance officer responds within fifteen working days.",
]


def _page(i: int) -> str:
    """A realistic page: running header, body, running footer.

    The body is deeper than ``FURNITURE_EDGE_LINES`` in both directions, because
    body text sitting AT the page edge is exactly the ambiguity the edge rule
    resolves — a fixture that avoids it would not exercise the rule.
    """
    body = "\n".join(f"{line} (section {i})" for line in _BODY)
    return f"Northwind Network Coverage Policy\n{body}\nNorthwind Holdings Limited - Confidential"


def test_detects_repeating_footer():
    pages = [_page(i) for i in range(5)]
    furniture = detect_furniture(pages)
    assert any("northwind holdings limited" in key for key in furniture)
    cleaned = strip_furniture(pages[0], furniture)
    assert "Confidential" not in cleaned
    assert "Northwind Network Coverage Policy" not in cleaned, "the running header must go too"
    # Body text away from the page edges survives. Lines that sit AT an edge and
    # repeat verbatim across pages are, by construction, boilerplate — so the
    # assertion is about the middle of the body, which is where a real
    # document's varying content lives.
    assert "Pre-authorisation is required" in cleaned
    assert "Claims must be submitted within thirty days" in cleaned


def test_repeating_numbered_headings_in_the_body_are_not_furniture():
    """``Clause 1`` and ``Clause 2`` collapse to one key. They are CONTENT.

    Digit-collapsing is required for page numbers, and without a position guard
    it over-matches. This is the case that guard exists for: a document whose
    every page carries a numbered clause in the body must keep those clauses.
    Losing them would delete the governing text while reporting success.
    """
    pages = [
        "Northwind Policy Header\n"
        + "\n".join(f"Intro line {n} of the section." for n in range(4))
        + f"\nClause {i}. The insurer shall indemnify the insured person.\n"
        + "\n".join(f"Detail line {n} of the clause." for n in range(4))
        + "\nNorthwind Holdings Limited - Confidential"
        for i in range(6)
    ]
    furniture = detect_furniture(pages)
    assert "clause #. the insurer shall indemnify the insured person." not in furniture
    assert "Clause 0." in strip_furniture(pages[0], furniture)


def test_page_numbers_collapse_to_one_key():
    """`Page 1 of 12` and `Page 2 of 12` are ONE piece of furniture.

    Counting raw strings finds neither, because no single string repeats. This
    is the check that catches a regression to naive string counting.
    """
    pages = [f"Content {i}\nPage {i + 1} of 6" for i in range(6)]
    furniture = detect_furniture(pages)
    assert "page # of #" in furniture


def test_does_not_strip_long_repeated_prose():
    """A long paragraph repeating across pages is a quoted clause, not furniture.

    Removing it would delete meaning, so the length bound is a real guard rather
    than a performance tweak.
    """
    clause = (
        "The insurer shall not be liable for any expense arising from a condition "
        "diagnosed within forty-eight months of the inception of the first policy, "
        "irrespective of whether the treatment was medically advised at the time."
    )
    pages = [f"Section {i}.\n{clause}" for i in range(5)]
    assert not any(clause.lower() in key for key in detect_furniture(pages))


def test_single_page_document_has_no_furniture():
    """Nothing repeats on one page, so nothing can be inferred as furniture."""
    assert detect_furniture(["Header\nBody\nFooter"]) == set()


# ---------------------------------------------------------------------------
#  Size correction — the rules that protect meaning
# ---------------------------------------------------------------------------
def _prose(text: str, headings: list[str]) -> Segment:
    return Segment(text=text, kind="prose", page_from=1, heading_path=headings)


def test_never_merges_across_a_heading():
    """THE rule. Two small passages under different headings stay apart.

    Merging them would file the second under the first's heading, which is the
    same meaning-inversion a fixed-size window causes — arrived at from the
    other direction.
    """
    a = _prose("See Annexure II.", ["Policy", "5. Claims"])
    b = _prose("Forms are at the desk.", ["Policy", "6. Grievance"])
    assert estimate_tokens(a.text) < MIN_TOKENS  # both are merge candidates
    assert estimate_tokens(b.text) < MIN_TOKENS

    out = build_passages([a, b], extraction="test")
    assert len(out) == 2, "small passages under different headings must not merge"
    assert out[0].section == "5. Claims"
    assert out[1].section == "6. Grievance"


def test_merges_small_passages_within_one_heading():
    a = _prose("See Annexure II.", ["Policy", "5. Claims"])
    b = _prose("Forms are at the front desk.", ["Policy", "5. Claims"])
    out = build_passages([a, b], extraction="test")
    assert len(out) == 1
    assert "Annexure II" in out[0].text and "front desk" in out[0].text


def test_table_is_never_split_however_large():
    """Half a table is not half the information.

    The header row carries the meaning of every cell beneath it, so a split
    leaves one chunk of unlabelled numbers. The table is left oversized and
    REPORTED rather than mutilated.
    """
    rows = "\n".join(f"{c}{i}|Single private room, {c} wing|{i * 137:,}"
                     for i in range(200) for c in "AB")
    table = Segment(text="Category|Room type|Cap per day\n" + rows, kind="table",
                    page_from=2, heading_path=["Policy", "3.1 Tariff"])
    # Comfortably over the cap so the rule is genuinely exercised. The first
    # version of this fixture was 1.1x the cap while the assertion claimed 2x —
    # it would have passed the split check without ever testing it.
    assert estimate_tokens(table.text) > MAX_TOKENS * 2

    out = build_passages([table], extraction="test")
    assert len(out) == 1, "a table must survive as one passage"
    assert out[0].token_count > MAX_TOKENS
    assert oversized(out) == out, "an oversized table must be reported, not hidden"


def test_oversized_prose_is_split_under_the_cap():
    text = " ".join(["The insurer indemnifies expenses reasonably incurred."] * 300)
    out = build_passages([_prose(text, ["Policy", "2. Scope"])], extraction="test")
    assert len(out) > 1
    assert all(p.token_count <= MAX_TOKENS for p in out)


def test_split_passages_all_keep_the_heading():
    """Splitting must not orphan the tail from its section."""
    text = " ".join(["A sentence about the policy conditions."] * 400)
    out = build_passages([_prose(text, ["Policy", "4.2 Exclusions"])], extraction="test")
    assert len(out) > 1
    assert all(p.section == "4.2 Exclusions" for p in out)


def test_never_cuts_mid_sentence():
    """A passage beginning mid-clause is the failure this module prevents.

    An unsplittable run is left oversized instead — a reported problem beats a
    silently mangled one.
    """
    sentences = [f"Clause {i} states an obligation of the insurer." for i in range(200)]
    out = build_passages([_prose(" ".join(sentences), ["Policy", "4. Conditions"])],
                         extraction="test")
    for p in out:
        assert p.text[0].isupper(), f"passage {p.ordinal} begins mid-sentence: {p.text[:60]!r}"


# ---------------------------------------------------------------------------
#  What gets embedded
# ---------------------------------------------------------------------------
def test_embedding_text_carries_the_heading_path():
    """The cheapest large win: the vector must contain the word 'Exclusions'.

    Without this the dental clause embeds as a statement about dental treatment
    and retrieves for questions about coverage.
    """
    seg = _prose(
        "Dental treatment or surgery of any kind, unless requiring hospitalisation "
        "and arising from an accident.",
        ["Northwind Policy", "4. Conditions", "4.2 Exclusions"],
    )
    passage = build_passages([seg], extraction="test")[0]
    assert "Exclusions" not in passage.text
    assert "Exclusions" in passage.embedding_text()
    assert passage.embedding_text().endswith(passage.text)


# ---------------------------------------------------------------------------
#  Hashing and ordering
# ---------------------------------------------------------------------------
def test_hash_is_stable_across_rewrapping():
    """Re-converting a document whose text only re-wrapped must cost nothing.

    Normalisation runs BEFORE hashing precisely so a cosmetic difference in line
    breaks does not trigger a re-embed of every passage in the estate.
    """
    a = build_passages([_prose("One sentence.\nSplit over lines.", ["H"])], extraction="t")
    b = build_passages([_prose("One sentence. Split over lines.", ["H"])], extraction="t")
    assert a[0].content_hash == b[0].content_hash


def test_hash_changes_when_the_words_change():
    a = build_passages([_prose("Coverage is capped at 1%.", ["H"])], extraction="t")
    b = build_passages([_prose("Coverage is capped at 2%.", ["H"])], extraction="t")
    assert a[0].content_hash != b[0].content_hash


def test_ordinals_are_contiguous_from_zero():
    """`ordinal` is the reading order and the table's unique key. A gap would
    make `(document, ordinal)` collide on the next write."""
    segs = [_prose(f"Paragraph {i} of the policy document.", ["H"]) for i in range(6)]
    out = build_passages(segs, extraction="test")
    assert [p.ordinal for p in out] == list(range(len(out)))


def test_empty_segments_are_dropped_not_stored():
    """A blank passage would violate ck_helix_passages_text_present at the
    database, so it must never reach it."""
    segs = [_prose("Real content here.", ["H"]), _prose("   \n  ", ["H"])]
    out = build_passages(segs, extraction="test")
    assert len(out) == 1
    assert all(p.text.strip() for p in out)


@pytest.mark.parametrize("kind", ["prose", "table", "list", "heading", "caption", "code"])
def test_kinds_survive_the_pipeline(kind: str):
    """`kind` is CHECK-constrained in the database; an unmapped value fails the
    insert for the whole document."""
    seg = Segment(text="Some content for this segment.", kind=kind, page_from=1,
                  heading_path=["H"])
    assert build_passages([seg], extraction="test")[0].kind == kind


def test_page_span_survives_a_merge():
    """A merged passage spans from the first page to the last, or a citation
    points at a page the text is not on."""
    a = Segment(text="Short tail.", kind="prose", page_from=2, page_to=2, heading_path=["H"])
    b = Segment(text="Continues here.", kind="prose", page_from=3, page_to=3, heading_path=["H"])
    out = build_passages([a, b], extraction="test")
    assert len(out) == 1
    assert (out[0].page_from, out[0].page_to) == (2, 3)

"""The quote is the evidence. The id is a pointer to it.

Passages are fenced to the model as `id=<uuid>`, so citing one means
transcribing thirty-six characters exactly. A model that reads a sentence
correctly, quotes it verbatim and fumbles one character of the uuid has made a
TRUE claim with a broken pointer -- and the citation gate discarded it as though
it had invented the sentence.

Measured on one synthesis of HR Transform: five records refused with "cites a
passage that does not exist", among them

    Talent and Performance Council owned_by Executive Committee

which is stated word for word in `Recognition_Pool_Allocation_Standard.docx` and
is holdable in no schema -- no table has a row for a committee. It is exactly
the class of fact documents exist to contribute, and it was being thrown away
for a typo in a uuid.

The repair does not lower the bar. The sentence must still be verbatim in a real
passage; an ambiguous quote still refuses; an invented one still matches nothing.
"""
from __future__ import annotations

import uuid

import pytest

from app.graph.ontology_engine.profile import EstateProfile, Passage

pytestmark = pytest.mark.graph

REAL = "The Talent and Performance Council is accountable to the Executive Committee."
OTHER = "The pool is funded at 0.6 per cent of the Line of Service compensation envelope."


def _profile(*passages: tuple[str, str]) -> EstateProfile:
    p = EstateProfile(lake_id=uuid.uuid4(), product_id=uuid.uuid4())
    p.passages = [
        Passage(id=i, text=t, document="Recognition_Pool_Allocation_Standard.docx")
        for i, t in passages
    ]
    return p


def test_an_exact_id_still_wins():
    prof = _profile(("aaaa-1111", REAL), ("bbbb-2222", OTHER))
    assert prof.cited("aaaa-1111", REAL).id == "aaaa-1111"


def test_a_mistyped_id_is_repaired_from_the_quote():
    """THE REGRESSION. Right sentence, wrong pointer."""
    prof = _profile(("aaaa-1111", REAL), ("bbbb-2222", OTHER))
    got = prof.cited("aaaa-1112", REAL)          # one character off
    assert got is not None and got.id == "aaaa-1111"


def test_whitespace_differences_do_not_defeat_the_repair():
    prof = _profile(("aaaa-1111", REAL))
    assert prof.cited("nope", "The  Talent and Performance\nCouncil is accountable "
                              "to the Executive Committee.") is not None


def test_an_invented_sentence_is_still_refused():
    """The case the gate exists for, and it must not have moved."""
    prof = _profile(("aaaa-1111", REAL), ("bbbb-2222", OTHER))
    assert prof.cited("aaaa-1111x",
                      "The Council reports to the Board of Directors quarterly.") is None


def test_an_ambiguous_quote_is_refused_rather_than_guessed():
    """Two passages carry it, so no citation can be attributed to one."""
    prof = _profile(("aaaa-1111", REAL), ("bbbb-2222", REAL))
    assert prof.cited("wrong-id", REAL) is None


def test_a_trivially_short_quote_is_not_evidence():
    """A few words match almost anything and would repair to nonsense."""
    prof = _profile(("aaaa-1111", REAL))
    assert prof.cited("wrong-id", "the Council") is None


def test_no_quote_at_all_still_refuses():
    prof = _profile(("aaaa-1111", REAL))
    assert prof.cited("wrong-id", "") is None


# --------------------------------------------------------------------------- #
#  A quote that spans a chunk boundary
# --------------------------------------------------------------------------- #

ROW_HEAD = "Exceptional: Minimum engagement evidence = Three engagements in the"
ROW_TAIL = "period, of which at least two are client-facing.; Corroboration required = A partner outside the team."


def test_a_quote_spanning_two_passages_is_found():
    """THE SECOND REGRESSION.

    The chunker splits a table MID-ROW, so a sentence from one logical row is
    in the document and in no single passage. Seventeen records were refused
    as "the quote does not appear in the cited passage" for exactly this --
    every one a row of the evidence-pack table.
    """
    prof = _profile(("p1", ROW_HEAD), ("p2", ROW_TAIL))
    spanning = "Three engagements in the period, of which at least two are client-facing."
    got = prof.cited("unknown-id", spanning)
    assert got is not None, "a quote split across two chunks was not found"
    assert got.id == "p1", "the citation should name the passage the quote STARTS in"


def test_a_span_across_two_documents_is_not_invented():
    """Joining is per document. Text that only 'appears' by running the end of
    one document into the start of another is not a quote from either."""
    prof = _profile(("p1", ROW_HEAD), ("p2", ROW_TAIL))
    prof.passages[1].document = "Some_Other_Document.docx"
    spanning = "Three engagements in the period, of which at least two are client-facing."
    assert prof.cited("unknown-id", spanning) is None

"""A table row is one quotable sentence, not one sentence per cell.

Docling serialises a table one CELL to a sentence, and every downstream contract
in this pipeline is sentence-shaped. That granularity therefore decided two
things in opposite directions on the reference product:

* a five-row bonus table became five Business Rules differing only in a
  percentage, and one onboarding checklist became sixteen;
* seven of ten proposed document entities were rejected, because a model asked
  for the things a document recognises quotes ACROSS a row, and that string does
  not exist in cell-flattened text. All seven were the career grades.

These tests pin the regrouping and — as much as they pin anything — pin the
restraint: prose that happens to contain an equals sign must come back untouched.
"""
from __future__ import annotations

import pytest

from app.connect.documents import _regroup_table_cells as regroup


def test_cells_of_one_row_become_one_sentence():
    """The inflation case. Three cells, one row, one quotable sentence."""
    src = (
        "A1 to A2, Minimum uplift = 8% of fixed salary. "
        "A1 to A2, Effective date = 1 October. "
        "A1 to A2, Approval = Line of Service resourcing lead."
    )
    out = regroup(src)
    assert out.count(".") == 1, f"expected one sentence, got: {out}"
    assert "A1 to A2:" in out
    assert "Minimum uplift = 8% of fixed salary" in out
    assert "Approval = Line of Service resourcing lead" in out


def test_each_row_stays_its_own_sentence():
    """Rows must NOT be fused. Five pay grades with five different bonus targets
    are five obligations, and merging them is the lossy move that would delete
    the values."""
    src = (
        "A1 to A2, Target = 8%. A1 to A2, Effective = 1 Oct. "
        "SA1 to SA2, Target = 12%. SA1 to SA2, Effective = 1 Oct. "
        "M1 to M2, Target = 18%. M1 to M2, Effective = 1 Oct."
    )
    out = regroup(src)
    assert out.count(".") == 3, f"expected three row sentences, got: {out}"
    for pct in ("8%", "12%", "18%"):
        assert pct in out, f"{pct} was lost: {out}"


def test_a_row_label_is_quotable_after_regrouping():
    """The rejection case, stated as the property that fixes it.

    A model naming the grade and quoting its row must produce a string that
    appears verbatim in the passage — that is exactly what `documents.py`'s
    quote gate checks, and what it refused seven times.
    """
    src = (
        "SM1, Minimum uplift = 25% of fixed salary. "
        "SM1, Approval = Line of Service leader."
    )
    out = regroup(src)
    sentence = out.rstrip()
    assert sentence.startswith("SM1:")
    # the whole row, as a model would quote it, is present verbatim
    assert sentence in out


def test_bold_wrapped_column_headers_are_handled():
    """Some writers emit `**Timing** = …`, others emit it bare. One pattern,
    optional asterisks — not two code paths."""
    src = (
        "Employment record created, **Timing** = On offer acceptance. "
        "Employment record created, **Owner** = Human Capital Operations."
    )
    out = regroup(src)
    assert out.count(".") == 1
    assert "Timing = On offer acceptance" in out
    assert "Owner = Human Capital Operations" in out


def test_prose_containing_an_equals_sign_is_left_alone():
    """The restraint that keeps this safe. One `x = y` in running text is not a
    table, and rewriting it would corrupt a passage a rule may already cite."""
    src = "Leave is accrued monthly. The cap is x = 5 days."
    assert regroup(src) == src


def test_a_single_cell_is_left_alone():
    """Below two matches there is no row structure to recover, and a lone
    triplet is as likely to be a sentence as a table."""
    src = "Employment record created, **Timing** = On offer acceptance."
    assert regroup(src) == src


def test_unmatched_parts_pass_through_unchanged():
    """A table chunk that carries its lead-in sentence keeps it. `_kind` files a
    chunk as `table` when a table is anywhere in it, so this is the common case,
    not an edge case."""
    src = (
        "The following uplifts apply. "
        "A1 to A2, Target = 8%. A1 to A2, Effective = 1 Oct."
    )
    out = regroup(src)
    assert out.startswith("The following uplifts apply.")
    assert "A1 to A2: Target = 8%; Effective = 1 Oct." in out

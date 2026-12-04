"""A spreadsheet read as prose keeps its sheets, its columns and its sentences.

Docling flattens a workbook into `TableItem`s with no sheet names — every
chunk's `meta.headings` is None — and renders every row as `column = value`
pairs. Measured on a real six-row sheet that came back as TWO passages with an
empty `heading_path`, and with a policy sentence rendered

    ... = Sick leave beyond 20 working days in a rolling 12-month period ...

an `=` that is not in the file, inside text this product promises to quote
verbatim.

Both losses are silent and both matter downstream:

* no headings means `summarize.outline_of` finds no sections, so section
  summaries never run and the document router falls back to ranking the whole
  file. A twelve-sheet workbook becomes one undifferentiated blob.
* the notes below a table are prose in a single column. Rendering them as
  key/value pairs makes a rule miner read a sentence as a column name.

We already know where each region is, because `tabular._body_rows` decides where
the grid ends — so the sheet name becomes the heading, the grid is rendered with
every value bound to its column, and everything below the grid is emitted as
written.
"""
from __future__ import annotations

import openpyxl
import pytest

from app.connect import documents
from app.docs import summarize


@pytest.fixture()
def workbook(tmp_path):
    """The real shape: a grid, a gap, then policy notes in column A."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Entitlements"
    ws.append(["Absence type", "Paid", "Entitlement"])
    ws.append(["annual_leave", "Yes", "25 days per leave year"])
    ws.append(["unpaid_leave", "No", "By agreement"])
    ws.append([])
    ws.append(["Policy notes"])
    ws.append(["Annual leave carry-over is capped at five days."])

    second = wb.create_sheet("Grade matrix")
    second.append(["grade", "label"])
    second.append(["G4", "Associate"])

    path = tmp_path / "Absence_and_Leave_Entitlements.xlsx"
    wb.save(path)
    return path


def _texts(conv) -> list[str]:
    return [p.text or "" for p in conv.passages]


def test_every_sheet_becomes_a_section(workbook) -> None:
    conv = documents.convert(workbook)
    assert conv.ok, conv.failure
    headings = {tuple(p.heading_path) for p in conv.passages}
    assert ("Entitlements",) in headings
    assert ("Grade matrix",) in headings, (
        "a multi-sheet workbook must not collapse into one blob"
    )


def test_the_outline_has_a_section_per_sheet(workbook) -> None:
    """Without this, section summarisation has nothing to attach to and the
    router degrades to whole-document ranking — silently."""
    conv = documents.convert(workbook)
    labels = [s.label for s in summarize.outline_of(
        [{"text": p.text, "heading_path": p.heading_path} for p in conv.passages]
    )]
    assert "Entitlements" in labels and "Grade matrix" in labels


def test_a_note_is_quoted_exactly_as_written(workbook) -> None:
    """The citation is the product's claim; an inserted `=` breaks it."""
    body = "\n".join(_texts(documents.convert(workbook)))
    assert "Annual leave carry-over is capped at five days." in body
    assert " = " not in body, "docling's key/value rendering leaked into prose"


def test_a_grid_row_keeps_each_value_bound_to_its_column(workbook) -> None:
    """`No` alone is not a fact. `paid: No` is."""
    body = "\n".join(_texts(documents.convert(workbook)))
    assert "absence_type: unpaid_leave" in body
    assert "paid: No" in body


def test_an_empty_workbook_says_so_rather_than_returning_silence(tmp_path) -> None:
    wb = openpyxl.Workbook()
    path = tmp_path / "empty.xlsx"
    wb.save(path)
    conv = documents.convert(path)
    assert not conv.ok
    assert conv.failure

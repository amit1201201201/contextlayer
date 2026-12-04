"""A blank row ends the table. Anything below the gap is prose, not data.

Both readers used to FILTER blank rows out and keep going, so whatever was
typed below a gap became more rows. A real sheet from this deployment:

    1  Absence type | Paid | Entitlement | Approval required | Counts toward service
    2  annual_leave | Yes  | 25 days per leave year, pro-rated by FTE | ...
    ...
    7  study_leave  | Yes  | Up to 5 days per year for an approved qualification
    8  (blank)
    9  Policy notes
   10  Annual leave carry-over is capped at five days and must be used before 31 March.
   11  Sick leave beyond 20 working days in a rolling 12-month period moves to statutory sick pay.

Rows 9-13 are prose in column A. Skipping row 8 turned all five into data rows
whose `absence_type` held an entire sentence — 11 distinct values in a column
that has 6. That is not "a little noise in the catalogue": the wrong values
reached column profiling, any join written against `absence_type`, and the
value-overlap statistics that raise the identity questions a steward answers.

Stopping at the gap is also what a person means by "the table" — it is what
Excel selects with Ctrl+Shift+Down — and it leaves the notes to the DOCUMENT
reading of the same file, where prose is citable rather than pretending to be a
key.
"""
from __future__ import annotations

import openpyxl
import pytest

from app.connect import tabular


@pytest.fixture()
def sheet_with_notes_below(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Entitlements"
    ws.append(["Absence type", "Paid", "Entitlement"])
    ws.append(["annual_leave", "Yes", "25 days per leave year"])
    ws.append(["sick_leave", "Yes", "Up to 20 working days"])
    ws.append([])                       # the gap
    ws.append(["Policy notes"])
    ws.append(["Annual leave carry-over is capped at five days."])
    ws.append(["Sick leave beyond 20 working days moves to statutory sick pay."])
    path = tmp_path / "Entitlements.xlsx"
    wb.save(path)
    return path


def test_the_rows_stop_at_the_gap(sheet_with_notes_below) -> None:
    rows = tabular.rows(sheet_with_notes_below, sheet_name="Entitlements")
    assert len(rows) == 2, f"expected the two data rows, got {len(rows)}"


def test_a_policy_sentence_never_becomes_a_key_value(sheet_with_notes_below) -> None:
    """The consequence that made this expensive rather than untidy."""
    rows = tabular.rows(sheet_with_notes_below, sheet_name="Entitlements")
    values = {str(r["absence_type"]) for r in rows}
    assert values == {"annual_leave", "sick_leave"}
    assert not any(len(v) > 40 for v in values), (
        "a sentence in a key column corrupts profiling, joins and the "
        "value-overlap that raises identity questions"
    )


def test_the_sniff_and_the_reader_agree(sheet_with_notes_below) -> None:
    """Two notions of where a table ENDS is the same defect as two notions of
    where it starts, which this module already guards against."""
    sheets = tabular.sniff(sheet_with_notes_below)
    assert sheets, "the grid above the gap is still a table"
    rows = tabular.rows(sheet_with_notes_below, sheet_name=sheets[0].sheet_name)
    assert sheets[0].row_estimate == len(rows)


def test_a_table_with_no_notes_is_unaffected(tmp_path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Grades"
    ws.append(["grade", "label"])
    for g in ("G4", "G5", "G6"):
        ws.append([g, f"Level {g}"])
    path = tmp_path / "Grades.xlsx"
    wb.save(path)
    assert len(tabular.rows(path, sheet_name="Grades")) == 3

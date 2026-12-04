"""A spreadsheet that is a table is ALSO still a document.

The two readings answer different questions about the same bytes, and the
product needs both:

  * as a TABLE, `Job_Grade_Matrix_2026.xlsx` can be joined -- "which employees
    are paid below the minimum for their grade" reaches `grade`, `min_annual_gbp`
    and `employees` in one query;
  * as a DOCUMENT, it can be QUOTED -- "what does a G6 get" wants a citable
    clause, and docling keeps every value bound to its header when it converts a
    workbook.

Discovery used to make these exclusive: a workbook whose sheet sniffed as a
table emitted table objects and `continue`d past the kind ladder, so it produced
tables INSTEAD OF prose. The cost was invisible, because a table concept is a
real concept -- it just carries a column list as its body and no passages, so
nothing in the sheet was quotable and the file silently left retrieval.

Both objects coexist safely: they do not collide on
`uq_helix_discovered_objects (org, connection, schema, object_name)` because the
table is named by its SQL identifier (`job_grade_matrix_2026`) and the document
by its filename (`Job_Grade_Matrix_2026.xlsx`).
"""
from __future__ import annotations

import openpyxl
import pytest

from app.autopilot.compose import DOCUMENT_KINDS
from app.connect import get_connector


@pytest.fixture()
def folder(tmp_path):
    """One workbook that sniffs as a table, one that cannot."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Grade matrix"
    ws.append(["grade", "label", "min_annual_gbp"])
    ws.append(["G4", "Associate", 38000])
    ws.append(["G5", "Consultant", 52000])
    wb.save(tmp_path / "Job_Grade_Matrix_2026.xlsx")

    # Prose, not a grid: one column, so `tabular.sniff` declines it.
    wb2 = openpyxl.Workbook()
    wb2.active.append(["Minutes of the remuneration meeting"])
    wb2.save(tmp_path / "Meeting_Notes.xlsx")
    return tmp_path


def _by_kind(objects):
    out: dict[str, list[str]] = {}
    for o in objects:
        out.setdefault(o.object_kind, []).append(o.object_name)
    return out


def test_a_grid_workbook_yields_a_table_AND_a_document(folder) -> None:
    found = _by_kind(get_connector("files").discover({"root_path": str(folder)}))

    assert "job_grade_matrix_2026" in found.get("table", []), (
        "the sheet must still be queryable -- this is what the table path bought"
    )
    assert "Job_Grade_Matrix_2026.xlsx" in found.get("spreadsheet", []), (
        "the same workbook must ALSO be readable as prose; emitting only the "
        "table is what removed the file from retrieval"
    )


def test_the_document_half_is_routed_as_a_document(folder) -> None:
    """`spreadsheet` has to be a kind Compose plans as a Document, or the extra
    object is inert and the fix buys nothing."""
    assert "spreadsheet" in DOCUMENT_KINDS


def test_the_two_objects_name_each_other(folder) -> None:
    """Otherwise the pair reads as a duplicate and somebody deletes one."""
    objs = get_connector("files").discover({"root_path": str(folder)})
    doc = next(o for o in objs if o.object_name == "Job_Grade_Matrix_2026.xlsx")
    marker = [c for c in (doc.columns or []) if c.get("name") == "_also_tables"]
    assert marker, "the document does not say which tables came out of the same file"
    assert "job_grade_matrix_2026" in str(marker[0].get("value_sample"))


def test_a_workbook_that_is_not_a_grid_is_unaffected(folder) -> None:
    """Shape decides. Prose in a .xlsx keeps the document path and mints no table."""
    found = _by_kind(get_connector("files").discover({"root_path": str(folder)}))
    assert "Meeting_Notes.xlsx" in found.get("spreadsheet", [])
    assert not any(n.startswith("meeting_notes") for n in found.get("table", []))

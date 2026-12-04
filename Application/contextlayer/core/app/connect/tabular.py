"""A spreadsheet that is a table, read as a table.

**What this changes.** A `.csv` or `.xlsx` was catalogued by its file metadata —
`filename`, `extension`, `size_bytes`, `relative_path` — and then routed down the
prose path, where docling turned each row into a sentence
(`G4, Min annual (GBP) = 38000`). That conversion is good and this module does
not replace it: every value stays bound to its column header, so the sheet is
citable clause by clause and a question about it can be *answered*.

What it could never be is **queried**. `Job_Grade_Matrix_2026.xlsx` holds the
minimum salary for every grade, and *"which employees are paid below the minimum
for their grade"* is a join between that sheet and `employees` — one the planner
could not write, because the sheet was not in the catalogue as a table and had no
columns to name. The file was in the lake, fully readable, and structurally
unable to answer the question it exists to answer.

**Shape decides, not the extension.** A `.xlsx` is a container, not a promise: it
may hold a grade matrix, or a page of meeting notes with a merged title cell.
Routing on the extension would send both the same way and be wrong for one of
them. So `sniff` *measures*: a header row whose cells are all present and
distinct, at least one data row beneath it, consistent arity, and at least two
columns. Everything that passes is a table; everything else keeps the prose path
it has today, and the plan says which happened. That is the same discipline
`semantic/normalize.py` applies to a column — declare from evidence, and where
the evidence is absent, do not guess.

**Types are claimed only when every value agrees.** A column is `bigint` when
every non-empty sampled value parses as an integer, and `text` the moment one
does not. A column that is 99% dates and 1% "N/A" is text, because a type that
is nearly right produces a query that fails at the source, or worse, one that
silently drops the rows that did not fit.

**Reading is bounded and read-only.** The workbook opens `read_only=True,
data_only=True` — formulas are never evaluated, only their last computed value is
read — and every walk is capped. Nothing here writes to the customer's file.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

#: Rows read to infer types and estimate size. Deliberately small: this runs at
#: DISCOVERY, which is the structure plane, and a discovery pass that reads a
#: million-row export is an extraction wearing a discovery's name.
SNIFF_ROWS = 200

#: Hard cap on rows loaded to answer one query. A spreadsheet past this is a
#: database wearing a filename, and the honest answer is to say so rather than
#: to hold it all in memory.
MAX_QUERY_ROWS = 50_000

#: Below two columns a sheet is a list, and modelling it as a table adds a name
#: and no ability to join.
MIN_COLUMNS = 2

#: Sheets inspected per workbook. A workbook with more is unusual enough that
#: the cut is worth stating rather than raising the bound.
MAX_SHEETS = 12

#: Rows searched for the header before giving up.
#:
#: The header is NOT reliably the first row. A hand-made sheet opens with a
#: title, a subtitle and a blank line, and the real header sits at row 4 —
#: measured on a real workbook here, `13_Customer_Feedback_AIStudio.xlsx`:
#:
#:     0  NorthwindCloud AI Studio — Customer Feedback
#:     1  50 reviews collected on …
#:     2  (blank)
#:     3  Date | Customer ID | Tier | Rating | Comment   <- the header
#:
#: Taking row 0 rejects that sheet as "not a table" because its banner row has
#: blank cells beside the title. Refusing a genuine table on the strength of its
#: cover line is the same class of error as reading a policy PDF's letterhead as
#: its description.
HEADER_SEARCH_ROWS = 12

_SAFE = re.compile(r"[^a-z0-9_]+")
_TRUE = {"true", "t", "yes", "y", "1"}
_FALSE = {"false", "f", "no", "n", "0"}


def identifier(text: str) -> str:
    """A SQL-safe identifier from a filename or sheet name.

    `Job_Grade_Matrix_2026.xlsx` → `job_grade_matrix_2026`. Required because
    `gateway.dataquery._resource` refuses an object name that is not a plain
    identifier — correctly, since that name reaches generated SQL — and a
    filename carries dots, spaces and hyphens that would have to be quoted or
    stripped somewhere less careful.
    """
    stem = Path(str(text)).stem if "." in str(text) else str(text)
    slug = _SAFE.sub("_", stem.strip().lower()).strip("_")
    if not slug:
        return "sheet"
    if slug[0].isdigit():
        slug = f"t_{slug}"
    return slug[:63]


@dataclass
class Sheet:
    """One tabular sheet, as the catalogue will hold it."""

    identifier: str
    display_name: str
    #: `None` for a CSV, which has exactly one sheet and no name for it.
    sheet_name: str | None = None
    columns: list[dict[str, Any]] = field(default_factory=list)
    row_estimate: int = 0
    #: True when the sniff hit `SNIFF_ROWS` — the estimate is a floor, not a
    #: count, and a caller that reports it as a count is reporting a guess.
    row_estimate_is_floor: bool = False

    @property
    def column_names(self) -> list[str]:
        return [c["name"] for c in self.columns]


def sniff(path: Path | str, *, sniff_rows: int = SNIFF_ROWS) -> list[Sheet]:
    """Every sheet in this file that is genuinely a table. `[]` if none is.

    Never raises. An unreadable, encrypted or malformed file is a file with no
    tables in it, and the caller routes it down the prose path where the failure
    is already reported as an outcome.
    """
    path = Path(path)
    suffix = path.suffix.lower()
    try:
        if suffix in (".csv", ".tsv"):
            return _sniff_delimited(path, sniff_rows=sniff_rows)
        if suffix in (".xlsx", ".xlsm", ".xls"):
            return _sniff_workbook(path, sniff_rows=sniff_rows)
    except Exception as exc:  # noqa: BLE001
        log.info("tabular sniff declined %s: %s", path.name, exc)
    return []


def rows(
    path: Path | str,
    *,
    sheet_name: str | None = None,
    limit: int = MAX_QUERY_ROWS,
) -> list[dict[str, Any]]:
    """The sheet's data rows, keyed by column identifier, bounded.

    Values are returned as read — coercion belongs to whoever declared the type,
    and doing it twice in two places is how the two come to disagree.
    """
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix in (".csv", ".tsv"):
        return _rows_delimited(path, limit=limit)
    if suffix in (".xlsx", ".xlsm", ".xls"):
        return _rows_workbook(path, sheet_name=sheet_name, limit=limit)
    return []


# --------------------------------------------------------------------------- #
#  Delimited files
# --------------------------------------------------------------------------- #
def _dialect(path: Path, sample: str):
    if path.suffix.lower() == ".tsv":
        return csv.excel_tab
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        return csv.excel


def _sniff_delimited(path: Path, *, sniff_rows: int) -> list[Sheet]:
    text = path.read_text(encoding="utf-8", errors="strict")
    if not text.strip():
        return []
    dialect = _dialect(path, text[:8192])
    reader = csv.reader(io.StringIO(text), dialect)
    grid = []
    for i, row in enumerate(reader):
        if i > sniff_rows:
            break
        grid.append(row)

    sheet = _table_from_grid(
        grid, identifier(path.name), path.name, sniff_rows=sniff_rows
    )
    return [sheet] if sheet else []


def _rows_delimited(path: Path, *, limit: int) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8", errors="strict")
    dialect = _dialect(path, text[:8192])
    reader = csv.reader(io.StringIO(text), dialect)
    grid = list(reader)
    return _rows_from_grid(grid, limit=limit)


# --------------------------------------------------------------------------- #
#  Workbooks
# --------------------------------------------------------------------------- #
def _open_workbook(path: Path):
    import openpyxl  # noqa: PLC0415

    # `data_only=True` returns the last computed value of a formula rather than
    # the formula text. A cell holding `=B2*1.1` must catalogue as the number a
    # person would see, and openpyxl cannot evaluate — so a workbook never
    # opened by Excel yields None here, which the type inference treats as an
    # absent value rather than as a zero.
    return openpyxl.load_workbook(path, read_only=True, data_only=True)


def _sniff_workbook(path: Path, *, sniff_rows: int) -> list[Sheet]:
    wb = _open_workbook(path)
    try:
        out: list[Sheet] = []
        for ws in wb.worksheets[:MAX_SHEETS]:
            grid = [
                ["" if c is None else c for c in row]
                for row in ws.iter_rows(max_row=sniff_rows + 1, values_only=True)
            ]
            multi = len(wb.worksheets) > 1
            ident = (
                f"{identifier(path.name)}__{identifier(ws.title)}"
                if multi else identifier(path.name)
            )
            display = f"{path.name} · {ws.title}" if multi else path.name
            sheet = _table_from_grid(
                grid, ident[:63], display, sniff_rows=sniff_rows,
                sheet_name=ws.title,
            )
            if sheet:
                out.append(sheet)
        return out
    finally:
        wb.close()


def _rows_workbook(path: Path, *, sheet_name: str | None, limit: int) -> list[dict[str, Any]]:
    wb = _open_workbook(path)
    try:
        ws = wb[sheet_name] if sheet_name and sheet_name in wb.sheetnames else wb.worksheets[0]
        # `limit` counts DATA rows, and the header may not be row 1 — a sheet
        # with a title, a subtitle and a blank line puts it at row 4. Reading
        # exactly `limit + 1` rows off the top therefore cut the data to zero on
        # the very sheets `HEADER_SEARCH_ROWS` exists to support: the header was
        # the last row fetched, nothing followed it, and the reader concluded
        # the sheet was not a table it had just catalogued as one.
        grid = [
            ["" if c is None else c for c in row]
            for row in ws.iter_rows(max_row=limit + HEADER_SEARCH_ROWS + 1, values_only=True)
        ]
        return _rows_from_grid(grid, limit=limit)
    finally:
        wb.close()


# --------------------------------------------------------------------------- #
#  Is this grid a table?
# --------------------------------------------------------------------------- #
def _header_names(header: list[Any]) -> list[str] | None:
    """Column identifiers, or `None` when this row is not a header.

    Every cell must be present and the identifiers must be distinct. A blank
    cell means the row is a title or a merged banner, and a duplicate means two
    columns would answer to the same name — which produces a query that reads
    one column while the reader believes it read the other.
    """
    names: list[str] = []
    for cell in header:
        text = str(cell).strip() if cell is not None else ""
        if not text:
            return None
        name = identifier(text)
        if not name or name in names:
            return None
        names.append(name)
    return names or None


def _find_header(grid: list[list[Any]]) -> tuple[int, list[Any], list[str]] | None:
    """The header row, its cells, and its column identifiers.

    Searches the first `HEADER_SEARCH_ROWS` rows for the first one that is a
    valid header AND has a data row beneath it. Requiring the data row is what
    stops a two-cell subtitle from being accepted as a two-column header: a
    banner has nothing under it that matches its width.

    The FIRST match wins rather than the widest. A later, wider row inside the
    body would be a second table on the same sheet, and silently switching to it
    would return rows the header above does not describe.
    """
    for index, raw in enumerate(grid[:HEADER_SEARCH_ROWS]):
        header = list(raw or [])
        # Trailing empty columns come from a sheet whose used-range is wider
        # than its data. Trimmed rather than treated as unnamed columns.
        while header and not str(header[-1]).strip():
            header.pop()

        names = _header_names(header)
        if names is None or len(names) < MIN_COLUMNS:
            continue

        # A header with nothing under it is a title, not a header.
        following = [r for r in grid[index + 1:] if any(str(c).strip() for c in (r or []))]
        if not following:
            continue
        first = list(following[0])
        while first and not str(first[-1]).strip():
            first.pop()
        # The row beneath must be able to fill the header. A one-cell line under
        # a five-column header is a note, and accepting it would produce a table
        # of four permanently empty columns.
        if len(first) < len(names):
            continue
        return index, header, names
    return None


def _body_rows(grid: list[list], start: int) -> list[list]:
    """The table's data rows: everything until the grid stops.

    **A BLANK ROW ENDS THE TABLE — it is not skipped.** This filtered blanks out
    and kept going, so anything typed below a gap was read as more data. A real
    sheet from this deployment:

        1  Absence type | Paid | Entitlement | Approval required | ...
        2  annual_leave | Yes  | 25 days ...
        ...
        7  study_leave  | Yes  | Up to 5 days ...
        8  (blank)
        9  Policy notes
       10  Annual leave carry-over is capped at five days ...
       11  Sick leave beyond 20 working days ... moves to statutory sick pay.

    Rows 9-13 are prose in column A. Skipping row 8 turned all five into data
    rows whose `absence_type` was an entire sentence, giving that column 11
    distinct values instead of 6 -- which then reached column profiling, any
    join written against it, and the value-overlap that raises identity
    questions. The table did not merely include some junk; it made a key column
    wrong.

    Stopping at the gap is also what a person means by the table: it is what
    Excel selects with Ctrl+Shift+Down, and it leaves the notes to the document
    reading of the same file, which is where prose belongs and where it stays
    citable.
    """
    body: list[list] = []
    for row in grid[start + 1:]:
        if not any(str(c).strip() for c in (row or [])):
            break
        body.append(row)
    return body


def _table_from_grid(
    grid: list[list[Any]],
    ident: str,
    display: str,
    *,
    sniff_rows: int,
    sheet_name: str | None = None,
) -> Sheet | None:
    """The measured shape test. Returns `None` when this is not a table."""
    found = _find_header(grid)
    if found is None:
        return None
    start, header, names = found

    body = _body_rows(grid, start)
    if not body:
        return None

    width = len(names)
    # Consistent arity. A row wider than its header is a sheet with notes
    # alongside the table, and reading it as a table would silently drop them.
    for row in body[:sniff_rows]:
        trimmed = list(row)
        while trimmed and not str(trimmed[-1]).strip():
            trimmed.pop()
        if len(trimmed) > width:
            return None

    columns = [
        {
            "name": name,
            "type": _infer_type([_cell(r, i) for r in body]),
            "value_sample": next(
                (str(_cell(r, i)) for r in body if str(_cell(r, i)).strip()), ""
            ),
            # The header exactly as written, kept beside the identifier so a
            # steward reading the catalogue sees `Min annual (GBP)` and not only
            # `min_annual_gbp`.
            "source_name": str(header[i]).strip(),
        }
        for i, name in enumerate(names)
    ]
    return Sheet(
        identifier=ident, display_name=display, sheet_name=sheet_name,
        columns=columns, row_estimate=len(body),
        row_estimate_is_floor=len(body) >= sniff_rows,
    )


def _rows_from_grid(grid: list[list[Any]], *, limit: int) -> list[dict[str, Any]]:
    # THE SAME HEADER SEARCH the sniff used. Two different notions of "where the
    # table starts" would mean the catalogue describes columns the reader never
    # returns — the shape of defect `_normalise_fk` already cost this codebase
    # once: one dataset, two readers, one of them silently wrong.
    found = _find_header(grid)
    if found is None:
        return []
    start, _header, names = found
    out: list[dict[str, Any]] = []
    # THE SAME TERMINATION the sniff uses -- see `_body_rows`. Two notions of
    # where the table ENDS is the same defect as two notions of where it starts.
    for row in _body_rows(grid, start):
        out.append({name: _cell(row, i) for i, name in enumerate(names)})
        if len(out) >= limit:
            break
    return out


def _cell(row: list[Any], index: int) -> Any:
    value = row[index] if index < len(row) else None
    return "" if value is None else value


# --------------------------------------------------------------------------- #
#  Types
# --------------------------------------------------------------------------- #
def _infer_type(values: list[Any]) -> str:
    """The type EVERY non-empty value agrees on, or `text`.

    Unanimity, not majority. A column that is 99% dates and 1% `N/A` is text: a
    type that is nearly right produces SQL the source rejects, or — worse — one
    that runs and quietly excludes the rows that did not fit.
    """
    seen = [v for v in values if str(v).strip() != ""]
    if not seen:
        return "text"

    if all(isinstance(v, bool) for v in seen):
        return "boolean"
    if all(isinstance(v, dt.datetime) for v in seen):
        return "timestamp without time zone"
    if all(isinstance(v, dt.date) for v in seen):
        return "date"

    texts = [str(v).strip() for v in seen]
    if all(t.lower() in _TRUE or t.lower() in _FALSE for t in texts):
        return "boolean"
    if all(_is_int(t) for t in texts):
        return "bigint"
    if all(_is_float(t) for t in texts):
        return "double precision"
    if all(_is_iso_date(t) for t in texts):
        return "date"
    return "text"


def _is_int(text: str) -> bool:
    try:
        int(text.replace(",", ""))
    except ValueError:
        return False
    return True


def _is_float(text: str) -> bool:
    try:
        float(text.replace(",", ""))
    except ValueError:
        return False
    return True


def _is_iso_date(text: str) -> bool:
    try:
        dt.date.fromisoformat(text[:10])
    except ValueError:
        return False
    return len(text) >= 10

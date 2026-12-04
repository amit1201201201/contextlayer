"""A grade matrix is a table, and the question it exists to answer is a join.

`Job_Grade_Matrix_2026.xlsx` holds the minimum salary for every grade. *"Which
employees are paid below the minimum for their grade"* is a join between that
sheet and `employees` — and the planner could not write it, because every
tabular file was catalogued by its **metadata**:

    filename | extension | size_bytes | relative_path

Four columns, none of them `grade`. The sheet then took the prose path, where
docling's conversion is genuinely good — each row keeps its headers, so a
passage reads `G4, Min annual (GBP) = 38000` and stays citable. It was readable,
answerable and structurally unable to be queried: `dataquery._execute` refuses
any connector without `fetch_rows`, and the files connector had none.

**Shape decides, not the extension.** A `.xlsx` is a container. Routing on the
suffix would send a grade matrix and a page of meeting notes down the same path
and be wrong for one of them. So discovery *measures*, and these tests hold the
measurement honest in both directions — a table must be found, and a sheet that
is not one must not be forced into a shape it does not have.

**And the engine must not become a way to write.** SQL now executes in-process,
so the read-only guarantee moves from "the source refuses" to "this code
refuses". That is a promise worth a test per verb.
"""

from __future__ import annotations

import csv
import hashlib
import shutil
from pathlib import Path

import pytest

from app.connect import tabular
from app.connect.files import FilesConnector
from app.connect.spi import SilentFailure

GRADES = [
    ["grade", "label", "min_annual_gbp", "max_annual_gbp", "notice_months"],
    ["G4", "Associate", 38000, 52000, 1],
    ["G5", "Consultant", 52000, 71000, 2],
    ["G6", "Manager", 71000, 96000, 3],
]


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    with (tmp_path / "job_grade_matrix_2026.csv").open("w", newline="", encoding="utf-8") as fh:
        csv.writer(fh).writerows(GRADES)
    return tmp_path


@pytest.fixture
def connector():
    return FilesConnector()


def _cfg(folder: Path) -> dict:
    return {"root_path": str(folder)}


def _as_plan_objects(discovered):
    """Discovery rows in the shape `autopilot.compose._objects` produces them.

    Built from the connector's real output rather than hand-written, so a change
    to what discovery emits reaches these tests instead of passing against a
    fixture that no longer resembles it.
    """
    return [
        {
            "id": None, "connection_id": None, "connection_name": "policies",
            "kind": o.object_kind, "schema": o.schema_name, "name": o.object_name,
            "columns": o.columns or [], "foreign_keys": o.declared_foreign_keys or [],
            "sensitivity": "internal", "evidence": [],
        }
        for o in discovered
    ]


# --------------------------------------------------------------------------- #
#  1 · Shape decides
# --------------------------------------------------------------------------- #
class TestWhatCountsAsATable:
    def test_a_grade_matrix_is_discovered_with_its_real_columns(self, connector, folder):
        objects = connector.discover(_cfg(folder))
        table = next(o for o in objects if o.object_kind == "table")
        names = [c["name"] for c in table.columns if not c["name"].startswith("_")]
        assert names == ["grade", "label", "min_annual_gbp", "max_annual_gbp", "notice_months"]
        assert "filename" not in names, "the metadata columns were the defect"

    def test_the_object_name_is_a_usable_sql_identifier(self, connector, folder):
        """`gateway.dataquery._resource` refuses anything else — correctly, since
        the name reaches generated SQL."""
        from app.gateway.hybrid import _IDENT

        objects = connector.discover(_cfg(folder))
        table = next(o for o in objects if o.object_kind == "table")
        assert _IDENT.fullmatch(table.object_name)

    def test_types_are_claimed_from_the_values(self, connector, folder):
        objects = connector.discover(_cfg(folder))
        table = next(o for o in objects if o.object_kind == "table")
        types = {c["name"]: c["type"] for c in table.columns}
        assert types["min_annual_gbp"] == "bigint"
        assert types["grade"] == "text"

    def test_one_value_that_disagrees_makes_the_column_text(self, tmp_path):
        """Unanimity, not majority. A column that is 99% numbers and 1% "N/A" is
        text — a type that is nearly right produces SQL the source rejects, or
        one that runs and quietly drops the rows that did not fit."""
        p = tmp_path / "mixed.csv"
        p.write_text("grade,minimum\nG4,38000\nG5,N/A\n", encoding="utf-8")
        sheet = tabular.sniff(p)[0]
        assert {c["name"]: c["type"] for c in sheet.columns}["minimum"] == "text"

    def test_a_sheet_of_prose_is_not_forced_into_a_table(self, tmp_path):
        """It keeps the Document path, where it is still citable."""
        p = tmp_path / "notes.csv"
        p.write_text("Meeting notes\n\nWe agreed to revisit the policy.\n", encoding="utf-8")
        assert tabular.sniff(p) == []

    def test_a_single_column_list_is_not_a_table(self, tmp_path):
        """Modelling it as one adds a name and no ability to join."""
        p = tmp_path / "list.csv"
        p.write_text("grade\nG4\nG5\n", encoding="utf-8")
        assert tabular.sniff(p) == []

    def test_a_header_with_a_blank_cell_is_not_a_header(self, tmp_path):
        p = tmp_path / "gap.csv"
        p.write_text("grade,,minimum\nG4,x,38000\n", encoding="utf-8")
        assert tabular.sniff(p) == []

    def test_two_columns_with_the_same_name_are_refused(self, tmp_path):
        """Two columns answering to one name produces a query that reads one
        while the reader believes it read the other."""
        p = tmp_path / "dupe.csv"
        p.write_text("grade,Grade\nG4,G4\n", encoding="utf-8")
        assert tabular.sniff(p) == []

    def test_a_title_banner_above_the_header_does_not_hide_the_table(self, tmp_path):
        """Measured on a real workbook: a title, a subtitle, a blank line, then
        the header at row 4. Taking row 0 rejects a genuine table on the
        strength of its cover line."""
        p = tmp_path / "banner.csv"
        p.write_text(
            "Compensation review 2026,,\n50 grades surveyed,,\n,,\n"
            "grade,label,minimum\nG4,Associate,38000\n",
            encoding="utf-8",
        )
        sheet = tabular.sniff(p)[0]
        assert [c["name"] for c in sheet.columns] == ["grade", "label", "minimum"]

    def test_the_row_reader_finds_the_same_header_the_sniff_did(self, tmp_path):
        """Two notions of "where the table starts" would mean the catalogue
        describes columns the reader never returns."""
        p = tmp_path / "banner.csv"
        p.write_text(
            "Compensation review 2026,,\n,,\ngrade,label,minimum\nG4,Associate,38000\n",
            encoding="utf-8",
        )
        assert tabular.rows(p) == [
            {"grade": "G4", "label": "Associate", "minimum": "38000"}
        ]


# --------------------------------------------------------------------------- #
#  2 · It answers the question it exists to answer
# --------------------------------------------------------------------------- #
class TestTheSheetIsQueryable:
    def test_a_filter_returns_the_right_rows(self, connector, folder):
        out = connector.fetch_rows(
            _cfg(folder),
            'SELECT "g"."grade", "g"."min_annual_gbp" FROM "job_grade_matrix_2026" AS "g" '
            'WHERE "g"."min_annual_gbp" > :rf_0 LIMIT 200',
            params={"rf_0": 50000},
        )
        assert [r["grade"] for r in out] == ["G5", "G6"]

    def test_an_aggregate_runs(self, connector, folder):
        out = connector.fetch_rows(
            _cfg(folder),
            'SELECT MIN("g"."min_annual_gbp") AS "floor" FROM "job_grade_matrix_2026" AS "g"',
        )
        assert out == [{"floor": 38000}]

    def test_an_empty_cell_is_absent_rather_than_an_empty_string(self, tmp_path, connector):
        """`WHERE tier IS NULL` and `WHERE tier = ''` are different questions,
        and a reader that conflates them answers the wrong one."""
        (tmp_path / "gaps.csv").write_text(
            "grade,tier\nG4,Pro\nG5,\n", encoding="utf-8")
        out = connector.fetch_rows(
            _cfg(tmp_path),
            'SELECT "g"."grade" FROM "gaps" AS "g" WHERE "g"."tier" IS NULL',
        )
        assert [r["grade"] for r in out] == ["G5"]

    def test_a_table_that_no_longer_exists_says_so(self, connector, folder):
        with pytest.raises(SilentFailure, match="no longer a readable table"):
            connector.fetch_rows(_cfg(folder), 'SELECT * FROM "vanished"')

    def test_reading_a_table_object_by_identifier_yields_rows(self, connector, folder):
        """`read()` matches on `path.name`, and a table is named by its
        identifier — without a branch for it the caller gets a silent empty,
        which is indistinguishable from an empty table."""
        rows = list(connector.read(
            _cfg(folder), {"object_name": "job_grade_matrix_2026"}))
        assert len(rows) == 3
        assert rows[0]["grade"] == "G4"


# --------------------------------------------------------------------------- #
#  3 · The engine is not a way to write
# --------------------------------------------------------------------------- #
class TestItStaysReadOnly:
    @pytest.mark.parametrize("sql", [
        'DELETE FROM "job_grade_matrix_2026"',
        'UPDATE "job_grade_matrix_2026" SET "grade" = 1',
        'INSERT INTO "job_grade_matrix_2026" VALUES (1,1,1,1,1)',
        'CREATE TABLE "x" ("a" TEXT)',
        'DROP TABLE "job_grade_matrix_2026"',
    ])
    def test_every_write_verb_is_refused(self, connector, folder, sql):
        with pytest.raises(Exception):
            connector.fetch_rows(_cfg(folder), sql)

    def test_the_customers_file_is_not_modified(self, connector, folder):
        source = folder / "job_grade_matrix_2026.csv"
        before = hashlib.md5(source.read_bytes()).hexdigest()
        for sql in ('SELECT * FROM "job_grade_matrix_2026"',
                    'DELETE FROM "job_grade_matrix_2026"'):
            try:
                connector.fetch_rows(_cfg(folder), sql)
            except Exception:  # noqa: BLE001, S110
                pass
        assert hashlib.md5(source.read_bytes()).hexdigest() == before


# --------------------------------------------------------------------------- #
#  4 · The planner is given values, not only columns
# --------------------------------------------------------------------------- #
class TestProfilingReachesThePlanner:
    def test_each_column_profiles_with_its_real_values(self, connector, folder):
        """RECONCILE turns these into `frontmatter.column_values`, which is the
        line on the catalogue card that stops the planner inventing a filter. A
        queryable table with no profiled values is one every question misses by
        one string."""
        results = connector.profile(_cfg(folder), objects=["job_grade_matrix_2026"])
        by_column = {r.column_name: r for r in results}
        assert set(by_column) >= {"grade", "min_annual_gbp"}
        assert by_column["grade"].sample_values == ["G4", "G5", "G6"]
        assert by_column["grade"].row_count == 3
        assert by_column["grade"].null_fraction == 0.0

    def test_a_document_still_profiles_as_text(self, tmp_path, connector):
        """The prose path is not disturbed by the table path existing."""
        (tmp_path / "policy.md").write_text("# Leave\nTwenty days.\n", encoding="utf-8")
        results = connector.profile(_cfg(tmp_path), objects=["policy.md"])
        assert [r.column_name for r in results] == ["text"]


# --------------------------------------------------------------------------- #
#  5 · The plan routes it, and says which way
# --------------------------------------------------------------------------- #
class TestThePlanShowsTheDecision:
    def test_a_tabular_sheet_is_planned_as_an_entity_AND_as_a_document(self, connector, folder):
        """Both paths, deliberately — this assertion was inverted, on purpose.

        It used to end `assert _document_items(objects) == []`, with the reason
        "one file modelled twice is two answers to what it is". That worry is
        real but it is answered by naming the pair rather than by dropping one
        of them: discovery now writes `_also_tables` on the document and
        `_source_file` on each table, so a steward meeting both in the
        catalogue can see they are one file read two ways.

        What the exclusive version cost was larger than the ambiguity it
        avoided. A Source Table concept's body is a column list and it owns no
        passages, so a workbook that took the table path held nothing quotable
        and left retrieval entirely. `Job_Grade_Matrix_2026.xlsx` could be
        joined and could not be cited — and "what does a G6 get" is as ordinary
        a question of that file as "who is paid below their grade minimum".
        """
        from app.autopilot.compose import _document_items, _entity_items

        objects = _as_plan_objects(connector.discover(_cfg(folder)))
        items = _entity_items(objects)
        # `table_mapping` is the one that matters: `compile_stages._planned_objects`
        # reads exactly that kind, and a sheet absent from it is a sheet the
        # compile will not model however good its rationale reads.
        assert "table_mapping" in {i["kind"] for i in items}, (
            "a measured table must reach the Source Table path, where it is "
            "queryable and joinable"
        )
        assert _document_items(objects), (
            "and it must ALSO take the prose path, or the sheet is queryable "
            "but nothing in it can be quoted"
        )

    def test_a_non_tabular_sheet_is_planned_as_a_document_and_says_why(
        self, tmp_path, connector
    ):
        from app.autopilot.compose import _document_items

        (tmp_path / "notes.csv").write_text(
            "Meeting notes\n\nWe agreed to revisit.\n", encoding="utf-8")
        objects = _as_plan_objects(connector.discover(_cfg(tmp_path)))
        items = _document_items(objects)
        assert len(items) == 1
        rationale = items[0]["rationale"]
        assert "header" in rationale and "cannot be joined" in rationale, (
            "a person approving a spreadsheet as prose is entitled to know, "
            "before the compile, that it will not be queryable"
        )

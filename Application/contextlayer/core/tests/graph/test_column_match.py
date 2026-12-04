"""The guards that stop a value overlap being confident nonsense.

Every one of these exists because the naive version of this measurement is
wrong in a way that produces a NUMBER rather than an error -- and a number gets
believed. They are unit tests on the helpers, because the helpers are where the
judgement lives; the SQL around them is plumbing.
"""

from __future__ import annotations

from app.graph import column_match as cm


class TestJunkIsNotIdentity:
    """Two systems' empty columns overlap perfectly and mean nothing."""

    def test_blanks_and_placeholders_are_removed(self) -> None:
        cleaned = cm._clean(
            ["E-1001", "", "  ", None, "N/A", "unknown", "NULL", "-", "0", "E-1002"]
        )
        assert cleaned == {"e-1001", "e-1002"}

    def test_two_junk_only_columns_share_nothing(self) -> None:
        left = cm._clean(["N/A", "", None, "unknown"])
        right = cm._clean(["n/a", "-", "NULL"])
        assert not (left & right), (
            "junk-only columns overlap, so the emptiest pair in an estate "
            "would rank as its strongest match"
        )


class TestShapeSeparatesCodesFromEnums:
    """`MIN_DISTINCT` as a flat count threw away a real key on a small table."""

    def test_codes_are_identifierish(self) -> None:
        assert cm._looks_identifierish({"e-1007", "e-1013", "e-1015"})

    def test_words_are_not(self) -> None:
        assert not cm._looks_identifierish({"active", "inactive", "pending"}), (
            "a short list of English words must NOT earn the small-table "
            "exemption -- that exemption exists for codes"
        )

    def test_bare_years_are_not(self) -> None:
        assert not cm._looks_identifierish({"2024", "2025", "2026"}), (
            "a bare year matching a bare year is the coincidence this is "
            "meant to avoid, not a join key"
        )


class TestSequencesAreSuspicious:
    """Two unrelated tables both counting from 1 overlap almost entirely."""

    def test_a_dense_run_is_flagged(self) -> None:
        assert cm._looks_sequential({str(n) for n in range(1, 40)})

    def test_scattered_codes_are_not(self) -> None:
        assert not cm._looks_sequential(
            {"90210", "10001", "60601", "94105", "33139", "80202", "20500", "2115"}
        )


class TestIdentifiersAreValidatedNotInterpolated:
    """Table and column names cannot be bound as parameters, so they are checked."""

    def test_a_normal_column_builds(self) -> None:
        sql = cm._distinct_sql("public", "employees", "employee_no")
        assert 'FROM "public"."employees"' in sql
        assert f"LIMIT {cm.SAMPLE_CAP}" in sql

    def test_an_injected_identifier_is_refused(self) -> None:
        for evil in ('emp"; DROP TABLE x; --', "a b", "x')--", ""):
            try:
                cm._distinct_sql("public", "employees", evil)
            except ValueError:
                continue
            raise AssertionError(
                f"{evil!r} was interpolated into SQL instead of being refused"
            )


class TestNameAffinityOnlyRanks:
    """It chooses what to measure. It never decides the outcome."""

    def test_identical_names_rank_highest(self) -> None:
        assert cm._name_affinity("employee_no", "employee_no") == 1.0

    def test_two_key_shaped_names_are_worth_measuring(self) -> None:
        assert cm._name_affinity("staff_ref", "employee_no") >= 0.60, (
            "`staff_ref` and `employee_no` are the case this whole module "
            "exists for -- different names, same identifier"
        )

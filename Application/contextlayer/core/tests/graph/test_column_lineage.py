"""Column-lineage parsing, held against the REAL medassist sweep SQL.

The parser's job is the DataHub recipe: SQL → base columns, projections and
join equalities, qualified enough that a derived projection (LEAST of two
columns) still resolves to its base columns. These tests use the exact SQL the
seeded rules run, so a parser regression fails here before it mis-draws the
canvas.
"""

from __future__ import annotations

import pytest

from app.graph.column_lineage import _formula_columns, _parse_source, available

# These six exercise the parser DIRECTLY, so they need the parser. Without the
# guard they did not skip — they raised ModuleNotFoundError and failed the
# build on a checkout that had simply not installed an extra the project
# documents as optional. A suite cannot demand a dependency the package says
# you may leave out.
#
# `available()` rather than importlib, so the test and the runtime agree on
# what "installed" means by construction.
_ok, _why = available()
pytestmark = pytest.mark.skipif(not _ok, reason=_why or "sqlglot unavailable")

R1_RX_SQL = (
    "SELECT p.rx_id, p.encounter_id, p.drug_code, e.patient_id, a.substance, "
    "       a.severity AS allergy_severity "
    "  FROM prescriptions p "
    "  JOIN encounters e ON e.encounter_id = p.encounter_id "
    "  JOIN allergies a ON a.patient_id = e.patient_id"
)

R4_PAIR_SQL = (
    "SELECT a.rx_id AS rx_id_a, b.rx_id AS rx_id_b, a.encounter_id, "
    "       e.patient_id, "
    "       LEAST(a.drug_code, b.drug_code) AS pair_a, "
    "       GREATEST(a.drug_code, b.drug_code) AS pair_b "
    "  FROM prescriptions a "
    "  JOIN prescriptions b ON b.encounter_id = a.encounter_id AND a.rx_id < b.rx_id "
    "  JOIN encounters e ON e.encounter_id = a.encounter_id"
)


def test_plain_projections_resolve_to_their_tables():
    parsed = _parse_source(R1_RX_SQL)
    assert parsed["projections"]["drug_code"] == [("prescriptions", "drug_code")]
    assert parsed["projections"]["substance"] == [("allergies", "substance")]
    # An aliased projection keeps the OUTPUT name as the key — that is the name
    # a sweep-level join or input mapping will reference.
    assert parsed["projections"]["allergy_severity"] == [("allergies", "severity")]


def test_join_equalities_are_extracted_with_base_columns():
    parsed = _parse_source(R1_RX_SQL)
    assert (("encounters", "encounter_id"), ("prescriptions", "encounter_id")) in parsed["joins"]
    assert (("allergies", "patient_id"), ("encounters", "patient_id")) in parsed["joins"]


def test_derived_projection_resolves_to_all_base_columns():
    """LEAST(a.drug_code, b.drug_code) reads drug_code from both aliases of the
    same table — the derived output must resolve to the base column, not
    vanish. This is what lets the cross-source join through pair_a land on
    prescriptions.drug_code."""
    parsed = _parse_source(R4_PAIR_SQL)
    assert ("prescriptions", "drug_code") in parsed["projections"]["pair_a"]
    assert ("prescriptions", "drug_code") in parsed["projections"]["pair_b"]


def test_self_join_aliases_map_to_one_table():
    parsed = _parse_source(R4_PAIR_SQL)
    assert parsed["tables"]["a"] == "prescriptions"
    assert parsed["tables"]["b"] == "prescriptions"


def test_unqualified_column_in_single_table_query_is_unambiguous():
    parsed = _parse_source("SELECT vital_id, lactate_mmol FROM vitals")
    assert parsed["projections"]["lactate_mmol"] == [("vitals", "lactate_mmol")]


def test_formula_columns_parse_expressions_not_prose():
    assert _formula_columns("AVG(lactate_mmol)") == ["lactate_mmol"]
    assert _formula_columns("COUNT(is_restricted) / COUNT(*)") == ["is_restricted"]
    # A prose recipe is a definition, not SQL. It must yield nothing rather
    # than a hallucinated column called 'of'.
    assert _formula_columns("COUNT(open allergy_conflict violations)") == []

"""Lineage and the ER view.

The thing worth testing here is not that a graph comes back — it is that the
two views answer *different* questions and never quietly merge, and that an
arrow's provenance survives to the screen. A lineage diagram that presents a
model's guess as a foreign key is worse than no diagram, because people plan
migrations from it.
"""

from __future__ import annotations

import pytest

from app.graph import lineage

pytestmark = pytest.mark.graph


# --------------------------------------------------------------------------
#  Foreign keys — two shapes, one meaning
# --------------------------------------------------------------------------
def test_the_hand_written_connector_shape_is_understood():
    fk = lineage._normalise_fk(
        {"column": "patient_id", "references_table": "patients",
         "references_column": "patient_id"}
    )
    assert fk == {
        "table": "patients",
        "columns": [{"from": "patient_id", "to": "patient_id"}],
        "name": None,
    }


def test_the_sqlalchemy_reflection_shape_is_understood():
    """Both forms are in the catalogue today and both are legitimate, so the
    READER normalises rather than the writers being made to agree in hindsight."""
    fk = lineage._normalise_fk(
        {"referred_table": "hospitals", "constrained_columns": ["hospital_id"],
         "referred_columns": ["hospital_id"],
         "constraint_name": "departments_hospital_id_fkey"}
    )
    assert fk["table"] == "hospitals"
    assert fk["columns"] == [{"from": "hospital_id", "to": "hospital_id"}]
    assert fk["name"] == "departments_hospital_id_fkey"


def test_a_composite_key_keeps_every_column_pair():
    """The reflection form can express a composite key and the hand-written one
    cannot, which is why neither is simply better than the other."""
    fk = lineage._normalise_fk(
        {"referred_table": "shifts",
         "constrained_columns": ["store_id", "shift_date"],
         "referred_columns": ["store_id", "shift_date"]}
    )
    assert len(fk["columns"]) == 2
    assert fk["columns"][1] == {"from": "shift_date", "to": "shift_date"}


def test_a_key_naming_no_table_is_dropped_rather_than_guessed():
    assert lineage._normalise_fk({"constrained_columns": ["x"]}) is None


def test_a_key_naming_no_column_is_dropped():
    assert lineage._normalise_fk({"referred_table": "patients"}) is None


def test_a_referred_column_list_may_be_shorter_and_falls_back_to_the_source():
    """Some drivers omit the referred columns when they match. Zipping against
    an empty list would silently produce NO column pairs, which renders as two
    tables that relate for no stated reason."""
    fk = lineage._normalise_fk(
        {"referred_table": "drugs", "constrained_columns": ["agent_code"]}
    )
    assert fk["columns"] == [{"from": "agent_code", "to": "agent_code"}]


# --------------------------------------------------------------------------
#  Provenance — an arrow must say where it came from
# --------------------------------------------------------------------------
def test_a_proposed_edge_is_inferred_however_it_was_typed():
    assert lineage._provenance_of("proposed", "joins_via", False) == "inferred"


def test_a_rule_inferred_edge_is_inferred_even_once_accepted():
    """Acceptance by a rule is not acceptance by a person. The dashed line
    stays until somebody looks."""
    assert lineage._provenance_of("accepted", "grounded_in", True) == "inferred"


def test_a_join_settled_at_mediation_outranks_the_ddl():
    """A human weighed this. That is a stronger claim than the source's own
    schema, and flattening both to `declared` throws the distinction away."""
    assert lineage._provenance_of("accepted", "joins_via", False) == "settled"
    assert lineage._provenance_of("accepted", "same_as", False) == "settled"


def test_an_ordinary_structural_edge_is_declared():
    assert lineage._provenance_of("accepted", "part_of", False) == "declared"
    assert lineage._provenance_of(None, "grounded_in", False) == "declared"


# --------------------------------------------------------------------------
#  The two views are different questions
# --------------------------------------------------------------------------
def test_flow_and_relation_families_are_disjoint_where_it_matters():
    """`governs` is a real and important edge, and nothing FLOWS along it. On a
    lineage diagram it would put a policy in the path of the data."""
    assert "governs" not in lineage.FLOW_EDGES
    assert "measures" not in lineage.FLOW_EDGES
    assert "joins_via" not in lineage.FLOW_EDGES
    assert "joins_via" in lineage.RELATION_EDGES


def test_grounding_is_a_flow_edge_and_the_er_view_ignores_it():
    assert "grounded_in" in lineage.FLOW_EDGES
    assert "grounded_in" not in lineage.RELATION_EDGES


def test_the_node_cap_is_low_enough_to_draw():
    """A canvas is not a query result. Two hundred cards is already more than
    anybody reads; the cap exists so the answer stays a diagram."""
    assert lineage.MAX_NODES <= 250

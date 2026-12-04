"""A measured value overlap is not automatically a claim that two things are one.

`column_match` measures containment in both directions and its own comment says
what the answer means:

    "Near-total one way and clearly less the other IS A FOREIGN KEY; near-total
     both ways is two copies of one list, which is a different question with a
     different answer."

The runner then filed every hit as `conflict_type = "identity"` regardless, so
the different question got the same answer. Approving one wrote a canonical
entity and `same_as` bridges, and the bundle asserted — in a reader's words —
that *"payslip is same as departments, employees, job assignments"*.

The numbers in these tests are the real ones measured on an HR estate.
"""
from __future__ import annotations

import pytest

from app.graph.reconcile import CONTAINED, _default_action, classify_overlap, overlap_hypothesis


class Ref:
    """Just enough of a concept for the hypothesis text."""

    def __init__(self, title: str) -> None:
        self.title = title


# (left_in_right, right_in_left, expected) — measured on real sources.
CASES = [
    # Every payslip's staff_ref is an employee; only 89% of employees have a
    # payslip. payslips REFERENCES employees.
    (0.8889, 1.0, "reference"),
    # Every absence record's staff_ref is an employee; 39% the other way.
    (0.3889, 1.0, "reference"),
    # The mirror: a department's head_employee_no is always a staff_ref.
    (1.0, 0.375, "reference"),
    # Neither contains the other — a shared key both sides reference.
    (0.8889, 0.5, "reference"),
    # Two representations of one list. The only case that is a merge.
    (1.0, 1.0, "identity"),
    (0.97, 0.99, "identity"),
]


@pytest.mark.parametrize("lir,ril,expected", CASES)
def test_the_direction_decides_what_it_is(lir: float, ril: float, expected: str):
    assert classify_overlap({"left_in_right": lir, "right_in_left": ril}) == expected


def test_a_foreign_key_is_never_called_identity():
    """The specific shape that produced the reported defect."""
    assert classify_overlap({"left_in_right": 0.8889, "right_in_left": 1.0}) != "identity"


def test_mutual_containment_just_under_the_floor_is_still_a_reference():
    """The boundary is a real decision, not an accident.

    One side at 94% is not "the same list" — something is in one and not the
    other, and collapsing them would lose it.
    """
    assert classify_overlap(
        {"left_in_right": CONTAINED - 0.01, "right_in_left": 1.0}
    ) == "reference"


def test_a_reference_recommends_drawing_the_link_not_electing_a_winner():
    """`set_system_of_record` asks which source WINS. Nothing wins a foreign key."""
    assert _default_action("reference") == "map"
    assert _default_action("identity") == "map"
    # Unchanged, and deliberately different: `overlap` really is the
    # "two systems hold the same fact" question.
    assert _default_action("overlap") == "set_system_of_record"


def test_the_sentence_a_reviewer_reads_states_which_claim_is_being_made():
    """A reviewer approving eight of these must be able to tell them apart.

    "may be the same real-world thing" and "looks like it REFERENCES" lead to
    different decisions, and the old text said neither — it recited percentages
    and left the reader to infer the claim.
    """
    fk = overlap_hypothesis(
        "reference", Ref("employees"), Ref("payslips"),
        {"left_column": "employee_no", "right_column": "staff_ref",
         "shared_distinct": 16, "left_in_right": 0.8889, "right_in_left": 1.0},
    )
    assert "REFERENCES" in fk
    assert "payslips" in fk and "employees" in fk
    assert "staff_ref" in fk and "employee_no" in fk

    merge = overlap_hypothesis(
        "identity", Ref("employees"), Ref("staff"),
        {"left_column": "employee_no", "right_column": "employee_no",
         "shared_distinct": 18, "left_in_right": 1.0, "right_in_left": 1.0},
    )
    assert "REFERENCES" not in merge
    assert "one list" in merge


def test_a_partial_overlap_names_the_shared_key_rather_than_a_direction():
    """Neither side contains the other, so neither points at the other — they
    both point at a third thing. Saying "A references B" there would be wrong."""
    text = overlap_hypothesis(
        "reference", Ref("performance_reviews"), Ref("payslips"),
        {"left_column": "employee_no", "right_column": "staff_ref",
         "shared_distinct": 8, "left_in_right": 0.8889, "right_in_left": 0.5},
    )
    assert "REFERENCES" not in text
    assert "join" in text.lower()

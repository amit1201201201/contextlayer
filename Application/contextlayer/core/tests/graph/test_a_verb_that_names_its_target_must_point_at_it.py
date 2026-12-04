"""`belongs_to_department` was written from Absence Record to Employee.

Its own description reads "the plain business meaning of the department code on
employee records" -- an Employee->Department verb. The model reached for it as a
generic "belongs to", and used it four times: Absence Record -> Employee,
Payslip -> Employee, Job Assignment -> Employee, Payslip Line -> Payslip. Not
one of those targets is a Department.

Nothing caught it. The registry declares the verb ["Entity"] -> ["Entity"],
which every one of those pairs satisfies, so the type system was content. What
was wrong was the MEANING, and the meaning is written in the verb's own last
word.

The check only fires when that last word names an entity that actually exists in
the model. `has_manager` ends in a noun too, and `Employee has_manager Employee`
is correct -- there is no Manager entity, so the verb is not claiming one.
"""
from __future__ import annotations

import pytest

from app.graph.ontology_engine.verify import _PREPOSITIONS, _names_the_same

pytestmark = pytest.mark.graph


def _would_reject(verb: str, to: str, known: set[str]) -> bool:
    """The rule as `verify` applies it, exercised directly."""
    tail = verb.rsplit("_", 1)[-1] if "_" in verb else ""
    if not tail or tail in _PREPOSITIONS:
        return False
    named = next((e for e in known if _names_the_same(e, tail)), None)
    return named is not None and not _names_the_same(to, tail)


KNOWN = {"employee", "department", "absence record", "payslip", "pay grade"}


def test_the_regression_absence_record_does_not_belong_to_department_an_employee():
    assert _would_reject("belongs_to_department", "employee", KNOWN)
    assert _would_reject("belongs_to_department", "payslip", KNOWN)


def test_the_same_verb_pointed_at_a_department_is_fine():
    assert not _would_reject("belongs_to_department", "department", KNOWN)


def test_a_verb_naming_a_noun_that_is_not_an_entity_is_not_constrained():
    """`Employee has_manager Employee` is correct and must survive.

    There is no Manager entity, so the verb claims nothing about one. Rejecting
    here would trade one wrong edge for a class of right ones.
    """
    assert not _would_reject("has_manager", "employee", KNOWN)


def test_a_verb_ending_in_a_preposition_is_not_constrained():
    for verb in ("held_by", "works_under", "rated_for", "paid_to", "graded_as"):
        assert not _would_reject(verb, "employee", KNOWN), verb


def test_plurals_match_their_singular_entity():
    assert not _would_reject("has_payslips", "payslip", KNOWN)


def test_a_single_word_verb_is_never_constrained():
    for verb in ("determines", "supersedes", "governs"):
        assert not _would_reject(verb, "employee", KNOWN), verb


def test_a_qualified_name_is_still_the_same_noun():
    """`Payslip has_grade Pay Grade` is RIGHT, and the first draft refused it.

    An equality test made "pay_grade" != "grade" and threw away a correct edge
    -- trading the wrong edges this rule exists to stop for right ones it had
    no business touching.
    """
    assert not _would_reject("has_grade", "Pay Grade", KNOWN)
    assert not _would_reject("belongs_to_department", "Finance Department", KNOWN)


def test_singularisation_survives_the_plural_of_a_double_e_word():
    """`_singular` stripped "es" blindly, so "employees" became "employe"
    while "employee" stayed itself -- the plural and singular of one word
    stopped matching, silently disabling every rule built on this comparison.

    English drops "es" only after a sibilant."""
    from app.graph.ontology_engine.verify import _singular
    assert _singular("employees") == _singular("employee") == "employee"
    assert _singular("boxes") == "box"
    assert _singular("companies") == "company"
    assert _singular("address") == "address"       # not "addres"
    assert _singular("grades") == _singular("grade") == "grade"

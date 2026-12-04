"""The critic loop, and the two ways a critic loop goes wrong.

It hangs, or it lies. `max_rounds` covers the first; the `deterministic_only`
flag and the model-free default cover the second — a report a steward reads as
model-reviewed when no model was bound is worse than no report at all.
"""

from __future__ import annotations

import pytest

from app.graph import critic
from app.graph.critic import Critique, Fix


def _c(path: str, title: str = "", description: str = "") -> dict:
    return {"path": path, "title": title or path.split("/")[-1].replace("_", " ").title(),
            "description": description or f"A well-formed definition of {path}, long enough "
                                          f"to distinguish it from its neighbours.",
            "node_type": "Entity"}


def _e(a: str, b: str, t: str = "part_of") -> dict:
    return {"edge_type": t, "from_path": a, "to_path": b}


def _clean() -> tuple[list[dict], list[dict]]:
    cs = [_c("a/patient"), _c("a/encounter")]
    return cs, [_e("a/encounter", "a/patient")]


# --------------------------------------------------------------------------
#  Deterministic checks
# --------------------------------------------------------------------------
def test_a_clean_draft_produces_no_fixes():
    """The negative control. Every assertion below is meaningless if the
    deterministic pass fires on well-formed input."""
    concepts, edges = _clean()
    assert critic.deterministic_pass(concepts, edges) == []


def test_a_description_that_restates_the_title_is_caught():
    """"Patient — A patient." is fluent, locally plausible, and empty. It is the
    most common machine-extraction failure and the one a model is least likely
    to flag."""
    fixes = critic.deterministic_pass(
        [_c("a/patient", "Patient", "A patient."), _c("a/x")],
        [_e("a/patient", "a/x")])

    assert any("restates the title" in f.problem for f in fixes)


def test_a_concept_named_for_an_instance_is_critical():
    """An ontology models kinds. A concept called "Patient 4471" means the
    extractor confused data for meaning."""
    fixes = critic.deterministic_pass([_c("a/p", "Patient 4471"), _c("a/x")],
                                      [_e("a/p", "a/x")])

    instance = [f for f in fixes if "instance" in f.problem]
    assert instance and instance[0].severity == "critical"


@pytest.mark.parametrize("title", ["Q3 Revenue #12", "INV-2025", "Order 998877"])
def test_instance_naming_patterns(title):
    fixes = critic.deterministic_pass([_c("a/p", title), _c("a/x")], [_e("a/p", "a/x")])
    assert any(f.severity == "critical" and "instance" in f.problem for f in fixes)


def test_a_kind_with_a_number_in_its_name_is_not_flagged():
    """`Tier 1 Capital` and `ISO 9001 Certification` are kinds. Flagging every
    digit would make the check useless in finance and compliance, which are
    exactly the domains it has to work in."""
    fixes = critic.deterministic_pass(
        [_c("a/t", "Tier 1 Capital"), _c("a/i", "ISO 9001 Certification")],
        [_e("a/t", "a/i")])

    assert not [f for f in fixes if "instance" in f.problem]


def test_a_dangling_edge_endpoint_is_critical():
    fixes = critic.deterministic_pass([_c("a/x"), _c("a/y")],
                                      [_e("a/x", "a/missing")])
    assert any(f.severity == "critical" and "does not exist" in f.problem for f in fixes)


def test_a_self_loop_is_critical():
    fixes = critic.deterministic_pass([_c("a/x"), _c("a/y")],
                                      [_e("a/x", "a/x"), _e("a/x", "a/y")])
    assert any(f.severity == "critical" and "itself" in f.problem for f in fixes)


def test_two_concepts_with_one_title_are_flagged():
    fixes = critic.deterministic_pass(
        [_c("a/one", "Customer"), _c("a/two", "customer")], [_e("a/one", "a/two")])
    assert any("Shares a title" in f.problem for f in fixes)


def test_a_lone_concept_is_not_reported_as_unconnected():
    """A single-concept draft has nothing to connect to, and saying so is noise."""
    fixes = critic.deterministic_pass([_c("a/only")], [])
    assert not [f for f in fixes if "Nothing connects" in f.problem]


# --------------------------------------------------------------------------
#  Scoring
# --------------------------------------------------------------------------
def test_any_critical_fault_holds_the_score_below_the_bar():
    """A draft with one critical fault is not 99% correct, however large it is."""
    concepts = [_c(f"a/c{i}") for i in range(200)]
    edges = [_e(f"a/c{i}", f"a/c{i + 1}") for i in range(199)]
    concepts.append({"path": "a/bad", "title": "", "description": "", "node_type": "Entity"})

    _, _, report = critic.criticise(concepts, edges)

    assert report.blocking
    assert report.score < critic.PASS_SCORE
    assert not report.passed


def test_a_clean_draft_passes():
    concepts, edges = _clean()
    _, _, report = critic.criticise(concepts, edges)

    assert report.success and report.passed
    assert report.score == 100


# --------------------------------------------------------------------------
#  The loop
# --------------------------------------------------------------------------
def test_the_loop_is_bounded_when_revision_never_helps():
    """A critic that keeps finding the same fault and a reviser that keeps not
    fixing it must stop, or the failure is reported as a timeout somewhere else
    rather than as a disagreement between two components."""
    calls = {"n": 0}

    def never_fixes(concepts, edges, fixes):
        calls["n"] += 1
        return concepts, edges

    broken = [{"path": "a/x", "title": "", "description": "", "node_type": "Entity"}]
    _, _, report = critic.criticise(broken, [], revise=never_fixes, max_rounds=3)

    assert report.rounds == 3
    assert calls["n"] == 2, "revise runs between rounds, not after the last one"
    assert not report.passed


def test_the_loop_stops_as_soon_as_revision_succeeds():
    def fix_it(concepts, edges, fixes):
        return _clean()

    broken = [{"path": "a/x", "title": "", "description": "", "node_type": "Entity"}]
    _, _, report = critic.criticise(broken, [], revise=fix_it, max_rounds=5)

    assert report.rounds == 2
    assert report.passed


def test_zero_rounds_is_refused():
    with pytest.raises(ValueError, match="at least 1"):
        critic.criticise(*_clean(), max_rounds=0)


def test_revision_output_is_returned_not_discarded():
    """The caller needs the revised draft, not just the verdict on it."""
    def fix_it(concepts, edges, fixes):
        return _clean()

    broken = [{"path": "a/x", "title": "", "description": "", "node_type": "Entity"}]
    concepts, edges, _ = critic.criticise(broken, [], revise=fix_it, max_rounds=3)

    assert len(concepts) == 2 and len(edges) == 1


# --------------------------------------------------------------------------
#  Honesty about whether a model was involved
# --------------------------------------------------------------------------
def test_with_no_model_the_report_says_so():
    _, _, report = critic.criticise(*_clean())
    assert report.deterministic_only is True


def test_with_a_model_the_report_says_that_too():
    def model(concepts, edges, text, fixes):
        return Critique(score=95, success=False, summary="Reads well.",
                        fixes=[Fix("minor", "a/patient", "Could cite the source.",
                                   "Add a citation.", evidence="…as defined in §4.2")])

    _, _, report = critic.criticise(*_clean(), ask_model=model)

    assert report.deterministic_only is False
    assert any(f.evidence for f in report.fixes)


def test_the_model_is_not_consulted_while_critical_faults_remain():
    """Asking a model to review a draft with a dangling edge spends a call on
    something a regex already found."""
    called = {"n": 0}

    def model(concepts, edges, text, fixes):
        called["n"] += 1
        return Critique(score=100, success=True)

    critic.criticise([_c("a/x"), _c("a/y")], [_e("a/x", "a/missing")], ask_model=model)

    assert called["n"] == 0


def test_a_model_cannot_score_away_a_deterministic_fault():
    """A generous model must not overrule a rule. The score is the MINIMUM of
    what the model said and what the fixes support."""
    def generous(concepts, edges, text, fixes):
        return Critique(score=100, success=True, summary="Perfect.")

    _, _, report = critic.criticise(
        [_c("a/a", "Thing", "A thing."), _c("a/b")], [_e("a/a", "a/b")],
        ask_model=generous)

    assert report.score < 100
    assert any("restates the title" in f.problem for f in report.fixes)


def test_an_invalid_severity_is_refused_at_construction():
    with pytest.raises(ValueError, match="not a severity"):
        Fix("blocker", "a/x", "…", "…")


# --------------------------------------------------------------------------
#  The summary names a pattern
# --------------------------------------------------------------------------
def test_a_repeated_fault_is_summarised_as_one_pattern():
    """Twenty lines of "missing description" is a fact about the extractor, and
    saying it once is what tells somebody where to look."""
    concepts = [{"path": f"a/c{i}", "title": f"C{i}", "description": "",
                 "node_type": "Entity"} for i in range(6)]
    edges = [_e(f"a/c{i}", f"a/c{i + 1}") for i in range(5)]

    _, _, report = critic.criticise(concepts, edges)

    assert "extraction step" in report.summary
    assert "6 concepts share one fault" in report.summary

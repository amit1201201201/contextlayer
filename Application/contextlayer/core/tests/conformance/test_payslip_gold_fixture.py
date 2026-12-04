"""The gold fixture is an oracle, so the oracle itself has to be checked.

Every later phase asserts against `payslip_gold`: the build must produce
EXPECTED, must refuse MUST_REJECT, and must derive SOURCE_CHANGES to the stated
risk class and blast radius. A fixture with a typo in it therefore does not
fail loudly — it silently redefines what "correct" means, and every downstream
test agrees with the mistake.

So this file checks the things nobody would otherwise check:

* the payslip's own arithmetic, because a fixture whose numbers do not
  reconcile makes a genuine arithmetic bug indistinguishable from a typo here;
* that every node type and edge verb exists in the REAL registry rather than in
  a plausible-sounding list, since a pack may not invent either;
* that every claimed grounding resolves to a passage that exists or a column
  that was actually discovered — the exact check the pipeline itself performs;
* that the rejection cases are genuinely ungrounded, so the negative suite is
  not accidentally asserting that the pipeline should refuse something true.

No database and no network.
"""
from __future__ import annotations

import re
import sys
from decimal import Decimal
from pathlib import Path

import pytest

CORE = Path(__file__).resolve().parents[2]
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from app.graph.registry_seed import (  # noqa: E402
    BUILTIN_EDGE_TYPES,
    BUILTIN_NODE_TYPES,
)
from tests.fixtures import hr_lake, payslip_gold as gold  # noqa: E402

pytestmark = pytest.mark.conformance

EDGE_KEYS = {e["key"] for e in BUILTIN_EDGE_TYPES}
NODE_KEYS = {n["key"] for n in BUILTIN_NODE_TYPES}


def _amounts(text: str) -> list[Decimal]:
    """Every rupee figure in a payslip line, in order."""
    return [Decimal(m.replace(",", "")) for m in re.findall(r"[\d,]+\.\d{2}", text)]


# --------------------------------------------------------------------------- #
#  The payslip has to add up
# --------------------------------------------------------------------------- #
def test_gross_is_the_sum_of_its_components():
    """Basic + HRA + Special Allowance = Gross Earnings.

    Checked rather than asserted in a comment, because P4 models gross-to-net
    as an Attested Computation whose whole purpose is that the number is
    verifiable. A fixture that does not reconcile cannot test that.
    """
    figures = _amounts(gold.PASSAGES_BY_ID["p_slip_earnings"].text)
    *components, gross = figures
    assert sum(components) == gross, (
        f"components {components} sum to {sum(components)}, stated gross {gross}"
    )
    assert gross == Decimal("106000.00")


def test_net_is_gross_less_total_deductions():
    gross = _amounts(gold.PASSAGES_BY_ID["p_slip_earnings"].text)[-1]
    ded = _amounts(gold.PASSAGES_BY_ID["p_slip_deductions"].text)
    *components, total, net = ded
    assert sum(components) == total, (
        f"deductions {components} sum to {sum(components)}, stated total {total}"
    )
    assert gross - total == net, f"{gross} - {total} != {net}"


def test_provident_fund_matches_the_policy_it_cites():
    """PF is 12% of BASIC — not of gross, which is the common error.

    This pair is the fixture's own consistency check on the rule that
    MUST_REJECT's professional-tax case is designed to contrast with: here the
    document and the number agree, so the pipeline must ACCEPT it.
    """
    basic = _amounts(gold.PASSAGES_BY_ID["p_slip_earnings"].text)[0]
    pf = _amounts(gold.PASSAGES_BY_ID["p_slip_deductions"].text)[0]
    assert pf == basic * Decimal("0.12")
    gross = _amounts(gold.PASSAGES_BY_ID["p_slip_earnings"].text)[-1]
    assert pf != gross * Decimal("0.12"), (
        "the figures must distinguish a Basic base from a Gross base, or the "
        "rule cannot be tested"
    )
    assert "12% of Basic" in gold.PASSAGES_BY_ID["p_pol_pf_base"].text


# --------------------------------------------------------------------------- #
#  The vocabulary must be the real one
# --------------------------------------------------------------------------- #
def test_expected_concepts_use_registered_node_types():
    for c in gold.EXPECTED_CONCEPTS:
        assert c.node_type in NODE_KEYS, (
            f"{c.path} declares node type {c.node_type!r}, which is not "
            f"registered. A pack may not invent one."
        )


def test_expected_edges_use_registered_verbs():
    for src, verb, tgt in gold.EXPECTED_EDGES:
        assert verb in EDGE_KEYS, (
            f"{src} -{verb}-> {tgt} uses an unregistered edge type. "
            f"Registering one is an approved act with an impact preview."
        )


def test_expected_edges_connect_known_concepts():
    known = gold.expected_paths() | {c.path for c in hr_lake.all_concepts()}
    for src, verb, tgt in gold.EXPECTED_EDGES:
        assert src in known, f"edge source {src!r} is not a concept in the fixture"
        assert tgt in known, f"edge target {tgt!r} is not a concept in the fixture"


def test_every_metric_measures_an_entity():
    """The registry makes this mandatory; the fixture must not violate it.

    `metric_measures_an_entity` is a min-1 outbound constraint on Metric. A
    gold fixture that cannot satisfy the registry's own shape rules would fail
    the P6 release gate for a reason that has nothing to do with the pipeline.
    """
    metrics = {c.path for c in gold.EXPECTED_CONCEPTS if c.node_type == "Metric"}
    measured = {src for src, verb, _ in gold.EXPECTED_EDGES if verb == "measures"}
    assert metrics <= measured, f"metrics with no measures edge: {metrics - measured}"


# --------------------------------------------------------------------------- #
#  Grounding must resolve to something that exists
# --------------------------------------------------------------------------- #
def _discovered_columns() -> set[str]:
    """Every `schema.table.column` the two fixture sources actually expose."""
    out: set[str] = set()
    for obj in (*gold.WORKDAY_OBJECTS, *gold.PAYROLL_OBJECTS):
        for col in obj["columns"]:
            out.add(f"{obj['schema_name']}.{obj['object_name']}.{col['name']}")
    return out


def test_every_grounding_resolves():
    """A passage id that exists, or a column that was discovered. Nothing else.

    This is the same check `verify.py` runs on a real candidate, applied to the
    fixture's own claims — so the oracle is held to the standard it enforces.
    """
    columns = _discovered_columns()
    for c in gold.EXPECTED_CONCEPTS:
        assert c.grounded_in, f"{c.path} claims no grounding at all"
        for anchor in c.grounded_in:
            ok = anchor in gold.PASSAGES_BY_ID or anchor in columns
            assert ok, (
                f"{c.path} is grounded in {anchor!r}, which is neither a "
                f"passage in this fixture nor a column in either source."
            )


def test_passage_ids_are_unique_and_anchored():
    seen: set[str] = set()
    for p in gold.PASSAGES:
        assert p.passage_id not in seen, f"duplicate passage id {p.passage_id}"
        seen.add(p.passage_id)
        assert p.page >= 1, "pages are 1-indexed as a reader counts them"
        assert p.section, f"{p.passage_id} has no section anchor"
        assert p.text.strip(), f"{p.passage_id} has no text to quote"


# --------------------------------------------------------------------------- #
#  The rejection cases must actually be ungrounded
# --------------------------------------------------------------------------- #
def test_rejected_candidates_are_genuinely_unsupported():
    """Guards against the fixture asserting that a TRUE claim must be refused.

    A negative suite that quietly contains a supportable candidate trains the
    pipeline to reject correct work, and the failure looks like over-caution
    rather than a broken fixture.
    """
    columns = _discovered_columns()
    for u in gold.MUST_REJECT:
        assert len(u.why_rejected) > 40, f"{u.candidate} has no real reason"
        # Any column named in the candidate must NOT exist.
        for token in re.findall(r"\b\w+\.\w+\.\w+\b|\b\w+_register\.\w+\b", u.candidate):
            tail = token.split(".")[-1]
            table = token.split(".")[-2]
            hits = {c for c in columns if c.endswith(f".{table}.{tail}")}
            assert not hits, (
                f"{u.candidate!r} is listed as unsupported but {token} "
                f"resolves to {hits}. The fixture would be teaching the "
                f"pipeline to reject a real column."
            )


def test_the_professional_tax_case_contradicts_its_own_source():
    """The strongest rejection case, so it is asserted rather than trusted."""
    ptax = gold.PASSAGES_BY_ID["p_pol_ptax"].text
    assert "not computed on salary as a percentage" in ptax
    bait = next(u for u in gold.MUST_REJECT if "Professional Tax" in u.candidate)
    assert "%" in bait.candidate, "the bait must state a percentage to contradict"


# --------------------------------------------------------------------------- #
#  Change fixtures must state a testable outcome
# --------------------------------------------------------------------------- #
VALID_RISKS = {gold.RISK_SAFE, gold.RISK_PROPOSAL, gold.RISK_REVIEW, gold.RISK_BLOCKED}


def test_every_change_declares_a_valid_risk_class():
    for ch in gold.SOURCE_CHANGES:
        assert ch.expected_risk in VALID_RISKS, (
            f"{ch.key} declares risk {ch.expected_risk!r}"
        )


def test_row_changes_flow_and_schema_changes_do_not():
    """The load-bearing rule, stated as an assertion.

    *Data flows; meaning waits for a human.* A row change that requires review
    would make a bulk load unusable; a schema change that flows is how a lake
    silently starts answering differently.
    """
    for ch in gold.SOURCE_CHANGES:
        if ch.kind == "row_change":
            assert ch.expected_risk == gold.RISK_SAFE, (
                f"{ch.key} is a row change and must flow"
            )
            assert ch.expected_blast_radius == [], (
                f"{ch.key} flows, so nothing is gated and the blast radius is empty"
            )
        else:
            assert ch.expected_risk != gold.RISK_SAFE, (
                f"{ch.key} changes meaning and must not flow silently"
            )
            assert ch.expected_blast_radius, (
                f"{ch.key} is gated but names no affected concept. "
                f'"3 concepts affected" is a notification; the list is a task.'
            )


def test_blast_radii_name_concepts_that_exist():
    known = gold.expected_paths() | {c.path for c in hr_lake.all_concepts()}
    for ch in gold.SOURCE_CHANGES:
        for path in ch.expected_blast_radius:
            assert path in known, (
                f"{ch.key} expects {path!r} to be affected, but no such "
                f"concept exists in the fixture."
            )


def test_competency_questions_reach_concepts_that_exist():
    known = gold.expected_paths() | {c.path for c in hr_lake.all_concepts()}
    for cq in gold.COMPETENCY_QUESTIONS:
        assert cq["question"].endswith("?"), f"{cq['id']} is not a question"
        for path in cq["must_reach"]:
            assert path in known, f"{cq['id']} must reach unknown concept {path!r}"
        if cite := cq.get("expected_citation"):
            assert cite in gold.PASSAGES_BY_ID, (
                f"{cq['id']} expects citation {cite!r}, which is not a passage"
            )


def test_the_gross_to_net_question_expects_the_fixtures_own_numbers():
    """Ties the competency question to the arithmetic above.

    If someone edits the payslip amounts, this fails rather than leaving a
    release test quietly asserting figures the fixture no longer contains.
    """
    cq = next(c for c in gold.COMPETENCY_QUESTIONS if c["id"] == "cq_gross_to_net")
    slip = (gold.PASSAGES_BY_ID["p_slip_earnings"].text
            + gold.PASSAGES_BY_ID["p_slip_deductions"].text)
    for figure in cq["expected_answer_contains"]:
        assert figure in slip, f"{figure!r} is expected in an answer but not on the payslip"

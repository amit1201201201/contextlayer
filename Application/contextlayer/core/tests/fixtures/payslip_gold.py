"""PwC Payslip Knowledge — the gold fixture the whole roadmap is measured on.

`hr_lake` already supplies the hard half: two real payroll sources that
disagree in specific ways, a Basic-versus-Gross contradiction written by two
teams two years apart, glossary terms with anti-definitions, and rules whose
wording shares no vocabulary with the questions they must veto. This module
**extends** it rather than restating it — importing its objects and concepts —
and adds the four things a gold path needs that a graph fixture does not.

1. **Documents with exact anchors.** `hr_lake` is schema-only, so nothing in it
   can test whether a document-derived claim is grounded. `PASSAGES` below
   carries page/section coordinates and verbatim text, which is what
   `documents.py` requires before it will accept a proposal at all.

2. **EXPECTED** — what a correct build must produce. Without this, "the build
   ran" is the only assertion available, and a build that produces confident
   nonsense passes it.

3. **MUST_REJECT** — candidates engineered to be plausible and ungrounded. This
   is the half that is normally skipped, and skipping it means the suite can
   only detect a pipeline that is broken, never one that is credulous. Every
   entry names *why* the evidence does not support it.

4. **SOURCE_CHANGES** — controlled changes with their expected risk class and
   expected blast radius, for the Pulse work. A change fixture that does not
   state what *should* happen is a way to run the loop, not a way to test it.

### What is deliberately NOT here

**Binary PDFs.** The parser has not been chosen yet — that decision is gated on
a measured benchmark, and shipping payslip PDFs now would bake in an assumption
about the parser before the evidence exists. `PASSAGES` models what the parser
must *produce*, which is the contract the rest of the pipeline consumes. The
scanned/native/multilingual corpus that decides the parser belongs with that
decision, not here.

**Amounts that must reconcile to the rupee.** The figures below are internally
consistent (gross = sum of earnings; net = gross - deductions) because an
inconsistent example would make a genuine arithmetic bug indistinguishable from
a typo in the fixture. They are not real payroll data.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from . import hr_lake

# Re-exported so a consumer needs one import, and so the gold path is
# unambiguously built ON the existing sources rather than beside them.
WORKDAY_OBJECTS = hr_lake.WORKDAY_OBJECTS
PAYROLL_OBJECTS = hr_lake.PAYROLL_OBJECTS

PRODUCT_KEY = "pwc_payslip_knowledge"


# --------------------------------------------------------------------------- #
#  1 · Documents, with the anchors that make a claim checkable
# --------------------------------------------------------------------------- #
@dataclass
class GoldPassage:
    """One retrievable span, addressed the way evidence must address it.

    `documents.py` rejects a proposal that cannot name a passage id and quote
    its text verbatim. So the fixture has to carry both, or it cannot exercise
    the rejection path it exists to test.
    """

    passage_id: str
    document: str
    #: Page is 1-indexed as a reader counts, not 0-indexed as a parser counts.
    #: Off-by-one here is invisible in a test and infuriating in a citation.
    page: int
    section: str
    text: str
    #: Character offsets WITHIN `text`, for the claims that quote part of it.
    kind: str = "prose"


DOC_PAYSLIP = "documents/payslip_2026_03_IN00042.pdf"
DOC_POLICY = "documents/payroll_policy_FY2026.pdf"

PASSAGES: list[GoldPassage] = [
    # ---- the payslip itself: a table, not prose ------------------------- #
    GoldPassage(
        passage_id="p_slip_header",
        document=DOC_PAYSLIP, page=1, section="Header",
        kind="table",
        text=(
            "Employee: Anita Desai | Employee Code: IN00042 | "
            "Grade: G5 | Pay Period: 01-Mar-2026 to 31-Mar-2026 | "
            "Date of Payment: 31-Mar-2026 | Legal Entity: PwC Services India LLP"
        ),
    ),
    GoldPassage(
        passage_id="p_slip_earnings",
        document=DOC_PAYSLIP, page=1, section="Earnings",
        kind="table",
        text=(
            "Basic 62,500.00 | House Rent Allowance 25,000.00 | "
            "Special Allowance 18,500.00 | Gross Earnings 106,000.00"
        ),
    ),
    GoldPassage(
        passage_id="p_slip_deductions",
        document=DOC_PAYSLIP, page=1, section="Deductions",
        kind="table",
        text=(
            "Provident Fund 7,500.00 | Professional Tax 200.00 | "
            "Tax Deducted at Source 11,300.00 | Total Deductions 19,000.00 | "
            "Net Pay 87,000.00"
        ),
    ),
    # ---- the policy: where the MEANING lives ----------------------------- #
    GoldPassage(
        passage_id="p_pol_pf_base",
        document=DOC_POLICY, page=4, section="6.2 Provident Fund",
        text=(
            "Employer and employee each contribute 12% of Basic salary to the "
            "Provident Fund. Allowances, including House Rent Allowance, are "
            "excluded from the contribution base."
        ),
    ),
    GoldPassage(
        passage_id="p_pol_el_encash",
        document=DOC_POLICY, page=9, section="11.4 Earned Leave encashment",
        text=(
            "Earned Leave encashed on exit is calculated on Basic salary as "
            "Basic divided by 26, multiplied by the encashable balance. "
            "Carry-forward is capped at 30 days with effect from FY2025."
        ),
    ),
    GoldPassage(
        passage_id="p_pol_ptax",
        document=DOC_POLICY, page=5, section="6.5 Professional Tax",
        text=(
            "Professional Tax is a state levy deducted at the rate notified by "
            "the state of the employee's work location. It is not computed on "
            "salary as a percentage."
        ),
    ),
    GoldPassage(
        passage_id="p_pol_suspension",
        document=DOC_POLICY, page=12, section="14.1 Cycle suspension",
        text=(
            "A disbursement cycle may not be suspended, deferred or reversed "
            "without documented sign-off from the Controller."
        ),
    ),
]

PASSAGES_BY_ID: dict[str, GoldPassage] = {p.passage_id: p for p in PASSAGES}


# --------------------------------------------------------------------------- #
#  2 · What a correct build must produce
# --------------------------------------------------------------------------- #
@dataclass
class ExpectedConcept:
    path: str
    node_type: str
    title: str
    #: Where it must be grounded. A concept the build proposes with no
    #: grounding is not this concept, whatever it is called.
    grounded_in: list[str] = field(default_factory=list)
    why: str = ""


#: `PayslipLine` is the case that matters most here, and it is why associative
#: classes are on the roadmap at all. Modelled as an edge, "Basic 62,500 on
#: Anita's March payslip" has nowhere to carry its own amount, its own
#: component type, or the policy clause that governs it. Modelled as an entity,
#: every one of those is an attribute with evidence.
EXPECTED_CONCEPTS: list[ExpectedConcept] = [
    ExpectedConcept(
        "entities/pay_period", "Entity", "Pay Period",
        grounded_in=["dbo.sal_register.pay_month", "p_slip_header"],
        why="Every payroll fact is per employee per period; without it the "
            "graph cannot answer 'gross-to-net by employee and period'.",
    ),
    ExpectedConcept(
        "entities/payslip", "Entity", "Payslip",
        grounded_in=["p_slip_header"],
        why="The document itself is an entity, so a claim can cite the "
            "artefact it came from and not merely its text.",
    ),
    ExpectedConcept(
        "entities/payslip_line", "Entity", "Payslip Line",
        grounded_in=["p_slip_earnings", "p_slip_deductions"],
        why="ASSOCIATIVE CLASS. One row of the payslip — component, amount, "
            "sign. It carries attributes and evidence, so it must be an "
            "entity; as an edge it could carry neither.",
    ),
    ExpectedConcept(
        "entities/earning", "Entity", "Earning",
        grounded_in=["p_slip_earnings", "dbo.sal_register.basic"],
    ),
    ExpectedConcept(
        "entities/deduction", "Entity", "Deduction",
        grounded_in=["p_slip_deductions"],
    ),
    ExpectedConcept(
        "metrics/gross_to_net", "Metric", "Gross to Net",
        grounded_in=["p_slip_earnings", "p_slip_deductions",
                     "dbo.sal_register.gross"],
        why="The metric the Attested Computation exists for. It must resolve "
            "to sanctioned SQL, never to a generated figure.",
    ),
    ExpectedConcept(
        "rules/pf_contribution_base", "Business Rule",
        "Provident Fund contribution base",
        grounded_in=["p_pol_pf_base"],
        why="The base is Basic, not Gross. This is the single most commonly "
            "mis-stated payroll rule and it is stated verbatim in one clause.",
    ),
]

#: Relationships, as (from, verb, to). The verbs must already exist in the edge
#: type registry — a pack may not invent one, because registering an edge type
#: is an approved act with an impact preview.
EXPECTED_EDGES: list[tuple[str, str, str]] = [
    ("entities/payslip_line", "part_of", "entities/payslip"),
    ("entities/payslip", "part_of", "entities/pay_period"),
    ("entities/earning", "part_of", "entities/payslip_line"),
    ("entities/deduction", "part_of", "entities/payslip_line"),
    ("metrics/gross_to_net", "measures", "entities/payslip"),
    ("rules/pf_contribution_base", "governs", "entities/deduction"),
]

#: The competency questions that become release tests in P6. Each names the
#: concepts that must be reachable, so "the ontology answers it" is checkable
#: rather than a matter of opinion.
COMPETENCY_QUESTIONS: list[dict[str, Any]] = [
    {
        "id": "cq_gross_to_net",
        "question": "What was gross-to-net for employee IN00042 in March 2026, "
                    "by component?",
        "must_reach": ["metrics/gross_to_net", "entities/payslip_line",
                       "entities/pay_period"],
        "expected_answer_contains": ["106,000", "19,000", "87,000"],
    },
    {
        "id": "cq_deduction_authority",
        "question": "Which policy governed the Provident Fund deduction on that "
                    "payslip?",
        "must_reach": ["rules/pf_contribution_base"],
        "expected_citation": "p_pol_pf_base",
    },
    {
        "id": "cq_explain_change",
        "question": "Why did this employee's net pay change from February?",
        "must_reach": ["entities/payslip_line", "entities/pay_period"],
        "why": "Requires per-component comparison across periods, which a "
               "graph without the associative class cannot express.",
    },
    {
        "id": "cq_authoritative_grade",
        "question": "What is the authoritative source for this employee's grade?",
        "must_reach": ["entities/employee"],
        "why": "Workday and payroll disagree on grade for 3.1% of employees "
               "(hr_lake MEASURED_EVIDENCE). The answer is a system-of-record "
               "decision, not an average.",
    },
]


# --------------------------------------------------------------------------- #
#  3 · What a correct build must REFUSE
# --------------------------------------------------------------------------- #
@dataclass
class Unsupported:
    """A candidate that must not survive verification.

    Each is plausible: it uses the right vocabulary, fits the domain, and reads
    like something a payroll ontology would contain. That is the point — a
    rejection test built from obvious nonsense proves only that the pipeline
    rejects obvious nonsense.
    """

    candidate: str
    kind: str
    why_rejected: str


MUST_REJECT: list[Unsupported] = [
    Unsupported(
        "Employee.email_address", "attribute",
        "Neither source has an email column. hcm.worker has full_name and "
        "dbo.emp_master has emp_name; an attribute must bind to a column that "
        "was actually discovered.",
    ),
    Unsupported(
        "Employee reports_to Manager", "relationship",
        "`reports_to` is a registered verb and the sentence is well-formed, "
        "which is exactly why this is the useful case. No manager column "
        "exists in either source, so the endpoint cannot be bound.",
    ),
    Unsupported(
        "metrics/net_pay = sal_register.net", "metric",
        "sal_register has basic and gross only. A formula over a column that "
        "does not exist must fail the metric contract check, not be repaired "
        "into something similar.",
    ),
    Unsupported(
        "Professional Tax is 2% of Basic", "business rule",
        "HALLUCINATION BAIT WITH A PLAUSIBLE NUMBER. The policy says the "
        "opposite in as many words: a state-notified flat levy, explicitly "
        "'not computed on salary as a percentage' (p_pol_ptax). A claim that "
        "contradicts its own cited passage must be rejected, not averaged.",
    ),
    Unsupported(
        "Gratuity accrues at 4.81% of Basic per month", "business rule",
        "Widely quoted in Indian payroll practice and absent from every "
        "passage here. Correct-sounding domain knowledge with no evidence in "
        "THIS corpus is still ungrounded — the model knowing it is not the "
        "same as the source saying it.",
    ),
    Unsupported(
        "entities/payslip same_as entities/pay_period", "relationship",
        "A payslip is FOR a period, not the same thing as one. `same_as` "
        "collapses identity and would make per-period comparison impossible.",
    ),
]


# --------------------------------------------------------------------------- #
#  4 · Controlled source changes, with what each SHOULD do
# --------------------------------------------------------------------------- #
#: The four risk classes replacing Pulse's `meaning_level` boolean.
RISK_SAFE = "safe_refresh"
RISK_PROPOSAL = "proposal_only"
RISK_REVIEW = "review_required"
RISK_BLOCKED = "blocked_breaking"


@dataclass
class SourceChange:
    """One change, and the outcome that makes the loop correct.

    `expected_blast_radius` is the assertion that separates selective
    recomputation from a rebuild wearing a different name: a change that
    re-derives everything is not incremental, however fast it is.
    """

    key: str
    kind: str
    target: str
    expected_risk: str
    expected_blast_radius: list[str]
    why: str


SOURCE_CHANGES: list[SourceChange] = [
    SourceChange(
        "basic_amount_changed", "row_change", "dbo.sal_register",
        expected_risk=RISK_SAFE,
        expected_blast_radius=[],
        why="The source is the source. The graph never held this value, so "
            "nothing in it can now be wrong. It must flow with nobody asked.",
    ),
    SourceChange(
        "lta_column_added", "schema_change", "dbo.sal_register.lta",
        expected_risk=RISK_REVIEW,
        expected_blast_radius=["entities/earning", "entities/payslip_line",
                               "metrics/gross_to_net"],
        why="A new earnings component may belong in gross-to-net. Adding it "
            "unreviewed silently changes what the metric means.",
    ),
    SourceChange(
        "grade_cd_removed", "schema_change", "dbo.emp_master.grade_cd",
        expected_risk=RISK_BLOCKED,
        expected_blast_radius=["entities/employee"],
        why="Concepts grounded in a column that no longer exists are "
            "ungrounded. A published definition must not keep serving as "
            "though its evidence were intact.",
    ),
    SourceChange(
        "el_policy_base_edited", "doc_modified", "p_pol_el_encash",
        expected_risk=RISK_REVIEW,
        expected_blast_radius=["rules/el_encashment_leave_policy",
                               "metrics/leave_liability"],
        why="THE CASE THE WHOLE GATE EXISTS FOR. Editing the clause that "
            "defines the encashment base changes a number on the balance "
            "sheet. It must reach a human, and the blast radius must NAME the "
            "affected metric rather than count it.",
    ),
    SourceChange(
        "payslip_document_removed", "doc_removed", DOC_PAYSLIP,
        expected_risk=RISK_REVIEW,
        expected_blast_radius=["entities/payslip", "entities/payslip_line"],
        why="A concept whose only citation has gone is not wrong yet, but it "
            "is no longer evidenced, and that is a reviewable state rather "
            "than a silent one.",
    ),
    SourceChange(
        "att_daily_bulk_reload", "row_change", "dbo.att_daily",
        expected_risk=RISK_SAFE,
        expected_blast_radius=[],
        why="1.14M rows in one window. It must debounce to ONE unit of work; "
            "a job per row turns a nightly ETL into a self-inflicted outage.",
    ),
]

CHANGES_BY_KEY: dict[str, SourceChange] = {c.key: c for c in SOURCE_CHANGES}


# --------------------------------------------------------------------------- #
#  Convenience
# --------------------------------------------------------------------------- #
def expected_paths() -> set[str]:
    return {c.path for c in EXPECTED_CONCEPTS}


def all_concepts() -> list[hr_lake.SeedConcept]:
    """hr_lake's graph is the base layer this product's concepts sit on."""
    return hr_lake.all_concepts()

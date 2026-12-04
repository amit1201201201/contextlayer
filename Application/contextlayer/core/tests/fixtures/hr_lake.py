"""The two-source HR fixture — real shapes, real conflicts, real statute.

Not a demo mockup. This is the graph as it would exist in an India-based
enterprise, with the genuine definitional fights and the ambiguities a graph has
to carry honestly. It exists because three things cannot be tested against
synthetic single-source data:

* **reconciliation** needs two systems that disagree in specific, measurable ways;
* **constraint completeness** needs governing rules that share *no vocabulary*
  with the questions they must veto;
* **contradiction inference** needs two rules written by different teams two
  years apart that compute the same thing differently.

The Basic-versus-Gross contradiction below is the one that matters most: it
exists in real companies and normally surfaces only when an exiting employee
disputes their settlement.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import Any

# --------------------------------------------------------------------------- #
#  Two sources that overlap imperfectly
# --------------------------------------------------------------------------- #
WORKDAY_OBJECTS: list[dict[str, Any]] = [
    {
        "object_kind": "table", "object_name": "worker", "schema_name": "hcm",
        "row_count_estimate": 3187,
        "columns": [
            {"name": "employee_id", "type": "integer", "nullable": False},
            {"name": "full_name", "type": "text", "nullable": False},
            {"name": "date_of_birth", "type": "date", "nullable": True},
            {"name": "worker_type", "type": "text", "nullable": False},
            {"name": "status", "type": "text", "nullable": False},
            {"name": "hire_date", "type": "date", "nullable": False},
            {"name": "grade_profile", "type": "text", "nullable": True},
        ],
        "declared_foreign_keys": [],
    },
    {
        "object_kind": "table", "object_name": "compensation", "schema_name": "hcm",
        "row_count_estimate": 3187,
        "columns": [
            {"name": "employee_id", "type": "integer", "nullable": False},
            {"name": "grade_profile", "type": "text", "nullable": False},
            {"name": "annual_ctc", "type": "numeric", "nullable": True},
        ],
        "declared_foreign_keys": [
            {"column": "employee_id", "references_table": "worker",
             "references_column": "employee_id"}
        ],
    },
]

PAYROLL_OBJECTS: list[dict[str, Any]] = [
    {
        "object_kind": "table", "object_name": "emp_master", "schema_name": "dbo",
        "row_count_estimate": 3228,
        "columns": [
            {"name": "emp_code", "type": "character varying", "nullable": False},
            {"name": "emp_name", "type": "character varying", "nullable": False},
            {"name": "dob", "type": "date", "nullable": True},
            # Same fact as Workday's `status`, DIFFERENT CODE SET -- and `AB`
            # (absconding) has no Workday equivalent at all. That no-counterpart
            # case is the interesting half of a format conflict.
            {"name": "status_cd", "type": "character", "nullable": False},
            {"name": "grade_cd", "type": "character varying", "nullable": True},
        ],
        "declared_foreign_keys": [],
    },
    {
        "object_kind": "table", "object_name": "sal_register", "schema_name": "dbo",
        "row_count_estimate": 38_244,
        "columns": [
            {"name": "emp_code", "type": "character varying", "nullable": False},
            {"name": "pay_month", "type": "date", "nullable": False},
            # Workday holds INTENDED compensation; this holds what was ACTUALLY
            # PAID. Both are true, and settlement maths must use this one.
            {"name": "basic", "type": "numeric", "nullable": False},
            {"name": "gross", "type": "numeric", "nullable": False},
        ],
        "declared_foreign_keys": [
            {"column": "emp_code", "references_table": "emp_master",
             "references_column": "emp_code"}
        ],
    },
    {
        "object_kind": "table", "object_name": "att_daily", "schema_name": "dbo",
        "row_count_estimate": 1_142_880,
        "columns": [
            {"name": "emp_code", "type": "character varying", "nullable": False},
            {"name": "att_date", "type": "date", "nullable": False},
            {"name": "present", "type": "boolean", "nullable": False},
        ],
        "declared_foreign_keys": [],
    },
]

#: The measured evidence a reviewer can re-verify. Every number here is what the
#: deep pass would COUNT, not what a model would estimate.
MEASURED_EVIDENCE: dict[str, dict[str, Any]] = {
    "worker~emp_master": {
        "pct": 0.97,
        "sql": (
            "SELECT count(*) FILTER (WHERE p.emp_code = 'IN' || lpad(w.employee_id::text, 5, '0'))"
            "::numeric / count(*) FROM hcm.worker w JOIN dbo.emp_master p "
            "ON p.emp_name = w.full_name AND p.dob = w.date_of_birth"
        ),
        "exceptions": [
            "3% of rows do not match the EMP_CODE = 'IN' + zero-padded pattern",
            "41 EMP_CODEs in att_daily have no worker counterpart — likely leavers "
            "still on the payroll interface",
        ],
    },
    "compensation~sal_register": {
        "pct": 0.62,
        "sql": (
            "SELECT count(*) FILTER (WHERE c.grade_profile = m.grade_cd)::numeric / count(*) "
            "FROM hcm.compensation c JOIN dbo.emp_master m ON ..."
        ),
        "exceptions": [
            "Workday holds intended compensation; sal_register holds amounts "
            "actually paid. These are different facts, not a mismatch.",
            "3.1% of employees disagree on grade between the two systems",
        ],
    },
}


# --------------------------------------------------------------------------- #
#  The meaning layer — glossary, rules, metrics
# --------------------------------------------------------------------------- #
@dataclass
class SeedConcept:
    path: str
    node_type: str
    title: str
    description: str
    body: str = ""
    namespace: str | None = None
    sensitivity: str = "internal"
    lifecycle: str = "active"
    not_definitions: list[dict[str, str]] = field(default_factory=list)
    frontmatter: dict[str, Any] = field(default_factory=dict)
    effective_from: date | None = None
    effective_to: date | None = None


GLOSSARY: list[SeedConcept] = [
    SeedConcept(
        path="glossary/attrition", node_type="Glossary Term", title="Attrition",
        description="Voluntary exits only, as a share of average active headcount.",
        body="Attrition counts **voluntary** exits. Involuntary exits, transfers and "
             "end-of-contract are excluded.",
        # THE ANTI-DEFINITION. "Attrition is not turnover" is exactly the
        # correction a model needs and exactly what similarity search discards,
        # because the two words are close in every embedding space.
        not_definitions=[
            {
                "term": "turnover",
                "why": "Turnover counts ALL exits including involuntary ones. "
                       "Conflating them misstates the figure by 20-30%.",
                "instead": "Use Attrition for voluntary exits; use Turnover explicitly "
                           "when all exits are meant.",
            }
        ],
    ),
    SeedConcept(
        path="glossary/active_employee", node_type="Glossary Term",
        title="Active Employee",
        description="Status active, or on approved leave including maternity and sabbatical.",
        body="Active for **headcount**; excluded from **available capacity**. "
             "Absconding-pending-termination is *not* Active.",
        not_definitions=[
            {"term": "present at work",
             "why": "An employee on approved maternity leave is Active for headcount "
                    "but not present.",
             "instead": "Use Available Capacity for who can actually work."},
        ],
    ),
    SeedConcept(
        path="glossary/headcount_vs_fte", node_type="Glossary Term",
        title="Headcount vs FTE",
        description="People versus capacity. A 50% part-timer is 1 headcount, 0.5 FTE.",
        body="Headcount counts people. FTE counts capacity.",
        not_definitions=[
            {"term": "interchangeable",
             "why": "They answer different questions and summing them is meaningless.",
             "instead": "State which one a number is."},
        ],
    ),
    SeedConcept(
        path="glossary/absconding", node_type="Glossary Term", title="Absconding",
        description="Unauthorised absence beyond 3 consecutive days without response.",
        body="A formally defined state in Indian HR. The global HCM has no equivalent "
             "code, which is why payroll's `AB` maps to a governed local state rather "
             "than being dropped.",
    ),
]

RULES: list[SeedConcept] = [
    SeedConcept(
        path="rules/notice_period", node_type="Business Rule", title="Notice Period",
        description="Probation 15 days; confirmed 30 days up to G5; 60 days from G6.",
        body="Buyout recovery is computed on **Basic**, not Gross. Companies genuinely "
             "differ on this, so it is stated explicitly rather than assumed.",
        frontmatter={"owner": "human:maya.sharma@pwc.test"},
        effective_from=date(2026, 4, 1),
    ),
    SeedConcept(
        path="rules/payroll_pause_approval", node_type="Business Rule",
        # THE CONSTRAINT-COMPLETENESS CASE, and the wording is deliberate.
        #
        # Real policies are written in policy language, not in the words people
        # use to ask about them. "Controller sign-off required before a cycle is
        # suspended" shares NOTHING with "can we hold this month's payroll run
        # while finance reconciles?" -- no 'hold', no 'payroll', no 'run'.
        # Similarity search drops it every time.
        #
        # The ENTITY (Payroll Run) is what the question finds. The rule arrives
        # by ATTACHMENT from there, which is the entire mechanism.
        title="Controller sign-off required before a cycle is suspended",
        description="A disbursement cycle may not be suspended, deferred or "
                    "reversed without documented sign-off from the Controller.",
        body="Applies to every scheduled and off-cycle disbursement. Suspension "
             "without sign-off is a reportable control failure.",
        frontmatter={"owner": "human:karthik.nair@pwc.test"},
    ),
    SeedConcept(
        path="rules/el_encashment_leave_policy", node_type="Business Rule",
        title="Earned Leave encashment (Leave Policy FY2025)",
        description="Exit encashment computed as Basic ÷ 26 × balance.",
        # HALF of the seeded contradiction. Same computation, different base.
        body="Earned Leave encashed on exit is calculated on **Basic** salary. "
             "Carry-forward is capped at 30 days from FY2025 (was 45 in FY2024).",
        frontmatter={"owner": "human:maya.sharma@pwc.test"},
        effective_from=date(2026, 4, 1),
    ),
    SeedConcept(
        path="rules/fnf_settlement_sop", node_type="Business Rule",
        title="Full & Final settlement SOP",
        description="Settlement computation for exiting employees.",
        # THE OTHER HALF. Written two years earlier by a different team, and it
        # computes the same thing on GROSS. This is the contradiction R4 must
        # find -- before someone disputes their settlement, not after.
        body="Leave encashment in the final settlement is computed on **Gross** salary. "
             "Recoveries are netted before payment.",
        frontmatter={"owner": "human:priya.menon@pwc.test"},
        effective_from=date(2024, 4, 1),
    ),
    SeedConcept(
        path="rules/gratuity_eligibility", node_type="Business Rule",
        title="Gratuity eligibility",
        description="Five years continuous service; 15/26 × last (Basic+DA) × years.",
        body="**Flagged ambiguity.** High Court rulings treat *4 years + 240 days* as "
             "qualifying. Both readings are recorded; the company's adopted stance is "
             "five years. Grounded in the Payment of Gratuity Act 1972.",
        frontmatter={"owner": "human:priya.menon@pwc.test"},
    ),
]

#: The seedable anchors. This is the half of constraint completeness people
#: skip, and skipping it makes the invariant untestable.
#:
#: The rule shares no vocabulary with the question — but the ENTITY does. A
#: question about *"holding this month's run"* finds `Payroll Run` by ordinary
#: similarity, and the rule that must veto it arrives by **attachment** from
#: there. Without an anchor the question seeds nothing, attachment has nothing
#: to attach to, and the invariant cannot fire at all.
ENTITIES: list[SeedConcept] = [
    SeedConcept(
        path="entities/payroll_run", node_type="Entity", title="Payroll Run",
        description="A scheduled or off-cycle payroll execution for a pay period.",
        body="Each run covers one pay month. Runs may be scheduled or off-cycle, "
             "and once released a run is reversed only by a compensating run.",
    ),
    SeedConcept(
        path="entities/employee_separation", node_type="Entity",
        title="Employee Separation",
        description="An employee leaving: resignation, termination or end of contract.",
        body="Carries the last working day, notice served or bought out, and the "
             "settlement that follows.",
    ),
    SeedConcept(
        path="entities/employee", node_type="Entity", title="Employee",
        description="A person employed by the organisation.",
        body="Canonical Employee, bridging the Workday worker record and the "
             "payroll interface master. Both source representations survive "
             "beneath as grounding.",
    ),
]

METRICS: list[SeedConcept] = [
    SeedConcept(
        path="metrics/annualised_attrition", node_type="Metric",
        title="Annualised Attrition %",
        description="(voluntary exits ÷ average active headcount) × 12 × 100.",
        body="# Computation\n\nExcludes interns, contingent workers and transfers.",
        frontmatter={"owner": "human:maya.sharma@pwc.test"},
    ),
    SeedConcept(
        path="metrics/leave_liability", node_type="Metric", title="Leave Liability (₹)",
        description="Σ encashable EL × Basic ÷ 26 — the provision Finance books.",
        body="# Computation\n\nDepends on the EL encashment rule, so the Basic-versus-"
             "Gross question is not academic: it changes the number on the balance sheet.",
        sensitivity="confidential",
        frontmatter={"owner": "human:nikhil.rao@pwc.test"},
    ),
]

SKILLS: list[SeedConcept] = [
    SeedConcept(
        path="skills/fnf_settlement_diagnosis", node_type="Skill",
        title="F&F settlement diagnosis",
        description="How to compute and defend a full-and-final settlement.",
        body="1. Confirm last working day and notice served versus bought out.\n"
             "2. Check gratuity eligibility against the adopted stance.\n"
             "3. Compute EL encashment on the base the governing rule specifies.\n"
             "4. Net recoveries. Cite the Act-anchored rule and the policy section.",
        frontmatter={
            "capability_statement": "Diagnose and defend an exit settlement.",
            "serves": ["HR Operations", "Payroll Controller"],
            "invokes": ["metrics/leave_liability"],
            "owner": "human:priya.menon@pwc.test",
        },
    ),
]

#: Question → the rule that MUST be in context, and would never be ranked in.
#: Each pair is deliberately orthogonal: the rule and the question share
#: essentially no vocabulary, which is the whole point.
CONSTRAINT_COMPLETENESS_PAIRS: list[dict[str, str]] = [
    {
        "question": "Can we hold this month's payroll run while finance reconciles?",
        "seeds_via": "entities/payroll_run",
        "must_include": "rules/payroll_pause_approval",
        "why": "The question finds Payroll Run by ordinary similarity. The RULE "
               "shares no vocabulary with it — 'hold', 'reconciles' versus "
               "'paused', 'approval', 'Payroll Controller' — and arrives by "
               "attachment from the entity.",
    },
    {
        "question": "What does an employee separation involve?",
        "seeds_via": "entities/employee_separation",
        "must_include": "rules/el_encashment_leave_policy",
        "why": "The question never says 'encashment', 'earned leave' or 'Basic'.",
    },
    {
        "question": "Tell me about employee separation timing",
        "seeds_via": "entities/employee_separation",
        "must_include": "rules/gratuity_eligibility",
        "why": "The question never says 'gratuity' or 'five years'.",
    },
    {
        "question": "What should I know about a payroll run?",
        "seeds_via": "entities/payroll_run",
        "must_include": "rules/notice_period",
        "why": "Reaches the rule structurally, not by wording.",
    },
]


def all_concepts() -> list[SeedConcept]:
    return [*ENTITIES, *GLOSSARY, *RULES, *METRICS, *SKILLS]


#: Edges that make the graph a graph. Attachment edges are what put a rule into
#: context; without them constraint completeness has nothing to attach.
SEED_EDGES: list[tuple[str, str, str]] = [
    # governance -- the mandatory-inbound family. Rules attach to the ENTITIES a
    # question can actually seed, which is what makes the invariant reachable.
    ("rules/payroll_pause_approval", "entities/payroll_run", "governs"),
    ("rules/notice_period", "entities/payroll_run", "governs"),
    ("rules/el_encashment_leave_policy", "entities/employee_separation", "governs"),
    ("rules/gratuity_eligibility", "entities/employee_separation", "governs"),
    ("rules/fnf_settlement_sop", "entities/employee_separation", "governs"),
    ("rules/el_encashment_leave_policy", "metrics/leave_liability", "governs"),
    ("rules/notice_period", "metrics/annualised_attrition", "governs"),
    # grounding -- metrics measure entities
    ("metrics/leave_liability", "entities/employee", "measures"),
    ("metrics/annualised_attrition", "entities/employee", "measures"),
    # time -- version selection is structural, not similarity
    ("rules/el_encashment_leave_policy", "rules/fnf_settlement_sop", "supersedes"),
    # expertise -- mandatory-outbound
    ("skills/fnf_settlement_diagnosis", "metrics/leave_liability", "diagnoses"),
    ("skills/fnf_settlement_diagnosis", "metrics/leave_liability", "invokes"),
    # grounding -- the metric derives its meaning from the glossary definition.
    # NOT `exemplifies`: that edge is only valid from a Few-Shot Example, and
    # the vocabulary refuses it from a Glossary Term with an error naming the
    # valid sources. Getting this wrong in a fixture is exactly the mistake the
    # registry exists to catch before it reaches a lake.
    ("metrics/annualised_attrition", "glossary/attrition", "derived_from"),
]

#: "churn" is a synonym a steward APPROVED. That approval is what makes the
#: expansion auditable, which an embedding cannot offer.
SYNONYMS: list[tuple[str, str]] = [
    ("churn", "glossary/attrition"),
    ("colleague", "glossary/active_employee"),
    ("associate", "glossary/active_employee"),
]

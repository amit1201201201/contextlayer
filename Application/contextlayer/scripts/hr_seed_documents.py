"""Write the six unstructured HR documents the use case reads.

Run:
    python scripts/hr_seed_documents.py

Six files, three formats, into ``fixtures/hr/``:

    HR_Policy_Handbook_2026.pdf            leave, probation, notice, conduct
    Global_Compensation_Policy_2026.pdf     grades, pay review, equity, bonus
    Performance_Review_Guidelines.docx      ratings, calibration, moderation
    Recruitment_and_Onboarding_SOP.docx     offer, right to work, onboarding
    Job_Grade_Matrix_2026.xlsx              the grade ladder, as a real sheet
    Absence_and_Leave_Entitlements.xlsx     entitlement per type and grade

**These carry the meaning the schema cannot.** `employees.employment_type` is a
string; nothing in the database says what a probation period IS, that notice
scales with grade, or that a rating of `outstanding` is capped at 10% of a
department after calibration. Those are obligations and definitions, they live
in prose, and they are exactly what the ontology engine reads to produce
business rules and glossary terms rather than a data dictionary.

**Every sentence is one somebody could actually have written.** Vague filler
would let the extractor look good against text that states nothing; each
document here contains real obligations ("must", "may not", "is capped at") and
real definitions, so an extraction that finds nothing is a genuine failure
rather than an artefact of the fixture.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "fixtures" / "hr"

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

from docx import Document  # noqa: E402
from docx.shared import Pt  # noqa: E402
from openpyxl import Workbook  # noqa: E402
from openpyxl.styles import Alignment, Font, PatternFill  # noqa: E402
from reportlab.lib.pagesizes import A4  # noqa: E402
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet  # noqa: E402
from reportlab.lib.units import mm  # noqa: E402
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer  # noqa: E402


def _pdf(name: str, title: str, subtitle: str, blocks: list[tuple[str, list[str]]]) -> None:
    styles = getSampleStyleSheet()
    h1 = ParagraphStyle("h1", parent=styles["Title"], fontSize=17, spaceAfter=4)
    sub = ParagraphStyle("sub", parent=styles["Normal"], fontSize=9, textColor="#666666",
                         spaceAfter=14)
    h2 = ParagraphStyle("h2", parent=styles["Heading2"], fontSize=12, spaceBefore=12,
                        spaceAfter=5)
    body = ParagraphStyle("body", parent=styles["Normal"], fontSize=10, leading=15,
                          spaceAfter=7)
    doc = SimpleDocTemplate(str(OUT / name), pagesize=A4,
                            leftMargin=22 * mm, rightMargin=22 * mm,
                            topMargin=20 * mm, bottomMargin=20 * mm, title=title)
    flow = [Paragraph(title, h1), Paragraph(subtitle, sub)]
    for heading, paras in blocks:
        flow.append(Paragraph(heading, h2))
        for p in paras:
            flow.append(Paragraph(p, body))
    flow.append(Spacer(1, 6 * mm))
    doc.build(flow)
    print(f"  {name}")


def _docx(name: str, title: str, subtitle: str, blocks: list[tuple[str, list[str]]]) -> None:
    d = Document()
    style = d.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(10.5)
    d.add_heading(title, level=0)
    p = d.add_paragraph(subtitle)
    p.runs[0].italic = True
    for heading, paras in blocks:
        d.add_heading(heading, level=1)
        for t in paras:
            d.add_paragraph(t)
    d.save(OUT / name)
    print(f"  {name}")


def _xlsx(name: str, sheet: str, headers: list[str], rows: list[list], notes: list[str]) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    head_fill = PatternFill("solid", fgColor="D04A02")
    for i, h in enumerate(headers, start=1):
        c = ws.cell(row=1, column=i, value=h)
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = head_fill
        c.alignment = Alignment(horizontal="center")
    for r, row in enumerate(rows, start=2):
        for i, v in enumerate(row, start=1):
            ws.cell(row=r, column=i, value=v)
    for i, h in enumerate(headers, start=1):
        width = max(len(str(h)), *(len(str(r[i - 1])) for r in rows)) + 3
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = min(width, 60)
    # The notes are the point for extraction: a spreadsheet of numbers states no
    # obligation, and a policy sheet that carries none is not a policy.
    start = len(rows) + 3
    ws.cell(row=start, column=1, value="Policy notes").font = Font(bold=True)
    for j, n in enumerate(notes, start=1):
        ws.cell(row=start + j, column=1, value=n)
    wb.save(OUT / name)
    print(f"  {name}")


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    print(f"== HR documents -> {OUT} ==")

    _pdf(
        "HR_Policy_Handbook_2026.pdf",
        "People Handbook 2026",
        "Northwind Group · People & Culture · Version 4.1 · Effective 1 January 2026",
        [
            ("1. Employment types", [
                "An employee is a person engaged under a contract of employment with the "
                "Group, whether permanent, fixed-term or apprenticed. A contractor is engaged "
                "under a contract for services and is not an employee for the purposes of "
                "this handbook.",
                "A fixed-term employee must be given the same access to internal vacancies, "
                "learning budget and performance review as a permanent employee of the same "
                "grade.",
            ]),
            ("2. Probation", [
                "The probation period is six months from the hire date for all permanent "
                "appointments, and three months for fixed-term appointments of twelve months "
                "or less.",
                "Probation may be extended once, by no more than three months, and only where "
                "the extension is agreed in writing with the employee before the original "
                "period ends.",
                "An employee may not be confirmed in post until a probation review has been "
                "recorded by their manager.",
            ]),
            ("3. Notice periods", [
                "Notice scales with grade. An employee at grade G4 or G5 must give one month's "
                "notice; at G6 or G7, two months; at G8 and above, three months.",
                "The Group will give the same notice it requires, except where dismissal is "
                "for gross misconduct.",
            ]),
            ("4. Working time and leave", [
                "The standard working week is 37.5 hours. A full-time equivalent of 1.0 "
                "denotes an employee working the standard week; part-time employees carry a "
                "proportionate FTE.",
                "Annual leave entitlement is 25 days per leave year plus public holidays, "
                "pro-rated by FTE and by length of service in the year of joining.",
                "Carry-over is capped at five days and must be used before 31 March of the "
                "following leave year.",
            ]),
            ("5. Conduct and data", [
                "Personal data held about an employee may be accessed only by their manager, "
                "the People team, and the employee themselves. Salary data may not be "
                "disclosed to a line manager outside the employee's own reporting line.",
                "Any request to export employee data outside the Group must be approved by "
                "the Data Protection Officer before it is actioned.",
            ]),
        ],
    )

    _pdf(
        "Global_Compensation_Policy_2026.pdf",
        "Global Compensation Policy 2026",
        "Northwind Group · Reward · Approved by the Remuneration Committee · 15 December 2025",
        [
            ("1. Grade structure", [
                "Every role is mapped to a pay grade from G4 to G9. A pay grade defines the "
                "minimum and maximum annual base salary for roles in that grade, expressed in "
                "the currency of the employing entity.",
                "An employee's base salary must sit within the published range for their "
                "grade. Where a salary falls below the minimum following a range uplift, it "
                "must be corrected at the next payroll run.",
            ]),
            ("2. Annual pay review", [
                "The annual pay review is effective 1 April. Increases are funded from a "
                "budget expressed as a percentage of departmental base salary cost.",
                "An employee who joined after 1 October is not eligible for that year's "
                "review.",
                "An employee whose most recent performance rating is 'below' may not receive "
                "an increase in the annual review.",
            ]),
            ("3. Bonus", [
                "The annual bonus is discretionary and is calculated as a percentage of base "
                "salary at the grade's target rate, modified by individual performance rating "
                "and by Group performance against plan.",
                "Bonus is not payable to an employee who has resigned and is serving notice "
                "on the payment date.",
            ]),
            ("4. Pay equity", [
                "The Group reviews pay equity twice yearly. The gender pay gap is reported as "
                "the difference between the mean base salary of men and of women, expressed "
                "as a percentage of the mean base salary of men.",
                "Any pay gap of more than five percentage points within a single grade must "
                "be explained in writing to the Remuneration Committee.",
            ]),
        ],
    )

    _docx(
        "Performance_Review_Guidelines.docx",
        "Performance Review Guidelines",
        "Northwind Group · People & Culture · Review cycle 2025-H2",
        [
            ("Rating scale", [
                "There are four ratings: outstanding, exceeds, meets and below. A rating of "
                "'meets' is the expected outcome and describes an employee delivering their "
                "role to the standard set for their grade.",
                "A rating of 'outstanding' is capped at ten per cent of the employees in a "
                "department after calibration.",
            ]),
            ("Calibration", [
                "Calibration is the moderation session in which managers compare proposed "
                "ratings across a department before they are published.",
                "A review must be calibrated before it can be used to justify a pay increase "
                "or a promotion. An uncalibrated review is a draft and carries no entitlement.",
                "A reviewer may not calibrate a review they themselves submitted.",
            ]),
            ("Eligibility", [
                "An employee who has been in post for fewer than three months at the end of "
                "the review period is not rated in that period.",
                "An employee on parental leave for more than half of the review period must be "
                "rated on the portion of the period they worked, and must not be disadvantaged "
                "by the absence.",
            ]),
        ],
    )

    _docx(
        "Recruitment_and_Onboarding_SOP.docx",
        "Recruitment and Onboarding — Standard Operating Procedure",
        "Northwind Group · Talent Acquisition · Version 2.3",
        [
            ("Offer", [
                "An offer may not be issued until the role has an approved requisition with a "
                "cost centre and a pay grade.",
                "The offered salary must sit within the published range for the grade. An "
                "offer above the range midpoint requires approval from the Chief People "
                "Officer.",
            ]),
            ("Right to work", [
                "Right to work must be verified and recorded before the first day of "
                "employment. Employment may not commence without it.",
                "A copy of the verification is retained for the duration of employment and for "
                "two years after the termination date.",
            ]),
            ("Onboarding", [
                "A new joiner must be assigned a manager, a department and a location before "
                "their record is created in the HR system of record.",
                "A rehired employee is issued a new employee number. The prior record is "
                "retained and must not be reused, so service history is reconstructed by "
                "matching the person rather than the identifier.",
            ]),
        ],
    )

    _xlsx(
        "Job_Grade_Matrix_2026.xlsx",
        "Grade matrix",
        ["Grade", "Label", "Typical titles", "Min annual (GBP)", "Max annual (GBP)",
         "Bonus target %", "Notice (months)"],
        [
            ["G4", "Associate", "Software Engineer, Data Analyst", 38000, 52000, 5, 1],
            ["G5", "Senior Associate", "Senior Software Engineer, Data Engineer", 52000, 72000, 10, 1],
            ["G6", "Manager", "Financial Controller, Engineering Manager", 72000, 95000, 15, 2],
            ["G7", "Senior Manager", "Head of Engineering, Head of Data", 95000, 130000, 20, 2],
            ["G8", "Director", "Chief Technology Officer, Chief People Officer", 130000, 190000, 30, 3],
            ["G9", "Executive", "Chief Executive Officer", 190000, 300000, 50, 3],
        ],
        [
            "A pay grade defines the minimum and maximum annual base salary for roles mapped to it.",
            "An employee's base salary must sit within the published range for their grade.",
            "The bonus target percentage is applied to base salary and modified by performance rating.",
            "Notice period is determined by grade and is the same for the employee and the Group.",
        ],
    )

    _xlsx(
        "Absence_and_Leave_Entitlements.xlsx",
        "Entitlements",
        ["Absence type", "Paid", "Entitlement", "Approval required", "Counts toward service"],
        [
            ["annual_leave", "Yes", "25 days per leave year, pro-rated by FTE", "Line manager", "Yes"],
            ["sick_leave", "Yes", "Up to 20 working days per rolling 12 months at full pay", "Line manager", "Yes"],
            ["parental_leave", "Statutory", "Up to 52 weeks, first 6 weeks at 90% of average earnings", "People team", "Yes"],
            ["compassionate_leave", "Yes", "Up to 5 days per event", "Line manager", "Yes"],
            ["unpaid_leave", "No", "By agreement, maximum 20 working days per year", "Head of department", "No"],
            ["study_leave", "Yes", "Up to 5 days per year for an approved qualification", "Line manager", "Yes"],
        ],
        [
            "Annual leave carry-over is capped at five days and must be used before 31 March.",
            "Sick leave beyond 20 working days in a rolling 12-month period moves to statutory sick pay.",
            "Unpaid leave does not count toward continuous service for the purposes of notice or redundancy.",
            "An absence longer than five consecutive working days must be approved by the head of department.",
        ],
    )

    print(f"\nDone — 6 documents in {OUT}")
    print("Connect this folder as a Files source in Catalogue → Connections.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

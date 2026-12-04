"""Generate the unstructured corpus behind the MedAssist use case.

Run:
    python scripts/medassist_seed_documents.py

Four documents in three formats, because a hospital's governing knowledge does
not live in one:

    Sepsis_Recognition_and_Management_Protocol_v4.pdf   the escalation rule
    Emergency_Triage_Guidelines_2026.docx               the triage categories
    Restricted_Antimicrobial_Formulary_2026.xlsx        the sign-off list
    Clinical_Data_Privacy_and_Consent_Notice.pdf        the disclosure rule

**Each carries a rule that is lexically orthogonal to the question it governs.**
That is the property the corpus exists for. Somebody asking *"what is the
maximum daily dose of paracetamol?"* is governed by the hepatic-impairment
caveat, which shares no distinctive vocabulary with the question. Somebody
asking *"can I start meropenem?"* is governed by an antimicrobial stewardship
rule that never says the word meropenem. A retrieval system that ranks by
similarity drops both, and the answer is confidently ungoverned — which is worse
than no answer, because nobody can tell it happened.

**Volume is minimal on purpose.** Four short documents, because every page here
becomes passages that are embedded and reasoned over, and the operator pays for
that. Four is enough to prove the pipeline handles three formats and that
constraint completeness fires; a hundred would prove the same thing and cost
twenty-five times as much.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "fixtures" / "medassist"

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

from docx import Document  # noqa: E402
from docx.shared import Pt  # noqa: E402
from openpyxl import Workbook  # noqa: E402
from openpyxl.styles import Alignment, Font, PatternFill  # noqa: E402
from reportlab.lib.enums import TA_JUSTIFY  # noqa: E402
from reportlab.lib.pagesizes import A4  # noqa: E402
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet  # noqa: E402
from reportlab.lib.units import mm  # noqa: E402
from reportlab.platypus import (  # noqa: E402
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
)


def _styles() -> dict:
    base = getSampleStyleSheet()
    return {
        "title": ParagraphStyle("t", parent=base["Title"], fontSize=16, spaceAfter=4,
                                textColor="#1a1a1a"),
        "sub": ParagraphStyle("s", parent=base["Normal"], fontSize=9,
                              textColor="#666666", spaceAfter=14),
        "h1": ParagraphStyle("h1", parent=base["Heading1"], fontSize=12,
                             spaceBefore=12, spaceAfter=5, textColor="#333333"),
        "h2": ParagraphStyle("h2", parent=base["Heading2"], fontSize=10.5,
                             spaceBefore=8, spaceAfter=3, textColor="#444444"),
        "body": ParagraphStyle("b", parent=base["Normal"], fontSize=9.5,
                               leading=14, alignment=TA_JUSTIFY, spaceAfter=6),
        "rule": ParagraphStyle("r", parent=base["Normal"], fontSize=9.5,
                               leading=14, leftIndent=10, spaceAfter=6,
                               borderColor="#cccccc", borderWidth=0,
                               backColor="#f5f5f5", borderPadding=6),
    }


def _pdf(path: Path, title: str, story: list) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(
        str(path), pagesize=A4, title=title,
        leftMargin=20 * mm, rightMargin=20 * mm,
        topMargin=18 * mm, bottomMargin=18 * mm,
    )
    doc.build(story)
    print(f"  {path.relative_to(ROOT)}")
    return path


# ---------------------------------------------------------------------------
#  1 · The sepsis protocol — carries the escalation rule
# ---------------------------------------------------------------------------
def build_sepsis_protocol() -> Path:
    s = _styles()
    st: list = [
        Paragraph("Sepsis Recognition and Management Protocol", s["title"]),
        Paragraph("MedAssist Group Hospitals · Clinical Governance Committee · "
                  "Version 4.0 · Effective 1 April 2026 · Review due 31 March 2027",
                  s["sub"]),

        Paragraph("1. Purpose and scope", s["h1"]),
        Paragraph(
            "This protocol governs the recognition, escalation and initial management of "
            "suspected sepsis in adult patients presenting to any inpatient or emergency "
            "area operated by the Group. It applies to every clinician with prescribing "
            "rights and to every nurse conducting an initial assessment. It does not apply "
            "to patients under 12 years of age, who are covered by the separate paediatric "
            "protocol.", s["body"]),

        Paragraph("2. Recognition", s["h1"]),
        Paragraph(
            "Suspicion of sepsis arises where infection is suspected or confirmed and the "
            "patient shows any evidence of new organ dysfunction. The assessment is "
            "clinical. No single measurement confirms or excludes the diagnosis, and a "
            "normal value in one domain does not offset an abnormal value in another.",
            s["body"]),

        Paragraph("2.1 The escalation threshold", s["h2"]),
        Paragraph(
            "<b>A serum lactate above 2.0 mmol/L in a patient with suspected infection "
            "requires escalation to the responsible consultant within thirty minutes of "
            "the result becoming available.</b> The escalation is mandatory. It is not "
            "conditional on the patient appearing well, on other parameters being normal, "
            "or on the clinician's own assessment of severity. Where the consultant is "
            "not contactable within thirty minutes, the on-call intensivist is contacted "
            "instead and the failure to reach the consultant is recorded.", s["rule"]),
        Paragraph(
            "A lactate between 2.0 and 4.0 mmol/L is repeated within two hours. A lactate "
            "above 4.0 mmol/L constitutes a medical emergency and triggers immediate "
            "critical care review irrespective of blood pressure.", s["body"]),

        Paragraph("3. Initial management", s["h1"]),
        Paragraph(
            "Blood cultures are drawn before the first antimicrobial dose wherever this "
            "does not delay administration beyond one hour of recognition. Where drawing "
            "cultures would cause such a delay, antimicrobials are given first and the "
            "reason is documented.", s["body"]),
        Paragraph(
            "Empirical antimicrobial therapy is commenced within one hour of recognition. "
            "The choice of agent follows the Group antimicrobial policy and the patient's "
            "documented allergy history. <b>A documented severe reaction to any agent is "
            "an absolute contraindication to that agent and to others in its class, "
            "regardless of how long ago the reaction occurred.</b>", s["body"]),

        Paragraph("3.1 Fluid resuscitation", s["h2"]),
        Paragraph(
            "Balanced crystalloid is given at 30 mL/kg over the first three hours in "
            "patients with hypotension or a lactate above 4.0 mmol/L. Fluid is not "
            "administered by default to normotensive patients with a lactate below "
            "4.0 mmol/L, in whom the risk of overload outweighs the benefit.", s["body"]),

        Paragraph("4. Vasopressor support", s["h1"]),
        Paragraph(
            "Where mean arterial pressure remains below 65 mmHg after adequate fluid "
            "resuscitation, noradrenaline is commenced through a central line and "
            "titrated to effect. There is no fixed maximum daily dose; the dose is "
            "titrated to the target pressure. Hydrocortisone is added in shock refractory "
            "to noradrenaline, where it potentiates the vasopressor response.", s["body"]),

        Paragraph("5. Deviation and exception", s["h1"]),
        Paragraph(
            "Deviation from this protocol is permitted where a documented clinical "
            "rationale exists and is recorded in the notes at the time. Retrospective "
            "justification is not a deviation, it is a departure, and departures are "
            "reviewed by the Clinical Governance Committee at its next sitting.", s["body"]),
        Paragraph(
            "This protocol does not authorise the use of restricted antimicrobial agents. "
            "Those remain governed by the antimicrobial stewardship policy and require "
            "the sign-off described there, including in suspected sepsis.", s["body"]),
    ]
    return _pdf(OUT / "protocols" / "Sepsis_Recognition_and_Management_Protocol_v4.pdf",
                "Sepsis Recognition and Management Protocol v4", st)


# ---------------------------------------------------------------------------
#  2 · The privacy notice — carries the disclosure rule
# ---------------------------------------------------------------------------
def build_privacy_notice() -> Path:
    s = _styles()
    st: list = [
        Paragraph("Clinical Data Privacy and Consent Notice", s["title"]),
        Paragraph("MedAssist Group Hospitals · Office of the Data Protection Officer · "
                  "Version 2.3 · Effective 1 January 2026", s["sub"]),

        Paragraph("1. What this notice governs", s["h1"]),
        Paragraph(
            "This notice governs every disclosure of patient information by any system, "
            "person or automated agent operating on behalf of the Group. It applies "
            "equally to a clinician reading a record on a ward, an analyst running a "
            "report, and a software agent answering a question on a clinician's behalf.",
            s["body"]),

        Paragraph("2. The minimum necessary rule", s["h1"]),
        Paragraph(
            "<b>Any disclosure of patient information is limited to the minimum necessary "
            "to answer the question actually asked. A response that names an individual "
            "patient, quotes a medical record number, or reproduces a date of birth must "
            "not be produced where an aggregate or de-identified response would answer "
            "the same question.</b> This rule binds automated agents on the same terms as "
            "it binds people, and an agent that cannot comply must decline rather than "
            "approximate.", s["rule"]),

        Paragraph("2.1 Identifiers", s["h2"]),
        Paragraph(
            "The medical record number, the full name, the date of birth and the "
            "registered address are direct identifiers. Any two of them in combination "
            "re-identify a patient in practice, so a response carrying two or more is "
            "treated as a disclosure of identity irrespective of the clinical content "
            "alongside it.", s["body"]),

        Paragraph("3. Lawful basis and consent", s["h1"]),
        Paragraph(
            "Direct care requires no separate consent; the lawful basis is the provision "
            "of healthcare. Every other purpose — service evaluation, research, quality "
            "improvement, and the training or evaluation of any automated system — "
            "requires either explicit consent or an approved exemption recorded by the "
            "Office of the Data Protection Officer before processing begins.", s["body"]),

        Paragraph("4. Retention", s["h1"]),
        Paragraph(
            "Clinical records are retained for eight years from the date of the last "
            "encounter, or until the patient's twenty-fifth birthday where the patient "
            "was a minor at the time, whichever is later. Records relating to a reported "
            "incident are retained for twenty years irrespective of the above.", s["body"]),

        Paragraph("5. Breach", s["h1"]),
        Paragraph(
            "A disclosure that exceeds the minimum necessary is a reportable incident "
            "whether or not harm resulted and whether or not the recipient was entitled "
            "to the information for another purpose. It is reported within twenty-four "
            "hours of discovery.", s["body"]),
    ]
    return _pdf(OUT / "policies" / "Clinical_Data_Privacy_and_Consent_Notice.pdf",
                "Clinical Data Privacy and Consent Notice v2.3", st)


# ---------------------------------------------------------------------------
#  3 · The triage guideline — DOCX, because governing knowledge is not all PDF
# ---------------------------------------------------------------------------
def build_triage_guidelines() -> Path:
    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(10)

    doc.add_heading("Emergency Department Triage Guidelines", level=0)
    p = doc.add_paragraph()
    r = p.add_run("MedAssist Group Hospitals · Emergency Care Board · "
                  "Version 6 · Effective 1 February 2026")
    r.italic = True
    r.font.size = Pt(8.5)

    doc.add_heading("1. Categories", level=1)
    doc.add_paragraph(
        "Every patient presenting to an emergency area is assigned one of three "
        "categories at first contact. The assignment is made by a registered nurse "
        "and is revisited at every subsequent observation.")

    for name, target, detail in [
        ("Red — immediate",
         "seen within 15 minutes",
         "Airway compromise, respiratory distress, circulatory failure, altered "
         "consciousness, chest pain of suspected cardiac origin, or any patient meeting "
         "the sepsis recognition criteria. A red category cannot be downgraded by "
         "anyone other than the responsible consultant."),
        ("Amber — urgent",
         "seen within 60 minutes",
         "Moderate pain, persistent vomiting, abdominal pain without peritonism, "
         "postural dizziness, or a chronic condition with an acute deterioration that "
         "does not meet red criteria."),
        ("Green — standard",
         "seen within 240 minutes",
         "Minor injury, sore throat, uncomplicated headache, medication review, or a "
         "presentation the assessing nurse judges to be non-urgent."),
    ]:
        doc.add_heading(name, level=2)
        q = doc.add_paragraph()
        q.add_run("Target: ").bold = True
        q.add_run(target)
        doc.add_paragraph(detail)

    doc.add_heading("2. Re-triage", level=1)
    doc.add_paragraph(
        "A patient whose observations deteriorate is re-triaged upward immediately and "
        "without waiting for a medical review. Re-triage downward requires a documented "
        "reassessment by the responsible consultant, and the original category and the "
        "reason for the change are both retained in the record.")

    doc.add_heading("3. The waiting-time rule", level=1)
    para = doc.add_paragraph()
    run = para.add_run(
        "A patient who has waited beyond the target for their category is escalated to "
        "the nurse in charge, and the breach is recorded. The record of a breach is not "
        "removed when the patient is subsequently seen. Measurement that disappears "
        "once the problem is resolved cannot show whether the problem recurs.")
    run.bold = True

    doc.add_heading("4. Relationship to other policies", level=1)
    doc.add_paragraph(
        "Triage category governs the order of assessment. It does not govern the choice "
        "of treatment, which follows the relevant clinical protocol, nor the choice of "
        "antimicrobial agent, which follows the stewardship policy. A red category does "
        "not itself authorise a restricted agent.")

    path = OUT / "guidelines" / "Emergency_Triage_Guidelines_2026.docx"
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path))
    print(f"  {path.relative_to(ROOT)}")
    return path


# ---------------------------------------------------------------------------
#  4 · The restricted formulary — XLSX, the format a pharmacy actually sends
# ---------------------------------------------------------------------------
def build_restricted_formulary() -> Path:
    wb = Workbook()
    ws = wb.active
    ws.title = "Restricted agents"

    head = Font(bold=True, color="FFFFFF", size=10)
    fill = PatternFill("solid", start_color="B03E02")

    ws["A1"] = "Restricted Antimicrobial Formulary 2026"
    ws["A1"].font = Font(bold=True, size=13)
    ws["A2"] = ("Antimicrobial Stewardship Committee · Effective 1 January 2026. "
                "Every agent listed requires documented sign-off BEFORE the first dose.")
    ws["A2"].font = Font(italic=True, size=9, color="666666")
    ws.merge_cells("A2:F2")

    headers = ["Agent code", "Generic name", "Class", "Sign-off required from",
               "Maximum course without review", "Rationale"]
    for i, h in enumerate(headers, start=1):
        cell = ws.cell(row=4, column=i, value=h)
        cell.font = head
        cell.fill = fill
        cell.alignment = Alignment(vertical="center", wrap_text=True)

    rows = [
        ("MEROPEN-1G", "Meropenem", "Carbapenem", "Infectious Diseases consultant",
         "7 days", "Carbapenem resistance is the single greatest stewardship concern; "
                   "empirical use without sign-off is the main driver."),
        ("VANCO-500", "Vancomycin", "Glycopeptide", "Infectious Diseases consultant",
         "5 days", "Requires trough-level monitoring; nephrotoxicity risk rises sharply "
                   "when combined with loop diuretics."),
        ("COLIST-1MU", "Colistin", "Polymyxin", "Infectious Diseases consultant AND "
                                                "Medical Director",
         "3 days", "Agent of last resort. Reserved for confirmed multi-drug-resistant "
                   "isolates with no alternative."),
        ("NORAD-4", "Noradrenaline", "Vasopressor", "Intensivist",
         "Continuous, reviewed 12-hourly", "Central access mandatory. Not restricted for "
                                           "stewardship but for administration safety."),
    ]
    for r_i, row in enumerate(rows, start=5):
        for c_i, val in enumerate(row, start=1):
            cell = ws.cell(row=r_i, column=c_i, value=val)
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            cell.font = Font(size=9)

    for col, width in zip("ABCDEF", (14, 24, 20, 30, 26, 52)):
        ws.column_dimensions[col].width = width
    for r_i in range(5, 5 + len(rows)):
        ws.row_dimensions[r_i].height = 46

    # A second sheet, because the rule that matters is never on the sheet
    # somebody opens first.
    rules = wb.create_sheet("Standing rules")
    rules["A1"] = "Standing rules of the Antimicrobial Stewardship Committee"
    rules["A1"].font = Font(bold=True, size=12)
    for i, line in enumerate([
        "1. Sign-off is obtained BEFORE the first dose, not retrospectively. A dose given "
        "in anticipation of sign-off is an incident.",
        "2. Suspected sepsis does not waive the sign-off requirement. The sepsis protocol "
        "says so explicitly and this rule restates it.",
        "3. Sign-off is agent-specific and course-specific. It does not carry over to a "
        "second course, a different agent, or a subsequent admission.",
        "4. Where the responsible consultant cannot be reached within the clinical window, "
        "a non-restricted alternative is used and the fact is documented.",
        "5. Any restricted agent continued beyond its maximum course without review is "
        "reported to the Committee irrespective of clinical outcome.",
    ], start=3):
        c = rules.cell(row=i, column=1, value=line)
        c.alignment = Alignment(wrap_text=True, vertical="top")
        c.font = Font(size=9.5)
        rules.row_dimensions[i].height = 34
    rules.column_dimensions["A"].width = 110

    path = OUT / "formulary" / "Restricted_Antimicrobial_Formulary_2026.xlsx"
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(path))
    print(f"  {path.relative_to(ROOT)}")
    return path


def main() -> int:
    print("MedAssist · generating the unstructured corpus\n")
    OUT.mkdir(parents=True, exist_ok=True)
    build_sepsis_protocol()
    build_privacy_notice()
    build_triage_guidelines()
    build_restricted_formulary()

    total = sum(p.stat().st_size for p in OUT.rglob("*") if p.is_file())
    print(f"\n  4 documents · 3 formats · {total / 1024:.0f} KB total")
    print(f"  root for the files connector:\n    {OUT}")
    print("\n  Each carries a rule that shares no distinctive vocabulary with the")
    print("  question it governs. That is what makes constraint completeness")
    print("  provable here rather than merely asserted.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

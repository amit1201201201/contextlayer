"""
Generate the Fortis document corpus — the unstructured half of the demo world.

Run:
    python scripts/seed_fortis_files.py [--out DIR] [--bulk N]

**What makes this corpus worth generating rather than downloading.** Every file
here exists to prove one specific thing about the document pipeline, and the
pipeline can be *wrong in a way that looks right* against ordinary documents:

* ``Fortis_Insurance_Policy_ICICI_Lombard_2026.pdf`` carries a section **4.2
  Exclusions** whose list items are, by construction, far enough into the
  document that a fixed 512-token window cuts *inside* the list. Retrieve one of
  those chunks without its heading and the answer inverts — "dental treatment
  unless arising from accident" reads as coverage rather than exclusion. This is
  the single most important fixture in the corpus.
* The same file carries a **tariff table**, to prove a table survives as one
  chunk rather than being shredded row-wise into nonsense.
* Every page carries a **repeating header and footer**, so furniture removal has
  something to remove. Without this, every chunk in the corpus is polluted with
  "Fortis Healthcare Limited — Strictly Confidential — Page n of m".
* Two insurers state **different room-rent caps**. "Room rent capping" therefore
  cannot be one number in the meaning layer, which is exactly the kind of thing a
  glossary flattens by accident.
* ``scanned/`` holds PDFs rendered **image-only, with no text layer at all**.
  ``pypdf`` extracts the empty string from them. They are the proof that OCR is
  genuinely running rather than quietly doing nothing on files that happened to
  have a text layer anyway.
* ``Scanned_Insurance_Annexure_2026.pdf`` writes dates as ``12/03/1987``. A
  matcher assuming US MM/DD reads 3 December and silently decides this is a
  different person.
* ``unreadable/`` holds a file that cannot be extracted at all — because
  "refused, and here is why" is a behaviour that needs testing too.

Deterministic: the same inputs produce byte-comparable structure, so a test can
assert page counts and passage counts rather than ranges.
"""

from __future__ import annotations

import argparse
import random
import sys
from datetime import date
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont
from reportlab.lib import colors
from reportlab.lib.enums import TA_JUSTIFY
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    KeepTogether,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fortis_fixture import (  # noqa: E402
    CLAIMS,
    DOCTORS,
    INSURERS,
    LAB_RESULTS,
    PATIENTS_BY_KEY,
    POLICY_BY_PATIENT,
    VISITS,
    summary,
)

# The Windows console defaults to cp1252, which cannot encode the typographic
# characters used throughout this file's output. Reconfigure rather than
# degrade the text — and fall back to replacement rather than crash if the
# stream does not support it.
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

DEFAULT_OUT = Path(__file__).resolve().parents[1] / "deploy" / "sources" / "fortis-documents"

CONFIDENTIAL = "Fortis Healthcare Limited — Strictly Private &amp; Confidential"

# Fixed seed: a corpus that changes between runs cannot be asserted against.
RNG = random.Random(20260807)


# ---------------------------------------------------------------------------
#  Shared styling
# ---------------------------------------------------------------------------
def _styles() -> dict[str, ParagraphStyle]:
    base = getSampleStyleSheet()
    return {
        "title": ParagraphStyle(
            "FortisTitle", parent=base["Title"], fontName="Helvetica-Bold",
            fontSize=19, leading=23, spaceAfter=4,
        ),
        "subtitle": ParagraphStyle(
            "FortisSub", parent=base["Normal"], fontName="Helvetica",
            fontSize=10.5, leading=14, textColor=colors.HexColor("#555555"), spaceAfter=16,
        ),
        "h1": ParagraphStyle(
            "FortisH1", parent=base["Heading1"], fontName="Helvetica-Bold",
            fontSize=13.5, leading=17, spaceBefore=16, spaceAfter=7,
            textColor=colors.HexColor("#1a1a1a"),
        ),
        "h2": ParagraphStyle(
            "FortisH2", parent=base["Heading2"], fontName="Helvetica-Bold",
            fontSize=11.5, leading=15, spaceBefore=12, spaceAfter=5,
            textColor=colors.HexColor("#2a2a2a"),
        ),
        "body": ParagraphStyle(
            "FortisBody", parent=base["BodyText"], fontName="Helvetica",
            fontSize=9.8, leading=14.5, alignment=TA_JUSTIFY, spaceAfter=7,
        ),
        "listitem": ParagraphStyle(
            "FortisList", parent=base["BodyText"], fontName="Helvetica",
            fontSize=9.8, leading=14.5, leftIndent=16, spaceAfter=4,
        ),
    }


def _page_furniture(doc_title: str):
    """Header and footer drawn on every page.

    Deliberate: this is the text that pollutes every chunk in a naive pipeline,
    and it is what the furniture-removal stage has to strip.
    """

    def draw(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(colors.HexColor("#7a7a7a"))
        canvas.drawString(20 * mm, A4[1] - 12 * mm, doc_title)
        canvas.drawRightString(A4[0] - 20 * mm, A4[1] - 12 * mm, "Fortis Healthcare Limited")
        canvas.setStrokeColor(colors.HexColor("#dddddd"))
        canvas.line(20 * mm, A4[1] - 14 * mm, A4[0] - 20 * mm, A4[1] - 14 * mm)
        canvas.line(20 * mm, 16 * mm, A4[0] - 20 * mm, 16 * mm)
        canvas.drawString(20 * mm, 11 * mm, "Fortis Healthcare Limited - Strictly Private & Confidential")
        canvas.drawRightString(A4[0] - 20 * mm, 11 * mm, f"Page {canvas.getPageNumber()}")
        canvas.restoreState()

    return draw


def _build_pdf(path: Path, doc_title: str, story: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(
        str(path), pagesize=A4,
        leftMargin=20 * mm, rightMargin=20 * mm, topMargin=22 * mm, bottomMargin=22 * mm,
        title=doc_title, author="Fortis Healthcare Limited",
    )
    furniture = _page_furniture(doc_title)
    doc.build(story, onFirstPage=furniture, onLaterPages=furniture)


# ---------------------------------------------------------------------------
#  1 · The insurance policy — the corpus's most important document
# ---------------------------------------------------------------------------
def build_insurance_policy(out: Path, insurer_idx: int) -> Path:
    ins = INSURERS[insurer_idx]
    s = _styles()
    title = f"Fortis Network Hospital Policy — {ins.name} 2026"
    story: list = [
        Paragraph(title, s["title"]),
        Paragraph(
            f"Master policy wording · {ins.name} · effective 1 January 2026 · "
            f"issued to Fortis Healthcare Limited as a network hospital",
            s["subtitle"],
        ),
        Paragraph("1. Definitions", s["h1"]),
    ]

    definitions = [
        ("Insured Person", "A person named in the policy schedule in respect of whom the premium "
                           "has been received and who is entitled to benefits under this policy."),
        ("Network Hospital", "A hospital that has entered into an agreement with the insurer to "
                             "provide cashless treatment to insured persons at agreed tariffs."),
        ("Hospitalisation", "Admission to a hospital for a minimum period of twenty-four (24) "
                            "consecutive hours, except for day-care procedures listed in Annexure II."),
        ("Sum Insured", "The maximum amount of cover available to an insured person during the "
                        "policy year, as stated in the policy schedule."),
        ("Pre-Existing Disease", "Any condition, ailment, injury or disease diagnosed by a "
                                 "physician within forty-eight (48) months prior to the first policy "
                                 "issued by the insurer."),
        ("Claim", "A demand made by or on behalf of an insured person for payment of benefits "
                  "under this policy in respect of an admissible event."),
    ]
    for term, meaning in definitions:
        story.append(Paragraph(f"<b>{term}.</b> {meaning}", s["body"]))

    story += [
        Paragraph("2. Scope of Cover", s["h1"]),
        Paragraph(
            "Subject to the terms, conditions and exclusions of this policy, the insurer shall "
            "indemnify the medical expenses necessarily and reasonably incurred by an insured "
            "person towards treatment taken at a network hospital during the policy period, up to "
            "the sum insured stated in the schedule.",
            s["body"],
        ),
        Paragraph("2.1 In-patient treatment", s["h2"]),
        Paragraph(
            "Room rent, boarding and nursing charges; intensive care unit charges; fees of the "
            "attending physician, surgeon, anaesthetist and specialists; the cost of anaesthesia, "
            "blood, oxygen, operation theatre, surgical appliances, medicines, drugs, diagnostic "
            "materials, X-ray, dialysis, chemotherapy, radiotherapy, pacemaker, prosthesis and "
            "other similar expenses.",
            s["body"],
        ),
        Paragraph("2.2 Pre- and post-hospitalisation", s["h2"]),
        Paragraph(
            "Medical expenses incurred during the thirty (30) days immediately before the date of "
            "admission and the sixty (60) days immediately after the date of discharge, provided "
            "such expenses relate to the same condition for which hospitalisation was necessary.",
            s["body"],
        ),
        Paragraph("2.3 Day-care procedures", s["h2"]),
        Paragraph(
            "Procedures listed in Annexure II which require less than twenty-four hours of "
            "hospitalisation on account of technological advancement are payable, provided they "
            "are carried out under general or local anaesthesia in a hospital.",
            s["body"],
        ),
        Paragraph("3. Limits and Sub-Limits", s["h1"]),
        Paragraph(
            f"Room rent is capped at {ins.room_rent_cap_pct:g}% of the sum insured per day. Where "
            "an insured person occupies accommodation at a rate exceeding this limit, all "
            "associated charges shall be proportionately reduced in the same ratio, including the "
            "attending physician's fees and investigation charges.",
            s["body"],
        ),
        Paragraph(
            "This proportionate deduction is applied before any co-payment and before the "
            "application of the deductible, and it is not waived by the treating hospital being a "
            "network hospital.",
            s["body"],
        ),
    ]

    # ---- The tariff table. One chunk, or it is meaningless. ----------------
    tariff_rows = [
        ["Category", "Room type", "Cap per day (INR)", "ICU cap per day (INR)"],
        ["A", "General ward", "3,500", "12,000"],
        ["B", "Twin sharing", "6,000", "18,000"],
        ["C", "Single private", "9,500", "25,000"],
        ["D", "Deluxe / suite", "15,000", "38,000"],
    ]
    table = Table(tariff_rows, colWidths=[28 * mm, 48 * mm, 44 * mm, 44 * mm], hAlign="LEFT")
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#efefef")),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#bbbbbb")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (2, 1), (-1, -1), "RIGHT"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
    ]))
    story += [
        Paragraph("3.1 Room category tariff", s["h2"]),
        Paragraph("The following caps apply to accommodation at Fortis network hospitals:", s["body"]),
        # KeepTogether so the table cannot straddle a page — a table split across
        # a page break is the other way tables get destroyed.
        KeepTogether([table]),
        Spacer(1, 8),
        Paragraph(
            "Where the room category occupied is not listed above, the cap applicable to the "
            "nearest lower category shall apply.",
            s["body"],
        ),
        Paragraph("4. Conditions and Exclusions", s["h1"]),
        Paragraph("4.1 General conditions", s["h2"]),
        Paragraph(
            "The insured person shall notify the insurer within twenty-four (24) hours of an "
            "emergency admission and at least forty-eight (48) hours before a planned admission. "
            "Failure to notify does not by itself invalidate an otherwise admissible claim, but "
            "the insurer reserves the right to seek further documentation.",
            s["body"],
        ),
        Paragraph(
            "All claims must be submitted within thirty (30) days of discharge, accompanied by the "
            "discharge summary, the final bill with itemised break-up, investigation reports and "
            "the treating physician's certificate.",
            s["body"],
        ),
    ]

    # ---- 4.2 Exclusions — THE fixture ---------------------------------------
    #
    # Deliberately placed deep in the document and written as a lead-in line
    # followed by lettered items. A fixed-size window lands inside the list, and
    # the chunk that carries item (b) then contains no clue that it is an
    # exclusion. Structure-first chunking must keep "4.2 Exclusions" attached to
    # every one of these items.
    story += [
        Paragraph("4.2 Exclusions", s["h2"]),
        Paragraph(
            "The insurer shall not be liable to make any payment under this policy in respect of "
            "any expenses whatsoever incurred by an insured person in connection with or in "
            "respect of the following. The following are <b>not covered</b>:",
            s["body"],
        ),
    ]
    exclusions = [
        ("a", "Cosmetic or aesthetic treatment of any description, including but not limited to "
              "cosmetic surgery, unless required as part of medically necessary reconstruction "
              "following an accident or a burn."),
        ("b", "Dental treatment or surgery of any kind, unless requiring hospitalisation and "
              "arising from an accident."),
        ("c", "Any pre-existing disease, until forty-eight (48) months of continuous coverage "
              "have elapsed since the inception of the first policy."),
        ("d", "Expenses arising from or traceable to pregnancy, childbirth, miscarriage, abortion "
              "or their consequences, other than ectopic pregnancy."),
        ("e", "Treatment of obesity or weight-control programmes, including bariatric surgery "
              "performed for cosmetic rather than metabolic indications."),
        ("f", "Vaccination or inoculation, except post-bite treatment following an animal bite."),
        ("g", "Expenses relating to spectacles, contact lenses and hearing aids, and the routine "
              "eye or ear examinations required to prescribe them."),
        ("h", "Any treatment received outside India, unless a specific overseas endorsement has "
              "been issued and the additional premium has been received."),
        ("i", "Treatment arising from participation in hazardous or adventure sports in a "
              "professional or semi-professional capacity."),
        ("j", "Self-inflicted injury, or injury arising from the use of intoxicating substances "
              "not prescribed by a registered medical practitioner."),
    ]
    for letter, text in exclusions:
        story.append(Paragraph(f"({letter})&nbsp;&nbsp;{text}", s["listitem"]))

    story += [
        Spacer(1, 6),
        Paragraph(
            "For the avoidance of doubt, an exclusion listed above applies irrespective of whether "
            "the treatment was medically advised, and irrespective of the hospital at which it was "
            "undertaken.",
            s["body"],
        ),
        Paragraph("5. Claims Procedure", s["h1"]),
        Paragraph(
            "Cashless treatment at a network hospital requires pre-authorisation. The hospital "
            "submits the pre-authorisation request with the treating physician's clinical notes "
            "and the estimated cost of treatment. The insurer shall respond within four (4) hours "
            "of a complete request for a planned admission and within one (1) hour for an "
            "emergency.",
            s["body"],
        ),
        Paragraph(
            "Where a claim is queried, the insurer shall state the specific document or "
            "clarification sought. A claim shall not be rejected solely on the ground that a "
            "queried document was received after the thirty-day submission window, provided the "
            "original claim was submitted within it.",
            s["body"],
        ),
        Paragraph("5.1 Repudiation", s["h2"]),
        Paragraph(
            "Any repudiation of a claim shall be communicated in writing, stating the specific "
            "clause of this policy relied upon. A repudiation that does not identify a clause is "
            "not effective.",
            s["body"],
        ),
        Paragraph("6. Grievance Redressal", s["h1"]),
        Paragraph(
            f"An insured person dissatisfied with a decision may write to the grievance officer of "
            f"{ins.name}. If the grievance is not resolved within fifteen (15) days, the insured "
            "person may approach the Insurance Ombudsman appointed under the Insurance Ombudsman "
            "Rules, 2017.",
            s["body"],
        ),
    ]

    path = out / "policies" / f"Fortis_Insurance_Policy_{ins.name.replace(' ', '_')}_2026.pdf"
    _build_pdf(path, title, story)
    return path


# ---------------------------------------------------------------------------
#  2 · Privacy policy
# ---------------------------------------------------------------------------
def build_privacy_policy(out: Path) -> Path:
    s = _styles()
    title = "Fortis Patient Data Privacy and Consent Policy"
    story = [
        Paragraph(title, s["title"]),
        Paragraph("Version 3.1 · approved by the Board Risk Committee, 14 January 2026", s["subtitle"]),
        Paragraph("1. Purpose", s["h1"]),
        Paragraph(
            "This policy states how Fortis Healthcare Limited collects, uses, stores, discloses "
            "and disposes of patient information, and the rights of a patient in respect of that "
            "information. It applies to every Fortis facility, to every employee and to every "
            "contractor with access to patient information.",
            s["body"],
        ),
        Paragraph("2. Protected Health Information", s["h1"]),
        Paragraph(
            "Protected Health Information (PHI) means any information relating to an identified or "
            "identifiable patient, including name, contact details, medical record number, "
            "government identifiers, clinical observations, diagnoses, prescriptions, images, and "
            "any billing information linked to them.",
            s["body"],
        ),
        Paragraph(
            "A medical record number alone constitutes PHI. It is not a de-identified token, "
            "because it resolves to a patient in a single lookup.",
            s["body"],
        ),
        Paragraph("3. Consent", s["h1"]),
        Paragraph(
            "Treatment consent is separate from consent to secondary use. A patient who consents "
            "to treatment has not thereby consented to their information being used for research, "
            "for service improvement, or for training a model. Secondary use requires a separate, "
            "specific and revocable consent, recorded against the patient record with a timestamp "
            "and the identity of the person who obtained it.",
            s["body"],
        ),
        Paragraph("4. Minimum Necessary", s["h1"]),
        Paragraph(
            "Access to PHI shall be limited to the minimum necessary to accomplish the purpose. A "
            "clinician has access to the records of patients under their care, not to the record "
            "of every patient in the facility. Administrative staff have access to the fields "
            "required for the transaction they are performing.",
            s["body"],
        ),
        Paragraph("5. Retention and Disposal", s["h1"]),
        Paragraph(
            "In-patient records are retained for eight (8) years from the date of discharge. "
            "Records relating to a minor are retained until three (3) years after the patient "
            "attains majority, or eight years from discharge, whichever is later. Medico-legal "
            "case records are retained indefinitely.",
            s["body"],
        ),
        Paragraph("6. Disclosure", s["h1"]),
        Paragraph(
            "PHI shall not be disclosed to an insurer beyond what is necessary to adjudicate the "
            "specific claim in question. A request for the complete medical history of a patient in "
            "support of a claim for an unrelated condition shall be declined, and the decline "
            "recorded.",
            s["body"],
        ),
    ]
    path = out / "policies" / "Fortis_Patient_Data_Privacy_Policy_v3.1.pdf"
    _build_pdf(path, title, story)
    return path


# ---------------------------------------------------------------------------
#  3 · Scanned PDFs — image only, no text layer
# ---------------------------------------------------------------------------
def _font(size: int) -> ImageFont.FreeTypeFont:
    """A real TTF, or the bitmap default.

    The default font is tiny and OCRs poorly, so we say so loudly rather than
    silently producing a corpus that makes OCR look worse than it is.
    """
    for candidate in (
        r"C:\Windows\Fonts\arial.ttf",
        r"C:\Windows\Fonts\calibri.ttf",
        r"C:\Windows\Fonts\segoeui.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ):
        if Path(candidate).exists():
            try:
                return ImageFont.truetype(candidate, size)
            except OSError:
                continue
    print("  ! no TTF found — scanned pages will use the bitmap default and OCR poorly")
    return ImageFont.load_default()


def _render_scan_page(lines: list[tuple[str, int, bool]], *, page_no: int, total: int) -> Image.Image:
    """One page of a 'scan': text drawn to a bitmap, then degraded.

    The degradation is deliberate but mild — a slight rotation, a little noise
    and a soft blur, which is what a real office scanner produces. The aim is to
    prove OCR runs, not to defeat it: a page nothing can read would test nothing.
    """
    W, H = 1654, 2339  # A4 at 200 dpi
    img = Image.new("L", (W, H), 252)
    draw = ImageDraw.Draw(img)

    y = 150
    for text, size, bold in lines:
        f = _font(size)
        if not text:
            y += int(size * 0.9)
            continue
        draw.text((150, y), text, font=f, fill=25 if bold else 55)
        if bold:
            # Fake a bold weight by over-drawing one pixel across.
            draw.text((151, y), text, font=f, fill=25)
        y += int(size * 1.55)

    draw.text((150, H - 150), f"Page {page_no} of {total}", font=_font(26), fill=110)

    # ---- make it look scanned ------------------------------------------------
    img = img.rotate(RNG.uniform(-0.5, 0.5), resample=Image.BICUBIC, fillcolor=252)
    noise = Image.effect_noise((W, H), 14).convert("L")
    img = Image.blend(img, noise, 0.055)
    img = img.filter(ImageFilter.GaussianBlur(0.4))
    return img.convert("RGB")


def _save_image_pdf(path: Path, pages: list[Image.Image]) -> None:
    """Write an image-only PDF.

    Pillow's PDF writer embeds each page as a raster image and emits **no text
    operators at all**. That is the property the whole fixture depends on: a text
    extractor gets the empty string, so OCR is the only way in.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    first, rest = pages[0], pages[1:]
    first.save(path, "PDF", resolution=200.0, save_all=True, append_images=rest)


def build_scanned_consent(out: Path) -> Path:
    p = PATIENTS_BY_KEY["rahul"]
    pol = POLICY_BY_PATIENT["rahul"]
    page1 = _render_scan_page(
        [
            ("FORTIS HEALTHCARE LIMITED", 44, True),
            ("Fortis Gurugram - Sector 44, Haryana", 28, False),
            ("", 20, False),
            ("CONSENT FOR TREATMENT AND DISCLOSURE", 36, True),
            ("", 20, False),
            (f"Patient Name : {p.name_on_policy}", 30, False),
            (f"MRN          : {p.mrn}", 30, False),
            (f"Date of Birth: {p.dob_on_policy}", 30, False),
            (f"Policy Number: {pol.policy_no}", 30, False),
            ("", 16, False),
            ("I confirm that the nature of the proposed procedure, its", 28, False),
            ("risks and the available alternatives have been explained", 28, False),
            ("to me in a language I understand.", 28, False),
            ("", 16, False),
            ("I consent to the disclosure of the clinical information", 28, False),
            ("necessary to adjudicate my insurance claim, and to that", 28, False),
            ("information only.", 28, False),
            ("", 16, False),
            ("I DO NOT consent to the use of my records for research", 28, True),
            ("or for service improvement.", 28, True),
            ("", 24, False),
            ("Signature : ______________________", 30, False),
            ("Date      : 24/02/2026", 30, False),
            ("Witness   : Dr Sanjay Bose (DMC-38119)", 30, False),
        ],
        page_no=1, total=2,
    )
    page2 = _render_scan_page(
        [
            ("ANNEXURE - PROCEDURE DETAIL", 36, True),
            ("", 20, False),
            ("Admitting Consultant : Dr Sanjay Bose", 28, False),
            ("Department           : Neurology", 28, False),
            ("Planned Procedure    : Craniotomy, supratentorial", 28, False),
            ("Estimated Stay       : 6 days", 28, False),
            ("Estimated Cost       : INR 4,80,000", 28, False),
            ("", 20, False),
            ("Pre-authorisation requested on 24/02/2026 at 09:14.", 28, False),
            ("Insurer response awaited at the time of admission.", 28, False),
            ("", 20, False),
            ("Room category booked : C (Single private)", 28, False),
            ("Room rent cap applied: 1% of sum insured per day", 28, False),
        ],
        page_no=2, total=2,
    )
    path = out / "policies" / "scanned" / "Scanned_Consent_Form_MRN-2019-000145.pdf"
    _save_image_pdf(path, [page1, page2])
    return path


def build_scanned_annexure(out: Path) -> Path:
    """The date-format trap, on paper.

    Every date here is DD/MM/YYYY. A resolver that assumes MM/DD reads Rahul's
    birth date as 3 December 1987 and concludes the person on this document is
    not the person in the CRM — confidently, and with no error anywhere.
    """
    rows: list[tuple[str, int, bool]] = [
        ("ICICI LOMBARD GENERAL INSURANCE", 40, True),
        ("NETWORK HOSPITAL ANNEXURE - 2026", 32, True),
        ("", 20, False),
        ("Insured persons covered under the Fortis corporate", 26, False),
        ("master policy for the year 2026. All dates DD/MM/YYYY.", 26, False),
        ("", 20, False),
    ]
    for key in ("rahul", "vikram_b", "priya"):
        p = PATIENTS_BY_KEY[key]
        pol = POLICY_BY_PATIENT.get(key)
        if pol is None:
            continue
        rows += [
            (f"Policy Holder : {p.name_on_policy}", 28, True),
            (f"  Policy No   : {pol.policy_no}", 26, False),
            (f"  Date of Birth: {p.dob_on_policy}", 26, False),
            (f"  Sum Insured : INR {pol.sum_insured:,}", 26, False),
            (f"  Valid       : {pol.valid_from.strftime('%d/%m/%Y')} to {pol.valid_to.strftime('%d/%m/%Y')}", 26, False),
            ("", 14, False),
        ]
    page1 = _render_scan_page(rows, page_no=1, total=2)
    page2 = _render_scan_page(
        [
            ("ROOM RENT AND SUB-LIMITS", 34, True),
            ("", 20, False),
            ("Room rent is capped at 1% of sum insured per day.", 28, False),
            ("Proportionate deduction applies to all associated", 28, False),
            ("charges where the cap is exceeded.", 28, False),
            ("", 20, False),
            ("ICU charges capped at 2% of sum insured per day.", 28, False),
            ("", 20, False),
            ("This annexure supersedes the annexure dated", 28, False),
            ("01/04/2025 in its entirety.", 28, False),
        ],
        page_no=2, total=2,
    )
    path = out / "policies" / "scanned" / "Scanned_Insurance_Annexure_2026.pdf"
    _save_image_pdf(path, [page1, page2])
    return path


# ---------------------------------------------------------------------------
#  4 · Clinical DOCX
# ---------------------------------------------------------------------------
def build_discharge_summary(out: Path) -> Path:
    from docx import Document
    from docx.shared import Pt

    p = PATIENTS_BY_KEY["rahul"]
    doc = Document()
    doc.add_heading("Fortis Gurugram — Discharge Summary", level=0)

    meta = doc.add_paragraph()
    meta.add_run("Strictly Private & Confidential").italic = True

    t = doc.add_table(rows=0, cols=2)
    t.style = "Light Grid Accent 1"
    for k, v in [
        ("Patient", p.full_name),
        ("MRN", p.mrn),
        ("Hospital ID", p.his_id),
        ("Date of Birth", p.dob.strftime("%d %B %Y")),
        ("Admitted", "24 February 2026"),
        ("Discharged", "2 March 2026"),
        ("Consultant", "Dr Sanjay Bose, Neurology"),
        ("Length of Stay", "6 days"),
    ]:
        row = t.add_row().cells
        row[0].text = k
        row[1].text = v

    doc.add_heading("Presenting Complaint", level=1)
    doc.add_paragraph(
        "A 38-year-old gentleman presented with a three-month history of progressively worsening "
        "early-morning headache, associated with nausea and two episodes of transient visual "
        "obscuration. No history of seizure, fever or trauma."
    )

    doc.add_heading("Investigations", level=1)
    doc.add_paragraph(
        "MRI brain with contrast, performed 11 February 2026, demonstrated a well-circumscribed "
        "extra-axial supratentorial lesion measuring 3.4 × 2.9 cm in the right frontal convexity, "
        "with homogeneous post-contrast enhancement and a dural tail. Appearances are those of a "
        "benign meningioma. No midline shift. Haemoglobin 13.8 g/dL, coagulation profile normal."
    )

    doc.add_heading("Procedure", level=1)
    doc.add_paragraph(
        "Right frontal craniotomy and excision of the lesion was performed on 25 February 2026 "
        "under general anaesthesia. Simpson Grade II resection achieved. Estimated blood loss "
        "250 mL. No intra-operative complication."
    )

    doc.add_heading("Course in Hospital", level=1)
    doc.add_paragraph(
        "The post-operative period was uneventful. The patient was extubated on the table and "
        "observed in the neuro ICU for 24 hours before being shifted to the ward. Histopathology "
        "confirmed a WHO Grade I meningioma. Sutures were removed on day six and the patient was "
        "discharged ambulant and oriented."
    )

    doc.add_heading("Discharge Medication", level=1)
    for line in [
        "Levetiracetam 500 mg twice daily for 3 months",
        "Paracetamol 650 mg as required for headache, maximum 3 g in 24 hours",
        "Pantoprazole 40 mg once daily before breakfast for 2 weeks",
    ]:
        doc.add_paragraph(line, style="List Bullet")

    doc.add_heading("Follow-Up", level=1)
    doc.add_paragraph(
        "Review in the neurosurgery out-patient clinic in two weeks with the histopathology "
        "report. MRI brain at six months. The patient has been advised to report immediately in "
        "the event of new-onset seizure, worsening headache or any focal neurological deficit."
    )

    doc.add_heading("Billing Note", level=1)
    doc.add_paragraph(
        "Total billed INR 4,80,000 against policy ICL-2026-004417. Pre-authorisation was requested "
        "on 24 February 2026 and the claim remains pending with the insurer at the time of "
        "discharge. Room category C occupied throughout; the 1% room rent cap applies."
    )

    for para in doc.paragraphs:
        for run in para.runs:
            if run.font.size is None:
                run.font.size = Pt(10.5)

    path = out / "clinical" / f"Discharge_Summary_{p.his_id}.docx"
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path))
    return path


def build_clinical_protocol(out: Path) -> Path:
    """Carries the high-risk rule in prose.

    Phase 9 has to turn this paragraph into an executable rule, and Phase 4 has
    to propose it as a Business Rule concept. Having the rule stated in a
    document rather than handed to the system as structure is the whole point.
    """
    from docx import Document

    doc = Document()
    doc.add_heading("Clinical Protocol — Diabetes Risk Stratification", level=0)
    doc.add_paragraph("Fortis Healthcare Limited · Department of Internal Medicine · Version 2.4")

    doc.add_heading("1. Scope", level=1)
    doc.add_paragraph(
        "This protocol applies to every adult patient with a recorded diagnosis of Type 1 or "
        "Type 2 diabetes mellitus presenting at any Fortis facility, whether as an out-patient or "
        "on admission."
    )

    doc.add_heading("2. Risk Stratification", level=1)
    doc.add_paragraph(
        "A patient shall be classified as HIGH RISK where the patient is aged over 60 years, "
        "carries a diagnosis of diabetes mellitus, and has a fasting blood sugar reading above "
        "220 mg/dL recorded within the preceding 30 days. All three conditions must hold "
        "simultaneously; any one alone is insufficient."
    )
    doc.add_paragraph(
        "A patient classified as HIGH RISK requires endocrinology review within 24 hours of "
        "classification, and the attending physician must be notified in the same period."
    )

    doc.add_heading("3. Escalation", level=1)
    doc.add_paragraph(
        "Where a HIGH RISK classification coincides with a planned surgical procedure, the "
        "procedure shall not proceed without written anaesthetic clearance. Where it coincides "
        "with a pending insurance pre-authorisation, the case manager shall initiate the "
        "pre-authorisation immediately rather than await the scheduled review."
    )

    doc.add_heading("4. Exclusions from this Protocol", level=1)
    doc.add_paragraph(
        "Gestational diabetes is managed under the obstetric protocol and is out of scope here. "
        "Patients under palliative care are excluded from automatic escalation, though the "
        "classification is still recorded."
    )

    path = out / "clinical" / "Clinical_Protocol_Diabetes_Risk_Stratification_v2.4.docx"
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path))
    return path


# ---------------------------------------------------------------------------
#  5 · Finance XLSX
# ---------------------------------------------------------------------------
def build_tariff_workbook(out: Path) -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    head_fill = PatternFill("solid", fgColor="EFEFEF")
    head_font = Font(bold=True)

    ws = wb.active
    ws.title = "Room Tariff"
    ws.append(["Category", "Room Type", "Hospital", "Rate per Day (INR)", "ICU Rate (INR)"])
    for cat, room, rate, icu in [
        ("A", "General ward", 3500, 12000),
        ("B", "Twin sharing", 6000, 18000),
        ("C", "Single private", 9500, 25000),
        ("D", "Deluxe / suite", 15000, 38000),
    ]:
        for _, hosp_name, _addr in __import__("fortis_fixture").HOSPITALS:
            factor = {"Fortis Gurugram": 1.0, "Fortis Mumbai": 1.12, "Fortis Bengaluru": 0.94}[hosp_name]
            ws.append([cat, room, hosp_name, int(rate * factor), int(icu * factor)])

    ws2 = wb.create_sheet("Procedure Tariff")
    ws2.append(["Procedure Code", "Procedure", "Department", "Package (INR)", "Day Care"])
    for code, name, dept, pkg, daycare in [
        ("PROC-0101", "Craniotomy, supratentorial", "Neurology", 480000, "No"),
        ("PROC-0142", "MRI brain with contrast", "Radiology", 18000, "Yes"),
        ("PROC-0207", "Appendicectomy, laparoscopic", "Surgery", 118000, "No"),
        ("PROC-0311", "Coronary angiography", "Cardiology", 42000, "Yes"),
        ("PROC-0355", "MRI lumbar spine", "Radiology", 16500, "Yes"),
        ("PROC-0402", "Chemotherapy cycle, day care", "Oncology", 62000, "Yes"),
        ("PROC-0470", "HbA1c and fasting profile", "Internal Medicine", 1800, "Yes"),
    ]:
        ws2.append([code, name, dept, pkg, daycare])

    ws3 = wb.create_sheet("Insurer Sub-Limits")
    ws3.append(["Insurer", "Room Rent Cap (% of SI per day)", "Pre-existing Wait (months)"])
    for ins in INSURERS:
        ws3.append([ins.name, ins.room_rent_cap_pct, ins.pre_existing_wait_months])

    for sheet in (ws, ws2, ws3):
        for cell in sheet[1]:
            cell.fill = head_fill
            cell.font = head_font
            cell.alignment = Alignment(horizontal="left")
        for column_cells in sheet.columns:
            width = max(len(str(c.value or "")) for c in column_cells) + 3
            sheet.column_dimensions[column_cells[0].column_letter].width = min(width, 42)

    path = out / "finance" / "Tariff_Master_2026.xlsx"
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(path))
    return path


def build_claims_register(out: Path) -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "Claims Q1 2026"
    ws.append([
        "Claim ID", "Policy Holder", "MRN", "Policy Number", "Visit",
        "Amount Claimed", "Amount Settled", "Status", "Raised On",
    ])
    for c in CLAIMS:
        p = PATIENTS_BY_KEY[c.patient_key]
        ws.append([
            c.claim_id,
            # Deliberately the POLICY spelling, not the HIS spelling — the
            # register is keyed off insurer paperwork, which is where the
            # name drift enters the estate.
            p.name_on_policy,
            p.mrn,
            c.policy_no,
            c.visit_id,
            c.amount_claimed,
            c.amount_settled if c.amount_settled is not None else "",
            c.status,
            c.raised_on.strftime("%d/%m/%Y"),
        ])
    for cell in ws[1]:
        cell.fill = PatternFill("solid", fgColor="EFEFEF")
        cell.font = Font(bold=True)
    for column_cells in ws.columns:
        width = max(len(str(c.value or "")) for c in column_cells) + 3
        ws.column_dimensions[column_cells[0].column_letter].width = min(width, 40)

    path = out / "finance" / "Claims_Register_Q1_2026.xlsx"
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(path))
    return path


# ---------------------------------------------------------------------------
#  6 · Board PPTX
# ---------------------------------------------------------------------------
def build_board_deck(out: Path) -> Path:
    from pptx import Presentation
    from pptx.util import Inches, Pt

    prs = Presentation()
    blank = prs.slide_layouts[6]
    title_layout = prs.slide_layouts[0]
    bullet_layout = prs.slide_layouts[1]

    s0 = prs.slides.add_slide(title_layout)
    s0.shapes.title.text = "Quality Review — Q1 2026"
    s0.placeholders[1].text = "Fortis Healthcare Limited · Board Risk Committee · Confidential"

    def bullets(title: str, lines: list[str]) -> None:
        s = prs.slides.add_slide(bullet_layout)
        s.shapes.title.text = title
        tf = s.placeholders[1].text_frame
        tf.text = lines[0]
        for line in lines[1:]:
            p = tf.add_paragraph()
            p.text = line
            p.level = 0
        for para in tf.paragraphs:
            for run in para.runs:
                run.font.size = Pt(16)

    bullets("Headline Indicators", [
        "Average length of stay 4.2 days, against a target of 4.0",
        "Readmission within 30 days 6.8%, improving from 7.4% in Q4",
        "ICU occupancy 78% across the network, 91% at Gurugram",
        "Claims pending beyond 30 days: 3 of 7 open claims",
    ])
    bullets("Claims and Revenue Cycle", [
        "Total claimed in Q1: INR 22.5 lakh across 7 claims",
        "One claim repudiated — CLM-700203, appendicectomy, cited as pre-existing",
        "One claim queried — CLM-700299, oncology, INR 12.4 lakh, awaiting histopathology",
        "Room rent proportionate deduction remains the largest single cause of shortfall",
    ])
    bullets("Risk Register — Open Items", [
        "Patient identity is not reconciled across HIS, CRM and the clinical system",
        "The same patient appears under four identifiers with no golden record",
        "Consent for secondary use is captured on paper and not in any system of record",
        "Diabetes risk stratification is documented but not enforced by any system",
    ])

    s4 = prs.slides.add_slide(blank)
    tb = s4.shapes.add_textbox(Inches(0.8), Inches(1.2), Inches(8.4), Inches(4))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.text = "Recommendation"
    for line in [
        "Establish a single patient identity across all source systems before any further "
        "analytics investment.",
        "Until that exists, every downstream number is a per-system number presented as a "
        "network number.",
    ]:
        p = tf.add_paragraph()
        p.text = line
        p.font.size = Pt(15)

    path = out / "board" / "Fortis_Quality_Review_Q1_2026.pptx"
    path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(path))
    return path


# ---------------------------------------------------------------------------
#  7 · Doctor notes, and one file that cannot be read
# ---------------------------------------------------------------------------
def build_notes(out: Path) -> list[Path]:
    made: list[Path] = []
    notes_dir = out / "notes"
    notes_dir.mkdir(parents=True, exist_ok=True)

    for visit in VISITS[:6]:
        p = PATIENTS_BY_KEY[visit.patient_key]
        doc = next(d for d in DOCTORS if d.doctor_id == visit.doctor_id)
        labs = [l for l in LAB_RESULTS if l.visit_id == visit.visit_id]
        lines = [
            f"FORTIS {visit.hospital_id} — CLINICAL NOTE",
            f"Visit      : {visit.visit_id}",
            f"Patient    : {p.full_name} ({p.mrn})",
            f"Date       : {visit.visit_date.strftime('%d %B %Y')}",
            f"Consultant : {doc.full_name}, {doc.specialisation}",
            f"Department : {visit.department}",
            "",
            f"Impression : {visit.diagnosis_text} ({visit.diagnosis_code})",
        ]
        if labs:
            lines.append("")
            lines.append("Investigations:")
            for l in labs:
                flag = "  *ABNORMAL*" if l.reference_range and _is_abnormal(l) else ""
                lines.append(f"  - {l.test_name}: {l.value} {l.unit} (ref {l.reference_range}){flag}")
        if visit.is_admission:
            lines += ["", f"Admitted for {visit.length_of_stay_days} days."]
        lines += ["", "Plan: as per departmental protocol. Review as scheduled.", ""]

        path = notes_dir / f"Note_{visit.visit_id}.txt"
        path.write_text("\n".join(lines), encoding="utf-8")
        made.append(path)

    # ---- A file that cannot be extracted -----------------------------------
    #
    # Bytes that claim to be a PDF and are not. The pipeline must refuse it with
    # a stated reason and record it as a draft concept saying so — never fail the
    # whole batch, and never pretend it succeeded.
    broken = out / "unreadable" / "Scanned_Referral_corrupt.pdf"
    broken.parent.mkdir(parents=True, exist_ok=True)
    broken.write_bytes(b"%PDF-1.4\n" + bytes(RNG.getrandbits(8) for _ in range(4096)))
    made.append(broken)

    return made


def _is_abnormal(lab) -> bool:
    rng = lab.reference_range.replace("<", "").replace(">", "")
    try:
        if "-" in rng:
            lo, hi = (float(x) for x in rng.split("-"))
            return not (lo <= lab.value <= hi)
        return lab.value > float(rng)
    except ValueError:
        return False


# ---------------------------------------------------------------------------
#  Bulk generation, for scale testing only
# ---------------------------------------------------------------------------
def build_bulk(out: Path, n: int) -> int:
    """Clone the policy shape N times with varying length.

    Explicitly NOT the same thing as the core corpus. These exist to answer
    "does ingest survive 20,000 files", not "is the extraction correct" — and the
    directory is named so nobody confuses the two.
    """
    bulk = out / "bulk"
    bulk.mkdir(parents=True, exist_ok=True)
    s = _styles()
    made = 0
    for i in range(n):
        pages = RNG.choice([1, 1, 2, 3, 6, 12])
        story = [Paragraph(f"Fortis Operational Circular {i + 1:05d}", s["title"])]
        for pg in range(pages):
            story.append(Paragraph(f"Section {pg + 1}", s["h1"]))
            for _ in range(RNG.randint(3, 7)):
                story.append(Paragraph(
                    "This circular records an operational instruction issued to network facilities "
                    "and is retained for audit. It restates existing policy and creates no new "
                    "obligation. Facilities should file it against the current operations manual.",
                    s["body"],
                ))
            if pg < pages - 1:
                story.append(PageBreak())
        _build_pdf(bulk / f"Circular_{i + 1:05d}.pdf", f"Circular {i + 1:05d}", story)
        made += 1
        if made % 250 == 0:
            print(f"    … {made}/{n}")
    return made


# ---------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description="Generate the Fortis document corpus.")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--bulk", type=int, default=0,
                    help="also generate N filler PDFs under bulk/ for scale testing")
    args = ap.parse_args()

    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    print(f"Fortis corpus → {out}")
    print(f"  world: {summary()}")
    print()

    made: list[Path] = []
    print("  policies (digital)")
    made.append(build_insurance_policy(out, 0))
    made.append(build_insurance_policy(out, 1))
    made.append(build_privacy_policy(out))
    print("  policies (scanned — no text layer)")
    made.append(build_scanned_consent(out))
    made.append(build_scanned_annexure(out))
    print("  clinical")
    made.append(build_discharge_summary(out))
    made.append(build_clinical_protocol(out))
    print("  finance")
    made.append(build_tariff_workbook(out))
    made.append(build_claims_register(out))
    print("  board")
    made.append(build_board_deck(out))
    print("  notes + unreadable")
    made.extend(build_notes(out))

    if args.bulk:
        print(f"  bulk ({args.bulk} filler PDFs)")
        build_bulk(out, args.bulk)

    print()
    total_bytes = 0
    by_ext: dict[str, int] = {}
    for f in out.rglob("*"):
        if f.is_file():
            total_bytes += f.stat().st_size
            by_ext[f.suffix.lower()] = by_ext.get(f.suffix.lower(), 0) + 1
    print(f"  {sum(by_ext.values())} files, {total_bytes / 1024 / 1024:.1f} MB")
    for ext, n in sorted(by_ext.items()):
        print(f"    {ext or '(none)':8} {n}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

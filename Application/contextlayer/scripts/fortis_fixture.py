"""
The Fortis world — one definition, read by every seeder.

**Why this file exists.** The point of the Patients-360 demo is that four systems
each know something about the same patient and none of them agrees on how to name
them. That is only a real demonstration if the disagreement is *authored in one
place* — otherwise the file seeder and the database seeder drift, the identities
stop colliding, and entity resolution has nothing to resolve while appearing to
work perfectly.

So the collisions below are deliberate, and each one is a real-world failure mode
somebody has actually been paged for:

* **Different keys for the same person.** ``PAT-000145`` in the HIS,
  ``CLI-88213`` in the CRM, a UUID in OpenMRS, and a bare name on a scanned PDF.
* **Name drift.** ``Rahul Sharma`` · ``Rahul S.`` · ``SHARMA, RAHUL`` ·
  ``R. Sharma``. All four appear in the corpus.
* **The date trap.** The insurance annexure writes ``12/03/1987`` in DD/MM, the
  CRM stores ``1987-03-12``. Same day. A naive matcher reading the first as
  US-style MM/DD gets 3 December and decides these are two different people —
  silently, and with high confidence.
* **A genuine near-miss.** Two *different* patients share a surname, a city and a
  birth year. They must NOT be merged, and the resolver has to be capable of
  saying so — a demo where everything merges cleanly proves nothing.
* **A contradiction across systems.** One patient's phone number differs between
  the HIS and the CRM. Neither is obviously wrong. This is a drift-queue item,
  not a merge, and it needs a human ruling about which system is authoritative.

Nothing here is random. The seed is fixed so a test can assert exact counts, and
so two runs a week apart produce the same world.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from datetime import date

# The Windows console defaults to cp1252, which cannot encode the typographic
# characters used throughout this file's output. Reconfigure rather than
# degrade the text — and fall back to replacement rather than crash if the
# stream does not support it.
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass



# ---------------------------------------------------------------------------
#  People
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Patient:
    """One human being, as four systems variously believe them to be."""

    key: str
    """Our own handle for this person. **Not** an identifier any system holds —
    it exists so tests can refer to "rahul" without asserting a merge outcome."""

    full_name: str
    dob: date
    gender: str
    city: str
    phone_his: str
    email: str

    # ---- how each system identifies them ----------------------------------
    his_id: str
    """Hospital Information System — the Postgres source."""
    mrn: str
    """Medical Record Number, printed on documents and spoken in wards."""
    crm_client_id: str | None
    """CRM. ``None`` for a patient who has never been a CRM contact — which is
    most of them, and is why an inner join across systems loses people."""
    openmrs_uuid: str | None
    """OpenMRS/FHIR. ``None`` where the patient predates the clinical system."""

    # ---- how each system SPELLS them --------------------------------------
    name_in_crm: str
    """CRM contacts are typed by salespeople, not registrars."""
    name_on_policy: str
    """As printed on the insurance document — often a legal name, often shouted."""

    # ---- the deliberate disagreements -------------------------------------
    phone_crm: str | None = None
    """When this differs from ``phone_his`` it is a **drift item**, not a merge
    conflict: both systems are internally consistent and one of them is stale."""

    dob_on_policy: str | None = None
    """Written as it appears on the document — DD/MM/YYYY, which a matcher that
    assumes MM/DD will read as a different date entirely."""

    notes: str = ""


PATIENTS: tuple[Patient, ...] = (
    Patient(
        key="rahul",
        full_name="Rahul Sharma",
        dob=date(1987, 3, 12),
        gender="M",
        city="Gurugram",
        phone_his="+91 98110 42317",
        email="rahul.sharma@example.in",
        his_id="PAT-000145",
        mrn="MRN-2019-000145",
        crm_client_id="CLI-88213",
        openmrs_uuid="7f3c1a92-5d4e-4b21-9c8a-11ee20b41a03",
        name_in_crm="Rahul S.",
        name_on_policy="SHARMA, RAHUL",
        # 12 March, written the Indian way. A US-locale parser reads 3 December.
        dob_on_policy="12/03/1987",
        notes="The document's worked example. Present in all four systems.",
    ),
    Patient(
        key="anita",
        full_name="Anita Desai",
        dob=date(1962, 11, 4),
        gender="F",
        city="Mumbai",
        phone_his="+91 99201 77410",
        email="anita.desai@example.in",
        his_id="PAT-000212",
        mrn="MRN-2017-000212",
        crm_client_id="CLI-88407",
        openmrs_uuid="a1b9e044-77c2-4f6d-8e30-9d2c5f118be7",
        name_in_crm="Anita Desai",
        name_on_policy="DESAI ANITA",
        # Stale mobile in the CRM. A drift item — never an automatic overwrite.
        phone_crm="+91 99201 66302",
        dob_on_policy="04/11/1962",
        notes="Phone disagrees across systems. Drift queue, not a merge.",
    ),
    Patient(
        key="vikram_a",
        full_name="Vikram Nair",
        dob=date(1978, 6, 21),
        gender="M",
        city="Kochi",
        phone_his="+91 94470 21188",
        email="vikram.nair@example.in",
        his_id="PAT-000318",
        mrn="MRN-2020-000318",
        crm_client_id=None,
        openmrs_uuid="c4d70f18-2a63-4c95-b7e1-6f80a3d92c55",
        name_in_crm="",
        name_on_policy="NAIR VIKRAM",
        dob_on_policy="21/06/1978",
        notes="No CRM record. An inner join across systems would drop him.",
    ),
    Patient(
        key="vikram_b",
        full_name="Vikram Nair",
        dob=date(1978, 2, 9),
        gender="M",
        city="Kochi",
        phone_his="+91 94470 55031",
        email="v.nair.1978@example.in",
        his_id="PAT-000904",
        mrn="MRN-2023-000904",
        crm_client_id="CLI-91055",
        openmrs_uuid="e8a2b7c9-4419-4d06-83f2-77c1de0a4b62",
        name_in_crm="Vikram Nair",
        name_on_policy="NAIR VIKRAM",
        dob_on_policy="09/02/1978",
        notes=(
            "THE NEAR-MISS. Same name, same city, same birth YEAR as vikram_a, "
            "different person. Must NOT merge — this is the case that proves the "
            "resolver can decline."
        ),
    ),
    Patient(
        key="fatima",
        full_name="Fatima Sheikh",
        dob=date(1995, 9, 30),
        gender="F",
        city="Gurugram",
        phone_his="+91 98730 90045",
        email="fatima.sheikh@example.in",
        his_id="PAT-000451",
        mrn="MRN-2021-000451",
        crm_client_id="CLI-89902",
        openmrs_uuid="b6f1c308-9d55-4e7a-a2b4-3c09e17d5f88",
        name_in_crm="Fatima S",
        name_on_policy="SHEIKH FATIMA",
        dob_on_policy="30/09/1995",
    ),
    Patient(
        key="joseph",
        full_name="Joseph Mathew",
        dob=date(1954, 1, 17),
        gender="M",
        city="Bengaluru",
        phone_his="+91 80503 11276",
        email="joseph.mathew@example.in",
        his_id="PAT-000527",
        mrn="MRN-2016-000527",
        crm_client_id="CLI-87118",
        openmrs_uuid=None,
        name_in_crm="Joseph Mathew",
        name_on_policy="MATHEW JOSEPH",
        dob_on_policy="17/01/1954",
        notes="Predates the clinical system — no OpenMRS record.",
    ),
    Patient(
        key="priya",
        full_name="Priya Krishnan",
        dob=date(1989, 7, 8),
        gender="F",
        city="Chennai",
        phone_his="+91 90031 44852",
        email="priya.krishnan@example.in",
        his_id="PAT-000663",
        mrn="MRN-2022-000663",
        crm_client_id="CLI-90341",
        openmrs_uuid="d9c04e77-1b38-4a52-9f6c-2e85b301aa14",
        name_in_crm="Priya K.",
        name_on_policy="KRISHNAN PRIYA",
        dob_on_policy="08/07/1989",
    ),
    Patient(
        key="arjun",
        full_name="Arjun Reddy",
        dob=date(1971, 12, 2),
        gender="M",
        city="Hyderabad",
        phone_his="+91 90000 71234",
        email="arjun.reddy@example.in",
        his_id="PAT-000778",
        mrn="MRN-2018-000778",
        crm_client_id="CLI-88950",
        openmrs_uuid="f2e5a1b0-6c47-4d93-8a15-0b7e39c2d461",
        name_in_crm="Arjun Reddy",
        name_on_policy="REDDY ARJUN",
        dob_on_policy="02/12/1971",
    ),
)

PATIENTS_BY_KEY: dict[str, Patient] = {p.key: p for p in PATIENTS}


# ---------------------------------------------------------------------------
#  Clinicians, departments, hospitals, insurers
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Doctor:
    doctor_id: str
    full_name: str
    specialisation: str
    department: str
    hospital: str
    registration_no: str


DOCTORS: tuple[Doctor, ...] = (
    Doctor("DOC-1021", "Dr Meera Kapoor", "Cardiology", "Cardiology", "Fortis Gurugram", "DMC-41208"),
    Doctor("DOC-1044", "Dr Sanjay Bose", "Neurology", "Neurology", "Fortis Gurugram", "DMC-38119"),
    Doctor("DOC-1077", "Dr Leela Menon", "Endocrinology", "Internal Medicine", "Fortis Mumbai", "MMC-52740"),
    Doctor("DOC-1092", "Dr Imran Qureshi", "Radiology", "Radiology", "Fortis Gurugram", "DMC-44903"),
    Doctor("DOC-1110", "Dr Kavita Rao", "Oncology", "Oncology", "Fortis Bengaluru", "KMC-61285"),
    Doctor("DOC-1135", "Dr Alok Verma", "General Surgery", "Surgery", "Fortis Mumbai", "MMC-50117"),
)

HOSPITALS: tuple[tuple[str, str, str], ...] = (
    ("HOSP-01", "Fortis Gurugram", "Sector 44, Gurugram, Haryana"),
    ("HOSP-02", "Fortis Mumbai", "Mulund West, Mumbai, Maharashtra"),
    ("HOSP-03", "Fortis Bengaluru", "Bannerghatta Road, Bengaluru, Karnataka"),
)

DEPARTMENTS: tuple[tuple[str, str, str], ...] = (
    ("DEPT-CARD", "Cardiology", "HOSP-01"),
    ("DEPT-NEUR", "Neurology", "HOSP-01"),
    ("DEPT-RADI", "Radiology", "HOSP-01"),
    ("DEPT-MEDI", "Internal Medicine", "HOSP-02"),
    ("DEPT-SURG", "Surgery", "HOSP-02"),
    ("DEPT-ONCO", "Oncology", "HOSP-03"),
)


@dataclass(frozen=True)
class Insurer:
    insurer_id: str
    name: str
    policy_prefix: str
    room_rent_cap_pct: float
    """Percentage of sum insured per day. Differs per insurer — which is why
    'room rent capping' cannot be one number in the meaning layer."""
    pre_existing_wait_months: int


INSURERS: tuple[Insurer, ...] = (
    Insurer("INS-01", "ICICI Lombard", "ICL", 1.0, 36),
    Insurer("INS-02", "Star Health", "STR", 2.0, 48),
    Insurer("INS-03", "HDFC ERGO", "HDE", 1.5, 36),
)


@dataclass(frozen=True)
class Policy:
    policy_no: str
    insurer_id: str
    patient_key: str
    sum_insured: int
    valid_from: date
    valid_to: date


POLICIES: tuple[Policy, ...] = (
    Policy("ICL-2026-004417", "INS-01", "rahul", 1_000_000, date(2026, 1, 1), date(2026, 12, 31)),
    Policy("STR-2026-118203", "INS-02", "anita", 500_000, date(2026, 4, 1), date(2027, 3, 31)),
    Policy("HDE-2025-770914", "INS-03", "vikram_a", 750_000, date(2025, 8, 1), date(2026, 7, 31)),
    Policy("ICL-2026-004930", "INS-01", "vikram_b", 300_000, date(2026, 2, 1), date(2027, 1, 31)),
    Policy("STR-2026-118877", "INS-02", "fatima", 1_500_000, date(2026, 1, 15), date(2027, 1, 14)),
    Policy("HDE-2026-771550", "INS-03", "joseph", 2_000_000, date(2026, 3, 1), date(2027, 2, 28)),
    Policy("ICL-2026-005112", "INS-01", "priya", 400_000, date(2026, 5, 1), date(2027, 4, 30)),
)

POLICY_BY_PATIENT: dict[str, Policy] = {p.patient_key: p for p in POLICIES}


# ---------------------------------------------------------------------------
#  Clinical events — the spine of "show me Rahul's history"
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Visit:
    visit_id: str
    patient_key: str
    doctor_id: str
    visit_date: date
    department: str
    hospital_id: str
    diagnosis_code: str
    diagnosis_text: str
    is_admission: bool = False
    length_of_stay_days: int = 0


VISITS: tuple[Visit, ...] = (
    Visit("VIS-500101", "rahul", "DOC-1044", date(2026, 2, 3), "Neurology", "HOSP-01",
          "R51", "Persistent headache, investigation advised"),
    Visit("VIS-500118", "rahul", "DOC-1092", date(2026, 2, 11), "Radiology", "HOSP-01",
          "Z01.6", "MRI brain with contrast"),
    Visit("VIS-500140", "rahul", "DOC-1044", date(2026, 2, 24), "Neurology", "HOSP-01",
          "D33.0", "Benign neoplasm of brain, supratentorial", True, 6),
    Visit("VIS-500207", "anita", "DOC-1077", date(2026, 1, 19), "Internal Medicine", "HOSP-02",
          "E11.9", "Type 2 diabetes mellitus without complications"),
    Visit("VIS-500233", "anita", "DOC-1077", date(2026, 4, 2), "Internal Medicine", "HOSP-02",
          "E11.65", "Type 2 diabetes with hyperglycaemia", True, 3),
    Visit("VIS-500290", "vikram_a", "DOC-1021", date(2026, 3, 8), "Cardiology", "HOSP-01",
          "I50.9", "Heart failure, unspecified", True, 5),
    Visit("VIS-500311", "vikram_b", "DOC-1135", date(2026, 3, 15), "Surgery", "HOSP-02",
          "K35.80", "Acute appendicitis", True, 2),
    Visit("VIS-500355", "fatima", "DOC-1092", date(2026, 5, 6), "Radiology", "HOSP-01",
          "Z01.6", "MRI lumbar spine"),
    Visit("VIS-500402", "joseph", "DOC-1110", date(2026, 2, 27), "Oncology", "HOSP-03",
          "C34.90", "Malignant neoplasm of lung", True, 11),
    Visit("VIS-500448", "priya", "DOC-1021", date(2026, 6, 1), "Cardiology", "HOSP-01",
          "I10", "Essential hypertension"),
    Visit("VIS-500470", "arjun", "DOC-1077", date(2026, 4, 18), "Internal Medicine", "HOSP-02",
          "E11.9", "Type 2 diabetes mellitus without complications"),
    Visit("VIS-500495", "arjun", "DOC-1092", date(2026, 5, 22), "Radiology", "HOSP-01",
          "Z01.6", "MRI abdomen"),
)


@dataclass(frozen=True)
class LabResult:
    result_id: str
    patient_key: str
    visit_id: str
    test_name: str
    value: float
    unit: str
    reference_range: str
    taken_on: date


LAB_RESULTS: tuple[LabResult, ...] = (
    LabResult("LAB-90011", "anita", "VIS-500233", "Fasting Blood Sugar", 248.0, "mg/dL", "70-100", date(2026, 4, 2)),
    LabResult("LAB-90012", "anita", "VIS-500233", "HbA1c", 9.4, "%", "4.0-5.6", date(2026, 4, 2)),
    LabResult("LAB-90031", "arjun", "VIS-500470", "Fasting Blood Sugar", 231.0, "mg/dL", "70-100", date(2026, 4, 18)),
    LabResult("LAB-90032", "arjun", "VIS-500470", "HbA1c", 8.1, "%", "4.0-5.6", date(2026, 4, 18)),
    LabResult("LAB-90044", "rahul", "VIS-500140", "Haemoglobin", 13.8, "g/dL", "13.0-17.0", date(2026, 2, 24)),
    LabResult("LAB-90050", "vikram_a", "VIS-500290", "NT-proBNP", 1840.0, "pg/mL", "<125", date(2026, 3, 8)),
    LabResult("LAB-90061", "joseph", "VIS-500402", "Fasting Blood Sugar", 104.0, "mg/dL", "70-100", date(2026, 2, 27)),
)


@dataclass(frozen=True)
class Claim:
    claim_id: str
    patient_key: str
    visit_id: str
    policy_no: str
    amount_claimed: int
    amount_settled: int | None
    status: str
    """``pending`` · ``settled`` · ``rejected`` · ``queried``"""
    raised_on: date


CLAIMS: tuple[Claim, ...] = (
    Claim("CLM-700110", "rahul", "VIS-500140", "ICL-2026-004417", 480_000, None, "pending", date(2026, 3, 2)),
    Claim("CLM-700142", "anita", "VIS-500233", "STR-2026-118203", 96_000, 88_000, "settled", date(2026, 4, 8)),
    Claim("CLM-700188", "vikram_a", "VIS-500290", "HDE-2025-770914", 265_000, None, "pending", date(2026, 3, 14)),
    Claim("CLM-700203", "vikram_b", "VIS-500311", "ICL-2026-004930", 118_000, 0, "rejected", date(2026, 3, 20)),
    Claim("CLM-700251", "fatima", "VIS-500355", "STR-2026-118877", 34_000, 34_000, "settled", date(2026, 5, 12)),
    Claim("CLM-700299", "joseph", "VIS-500402", "HDE-2026-771550", 1_240_000, None, "queried", date(2026, 3, 9)),
    Claim("CLM-700340", "arjun", "VIS-500470", "ICL-2026-005112", 22_000, None, "pending", date(2026, 4, 25)),
)


# ---------------------------------------------------------------------------
#  What the demo has to be able to answer
# ---------------------------------------------------------------------------
GOLDEN_QUESTIONS: tuple[tuple[str, str], ...] = (
    (
        "Which diabetic patients had an MRI in the last six months with a claim pending?",
        "Arjun Reddy — E11.9 on 18 Apr, MRI abdomen on 22 May, CLM-700340 pending. "
        "Anita Desai is diabetic but her claim settled; Rahul had an MRI but is not diabetic. "
        "Answering it needs the HIS, radiology, and the claims register agreeing on one patient.",
    ),
    (
        "Show me Rahul's history.",
        "Three visits, an MRI, an admission of 6 days, a benign brain neoplasm, "
        "and a pending claim of 4,80,000 against ICL-2026-004417.",
    ),
    (
        "Is dental treatment covered?",
        "Only when arising from an accident. The clause lives inside section 4.2 Exclusions "
        "of the insurance policy — retrieving the clause WITHOUT its heading inverts the answer.",
    ),
    (
        "Which patients are high risk?",
        "Anita Desai — age 63, diabetic, fasting blood sugar 248. The rule needs age, a "
        "diagnosis and a lab value, which live in three different systems.",
    ),
)


def summary() -> str:
    """A one-line census, so a seeder can print what it is about to create."""
    return (
        f"{len(PATIENTS)} patients · {len(DOCTORS)} doctors · {len(HOSPITALS)} hospitals · "
        f"{len(DEPARTMENTS)} departments · {len(INSURERS)} insurers · {len(POLICIES)} policies · "
        f"{len(VISITS)} visits · {len(LAB_RESULTS)} lab results · {len(CLAIMS)} claims"
    )


if __name__ == "__main__":
    print(summary())
    print()
    print("Deliberate collisions:")
    for p in PATIENTS:
        if p.notes:
            print(f"  · {p.full_name:16} {p.notes}")

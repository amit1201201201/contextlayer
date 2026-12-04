"""Seed the two clinical source systems behind the MedAssist use case.

Run:
    python scripts/medassist_seed_sources.py [--drop]

**Two databases, not two schemas.** A clinical record system and a drug
formulary are separately procured, separately owned and separately governed in
every hospital that has both. Two schemas in one database would let a connector
join across them, and the identity question this fixture exists to pose is
exactly the one that cannot be answered by a join.

    medassist_ehr         Electronic health record   drug_code   ·  'AMOX-500'
    medassist_formulary   Drug formulary / reference agent_code  ·  'AMOX-500'

**The reconciliation question is deliberately not a name match.** The EHR calls
it ``prescriptions.drug_code``; the formulary calls it ``drugs.agent_code``.
Same values, different names, no foreign key possible across a database
boundary. A platform that pairs them on spelling finds nothing here; one that
measures value overlap in SQL finds them immediately, and that difference is the
whole point of the fixture.

**Volume is deliberately small.** This costs the operator real money in model
calls downstream, so the fixture carries the minimum that still produces honest
statistics: enough rows that an overlap percentage is a measurement rather than
a rounding artefact, and not one row more. Roughly 150 rows total.

**The imperfections are the fixture.** Three prescriptions reference a
``drug_code`` the formulary has never heard of — a discontinued agent — so the
overlap is ~93% rather than a suspicious 100%. One patient appears twice under
two MRNs, which is the duplicate a human must adjudicate rather than a machine.
Both are what stop the demo proving something it has not actually done.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "helix" / "core"))

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

DATABASES = ("medassist_ehr", "medassist_formulary")

EHR_DDL = """
DROP TABLE IF EXISTS prescriptions, vitals, allergies, encounters, patients CASCADE;

CREATE TABLE patients (
    patient_id    text PRIMARY KEY,
    mrn           text NOT NULL UNIQUE,
    full_name     text NOT NULL,
    date_of_birth date NOT NULL,
    sex           text NOT NULL,
    blood_group   text,
    registered_on date NOT NULL
);

CREATE TABLE encounters (
    encounter_id   text PRIMARY KEY,
    patient_id     text NOT NULL REFERENCES patients(patient_id),
    encounter_date timestamptz NOT NULL,
    department     text NOT NULL,
    chief_complaint text NOT NULL,
    triage_category text NOT NULL,
    disposition    text NOT NULL
);

CREATE TABLE vitals (
    vital_id      text PRIMARY KEY,
    encounter_id  text NOT NULL REFERENCES encounters(encounter_id),
    systolic_mmhg integer,
    diastolic_mmhg integer,
    pulse_bpm     integer,
    temperature_c numeric(4,1),
    spo2_pct      integer,
    lactate_mmol  numeric(4,1),
    recorded_at   timestamptz NOT NULL
);

CREATE TABLE allergies (
    allergy_id  text PRIMARY KEY,
    patient_id  text NOT NULL REFERENCES patients(patient_id),
    substance   text NOT NULL,
    reaction    text NOT NULL,
    severity    text NOT NULL,
    noted_on    date NOT NULL
);

CREATE TABLE prescriptions (
    rx_id        text PRIMARY KEY,
    encounter_id text NOT NULL REFERENCES encounters(encounter_id),
    drug_code    text NOT NULL,
    dose_mg      integer NOT NULL,
    frequency    text NOT NULL,
    duration_days integer NOT NULL,
    prescribed_on timestamptz NOT NULL
);

COMMENT ON TABLE  patients            IS 'One row per registered patient. MRN is the clinical identifier.';
COMMENT ON TABLE  encounters          IS 'One row per clinical encounter. Triage category drives escalation.';
COMMENT ON COLUMN vitals.lactate_mmol IS 'Serum lactate. The sepsis protocol escalates above 2.0 mmol/L.';
COMMENT ON COLUMN prescriptions.drug_code IS
  'Free-text agent code. NOT a foreign key -- the formulary is a separate system.';
"""

FORMULARY_DDL = """
DROP TABLE IF EXISTS dosing_rules, interactions, drugs CASCADE;

CREATE TABLE drugs (
    agent_code   text PRIMARY KEY,
    generic_name text NOT NULL,
    brand_name   text,
    drug_class   text NOT NULL,
    route        text NOT NULL,
    is_restricted boolean NOT NULL DEFAULT false,
    listed_on    date NOT NULL
);

CREATE TABLE interactions (
    interaction_id text PRIMARY KEY,
    agent_code_a   text NOT NULL REFERENCES drugs(agent_code),
    agent_code_b   text NOT NULL REFERENCES drugs(agent_code),
    severity       text NOT NULL,
    mechanism      text NOT NULL,
    guidance       text NOT NULL
);

CREATE TABLE dosing_rules (
    rule_id       text PRIMARY KEY,
    agent_code    text NOT NULL REFERENCES drugs(agent_code),
    min_age_years integer NOT NULL,
    max_age_years integer,
    max_daily_mg  integer NOT NULL,
    renal_adjust  boolean NOT NULL DEFAULT false,
    note          text
);

COMMENT ON TABLE  drugs        IS 'One row per formulary agent. agent_code is the dispensing identifier.';
COMMENT ON COLUMN drugs.agent_code IS
  'The dispensing code. The EHR records the same values under prescriptions.drug_code.';
COMMENT ON TABLE  interactions IS 'One row per drug pair with a documented interaction.';
"""

DDL = {"medassist_ehr": EHR_DDL, "medassist_formulary": FORMULARY_DDL}


# ---------------------------------------------------------------------------
#  The fixture data — small, and imperfect on purpose
# ---------------------------------------------------------------------------
DRUGS = [
    ("AMOX-500", "Amoxicillin", "Novamox", "Aminopenicillin", "oral", False),
    ("AMOXCLAV-625", "Amoxicillin + Clavulanate", "Augmentin", "Beta-lactam combination", "oral", False),
    ("AZITH-500", "Azithromycin", "Azithral", "Macrolide", "oral", False),
    ("CEFTRI-1G", "Ceftriaxone", "Monocef", "Third-generation cephalosporin", "intravenous", False),
    ("MEROPEN-1G", "Meropenem", "Meronem", "Carbapenem", "intravenous", True),
    ("VANCO-500", "Vancomycin", "Vancocin", "Glycopeptide", "intravenous", True),
    ("COLIST-1MU", "Colistin", "Colistimethate", "Polymyxin", "intravenous", True),
    ("PARA-650", "Paracetamol", "Crocin", "Analgesic / antipyretic", "oral", False),
    ("IBU-400", "Ibuprofen", "Brufen", "NSAID", "oral", False),
    ("DICLO-50", "Diclofenac", "Voveran", "NSAID", "oral", False),
    ("PANTO-40", "Pantoprazole", "Pantocid", "Proton pump inhibitor", "oral", False),
    ("ONDAN-4", "Ondansetron", "Emeset", "Antiemetic", "intravenous", False),
    ("WARF-5", "Warfarin", "Warf", "Vitamin K antagonist", "oral", False),
    ("CLOPI-75", "Clopidogrel", "Plavix", "Antiplatelet", "oral", False),
    ("ASPIRIN-75", "Aspirin", "Ecosprin", "Antiplatelet", "oral", False),
    ("METFOR-500", "Metformin", "Glycomet", "Biguanide", "oral", False),
    ("INSGLAR-100", "Insulin Glargine", "Lantus", "Long-acting insulin", "subcutaneous", False),
    ("ATORVA-20", "Atorvastatin", "Lipitor", "Statin", "oral", False),
    ("AMLOD-5", "Amlodipine", "Amlong", "Calcium channel blocker", "oral", False),
    ("RAMIP-5", "Ramipril", "Cardace", "ACE inhibitor", "oral", False),
    ("FUROS-40", "Furosemide", "Lasix", "Loop diuretic", "oral", False),
    ("SPIRO-25", "Spironolactone", "Aldactone", "Potassium-sparing diuretic", "oral", False),
    ("NORAD-4", "Noradrenaline", "Adrenor", "Vasopressor", "intravenous", True),
    ("HYDROCORT-100", "Hydrocortisone", "Efcorlin", "Corticosteroid", "intravenous", False),
]

INTERACTIONS = [
    ("WARF-5", "ASPIRIN-75", "major", "Additive antiplatelet and anticoagulant effect",
     "Avoid unless the indication is compelling. If co-prescribed, monitor INR every 48 hours."),
    ("WARF-5", "IBU-400", "major", "NSAID displaces warfarin from protein binding and irritates gastric mucosa",
     "Avoid. Use paracetamol for analgesia in anticoagulated patients."),
    ("WARF-5", "DICLO-50", "major", "As for other NSAIDs, plus additional bleeding risk",
     "Avoid. Substitute paracetamol."),
    ("WARF-5", "AZITH-500", "moderate", "Macrolides inhibit warfarin metabolism via CYP3A4",
     "Monitor INR at day 3 and day 7 of the antibiotic course."),
    ("CLOPI-75", "PANTO-40", "moderate", "PPI inhibits CYP2C19 activation of clopidogrel",
     "Prefer pantoprazole over omeprazole; the interaction is weakest with this agent."),
    ("CLOPI-75", "ASPIRIN-75", "moderate", "Additive antiplatelet effect",
     "Dual antiplatelet therapy is intentional post-stent. Confirm the indication is current."),
    ("VANCO-500", "FUROS-40", "moderate", "Additive nephrotoxicity and ototoxicity",
     "Monitor creatinine daily and vancomycin trough levels."),
    ("MEROPEN-1G", "VANCO-500", "minor", "No pharmacokinetic interaction; combined spectrum is intentional",
     "Common empiric combination in severe sepsis. No action required."),
    ("RAMIP-5", "SPIRO-25", "major", "Additive hyperkalaemia",
     "Check serum potassium at 72 hours and weekly thereafter."),
    ("RAMIP-5", "IBU-400", "moderate", "NSAIDs blunt the antihypertensive effect and impair renal perfusion",
     "Avoid prolonged NSAID use. Monitor blood pressure and creatinine."),
    ("METFOR-500", "FUROS-40", "minor", "Diuretic-induced volume depletion raises lactic acidosis risk",
     "Hold metformin if the patient becomes volume depleted or acutely unwell."),
    ("ATORVA-20", "AZITH-500", "moderate", "Macrolide inhibition of statin metabolism raises myopathy risk",
     "Consider holding the statin for the duration of the antibiotic course."),
    ("ONDAN-4", "ATORVA-20", "minor", "No clinically significant interaction documented",
     "No action required."),
    ("NORAD-4", "HYDROCORT-100", "minor", "Corticosteroid potentiates vasopressor response",
     "Intentional in refractory septic shock. No action required."),
    ("AMOXCLAV-625", "WARF-5", "moderate", "Broad-spectrum antibiotics reduce gut vitamin K synthesis",
     "Monitor INR at day 5."),
    ("COLIST-1MU", "VANCO-500", "major", "Additive nephrotoxicity",
     "Reserve for confirmed multi-drug-resistant infection. Daily creatinine mandatory."),
]

DOSING = [
    ("AMOX-500", 12, None, 1500, False, "Standard adult course is 500 mg three times daily."),
    ("AMOXCLAV-625", 12, None, 1875, False, None),
    ("AZITH-500", 12, None, 500, False, "Five-day course. Do not exceed 500 mg daily."),
    ("CEFTRI-1G", 12, None, 2000, False, None),
    ("MEROPEN-1G", 18, None, 6000, True, "Restricted. Requires infectious-diseases sign-off."),
    ("VANCO-500", 18, None, 2000, True, "Trough-guided. Restricted agent."),
    ("COLIST-1MU", 18, None, 9, True, "Dosed in million units. Restricted to confirmed MDR isolates."),
    ("PARA-650", 12, None, 3000, False, "Reduce to 2 g daily in hepatic impairment."),
    ("IBU-400", 12, None, 1200, True, "Avoid in renal impairment and in anticoagulated patients."),
    ("DICLO-50", 18, None, 150, True, None),
    ("PANTO-40", 12, None, 80, False, None),
    ("ONDAN-4", 4, None, 16, False, "Maximum 16 mg daily; QT prolongation above this."),
    ("WARF-5", 18, None, 10, False, "Dose is INR-guided, not weight-guided."),
    ("CLOPI-75", 18, None, 75, False, None),
    ("ASPIRIN-75", 18, None, 150, False, None),
    ("METFOR-500", 12, None, 2000, True, "Contraindicated below eGFR 30."),
    ("ATORVA-20", 18, None, 80, False, None),
    ("AMLOD-5", 18, None, 10, False, None),
    ("RAMIP-5", 18, None, 10, True, None),
    ("FUROS-40", 12, None, 160, True, None),
    ("NORAD-4", 18, None, 0, False, "Titrated to mean arterial pressure. No fixed daily maximum."),
    ("HYDROCORT-100", 12, None, 400, False, None),
]

#: The three agents the EHR prescribes that the formulary has never listed.
#: Without them the value overlap reads 100%, which proves nothing.
DISCONTINUED = ["CEFIX-200", "RANIT-150", "NIMES-100"]

PATIENTS = [
    ("PAT-1001", "MRN-2024-0451", "Anita Deshpande", date(1978, 3, 14), "F", "B+"),
    ("PAT-1002", "MRN-2024-0452", "Rahul Sharma", date(1965, 11, 2), "M", "O+"),
    ("PAT-1003", "MRN-2024-0453", "Fatima Sheikh", date(1991, 7, 22), "F", "A+"),
    ("PAT-1004", "MRN-2024-0454", "Joseph Mathew", date(1954, 1, 9), "M", "AB+"),
    ("PAT-1005", "MRN-2024-0455", "Priya Nair", date(1988, 5, 30), "F", "O-"),
    ("PAT-1006", "MRN-2024-0456", "Vikram Singh", date(1972, 9, 17), "M", "B+"),
    ("PAT-1007", "MRN-2024-0457", "Lakshmi Iyer", date(1996, 12, 4), "F", "A-"),
    ("PAT-1008", "MRN-2024-0458", "Arjun Reddy", date(1983, 2, 25), "M", "O+"),
    ("PAT-1009", "MRN-2024-0459", "Meera Kulkarni", date(1960, 8, 11), "F", "B-"),
    ("PAT-1010", "MRN-2024-0460", "Sanjay Gupta", date(1975, 4, 6), "M", "A+"),
    ("PAT-1011", "MRN-2024-0461", "Neha Bhatt", date(1993, 10, 19), "F", "O+"),
    ("PAT-1012", "MRN-2024-0462", "Imran Qureshi", date(1968, 6, 28), "M", "AB-"),
    ("PAT-1013", "MRN-2024-0463", "Kavita Rao", date(1985, 3, 3), "F", "B+"),
    ("PAT-1014", "MRN-2024-0464", "Thomas Verghese", date(1951, 12, 15), "M", "O+"),
    ("PAT-1015", "MRN-2024-0465", "Sunita Patil", date(1979, 7, 8), "F", "A+"),
    # The duplicate: the same person, registered twice under two MRNs after a
    # transfer between units. A machine can propose this; only a human settles it.
    ("PAT-1016", "MRN-2024-0466", "Anita Deshpande", date(1978, 3, 14), "F", "B+"),
    ("PAT-1017", "MRN-2024-0467", "Rohan Malhotra", date(2001, 1, 21), "M", "O+"),
    ("PAT-1018", "MRN-2024-0468", "Deepa Krishnan", date(1962, 5, 12), "F", "A+"),
]

DEPARTMENTS = ["Emergency", "Internal Medicine", "Cardiology", "Nephrology", "Paediatrics"]
COMPLAINTS = [
    ("fever and rigors", "red", "admitted"),
    ("shortness of breath", "red", "admitted"),
    ("chest pain", "red", "admitted"),
    ("productive cough", "amber", "discharged"),
    ("abdominal pain", "amber", "observation"),
    ("headache", "green", "discharged"),
    ("dizziness on standing", "amber", "observation"),
    ("swelling of both ankles", "amber", "admitted"),
    ("sore throat", "green", "discharged"),
    ("vomiting", "amber", "observation"),
]

ALLERGIES = [
    ("PAT-1001", "Penicillin", "Urticarial rash", "moderate"),
    ("PAT-1002", "Sulfonamides", "Stevens-Johnson syndrome", "severe"),
    ("PAT-1004", "Iodinated contrast", "Anaphylaxis", "severe"),
    ("PAT-1005", "Ibuprofen", "Bronchospasm", "severe"),
    ("PAT-1007", "Amoxicillin", "Maculopapular rash", "mild"),
    ("PAT-1009", "Aspirin", "Angioedema", "severe"),
    ("PAT-1010", "Peanut", "Anaphylaxis", "severe"),
    ("PAT-1012", "Cephalosporins", "Urticarial rash", "moderate"),
    ("PAT-1014", "Warfarin", "Skin necrosis", "severe"),
    ("PAT-1015", "Latex", "Contact dermatitis", "mild"),
    ("PAT-1016", "Penicillin", "Urticarial rash", "moderate"),
    ("PAT-1018", "Metformin", "Severe gastrointestinal upset", "mild"),
]


def _base_url():
    from app.config import get_settings  # noqa: PLC0415

    # The OWNER connection: this script creates databases and tables, which the
    # application role deliberately cannot do.
    return make_url(get_settings().migration_database_url)


def _url_for(db: str):
    return _base_url().set(database=db)


def ensure_databases(drop: bool) -> None:
    """``CREATE DATABASE`` cannot run in a transaction, hence AUTOCOMMIT."""
    admin = create_engine(_base_url().set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        existing = set(c.execute(text("SELECT datname FROM pg_database")).scalars())
        for db in DATABASES:
            if db in existing and drop:
                c.execute(text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :d AND pid <> pg_backend_pid()"), {"d": db})
                c.execute(text(f'DROP DATABASE "{db}"'))
                print(f"  dropped {db}")
                existing.discard(db)
            if db not in existing:
                c.execute(text(f'CREATE DATABASE "{db}"'))
                print(f"  created {db}")
            else:
                print(f"  {db} exists")
    admin.dispose()


def apply_ddl(db: str) -> None:
    eng = create_engine(_url_for(db))
    with eng.begin() as c:
        c.execute(text(DDL[db]))
    eng.dispose()
    print(f"  {db}: schema applied")


def seed_formulary() -> None:
    eng = create_engine(_url_for("medassist_formulary"))
    with eng.begin() as c:
        for code, generic, brand, cls, route, restricted in DRUGS:
            c.execute(text(
                "INSERT INTO drugs (agent_code, generic_name, brand_name, drug_class, "
                "route, is_restricted, listed_on) "
                "VALUES (:c,:g,:b,:cl,:r,:x,:d)"),
                {"c": code, "g": generic, "b": brand, "cl": cls, "r": route,
                 "x": restricted, "d": date(2024, 4, 1)})

        for i, (a, b, sev, mech, guide) in enumerate(INTERACTIONS, start=1):
            c.execute(text(
                "INSERT INTO interactions VALUES (:i,:a,:b,:s,:m,:g)"),
                {"i": f"INT-{i:03d}", "a": a, "b": b, "s": sev, "m": mech, "g": guide})

        for i, (code, lo, hi, maxd, renal, note) in enumerate(DOSING, start=1):
            c.execute(text(
                "INSERT INTO dosing_rules VALUES (:i,:c,:lo,:hi,:m,:r,:n)"),
                {"i": f"DOSE-{i:03d}", "c": code, "lo": lo, "hi": hi,
                 "m": maxd, "r": renal, "n": note})
    eng.dispose()
    print(f"  formulary: {len(DRUGS)} drugs · {len(INTERACTIONS)} interactions "
          f"· {len(DOSING)} dosing rules")


def seed_ehr() -> None:
    eng = create_engine(_url_for("medassist_ehr"))
    base = datetime(2026, 6, 1, 8, 0)
    codes = [d[0] for d in DRUGS]

    with eng.begin() as c:
        for pid, mrn, name, dob, sex, blood in PATIENTS:
            c.execute(text(
                "INSERT INTO patients VALUES (:p,:m,:n,:d,:s,:b,:r)"),
                {"p": pid, "m": mrn, "n": name, "d": dob, "s": sex, "b": blood,
                 "r": date(2024, 5, 1) + timedelta(days=int(pid[-2:]) * 7)})

        enc_no = 0
        rx_no = 0
        vit_no = 0
        for i, (pid, *_rest) in enumerate(PATIENTS):
            # One or two encounters each: enough for a real distribution,
            # nowhere near enough to cost anything to reason over.
            for k in range(1 + (i % 2)):
                enc_no += 1
                eid = f"ENC-{enc_no:04d}"
                complaint, triage, disposition = COMPLAINTS[(i + k) % len(COMPLAINTS)]
                when = base + timedelta(days=i * 3 + k, hours=(i * 5) % 12)
                c.execute(text(
                    "INSERT INTO encounters VALUES (:e,:p,:w,:d,:c,:t,:x)"),
                    {"e": eid, "p": pid, "w": when,
                     "d": DEPARTMENTS[(i + k) % len(DEPARTMENTS)],
                     "c": complaint, "t": triage, "x": disposition})

                vit_no += 1
                # Red-triage encounters carry a lactate above the protocol's
                # 2.0 mmol/L escalation threshold. That is what makes the
                # governing rule in the PDF answerable against live data.
                lactate = 2.4 + (i % 5) * 0.3 if triage == "red" else 1.0 + (i % 4) * 0.2
                c.execute(text(
                    "INSERT INTO vitals VALUES (:v,:e,:s,:d,:p,:t,:o,:l,:w)"),
                    {"v": f"VIT-{vit_no:04d}", "e": eid,
                     "s": 100 + (i * 7) % 60, "d": 60 + (i * 3) % 30,
                     "p": 70 + (i * 11) % 55, "t": round(36.4 + (i % 6) * 0.4, 1),
                     "o": 99 - (i % 12), "l": round(lactate, 1), "w": when})

                for j in range(1 + (i + k) % 2):
                    rx_no += 1
                    # Three prescriptions reference an agent the formulary
                    # never listed, so the measured overlap is ~93% and not a
                    # suspicious 100%.
                    if rx_no in (4, 17, 26):
                        code = DISCONTINUED[rx_no % len(DISCONTINUED)]
                    else:
                        code = codes[(i * 3 + j) % len(codes)]
                    c.execute(text(
                        "INSERT INTO prescriptions VALUES (:r,:e,:c,:d,:f,:n,:w)"),
                        {"r": f"RX-{rx_no:04d}", "e": eid, "c": code,
                         "d": [250, 400, 500, 650, 1000][(i + j) % 5],
                         "f": ["once daily", "twice daily", "three times daily"][(i + j) % 3],
                         "n": [3, 5, 7, 14][(i + j) % 4], "w": when})

        for i, (pid, sub, reaction, sev) in enumerate(ALLERGIES, start=1):
            c.execute(text(
                "INSERT INTO allergies VALUES (:a,:p,:s,:r,:v,:d)"),
                {"a": f"ALG-{i:03d}", "p": pid, "s": sub, "r": reaction,
                 "v": sev, "d": date(2025, 1, 1) + timedelta(days=i * 11)})

    eng.dispose()
    print(f"  ehr: {len(PATIENTS)} patients · {enc_no} encounters · {vit_no} vitals "
          f"· {rx_no} prescriptions · {len(ALLERGIES)} allergies")


def report_overlap() -> None:
    """State the overlap this fixture produces, so the demo can be checked.

    Printed from the sources themselves rather than asserted from the constants
    above: if somebody edits the fixture, this number moves with it.
    """
    ehr = create_engine(_url_for("medassist_ehr"))
    form = create_engine(_url_for("medassist_formulary"))
    with ehr.connect() as c:
        rx_codes = set(c.execute(text("SELECT DISTINCT drug_code FROM prescriptions")).scalars())
    with form.connect() as c:
        agents = set(c.execute(text("SELECT agent_code FROM drugs")).scalars())
    ehr.dispose()
    form.dispose()

    matched = rx_codes & agents
    pct = 100.0 * len(matched) / len(rx_codes) if rx_codes else 0.0
    print(f"\n  prescriptions.drug_code -> drugs.agent_code")
    print(f"    {len(matched)}/{len(rx_codes)} distinct codes match = {pct:.0f}% value overlap")
    print(f"    unmatched (discontinued agents): {sorted(rx_codes - agents)}")
    print("    The column NAMES differ, so a spelling match finds nothing here.")
    print("    Only a measured value overlap finds it, and that is the point.")


def main() -> int:
    ap = argparse.ArgumentParser(description="Seed the MedAssist clinical sources.")
    ap.add_argument("--drop", action="store_true",
                    help="Drop and recreate both databases first.")
    args = ap.parse_args()

    print("MedAssist · seeding two clinical source systems\n")
    ensure_databases(args.drop)
    for db in DATABASES:
        apply_ddl(db)
    seed_formulary()
    seed_ehr()
    report_overlap()

    print("\n  Connection strings for Context Connect:")
    for db in DATABASES:
        u = _url_for(db)
        print(f"    {db:22} {u.render_as_string(hide_password=True)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

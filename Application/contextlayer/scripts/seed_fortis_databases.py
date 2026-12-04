"""
Seed the three relational source systems the Fortis demo reads from.

Run:
    python scripts/seed_fortis_databases.py [--drop] [--patients N]

**Three databases, not three schemas.** Each gets its own database on the same
server, so the platform connects to each with a distinct connection string —
which is what connecting to three separate enterprise systems actually looks
like. Three schemas in one database would let a connector join across them, and
the entire point of the demo is that it cannot.

    fortis_his       Hospital Information System   patient_id  ·  PAT-000145
    fortis_crm       Customer Relationship Mgmt    client_id   ·  CLI-88213
    fortis_billing   Billing / claims (ERP)        holder_name ·  "SHARMA, RAHUL"

**Foreign keys are declared inside each database and absent between them.** That
asymmetry is the fixture:

* *Within* a database, join rules are facts. ``visits.patient_id`` really does
  reference ``patients``, so the platform can read the join out of the catalogue
  rather than guessing it. Nothing about that needs a human.
* *Between* databases there is no constraint to read, because there is no
  constraint to be had. ``claims.visit_ref`` is a **plain text column** holding
  something that looks like a visit id, exactly as a billing system references a
  clinical system in practice. Linking those is inference, and inference is
  propose-only.

**Coverage is deliberately partial.** The CRM holds an ``external_ref`` that is
populated for only some contacts, and is *wrong* for one of them. A demo where
every record carries a clean foreign key proves nothing about reconciliation —
the interesting cases are the missing one, the mistyped one, and the one where
two people genuinely look the same.

Volume matters too. Eight canonical patients would make every overlap statistic
read 100%, which is not evidence of anything. Several hundred filler patients
with partial CRM coverage produce overlap percentages that are real measurements.
"""

from __future__ import annotations

import argparse
import random
import sys
from datetime import date, timedelta
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "helix" / "core"))

from fortis_fixture import (  # noqa: E402
    CLAIMS,
    DEPARTMENTS,
    DOCTORS,
    HOSPITALS,
    INSURERS,
    LAB_RESULTS,
    PATIENTS,
    PATIENTS_BY_KEY,
    POLICIES,
    VISITS,
)

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

DATABASES = ("fortis_his", "fortis_crm", "fortis_billing")
RNG = random.Random(20260807)


# ---------------------------------------------------------------------------
#  DDL — foreign keys declared WITHIN a system, never across
# ---------------------------------------------------------------------------
HIS_DDL = """
CREATE TABLE hospitals (
    hospital_id   text PRIMARY KEY,
    name          text NOT NULL,
    address       text NOT NULL,
    city          text NOT NULL
);

CREATE TABLE departments (
    department_id text PRIMARY KEY,
    name          text NOT NULL,
    hospital_id   text NOT NULL REFERENCES hospitals(hospital_id)
);

CREATE TABLE doctors (
    doctor_id       text PRIMARY KEY,
    full_name       text NOT NULL,
    specialisation  text NOT NULL,
    department_id   text NOT NULL REFERENCES departments(department_id),
    registration_no text NOT NULL UNIQUE
);

-- The clinical master record. `mrn` is what appears on paper; `patient_id` is
-- what the database joins on. Both are PHI, which the profiler should flag.
CREATE TABLE patients (
    patient_id  text PRIMARY KEY,
    mrn         text NOT NULL UNIQUE,
    full_name   text NOT NULL,
    date_of_birth date NOT NULL,
    gender      char(1) NOT NULL,
    city        text,
    phone       text,
    email       text,
    registered_on date NOT NULL,
    updated_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_patients_name ON patients(full_name);
CREATE INDEX idx_patients_dob  ON patients(date_of_birth);

CREATE TABLE visits (
    visit_id      text PRIMARY KEY,
    patient_id    text NOT NULL REFERENCES patients(patient_id),
    doctor_id     text NOT NULL REFERENCES doctors(doctor_id),
    department_id text NOT NULL REFERENCES departments(department_id),
    hospital_id   text NOT NULL REFERENCES hospitals(hospital_id),
    visit_date    date NOT NULL,
    diagnosis_code text,
    diagnosis_text text,
    is_admission  boolean NOT NULL DEFAULT false,
    length_of_stay_days integer NOT NULL DEFAULT 0,
    updated_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_visits_patient ON visits(patient_id);
CREATE INDEX idx_visits_date    ON visits(visit_date);

CREATE TABLE lab_results (
    result_id   text PRIMARY KEY,
    patient_id  text NOT NULL REFERENCES patients(patient_id),
    visit_id    text NOT NULL REFERENCES visits(visit_id),
    test_name   text NOT NULL,
    value       numeric(10,2) NOT NULL,
    unit        text NOT NULL,
    reference_range text,
    taken_on    date NOT NULL
);
CREATE INDEX idx_lab_patient ON lab_results(patient_id);

COMMENT ON TABLE  patients            IS 'Clinical master patient index. Contains PHI.';
COMMENT ON COLUMN patients.mrn        IS 'Medical Record Number printed on all documents.';
COMMENT ON COLUMN visits.diagnosis_code IS 'ICD-10 code as entered by the consultant.';
"""

CRM_DDL = """
CREATE TABLE accounts (
    account_id   text PRIMARY KEY,
    name         text NOT NULL,
    account_type text NOT NULL,
    city         text
);

-- A CRM contact. Note what is NOT here: no patient_id, no MRN. The CRM was
-- never told about them. Linking a contact to a patient is inference.
CREATE TABLE contacts (
    client_id     text PRIMARY KEY,
    display_name  text NOT NULL,
    email         text,
    phone         text,
    date_of_birth date,
    account_id    text REFERENCES accounts(account_id),
    lifecycle_stage text NOT NULL DEFAULT 'customer',
    -- Populated for SOME contacts, by a long-departed integration. One value in
    -- here is wrong. A pipeline that trusts it without checking inherits the
    -- error and reports high confidence.
    external_ref  text,
    created_on    date NOT NULL,
    updated_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_contacts_email ON contacts(email);
CREATE INDEX idx_contacts_name  ON contacts(display_name);

CREATE TABLE insurance_partners (
    partner_id text PRIMARY KEY,
    name       text NOT NULL,
    account_id text REFERENCES accounts(account_id),
    tier       text NOT NULL DEFAULT 'standard'
);

CREATE TABLE opportunities (
    opportunity_id text PRIMARY KEY,
    account_id     text NOT NULL REFERENCES accounts(account_id),
    contact_id     text REFERENCES contacts(client_id),
    title          text NOT NULL,
    amount         numeric(12,2),
    stage          text NOT NULL,
    opened_on      date NOT NULL
);

COMMENT ON TABLE  contacts             IS 'CRM contacts. Names are typed by staff, not registrars.';
COMMENT ON COLUMN contacts.external_ref IS 'Legacy link to the HIS. Sparse, and not verified.';
"""

BILLING_DDL = """
CREATE TABLE insurers (
    insurer_id  text PRIMARY KEY,
    name        text NOT NULL,
    room_rent_cap_pct numeric(4,2) NOT NULL,
    pre_existing_wait_months integer NOT NULL
);

-- The policy holder is a NAME and a DATE, as printed. No identifier links this
-- to a patient. This is the join the Fortis document assumes and no database
-- can make.
CREATE TABLE policies (
    policy_no    text PRIMARY KEY,
    insurer_id   text NOT NULL REFERENCES insurers(insurer_id),
    holder_name  text NOT NULL,
    holder_dob   date NOT NULL,
    sum_insured  integer NOT NULL,
    valid_from   date NOT NULL,
    valid_to     date NOT NULL
);
CREATE INDEX idx_policies_holder ON policies(holder_name);

CREATE TABLE claims (
    claim_id     text PRIMARY KEY,
    policy_no    text NOT NULL REFERENCES policies(policy_no),
    -- Plain text, deliberately. A billing system references a clinical system
    -- by a string somebody typed, not by a constraint. There is no FK to add
    -- here because the clinical system is a different database.
    visit_ref    text,
    amount_claimed integer NOT NULL,
    amount_settled integer,
    status       text NOT NULL CHECK (status IN ('pending','settled','rejected','queried')),
    raised_on    date NOT NULL,
    updated_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_claims_status ON claims(status);

CREATE TABLE invoices (
    invoice_id  text PRIMARY KEY,
    claim_id    text REFERENCES claims(claim_id),
    amount      integer NOT NULL,
    issued_on   date NOT NULL,
    settled_on  date
);

CREATE TABLE tariffs (
    procedure_code text PRIMARY KEY,
    description    text NOT NULL,
    department     text NOT NULL,
    package_amount integer NOT NULL,
    is_day_care    boolean NOT NULL DEFAULT false
);

COMMENT ON TABLE  policies          IS 'Insurance policies. Holder identified by name and DOB only.';
COMMENT ON COLUMN claims.visit_ref  IS 'Free-text reference into the HIS. Not a foreign key.';
"""

DDL = {"fortis_his": HIS_DDL, "fortis_crm": CRM_DDL, "fortis_billing": BILLING_DDL}


# ---------------------------------------------------------------------------
def _base_url():
    from app.config import get_settings  # noqa: PLC0415

    # The OWNER connection, not the application one: this script creates
    # databases and tables, which the application role deliberately cannot do.
    return make_url(get_settings().migration_database_url)


def _url_for(db: str):
    return _base_url().set(database=db)


def ensure_databases(drop: bool) -> None:
    """Create the three databases. ``CREATE DATABASE`` cannot run inside a
    transaction, hence AUTOCOMMIT."""
    admin = create_engine(_base_url().set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        existing = set(c.execute(text("SELECT datname FROM pg_database")).scalars())
        for db in DATABASES:
            if db in existing and drop:
                # Terminate stragglers first, or DROP blocks forever on a
                # connection somebody left open in a notebook.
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
        already = c.execute(text(
            "SELECT count(*) FROM information_schema.tables WHERE table_schema='public'"
        )).scalar()
        if already:
            print(f"  {db}: {already} tables already present — skipping DDL (use --drop to rebuild)")
            eng.dispose()
            return
        # The whole block in one call, deliberately. Splitting on ';' looks
        # obvious and is wrong — a semicolon inside a `--` comment or a string
        # literal cuts a statement in half. psycopg executes a multi-statement
        # script directly, which is both correct and one round trip instead of
        # twenty against a remote database.
        c.exec_driver_sql(DDL[db])
    n = _count_tables(db)
    print(f"  {db}: {n} tables created")
    eng.dispose()


def _count_tables(db: str) -> int:
    eng = create_engine(_url_for(db))
    with eng.connect() as c:
        n = c.execute(text(
            "SELECT count(*) FROM information_schema.tables WHERE table_schema='public'")).scalar()
    eng.dispose()
    return n


# ---------------------------------------------------------------------------
#  Filler population — so overlap statistics are measurements, not 8/8
# ---------------------------------------------------------------------------
def _filler_people(n: int) -> list[dict]:
    from faker import Faker

    fake = Faker("en_IN")
    Faker.seed(20260807)
    people = []
    for i in range(n):
        first, last = fake.first_name(), fake.last_name()
        dob = fake.date_between(date(1940, 1, 1), date(2008, 12, 31))
        people.append({
            "patient_id": f"PAT-{100000 + i:06d}",
            "mrn": f"MRN-{RNG.choice([2016,2017,2018,2019,2020,2021,2022,2023])}-{100000 + i:06d}",
            "full_name": f"{first} {last}",
            "dob": dob,
            "gender": RNG.choice("MF"),
            "city": fake.city(),
            "phone": f"+91 {RNG.randint(70000, 99999)} {RNG.randint(10000, 99999)}",
            "email": f"{first.lower()}.{last.lower()}{i}@example.in",
            "registered_on": fake.date_between(date(2016, 1, 1), date(2026, 1, 1)),
        })
    return people


def seed_his(filler: list[dict]) -> None:
    eng = create_engine(_url_for("fortis_his"))
    with eng.begin() as c:
        if c.execute(text("SELECT count(*) FROM patients")).scalar():
            print("  fortis_his: already populated — skipping")
            eng.dispose()
            return

        for hid, name, addr in HOSPITALS:
            c.execute(text("INSERT INTO hospitals VALUES (:i,:n,:a,:city)"),
                      {"i": hid, "n": name, "a": addr, "city": addr.split(",")[-2].strip()})
        for did, name, hid in DEPARTMENTS:
            c.execute(text("INSERT INTO departments VALUES (:i,:n,:h)"), {"i": did, "n": name, "h": hid})
        dept_of = {name: did for did, name, _ in DEPARTMENTS}
        for d in DOCTORS:
            c.execute(text("INSERT INTO doctors VALUES (:i,:n,:s,:d,:r)"), {
                "i": d.doctor_id, "n": d.full_name, "s": d.specialisation,
                "d": dept_of[d.department], "r": d.registration_no})

        # Canonical eight first, so their ids are the memorable ones.
        for p in PATIENTS:
            c.execute(text("""INSERT INTO patients
                (patient_id, mrn, full_name, date_of_birth, gender, city, phone, email, registered_on)
                VALUES (:pid,:mrn,:n,:dob,:g,:city,:ph,:em,:reg)"""), {
                "pid": p.his_id, "mrn": p.mrn, "n": p.full_name, "dob": p.dob,
                "g": p.gender, "city": p.city, "ph": p.phone_his, "em": p.email,
                "reg": p.dob + timedelta(days=RNG.randint(8000, 15000))})
        for f in filler:
            c.execute(text("""INSERT INTO patients
                (patient_id, mrn, full_name, date_of_birth, gender, city, phone, email, registered_on)
                VALUES (:patient_id,:mrn,:full_name,:dob,:gender,:city,:phone,:email,:registered_on)"""), f)

        for v in VISITS:
            p = PATIENTS_BY_KEY[v.patient_key]
            c.execute(text("""INSERT INTO visits
                (visit_id, patient_id, doctor_id, department_id, hospital_id, visit_date,
                 diagnosis_code, diagnosis_text, is_admission, length_of_stay_days)
                VALUES (:v,:p,:d,:dept,:h,:dt,:dc,:dx,:adm,:los)"""), {
                "v": v.visit_id, "p": p.his_id, "d": v.doctor_id,
                "dept": dept_of[v.department], "h": v.hospital_id, "dt": v.visit_date,
                "dc": v.diagnosis_code, "dx": v.diagnosis_text,
                "adm": v.is_admission, "los": v.length_of_stay_days})

        # Filler visits, so 'count visits per department' is a real distribution.
        codes = [("E11.9", "Type 2 diabetes mellitus without complications"),
                 ("I10", "Essential hypertension"),
                 ("J06.9", "Acute upper respiratory infection"),
                 ("M54.5", "Low back pain"),
                 ("Z01.6", "Radiological examination"),
                 ("K29.7", "Gastritis, unspecified"),
                 ("I50.9", "Heart failure, unspecified")]
        for i, f in enumerate(filler):
            for k in range(RNG.randint(0, 3)):
                d = RNG.choice(DOCTORS)
                code, txt = RNG.choice(codes)
                adm = RNG.random() < 0.18
                c.execute(text("""INSERT INTO visits
                    (visit_id, patient_id, doctor_id, department_id, hospital_id, visit_date,
                     diagnosis_code, diagnosis_text, is_admission, length_of_stay_days)
                    VALUES (:v,:p,:d,:dept,:h,:dt,:dc,:dx,:adm,:los)"""), {
                    "v": f"VIS-{600000 + i * 4 + k:06d}", "p": f["patient_id"], "d": d.doctor_id,
                    "dept": dept_of[d.department], "h": d.hospital.replace("Fortis ", "HOSP-")[:7]
                    if False else next(h for h, n, _ in HOSPITALS if n == d.hospital),
                    "dt": date(2026, RNG.randint(1, 6), RNG.randint(1, 28)),
                    "dc": code, "dx": txt, "adm": adm,
                    "los": RNG.randint(1, 9) if adm else 0})

        for l in LAB_RESULTS:
            p = PATIENTS_BY_KEY[l.patient_key]
            c.execute(text("""INSERT INTO lab_results
                (result_id, patient_id, visit_id, test_name, value, unit, reference_range, taken_on)
                VALUES (:r,:p,:v,:t,:val,:u,:ref,:d)"""), {
                "r": l.result_id, "p": p.his_id, "v": l.visit_id, "t": l.test_name,
                "val": l.value, "u": l.unit, "ref": l.reference_range, "d": l.taken_on})
    eng.dispose()
    print("  fortis_his: seeded")


def _crm_email(person: dict, rng: random.Random) -> str | None:
    """The address the CRM happens to hold.

    Real CRM contacts carry whatever address someone typed — frequently a
    personal one, occasionally a typo. If every CRM email were a copy of the
    clinical one, email would resolve identity outright and there would be
    nothing for the reconciler or the steward to do.
    """
    roll = rng.random()
    if roll < 0.15:
        return None
    if roll < 0.42:
        first = person["full_name"].split()[0].lower()
        last = person["full_name"].split()[-1].lower()
        # A personal address. Same person, entirely different string.
        return rng.choice([
            f"{first}{last}@gmail.com",
            f"{first}.{last}{rng.randint(1, 99)}@yahoo.in",
            f"{first[0]}{last}@outlook.com",
        ])
    return person["email"]


def seed_crm(filler: list[dict]) -> None:
    """CRM coverage is partial and one external_ref is wrong — on purpose."""
    eng = create_engine(_url_for("fortis_crm"))
    with eng.begin() as c:
        if c.execute(text("SELECT count(*) FROM contacts")).scalar():
            print("  fortis_crm: already populated — skipping")
            eng.dispose()
            return

        for i, (name, kind) in enumerate([
            ("Fortis Corporate Wellness", "corporate"),
            ("ICICI Lombard General Insurance", "insurer"),
            ("Star Health & Allied Insurance", "insurer"),
            ("HDFC ERGO General Insurance", "insurer"),
            ("Infosys Ltd — Employee Health", "corporate"),
            ("Tata Consultancy Services — Wellness", "corporate"),
        ]):
            c.execute(text("INSERT INTO accounts VALUES (:i,:n,:t,:c)"),
                      {"i": f"ACC-{100 + i}", "n": name, "t": kind, "c": "Gurugram"})
        for i, ins in enumerate(INSURERS):
            c.execute(text("INSERT INTO insurance_partners VALUES (:i,:n,:a,:t)"),
                      {"i": f"PTR-{10 + i}", "n": ins.name, "a": f"ACC-{101 + i}", "t": "preferred"})

        # ---- canonical contacts ------------------------------------------
        for p in PATIENTS:
            if p.crm_client_id is None:
                continue  # genuinely absent from the CRM — an inner join loses them
            ext = None
            if p.key == "rahul":
                ext = p.his_id                     # correct
            elif p.key == "fatima":
                ext = "PAT-000452"                 # WRONG — off by one, and confident
            c.execute(text("""INSERT INTO contacts
                (client_id, display_name, email, phone, date_of_birth, account_id,
                 lifecycle_stage, external_ref, created_on)
                VALUES (:cid,:n,:em,:ph,:dob,:acc,:ls,:ext,:c)"""), {
                "cid": p.crm_client_id, "n": p.name_in_crm or p.full_name,
                "em": p.email, "ph": p.phone_crm or p.phone_his, "dob": p.dob,
                "acc": f"ACC-{RNG.randint(100, 105)}", "ls": "customer",
                "ext": ext, "c": date(2024, RNG.randint(1, 12), RNG.randint(1, 28))})

        # ---- filler: only ~55% of patients exist in the CRM at all --------
        for i, f in enumerate(filler):
            if RNG.random() > 0.55:
                continue
            first = f["full_name"].split()[0]
            last = f["full_name"].split()[-1]
            # CRM names are typed by people: initials, missing surnames, case drift.
            display = RNG.choice([
                f["full_name"], f"{first} {last[0]}.", f"{first[0]}. {last}",
                f["full_name"].upper(), f"{last}, {first}",
            ])
            c.execute(text("""INSERT INTO contacts
                (client_id, display_name, email, phone, date_of_birth, account_id,
                 lifecycle_stage, external_ref, created_on)
                VALUES (:cid,:n,:em,:ph,:dob,:acc,:ls,:ext,:c)"""), {
                "cid": f"CLI-{200000 + i:06d}", "n": display,
                # Email is NOT a clean key, and a fixture that makes it one
                # tests nothing. Three populations, deliberately:
                #   ~58%  the same address the hospital holds  → matches
                #   ~27%  a personal address they gave to sales → same human,
                #         no match, and no way to tell from the value alone
                #   ~15%  no email at all
                "em": _crm_email(f, RNG),
                "ph": f["phone"] if RNG.random() > 0.2 else None,
                "dob": f["dob"] if RNG.random() > 0.15 else None,
                "acc": f"ACC-{RNG.randint(100, 105)}", "ls": RNG.choice(["customer", "lead", "customer"]),
                "ext": f["patient_id"] if RNG.random() < 0.22 else None,
                "c": date(2024, RNG.randint(1, 12), RNG.randint(1, 28))})
        # Opportunities — corporate wellness deals, so the CRM has something
        # that is genuinely CRM-shaped rather than a patient list in disguise.
        contact_ids = list(c.execute(text(
            "SELECT client_id FROM contacts ORDER BY client_id LIMIT 60")).scalars())
        for i, cid in enumerate(contact_ids[:40]):
            c.execute(text("""INSERT INTO opportunities
                (opportunity_id, account_id, contact_id, title, amount, stage, opened_on)
                VALUES (:o,:a,:c,:t,:amt,:s,:d)"""), {
                "o": f"OPP-{5000 + i}", "a": f"ACC-{RNG.randint(100, 105)}", "c": cid,
                "t": RNG.choice([
                    "Annual health check package", "Corporate wellness renewal",
                    "Executive screening programme", "Maternity cover extension",
                    "Cashless network onboarding"]),
                "amt": RNG.choice([120000, 250000, 480000, 90000, 1500000]),
                "s": RNG.choice(["qualification", "proposal", "negotiation", "closed_won", "closed_lost"]),
                "d": date(2025, RNG.randint(1, 12), RNG.randint(1, 28))})
    eng.dispose()
    print("  fortis_crm: seeded")


def seed_billing() -> None:
    eng = create_engine(_url_for("fortis_billing"))
    with eng.begin() as c:
        if c.execute(text("SELECT count(*) FROM policies")).scalar():
            print("  fortis_billing: already populated — skipping")
            eng.dispose()
            return

        for ins in INSURERS:
            c.execute(text("INSERT INTO insurers VALUES (:i,:n,:cap,:w)"), {
                "i": ins.insurer_id, "n": ins.name,
                "cap": ins.room_rent_cap_pct, "w": ins.pre_existing_wait_months})
        for pol in POLICIES:
            p = PATIENTS_BY_KEY[pol.patient_key]
            c.execute(text("""INSERT INTO policies
                (policy_no, insurer_id, holder_name, holder_dob, sum_insured, valid_from, valid_to)
                VALUES (:pn,:i,:hn,:hd,:si,:vf,:vt)"""), {
                # The SHOUTED policy spelling, not the clinical one.
                "pn": pol.policy_no, "i": pol.insurer_id, "hn": p.name_on_policy,
                "hd": p.dob, "si": pol.sum_insured, "vf": pol.valid_from, "vt": pol.valid_to})
        for cl in CLAIMS:
            c.execute(text("""INSERT INTO claims
                (claim_id, policy_no, visit_ref, amount_claimed, amount_settled, status, raised_on)
                VALUES (:c,:p,:v,:ac,:as_,:s,:r)"""), {
                "c": cl.claim_id, "p": cl.policy_no, "v": cl.visit_id,
                "ac": cl.amount_claimed, "as_": cl.amount_settled,
                "s": cl.status, "r": cl.raised_on})
            if cl.amount_settled:
                c.execute(text("INSERT INTO invoices VALUES (:i,:c,:a,:d,:s)"), {
                    "i": cl.claim_id.replace("CLM", "INV"), "c": cl.claim_id,
                    "a": cl.amount_settled, "d": cl.raised_on,
                    "s": cl.raised_on + timedelta(days=RNG.randint(10, 40))})
        for code, desc, dept, amt, day in [
            ("PROC-0101", "Craniotomy, supratentorial", "Neurology", 480000, False),
            ("PROC-0142", "MRI brain with contrast", "Radiology", 18000, True),
            ("PROC-0207", "Appendicectomy, laparoscopic", "Surgery", 118000, False),
            ("PROC-0311", "Coronary angiography", "Cardiology", 42000, True),
            ("PROC-0355", "MRI lumbar spine", "Radiology", 16500, True),
            ("PROC-0402", "Chemotherapy cycle, day care", "Oncology", 62000, True),
            ("PROC-0470", "HbA1c and fasting profile", "Internal Medicine", 1800, True),
        ]:
            c.execute(text("INSERT INTO tariffs VALUES (:c,:d,:dept,:a,:day)"),
                      {"c": code, "d": desc, "dept": dept, "a": amt, "day": day})
    eng.dispose()
    print("  fortis_billing: seeded")


# ---------------------------------------------------------------------------
def report() -> None:
    print("\n" + "=" * 74)
    print("CENSUS")
    print("=" * 74)
    for db in DATABASES:
        eng = create_engine(_url_for(db))
        with eng.connect() as c:
            tables = c.execute(text(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema='public' ORDER BY 1")).scalars().all()
            fks = c.execute(text(
                "SELECT count(*) FROM information_schema.table_constraints "
                "WHERE constraint_type='FOREIGN KEY' AND table_schema='public'")).scalar()
            print(f"\n  {db}  ({fks} declared foreign keys)")
            for t in tables:
                n = c.execute(text(f"SELECT count(*) FROM {t}")).scalar()
                print(f"    {t:22} {n:>7,}")
        eng.dispose()

    print("\n" + "=" * 74)
    print("CROSS-SOURCE OVERLAP — measured, and this is what the reconciler faces")
    print("=" * 74)
    his = create_engine(_url_for("fortis_his"))
    crm = create_engine(_url_for("fortis_crm"))
    with his.connect() as h, crm.connect() as m:
        n_pat = h.execute(text("SELECT count(*) FROM patients")).scalar()
        n_con = m.execute(text("SELECT count(*) FROM contacts")).scalar()
        pat_emails = {e for e in h.execute(text(
            "SELECT lower(email) FROM patients WHERE email IS NOT NULL")).scalars()}
        con_emails = {e for e in m.execute(text(
            "SELECT lower(email) FROM contacts WHERE email IS NOT NULL")).scalars()}
        shared = pat_emails & con_emails
        with_ext = m.execute(text(
            "SELECT count(*) FROM contacts WHERE external_ref IS NOT NULL")).scalar()
        print(f"  HIS patients                 {n_pat:>7,}")
        print(f"  CRM contacts                 {n_con:>7,}")
        print(f"  email present in HIS         {len(pat_emails):>7,}")
        print(f"  email present in CRM         {len(con_emails):>7,}")
        print(f"  emails in BOTH               {len(shared):>7,}")
        print(f"  CRM rows carrying external_ref {with_ext:>5,}   "
              f"({with_ext / max(1, n_con) * 100:.1f}% — and one of them is wrong)")
        print()
        # State the number from BOTH sides. Quoting only the CRM-side percentage
        # flatters the fixture: what matters for Patients-360 is how many
        # PATIENTS can be resolved, and most patients are not in the CRM at all.
        print(f"  resolvable by email, as a share of CRM contacts   "
              f"{len(shared) / max(1, n_con) * 100:5.1f}%")
        print(f"  resolvable by email, as a share of HIS patients   "
              f"{len(shared) / max(1, n_pat) * 100:5.1f}%")
        print()
        print(f"  → email resolves {len(shared)} of {n_pat} patients. The remaining "
              f"{n_pat - len(shared)} are")
        print("    either absent from the CRM, carry a personal address instead, or")
        print("    have no email at all — and need name + date of birth + a human.")
    his.dispose()
    crm.dispose()

    print("\n" + "=" * 74)
    print("CONNECTION STRINGS (for the connector catalogue)")
    print("=" * 74)
    for db in DATABASES:
        u = _url_for(db)
        print(f"  {db:16} {u.render_as_string(hide_password=True)}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Seed the Fortis relational sources.")
    ap.add_argument("--drop", action="store_true", help="drop and rebuild the databases")
    ap.add_argument("--patients", type=int, default=400, help="filler patients (default 400)")
    args = ap.parse_args()

    print("Fortis relational sources\n")
    print("databases")
    ensure_databases(args.drop)
    print("\nschema")
    for db in DATABASES:
        apply_ddl(db)
    print("\ndata")
    filler = _filler_people(args.patients)
    seed_his(filler)
    seed_crm(filler)
    seed_billing()
    report()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

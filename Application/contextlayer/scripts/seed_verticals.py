"""
Three verticals, seeded as real databases: HR, Finance, IT Service Management.

The Fortis lake proves the platform on healthcare. These prove it is not a
healthcare product — the same connectors, the same reconciler, the same rules
engine, against three domains that share nothing but a shape.

Each vertical carries a **deliberate difficulty**, because a fixture where
everything lines up proves only that nothing was tested:

* **HR** — the same person appears in payroll as `EMP0042` and in the HRIS as
  `42`, so the identity match needs a transformation rather than an equality.
  A reconciler that only finds exact overlaps reports 0% and is wrong.
* **Finance** — two systems both hold `amount`, one in paise and one in rupees.
  The values overlap numerically and mean different things, which is the
  format-conflict case that a naive value-overlap match gets confidently wrong.
* **IT** — `Ticket.status` and `Change.status` share a name and share values
  (`open`, `closed`), and are unrelated. This is the **semantic collision** that
  exists to BLOCK a merge, and the case a name-matcher gets backwards.

Run:
    python scripts/seed_verticals.py
"""

from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "helix" / "core"))

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

from sqlalchemy import create_engine, text as T  # noqa: E402


def _admin_url() -> str:
    import os

    raw = os.environ.get("HELIX_MIGRATION_DATABASE_URL") or ""
    if not raw:
        for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("HELIX_MIGRATION_DATABASE_URL="):
                raw = line.split("=", 1)[1].strip().strip('"').strip("'")
                break
    # The platform runs psycopg 3; a bare `postgresql://` URL maps to psycopg2,
    # which is absent. Left alone this surfaces as "No module named 'psycopg2'"
    # — an error that names a package nobody asked for.
    if raw.startswith("postgresql://"):
        raw = raw.replace("postgresql://", "postgresql+psycopg://", 1)
    elif raw.startswith("postgres://"):
        raw = raw.replace("postgres://", "postgresql+psycopg://", 1)
    return raw


def _url_for(db: str) -> str:
    base = _admin_url()
    head, _, tail = base.rpartition("/")
    query = tail.split("?", 1)[1] if "?" in tail else ""
    return f"{head}/{db}" + (f"?{query}" if query else "")


DATABASES = {
    # ---- HR --------------------------------------------------------------
    "helix_hr_payroll": [
        """CREATE TABLE IF NOT EXISTS employees (
            emp_code      text PRIMARY KEY,
            full_name     text NOT NULL,
            grade         text NOT NULL,
            department    text NOT NULL,
            annual_ctc    numeric(12,2) NOT NULL,
            work_email    text,
            date_of_join  date NOT NULL,
            status        text NOT NULL DEFAULT 'active'
        )""",
        """CREATE TABLE IF NOT EXISTS payslips (
            payslip_id    serial PRIMARY KEY,
            emp_code      text NOT NULL REFERENCES employees(emp_code),
            period        date NOT NULL,
            gross         numeric(12,2) NOT NULL,
            deductions    numeric(12,2) NOT NULL,
            net_paid      numeric(12,2) NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS grade_bands (
            grade         text PRIMARY KEY,
            min_ctc       numeric(12,2) NOT NULL,
            max_ctc       numeric(12,2) NOT NULL,
            approval_limit numeric(12,2) NOT NULL
        )""",
    ],
    "helix_hr_hris": [
        """CREATE TABLE IF NOT EXISTS people (
            person_id     integer PRIMARY KEY,
            display_name  text NOT NULL,
            email         text,
            manager_id    integer REFERENCES people(person_id),
            cost_centre   text NOT NULL,
            location      text NOT NULL,
            employment_type text NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS absences (
            absence_id    serial PRIMARY KEY,
            person_id     integer NOT NULL REFERENCES people(person_id),
            kind          text NOT NULL,
            starts_on     date NOT NULL,
            ends_on       date NOT NULL,
            approved      boolean NOT NULL DEFAULT false
        )""",
    ],
    # ---- Finance ---------------------------------------------------------
    "helix_fin_ledger": [
        """CREATE TABLE IF NOT EXISTS invoices (
            invoice_no    text PRIMARY KEY,
            vendor_name   text NOT NULL,
            vendor_gstin  text,
            amount_paise  bigint NOT NULL,
            currency      text NOT NULL DEFAULT 'INR',
            raised_on     date NOT NULL,
            approver_code text,
            state         text NOT NULL DEFAULT 'pending'
        )""",
        """CREATE TABLE IF NOT EXISTS cost_centres (
            code          text PRIMARY KEY,
            name          text NOT NULL,
            owner_email   text,
            annual_budget_paise bigint NOT NULL
        )""",
    ],
    "helix_fin_procurement": [
        """CREATE TABLE IF NOT EXISTS purchase_orders (
            po_number     text PRIMARY KEY,
            supplier      text NOT NULL,
            supplier_gstin text,
            amount        numeric(14,2) NOT NULL,
            raised_by     text,
            raised_on     date NOT NULL,
            status        text NOT NULL DEFAULT 'open'
        )""",
    ],
    # ---- IT --------------------------------------------------------------
    "helix_it_servicedesk": [
        """CREATE TABLE IF NOT EXISTS tickets (
            ticket_id     text PRIMARY KEY,
            summary       text NOT NULL,
            requester_email text,
            assigned_to   text,
            priority      text NOT NULL,
            status        text NOT NULL,
            opened_at     timestamptz NOT NULL,
            closed_at     timestamptz
        )""",
        """CREATE TABLE IF NOT EXISTS changes (
            change_id     text PRIMARY KEY,
            title         text NOT NULL,
            risk          text NOT NULL,
            status        text NOT NULL,
            scheduled_for date,
            requested_by  text
        )""",
        """CREATE TABLE IF NOT EXISTS services (
            service_code  text PRIMARY KEY,
            name          text NOT NULL,
            tier          text NOT NULL,
            owner_email   text
        )""",
    ],
}


#: Vendors, shared between the ledger and procurement.
#:
#: Fifteen rather than three: value-overlap measurement refuses to report a
#: percentage over fewer than eight distinct values, and it is right to — two
#: values overlapping one another is "50%" and means nothing. A fixture with
#: three vendors therefore exercises the refusal, not the measurement, and the
#: measurement is the thing under test.
#:
#: Twelve appear in BOTH systems and three only in the ledger, so the expected
#: overlap is 80% rather than a suspiciously perfect 100 — the exceptions are
#: what a reviewer actually inspects.
VENDORS = [
    ("Zenith Cloud Services", "29AABCZ1234M1Z5"),
    ("Nimbus Infra Pvt Ltd", "27AACCN5678K1Z2"),
    ("Orion Consulting LLP", "07AADFO9012L1Z8"),
    ("Meridian Logistics", "24AAECM3456N1Z1"),
    ("Helios Facilities", "33AAFCH7890P1Z4"),
    ("Cobalt Security Systems", "19AAGCC2345Q1Z7"),
    ("Vertex Staffing", "36AAHCV6789R1Z3"),
    ("Lumen Print Solutions", "06AAICL0123S1Z9"),
    ("Aster Travel Desk", "32AAJCA4567T1Z6"),
    ("Quanta Analytics", "09AAKCQ8901U1Z2"),
    ("Ridgeline Legal", "21AALCR2345V1Z8"),
    ("Solaris Energy", "23AAMCS6789W1Z5"),
    # Ledger-only: an invoice raised against a vendor procurement never saw,
    # which is the exception a reviewer wants named.
    ("Kestrel Maintenance", "10AANCK0123X1Z1"),
    ("Ivory Catering", "18AAOCI4567Y1Z7"),
    ("Delta Translations", "05AAPCD8901Z1Z4"),
]

GRADES = [
    ("G4", 600_000, 1_200_000, 100_000),
    ("G5", 1_200_000, 2_000_000, 500_000),
    ("G6", 2_000_000, 3_500_000, 900_000),
    ("G7", 3_500_000, 6_000_000, 2_500_000),
]

PEOPLE = [
    (42, "Karthik Raman", "karthik.raman@pwc.example", None, "CC-ENG", "Bengaluru", "G6"),
    (43, "Meera Iyer", "meera.iyer@pwc.example", 42, "CC-ENG", "Bengaluru", "G7"),
    (44, "Rohit Sharma", "rohit.sharma@pwc.example", 43, "CC-FIN", "Mumbai", "G5"),
    (45, "Anita Desai", "anita.desai@pwc.example", 43, "CC-FIN", "Mumbai", "G6"),
    (46, "Vikram Nair", "vikram.nair@pwc.example", 42, "CC-ENG", "Chennai", "G4"),
    (47, "Priya Menon", "priya.menon@pwc.example", 42, "CC-IT", "Bengaluru", "G5"),
    (48, "Arjun Rao", "arjun.rao@pwc.example", 47, "CC-IT", "Hyderabad", "G4"),
    (49, "Sneha Kulkarni", "sneha.kulkarni@pwc.example", 45, "CC-FIN", "Pune", "G5"),
]


def seed() -> int:
    admin = create_engine(_admin_url(), isolation_level="AUTOCOMMIT")

    print("Creating databases")
    with admin.connect() as c:
        for db in DATABASES:
            exists = c.execute(T("SELECT 1 FROM pg_database WHERE datname = :d"),
                               {"d": db}).scalar()
            if not exists:
                c.exec_driver_sql(f'CREATE DATABASE "{db}"')
            print(f"  {db:<26} {'created' if not exists else 'present'}")

    for db, ddl in DATABASES.items():
        eng = create_engine(_url_for(db))
        with eng.begin() as c:
            for statement in ddl:
                c.exec_driver_sql(statement)
        eng.dispose()

    # ---- HR ------------------------------------------------------------
    print("\nHR")
    eng = create_engine(_url_for("helix_hr_payroll"))
    with eng.begin() as c:
        c.exec_driver_sql("TRUNCATE payslips, employees, grade_bands CASCADE")
        for g, lo, hi, lim in GRADES:
            c.execute(T("INSERT INTO grade_bands VALUES (:g,:lo,:hi,:lim)"),
                      {"g": g, "lo": lo, "hi": hi, "lim": lim})
        for pid, name, email, _mgr, cc, _loc, grade in PEOPLE:
            band = next(b for b in GRADES if b[0] == grade)
            ctc = (band[1] + band[2]) / 2
            c.execute(T(
                "INSERT INTO employees (emp_code, full_name, grade, department,"
                " annual_ctc, work_email, date_of_join) "
                "VALUES (:code,:n,:g,:d,:ctc,:e,:doj)"),
                # The deliberate difficulty: payroll writes EMP0042, the HRIS
                # writes 42. An equality match reports 0% and is wrong.
                {"code": f"EMP{pid:04d}", "n": name, "g": grade, "d": cc,
                 "ctc": ctc, "e": email,
                 "doj": date(2021, 1, 1) + timedelta(days=pid * 37)})
            for m in range(1, 4):
                gross = ctc / 12
                c.execute(T(
                    "INSERT INTO payslips (emp_code, period, gross, deductions,"
                    " net_paid) VALUES (:c,:p,:g,:d,:n)"),
                    {"c": f"EMP{pid:04d}", "p": date(2026, m, 1), "g": gross,
                     "d": gross * 0.18, "n": gross * 0.82})
        print(f"  helix_hr_payroll     {len(PEOPLE)} employees, "
              f"{len(PEOPLE) * 3} payslips, {len(GRADES)} grade bands")
    eng.dispose()

    eng = create_engine(_url_for("helix_hr_hris"))
    with eng.begin() as c:
        c.exec_driver_sql("TRUNCATE absences, people CASCADE")
        for pid, name, email, mgr, cc, loc, _g in PEOPLE:
            c.execute(T(
                "INSERT INTO people (person_id, display_name, email, manager_id,"
                " cost_centre, location, employment_type) "
                "VALUES (:i,:n,:e,:m,:cc,:l,'permanent')"),
                {"i": pid, "n": name, "e": email, "m": mgr, "cc": cc, "l": loc})
        for pid, *_ in PEOPLE[:5]:
            c.execute(T(
                "INSERT INTO absences (person_id, kind, starts_on, ends_on,"
                " approved) VALUES (:p,'annual_leave',:s,:e,true)"),
                {"p": pid, "s": date(2026, 3, 2), "e": date(2026, 3, 6)})
        print(f"  helix_hr_hris        {len(PEOPLE)} people, 5 absences "
              f"(email overlaps payroll 100%; the ID does not)")
    eng.dispose()

    # ---- Finance -------------------------------------------------------
    print("\nFinance")
    eng = create_engine(_url_for("helix_fin_ledger"))
    with eng.begin() as c:
        c.exec_driver_sql("TRUNCATE invoices, cost_centres CASCADE")
        for code, name in (("CC-ENG", "Engineering"), ("CC-FIN", "Finance"),
                           ("CC-IT", "IT Operations")):
            c.execute(T("INSERT INTO cost_centres VALUES (:c,:n,:e,:b)"),
                      {"c": code, "n": name,
                       "e": f"{code.lower()}.owner@pwc.example",
                       "b": 500_000_000})
        for i, (v, gstin) in enumerate(VENDORS, start=1):
            c.execute(T(
                "INSERT INTO invoices (invoice_no, vendor_name, vendor_gstin,"
                " amount_paise, raised_on, approver_code, state) "
                "VALUES (:no,:v,:g,:a,:d,:ap,:s)"),
                # PAISE. The procurement system holds RUPEES. The values overlap
                # numerically and mean different things by a factor of 100 —
                # the format conflict a naive overlap match gets wrong.
                {"no": f"INV-2026-{i:04d}", "v": v, "g": gstin,
                 "a": (150_000 + i * 37_000) * 100,
                 "d": date(2026, 2, 1) + timedelta(days=i * 3),
                 "ap": f"EMP{PEOPLE[i % len(PEOPLE)][0]:04d}",
                 "s": "approved" if i % 3 else "pending"})
        print(f"  helix_fin_ledger     {len(VENDORS)} invoices (amounts in PAISE), "
              f"3 cost centres")
    eng.dispose()

    eng = create_engine(_url_for("helix_fin_procurement"))
    with eng.begin() as c:
        c.exec_driver_sql("TRUNCATE purchase_orders CASCADE")
        # The first twelve only: three ledger vendors are deliberately absent
        # from procurement, so the overlap is 80% and the exceptions are real.
        for i, (v, gstin) in enumerate(VENDORS[:12], start=1):
            c.execute(T(
                "INSERT INTO purchase_orders (po_number, supplier,"
                " supplier_gstin, amount, raised_by, raised_on, status) "
                "VALUES (:po,:s,:g,:a,:r,:d,:st)"),
                {"po": f"PO-2026-{i:04d}", "s": v, "g": gstin,
                 "a": 150_000 + i * 37_000,       # RUPEES
                 "r": PEOPLE[i % len(PEOPLE)][2],
                 "d": date(2026, 1, 15) + timedelta(days=i * 5),
                 "st": "open" if i % 2 else "closed"})
        print("  helix_fin_procurement 12 POs (amounts in RUPEES — the same "
              "money, a hundred times smaller;")
        print("                        3 ledger vendors are absent here, so the "
              "overlap is 80%, not 100%)")
    eng.dispose()

    # ---- IT ------------------------------------------------------------
    print("\nIT Service Management")
    eng = create_engine(_url_for("helix_it_servicedesk"))
    with eng.begin() as c:
        c.exec_driver_sql("TRUNCATE tickets, changes, services CASCADE")
        for code, name, tier in (("SVC-PAY", "Payroll Platform", "tier_1"),
                                 ("SVC-ERP", "Finance ERP", "tier_1"),
                                 ("SVC-VPN", "Remote Access", "tier_2")):
            c.execute(T("INSERT INTO services VALUES (:c,:n,:t,:e)"),
                      {"c": code, "n": name, "t": tier,
                       "e": "priya.menon@pwc.example"})
        from datetime import datetime, timezone

        for i in range(1, 13):
            person = PEOPLE[i % len(PEOPLE)]
            c.execute(T(
                "INSERT INTO tickets (ticket_id, summary, requester_email,"
                " assigned_to, priority, status, opened_at, closed_at) "
                "VALUES (:t,:s,:r,:a,:p,:st,:o,:c)"),
                {"t": f"INC-{4000 + i}", "s": f"Access issue on service {i}",
                 "r": person[2], "a": "arjun.rao@pwc.example",
                 "p": ["P1", "P2", "P3"][i % 3],
                 # Shares BOTH its name and its values with changes.status,
                 # and means something entirely different.
                 "st": ["open", "in_progress", "closed"][i % 3],
                 "o": datetime(2026, 2, 1 + (i % 20), 9, 0, tzinfo=timezone.utc),
                 "c": None})
        for i in range(1, 7):
            c.execute(T(
                "INSERT INTO changes (change_id, title, risk, status,"
                " scheduled_for, requested_by) VALUES (:c,:t,:r,:s,:d,:b)"),
                {"c": f"CHG-{900 + i}", "t": f"Upgrade component {i}",
                 "r": ["low", "medium", "high"][i % 3],
                 "s": ["open", "closed"][i % 2],
                 "d": date(2026, 3, i + 1), "b": "priya.menon@pwc.example"})
        print("  helix_it_servicedesk 12 tickets, 6 changes, 3 services")
        print("                       (tickets.status and changes.status share "
              "a name AND values, and are unrelated)")
    eng.dispose()

    print("\n" + "=" * 74)
    print("  Three verticals seeded, each carrying a deliberate difficulty:")
    print("    HR      · EMP0042 vs 42          — needs a transformation, not equality")
    print("    Finance · paise vs rupees        — a format conflict, not a match")
    print("    IT      · status vs status       — a semantic collision that must BLOCK a merge")
    print("=" * 74)
    return 0


if __name__ == "__main__":
    raise SystemExit(seed())

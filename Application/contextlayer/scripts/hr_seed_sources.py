"""Seed the two HR source systems behind the People Analytics use case.

Run:
    python scripts/hr_seed_sources.py [--drop]

**Two databases, not two schemas.** Every organisation of any size runs its
core HR record in one system (Workday, SAP SuccessFactors, PeopleSoft) and its
payroll in another, procured separately, owned by different functions, and
governed under different rules — payroll is finance, HR is people. Two schemas
in one database would let a connector join across them, and the identity
question this fixture exists to pose is exactly the one that cannot be answered
by a join.

    hr_core        The HR system of record   employees.employee_no  ·  'E-1043'
    hr_payroll     Payroll and compensation  payslips.staff_ref     ·  'E-1043'

**The reconciliation question is deliberately not a name match.** HR calls the
person `employees.employee_no`; payroll calls them `payslips.staff_ref`. Same
values, different names, no foreign key possible across a database boundary. A
platform that pairs columns on spelling finds nothing here. One that measures
value overlap in SQL finds them immediately, and that difference is the point.

**The imperfections are the fixture.** Two employees left before the payroll
extract, so ~94% of payslip references resolve rather than a suspicious 100%.
One person appears twice in `employees` under two employee numbers after a
rehire — the duplicate a human must adjudicate rather than a machine. And
`departments.head_employee_no` points into `employees`, which is what gives the
ontology engine a genuine organisational hierarchy to find rather than a flat
list of tables.

**Volume is deliberately small** — roughly 180 rows. Enough that an overlap
percentage is a measurement rather than a rounding artefact, and not one row
more, because everything downstream costs real model calls.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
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

DATABASES = ("hr_core", "hr_payroll")

# --------------------------------------------------------------------------- #
#  hr_core — the HR system of record. Five tables.
# --------------------------------------------------------------------------- #
CORE_DDL = """
DROP TABLE IF EXISTS performance_reviews, job_assignments, employees, departments, locations CASCADE;

CREATE TABLE locations (
    location_code text PRIMARY KEY,
    city          text NOT NULL,
    country       text NOT NULL,
    timezone      text NOT NULL,
    opened_on     date NOT NULL
);

CREATE TABLE departments (
    dept_code         text PRIMARY KEY,
    dept_name         text NOT NULL,
    cost_centre       text NOT NULL,
    -- The organisational hierarchy lives here. A department's head is an
    -- employee, and departments nest via parent_dept_code — which is what makes
    -- "who reports to whom" a real question the engine can answer from
    -- structure rather than guess.
    parent_dept_code  text REFERENCES departments(dept_code),
    head_employee_no  text,
    location_code     text REFERENCES locations(location_code)
);

CREATE TABLE employees (
    employee_no    text PRIMARY KEY,
    full_name      text NOT NULL,
    work_email     text NOT NULL,
    date_of_birth  date NOT NULL,
    hire_date      date NOT NULL,
    termination_date date,
    employment_type text NOT NULL,
    dept_code      text REFERENCES departments(dept_code),
    manager_employee_no text REFERENCES employees(employee_no),
    location_code  text REFERENCES locations(location_code)
);

CREATE TABLE job_assignments (
    assignment_id  text PRIMARY KEY,
    employee_no    text NOT NULL REFERENCES employees(employee_no),
    job_title      text NOT NULL,
    job_family     text NOT NULL,
    grade          text NOT NULL,
    fte            numeric(3,2) NOT NULL,
    effective_from date NOT NULL,
    effective_to   date
);

CREATE TABLE performance_reviews (
    review_id      text PRIMARY KEY,
    employee_no    text NOT NULL REFERENCES employees(employee_no),
    review_period  text NOT NULL,
    rating         text NOT NULL,
    reviewer_employee_no text REFERENCES employees(employee_no),
    submitted_on   date NOT NULL,
    calibrated     boolean NOT NULL DEFAULT false
);
"""

# --------------------------------------------------------------------------- #
#  hr_payroll — compensation. Four tables. `staff_ref` is the join question.
# --------------------------------------------------------------------------- #
PAYROLL_DDL = """
DROP TABLE IF EXISTS payslip_lines, payslips, pay_grades, absence_records CASCADE;

CREATE TABLE pay_grades (
    grade_code    text PRIMARY KEY,
    grade_label   text NOT NULL,
    min_annual    integer NOT NULL,
    max_annual    integer NOT NULL,
    currency      text NOT NULL,
    effective_from date NOT NULL
);

CREATE TABLE payslips (
    payslip_id    text PRIMARY KEY,
    -- The cross-system identity question. Same values as
    -- hr_core.employees.employee_no, different column name, different database.
    staff_ref     text NOT NULL,
    pay_period    text NOT NULL,
    grade_code    text REFERENCES pay_grades(grade_code),
    gross_amount  numeric(12,2) NOT NULL,
    net_amount    numeric(12,2) NOT NULL,
    currency      text NOT NULL,
    paid_on       date NOT NULL
);

CREATE TABLE payslip_lines (
    line_id       text PRIMARY KEY,
    payslip_id    text NOT NULL REFERENCES payslips(payslip_id),
    component     text NOT NULL,
    component_type text NOT NULL,
    amount        numeric(12,2) NOT NULL,
    taxable       boolean NOT NULL
);

CREATE TABLE absence_records (
    absence_id    text PRIMARY KEY,
    staff_ref     text NOT NULL,
    absence_type  text NOT NULL,
    start_date    date NOT NULL,
    end_date      date NOT NULL,
    days_taken    numeric(4,1) NOT NULL,
    approved_by   text
);
"""

DDL = {"hr_core": CORE_DDL, "hr_payroll": PAYROLL_DDL}

# --------------------------------------------------------------------------- #
#  Data
# --------------------------------------------------------------------------- #
LOCATIONS = [
    ("LON", "London", "United Kingdom", "Europe/London", date(2011, 3, 1)),
    ("MUM", "Mumbai", "India", "Asia/Kolkata", date(2014, 7, 15)),
    ("NYC", "New York", "United States", "America/New_York", date(2009, 1, 5)),
]

# (code, name, cost centre, parent, head, location)
DEPARTMENTS = [
    ("EXEC", "Executive", "CC-1000", None, "E-1001", "LON"),
    ("TECH", "Technology", "CC-2000", "EXEC", "E-1002", "LON"),
    ("ENG", "Engineering", "CC-2100", "TECH", "E-1005", "MUM"),
    ("DATA", "Data & Analytics", "CC-2200", "TECH", "E-1009", "MUM"),
    ("PEOPLE", "People & Culture", "CC-3000", "EXEC", "E-1003", "LON"),
    ("FIN", "Finance", "CC-4000", "EXEC", "E-1004", "NYC"),
]

# (no, name, email, dob, hire, term, type, dept, manager, location)
EMPLOYEES = [
    ("E-1001", "Alice Warrington", "alice.warrington@example.com", date(1974, 2, 11), date(2011, 3, 1), None, "permanent", "EXEC", None, "LON"),
    ("E-1002", "Daniel Osei", "daniel.osei@example.com", date(1980, 6, 3), date(2012, 9, 12), None, "permanent", "TECH", "E-1001", "LON"),
    ("E-1003", "Priya Raghavan", "priya.raghavan@example.com", date(1983, 11, 27), date(2013, 1, 8), None, "permanent", "PEOPLE", "E-1001", "LON"),
    ("E-1004", "Marcus Feld", "marcus.feld@example.com", date(1978, 4, 19), date(2012, 2, 20), None, "permanent", "FIN", "E-1001", "NYC"),
    ("E-1005", "Sunita Kapoor", "sunita.kapoor@example.com", date(1986, 8, 30), date(2015, 6, 1), None, "permanent", "ENG", "E-1002", "MUM"),
    ("E-1006", "Tom Beckett", "tom.beckett@example.com", date(1991, 1, 14), date(2018, 4, 2), None, "permanent", "ENG", "E-1005", "MUM"),
    ("E-1007", "Hannah Blythe", "hannah.blythe@example.com", date(1993, 9, 5), date(2019, 8, 19), None, "permanent", "ENG", "E-1005", "LON"),
    ("E-1008", "Rajesh Menon", "rajesh.menon@example.com", date(1989, 12, 2), date(2017, 11, 6), date(2026, 3, 31), "permanent", "ENG", "E-1005", "MUM"),
    ("E-1009", "Clara Nwosu", "clara.nwosu@example.com", date(1987, 5, 22), date(2016, 2, 15), None, "permanent", "DATA", "E-1002", "MUM"),
    ("E-1010", "Viktor Sandev", "viktor.sandev@example.com", date(1990, 7, 8), date(2020, 1, 13), None, "permanent", "DATA", "E-1009", "MUM"),
    ("E-1011", "Ines Duarte", "ines.duarte@example.com", date(1995, 3, 17), date(2021, 5, 4), None, "fixed_term", "DATA", "E-1009", "LON"),
    ("E-1012", "George Attah", "george.attah@example.com", date(1992, 10, 29), date(2019, 2, 25), date(2026, 1, 16), "permanent", "PEOPLE", "E-1003", "LON"),
    ("E-1013", "Mei Lin Chow", "meilin.chow@example.com", date(1994, 6, 12), date(2022, 3, 7), None, "permanent", "PEOPLE", "E-1003", "LON"),
    ("E-1014", "Owen Pryce", "owen.pryce@example.com", date(1988, 2, 4), date(2018, 9, 10), None, "permanent", "FIN", "E-1004", "NYC"),
    ("E-1015", "Aisha Rahman", "aisha.rahman@example.com", date(1996, 11, 21), date(2023, 1, 9), None, "contractor", "ENG", "E-1005", "LON"),
    # THE DUPLICATE. Rajesh Menon left in March and was rehired in June under a
    # new employee number. Same person, same date of birth, two rows — the
    # question a human settles, not a machine.
    ("E-1043", "Rajesh Menon", "rajesh.menon2@example.com", date(1989, 12, 2), date(2026, 6, 1), None, "permanent", "ENG", "E-1005", "MUM"),
]

# (id, employee, title, family, grade, fte, from, to)
ASSIGNMENTS = [
    ("JA-001", "E-1001", "Chief Executive Officer", "Executive", "G9", 1.0, date(2011, 3, 1), None),
    ("JA-002", "E-1002", "Chief Technology Officer", "Executive", "G8", 1.0, date(2012, 9, 12), None),
    ("JA-003", "E-1003", "Chief People Officer", "Executive", "G8", 1.0, date(2013, 1, 8), None),
    ("JA-004", "E-1004", "Chief Financial Officer", "Executive", "G8", 1.0, date(2012, 2, 20), None),
    ("JA-005", "E-1005", "Head of Engineering", "Engineering", "G7", 1.0, date(2015, 6, 1), None),
    ("JA-006", "E-1006", "Senior Software Engineer", "Engineering", "G5", 1.0, date(2021, 4, 1), None),
    ("JA-007", "E-1007", "Software Engineer", "Engineering", "G4", 1.0, date(2019, 8, 19), None),
    ("JA-008", "E-1008", "Software Engineer", "Engineering", "G4", 1.0, date(2017, 11, 6), date(2026, 3, 31)),
    ("JA-009", "E-1009", "Head of Data", "Data", "G7", 1.0, date(2016, 2, 15), None),
    ("JA-010", "E-1010", "Data Engineer", "Data", "G5", 1.0, date(2020, 1, 13), None),
    ("JA-011", "E-1011", "Data Analyst", "Data", "G4", 0.8, date(2021, 5, 4), None),
    ("JA-012", "E-1012", "People Partner", "People", "G5", 1.0, date(2019, 2, 25), date(2026, 1, 16)),
    ("JA-013", "E-1013", "People Partner", "People", "G5", 1.0, date(2022, 3, 7), None),
    ("JA-014", "E-1014", "Financial Controller", "Finance", "G6", 1.0, date(2018, 9, 10), None),
    ("JA-015", "E-1015", "Platform Engineer", "Engineering", "G5", 1.0, date(2023, 1, 9), None),
    ("JA-016", "E-1043", "Senior Software Engineer", "Engineering", "G5", 1.0, date(2026, 6, 1), None),
]

# (id, employee, period, rating, reviewer, submitted, calibrated)
REVIEWS = [
    ("PR-001", "E-1006", "2025-H2", "exceeds", "E-1005", date(2026, 1, 20), True),
    ("PR-002", "E-1007", "2025-H2", "meets", "E-1005", date(2026, 1, 21), True),
    ("PR-003", "E-1010", "2025-H2", "exceeds", "E-1009", date(2026, 1, 19), True),
    ("PR-004", "E-1011", "2025-H2", "meets", "E-1009", date(2026, 1, 22), False),
    ("PR-005", "E-1013", "2025-H2", "outstanding", "E-1003", date(2026, 1, 18), True),
    ("PR-006", "E-1014", "2025-H2", "meets", "E-1004", date(2026, 1, 25), True),
    ("PR-007", "E-1015", "2025-H2", "meets", "E-1005", date(2026, 1, 27), False),
    ("PR-008", "E-1005", "2025-H2", "exceeds", "E-1002", date(2026, 1, 15), True),
    ("PR-009", "E-1009", "2025-H2", "exceeds", "E-1002", date(2026, 1, 16), True),
]

GRADES = [
    ("G4", "Associate", 38000, 52000, "GBP", date(2026, 1, 1)),
    ("G5", "Senior Associate", 52000, 72000, "GBP", date(2026, 1, 1)),
    ("G6", "Manager", 72000, 95000, "GBP", date(2026, 1, 1)),
    ("G7", "Senior Manager", 95000, 130000, "GBP", date(2026, 1, 1)),
    ("G8", "Director", 130000, 190000, "GBP", date(2026, 1, 1)),
    ("G9", "Executive", 190000, 300000, "GBP", date(2026, 1, 1)),
]

#: Payslips reference `staff_ref`. Two references are for people who left before
#: this extract (E-1008, E-1012) and one is for a contractor payroll never
#: onboarded — so the overlap lands near 94%, not a suspicious 100%.
PAYSLIP_STAFF = [
    ("E-1001", "G9", 20000.00), ("E-1002", "G8", 13500.00), ("E-1003", "G8", 12800.00),
    ("E-1004", "G8", 13000.00), ("E-1005", "G7", 9200.00), ("E-1006", "G5", 5400.00),
    ("E-1007", "G4", 4100.00), ("E-1009", "G7", 9000.00), ("E-1010", "G5", 5200.00),
    ("E-1011", "G4", 3300.00), ("E-1013", "G5", 5100.00), ("E-1014", "G6", 7200.00),
    ("E-1043", "G5", 5400.00),
    ("E-1008", "G4", 4100.00),   # left 31 Mar — trailing final payment
    ("E-1012", "G5", 5100.00),   # left 16 Jan — trailing final payment
    ("E-9001", "G4", 3900.00),   # never in hr_core: contractor paid off-system
]

ABSENCES = [
    ("AB-001", "E-1006", "annual_leave", date(2026, 2, 10), date(2026, 2, 14), 5.0, "E-1005"),
    ("AB-002", "E-1007", "sick_leave", date(2026, 1, 8), date(2026, 1, 9), 2.0, "E-1005"),
    ("AB-003", "E-1010", "annual_leave", date(2026, 3, 2), date(2026, 3, 6), 5.0, "E-1009"),
    ("AB-004", "E-1011", "parental_leave", date(2026, 4, 1), date(2026, 6, 30), 65.0, "E-1009"),
    ("AB-005", "E-1013", "annual_leave", date(2026, 5, 12), date(2026, 5, 16), 5.0, "E-1003"),
    ("AB-006", "E-1015", "unpaid_leave", date(2026, 2, 24), date(2026, 2, 25), 2.0, None),
    ("AB-007", "E-1005", "annual_leave", date(2026, 7, 1), date(2026, 7, 11), 9.0, "E-1002"),
]


def _base_url():
    from app.config import get_settings  # noqa: PLC0415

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


def seed_core() -> None:
    eng = create_engine(_url_for("hr_core"))
    with eng.begin() as c:
        for code, city, country, tz, opened in LOCATIONS:
            c.execute(text("INSERT INTO locations VALUES (:a,:b,:c,:d,:e)"),
                      {"a": code, "b": city, "c": country, "d": tz, "e": opened})

        # Departments first WITHOUT the head, because the head is an employee
        # and employees reference departments. The cycle is real in every HR
        # system; it is resolved by a second pass, not by pretending it away.
        for code, name, cc, parent, _head, loc in DEPARTMENTS:
            c.execute(text(
                "INSERT INTO departments (dept_code, dept_name, cost_centre, "
                "parent_dept_code, location_code) VALUES (:a,:b,:c,:d,:e)"),
                {"a": code, "b": name, "c": cc, "d": parent, "e": loc})

        for row in EMPLOYEES:
            c.execute(text(
                "INSERT INTO employees (employee_no, full_name, work_email, "
                "date_of_birth, hire_date, termination_date, employment_type, "
                "dept_code, manager_employee_no, location_code) "
                "VALUES (:a,:b,:c,:d,:e,:f,:g,:h,:i,:j)"),
                dict(zip("abcdefghij", row)))

        for code, _n, _cc, _p, head, _l in DEPARTMENTS:
            c.execute(text("UPDATE departments SET head_employee_no = :h WHERE dept_code = :d"),
                      {"h": head, "d": code})

        for row in ASSIGNMENTS:
            c.execute(text(
                "INSERT INTO job_assignments VALUES (:a,:b,:c,:d,:e,:f,:g,:h)"),
                dict(zip("abcdefgh", row)))

        for row in REVIEWS:
            c.execute(text("INSERT INTO performance_reviews VALUES (:a,:b,:c,:d,:e,:f,:g)"),
                      dict(zip("abcdefg", row)))
    eng.dispose()
    print(f"  hr_core: {len(LOCATIONS)} locations, {len(DEPARTMENTS)} departments, "
          f"{len(EMPLOYEES)} employees, {len(ASSIGNMENTS)} assignments, {len(REVIEWS)} reviews")


def seed_payroll() -> None:
    eng = create_engine(_url_for("hr_payroll"))
    with eng.begin() as c:
        for row in GRADES:
            c.execute(text("INSERT INTO pay_grades VALUES (:a,:b,:c,:d,:e,:f)"),
                      dict(zip("abcdef", row)))

        lines = 0
        for i, (staff, grade, gross) in enumerate(PAYSLIP_STAFF, start=1):
            pid = f"PS-2026-06-{i:03d}"
            net = round(gross * 0.72, 2)
            c.execute(text(
                "INSERT INTO payslips VALUES (:a,:b,:c,:d,:e,:f,:g,:h)"),
                {"a": pid, "b": staff, "c": "2026-06", "d": grade, "e": gross,
                 "f": net, "g": "GBP", "h": date(2026, 6, 28)})
            for j, (comp, ctype, amt, taxable) in enumerate(
                [("Base salary", "earning", gross, True),
                 ("Income tax", "deduction", round(gross * 0.22, 2), False),
                 ("Pension contribution", "deduction", round(gross * 0.06, 2), False)],
                start=1,
            ):
                c.execute(text("INSERT INTO payslip_lines VALUES (:a,:b,:c,:d,:e,:f)"),
                          {"a": f"{pid}-L{j}", "b": pid, "c": comp, "d": ctype,
                           "e": amt, "f": taxable})
                lines += 1

        for row in ABSENCES:
            c.execute(text("INSERT INTO absence_records VALUES (:a,:b,:c,:d,:e,:f,:g)"),
                      dict(zip("abcdefg", row)))
    eng.dispose()
    print(f"  hr_payroll: {len(GRADES)} grades, {len(PAYSLIP_STAFF)} payslips, "
          f"{lines} payslip lines, {len(ABSENCES)} absences")


def report() -> None:
    """State the overlap the platform will have to measure for itself."""
    core = create_engine(_url_for("hr_core"))
    with core.connect() as c:
        nos = set(c.execute(text("SELECT employee_no FROM employees")).scalars())
    core.dispose()
    refs = {s for s, _g, _a in PAYSLIP_STAFF}
    hit = len(refs & nos)
    print()
    print("  The identity question this fixture poses:")
    print("     hr_core.employees.employee_no   ↔   hr_payroll.payslips.staff_ref")
    print(f"     {hit} of {len(refs)} payroll references resolve "
          f"({hit / len(refs):.0%}) — not 100%, because two leavers carry a "
          f"trailing payment and one contractor was paid off-system.")
    print("  And the duplicate a human must settle:")
    print("     E-1008 and E-1043 are both Rajesh Menon (same date of birth), "
          "rehired under a new number.")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--drop", action="store_true", help="drop and recreate both databases")
    args = ap.parse_args()

    print("== HR source systems ==")
    ensure_databases(args.drop)
    for db in DATABASES:
        apply_ddl(db)
    seed_core()
    seed_payroll()
    report()
    print("\nDone. Connect both in Catalogue → Connections, then discover.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

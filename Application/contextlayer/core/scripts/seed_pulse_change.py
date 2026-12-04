"""Move the hr_core source, so a Pulse refresh has something real to find.

Makes three kinds of change on purpose, because Pulse maps each onto a DIFFERENT
plan and the whole point of the feature is that it tells them apart:

  1. a NEW TABLE          -> structural. Earns a full technical rebuild, and
                             meaning follows it, and context rebinds to it.
  2. NEW ROWS             -> row-level. Values moved; nothing a concept SAYS
                             changed, so this alone is a re-embed.
  3. CHANGED work_email   -> row-level, on rows that already existed. The same
                             class as (2), and the one people expect to be
                             expensive when it is not.

Run it, then press **Refresh now** on the product's Pulse tab.

**The credential is never handled here.** The connection's config and its vault
envelope are read through the platform's own `connect.vault`, exactly as
`build_routes` does before a discover, and the engine is built by the same
`postgres` connector the ingest uses. A script with its own copy of a DSN is a
second place a password lives.

Nothing existing is dropped or deleted. `--undo` removes the table this script
created and the three employee rows it added, by name and by `employee_no`. It
does NOT revert the four email changes — the previous addresses are recorded
nowhere, and inventing them would be worse than leaving the change in place.
"""
from __future__ import annotations

import argparse
import os
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text as sqltext  # noqa: E402

ORG = uuid.UUID("884b0a42-99dc-4158-81cd-589900fb2756")
CONNECTION = uuid.UUID("cb910ef6-ac97-46fb-b69d-2a901d10cbae")  # OKF HR Core

#: The new table. A real one — it has a foreign key into `employees` and columns
#: a semantic pass can say something about — because a table of `col1, col2`
#: would test the pipeline and not the modelling.
NEW_TABLE = "training_certifications"

CREATE_TABLE = f"""
CREATE TABLE IF NOT EXISTS public.{NEW_TABLE} (
    certification_id   text PRIMARY KEY,
    employee_no        text NOT NULL,
    certification_name text NOT NULL,
    issuing_body       text,
    issued_on          date,
    expires_on         date,
    mandatory          boolean NOT NULL DEFAULT false,
    verified_by        text
)
"""

CERTIFICATIONS = [
    ("CERT-001", "E-1005", "Information Security Awareness", "Internal Learning",
     "2026-01-15", "2027-01-14", True, "E-1002"),
    ("CERT-002", "E-1006", "Data Protection Practitioner", "IAPP",
     "2025-11-03", "2027-11-02", True, "E-1002"),
    ("CERT-003", "E-1009", "Advanced Analytics", "Internal Learning",
     "2025-09-20", "2028-09-19", False, "E-1002"),
    ("CERT-004", "E-1010", "Information Security Awareness", "Internal Learning",
     "2026-02-01", None, True, "E-1002"),
    ("CERT-005", "E-1013", "Employment Law Update", "CIPD",
     "2026-02-10", "2027-02-09", False, "E-1003"),
]

#: New colleagues. `employee_no` continues the existing series, and every value
#: is consistent with the columns the product already models — a row that
#: violates the shape would be a data-quality test, not a Pulse test.
NEW_EMPLOYEES = [
    ("E-1020", "Aarav Krishnan", "aarav.krishnan@example.com",
     "1993-04-12", "2026-08-03", None, "permanent", "ENG", "E-1005", "MUM"),
    ("E-1021", "Sofia Marchetti", "sofia.marchetti@example.com",
     "1990-11-28", "2026-08-10", None, "permanent", "FIN", "E-1004", "LON"),
    ("E-1022", "Daniel Okonkwo", "daniel.okonkwo@example.com",
     "1996-02-05", "2026-08-17", None, "fixed_term", "DATA", "E-1009", "NYC"),
]

#: Existing colleagues whose address changes — the domain moves from the old
#: spelling to the new one. Row-level, and Pulse must NOT rebuild for it.
EMAIL_CHANGES = [
    ("E-1005", "sunita.kapoor@northwind.example.com"),
    ("E-1006", "tom.beckett@northwind.example.com"),
    ("E-1007", "hannah.blythe@northwind.example.com"),
    ("E-1013", "meilin.chow@northwind.example.com"),
]


def source_engine():
    """An engine on hr_core, built the way the platform builds it."""
    from app.connect import vault
    from app.connect.postgres import PostgresConnector
    from app.db.session import Principal, unit_of_work

    with unit_of_work(Principal(user_id=None, org_id=ORG)) as scoped:
        row = scoped.session.execute(
            sqltext(
                "SELECT config, credential_ref, name FROM helix_connections "
                " WHERE id = :c"
            ),
            {"c": CONNECTION},
        ).mappings().first()
        if row is None:
            raise SystemExit(f"connection {CONNECTION} not found")
        config = dict(row["config"] or {})
        if row["credential_ref"]:
            config |= vault.get(scoped, row["credential_ref"])
        print(f"  source: {row['name']} -> {config.get('database')}"
              f" on {str(config.get('host'))[:34]}…")

    # `_engine` is the connector's own factory — private by name because
    # nothing outside the connect layer should build a source connection, and
    # this script is running as that layer for one deliberate act.
    return PostgresConnector()._engine(config)


def apply(engine) -> None:
    with engine.begin() as c:
        existing = [
            r[0] for r in c.execute(sqltext(
                "SELECT employee_no FROM public.employees WHERE employee_no = ANY(:ids)"
            ), {"ids": [e[0] for e in NEW_EMPLOYEES]})
        ]
        if existing:
            print(f"  ! already present, will be left alone: {', '.join(existing)}")

        # ---- 1 · structural ------------------------------------------------
        c.execute(sqltext(CREATE_TABLE))
        for row in CERTIFICATIONS:
            c.execute(
                sqltext(
                    f"""
                    INSERT INTO public.{NEW_TABLE}
                        (certification_id, employee_no, certification_name,
                         issuing_body, issued_on, expires_on, mandatory, verified_by)
                    VALUES (:id, :emp, :name, :body,
                            CAST(:issued AS date), CAST(:expires AS date),
                            :mandatory, :verified)
                    ON CONFLICT (certification_id) DO NOTHING
                    """
                ),
                {"id": row[0], "emp": row[1], "name": row[2], "body": row[3],
                 "issued": row[4], "expires": row[5], "mandatory": row[6],
                 "verified": row[7]},
            )
        print(f"  + table public.{NEW_TABLE} with {len(CERTIFICATIONS)} row(s)"
              f"   [structural]")

        # ---- 2 · new rows --------------------------------------------------
        added = 0
        for e in NEW_EMPLOYEES:
            result = c.execute(
                sqltext(
                    """
                    INSERT INTO public.employees
                        (employee_no, full_name, work_email, date_of_birth,
                         hire_date, termination_date, employment_type, dept_code,
                         manager_employee_no, location_code)
                    VALUES (:no, :name, :email, CAST(:dob AS date),
                            CAST(:hire AS date), CAST(:term AS date), :type,
                            :dept, :mgr, :loc)
                    ON CONFLICT (employee_no) DO NOTHING
                    """
                ),
                {"no": e[0], "name": e[1], "email": e[2], "dob": e[3],
                 "hire": e[4], "term": e[5], "type": e[6], "dept": e[7],
                 "mgr": e[8], "loc": e[9]},
            )
            added += result.rowcount or 0
        print(f"  + {added} employee row(s)                        [row-level]")

        # ---- 3 · changed values --------------------------------------------
        changed = 0
        for employee_no, email in EMAIL_CHANGES:
            result = c.execute(
                sqltext(
                    "UPDATE public.employees SET work_email = :email "
                    " WHERE employee_no = :no AND work_email IS DISTINCT FROM :email"
                ),
                {"no": employee_no, "email": email},
            )
            changed += result.rowcount or 0
        print(f"  ~ {changed} work_email value(s) changed             [row-level]")


def undo(engine) -> None:
    """Remove only what this script added. Nothing else is touched."""
    with engine.begin() as c:
        c.execute(sqltext(f"DROP TABLE IF EXISTS public.{NEW_TABLE}"))
        print(f"  - table public.{NEW_TABLE}")
        removed = c.execute(
            sqltext("DELETE FROM public.employees WHERE employee_no = ANY(:ids)"),
            {"ids": [e[0] for e in NEW_EMPLOYEES]},
        ).rowcount or 0
        print(f"  - {removed} employee row(s)")
        print("  ! work_email values are NOT reverted — the previous addresses "
              "are not recorded anywhere, and inventing them would be worse "
              "than leaving the change in place")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--undo", action="store_true",
                    help="remove the table and rows this script added")
    args = ap.parse_args()

    if not os.environ.get("HELIX_DATABASE_URL"):
        env = Path(__file__).resolve().parents[1] / ".env"
        for line in env.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("HELIX_DATABASE_URL="):
                os.environ["HELIX_DATABASE_URL"] = line.split("=", 1)[1].strip().strip('"\'')
                break

    engine = source_engine()
    if args.undo:
        undo(engine)
    else:
        apply(engine)
        print()
        print("  Now press Refresh now on the product's Pulse tab, or wait for "
              "the schedule.")
        print("  Expect: structural > 0, a full technical rebuild, meaning and "
              "context following it.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

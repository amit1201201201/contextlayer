"""Release management, moved out of AgentCore.

    PLATFORM_DATABASE_URL=... PLATFORM_ADMIN_DSN=... PYTHONPATH=platform/backend \
      python platform/backend/tests/test_releases.py

Everything here runs against app='helix', which has no releases and never has,
so the suite cannot disturb AgentCore's. It checks that at the end anyway.

THE ASSERTION THIS SUITE EXISTS FOR is `the snapshot survives the next package
report`. `platform_release_packages` is a COPY of `platform_packages` rather
than a `release_id` stamp on it, and the reason is not obvious from reading
either table: POST /packages/report DELETES a service's rows and reinserts
them on every boot. Stamped rows would be deleted by the next restart and the
release history would empty itself with no error anywhere. If someone later
"simplifies" the copy into a stamp, that test is what fails.

The others are the ones where getting it wrong is silent: a bump that does not
close the previous release leaves two active ones; a duplicate document check
that compares across products blocks Helix from shipping because AgentCore
shipped the same file; an unescaped release note runs script in the operator's
own console.
"""

from __future__ import annotations

import hashlib
import io
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _loop_policy  # noqa: F401,E402  -- psycopg + Windows; see the module
import _as_operator  # noqa: E402

PASS = FAIL = 0
KEY = "test-service-key"


def ok(m: str) -> None:
    global PASS
    PASS += 1
    print(f"  ok    {m}")


def bad(m: str, d: str = "") -> None:
    global FAIL
    FAIL += 1
    print(f"  FAIL  {m}")
    if d:
        print(f"        {d}")


def docx_bytes(*paragraphs: str) -> bytes:
    """A real .docx, built in memory.

    A fixture file would work too, but the preview test needs a document whose
    text it chose -- specifically one containing a script tag -- and generating
    it is shorter than checking a binary into the repo.
    """
    import docx

    document = docx.Document()
    for para in paragraphs:
        document.add_paragraph(para)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def upload(client, app: str, bump: str, blob: bytes, notes: str | None = None,
           name: str = "release.docx"):
    return client.post(
        "/platform/v1/releases/bump-with-document",
        data={"app": app, "bump_type": bump, **({"release_notes": notes} if notes else {})},
        files={"document_file": (name, blob, "application/octet-stream")},
        headers=_as_operator.headers())


def packages(client, service: str, versions: dict[str, str]):
    return client.post("/platform/v1/packages/report", headers={"X-Service-Key": KEY},
                       json={"app": "helix", "service_name": service,
                             "packages": [{"name": n, "version": v,
                                           "version_spec": ">=1.0,<9",
                                           "package_type": "managed"}
                                          for n, v in versions.items()]})


def main() -> int:  # noqa: PLR0912, PLR0915 -- one linear scenario, read top to bottom
    available, why = _as_operator.available()
    if not available:
        print(f"SKIP: {why}")
        return 0

    import os

    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine, text

    from app.main import app as fastapi_app

    engine = create_engine(_as_operator._admin_dsn(), future=True)
    service = f"probe-svc-{uuid.uuid4().hex[:6]}"
    saved_key = os.environ.get("PLATFORM_SERVICE_KEY")
    os.environ["PLATFORM_SERVICE_KEY"] = KEY

    with engine.begin() as conn:
        before_agentcore = conn.execute(text(
            "SELECT COUNT(*) FROM platform_releases WHERE app = 'agentcore'"
        )).scalar()
        stale = conn.execute(text(
            "SELECT COUNT(*) FROM platform_releases WHERE app = 'helix'"
        )).scalar()
    if stale:
        print(f"SKIP: {stale} helix release(s) already exist; this suite needs "
              f"a product that has never shipped")
        return 0

    try:
        with TestClient(fastapi_app) as c:
            print("=== the read side is operator-only ===")
            for path in ("", "/current", "/current-version"):
                if c.get(f"/platform/v1/releases{path}").status_code == 401:
                    ok(f"unauthenticated GET {path or '(list)'} -> 401")
                else:
                    bad(f"RELEASES READABLE WITHOUT A CREDENTIAL at {path}")

            if c.post("/platform/v1/releases/bump-with-document",
                      data={"app": "helix", "bump_type": "patch"},
                      files={"document_file": ("x.docx", b"x", "application/octet-stream")}
                      ).status_code == 401:
                ok("unauthenticated bump -> 401")
            else:
                bad("ANYONE CAN CUT A RELEASE")

            print("\n=== the document is validated before anything is written ===")
            r = upload(c, "helix", "patch", docx_bytes("hi"), name="notes.pdf")
            if r.status_code == 400 and "not_a_docx" in r.text:
                ok(".pdf refused -> 400 not_a_docx")
            else:
                bad("a non-docx was accepted", f"{r.status_code} {r.text[:120]}")

            r = upload(c, "helix", "patch", b"")
            if r.status_code == 400 and "empty_document" in r.text:
                ok("an empty file refused -> 400 empty_document")
            else:
                bad("an empty document was accepted", str(r.status_code))

            with engine.begin() as conn:
                leaked = conn.execute(text(
                    "SELECT COUNT(*) FROM platform_releases WHERE app='helix'"
                )).scalar()
            if leaked == 0:
                ok("a refused upload wrote NO release row")
            else:
                bad("A REFUSED UPLOAD STILL CREATED A RELEASE", f"{leaked} rows")

            print("\n=== the first release ===")
            packages(c, service, {"alpha": "1.0.0", "beta": "2.3.4",
                                  "gamma": "0.9.0", "delta": "5.0.0"})

            first = docx_bytes("Release one.")
            r = upload(c, "helix", "major", first, notes="first cut")
            body = r.json() if r.status_code < 400 else {}
            if r.status_code == 201 and body.get("version") == "1.0.0":
                ok("the first release is 1.0.0 even when 'major' is asked for")
            else:
                bad("first release version", f"{r.status_code} {r.text[:160]}")
            release_one = body.get("id")

            if body.get("packages_captured") == 4:
                ok("it captured all 4 packages the product had reported")
            else:
                bad("snapshot not captured", str(body.get("packages_captured")))

            r = c.get("/platform/v1/releases/current-version",
                      params={"app": "helix"}, headers=_as_operator.headers())
            if r.json().get("version") == "1.0.0":
                ok("/current-version reports it")
            else:
                bad("/current-version", r.text[:120])

            print("\n=== bumping ===")
            expected = {"patch": "1.0.1", "minor": "1.1.0", "major": "2.0.0"}
            for bump, want in expected.items():
                r = upload(c, "helix", bump, docx_bytes(f"Release {want}."))
                got = r.json().get("version") if r.status_code < 400 else None
                if got == want:
                    ok(f"{bump} -> {want}")
                else:
                    bad(f"{bump} bump", f"{r.status_code} got {got}, want {want}")

            with engine.begin() as conn:
                active = conn.execute(text("""
                    SELECT COUNT(*) FROM platform_releases
                     WHERE app='helix' AND end_date = DATE '9999-12-31'
                """)).scalar()
            if active == 1:
                ok("exactly ONE release is active after four bumps")
            else:
                bad("THE PREVIOUS RELEASE WAS NOT CLOSED", f"{active} active")

            print("\n=== the same document twice ===")
            r = upload(c, "helix", "patch", first)
            if r.status_code == 409 and "duplicate_document" in r.text:
                ok("re-uploading an identical document -> 409")
            else:
                bad("a duplicate document was published again", str(r.status_code))

            # Scoped by product. AgentCore and Helix ship the same boilerplate
            # template all the time; a global hash check would mean whichever
            # product published first locks the other one out.
            r = upload(c, "agentcore", "patch", first)
            if r.status_code == 201:
                ok("the SAME document is accepted for the other product")
                with engine.begin() as conn:
                    conn.execute(text("DELETE FROM platform_releases "
                                      "WHERE id = :i"), {"i": r.json()["id"]})
            else:
                bad("cross-product hash collision blocked a release",
                    f"{r.status_code} {r.text[:120]}")

            print("\n=== THE SNAPSHOT IS A COPY, NOT A POINTER ===")
            packages(c, service, {"alpha": "1.0.0", "beta": "2.9.9",
                                  "gamma": "0.8.0", "epsilon": "1.0.0"})

            rows = c.get(f"/platform/v1/releases/{release_one}/packages",
                         headers=_as_operator.headers()).json()
            if len(rows) == 4:
                ok("release 1.0.0 still lists its 4 packages after a re-report")
            else:
                bad("THE SNAPSHOT WAS DESTROYED BY A PACKAGE REPORT",
                    f"{len(rows)} rows survived")

            by_name = {r["name"]: r for r in rows}
            checks = [
                ("alpha", "1.0.0", "1.0.0", "unchanged"),
                ("beta", "2.3.4", "2.9.9", "upgraded"),
                ("gamma", "0.9.0", "0.8.0", "downgraded"),
                ("delta", "5.0.0", None, "removed"),
            ]
            for name, released, current, status in checks:
                row = by_name.get(name, {})
                if (row.get("released_version") == released
                        and row.get("current_version") == current
                        and row.get("status") == status):
                    ok(f"{name}: released {released}, now {current} -> {status}")
                else:
                    bad(f"{name} comparison",
                        f"released={row.get('released_version')} "
                        f"current={row.get('current_version')} "
                        f"status={row.get('status')}")

            if "epsilon" not in by_name:
                ok("a package added AFTER the release is not in its snapshot")
            else:
                bad("THE SNAPSHOT PICKED UP A LATER PACKAGE")

            print("\n=== the document comes back ===")
            r = c.get(f"/platform/v1/releases/{release_one}/document/download",
                      headers=_as_operator.headers())
            if r.status_code == 200 and r.content == first:
                ok(f"download is byte-identical ({len(first)} bytes, "
                   f"sha256 {hashlib.sha256(r.content).hexdigest()[:12]})")
            else:
                bad("download", f"{r.status_code} {len(r.content)} bytes")

            print("\n=== the preview escapes what it renders ===")
            evil = docx_bytes("<script>alert(document.cookie)</script>",
                              "Ordinary line.")
            r = upload(c, "helix", "patch", evil)
            evil_id = r.json()["id"]
            html = c.get(f"/platform/v1/releases/{evil_id}/document/preview",
                         headers=_as_operator.headers()).json()["html"]
            if "<script>" not in html and "&lt;script&gt;" in html:
                ok("a script tag in the .docx is escaped, not rendered")
            else:
                bad("XSS: THE PREVIEW RENDERED A SCRIPT TAG", html[:160])
            if "Ordinary line." in html:
                ok("ordinary text still renders")
            else:
                bad("the preview dropped the document body", html[:160])

            r = c.get(f"/platform/v1/releases/{release_one}",
                      headers=_as_operator.headers())
            if r.status_code == 200 and r.json()["package_count"] == 4:
                ok("GET /{id} reports package_count")
            else:
                bad("package_count", r.text[:160])

            missing = c.get(f"/platform/v1/releases/{uuid.uuid4()}",
                            headers=_as_operator.headers())
            if missing.status_code == 404:
                ok("an unknown release id -> 404")
            else:
                bad("unknown id", str(missing.status_code))
    finally:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM platform_releases WHERE app = 'helix'"))
            conn.execute(text("DELETE FROM platform_packages WHERE service_name = :s"),
                         {"s": service})
            after = conn.execute(text(
                "SELECT COUNT(*) FROM platform_releases WHERE app = 'agentcore'"
            )).scalar()
            orphans = conn.execute(text("""
                SELECT COUNT(*) FROM platform_release_packages p
                 WHERE NOT EXISTS (SELECT 1 FROM platform_releases r
                                    WHERE r.id = p.release_id)
            """)).scalar()
        if saved_key is None:
            os.environ.pop("PLATFORM_SERVICE_KEY", None)
        else:
            os.environ["PLATFORM_SERVICE_KEY"] = saved_key
        if after == before_agentcore:
            ok(f"AgentCore's releases untouched ({after})")
        else:
            bad("AGENTCORE RELEASES CHANGED", f"{before_agentcore} -> {after}")
        if orphans == 0:
            ok("deleting a release took its snapshot with it (ON DELETE CASCADE)")
        else:
            bad("ORPHANED SNAPSHOT ROWS", f"{orphans} left behind")

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())

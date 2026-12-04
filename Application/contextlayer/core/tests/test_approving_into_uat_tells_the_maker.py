"""Approving a candidate into UAT tells the person who asked.

The Prod-gate test beside this one SKIPS whenever no version happens to be
sitting at UAT — which was the case the moment it mattered, so the assertion
that a decision reaches the maker had never actually run. A test that skips is
a test that is not checking.

So this one BUILDS its own state instead of waiting for the database to be in
the right shape: it borrows a promoted version, puts it back at `test` with a
pending request against it, approves that through the endpoint, and restores
every row it touched. The same try/finally the Prod test uses, for the same
reason — a version left at the wrong stage is worse than a test that failed.
"""
from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest

CORE = Path(__file__).resolve().parents[1]

_URL = os.environ.get("HELIX_DATABASE_URL") or os.environ.get("HELIX_MIGRATION_DATABASE_URL")
needs_db = pytest.mark.skipif(not _URL, reason="HELIX_DATABASE_URL is not set.")

ORG = "8a70d570-aa7f-4be1-8456-611370c99cf7"


@pytest.fixture
def dev_client(monkeypatch):
    from fastapi.testclient import TestClient

    from app import config

    monkeypatch.setenv("HELIX_APP_ENV", "dev")
    monkeypatch.setenv("HELIX_PLATFORM_BASE_URL", "")
    monkeypatch.setenv("HELIX_PLATFORM_SERVICE_KEY", "")
    config.get_settings.cache_clear()

    from app.main import app

    yield TestClient(app, raise_server_exceptions=False)
    config.get_settings.cache_clear()


@needs_db
def test_the_maker_is_told_when_their_candidate_is_approved(dev_client):
    import sqlalchemy as sa

    eng = sa.create_engine(_URL, future=True)

    def q(sql, **p):
        with eng.connect() as con:
            con.execute(sa.text("SELECT set_config('helix.org_id', :o, true)"), {"o": ORG})
            return con.execute(sa.text(sql), p).mappings().all()

    def run(sql, **p):
        with eng.connect() as con:
            con.execute(sa.text("SELECT set_config('helix.org_id', :o, true)"), {"o": ORG})
            con.execute(sa.text(sql), p)
            con.commit()

    # Borrow one that has already shipped. Its own product keeps serving
    # whatever `current_prod_version_id` points at, and every column touched
    # here is put back below.
    row = q("SELECT v.id, v.stage, v.promoted_at, v.promoted_by, v.approved_at, "
            "       v.approved_by, v.product_id, p.current_uat_version_id "
            "  FROM helix_product_versions v "
            "  JOIN helix_context_products p ON p.id = v.product_id "
            " WHERE v.stage = 'prod' AND v.promoted_at IS NOT NULL LIMIT 1")
    if not row:
        pytest.skip("no promoted version to borrow")
    v = row[0]

    maker, approver, req_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    try:
        # BACK TO AN UNDECIDED CANDIDATE. That is `stage = 'uat'` with
        # `approved_at` cleared -- the environment it is in, and the fact
        # nobody has passed it. Writing `stage = 'test'` here is what this
        # used to do, and the domain no longer admits the word.
        run("UPDATE helix_product_versions "
            "   SET stage = 'uat', approved_at = NULL, approved_by = NULL, "
            "       promoted_at = NULL, promoted_by = NULL "
            " WHERE id = :v", v=v["id"])
        run("INSERT INTO helix_approval_request "
            "  (id, org_id, subject_type, subject_id, scope_path, requested_by, "
            "   decision, justification) "
            "VALUES (:r, CAST(:o AS uuid), 'product_version', :v, 'org.pwc.finance', "
            "        :m, 'pending', 'test: please approve into UAT')",
            r=req_id, o=ORG, v=v["id"], m=maker)

        res = dev_client.post(
            f"/helix/api/v1/release/requests/{req_id}:approve",
            data={"reason": "test: approving into UAT end to end"},
            headers={"X-Helix-Org": ORG, "X-Helix-User": str(approver),
                     "X-Helix-Role": "workspace_admin",
                     "X-Helix-Scopes": "org.pwc.finance"},
        )
        assert res.status_code == 200, res.text

        stage = q("SELECT stage FROM helix_product_versions WHERE id = :v",
                  v=v["id"])[0]["stage"]
        assert stage == "uat", f"approved, and the version is still {stage!r}"

        told = q("SELECT kind, title, read_at FROM helix_notifications "
                 " WHERE recipient_user_id = :m AND subject_id = :v",
                 m=str(maker), v=str(v["id"]))
        assert told, (
            "the candidate was approved and the person who asked was told "
            "nothing — they would refresh the Release tab to find out"
        )
        assert told[0]["kind"] == "product.approved", told[0]["kind"]
        assert told[0]["read_at"] is None, "it arrived already dismissed"
        assert "UAT" in told[0]["title"], told[0]["title"]
    finally:
        # `approved_at` RESTORED IN THE SAME STATEMENT as the stage. The row
        # borrowed here is a Prod one, and
        # `ck_helix_product_versions_prod_was_approved` refuses a Prod
        # version with no approval — put back separately, the cleanup itself
        # would fail and leave the row worse than the test found it.
        run("UPDATE helix_product_versions "
            "   SET stage = :s, promoted_at = :pa, promoted_by = :pb, "
            "       approved_at = :aa, approved_by = :ab "
            " WHERE id = :v",
            s=v["stage"], pa=v["promoted_at"], pb=v["promoted_by"],
            aa=v["approved_at"], ab=v["approved_by"], v=v["id"])
        run("UPDATE helix_context_products SET current_uat_version_id = :u "
            " WHERE id = :p", u=v["current_uat_version_id"], p=v["product_id"])
        run("DELETE FROM helix_approval_request WHERE id = :r", r=req_id)
        run("DELETE FROM helix_notifications WHERE recipient_user_id = :m",
            m=str(maker))

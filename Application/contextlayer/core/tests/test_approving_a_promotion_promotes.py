"""Approving a Prod promotion has to put the version in Prod.

**The defect this exists to close, found by using the product.** The Prod gate
recorded the decision and moved nothing. It closed the request and returned a
`next` field — "press Move on the Operations release console" — that no screen
rendered. The approver saw the dialog close and reasonably believed they had
promoted something.

Observed on the live database before the fix: TWO `approved` requests against
the same `v1`, `stage` still `uat`, `promoted_at` NULL,
`current_prod_version_id` NULL. Each approval closed its request, the Creator
saw an idle Move button, and asked again.

**No structural test could see it.** Every one of them passed: the gate was
called, the recorder was called, the four-eyes compare was there, the response
was well formed. They all asked "is the code present" and the defect was that a
DIFFERENT function held the code and nothing invoked it. That is why this test
goes through the endpoint and then reads the row.

The original reasoning for the split was sound — a second copy of the four-eyes
compare here would be "a second door onto Prod, and the weaker of the two". The
answer to two doors is one function, not one caller.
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
    # WITHOUT THIS the capability client calls the real control plane and every
    # check 403s — which looks exactly like the gate refusing, and sends you
    # looking at the gate.
    monkeypatch.setenv("HELIX_PLATFORM_BASE_URL", "")
    monkeypatch.setenv("HELIX_PLATFORM_SERVICE_KEY", "")
    config.get_settings.cache_clear()

    from app.main import app

    yield TestClient(app, raise_server_exceptions=False)
    config.get_settings.cache_clear()


@needs_db
def test_approving_the_prod_gate_lands_the_version_in_prod(dev_client):
    """End to end, against a real version, then put everything back."""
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

    ver = q(
        "SELECT v.id, v.version, v.stage, v.created_by, v.product_id, "
        "       v.serving_suspended, v.suspended_at, v.suspended_by, "
        "       v.suspended_reason, "
        "       p.current_prod_version_id, p.current_uat_version_id "
        "  FROM helix_product_versions v "
        "  JOIN helix_context_products p ON p.id = v.product_id "
        # APPROVED, not merely at `uat`. Both states live at that stage now:
        # an unapproved candidate is exactly what may NOT be promoted, so
        # borrowing one would test the refusal path while claiming to test
        # the promotion.
        " WHERE v.stage = 'uat' AND v.approved_at IS NOT NULL "
        "   AND v.promoted_at IS NULL "
        # AND NOT ONE SOMEBODY IS ALREADY WAITING ON. `LIMIT 1` with no
        # ORDER BY takes whatever the planner hands back, and this collided
        # with a real pending request in the estate — the test then failed on
        # a unique-constraint violation that said nothing about promotion.
        "   AND NOT EXISTS (SELECT 1 FROM helix_approval_request r "
        "                    WHERE r.subject_id = v.id "
        "                      AND r.subject_type = 'product_version' "
        "                      AND r.decision = 'pending') "
        " LIMIT 1"
    )
    if not ver:
        pytest.skip("no approved UAT version free of a pending request")
    v = ver[0]

    # STOPPED FIRST, or the assertion below passes without exercising anything.
    # This is the state the defect was found in: a version stopped in UAT and
    # promoted 35 seconds later, arriving in Prod switched off.
    run("UPDATE helix_product_versions SET serving_suspended = true, "
        "    suspended_at = now(), suspended_by = :me, "
        "    suspended_reason = 'test: stopped while in UAT' WHERE id = :v",
        v=v["id"], me=uuid.uuid4())

    # The maker must not be the checker, at BOTH gates: the request's own
    # compare and the promotion's freezer compare. A fresh id for the requester
    # keeps them genuinely different people.
    maker = uuid.uuid4()
    approver = uuid.uuid4()
    req_id = uuid.uuid4()

    run(
        "INSERT INTO helix_approval_request "
        "  (id, org_id, subject_type, subject_id, scope_path, requested_by, "
        "   decision, justification) "
        "VALUES (:r, CAST(:o AS uuid), 'product_version', :v, 'org.pwc.finance', "
        "        :m, 'pending', 'test: requested promotion to prod')",
        r=req_id, o=ORG, v=v["id"], m=maker,
    )

    try:
        res = dev_client.post(
            f"/helix/api/v1/release/requests/{req_id}:approve",
            data={"reason": "test: approving the promotion end to end"},
            headers={"X-Helix-Org": ORG, "X-Helix-User": str(approver),
                     "X-Helix-Role": "super_admin", "X-Helix-Scopes": "org.pwc.finance"},
        )
        assert res.status_code == 200, res.text

        after = q("SELECT stage, promoted_at, promoted_by, serving_suspended "
                  "  FROM helix_product_versions WHERE id = :v", v=v["id"])[0]
        assert after["stage"] == "prod", (
            f"the request was approved and the version is still {after['stage']!r} — "
            f"the approver was told it went to Prod and nothing moved"
        )
        assert after["promoted_at"] is not None, "promoted, but no record of when"
        assert str(after["promoted_by"]) == str(approver), (
            "the version does not record who promoted it"
        )

        prod = q("SELECT current_prod_version_id, current_uat_version_id "
                 "  FROM helix_context_products WHERE id = :p", p=v["product_id"])[0]
        assert str(prod["current_prod_version_id"]) == str(v["id"]), (
            "the version says prod but the product still serves something else, "
            "so nothing a consumer reads has changed"
        )
        assert prod["current_uat_version_id"] is None, (
            "still the UAT version too — the product claims one version in two "
            "stages at once, and both release screens read these pointers"
        )

        decided = q("SELECT decision, reviewed_by FROM helix_approval_request "
                    " WHERE id = :r", r=req_id)[0]
        assert decided["decision"] == "approved"

        # THE MAKER IS TOLD. A decision that reaches nobody leaves the person
        # who asked refreshing the Release tab to find out — which is what the
        # bell exists to stop. Addressed to `requested_by`, not the version's
        # `created_by`: on a hand-over those differ, and the one waiting is
        # whoever raised the request.
        told = q("SELECT kind, title FROM helix_notifications "
                 " WHERE recipient_user_id = :m AND subject_id = :v",
                 m=str(maker), v=str(v["id"]))
        assert told, "the requester was not told their release was decided"
        assert told[0]["kind"] == "product.promoted", told[0]["kind"]

        assert after["serving_suspended"] is False, (
            "the version landed in Prod switched off — a stop taken while it "
            "was in UAT rode across the promotion, so the thing just approved "
            "into production is not answering and the console says only that "
            "it was 'stopped from the release console'"
        )

        # EXACTLY ONE. The gate UPDATEs the request it was given; calling
        # `record_decision` there as well would insert a second, leaving one
        # pending in everybody's queue beside its own approval.
        n = q("SELECT count(*) AS n FROM helix_approval_request "
              " WHERE subject_id = :v AND reviewed_by = :a", v=v["id"], a=approver)[0]["n"]
        assert n == 1, f"{n} approval rows written for one decision"

    finally:
        run("UPDATE helix_product_versions SET stage = :s, promoted_at = NULL, "
            "    promoted_by = NULL, self_approved = false, "
            "    serving_suspended = :susp, suspended_at = :sat, "
            "    suspended_by = :sby, suspended_reason = :sre WHERE id = :v",
            s=v["stage"], v=v["id"], susp=v["serving_suspended"],
            sat=v["suspended_at"], sby=v["suspended_by"], sre=v["suspended_reason"])
        run("UPDATE helix_context_products SET current_prod_version_id = :p, "
            "    current_uat_version_id = :u WHERE id = :i",
            p=v["current_prod_version_id"], u=v["current_uat_version_id"],
            i=v["product_id"])
        run("DELETE FROM helix_approval_request WHERE id = :r", r=req_id)
        run("DELETE FROM helix_notifications WHERE recipient_user_id = :m", m=str(maker))


@needs_db
def test_it_still_refuses_a_version_that_never_cleared_uat(dev_client):
    """The gate's own precondition, through the same door.

    `_land_at_prod` requires `uat`. Accepting `test` too would leave a route to
    production that skips the review built to gate it — and this door is the
    one somebody would reach for, because the request is right there.
    """
    import sqlalchemy as sa

    eng = sa.create_engine(_URL, future=True)

    def run(sql, **p):
        with eng.connect() as con:
            con.execute(sa.text("SELECT set_config('helix.org_id', :o, true)"), {"o": ORG})
            con.execute(sa.text(sql), p)
            con.commit()

    with eng.connect() as con:
        con.execute(sa.text("SELECT set_config('helix.org_id', :o, true)"), {"o": ORG})
        row = con.execute(sa.text(
            "SELECT id, stage FROM helix_product_versions WHERE stage = 'prod' LIMIT 1"
        )).mappings().first()
    if row is None:
        pytest.skip("no already-promoted version to aim at")

    req_id = uuid.uuid4()
    run("INSERT INTO helix_approval_request "
        "  (id, org_id, subject_type, subject_id, scope_path, requested_by, decision) "
        "VALUES (:r, CAST(:o AS uuid), 'product_version', :v, 'org.pwc.finance', "
        "        :m, 'pending')",
        r=req_id, o=ORG, v=row["id"], m=uuid.uuid4())
    try:
        res = dev_client.post(
            f"/helix/api/v1/release/requests/{req_id}:approve",
            data={"reason": "test: this one must be refused"},
            headers={"X-Helix-Org": ORG, "X-Helix-User": str(uuid.uuid4()),
                     "X-Helix-Role": "super_admin", "X-Helix-Scopes": "org.pwc.finance"},
        )
        assert res.status_code >= 400, (
            "a version already in Prod was accepted for a release decision"
        )
    finally:
        run("DELETE FROM helix_approval_request WHERE id = :r", r=req_id)

"""Sharing a product hands out a working credential. Who may is the whole gate.

Every assertion here is about a CONSEQUENCE, not a call site. A share that "was
created" is not the outcome anybody cares about — the outcome is whether an
outside agent can read governed meaning with it, and whether the people who
should not be issuing credentials are stopped.

**There is no approval step.** `grant.manage` decides who may share, and a
Creator does not hold it; the credential is live from the moment it is issued.
So the tests that used to prove a pending share was inert are gone, and the one
that matters now proves the opposite — that it works immediately, end to end,
through the token endpoint an outside agent would use.

Builds its own state and restores every row it touches, because it runs
against the developer's real database and a leftover active grant is a
credential nobody meant to issue.
"""
from __future__ import annotations

import os
import uuid

from datetime import datetime, timezone

import pytest

_URL = os.environ.get("HELIX_DATABASE_URL") or os.environ.get("HELIX_MIGRATION_DATABASE_URL")
needs_db = pytest.mark.skipif(not _URL, reason="HELIX_DATABASE_URL is not set.")

ORG = "8a70d570-aa7f-4be1-8456-611370c99cf7"
SCOPE = "org.pwc.finance"

MAKER = uuid.UUID("11111111-1111-4111-8111-111111111111")
CHECKER = uuid.UUID("22222222-2222-4222-8222-222222222222")


@pytest.fixture
def client(monkeypatch):
    from fastapi.testclient import TestClient

    from app import config

    monkeypatch.setenv("HELIX_APP_ENV", "dev")
    monkeypatch.setenv("HELIX_PLATFORM_BASE_URL", "")
    monkeypatch.setenv("HELIX_PLATFORM_SERVICE_KEY", "")
    config.get_settings.cache_clear()

    from app.main import app

    yield TestClient(app, raise_server_exceptions=False)
    config.get_settings.cache_clear()


def _headers(user: uuid.UUID, role: str) -> dict[str, str]:
    return {"X-Helix-Org": ORG, "X-Helix-User": str(user),
            "X-Helix-Role": role, "X-Helix-Scopes": SCOPE}


@pytest.fixture
def db():
    import sqlalchemy as sa

    eng = sa.create_engine(_URL, future=True)

    class DB:
        def q(self, sql, **p):
            with eng.connect() as con:
                con.execute(sa.text("SELECT set_config('helix.org_id', :o, true)"), {"o": ORG})
                return con.execute(sa.text(sql), p).mappings().all()

        def run(self, sql, **p):
            with eng.connect() as con:
                con.execute(sa.text("SELECT set_config('helix.org_id', :o, true)"), {"o": ORG})
                con.execute(sa.text(sql), p)
                con.commit()

    return DB()


def _shareable_product(db, stage: str = "prod"):
    col = "current_prod_version_id" if stage == "prod" else "current_uat_version_id"
    rows = db.q(f"SELECT id, name FROM helix_context_products "
                f" WHERE org_id = CAST(:o AS uuid) AND {col} IS NOT NULL LIMIT 1", o=ORG)
    if not rows:
        pytest.skip(f"no product released to {stage}")
    return rows[0]


def _token(client, client_id: str, secret: str):
    """Ask for a token the way an outside agent would."""
    return client.post("/v2/oauth/token", json={
        "grant_type": "client_credentials",
        "client_id": client_id, "client_secret": secret,
    })


def _cleanup(db, share_id, account_id) -> None:
    """Remove every row a test created. **Each delete stands alone.**

    This ran as five statements in sequence, and one of them named a table that
    does not exist. It raised on the second line — so the grant and its service
    account survived every failing run, and one of them survived in the
    `active` state: a live credential against a real product, created by a test
    and left behind by its own cleanup.

    A cleanup that aborts halfway is worse than no cleanup, because the failure
    it reports is the assertion, not the debris. So each statement is
    independent, and anything that will not delete is reported rather than
    silently skipped.
    """
    problems: list[str] = []
    for sql, params in (
        ("DELETE FROM helix_approval_request WHERE subject_id = :g", {"g": share_id}),
        # `subject_id` is TEXT here and uuid on the request table -- the same
        # column name, two types, and passing the wrong one is a hard error.
        ("DELETE FROM helix_notifications WHERE subject_id = :g", {"g": str(share_id)}),
        ("DELETE FROM helix_consumption_grants WHERE id = :g", {"g": share_id}),
        ("DELETE FROM helix_consumers WHERE service_account_id = :a", {"a": account_id}),
        ("DELETE FROM helix_service_accounts WHERE id = :a", {"a": account_id}),
    ):
        try:
            db.run(sql, **params)
        except Exception as exc:  # noqa: BLE001 - every one is reported below
            problems.append(f"{sql.split(' WHERE')[0]}: {exc}")
    assert not problems, (
        "test rows could not be removed — a live credential may have been left "
        "against a real product: " + "; ".join(problems)
    )


@needs_db
def test_an_empty_stage_cannot_be_shared(client, db):
    """A credential that authenticates and then answers nothing is worse than
    a refusal: it looks like a platform fault to whoever integrates against it.

    The check reads the release POINTER rather than the versions table, which
    matters now that a candidate and an approved build share `stage = 'uat'`.
    Reading the stage would happily share meaning nobody has reviewed.
    """
    rows = db.q("SELECT id, name FROM helix_context_products "
                " WHERE org_id = CAST(:o AS uuid) "
                "   AND current_prod_version_id IS NULL LIMIT 1", o=ORG)
    if not rows:
        pytest.skip("every product is released to prod")

    res = client.post(f"/helix/api/v1/products/{rows[0]['id']}/shares",
                      json={"name": "test: empty stage", "stage": "prod"},
                      headers=_headers(MAKER, "reviewer"))
    assert res.status_code == 400, res.text
    assert "nothing released" in res.text.lower(), res.text


@needs_db
def test_a_playground_grant_is_not_listed_as_a_share(client, db):
    """**The Playground's own grant must never appear in the Share list.**

    It has no `service_account_id`: it is the author reading their own draft,
    minted with all seven scopes and a day's life precisely because there is no
    outside consumer involved. Listing it would invite an owner to "revoke" a
    colleague's workbench, and the row carries no credential to revoke.
    """
    orphans = db.q(
        "SELECT g.id, g.product_id FROM helix_consumption_grants g "
        " WHERE g.org_id = CAST(:o AS uuid) AND g.service_account_id IS NULL LIMIT 1",
        o=ORG)
    if not orphans:
        pytest.skip("no credential-less grant present to be wrongly listed")

    res = client.get(f"/helix/api/v1/products/{orphans[0]['product_id']}/shares",
                     headers=_headers(CHECKER, "workspace_admin"))
    assert res.status_code == 200, res.text
    listed = {s["id"] for s in res.json()["shares"]}
    assert str(orphans[0]["id"]) not in listed, (
        "a Playground grant is being offered as a share; revoking it would "
        "switch off an author's own workbench"
    )


@needs_db
def test_a_creator_cannot_share_a_product(client, db):
    """**A Creator builds meaning; they do not hand out credentials for it.**

    Sharing is an operator's act on a released product, not an author's act on
    their own draft — Agent Builder draws the same line, where a developer
    cannot share an agent. `grant.manage` is the key, and `creator` does not
    hold it.

    The console hides the column for them, but the console is not the control:
    a hidden button and an open endpoint is the shape of every access bug that
    reads as "the UI stopped you" right up until somebody uses curl.
    """
    product = _shareable_product(db)
    res = client.post(f"/helix/api/v1/products/{product['id']}/shares",
                      json={"stage": "prod"},
                      headers=_headers(MAKER, "creator"))
    assert res.status_code == 403, (
        f"a Creator minted a share credential ({res.status_code}); the column is "
        f"hidden from them and the endpoint let them through anyway"
    )

    # AND NOTHING WAS WRITTEN. A refusal that has already created the service
    # account leaves an orphan credential nobody can see or revoke.
    left = db.q("SELECT count(*) AS n FROM helix_service_accounts "
                " WHERE owner_user_id = :m", m=MAKER)[0]["n"]
    assert left == 0, f"the refusal left {left} service account(s) behind"


@needs_db
def test_a_share_works_the_moment_it_is_issued(client, db):
    """**The claim the screen makes, checked the way a consumer would.**

    Two columns reading `active` is the mechanism. A credential that mints a
    token is the outcome, and it is the only thing that separates this from an
    INSERT that ran. Both halves are asserted separately first, because the
    failure mode is activating one: an approved account with an inactive grant
    gets a token carrying no scope, and an active grant against an unapproved
    account gets no token at all. Both surface minutes later at the consumer,
    with a message pointing nowhere near this endpoint.
    """
    product = _shareable_product(db)
    res = client.post(f"/helix/api/v1/products/{product['id']}/shares",
                      json={"stage": "prod"},
                      headers=_headers(MAKER, "reviewer"))
    assert res.status_code == 201, res.text
    got = res.json()
    share_id, account_id = got["share_id"], got["service_account_id"]

    try:
        assert got["state"] == "active", got["state"]
        assert got["client_secret"], "no secret at the one moment it exists"
        # THE FACT, NOT THE SENTENCE. This asserted `"work immediately" in
        # got["next"]` -- pinning a test to marketing copy, so shortening the
        # dialog's prose failed a test that was not about the dialog. What the
        # caller actually needs is an expiry it can show, and that it is in the
        # future.
        assert got["warning"], "the one-shot secret must be flagged as one-shot"
        assert got["expires_at"], "no expiry for a credential that expires"
        assert (
            datetime.fromisoformat(got["expires_at"]) > datetime.now(timezone.utc)
        ), got["expires_at"]

        grant = db.q("SELECT state FROM helix_consumption_grants WHERE id = :g",
                     g=share_id)[0]
        assert grant["state"] == "active", grant["state"]
        account = db.q("SELECT status FROM helix_service_accounts WHERE id = :a",
                       a=account_id)[0]
        assert account["status"] == "active", (
            f"the grant is active but the credential is {account['status']!r} — "
            f"the consumer cannot obtain a token at all"
        )

        token = _token(client, got["client_id"], got["client_secret"])
        assert token.status_code == 200, (
            f"a freshly issued share cannot obtain a token ({token.status_code}): "
            f"{token.text[:200]}"
        )
    finally:
        _cleanup(db, share_id, account_id)


@needs_db
def test_revoking_a_share_kills_its_credential(client, db):
    """**Revoke is the control that replaced the approval, so it must bite.**

    With nobody confirming a share before it goes live, switching one off is
    the only thing standing between a mistake and an outside agent reading
    governed meaning indefinitely. Asserted on the token endpoint rather than
    on the `state` column: a row that says `revoked` while the credential still
    authenticates is the worst of both — it reads as handled and is not.
    """
    product = _shareable_product(db)
    res = client.post(f"/helix/api/v1/products/{product['id']}/shares",
                      json={"stage": "prod"},
                      headers=_headers(MAKER, "reviewer"))
    assert res.status_code == 201, res.text
    got = res.json()
    share_id, account_id = got["share_id"], got["service_account_id"]

    try:
        assert _token(client, got["client_id"], got["client_secret"]).status_code == 200

        off = client.post(f"/helix/api/v1/shares/{share_id}:revoke",
                          headers=_headers(CHECKER, "workspace_admin"))
        assert off.status_code == 200, off.text

        after = _token(client, got["client_id"], got["client_secret"])
        assert after.status_code >= 400, (
            "the share was revoked and its credential still obtains a token"
        )
    finally:
        _cleanup(db, share_id, account_id)


@needs_db
def test_a_share_is_pinned_to_the_version_serving_its_stage(client, db):
    """**A credential reads ONE frozen version, never "whatever is current".**

    `product_version_id` is not decoration on the grant. `mcp_routes` builds the
    read's temporal coordinate from it — `coordinate_from_request` →
    `resolve_pin` → the version's `pinned_recorded_at` — and passes it to
    `bundle_for_lake` as `coord`. With the column NULL there is no coordinate,
    so `coord=None` and the bundle is assembled at NOW.

    That is the defect this guards, and it is worse than "answers drift when a
    new version publishes": an unpinned grant does not read the released
    version at all. It reads the **live lake** — every edit a curator has saved
    since, unfrozen, unapproved, unreleased. A consumer would watch meaning
    change under it between two calls, which is precisely what freezing a
    candidate and gating its release exists to prevent.

    Asserted against the release POINTER rather than the versions table,
    because that pointer is what the gate writes and is therefore the only
    definition of "serving this stage" that cannot disagree with the console.
    """
    product = _shareable_product(db)
    res = client.post(f"/helix/api/v1/products/{product['id']}/shares",
                      json={"stage": "prod"},
                      headers=_headers(MAKER, "reviewer"))
    assert res.status_code == 201, res.text
    got = res.json()
    share_id, account_id = got["share_id"], got["service_account_id"]

    try:
        pinned = db.q("SELECT product_version_id FROM helix_consumption_grants "
                      " WHERE id = :g", g=share_id)[0]["product_version_id"]
        assert pinned is not None, (
            "the share is unpinned — it will read the live lake, not the "
            "released version, and unapproved edits will reach the consumer"
        )

        serving = db.q("SELECT current_prod_version_id FROM helix_context_products "
                       " WHERE id = :p", p=product["id"])[0]["current_prod_version_id"]
        assert str(pinned) == str(serving), (
            f"pinned to {pinned}, but Prod is serving {serving} — the credential "
            f"reads a version this stage does not"
        )

        # AND THE DIALOG SAYS SO. A pin the operator cannot see is a pin they
        # cannot reason about when somebody asks which version answered.
        binding = got["connection"]["binding"]
        assert binding["pinned"] is True, binding
        assert binding["product_version_id"] == str(serving), binding
    finally:
        _cleanup(db, share_id, account_id)


@needs_db
def test_the_share_list_is_scoped_to_the_stage_it_was_asked_for(client, db):
    """**A Prod credential in a UAT list is an invitation to revoke the wrong one.**

    The dialog opens from a stage tab and lists what already exists. Showing
    every stage there put a live Prod credential under a heading saying UAT,
    beside a trash button — and the two are indistinguishable once the client
    id is off the row.

    The filter is server-side and optional: omit it and the endpoint still
    answers "every share of this product", which is what a governance view
    wants.
    """
    product = _shareable_product(db, "prod")
    res = client.post(f"/helix/api/v1/products/{product['id']}/shares",
                      json={"stage": "prod"},
                      headers=_headers(MAKER, "reviewer"))
    assert res.status_code == 201, res.text
    got = res.json()
    share_id, account_id = got["share_id"], got["service_account_id"]

    try:
        base = f"/helix/api/v1/products/{product['id']}/shares"
        h = _headers(CHECKER, "workspace_admin")

        prod = client.get(f"{base}?stage=prod", headers=h).json()["shares"]
        assert any(x["id"] == share_id for x in prod), "the Prod share is missing from Prod"

        # EVERY FIELD THE DIALOG RENDERS, asked for by name. The row is built by
        # a comprehension, so a column the SELECT forgot raises only when there
        # is a row to build — and these tests ran green against a 500 because
        # the list they exercised happened to be empty. Naming the keys is what
        # makes an absent column fail here instead of in somebody's browser.
        row = next(x for x in prod if x["id"] == share_id)
        for key in ("name", "version", "stage", "state", "owner",
                    "owner_role", "created_at", "client_id"):
            assert key in row, f"the share list does not carry {key!r}: {sorted(row)}"

        assert all(x["stage"] == "prod" for x in prod), (
            f"the Prod list carries other stages: "
            f"{sorted({x['stage'] for x in prod})}"
        )

        uat = client.get(f"{base}?stage=uat", headers=h).json()["shares"]
        assert not any(x["id"] == share_id for x in uat), (
            "a Prod credential is listed under UAT, next to a revoke button"
        )

        # Unfiltered still means everything.
        every = client.get(base, headers=h).json()["shares"]
        assert any(x["id"] == share_id for x in every), (
            "the unfiltered list dropped a share — the filter is not optional"
        )
    finally:
        _cleanup(db, share_id, account_id)

"""The bell has something behind it, and it is one writer.

**The defect.** The notification button in the top bar had no `onClick` and a
hardcoded unread dot. It always claimed something was waiting and never showed
what — which is worse than no bell, because you learn to ignore the one signal
the bar carries.

Helix had nowhere to record that something happened. `helix_notifications`
(migration 0071) is that place, and `notify.py` is the only thing that writes
it: seven surfaces raise notifications, and seven near-identical INSERTs is
seven places to forget the org, the upsert or the best-effort wrapper. This
repository has paid for that shape twice — seven copies of
`_resolve_super_admin_user_id`, ten of `_get_scope_memberships`.
"""
from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest

CORE = Path(__file__).resolve().parents[1]
API = CORE / "app" / "api"

_URL = os.environ.get("HELIX_DATABASE_URL") or os.environ.get("HELIX_MIGRATION_DATABASE_URL")
needs_db = pytest.mark.skipif(not _URL, reason="HELIX_DATABASE_URL is not set.")

ORG = "8a70d570-aa7f-4be1-8456-611370c99cf7"


# --------------------------------------------------------------------------- #
#  One writer
# --------------------------------------------------------------------------- #

def test_nothing_inserts_into_the_table_except_notify():
    """Seven surfaces, one INSERT. A second one is a second place to forget
    the upsert, and the panel fills with the same sentence three times."""
    writers = []
    for f in API.glob("*.py"):
        if f.name == "notify.py":
            continue
        if "INSERT INTO helix_notifications" in f.read_text(encoding="utf-8"):
            writers.append(f.name)
    assert not writers, f"these write the table directly instead of calling notify(): {writers}"


def test_it_never_raises_on_the_caller():
    """The act being announced has ALREADY happened — the lake exists, the
    version is in Prod. Failing the caller because the announcement could not
    be written would lose the act to protect the notice of it."""
    src = (API / "notify.py").read_text(encoding="utf-8")
    body = src[src.index("def notify("):]
    body = body[: body.index("\ndef ", 1)]
    assert "except Exception" in body and "log.warning" in body, (
        "notify() propagates; a failed notification would take down the act "
        "it describes"
    )


def test_an_unknown_kind_fails_at_the_call():
    """A typo becomes a row nothing can ever match. Cheap to catch here."""
    import app.api.notify as n

    class _S:
        principal = type("P", (), {"org_id": ORG, "user_id": uuid.uuid4()})()

    with pytest.raises(ValueError):
        n.notify(_S(), recipient=uuid.uuid4(), kind="lake.exploded",
                 subject_type="lake", subject_id=uuid.uuid4(), title="x")


def test_nobody_to_tell_is_not_an_error():
    """`resolve_approver` returns None for a workspace mid-handover. There is
    then nobody to notify, which is a fact rather than a failure — the request
    is still recorded and still shows in the queue."""
    import app.api.notify as n

    n.notify(None, recipient=None, kind="product.submitted",
             subject_type="product_version", subject_id=uuid.uuid4(), title="x")


def test_every_event_the_owner_asked_for_is_wired():
    """Lake created, product created, sent for approval, approved, and the
    model gate. Pinned by KIND so removing a call site is visible here."""
    from app.api.notify import KINDS

    for kind in ("lake.created", "product.created", "product.submitted",
                 "product.approved", "product.rejected", "product.promoted",
                 "model.requested", "model.approved"):
        assert kind in KINDS

    wired = {
        "build_routes.py": ("lake.created", "product.created"),
        "release_routes.py": ("product.submitted", "product.approved",
                              "product.rejected", "product.promoted"),
    }
    for fname, kinds in wired.items():
        src = (API / fname).read_text(encoding="utf-8")
        for k in kinds:
            assert f'kind="{k}"' in src, f"{fname} no longer raises {k}"


# --------------------------------------------------------------------------- #
#  Behaviour, against the real table
# --------------------------------------------------------------------------- #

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
def test_the_same_event_twice_is_one_line(dev_client):
    """THE UNIQUE CONSTRAINT IS THE DESIGN. A candidate submitted, withdrawn
    and submitted again is one entry moved back to the top — not three
    identical sentences, which is how a panel becomes something people stop
    reading."""
    import sqlalchemy as sa

    from app.api.notify import notify

    eng = sa.create_engine(_URL, future=True)
    me, subject = uuid.uuid4(), uuid.uuid4()

    class _Scoped:
        def __init__(self, con):
            self.session = con
            self.principal = type("P", (), {"org_id": ORG, "user_id": me})()

    try:
        with eng.connect() as con:
            con.execute(sa.text("SELECT set_config('helix.org_id', :o, true)"), {"o": ORG})
            s = _Scoped(con)
            notify(s, recipient=me, kind="product.submitted",
                   subject_type="product_version", subject_id=subject, title="first")
            notify(s, recipient=me, kind="product.submitted",
                   subject_type="product_version", subject_id=subject, title="second")
            con.commit()

            rows = con.execute(
                sa.text("SELECT title, read_at FROM helix_notifications "
                        " WHERE recipient_user_id = :me"), {"me": str(me)}
            ).mappings().all()

        assert len(rows) == 1, f"{len(rows)} rows for one subject; the upsert is gone"
        assert rows[0]["title"] == "second", "the repeat did not refresh the title"
        assert rows[0]["read_at"] is None, "a repeat must come back unread"
    finally:
        with eng.connect() as con:
            con.execute(sa.text("SELECT set_config('helix.org_id', :o, true)"), {"o": ORG})
            con.execute(sa.text("DELETE FROM helix_notifications WHERE recipient_user_id = :me"),
                        {"me": str(me)})
            con.commit()


@needs_db
def test_list_and_dismiss_through_the_api(dev_client):
    """End to end: it arrives, it is mine alone, dismissing removes it from the
    panel, and the row survives for the record."""
    import sqlalchemy as sa

    eng = sa.create_engine(_URL, future=True)
    me, other = uuid.uuid4(), uuid.uuid4()

    def seed(who, title):
        with eng.connect() as con:
            con.execute(sa.text("SELECT set_config('helix.org_id', :o, true)"), {"o": ORG})
            con.execute(sa.text(
                "INSERT INTO helix_notifications "
                "  (org_id, recipient_user_id, kind, subject_type, subject_id, title) "
                "VALUES (CAST(:o AS uuid), :w, 'lake.created', 'lake', :s, :t)"),
                {"o": ORG, "w": str(who), "s": str(uuid.uuid4()), "t": title})
            con.commit()

    def head(uid):
        return {"X-Helix-Org": ORG, "X-Helix-User": str(uid),
                "X-Helix-Role": "creator", "X-Helix-Scopes": "org.pwc.finance"}

    try:
        seed(me, "mine")
        seed(other, "theirs")

        r = dev_client.get("/helix/api/v1/notifications", headers=head(me))
        assert r.status_code == 200, r.text
        got = r.json()
        titles = [n["title"] for n in got["notifications"]]
        assert "mine" in titles
        assert "theirs" not in titles, (
            "one person can read another's notifications; the recipient "
            "predicate IS the authorisation on these routes"
        )
        assert got["unread"] >= 1

        nid = next(n["id"] for n in got["notifications"] if n["title"] == "mine")

        # SOMEBODY ELSE CANNOT DISMISS IT. Silent rather than 404 — confirming
        # the id is real would leak that it exists.
        assert dev_client.post(
            f"/helix/api/v1/notifications/{nid}:dismiss", headers=head(other)
        ).status_code == 204
        with eng.connect() as con:
            con.execute(sa.text("SELECT set_config('helix.org_id', :o, true)"), {"o": ORG})
            still = con.execute(sa.text(
                "SELECT read_at FROM helix_notifications WHERE id = :i"), {"i": nid}).scalar()
        assert still is None, "another person's dismiss marked my notification read"

        assert dev_client.post(
            f"/helix/api/v1/notifications/{nid}:dismiss", headers=head(me)
        ).status_code == 204

        after = dev_client.get("/helix/api/v1/notifications", headers=head(me)).json()
        assert "mine" not in [n["title"] for n in after["notifications"]]

        # READ, NOT DELETED. "What was this person told, and when did they see
        # it" is a question an access review asks.
        with eng.connect() as con:
            con.execute(sa.text("SELECT set_config('helix.org_id', :o, true)"), {"o": ORG})
            row = con.execute(sa.text(
                "SELECT read_at FROM helix_notifications WHERE id = :i"), {"i": nid}).first()
        assert row is not None, "dismissing DELETED the row; the record is gone"
        assert row[0] is not None, "dismissed but not marked read"
    finally:
        with eng.connect() as con:
            con.execute(sa.text("SELECT set_config('helix.org_id', :o, true)"), {"o": ORG})
            con.execute(sa.text(
                "DELETE FROM helix_notifications WHERE recipient_user_id IN (:a, :b)"),
                {"a": str(me), "b": str(other)})
            con.commit()


# --------------------------------------------------------------------------- #
#  The bell agrees with the queue
# --------------------------------------------------------------------------- #

def test_a_submission_tells_everyone_who_can_decide_it():
    """THE DEFECT, as an assertion.

    A Creator submitted `product demo` v3. `request_to` resolved to the
    Workspace Admin and only they were notified — while the queue shows a
    request to anybody whose SCOPE COVERS it, so the Super Admin saw "Nothing
    new" above a My Work list containing exactly that request. The screen and
    the bell disagreed about who needed telling.

    `request_to` stays singular: a request addressed to everybody is one nobody
    owns, and the inbox count and ordering rest on that column naming one desk.
    What changed is that the NOTIFICATION follows the queue's rule.
    """
    src = (API / "release_routes.py").read_text(encoding="utf-8")
    for fn in ("submit_for_uat", "request_prod"):
        body = src[src.index(f"def {fn}("):]
        body = body[: body.index(chr(10) + "@router.")]
        assert "resolve_approvers(" in body, (
            f"{fn} notifies a single approver again; everyone whose scope "
            f"covers the request sees it in their queue and must be told"
        )
        assert "notify_many(" in body
        # The record still names ONE desk.
        assert "resolve_approver(" in body, (
            f"{fn} stopped resolving a single `request_to`; the inbox count "
            f"and ordering depend on that column being singular"
        )

    model = (API / "model_routes.py").read_text(encoding="utf-8")
    assert "resolve_approvers(" in model, "the model gate still tells one person"


def test_the_plural_resolver_is_the_queues_own_rule():
    """Derived from the same roles and scopes as `resolve_approver`, so the set
    IS the one the queue would show — not a second idea of who an approver is,
    which is how the two came to disagree in the first place."""
    import ast

    src = (API / "approver.py").read_text(encoding="utf-8")
    fn = next(n for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.FunctionDef) and n.name == "resolve_approvers")
    body = ast.unparse(fn)
    assert "_ROUTING_ORDER" in body, "it uses its own role list"
    assert "_holders(" in body, "it asks the control plane a different way"
    assert "_org_root(" in body, (
        "it does not reach the org root, so a Super Admin bound above the "
        "workspace is left out — the exact person who was missed"
    )


def test_a_control_plane_failure_does_not_refuse_the_submission():
    """This feeds a notification. A bell nobody rang is a smaller loss than a
    submission refused because the control plane was slow, and the request is
    recorded and queued either way."""
    import ast

    src = (API / "approver.py").read_text(encoding="utf-8")
    fn = next(n for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.FunctionDef) and n.name == "resolve_approvers")
    body = ast.unparse(fn)
    assert "except Exception" in body and "continue" in body, (
        "a failed lookup propagates; one unreachable role would take the "
        "whole submission down"
    )

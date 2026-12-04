"""What `graph/resync` must NOTICE — the three ways it failed to.

Every defect this file guards against had the same shape: the endpoint answered
200, the screen rendered, and the number it rendered was wrong. None of them
would have been caught by asserting that the response parsed.

  1. The staleness clock read `updated_at`, a NULLABLE column with no default
     that almost nothing writes — 2 of 2940 live concepts carried a value. A
     freshly edited concept therefore counted as UNCHANGED, and the board said
     "0 changed" over a product whose meaning had just moved.

  2. A RETIRE mutates the live row in place instead of superseding it, so it
     moved no clock at all and stayed invisible to (1) even after (1) was fixed.

  3. The `project` stage reported `"re-rendered"` while calling nothing but
     `resolve_method()`. The bundle being served was still the old one.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text as T

pytestmark = pytest.mark.graph


def _actor(scoped):
    """A real `ledger.Actor`. Both write paths below append to the hash chain,
    and the chain hashes the actor — `None` is not a stand-in for a person."""
    from app import ledger

    return ledger.Actor.user(scoped.principal.user_id)


def _lake(scoped):
    lake = scoped.session.execute(
        T("SELECT id FROM helix_lakes WHERE org_id = :o LIMIT 1"),
        {"o": scoped.org_id},
    ).scalar()
    if lake is None:
        pytest.skip("no lake in this database")
    return lake


def _product(scoped, *, compiled: bool):
    """A product, optionally with a build watermark an hour in the past."""
    lake = _lake(scoped)
    pid = uuid.uuid4()
    stamp = "now() - interval '1 hour'" if compiled else "NULL"
    workspace = scoped.session.execute(
        T("SELECT workspace_id FROM helix_context_products WHERE org_id = :o LIMIT 1"),
        {"o": scoped.org_id},
    ).scalar()
    if workspace is None:
        pytest.skip("no workspace to attach a test product to")
    scoped.session.execute(
        T(
            "INSERT INTO helix_context_products "
            "  (id, org_id, lake_id, workspace_id, key, name, owns_meaning_layer, "
            "   dev_compiled_at, created_at) "
            f"VALUES (:id, :o, :l, :w, :k, :n, true, {stamp}, now())"
        ),
        {"id": pid, "o": scoped.org_id, "l": lake, "w": workspace,
         "k": f"resync_test_{pid.hex[:8]}", "n": f"resync-test-{pid.hex[:8]}"},
    )
    return pid, lake


def _concept(scoped, *, product_id, lake_id, path, node_type="Glossary Term",
             recorded_from="now()", updated_at=None, with_vector=False):
    nt = scoped.session.execute(
        T("SELECT id FROM helix_node_type_registry WHERE key = :k"), {"k": node_type},
    ).scalar()
    if nt is None:
        pytest.skip(f"node type {node_type!r} is not registered")
    cid = uuid.uuid4()
    digest = uuid.uuid4().hex
    scoped.session.execute(
        T(
            "INSERT INTO helix_concepts "
            "  (id, org_id, lake_id, product_id, namespace, path, title, node_type_id, "
            "   frontmatter, body_md, lifecycle, sensitivity, recorded_from, updated_at, "
            "   content_hash, data_class) "
            "VALUES "
            "  (:id, :o, :l, :p, 'test', :path, :title, :nt, "
            "   CAST('{}' AS jsonb), 'body', 'draft', 'internal', "
            f"  {recorded_from}, :upd, :hash, 'content')"
        ),
        {"id": cid, "o": scoped.org_id, "l": lake_id, "p": product_id, "path": path,
         "title": path, "nt": nt, "upd": updated_at, "hash": digest},
    )
    if with_vector:
        _embedding(scoped, concept_id=cid, lake_id=lake_id, product_id=product_id,
                   digest=digest)
    return cid


def _embedding(scoped, *, concept_id, lake_id, product_id, digest, dim=1536):
    """A live vector that AGREES with the concept's hash.

    Without one a concept counts as `stale_vectors`, which is correct — no
    vector is the strongest kind of stale — but it means a fixture concept is
    never a settled baseline. Tests about a LATER change need the baseline to
    be genuinely quiet first, or they prove nothing about the change.
    """
    scoped.session.execute(
        T(
            "INSERT INTO helix_concept_embeddings "
            "  (id, org_id, lake_id, product_id, concept_id, scope, embedding, "
            "   model_id, dim, content_hash, recorded_from) "
            "VALUES (:id, :o, :l, :p, :c, 'node', :v, 'test-model', :d, :h, "
            "        now() - interval '90 minutes')"
        ),
        {"id": uuid.uuid4(), "o": scoped.org_id, "l": lake_id, "p": product_id,
         "c": concept_id, "v": "[" + ",".join(["0"] * dim) + "]", "d": dim, "h": digest},
    )


def test_a_new_concept_counts_even_though_updated_at_is_null(scoped_session):
    """THE ORIGINAL BUG, stated as a test.

    `write_concept` inserts and never sets `updated_at`. If the clock reads that
    column the concept is invisible and `changed` is 0 — which is exactly what
    the board reported. `recorded_from` is NOT NULL and set by the same INSERT.
    """
    from app.graph import resync

    pid, lake = _product(scoped_session, compiled=True)
    _concept(scoped_session, product_id=pid, lake_id=lake,
             path="glossary/brand-new", updated_at=None)

    st = resync.status(scoped_session, pid)
    assert st["stale"] is True
    assert st["changed"] == 1, f"a new concept must be counted, got {st}"
    assert st["by_kind"] == {"Glossary Term": 1}


def test_a_retire_is_visible_even_though_it_supersedes_nothing(scoped_session):
    """A retire is an IN-PLACE update, so `recorded_from` does not move.

    Without `updated_at` stamped by `deprecate_concept`, this product looks
    settled while a concept has just been withdrawn from it.
    """
    from app.graph import resync

    pid, lake = _product(scoped_session, compiled=True)
    # Recorded BEFORE the watermark, so `recorded_from` cannot be what makes
    # this count — only the retire itself can.
    cid = _concept(scoped_session, product_id=pid, lake_id=lake,
                   path="glossary/on-its-way-out",
                   recorded_from="now() - interval '2 hours'",
                   with_vector=True)

    settled = resync.status(scoped_session, pid)
    assert settled["stale"] is False, f"expected a settled product, got {settled}"

    scoped_session.session.execute(
        T("UPDATE helix_concepts SET lifecycle = 'retired', updated_at = now() "
          "WHERE id = :id"),
        {"id": cid},
    )

    after = resync.status(scoped_session, pid)
    assert after["stale"] is True, f"a retire must make the product stale, got {after}"
    assert after["changed"] == 1


def test_the_retire_path_itself_stamps_the_clock(scoped_session):
    """Asserted on `deprecate_concept`, not on a hand-written UPDATE.

    The test above proves `status` reads the stamp. This one proves the retire
    actually writes it — otherwise both halves pass while the real path leaves
    `updated_at` NULL and the board stays silent.
    """
    from app.graph import repository

    pid, lake = _product(scoped_session, compiled=True)
    cid = _concept(scoped_session, product_id=pid, lake_id=lake,
                   path="glossary/retired-through-the-front-door")

    repository.deprecate_concept(
        scoped_session, concept_id=cid, lake_id=lake, actor=_actor(scoped_session),
        reason="test",
    )

    stamped = scoped_session.session.execute(
        T("SELECT lifecycle, updated_at FROM helix_concepts WHERE id = :id"), {"id": cid},
    ).one()
    assert stamped.lifecycle == "retired"
    assert stamped.updated_at is not None, "a retire must move a clock something reads"


def test_status_does_not_call_a_never_compiled_product_stale(scoped_session):
    """No build is not the same as a stale build.

    They need different sentences and different buttons: one says "re-sync",
    which would do nothing, and the other says "build".
    """
    from app.graph import resync

    pid, _ = _product(scoped_session, compiled=False)
    st = resync.status(scoped_session, pid)
    assert st["compiled"] is False
    assert st["stale"] is False
    assert "built" in (st.get("note") or "")


def test_the_project_stage_actually_renders(monkeypatch, scoped_session):
    """It used to resolve the method, read its key, and report "re-rendered".

    The assertion is on the CALL, not on the wording — a stage that reports work
    it did not do is the failure, and the wording was the only part of it that
    was ever right.
    """
    from app.compile import registry
    from app.graph import embedding_job, resync

    pid, lake = _product(scoped_session, compiled=True)
    _concept(scoped_session, product_id=pid, lake_id=lake, path="glossary/forces-a-resync")

    calls: list[dict] = []

    class _Recording:
        method = "test_method"
        concepts = 7
        relationships = 3
        location = "test:1"
        warnings: list[str] = []

        def render(self, scoped, *, lake_id, product_id, job_id=None):
            calls.append({"lake_id": lake_id, "product_id": product_id})
            return self

    class _Emb:
        ok, embedded, skipped, failed = True, 0, 0, 0
        summary, remediation = "stubbed", None

    monkeypatch.setattr(registry, "resolve_method", lambda stored: _Recording())
    monkeypatch.setattr(embedding_job, "run", lambda *a, **k: _Emb())

    out = resync.resync(scoped_session, pid, actor=_actor(scoped_session))

    assert out["ran"] is True
    assert calls, "the project stage reported success without calling render()"
    assert calls[0]["product_id"] == pid
    project = next(s for s in out["stages"] if s["stage"] == "project")
    assert project["ok"] is True
    assert project["concepts"] == 7 and project["relationships"] == 3

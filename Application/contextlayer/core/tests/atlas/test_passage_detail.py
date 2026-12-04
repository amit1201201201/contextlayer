"""One passage, by the id a citation names.

Every proposal the engine makes cites passage ids, and the only way to read one
was to fetch its whole document and search the array. So a reviewer deciding a
proposal either navigated away from the queue — losing their place — or accepted
a claim without reading the sentence behind it. The second is what happens,
because it is one click cheaper.

Run against real rows because the interesting parts are all scope and shape: the
overlay must not resolve a sibling product's passage, and the OCR note must
appear on the card rather than in a log.
"""
from __future__ import annotations

import hashlib
import uuid

import pytest
from sqlalchemy import text

from app.api.editor_routes import passage_detail


class _Scoped:
    def __init__(self, session, org_id):
        self.session = session
        self.org_id = org_id


@pytest.fixture
def passages(owner_engine, org_a):
    """A document with three passages in two layers."""
    ids = {k: uuid.uuid4() for k in ("lake", "prod_a", "prod_b", "doc", "p1", "p2", "p3")}
    conn = owner_engine.connect()
    tx = conn.begin()
    conn.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org_a)})

    ws = conn.execute(text(
        "SELECT workspace_id FROM helix_lakes WHERE org_id = :o LIMIT 1"), {"o": org_a}).scalar()
    if ws is None:
        tx.rollback(); conn.close()
        pytest.skip("no workspace in this org")

    tag = ids["lake"].hex[:8]
    conn.execute(text(
        "INSERT INTO helix_lakes (id, org_id, workspace_id, key, name, scope_path) "
        "VALUES (:i, :o, :w, :k, 'passage fixture', :p)"),
        {"i": ids["lake"], "o": org_a, "w": ws, "k": f"pass-{tag}", "p": f"pass_{tag}"})
    for key in ("prod_a", "prod_b"):
        conn.execute(text(
            "INSERT INTO helix_context_products "
            "  (id, org_id, workspace_id, lake_id, key, name) "
            "VALUES (:i, :o, :w, :l, :k, :n)"),
            {"i": ids[key], "o": org_a, "w": ws, "l": ids["lake"],
             "k": f"{key}-{ids[key].hex[:8]}", "n": key})

    nt = conn.execute(text(
        "SELECT id FROM helix_node_type_registry WHERE key = 'Document'")).scalar()
    conn.execute(text(
        "INSERT INTO helix_concepts (id, org_id, lake_id, product_id, path, title, "
        "  node_type_id, lifecycle) "
        "VALUES (:i, :o, :l, :p, :path, 'Leave Policy 2026', :nt, 'draft')"),
        {"i": ids["doc"], "o": org_a, "l": ids["lake"], "p": ids["prod_a"],
         "path": f"documents/leave-policy-{tag}", "nt": nt})

    def passage(key, ordinal, body, *, product, extraction="text", heading=None):
        conn.execute(
            text("INSERT INTO helix_passages "
                 "  (id, org_id, lake_id, product_id, document_concept_id, ordinal, "
                 "   text, kind, page_from, page_to, section, heading_path, "
                 "   token_count, char_count, extraction, content_hash) "
                 "VALUES (:i, :o, :l, :p, :doc, :ord, :t, 'prose', :pg, :pg, :sec, "
                 # `content_hash` is NOT NULL, and rightly so: the digest is
                 # what makes a passage comparable across a re-ingest, which is
                 # how a citation survives its document being replaced.
                 #
                 # Computed in Python rather than as sha256(:t) in SQL: binding
                 # one parameter in both a text and a bytea position makes the
                 # type undeducible and PostgreSQL refuses the statement.
                 "        CAST(:hp AS text[]), :tok, :ch, :ex, :hash)"),
            {"i": ids[key], "o": org_a, "l": ids["lake"], "p": product,
             "doc": ids["doc"], "ord": ordinal, "t": body, "pg": ordinal,
             "sec": (heading or [None])[-1], "hp": heading or [], "tok": len(body.split()),
             "ch": len(body), "ex": extraction,
             "hash": hashlib.sha256(body.encode()).hexdigest()},
        )

    passage("p1", 1, "Employees accrue 1.75 days of leave per completed month.",
            product=ids["prod_a"], heading=["4. Leave", "4.1 Accrual"])
    passage("p2", 2, "Dental treatment unless arising from an accident.",
            product=ids["prod_a"], extraction="ocr:tesseract",
            heading=["4. Leave", "4.2 Exclusions"])
    # A sibling product's private passage in the same lake.
    passage("p3", 3, "Product B's private clause.", product=ids["prod_b"])

    yield ids, _Scoped(conn, org_a)
    tx.rollback()
    conn.close()


def test_a_citation_resolves_to_the_sentence_behind_it(passages):
    ids, scoped = passages
    out = passage_detail(
        lake_id=ids["lake"], passage_id=ids["p1"],
        product_id=ids["prod_a"], scoped=scoped,
    )

    assert "1.75 days" in out["passage"]["text"]
    assert out["document"]["title"] == "Leave Policy 2026"


def test_the_heading_path_comes_with_it(passages):
    """A clause means the opposite of itself without its heading.

    "Dental treatment unless arising from an accident" is a covered benefit or
    an exclusion depending entirely on whether it sits under "4.2 Exclusions",
    and a card that omitted that would be evidence that misleads.
    """
    ids, scoped = passages
    out = passage_detail(
        lake_id=ids["lake"], passage_id=ids["p2"],
        product_id=ids["prod_a"], scoped=scoped,
    )
    assert out["passage"]["heading_path"] == ["4. Leave", "4.2 Exclusions"]


def test_an_ocr_passage_says_so_on_the_card(passages):
    """Transcription risk belongs where the sentence is read, not in a log."""
    ids, scoped = passages
    out = passage_detail(
        lake_id=ids["lake"], passage_id=ids["p2"],
        product_id=ids["prod_a"], scoped=scoped,
    )
    assert out["transcription_note"] is not None
    assert "OCR" in out["transcription_note"]


def test_a_clean_passage_carries_no_warning(passages):
    """A note on every card is a note on no card."""
    ids, scoped = passages
    out = passage_detail(
        lake_id=ids["lake"], passage_id=ids["p1"],
        product_id=ids["prod_a"], scoped=scoped,
    )
    assert out["transcription_note"] is None


def test_the_position_says_where_in_the_document_it_sits(passages):
    """A reviewer needs to know a clause is the second of three."""
    ids, scoped = passages
    out = passage_detail(
        lake_id=ids["lake"], passage_id=ids["p2"],
        product_id=ids["prod_a"], scoped=scoped,
    )
    assert out["position"] == {"at": 2, "of": 3}


def test_a_sibling_products_passage_is_not_resolvable(passages):
    """The overlay, on the evidence layer.

    A citation is a URL a curious reviewer can edit. If this resolved on
    product id alone it would be a read-any-passage endpoint with a passage id
    for authentication.
    """
    ids, scoped = passages
    with pytest.raises(Exception) as exc:
        passage_detail(
            lake_id=ids["lake"], passage_id=ids["p3"],
            product_id=ids["prod_a"], scoped=scoped,
        )
    assert "passage" in str(getattr(exc.value, "detail", exc.value)).lower()


def test_the_missing_passage_error_is_constructed_correctly(passages):
    """`not_found` is keyword-only.

    Called positionally it raises TypeError from inside the error path — the one
    place a mistake is least likely to be noticed, because it only fires when
    something has already gone wrong.
    """
    ids, scoped = passages
    with pytest.raises(Exception) as exc:
        passage_detail(
            lake_id=ids["lake"], passage_id=uuid.uuid4(),
            product_id=ids["prod_a"], scoped=scoped,
        )
    assert not isinstance(exc.value, TypeError), (
        "the error path itself raised a TypeError"
    )
    # `remediation` is its own field, not part of `str(error)` — a reader
    # checking the string alone would conclude it was never set.
    remediation = getattr(exc.value, "remediation", "") or ""
    assert "another product" in remediation or "superseded" in remediation, (
        "a not-found must say what would explain it"
    )
    assert (getattr(exc.value, "details", {}) or {}).get("passage_id"), (
        "the id that failed to resolve must reach the caller"
    )


def test_a_lake_scoped_reader_sees_only_shared_passages(passages):
    """No product means the shared layer, matching every other overlay read."""
    ids, scoped = passages
    with pytest.raises(Exception):
        passage_detail(
            lake_id=ids["lake"], passage_id=ids["p1"],
            product_id=None, scoped=scoped,
        )

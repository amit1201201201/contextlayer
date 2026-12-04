"""Documents link to each other, and the closure over those links terminates.

A document could only ever be the TARGET of an edge — `grounded_in`, from the
rule read out of it. Nothing ran document to document, so six policies that
plainly refer to one another compiled into six islands and no question spanning
two of them could be answered.

These pin the two halves separately, because they fail in different ways: the
DETECTION can invent a link that is not in the text, and the TRAVERSAL can miss
one that is — or never finish. A corpus of policies cites in cycles as a matter
of course, and a closure that does not carry its own path walks them for ever.
"""
from __future__ import annotations

import importlib
import uuid
from dataclasses import dataclass

import pytest
from sqlalchemy import text as T

pytestmark = pytest.mark.graph

dl = importlib.import_module("app.graph.document_links")


@dataclass
class _Doc:
    id: uuid.UUID
    title: str


@dataclass
class _Pas:
    id: uuid.UUID
    document_concept_id: uuid.UUID
    ordinal: int
    text: str


def _corpus():
    """Three documents: A states its code and cites B; B cites C; C cites nobody.

    Modelled on the real corpus rather than invented — a handbook that names two
    other policies by reference code is exactly what the reference estate does.
    """
    a, b, c = (uuid.uuid4() for _ in range(3))
    docs = [
        _Doc(a, "Alpha_Handbook_FY2026.docx"),
        _Doc(b, "Bravo_Compensation_Policy_FY2026.pdf"),
        _Doc(c, "Charlie_Conduct_Standard.pdf"),
    ]
    passages = [
        _Pas(uuid.uuid4(), a, 0, "Alpha Handbook. Document reference XX-POL-001 v1."),
        _Pas(uuid.uuid4(), a, 1, "Pay is set out in XX-POL-014."),
        _Pas(uuid.uuid4(), b, 0, "Bravo Compensation. Document reference XX-POL-014 v2."),
        _Pas(uuid.uuid4(), b, 1, "Conduct obligations are in XX-POL-030."),
        _Pas(uuid.uuid4(), c, 0, "Charlie Conduct. Document reference XX-POL-030 v3."),
    ]
    return docs, passages, (a, b, c)


class TestDetection:
    def test_a_cited_code_becomes_a_reference(self):
        docs, passages, (a, b, _) = _corpus()
        idx = dl.build_index(docs, {d.id: [p.text for p in passages
                                           if p.document_concept_id == d.id and p.ordinal == 0]
                                    for d in docs})
        refs = dl.find_references(docs, passages, idx)
        pairs = {(r.from_doc, r.to_doc) for r in refs if r.to_doc}
        assert (a, b) in pairs, "the handbook's citation of the pay policy was missed"

    def test_a_document_does_not_cite_itself(self):
        """Every document states its own code in its header. Read carelessly
        that is a self-citation on every document in the corpus."""
        docs, passages, _ = _corpus()
        idx = dl.build_index(docs, {d.id: [p.text for p in passages
                                           if p.document_concept_id == d.id and p.ordinal == 0]
                                    for d in docs})
        refs = dl.find_references(docs, passages, idx)
        assert not [r for r in refs if r.from_doc == r.to_doc]

    def test_a_grade_range_is_not_a_document_reference(self):
        """The false positive that got through the first run. `A1-SA2` is a pay
        band in a leave-entitlement table; read as a code it made the leave
        policy cite a document called "A1-SA2"."""
        for token in ("A1-SA2", "M1-M2", "SA1-SA2", "follow-up", "net-to-gross"):
            assert not dl._CODE_RE.findall(token), f"{token} matched as a code"

    def test_a_code_claimed_by_two_documents_is_never_matched(self):
        """A citation that could point at either of two documents points at
        neither. Reported as contested rather than resolved by a coin toss."""
        a, b = uuid.uuid4(), uuid.uuid4()
        docs = [_Doc(a, "Alpha_Handbook_FY2026.docx"), _Doc(b, "Bravo_Policy_FY2026.pdf")]
        headers = {a: ["reference XX-POL-001"], b: ["reference XX-POL-001"]}
        idx = dl.build_index(docs, headers)
        assert "XX-POL-001" in idx.contested
        assert "XX-POL-001" not in idx.codes

    def test_a_code_nobody_owns_is_reported_not_invented(self):
        """The corpus refers to a document outside the estate. That is a fact
        about what is connected, not a defect to hide."""
        a = uuid.uuid4()
        docs = [_Doc(a, "Alpha_Handbook_FY2026.docx"), _Doc(uuid.uuid4(), "Bravo_Policy_FY2026.pdf")]
        passages = [
            _Pas(uuid.uuid4(), a, 0, "Alpha. Document reference XX-POL-001 v1."),
            _Pas(uuid.uuid4(), a, 1, "See also ZZ-EXT-999 held by the group."),
        ]
        idx = dl.build_index(docs, {a: [passages[0].text]})
        refs = dl.find_references(docs, passages, idx)
        dangling = [r for r in refs if r.to_doc is None]
        assert len(dangling) == 1 and dangling[0].dangling_code == "ZZ-EXT-999"

    def test_every_reference_carries_its_evidence(self):
        """A link a reviewer cannot check is a link they have to take on trust."""
        docs, passages, _ = _corpus()
        idx = dl.build_index(docs, {d.id: [p.text for p in passages
                                           if p.document_concept_id == d.id and p.ordinal == 0]
                                    for d in docs})
        for r in dl.find_references(docs, passages, idx):
            assert r.passage_id and r.quote and r.matched
            assert r.matched.lower() in r.quote.lower() or r.how == "title"


class TestWritingIsIdempotent:
    def test_a_second_run_writes_nothing(self, scoped_session):
        """A re-accept runs this again. Without a guard it wrote a second copy
        of every link each time — five, then ten, then fifteen — because
        `ON CONFLICT DO NOTHING` cannot fire on a natural key containing a NULL
        `effective_from`."""
        import importlib as _il

        dlm = _il.import_module("app.graph.document_links")
        lake, product, ids = _seed_documents_with_codes(scoped_session)
        actor = _actor(scoped_session)

        first = dlm.write_links(scoped_session, lake_id=lake, product_id=product, actor=actor)
        second = dlm.write_links(scoped_session, lake_id=lake, product_id=product, actor=actor)

        assert first["written"] >= 1, "the first run wrote nothing to be idempotent about"
        assert second["written"] == 0, f"a second run wrote {second['written']} duplicate link(s)"
        assert second["already_present"] == first["written"]


class TestTheClosure:
    def test_multi_hop_reaches_the_far_end(self, scoped_session):
        """A cites B, B cites C. C must be reachable from A at two hops — the
        whole point, and the thing a neighbour lookup cannot do."""
        lake, product, ids = _seed_graph(scoped_session)
        a, b, c = ids
        got = {r["id"]: r["hops"] for r in
               dl.reachable(scoped_session, start=a, product_id=product)}
        assert got.get(str(b)) == 1
        assert got.get(str(c)) == 2

    def test_a_cycle_terminates(self, scoped_session):
        """Policies cite each other both ways routinely. Without the path check
        the closure walks the cycle until the statement is killed."""
        lake, product, ids = _seed_graph(scoped_session, cyclic=True)
        a, b, c = ids
        reached = dl.reachable(scoped_session, start=a, product_id=product, max_depth=8)
        assert {r["id"] for r in reached} == {str(b), str(c)}

    def test_the_shortest_path_wins(self, scoped_session):
        """With A->B->C and A->C, C is one hop away, not two. Reporting the
        longer route would make "two hops" mean "reachable somehow"."""
        lake, product, ids = _seed_graph(scoped_session, shortcut=True)
        a, _, c = ids
        got = {r["id"]: r["hops"] for r in
               dl.reachable(scoped_session, start=a, product_id=product)}
        assert got[str(c)] == 1

    def test_depth_is_respected(self, scoped_session):
        lake, product, ids = _seed_graph(scoped_session)
        a, b, c = ids
        one = dl.reachable(scoped_session, start=a, product_id=product, max_depth=1)
        assert {r["id"] for r in one} == {str(b)}


def _actor(scoped):
    from app import ledger

    return ledger.Actor.user(scoped.principal.user_id)


def _seed_documents_with_codes(scoped):
    """Two Document concepts whose passages state and cite reference codes."""
    lake, product, ids = _seed_graph(scoped, links=False)
    a, b = ids[0], ids[1]
    for doc, ordinal, body in (
        (a, 0, "Alpha Handbook. Document reference ZQ-POL-101 v1."),
        (a, 1, "Pay is set out in ZQ-POL-202."),
        (b, 0, "Bravo Compensation. Document reference ZQ-POL-202 v2."),
    ):
        scoped.session.execute(
            T("INSERT INTO helix_passages "
              "  (id, org_id, lake_id, document_concept_id, ordinal, text, kind, "
              "   char_count, content_hash, extraction, data_class) "
              "VALUES (:id, :o, :l, :d, :n, :body, 'prose', :chars, :h, 'test', 'content')"),
            {"id": uuid.uuid4(), "o": scoped.org_id, "l": lake, "d": doc,
             "n": ordinal, "body": body, "chars": len(body), "h": uuid.uuid4().hex},
        )
    return lake, product, ids


def _seed_graph(scoped, *, cyclic: bool = False, shortcut: bool = False, links: bool = True):
    """Three Document concepts and the `cites` edges between them."""
    lake = scoped.session.execute(
        T("SELECT id FROM helix_lakes WHERE org_id = :o LIMIT 1"), {"o": scoped.org_id},
    ).scalar()
    workspace = scoped.session.execute(
        T("SELECT workspace_id FROM helix_context_products WHERE org_id = :o LIMIT 1"),
        {"o": scoped.org_id},
    ).scalar()
    nt = scoped.session.execute(
        T("SELECT id FROM helix_node_type_registry WHERE org_id = :o AND key = 'Document'"),
        {"o": scoped.org_id},
    ).scalar()
    # SEED THE TYPE RATHER THAN SKIP ON IT. `cites` is a builtin, so an org
    # that has not been seeded since it shipped simply lacks it — and skipping
    # there means the four tests that matter most never run, which is the shape
    # of green tick that hides a broken closure.
    et = scoped.session.execute(
        T("SELECT id, family FROM helix_edge_type_registry "
          " WHERE org_id = :o AND key = 'cites'"),
        {"o": scoped.org_id},
    ).first()
    if et is None:
        from app.graph import registry_seed

        registry_seed.ensure_registry(scoped)
        et = scoped.session.execute(
            T("SELECT id, family FROM helix_edge_type_registry "
              " WHERE org_id = :o AND key = 'cites'"),
            {"o": scoped.org_id},
        ).first()
    if not (lake and workspace and nt and et):
        pytest.skip("this database has no lake, workspace or Document type")

    product = uuid.uuid4()
    scoped.session.execute(
        T("INSERT INTO helix_context_products "
          "  (id, org_id, lake_id, workspace_id, key, name, owns_meaning_layer, created_at) "
          "VALUES (:id, :o, :l, :w, :k, :n, true, now())"),
        {"id": product, "o": scoped.org_id, "l": lake, "w": workspace,
         "k": f"cites_test_{product.hex[:8]}", "n": f"cites-test-{product.hex[:8]}"},
    )
    ids = []
    for name in ("Alpha", "Bravo", "Charlie"):
        cid = uuid.uuid4()
        scoped.session.execute(
            T("INSERT INTO helix_concepts "
              "  (id, org_id, lake_id, product_id, namespace, path, title, node_type_id, "
              "   frontmatter, body_md, lifecycle, sensitivity, content_hash, data_class) "
              "VALUES (:id, :o, :l, :p, 'test', :path, :title, :nt, CAST('{}' AS jsonb), "
              "        'body', 'draft', 'internal', :h, 'content')"),
            {"id": cid, "o": scoped.org_id, "l": lake, "p": product,
             "path": f"docs/{name.lower()}-{product.hex[:6]}", "title": name,
             "nt": nt, "h": uuid.uuid4().hex},
        )
        ids.append(cid)

    a, b, c = ids
    if not links:
        return lake, product, ids
    pairs = [(a, b), (b, c)]
    if cyclic:
        pairs.append((c, a))
    if shortcut:
        pairs.append((a, c))
    for frm, to in pairs:
        scoped.session.execute(
            T("INSERT INTO helix_edges (id, org_id, lake_id, product_id, "
              "   from_concept_id, to_concept_id, edge_type_id, family) "
              "VALUES (:id, :o, :l, :p, :f, :t, :et, :fam)"),
            {"id": uuid.uuid4(), "o": scoped.org_id, "l": lake, "p": product,
             "f": frm, "t": to, "et": et.id, "fam": et.family},
        )
    return lake, product, ids

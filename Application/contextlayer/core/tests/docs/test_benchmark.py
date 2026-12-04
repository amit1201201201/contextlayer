"""Parser and chunker choice, measured rather than asserted.

The converter was adopted on the strength of a comparison written up in a
docstring. The comparison was real, but a paragraph cannot be re-run, cannot be
re-run against a different estate, and stops being true the day a dependency is
upgraded without anything saying so.

No corpus ships with the repository — a benchmark corpus baked into the product
would quietly become the definition of "good", when the only estate that matters
is the customer's. So the harness is tested against files generated here, and the
metric definitions are tested directly.
"""
from __future__ import annotations

import json
import uuid

import pytest

from app.docs import benchmark


class TestMetricDefinitions:
    def test_an_empty_denominator_reports_nothing_measured_not_zero(self):
        """Zero would read as a failing score for a corpus with no instances.

        "none anchored" and "none to anchor" are different findings, and a
        dashboard showing 0% for the second is reporting a defect that does not
        exist.
        """
        assert benchmark._ratio(0, 0) is None
        assert benchmark._ratio(0, 5) == 0.0

    def test_expected_text_is_compared_whitespace_insensitively(self):
        """Otherwise the benchmark measures line wrapping.

        A converter that binds a table cell correctly may still wrap it
        differently from the manifest author's copy-paste.
        """
        assert benchmark._squash("A  B\n C") == benchmark._squash("a b c")

    def test_the_benchmark_version_is_stated(self):
        """A trend line that silently redefines its metric looks continuous."""
        assert isinstance(benchmark.BENCHMARK_VERSION, int)


class TestCorpusMode:
    """Skipped wholesale when the converter extra is not installed.

    A skip here is the honest outcome — benchmarking a parser that is absent
    measures nothing — but a silent one would be the failure mode this whole
    effort keeps finding, so the reason names the missing extra and
    `test_an_absent_converter_is_reported_not_hidden` runs either way.
    """

    @pytest.fixture(autouse=True)
    def _needs_converter(self):
        from app.connect import documents as conv

        if not conv.available():
            pytest.skip(
                "the document converter extra is not installed on this "
                "deployment (pip install -e '.[docs]'); a parser benchmark "
                "without a parser measures nothing"
            )

    def _corpus(self, tmp_path, body: str, **spec):
        doc = tmp_path / "sample.md"
        doc.write_text(body, encoding="utf-8")
        m = tmp_path / "manifest.json"
        m.write_text(json.dumps({
            "name": "generated", "documents": [{"path": "sample.md", **spec}]
        }), encoding="utf-8")
        return m

    def test_a_document_that_yields_its_expected_text_passes(self, tmp_path):
        m = self._corpus(
            tmp_path,
            "# Section One\n\nThe threshold is 42 units per cycle.\n",
            expect_text=["threshold is 42 units"],
        )
        out = benchmark.run_corpus(m)
        assert out["documents"] == 1
        assert out["expected_text_recall"] == 1.0

    def test_missing_expected_text_fails_the_document(self, tmp_path):
        """The load-bearing metric.

        A table extracted column-major still yields plenty of characters, so a
        character count reports success while no value can be attributed to its
        header. Requiring the bound text verbatim is what catches it.
        """
        m = self._corpus(
            tmp_path, "# Section One\n\nSomething else entirely.\n",
            expect_text=["threshold is 42 units"],
        )
        out = benchmark.run_corpus(m)
        assert out["expected_text_recall"] == 0.0
        assert out["parsed"] == 0
        assert out["documents_detail"][0]["missed"] == ["threshold is 42 units"]

    def test_a_missing_file_is_a_failure_not_a_crash(self, tmp_path):
        m = tmp_path / "manifest.json"
        m.write_text(json.dumps({"documents": [{"path": "absent.pdf"}]}), encoding="utf-8")
        out = benchmark.run_corpus(m)
        assert out["failed"] == 1
        assert out["documents_detail"][0]["failure"] == "file not found"

    def test_conversion_is_deterministic(self, tmp_path):
        """Conversion sits upstream of every content hash in the system.

        Concept identity, module digests, the bundle digest and "did anything
        change?" all resolve to it. A converter returning two texts for one file
        makes all of them report a change that did not happen — and the rebuild
        it triggers is indistinguishable from a real one.
        """
        m = self._corpus(tmp_path, "# A\n\nStable content that must not drift.\n")
        out = benchmark.determinism(m)
        assert out["deterministic"], out["differing"]


class TestConverterHonesty:
    """Testable with or without the extra, and the more important guarantee.

    Standing rule 1: a missing extra yields an explicit disabled state, never a
    silent fallback. An unreadable document that reports zero passages and no
    error is indistinguishable from an empty one — and it lands as an empty
    draft concept that nobody is told about.
    """

    def test_an_absent_converter_is_reported_not_hidden(self, tmp_path):
        """A format that GENUINELY needs the converter must fail honestly.

        This used a `.md` file, which is no longer the right example: markdown
        carries no layout to recover and is now read with the standard library
        when the converter is absent — see the plain-text test below. A PDF is
        the real case, and the one this rule exists for: nothing but a layout
        model can read it, so an absent converter must say so rather than
        produce an empty document nobody is told about.
        """
        from app.connect import documents as conv

        doc = tmp_path / "sample.pdf"
        doc.write_bytes(b"%PDF-1.4\n% not a real pdf, and it does not need to be\n")
        out = conv.convert(doc)

        if conv.available():
            # A malformed PDF fails too, but it fails having been ATTEMPTED —
            # which is a different extraction mode from never having tried.
            assert out.extraction != "unavailable"
        else:
            assert not out.ok
            assert out.failure, "an unreadable document must say why"
            assert out.extraction == "unavailable", (
                "the extraction mode must distinguish 'not installed' from "
                "'read and found nothing'"
            )

    def test_plain_text_is_read_without_the_converter(self, tmp_path):
        """Text needs no layout model, and refusing it was a false negative.

        The rule this class protects is that an UNREADABLE document is reported
        rather than hidden. A `.txt` is not unreadable — its bytes are its text
        — so returning "the converter is not installed" for one reported a
        failure that had not happened, and every downstream step then correctly
        concluded there was no evidence to model.

        The honesty guarantee is kept where it belongs: `extraction` names the
        path that read it, so a reader can always tell plain-text reading from
        a real conversion, and neither from a refusal.
        """
        from app.connect import documents as conv

        doc = tmp_path / "notes.txt"
        doc.write_text("First paragraph.\n\nSecond paragraph.\n", encoding="utf-8")
        out = conv.convert(doc)

        assert out.ok and out.passages, "a text file must be read, converter or not"
        assert len(out.passages) >= 1
        if not conv.available():
            assert out.extraction.startswith("plain_text/"), (
                "the extraction mode must say which path read it"
            )

    def test_plain_text_survives_a_non_utf8_encoding(self, tmp_path):
        """A Windows-authored `.txt` is frequently cp1252.

        Decoding it as UTF-8 raises on the first smart quote, and a document
        lost to one typographic apostrophe is a document nobody can explain the
        absence of.
        """
        from app.connect import documents as conv

        doc = tmp_path / "windows.txt"
        doc.write_bytes("It's a café report.\n\nSecond line.\n".encode("cp1252"))
        out = conv.convert(doc)

        assert out.ok and out.passages
        assert "caf" in out.passages[0].text

    def test_an_unsupported_extension_says_so(self, tmp_path):
        from app.connect import documents as conv

        f = tmp_path / "thing.xyz"
        f.write_bytes(b"whatever")
        out = conv.convert(f)
        assert not out.ok
        assert out.extraction in {"unsupported", "unavailable"}


class TestEstateMode:
    """The mode that needs no corpus, and therefore the one most deployments
    will actually run."""

    def test_an_empty_estate_reports_nothing_measured(self, app_engine, org_a):
        from app.db.session import Principal, unit_of_work

        with unit_of_work(Principal(user_id=None, org_id=org_a)) as s:
            out = benchmark.measure_estate(s, lake_id=uuid.uuid4())
            assert out["passages"] == 0
            assert out["anchor_completeness"] is None, (
                "an estate with no passages has nothing to anchor; 0% would "
                "report a defect that does not exist"
            )
            s.session.rollback()

    def test_anchors_are_counted_from_real_rows(self, app_engine, org_a):
        """Against inserted rows rather than a mock, because the three things
        this can get wrong — the array predicate on `heading_path`, the overlay
        scope, and which formats are even anchorable — are all properties of the
        SQL, not of the Python.

        The fixture is `docling/pdf` deliberately: page anchors are what this
        asserts, and a format with no pages has none to assert about.
        """
        from sqlalchemy import text as sqltext

        from app.db.session import Principal, unit_of_work

        with unit_of_work(Principal(user_id=None, org_id=org_a)) as s:
            # A passage must hang off a document concept AND a real lake
            # (composite FKs on both). Any concept in this org satisfies it, and
            # taking the lake from that concept keeps the two consistent; the
            # point of the test is the anchor arithmetic, not the fixture.
            row = s.session.execute(
                sqltext(
                    "SELECT id, lake_id FROM helix_concepts"
                    " WHERE org_id = :o AND lake_id IS NOT NULL LIMIT 1"
                ),
                {"o": org_a},
            ).first()
            if row is None:
                pytest.skip("this org has no concepts to hang a passage from")
            doc_id, lake = row.id, row.lake_id

            for i, (page, heads) in enumerate(
                [(1, ["A", "B"]), (2, []), (None, ["C"])]
            ):
                s.session.execute(
                    sqltext(
                        "INSERT INTO helix_passages (org_id, lake_id, ordinal, text,"
                        " kind, page_from, heading_path, char_count, data_class,"
                        " document_concept_id, content_hash, extraction)"
                        " VALUES (:o,:l,:i,:t,'prose',:p,:h,10,"
                        "'operational_metadata',:d, md5(:t), 'docling/pdf')"
                    ),
                    {"o": org_a, "l": lake, "i": i, "t": f"body {i}",
                     "p": page, "h": heads, "d": doc_id},
                )
            out = benchmark.measure_estate(s, lake_id=lake)
            assert out["passages"] == 3
            assert out["anchor_completeness"] == round(2 / 3, 4)
            assert out["heading_retention"] == round(2 / 3, 4), (
                "an empty array is not a heading path"
            )
            s.session.rollback()


class TestAnchorMetricHonesty:
    """A format with no pages must not score as a citation failure.

    This was wrong when the benchmark first ran: a markdown corpus reported
    `anchor_completeness: 0.0`, which reads as "nothing is citable" when the
    truth is "there are no pages to cite". The same "none anchored vs none to
    anchor" distinction `_ratio` was written for, missed one level up.
    """

    def test_an_unpaginated_corpus_reports_nothing_measured(self, tmp_path):
        from app.connect import documents as conv

        if not conv.available():
            pytest.skip("the document converter extra is not installed")

        doc = tmp_path / "note.md"
        doc.write_text("# A\n\nSome prose that has no pages.\n", encoding="utf-8")
        m = tmp_path / "manifest.json"
        m.write_text(json.dumps({"documents": [{"path": "note.md"}]}), encoding="utf-8")

        out = benchmark.run_corpus(m)
        assert out["anchorable_passages"] == 0
        assert out["anchor_completeness"] is None, (
            "markdown has no pages; 0% would report a defect that does not exist"
        )

    def test_paginated_formats_are_named_rather_than_guessed(self):
        assert "pdf" in benchmark.PAGINATED_SUFFIXES
        assert "md" not in benchmark.PAGINATED_SUFFIXES
        assert "csv" not in benchmark.PAGINATED_SUFFIXES

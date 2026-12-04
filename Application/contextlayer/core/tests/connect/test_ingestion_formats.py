"""What the catalogue admits must equal what the converter can read.

Five defects, one shape: **ingestion made a promise in one module and kept it in
another.**

* the connector admitted 2 document formats while the converter implemented 14,
  so a PPTX was recorded `unsupported` without anything ever trying to read it;
* the converter had no size bound at all, so an oversized file reached the
  parser and failed as memory rather than as an outcome;
* the read path matched on basename, so two `policy.pdf` in different folders
  resolved to whichever the directory walk reached first;
* discovery stopped at 2,000 objects and said nothing;
* `.eml` — one of the most common unstructured enterprise sources — was refused
  outright, though the standard library reads it.
"""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    return tmp_path


class TestOneFormatListNotTwo:
    def test_the_connector_admits_everything_the_converter_can_read(self):
        """The defect exactly. A format the converter implements but the
        connector refuses is never attempted — the catalogue says
        `unsupported` about a file the build could have read."""
        from app.connect import documents, files

        assert not (documents.SUPPORTED - files.SUPPORTED), (
            "formats the converter reads but the connector refuses: "
            f"{sorted(documents.SUPPORTED - files.SUPPORTED)}"
        )

    def test_the_document_list_is_derived_rather_than_restated(self):
        """Two hand-maintained lists is how these drifted in the first place."""
        from app.connect import documents, files

        assert files.DOC_EXTS == documents.SUPPORTED - files.TEXT_EXTS - files.TABULAR_EXTS

    def test_the_formats_that_regressed_are_covered(self):
        """Named because each was a real corpus that could not be ingested."""
        from app.connect import files

        for ext in (".pptx", ".html", ".png", ".tiff"):
            assert ext in files.SUPPORTED

    def test_a_spreadsheet_keeps_its_tabular_classification(self):
        """`.xlsx` appears in both lists. It must stay `spreadsheet` — it is read
        for its COLUMNS, and reclassifying it as a document would send it
        through prose conversion and lose the profiling path."""
        from app.connect import files

        assert ".xlsx" in files.TABULAR_EXTS
        assert ".xlsx" not in files.DOC_EXTS


class TestOneSizeCapNotTwo:
    def test_the_catalogue_and_the_converter_agree(self):
        """Discovery advertising a readable size the converter then refuses is a
        promise broken between two modules."""
        from app.connect import documents, files

        assert files.MAX_BYTES == documents.MAX_BYTES

    def test_an_oversized_file_is_an_outcome_not_a_crash(self, root: Path):
        """REGRESSION: there was no bound here at all. The parser was handed
        whatever it was given, so the failure mode was the worker's memory —
        which takes down every other document in the same sweep, including the
        ones that would have succeeded."""
        from app.connect import documents

        big = root / "big.txt"
        big.write_bytes(b"x" * 64)

        original = documents.MAX_BYTES
        documents.MAX_BYTES = 8
        try:
            out = documents.convert(big)
        finally:
            documents.MAX_BYTES = original

        assert not out.ok
        assert out.extraction == "too_large"
        assert "cap" in (out.failure or "")

    def test_the_size_is_checked_before_a_parser_touches_the_file(self):
        from app.connect import documents

        import inspect

        src = inspect.getsource(documents.convert)
        assert src.index("too_large") < src.index("_get_converter()")


class TestABasenameIsNotAnIdentity:
    def _two_policies(self, root: Path) -> None:
        (root / "hr").mkdir()
        (root / "finance").mkdir()
        (root / "hr" / "policy.txt").write_text("HR: eighteen days of leave.")
        (root / "finance" / "policy.txt").write_text("FINANCE: settled in 45 days.")

    def test_discovery_records_the_folder(self, root: Path):
        from app.connect.files import FilesConnector

        self._two_policies(root)
        objs = FilesConnector().discover({"root_path": str(root)})
        assert {o.schema_name for o in objs} == {"hr", "finance"}

    def test_the_folder_selects_the_right_file(self, root: Path):
        """The whole point. Without it the wrong document was converted, its
        passages were written against the right concept, and every citation
        pointed at text from a file the reader never named."""
        from app.connect.files import FilesConnector

        self._two_policies(root)
        c = FilesConnector()
        cfg = {"root_path": str(root)}

        hr = next(iter(c.read(cfg, {"object_name": "policy.txt", "schema_name": "hr"})))
        fin = next(iter(c.read(cfg, {"object_name": "policy.txt", "schema_name": "finance"})))
        assert "HR" in hr["text"] and "FINANCE" not in hr["text"]
        assert "FINANCE" in fin["text"] and "HR" not in fin["text"]

    def test_an_ambiguous_read_refuses_instead_of_guessing(self, root: Path):
        """REGRESSION: it silently returned whichever file the walk reached
        first. A coin flip that reports success is worse than an error."""
        from app.connect.files import FilesConnector

        self._two_policies(root)
        row = next(iter(FilesConnector().read(
            {"root_path": str(root)}, {"object_name": "policy.txt"})))
        assert row["extraction"] == "ambiguous"
        assert row["error"] and "2 files" in row["error"]
        assert not row["text"], "an ambiguous read must not return one of them"

    def test_an_unambiguous_read_still_works_without_a_folder(self, root: Path):
        """The guard must not break the ordinary case."""
        from app.connect.files import FilesConnector

        (root / "only.txt").write_text("the sole document")
        row = next(iter(FilesConnector().read(
            {"root_path": str(root)}, {"object_name": "only.txt"})))
        assert "sole document" in row["text"]

    def test_the_build_passes_the_folder_it_already_has(self):
        """`obj.schema_name` was in scope at the call site and simply was not
        passed, which is what made the collision reachable."""
        import inspect

        from app.graph import compile_stages

        src = inspect.getsource(compile_stages)
        i = src.index("connector.read(")
        assert "schema_name" in src[i:i + 260]


class TestABoundedDiscoverySaysSo:
    def test_the_connector_declares_its_cap(self):
        from app.connect.files import FilesConnector, MAX_FILES

        assert FilesConnector.discovery_cap == MAX_FILES

    def test_the_base_contract_defaults_to_unbounded(self):
        """A connector that does not truncate must not claim it might."""
        from app.connect.spi import Connector

        assert Connector.discovery_cap is None

    def test_the_route_reports_truncation(self):
        """REGRESSION: file 2,001 onward was not missing-and-reported, it was
        absent from a catalogue that looked complete."""
        import inspect

        from app.api import build_routes

        src = inspect.getsource(build_routes.discover_connection)
        assert "discovery_cap" in src
        assert "warning" in src

    def test_the_cap_is_a_class_attribute_not_instance_state(self):
        """Connectors are shared singletons in `_REGISTRY`; a per-instance
        'was I truncated?' flag would race between two tenants discovering at
        the same moment."""
        from app.connect import get_connector
        from app.connect.files import FilesConnector

        assert get_connector("files") is get_connector("files")
        assert "discovery_cap" in vars(FilesConnector)


class TestEmailIsReadNatively:
    def _mail(self, root: Path, body: str, ctype: str = "text/plain") -> Path:
        p = root / "mail.eml"
        p.write_text(textwrap.dedent(f"""\
            From: ops@partner.example
            To: support@example.com
            Date: Tue, 12 Aug 2026 09:14:22 +0530
            Subject: Settlement discrepancy
            Content-Type: {ctype}; charset="utf-8"

            {body}
            """), encoding="utf-8")
        return p

    def test_a_plain_email_becomes_passages(self, root: Path):
        from app.connect import documents

        out = documents.convert(self._mail(root, "The variance is 4,812 against report."))
        assert out.ok
        assert out.extraction == "stdlib/eml"
        assert any("4,812" in p.text for p in out.passages)

    def test_the_headers_are_their_own_passage(self, root: Path):
        """Who said this, to whom, and when is usually the fact being asked
        about. Folded into the body it becomes prose a retriever ranks against
        the message text."""
        from app.connect import documents

        out = documents.convert(self._mail(root, "Body text here."))
        head = out.passages[0]
        assert head.kind == "metadata"
        assert "ops@partner.example" in head.text
        assert "Date:" in head.text

    def test_the_subject_becomes_the_citable_section(self, root: Path):
        from app.connect import documents

        out = documents.convert(self._mail(root, "Body text here."))
        assert out.title == "Settlement discrepancy"
        assert all(p.section == "Settlement discrepancy" for p in out.passages)

    def test_an_html_only_email_is_read_as_text(self, root: Path):
        """Some senders ship no plain-text alternative at all."""
        from app.connect import documents

        out = documents.convert(self._mail(
            root,
            "<html><body><style>.x{color:red}</style>"
            "<p>Commission moves to <b>21%</b>.</p></body></html>",
            ctype="text/html",
        ))
        assert out.ok
        text = " ".join(p.text for p in out.passages)
        assert "21%" in text
        assert "<p>" not in text and "color:red" not in text, "tags and CSS must go"

    def test_email_does_not_need_the_document_converter(self):
        """An `.eml` needs no layout model and no OCR. Gating it behind docling
        would refuse a file this module demonstrably handles."""
        import inspect

        from app.connect import documents

        src = inspect.getsource(documents.convert)
        assert src.index("_convert_email(path)") < src.index("if not available()")

    def test_attachments_are_named_and_not_read(self, root: Path):
        """Reading them here would attribute the attachment's text to the mail,
        so the attachment would be cited under the wrong document."""
        import inspect

        from app.connect import documents

        assert "iter_attachments" in inspect.getsource(documents._convert_email)

    def test_a_corrupt_email_is_an_outcome(self, root: Path):
        from app.connect import documents

        p = root / "bad.eml"
        p.write_bytes(b"\xff\xfe not an email at all \x00")
        out = documents.convert(p)
        assert out.ok or out.failure, "either it parses or it says why"

    def test_outlook_msg_uses_the_same_evidence_shape(
        self, root: Path, monkeypatch,
    ):
        """The proprietary container has its own parser, but no separate
        chunking, citation or attachment-attribution semantics."""
        import sys
        from types import SimpleNamespace

        from app.connect import documents

        path = root / "mail.msg"
        path.write_bytes(b"fake OLE container; parser is isolated in this test")

        class FakeMessage:
            subject = "Pricing approval"
            sender = "sales@example.com"
            to = "finance@example.com"
            cc = None
            date = "2026-08-17"
            body = "Approved margin is 18 percent."
            htmlBody = None
            attachments = [SimpleNamespace(
                longFilename="calculation.xlsx",
                shortFilename=None,
                displayName=None,
            )]

            def __init__(self, _path):
                self.closed = False

            def close(self):
                self.closed = True

        monkeypatch.setitem(
            sys.modules,
            "extract_msg",
            SimpleNamespace(Message=FakeMessage),
        )
        out = documents.convert(path)
        assert out.ok
        assert out.extraction == "extract-msg/msg"
        text = " ".join(p.text for p in out.passages)
        assert "18 percent" in text
        assert "calculation.xlsx" in text

    def test_outlook_msg_dependency_failure_is_explicit(self, root: Path, monkeypatch):
        import builtins

        from app.connect import documents

        path = root / "mail.msg"
        path.write_bytes(b"not opened because dependency is unavailable")
        original = builtins.__import__

        def without_extract_msg(name, *args, **kwargs):
            if name == "extract_msg":
                raise ImportError("not installed")
            return original(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", without_extract_msg)
        out = documents.convert(path)
        assert not out.ok
        assert "extract-msg" in (out.failure or "")

    def test_it_reuses_the_one_passage_builder(self):
        """Chunking and passage identity are one behaviour; a second copy would
        drift from the build's copy within a release."""
        import inspect

        from app.connect import documents

        assert "build_passages(" in inspect.getsource(documents._convert_email)

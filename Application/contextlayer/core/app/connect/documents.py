"""
Document conversion — the docling adapter.

Turns a file into :class:`~app.connect.passages.Segment` objects carrying the
author's own structure. Everything downstream of that (normalisation, furniture,
sizing) lives in ``passages.py`` and knows nothing about docling, so the
converter can be replaced without touching the chunking rules.

**Why docling rather than the pypdf path it replaces.** Three failure modes,
each of which was silent — the pipeline reported success and produced something
unusable, which is the only kind of parser defect that reaches a customer:

* **Scanned pages yielded zero characters.** No text layer, no OCR, no error:
  the document was ingested as an empty ``draft`` concept and nothing said so.
  An empty document and an unreadable one are indistinguishable downstream, and
  the unreadable one is the one somebody needs to know about.
* **Tables extracted column-major** — every header, then every value, as one
  token run — so no value could be attributed to the header it belonged to. The
  character count looks healthy, which is exactly why a character count is not a
  parser metric. Docling binds cells to their headers.
* **Headings were dropped entirely**, so a clause arrived without the section
  that qualifies it. A retrieved exclusion read as an inclusion. Docling attaches
  the heading path to the chunk, which is what stops the passage inverting.

**That comparison is now a harness, not a paragraph.** ``app/docs/benchmark.py``
measures all three against whatever corpus an operator points it at —
``parse_rate`` for the first, ``expected_text_recall`` for the second,
``heading_retention`` for the third — plus a determinism check, because
conversion sits upstream of every content hash in the system. No corpus ships
here: the only estate whose numbers matter is the customer's, and a corpus baked
into the product would quietly become the definition of "good". Run
``measure_estate`` for the same metrics against what actually landed.

**The torch setting at the top of this module is load-bearing, not tidiness.**
Docling's layout model calls ``torch.compile``. On Windows that invokes
TorchInductor, which shells out to the MSVC compiler ``cl.exe``; on a machine
without Visual Studio Build Tools the conversion fails outright with
``InvalidCxxCompiler``. Eager mode is slower per page and always available, which
is the correct trade for a converter that must not fail on a developer laptop.
It has to be set **before** torch is imported, so it cannot move into a function.
"""

from __future__ import annotations

import os

# Must precede any torch import. See the module docstring — without this,
# conversion raises InvalidCxxCompiler on any machine lacking MSVC.
os.environ.setdefault("TORCHDYNAMO_DISABLE", "1")
os.environ.setdefault("TORCH_COMPILE_DISABLE", "1")

import logging  # noqa: E402
import re  # noqa: E402
from dataclasses import dataclass, field  # noqa: E402
from pathlib import Path  # noqa: E402

from .passages import Passage, Segment, build_passages, detect_furniture  # noqa: E402

log = logging.getLogger(__name__)

#: Extensions docling handles. Compared with the pypdf-era set this adds
#: presentations and images, which is most of what a corporate file share
#: actually contains and none of what a PDF-only parser could read.
SUPPORTED = {
    ".pdf", ".docx", ".pptx", ".xlsx", ".xls",
    ".md", ".markdown", ".txt", ".rst", ".log", ".csv", ".tsv",
    ".png", ".jpg", ".jpeg", ".tiff", ".tif", ".bmp", ".webp",
    ".html", ".htm", ".adoc",
    # Read by the standard library, not by docling — see `_NATIVE`.
    ".eml", ".msg",
}

#: Formats where a missing text layer means OCR did the work.
_RASTER = {".pdf", ".png", ".jpg", ".jpeg", ".tiff", ".tif", ".bmp", ".webp"}

#: The largest file `convert` will attempt. Owned here, next to the code that
#: does the reading, and imported by the connector — the cap the catalogue
#: advertises and the cap the converter enforces have to be the same number, or
#: discovery promises a read that conversion refuses.
MAX_BYTES = 64 * 1024 * 1024

_converter = None


def _get_converter():
    """One converter, built lazily.

    Construction loads the layout model and the OCR engine — several seconds and
    several hundred megabytes of RAM. Building one per file would dominate the
    cost of a 20,000-document ingest.
    """
    global _converter
    if _converter is None:
        from docling.document_converter import DocumentConverter

        _converter = DocumentConverter()
    return _converter


def available() -> bool:
    """Whether docling can be used at all.

    A deployment that has not installed the converter should degrade to the
    legacy text path with that fact recorded on the concept, rather than fail
    the ingest — but it must never do so *silently*, which is why callers are
    expected to surface this.
    """
    try:
        import docling  # noqa: F401

        return True
    except ImportError:
        return False


@dataclass
class Conversion:
    """The outcome of converting one file."""

    passages: list[Passage] = field(default_factory=list)
    page_count: int = 0
    extraction: str = ""
    title: str | None = None
    #: Set when nothing could be extracted. The caller writes a `draft` concept
    #: carrying this text, so a reader is told why a document is empty rather
    #: than being handed silence.
    failure: str | None = None

    @property
    def ok(self) -> bool:
        return self.failure is None and bool(self.passages)

    @property
    def used_ocr(self) -> bool:
        return "ocr" in self.extraction


def _had_text_layer(path: Path) -> bool:
    """Did the PDF already carry extractable text?

    This is how ``extraction`` distinguishes ``docling/pdf`` from
    ``docling/pdf+ocr``, and the distinction is not cosmetic: an answer sourced
    from OCR carries transcription risk that an answer sourced from a text layer
    does not, and a reader is entitled to know which they are looking at.
    """
    if path.suffix.lower() != ".pdf":
        return True
    try:
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        # Only the first few pages: a document whose text layer starts on page 1
        # has one, and reading 400 pages to find out is waste.
        for page in reader.pages[:5]:
            if (page.extract_text() or "").strip():
                return True
        return False
    except Exception:  # noqa: BLE001
        # An unreadable header is not evidence either way; assume a text layer so
        # the extraction label does not over-claim that OCR ran.
        return True


def _page_span(chunk) -> tuple[int | None, int | None]:
    pages: set[int] = set()
    for item in (getattr(chunk.meta, "doc_items", None) or []):
        for prov in (getattr(item, "prov", None) or []):
            page_no = getattr(prov, "page_no", None)
            if page_no:
                pages.add(int(page_no))
    if not pages:
        return None, None
    return min(pages), max(pages)


#: One serialised table CELL, as docling's triplet serializer writes it:
#: ``<row label>, <column header> = <value>``. The column header arrives
#: bold-wrapped from some writers and bare from others, so the asterisks are
#: optional rather than two patterns.
_TABLE_TRIPLET = re.compile(r"^(?P<row>.+?),\s+\*{0,2}(?P<col>[^=*]+?)\*{0,2}\s*=\s*(?P<val>.+)$")


def _regroup_table_cells(text: str) -> str:
    """One sentence per table ROW, not per table CELL.

    Docling serialises a table one cell to a sentence::

        A1 to A2, Minimum uplift = 8% of fixed salary. A1 to A2, Effective
        date = 1 October. A1 to A2, Approval = Line of Service resourcing lead.

    Every downstream contract is sentence-shaped, so that granularity decided
    two things it had no business deciding, in opposite directions:

    * **Rules inflated.** The extractor is told to quote the exact sentence it
      read an obligation out of. A cell IS a sentence, so every cell became its
      own Business Rule -- one 1,170-character onboarding checklist produced 16
      of them, and a five-row bonus table produced five rules that differ only
      in a percentage.
    * **Entities were rejected.** Asked for the things a document recognises, a
      model naturally quotes across the row -- and that string does not exist in
      the flattened text, so the verbatim-quote gate refused it. Seven of ten
      proposed entities died that way on the reference product, and all seven
      were the career grades the whole model is meant to be built around.

    Regrouping by row fixes both at once: a row is one quotable sentence, so one
    row yields one rule carrying all of its attributes, and a row label appears
    inside a sentence that actually exists.

    **Conservative by construction.** A part that does not match the triplet
    shape is passed through untouched, and a chunk with fewer than two matching
    cells is returned exactly as it came -- prose that happens to contain one
    ``x = y`` is not a table and must not be rewritten.
    """
    parts = [s for s in re.split(r"(?<=\.)\s+", text.strip()) if s]
    grouped: list[tuple[str | None, list[str]]] = []
    matched = 0
    for part in parts:
        body = part.rstrip()
        body = body[:-1] if body.endswith(".") else body
        m = _TABLE_TRIPLET.match(body)
        if not m:
            grouped.append((None, [part]))
            continue
        matched += 1
        row = m.group("row").strip()
        pair = f"{m.group('col').strip()} = {m.group('val').strip()}"
        if grouped and grouped[-1][0] == row:
            grouped[-1][1].append(pair)
        else:
            grouped.append((row, [pair]))

    if matched < 2:
        return text

    out: list[str] = []
    for row, items in grouped:
        if row is None:
            out.append(items[0])
        else:
            out.append(f"{row}: " + "; ".join(items) + ".")
    return " ".join(out)


def _kind(chunk) -> str:
    """Map docling's item labels onto our passage kinds.

    ``table`` wins over everything else present in the same chunk: a chunk that
    contains a table plus its lead-in sentence is a table, and treating it as
    prose would let the sizing stage split it.
    """
    labels = {
        str(getattr(item, "label", "")).lower()
        for item in (getattr(chunk.meta, "doc_items", None) or [])
    }
    if any("table" in label for label in labels):
        return "table"
    if any("list" in label for label in labels):
        return "list"
    if any("caption" in label for label in labels):
        return "caption"
    if any("code" in label for label in labels):
        return "code"
    # Docling's layout model classifies running headers and footers on the
    # VISUAL page, and its chunker already drops them — measured on the
    # policy, zero chunks carry the footer. This branch exists for the case
    # where a labelled item reaches us anyway: mark it rather than let it embed
    # as prose, because a running footer such as "<Company> — Confidential — Page 2"
    # embedded once per page makes every passage slightly similar to every other.
    if labels and all("page_header" in l or "page_footer" in l for l in labels):
        return "furniture"
    if labels and all("title" in l or "heading" in l or "section_header" in l for l in labels):
        return "heading"
    return "prose"


#: Formats this module reads WITHOUT docling, using the standard library.
#: Kept separate from `SUPPORTED` handling below because these do not need the
#: layout model at all — an email is already structured text, and routing it
#: through an OCR pipeline would be slower and strictly worse.
_NATIVE = {".eml", ".msg"}

#: Formats whose bytes ARE their text, readable with no layout model.
#:
#: Used only as a fallback when docling is absent (see `convert`). A deployment
#: that has docling keeps docling's segmentation for these, because it also
#: recovers headings from Markdown and structure from HTML, and two different
#: chunkings of the same corpus would make citations disagree between machines.
#:
#: `.csv`/`.tsv` are deliberately NOT here: a table is rows, and flattening one
#: into prose paragraphs produces passages that read as nonsense and cite
#: nothing a person can check. Those stay with the spreadsheet path.
_PLAIN_TEXT = {".txt", ".md", ".markdown", ".rst", ".log"}

#: The header fields worth keeping as evidence. Deliberately a small, closed
#: set: an email carries dozens of routing headers that are noise to a reader
#: and would dominate the passage a citation points at.
_EMAIL_HEADERS = ("From", "To", "Cc", "Date", "Subject")


def _convert_plain_text(path: Path, *, document_title: str | None = None) -> Conversion:
    """Read a text file into passages, using only the standard library.

    Paragraph-segmented on blank lines, which is the structure a text file
    actually has. `build_passages` then does the merging and sizing every other
    converter's output goes through, so a plain-text passage is the same shape
    as one from a PDF — same normalisation, same hashing, same size rules.

    **Encoding is detected, not assumed.** These files come from customer
    machines: a Windows-authored `.txt` is frequently cp1252, and decoding it as
    UTF-8 raises on the first smart quote. Read as bytes and decoded with a
    fallback, so a file with one typographic apostrophe does not become an
    unread document.
    """
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return Conversion(
            failure=f"The file could not be read: {exc}", extraction="failed"
        )

    text = ""
    for encoding in ("utf-8", "utf-8-sig", "cp1252", "latin-1"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:  # pragma: no cover - latin-1 decodes any byte string
        text = raw.decode("utf-8", errors="replace")

    if not text.strip():
        return Conversion(
            failure="The file is empty, so there is nothing to read.",
            extraction="empty",
        )

    segments = [
        Segment(text=block.strip(), kind="prose")
        for block in re.split(r"\n\s*\n", text)
        if block.strip()
    ]
    if not segments:
        segments = [Segment(text=text.strip(), kind="prose")]

    extraction = f"plain_text/{path.suffix.lstrip('.') or 'txt'}"
    return Conversion(
        passages=build_passages(segments, extraction=extraction),
        page_count=0,
        extraction=extraction,
        title=document_title or path.stem,
    )


def _convert_email(path: Path) -> Conversion:
    """Read one `.eml` into passages, using only the standard library.

    **Why this is not left to the document converter.** Docling does not read
    email at all, so every `.eml` in a corpus was catalogued as unsupported and
    never read — and email is one of the most common unstructured sources an
    enterprise actually has.

    **Why headers become their own passage.** `From`, `Date` and `Subject` are
    what make a mail citable — "who said this, to whom, and when" is usually the
    fact somebody is asking about. Folded into the body they become prose a
    retriever ranks against the message text; kept as a leading segment they
    stay attributable.

    **Attachments are named, never read.** Reading them here would produce
    passages attributed to the mail rather than to the attachment, so the
    attachment's own text would be cited under the wrong document. They are
    listed so a steward knows what exists.
    """
    import email
    import email.policy

    try:
        with path.open("rb") as fh:
            msg = email.message_from_binary_file(fh, policy=email.policy.default)
    except Exception as exc:  # noqa: BLE001
        return Conversion(
            failure=f"The email could not be parsed: {str(exc)[:300]}",
            extraction="failed",
        )

    subject = str(msg.get("Subject") or "").strip()
    header_lines = [
        f"{h}: {str(msg.get(h)).strip()}"
        for h in _EMAIL_HEADERS
        if msg.get(h)
    ]

    body = ""
    try:
        part = msg.get_body(preferencelist=("plain", "html"))
        if part is not None:
            body = part.get_content()
            if part.get_content_type() == "text/html":
                body = _strip_html(body)
    except Exception as exc:  # noqa: BLE001
        log.warning("email body extraction failed for %s: %s", path.name, exc)

    attachments = [
        n for n in (
            p.get_filename() for p in msg.iter_attachments()
        ) if n
    ]

    heading = [subject] if subject else []
    segments: list[Segment] = []
    if header_lines:
        segments.append(Segment(
            text="\n".join(header_lines), kind="metadata", heading_path=heading,
        ))
    for block in (b.strip() for b in re.split(r"\n\s*\n", body or "")):
        if block:
            segments.append(Segment(text=block, kind="prose", heading_path=heading))
    if attachments:
        segments.append(Segment(
            text="Attachments: " + ", ".join(attachments),
            kind="metadata", heading_path=heading,
        ))

    if not segments:
        return Conversion(
            extraction="stdlib/eml",
            failure="The email was read successfully and carries no text body.",
        )

    # Same passage builder as every other format — chunking and passage
    # identity are one behaviour, and a second copy here would drift.
    #
    # No furniture detection: it finds lines REPEATED ACROSS PAGES, and an email
    # has no pages. Running it over the segments would compare a header block
    # against body paragraphs and could strip a line that appears twice in one
    # short message.
    passages = build_passages(segments, extraction="stdlib/eml", furniture=set())
    return Conversion(passages=passages, page_count=0, extraction="stdlib/eml",
                      title=subject or path.stem)


def _convert_outlook_message(path: Path) -> Conversion:
    """Read an Outlook ``.msg`` without passing it through a layout model.

    Both mail formats produce the same evidence shape: attributable headers,
    body paragraphs and attachment names.  Attachment contents are deliberately
    not flattened into the parent message; they must be discovered as their own
    source objects so their citations retain the right source identity.
    """
    try:
        import extract_msg
    except ImportError:
        return Conversion(
            failure=(
                "Outlook `.msg` extraction is enabled, but the `extract-msg` "
                "connector dependency is not installed on this deployment."
            ),
            extraction="unavailable/msg",
        )

    message = None
    try:
        message = extract_msg.Message(str(path))
        subject = str(getattr(message, "subject", "") or "").strip()
        fields = (
            ("From", getattr(message, "sender", None)),
            ("To", getattr(message, "to", None)),
            ("Cc", getattr(message, "cc", None)),
            ("Date", getattr(message, "date", None)),
            ("Subject", subject),
        )
        header_lines = [
            f"{name}: {str(value).strip()}"
            for name, value in fields
            if value
        ]

        body = str(getattr(message, "body", "") or "").strip()
        if not body:
            html_body = getattr(message, "htmlBody", None)
            if isinstance(html_body, bytes):
                html_body = html_body.decode("utf-8", errors="replace")
            if html_body:
                body = _strip_html(str(html_body))

        attachment_names: list[str] = []
        for attachment in (getattr(message, "attachments", None) or []):
            name = (
                getattr(attachment, "longFilename", None)
                or getattr(attachment, "shortFilename", None)
                or getattr(attachment, "displayName", None)
            )
            if name:
                attachment_names.append(str(name))

        heading = [subject] if subject else []
        segments: list[Segment] = []
        if header_lines:
            segments.append(Segment(
                text="\n".join(header_lines),
                kind="metadata",
                heading_path=heading,
            ))
        for block in (part.strip() for part in re.split(r"\n\s*\n", body)):
            if block:
                segments.append(Segment(
                    text=block,
                    kind="prose",
                    heading_path=heading,
                ))
        if attachment_names:
            segments.append(Segment(
                text="Attachments: " + ", ".join(attachment_names),
                kind="metadata",
                heading_path=heading,
            ))

        if not segments:
            return Conversion(
                extraction="extract-msg/msg",
                failure="The Outlook message was read successfully and carries no text body.",
            )
        passages = build_passages(
            segments,
            extraction="extract-msg/msg",
            furniture=set(),
        )
        return Conversion(
            passages=passages,
            page_count=0,
            extraction="extract-msg/msg",
            title=subject or path.stem,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("Outlook message extraction failed for %s: %s", path.name, exc)
        return Conversion(
            failure=f"The Outlook message could not be parsed: {str(exc)[:300]}",
            extraction="failed/msg",
        )
    finally:
        if message is not None:
            try:
                message.close()
            except Exception:  # noqa: BLE001
                pass


def _strip_html(html: str) -> str:
    """Tags out, text kept, block boundaries preserved as blank lines.

    Deliberately small rather than a parser dependency: this runs only on the
    HTML alternative of a mail whose plain-text part was absent.
    """
    import html as _html

    text = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
    text = re.sub(r"(?i)<(br|/p|/div|/tr|/li|/h[1-6])\s*/?>", "\n\n", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = _html.unescape(text)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


#: Sheets read as prose from one workbook. The same bound `tabular` uses, so a
#: workbook does not produce a table for a sheet the document reading skipped.
_SPREADSHEET = frozenset({".xlsx", ".xls"})

MAX_PROSE_SHEETS = 12

#: Rows rendered per sheet. A 50,000-row export is a table, not a document; past
#: this the prose reading is noise and the table reading is the right one.
MAX_PROSE_ROWS = 400


def _convert_workbook(path: Path) -> "Conversion":
    """A spreadsheet, read as a document — sheet by sheet, region by region.

    **Why not docling here.** It flattens a workbook into `TableItem`s with no
    sheet names at all (`chunk.meta.headings` is None for every chunk), so a
    six-row sheet came back as two passages with an empty `heading_path`. Two
    consequences, both silent:

    * no headings means `summarize.outline_of` finds no sections, so section
      summaries never run and the PageIndex router falls back to ranking the
      whole document. For a multi-sheet workbook every sheet lands in one
      undifferentiated blob.
    * every row is rendered as `column = value` pairs, INCLUDING the note rows
      below a table, which are prose in one column. A policy sentence came back
      as `... = Sick leave beyond 20 working days ...` — an `=` that is not in
      the file, inside text this product promises to quote verbatim.

    We already know where each region is, because `tabular._body_rows` decides
    where the grid ends. So:

    * the SHEET NAME becomes the heading, giving the outline one section per
      sheet;
    * GRID rows are rendered header-bound — `annual_leave · Paid: Yes ·
      Entitlement: 25 days per leave year` — which keeps each value attached to
      the column that gives it meaning, so a rule miner reading the passage can
      tell an entitlement from an approver;
    * everything BELOW the grid is emitted verbatim, one line per row, because
      it is prose and was written as prose.
    """
    from . import tabular  # noqa: PLC0415

    try:
        import openpyxl  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        return Conversion(
            failure=f"This deployment cannot read spreadsheets: {exc}",
            extraction="unavailable",
        )

    try:
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    except Exception as exc:  # noqa: BLE001
        return Conversion(
            failure=f"The workbook could not be opened: {exc}",
            extraction="spreadsheet",
        )

    segments: list[Segment] = []
    try:
        for ws in wb.worksheets[:MAX_PROSE_SHEETS]:
            grid = [
                ["" if c is None else c for c in row]
                for row in ws.iter_rows(max_row=MAX_PROSE_ROWS, values_only=True)
            ]
            if not any(any(str(c).strip() for c in r) for r in grid):
                continue

            heading = [str(ws.title)]
            found = tabular._find_header(grid)

            if found is None:
                # No grid at all: the whole sheet is prose. Emit it as written.
                for row in grid:
                    line = " ".join(str(c).strip() for c in row if str(c).strip())
                    if line:
                        segments.append(Segment(text=line, kind="prose", heading_path=heading))
                continue

            start, _header, names = found
            body = tabular._body_rows(grid, start)

            # THE GRID, one sentence per row, every value bound to its column.
            for row in body:
                pairs = [
                    f"{name}: {str(row[i]).strip()}"
                    for i, name in enumerate(names)
                    if i < len(row) and str(row[i]).strip()
                ]
                if pairs:
                    segments.append(
                        Segment(text=" · ".join(pairs), kind="prose", heading_path=heading)
                    )

            # EVERYTHING BELOW THE GRID, verbatim. `_body_rows` stopped at the
            # blank row, so this is exactly the region the table does not claim.
            tail = grid[start + 1 + len(body):]
            for row in tail:
                line = " ".join(str(c).strip() for c in row if str(c).strip())
                if line:
                    segments.append(Segment(text=line, kind="prose", heading_path=heading))
    finally:
        try:
            wb.close()
        except Exception:  # noqa: BLE001, S110
            pass

    if not segments:
        return Conversion(
            extraction="spreadsheet",
            failure="The workbook was read and every sheet is empty.",
        )

    return Conversion(
        passages=build_passages(segments, extraction="spreadsheet", furniture=set()),
        page_count=0,
        extraction="spreadsheet",
        title=path.stem,
    )


def convert(path: str | Path, *, document_title: str | None = None) -> Conversion:
    """Convert one file into passages.

    Never raises for a bad document. A corrupt file, an unsupported format and a
    scan with nothing legible on it are all *outcomes*, and each returns a
    ``Conversion`` carrying the reason — because a batch of twenty thousand
    documents in which one bad file aborts the run is not an ingest pipeline.
    """
    path = Path(path)
    suffix = path.suffix.lower()

    if suffix not in SUPPORTED:
        return Conversion(
            failure=(f"{suffix or 'A file with no extension'} is not a format "
                     "this connector can extract."),
            extraction="unsupported",
        )

    # NATIVE FORMATS FIRST — before the docling availability gate.
    #
    # An `.eml` needs no layout model and no OCR, so a deployment without the
    # converter installed still reads its email. Putting this after the gate
    # would refuse a file this module can demonstrably handle.
    if suffix in _NATIVE:
        if not path.exists():
            return Conversion(
                failure="The file was listed by discovery and is now gone.",
                extraction="missing")
        if suffix == ".eml":
            return _convert_email(path)
        return _convert_outlook_message(path)

    if not path.exists():
        return Conversion(failure="The file was listed by discovery and is now gone.",
                          extraction="missing")

    # SPREADSHEETS ARE READ HERE, not by docling — see `_convert_workbook` for
    # what docling loses on a workbook (every sheet name, and the difference
    # between a table row and a note written underneath it).
    if suffix in _SPREADSHEET:
        return _convert_workbook(path)

    # SIZE, checked before a parser is handed the path.
    #
    # There was no bound here at all. Discovery flagged an oversized file in the
    # catalogue and then `convert` read whatever it was given, so a 3 GB PDF
    # reached Docling and the failure mode was the worker's memory rather than a
    # stated outcome — which takes down every other document in the same sweep,
    # including the ones that would have succeeded.
    #
    # Stated as an outcome, like every other refusal in this function: the
    # document is catalogued, unread, and says why.
    try:
        size = path.stat().st_size
    except OSError:
        size = 0
    if size > MAX_BYTES:
        return Conversion(
            failure=(
                f"{size // 1024 // 1024} MB exceeds the "
                f"{MAX_BYTES // 1024 // 1024} MB conversion cap, so this file "
                f"was catalogued but not read."
            ),
            extraction="too_large",
        )

    if not available():
        # PLAIN TEXT DOES NOT NEED A LAYOUT MODEL.
        #
        # `.txt`, `.md` and friends carry no layout to recover, no pages to
        # segment and nothing to OCR — the bytes are the text. Routing them
        # through docling meant a deployment without it catalogued a 3 KB text
        # file and read none of it, and every downstream step then reported the
        # truth: no passages, so nothing to model. The visible symptom was an
        # ontology that refused to propose over a source the same screen showed
        # as "1 of 1 readable".
        #
        # **Only reached when docling is absent**, so a deployment that has it
        # keeps docling's segmentation exactly as before. This turns a refusal
        # into a read; it changes nothing that already worked.
        if suffix in _PLAIN_TEXT:
            return _convert_plain_text(path, document_title=document_title)

        return Conversion(
            failure="The document converter is not installed on this deployment, "
                    "so this file was catalogued but not read.",
            extraction="unavailable",
        )

    had_text = _had_text_layer(path)

    try:
        result = _get_converter().convert(str(path))
    except Exception as exc:  # noqa: BLE001
        # Docling raises a single ConversionError carrying the underlying causes.
        # The message is kept because it names the real problem — a missing
        # compiler, a password-protected PDF — and a generic string would not.
        log.warning("conversion failed for %s: %s", path.name, exc)
        return Conversion(
            failure=f"The converter could not read this file: {str(exc)[:300]}",
            extraction="failed",
        )

    doc = result.document
    page_count = len(getattr(doc, "pages", {}) or {})

    if suffix in _RASTER:
        extraction = "docling/pdf+ocr" if not had_text else "docling/pdf"
    else:
        extraction = f"docling/{suffix.lstrip('.')}"

    try:
        from docling_core.transforms.chunker.hybrid_chunker import HybridChunker

        chunks = list(HybridChunker().chunk(doc))
    except Exception as exc:  # noqa: BLE001
        log.warning("chunking failed for %s: %s", path.name, exc)
        return Conversion(page_count=page_count, extraction=extraction,
                          failure=f"The document was read but could not be segmented: {exc}")

    segments: list[Segment] = []
    # THE LAST HEADING SEEN, carried forward -- a narrow safety net, and
    # measured as such. Docling's HybridChunker was checked directly: it DOES
    # propagate `meta.headings` to continuation chunks and to tables, so on a
    # .docx this branch almost never fires. It is kept for the formats where
    # that is not guaranteed, and because a passage silently losing its section
    # is not a failure worth trusting a third-party chunker to never have.
    #
    # It is NOT what fixes the uncitable passages in this database -- the lead
    # locator below is. Saying so here rather than claiming the credit, because
    # a comment that overstates what a branch does is how the next person
    # concludes the problem is handled when it is not.
    #
    # Only ever a FALLBACK: a chunk that carries its own headings keeps them.
    # The carried value is never invented, only repeated from the heading the
    # document itself last stated.
    carried: list[str] = []
    for chunk in chunks:
        text = (chunk.text or "").strip()
        if not text:
            continue
        page_from, page_to = _page_span(chunk)
        kind = _kind(chunk)
        if kind == "table":
            text = _regroup_table_cells(text)
        headings = list(getattr(chunk.meta, "headings", None) or [])
        if headings:
            carried = headings
        segments.append(Segment(
            text=text,
            kind=kind,
            page_from=page_from,
            page_to=page_to,
            # A page number is already a locator, so a paged format does not
            # need this and does not get it -- repeating a heading onto a PDF
            # chunk would assert a section boundary docling did not report.
            heading_path=headings or ([] if page_from else list(carried)),
        ))

    if not segments:
        return Conversion(
            page_count=page_count,
            extraction=extraction,
            failure=("No text could be extracted. For a scanned document this usually "
                     "means the page images are too degraded to read."
                     if not had_text else
                     "The file was read successfully and contains no text."),
        )

    # WHAT COMES BEFORE THE FIRST HEADING still has to be citable, and THIS is
    # the branch that was actually failing. Docling recognises Word heading
    # STYLES; it does not recognise a bold paragraph used as a heading. A
    # policy written that way has no recognised heading until late in the file
    # or at all, so most of it -- or all of it -- counts as preamble, and every
    # passage of it had no page (a .docx has none), no section and no heading
    # path. 88 of 240 .docx passages in this database were in that state, all
    # from documents ingested through Azure Blob, and the same is true of every
    # .txt passage, which can never carry a heading at all.
    #
    # The document's own name is the honest answer. It is not a section and
    # does not claim to be one, but it is something a reader can follow back.
    lead_locator = document_title or path.stem
    for seg in segments:
        if seg.heading_path or seg.page_from:
            break
        seg.heading_path = [lead_locator]

    # Furniture is detected across PAGES, not chunks — a running header repeats
    # per page, and chunk boundaries do not align with page boundaries.
    page_texts: dict[int, list[str]] = {}
    for seg in segments:
        if seg.page_from:
            page_texts.setdefault(seg.page_from, []).append(seg.text)
    furniture = detect_furniture(["\n".join(v) for v in page_texts.values()])

    passages = build_passages(segments, extraction=extraction, furniture=furniture)

    title = document_title
    if title is None:
        first = next((s for s in segments if s.heading_path), None)
        title = first.heading_path[0] if first else path.stem

    return Conversion(passages=passages, page_count=page_count,
                      extraction=extraction, title=title)

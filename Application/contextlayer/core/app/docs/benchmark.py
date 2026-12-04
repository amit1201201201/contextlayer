"""Parser and chunker choice, measured rather than asserted.

The converter in use was adopted on the strength of a comparison against one
customer's files, written up in a docstring. The comparison was real and the
decision was right, but a paragraph is not a benchmark: it cannot be re-run, it
cannot be re-run against a *different* estate, and it silently stops being true
the day a dependency is upgraded. P7's whole claim is that parser, chunker and
extractor choice is backed by numbers somebody can reproduce.

**Two modes, because two different questions are being asked.**

`run_corpus` answers *"is this converter good enough for documents like these?"*
— a pre-adoption question, answered against files with declared expectations. It
is how a second converter would be evaluated against the incumbent.

`measure_estate` answers *"is it working on what we actually have?"* — an
operational question, answered against the passages already in the database. It
needs no corpus at all, which matters because most deployments will never
assemble one, and it is the mode that catches a regression after an upgrade.

**No corpus ships with this repository.** The manifest is supplied by whoever
runs the benchmark and points at their own files. That is not only the
no-shipped-use-case rule: a benchmark corpus baked into the product would be
measured against forever and would quietly become the definition of "good", when
the only estate that matters is the customer's.

**Every metric is a ratio with its denominator stated.** "94% anchored" over four
passages is not a result, and a benchmark that hides its N is how a number
outlives the evidence for it.
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: Bumped when a metric's definition changes. A trend line that silently changes
#: what it measures is worse than no trend line, because it looks continuous.
BENCHMARK_VERSION = 1

#: Extraction modes whose source format HAS pages. Anchor completeness is scored
#: only over these: a markdown or CSV passage with no `page_from` is correct, and
#: counting it as a miss reports a citation defect that does not exist. The
#: converter writes `docling/<suffix>`, so the suffix is the format.
PAGINATED_SUFFIXES = ("pdf", "png", "jpg", "jpeg", "tif", "tiff", "bmp", "webp")


@dataclass
class DocResult:
    """One document's outcome. Every field is an observation, not a judgement."""

    name: str
    ok: bool = False
    extraction: str = ""
    page_count: int = 0
    passages: int = 0
    chars: int = 0
    #: Passages carrying a page span — the anchor a citation needs.
    anchored: int = 0
    #: Passages that COULD carry one. A markdown or CSV source has no pages, so
    #: scoring it 0% anchored reports a defect that does not exist — the same
    #: "none anchored vs none to anchor" distinction `_ratio` exists for, which
    #: this metric was getting wrong one level up.
    anchorable: int = 0
    #: Passages carrying a heading path — what stops a retrieved clause from
    #: being read without the section that qualifies it.
    with_heading: int = 0
    #: Expected strings from the manifest that were found verbatim, and missed.
    found: list[str] = field(default_factory=list)
    missed: list[str] = field(default_factory=list)
    #: sha256 over the passage texts, for the determinism check.
    digest: str = ""
    failure: str | None = None
    #: Wall-clock for THIS document's conversion. The review's finding was that
    #: this suite measured quality and never throughput — "no benchmark reports
    #: pages/minute, OCR pages/minute, cost/document or failure rate" — so a
    #: corpus could be proven correct and still be unshippable at size, with
    #: nothing to say so.
    elapsed_ms: int = 0
    #: Whether OCR ran. Kept per document because OCR is roughly an order of
    #: magnitude slower than a text layer, and a single blended pages/minute
    #: figure hides which corpus a deployment can actually handle.
    used_ocr: bool = False


def _ratio(n: int, d: int) -> float | None:
    """None, not zero, when there is nothing to divide by.

    Zero would read as a failing score for a corpus that simply had no instances
    of the thing — the difference between "none anchored" and "none to anchor".
    """
    return round(n / d, 4) if d else None


def run_corpus(manifest_path: str | Path) -> dict[str, Any]:
    """Convert every document in a manifest and score the result.

    The manifest is JSON::

        {
          "name": "whatever this corpus is",
          "documents": [
            {"path": "relative/or/absolute.pdf",
             "min_chars": 500,            # optional: a floor, not a target
             "expect_ocr": true,          # optional: was this a scan?
             "expect_text": ["…", "…"]}   # optional: strings that must survive
          ]
        }

    `expect_text` is the strongest signal available and the one that caught the
    original failure: a table extracted column-major still yields plenty of
    characters, so a character count alone reports success. Requiring a bound
    cell verbatim does not.

    Paths are resolved relative to the manifest, so a corpus directory is
    portable.
    """
    manifest_path = Path(manifest_path)
    spec = json.loads(manifest_path.read_text(encoding="utf-8"))
    root = manifest_path.parent

    results = [_one(root / d["path"], d) for d in spec.get("documents") or []]

    parsed = [r for r in results if r.ok]
    total = len(results)
    tot_pass = sum(r.passages for r in parsed)
    expected = sum(len(r.found) + len(r.missed) for r in results)

    return {
        "benchmark_version": BENCHMARK_VERSION,
        "corpus": spec.get("name") or manifest_path.stem,
        "documents": total,
        "parsed": len(parsed),
        "failed": total - len(parsed),
        # The metric the converter was originally adopted for. A document that
        # yields nothing is not a low score, it is an invisible document — it
        # lands as an empty draft concept and nobody is told.
        "parse_rate": _ratio(len(parsed), total),
        "passages": tot_pass,
        # Over PAGINATED passages only. None when the corpus has none, which is
        # "no pages to anchor to", not "nothing was anchored".
        "anchor_completeness": _ratio(
            sum(r.anchored for r in parsed), sum(r.anchorable for r in parsed)
        ),
        "anchorable_passages": sum(r.anchorable for r in parsed),
        "heading_retention": _ratio(sum(r.with_heading for r in parsed), tot_pass),
        "expected_text_recall": _ratio(sum(len(r.found) for r in results), expected),
        "extraction_modes": _histogram(r.extraction for r in results),
        # THROUGHPUT, which this suite did not measure at all.
        "throughput": _throughput(results),
        "documents_detail": [asdict(r) for r in results],
        "note": (
            "expected_text_recall is the load-bearing number. A character count "
            "reports success for a table extracted column-major, in which no "
            "value can be attributed to its header; requiring the bound cell "
            "verbatim does not."
        ),
    }


def _one(path: Path, spec: dict[str, Any]) -> DocResult:
    from ..connect import documents as conv  # noqa: PLC0415

    r = DocResult(name=path.name)
    if not path.exists():
        r.failure = "file not found"
        return r

    # Measured around the CONVERSION only, not around the assertions below.
    # Timing the scoring too would report a throughput this pipeline never has
    # in production, where nothing checks expected strings.
    started = time.perf_counter()
    try:
        out = conv.convert(path)
    except Exception as exc:  # noqa: BLE001
        r.elapsed_ms = int((time.perf_counter() - started) * 1000)
        r.failure = f"{type(exc).__name__}: {exc}"[:200]
        return r
    r.elapsed_ms = int((time.perf_counter() - started) * 1000)
    r.used_ocr = bool(getattr(out, "used_ocr", False))

    r.extraction = out.extraction
    r.page_count = out.page_count
    r.passages = len(out.passages)
    r.ok = out.ok
    if out.failure:
        r.failure = out.failure

    text = "\n".join(p.text or "" for p in out.passages)
    r.chars = len(text)
    r.anchored = sum(1 for p in out.passages if getattr(p, "page_from", None) is not None)
    # Pagination is a property of the FORMAT. A converter that returns no page
    # for a markdown file is correct; one that returns no page for a PDF is the
    # citation defect this metric is for.
    r.anchorable = len(out.passages) if out.page_count else 0
    r.with_heading = sum(1 for p in out.passages if getattr(p, "heading_path", None))
    r.digest = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()

    if (floor := spec.get("min_chars")) and r.chars < int(floor):
        r.failure = f"extracted {r.chars} chars, expected at least {floor}"
        r.ok = False

    if (want_ocr := spec.get("expect_ocr")) is not None:
        # Reported as a failure because getting this wrong is not cosmetic: a
        # scan silently read as a text layer means a document nobody knows was
        # OCR'd, and OCR confidence is part of how far a citation can be trusted.
        if bool(out.used_ocr) is not bool(want_ocr):
            r.failure = (
                f"expected {'OCR' if want_ocr else 'a text layer'}, "
                f"got {out.extraction!r}"
            )
            r.ok = False

    haystack = _squash(text)
    for want in spec.get("expect_text") or []:
        (r.found if _squash(want) in haystack else r.missed).append(want)
    if r.missed:
        r.ok = False

    return r


def determinism(manifest_path: str | Path) -> dict[str, Any]:
    """Convert twice; the passage text must be byte-identical.

    Conversion sits upstream of every content hash in the system: concept
    identity, module digests, the bundle digest and the "did anything change?"
    question all resolve to it. A converter that returns two different texts for
    one unchanged file makes every one of those report a change that did not
    happen — and the rebuild it triggers looks exactly like a real one.
    """
    a, b = run_corpus(manifest_path), run_corpus(manifest_path)
    pairs = list(zip(a["documents_detail"], b["documents_detail"]))
    differing = [x["name"] for x, y in pairs if x["digest"] != y["digest"]]
    return {
        "documents": len(pairs),
        "identical": len(pairs) - len(differing),
        "differing": differing,
        "deterministic": not differing,
    }


def measure_estate(
    scoped: "TenantSession", *, lake_id: uuid.UUID, product_id: uuid.UUID | None = None
) -> dict[str, Any]:
    """The same metrics, against what actually landed in this deployment.

    This is the mode that needs no corpus, and therefore the one most deployments
    will ever run. It answers whether citation anchors are actually present on
    the passages a reader will be shown — which is P7's exit criterion, and which
    no amount of pre-adoption benchmarking establishes.

    Overlay scope: a product sees its own passages plus the lake's shared ones,
    the same predicate every other artefact read uses.
    """
    row = scoped.session.execute(
        sqltext(
            """
            SELECT count(*)                                          AS passages,
                   count(*) FILTER (WHERE page_from IS NOT NULL)     AS anchored,
                   -- Only paginated formats can carry a page anchor; see
                   -- PAGINATED_SUFFIXES. Scoring a markdown corpus 0% anchored
                   -- reports a defect that does not exist.
                   count(*) FILTER (
                       WHERE split_part(COALESCE(extraction,''), '/', 2)
                             ILIKE ANY(:paginated)
                   )                                                 AS anchorable,
                   -- heading_path is an ARRAY: `COALESCE(x,'')` on it is a
                   -- malformed-array-literal error, not an empty check.
                   count(*) FILTER (WHERE COALESCE(cardinality(heading_path), 0) > 0)
                                                                     AS with_heading,
                   count(*) FILTER (WHERE COALESCE(section,'') <> '') AS with_section,
                   count(DISTINCT document_concept_id)               AS documents,
                   COALESCE(sum(char_count), 0)                      AS chars
              FROM helix_passages
             WHERE org_id = :org AND lake_id = :lake
               AND (product_id IS NULL OR product_id = :pid)
            """
        ),
        {"org": scoped.org_id, "lake": lake_id, "pid": product_id,
         "paginated": [f"{sfx}%" for sfx in PAGINATED_SUFFIXES]},
    ).one()

    modes = {
        r.extraction or "(unset)": r.n
        for r in scoped.session.execute(
            sqltext(
                """
                SELECT extraction, count(*) AS n
                  FROM helix_passages
                 WHERE org_id = :org AND lake_id = :lake
                   AND (product_id IS NULL OR product_id = :pid)
                 GROUP BY 1 ORDER BY 2 DESC
                """
            ),
            {"org": scoped.org_id, "lake": lake_id, "pid": product_id},
        ).all()
    }

    # The silent failure the converter was changed to fix, asked of live rows:
    # a document concept with no passages at all. It renders as an empty draft
    # and nothing announces it.
    silent = scoped.session.execute(
        sqltext(
            """
            SELECT count(*) FROM helix_concepts c
              -- Node type lives in the registry, not on the concept. 'Document'
              -- is an OKF platform type like Metric or Business Rule, not a
              -- domain term.
              JOIN helix_node_type_registry nt
                ON nt.id = c.node_type_id AND nt.org_id = c.org_id
             WHERE c.org_id = :org AND c.lake_id = :lake
               AND c.recorded_to IS NULL AND nt.key = 'Document'
               AND (c.product_id IS NULL OR c.product_id = :pid)
               AND NOT EXISTS (
                     SELECT 1 FROM helix_passages p
                      WHERE p.org_id = c.org_id AND p.document_concept_id = c.id)
            """
        ),
        {"org": scoped.org_id, "lake": lake_id, "pid": product_id},
    ).scalar_one()

    n = int(row.passages)
    return {
        "benchmark_version": BENCHMARK_VERSION,
        "documents": int(row.documents),
        "passages": n,
        "chars": int(row.chars),
        "anchor_completeness": _ratio(int(row.anchored), int(row.anchorable)),
        "anchorable_passages": int(row.anchorable),
        "heading_retention": _ratio(int(row.with_heading), n),
        "section_coverage": _ratio(int(row.with_section), n),
        "extraction_modes": modes,
        "documents_with_no_passages": int(silent),
        "why_that_matters": (
            "A document that produced no passages is not a low score, it is an "
            "invisible document: it lands as an empty concept, it can never be "
            "cited, and nothing announces it. Any value above zero is a list of "
            "files somebody should look at."
        ),
        # Said explicitly, because a ratio over a handful of passages is not a
        # measurement and a benchmark that hides its N is how a number outlives
        # the evidence for it.
        "denominator_note": f"ratios are over {n} passage(s)",
    }


def _throughput(results: list[DocResult]) -> dict[str, Any]:
    """Pages/minute, OCR pages/minute, and the failure rate.

    **Why OCR is separated.** OCR is roughly an order of magnitude slower than
    reading a text layer, so one blended figure describes a corpus nobody has:
    a deployment sizing itself from "180 pages/minute" measured on digital PDFs
    will be wrong by that order the first time somebody uploads scans. The two
    numbers answer different planning questions and are reported apart.

    **Why p95 and not just the mean.** A batch's wall-clock is set by its worst
    documents, not its average one. A mean of 400 ms hiding a 40-second outlier
    is exactly the shape that turns a 1,000-document build into an overnight job
    nobody predicted.

    Cost per document is deliberately NOT here. Conversion is deterministic and
    makes no model call, so its cost is compute time — which this measures. The
    token cost of a build lands in synthesis and is answered by
    `GET /products/{id}/cost`, keyed to the product rather than to a corpus
    fixture.
    """
    if not results:
        return {"documents": 0, "note": "empty corpus"}

    def _rate(pages: int, ms: int) -> float | None:
        # None, not 0.0: "no pages of this kind were measured" and "this
        # pipeline manages zero pages a minute" are opposite findings.
        return round(pages / (ms / 60_000), 1) if ms > 0 and pages else None

    ocr = [r for r in results if r.used_ocr]
    txt = [r for r in results if not r.used_ocr]
    ms = sorted(r.elapsed_ms for r in results)
    total_ms = sum(ms)
    failed = [r for r in results if not r.ok]

    return {
        "documents": len(results),
        "wall_clock_ms": total_ms,
        "docs_per_minute": _rate(len(results), total_ms),
        "pages_per_minute": _rate(sum(r.page_count for r in txt),
                                  sum(r.elapsed_ms for r in txt)),
        "ocr_pages_per_minute": _rate(sum(r.page_count for r in ocr),
                                      sum(r.elapsed_ms for r in ocr)),
        "ocr_documents": len(ocr),
        "ms_p50": ms[len(ms) // 2],
        "ms_p95": ms[min(len(ms) - 1, int(len(ms) * 0.95))],
        "ms_max": ms[-1],
        "slowest": max(results, key=lambda r: r.elapsed_ms).name,
        # The rate, AND what failed. A percentage with no names is a number
        # nobody can act on.
        "failure_rate": _ratio(len(failed), len(results)),
        "failures": [{"document": r.name, "why": r.failure} for r in failed][:20],
    }


def _histogram(values) -> dict[str, int]:
    out: dict[str, int] = {}
    for v in values:
        out[v or "(none)"] = out.get(v or "(none)", 0) + 1
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


def _squash(s: str) -> str:
    """Whitespace-insensitive comparison.

    A converter that binds a table cell correctly may still wrap it differently
    from the manifest author's copy-paste, and failing a benchmark on a line
    break would make the benchmark measure formatting.
    """
    return " ".join((s or "").split()).casefold()

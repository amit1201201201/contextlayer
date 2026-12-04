"""The benchmark measured quality and never speed.

`run_corpus` scored parse rate, anchor completeness, heading retention and
expected-text recall — everything about whether a document was read CORRECTLY,
and nothing about whether it was read in time. The review's finding: *"no
throughput benchmark reports pages/minute, OCR pages/minute, cost/document or
failure rate."* So a corpus could be proven correct and still be unshippable at
size, with nothing in the suite to say so.

Measured on the reference corpus the first time this ran: p50 1,554 ms, p95
187,917 ms. One 50-page PDF was 87% of the whole corpus's wall-clock. That is the
number the review was asking for, and no mean would have shown it.
"""

from __future__ import annotations

import ast
import inspect
import textwrap


def _body(fn) -> str:
    src = textwrap.dedent(inspect.getsource(fn))
    tree = ast.parse(src)
    node = tree.body[0]
    if (node.body and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)):
        node.body = node.body[1:]
    return ast.unparse(tree)


def _r(**kw):
    from app.docs.benchmark import DocResult

    d = DocResult(name=kw.pop("name", "d.pdf"))
    for k, v in kw.items():
        setattr(d, k, v)
    return d


class TestEachConversionIsTimed:
    def test_the_result_carries_its_own_elapsed_time(self):
        from app.docs.benchmark import DocResult

        assert hasattr(DocResult(name="x"), "elapsed_ms")

    def test_only_the_conversion_is_timed(self):
        """Timing the scoring too would report a throughput this pipeline never
        has in production, where nothing checks expected strings."""
        from app.docs import benchmark

        body = _body(benchmark._one)
        i = body.index("started = time.perf_counter()")
        j = body.index("conv.convert(path)")
        k = body.index("_squash(text)")
        assert i < j < k
        # The clock stops before the assertions begin.
        assert body.index("r.elapsed_ms = int(", j) < k

    def test_a_failed_conversion_still_reports_its_time(self):
        """A document that took forty seconds and then failed is the most
        expensive kind, and excluding it would flatter the figure."""
        from app.docs import benchmark

        body = _body(benchmark._one)
        head = body[:body.index("r.extraction = out.extraction")]
        assert head.count("r.elapsed_ms = int(") == 2, (
            "the failure path must stop the clock too"
        )


class TestOcrIsReportedSeparately:
    def test_the_two_rates_are_distinct(self):
        """OCR is roughly an order of magnitude slower than a text layer, so one
        blended figure describes a corpus nobody has: a deployment sizing itself
        from a digital-PDF number is wrong by that order the first time somebody
        uploads scans."""
        from app.docs.benchmark import _throughput

        out = _throughput([
            _r(name="digital.pdf", ok=True, page_count=10, elapsed_ms=1_000, used_ocr=False),
            _r(name="scan.pdf", ok=True, page_count=10, elapsed_ms=60_000, used_ocr=True),
        ])
        assert out["pages_per_minute"] > out["ocr_pages_per_minute"]
        assert out["ocr_documents"] == 1

    def test_a_corpus_with_no_scans_reports_none_not_zero(self):
        """'No pages of this kind were measured' and 'this pipeline manages zero
        pages a minute' are opposite findings."""
        from app.docs.benchmark import _throughput

        out = _throughput([_r(ok=True, page_count=4, elapsed_ms=1_000)])
        assert out["ocr_pages_per_minute"] is None
        assert out["pages_per_minute"] is not None


class TestTheTailIsVisible:
    def test_p95_is_reported_not_just_a_mean(self):
        """A batch's wall-clock is set by its worst documents. A mean of 400 ms
        hiding a 40-second outlier is what turns a 1,000-document build into an
        overnight job nobody predicted."""
        from app.docs.benchmark import _throughput

        rs = [_r(name=f"{i}.md", ok=True, page_count=1, elapsed_ms=100) for i in range(19)]
        rs.append(_r(name="huge.pdf", ok=True, page_count=50, elapsed_ms=188_000))
        out = _throughput(rs)
        assert out["ms_p50"] == 100
        assert out["ms_p95"] >= 188_000
        assert out["slowest"] == "huge.pdf"

    def test_the_slowest_document_is_named(self):
        """A percentile with no name is a number nobody can act on."""
        from app.docs.benchmark import _throughput

        out = _throughput([
            _r(name="fast.md", ok=True, elapsed_ms=10),
            _r(name="slow.pdf", ok=True, elapsed_ms=99_000),
        ])
        assert out["slowest"] == "slow.pdf"


class TestFailureRate:
    def test_it_is_reported(self):
        from app.docs.benchmark import _throughput

        out = _throughput([
            _r(name="a.pdf", ok=True, elapsed_ms=5),
            _r(name="b.pdf", ok=False, elapsed_ms=5, failure="corrupt"),
        ])
        assert out["failure_rate"] == 0.5

    def test_the_failures_are_named_with_their_reason(self):
        from app.docs.benchmark import _throughput

        out = _throughput([_r(name="b.pdf", ok=False, elapsed_ms=5, failure="corrupt")])
        assert out["failures"][0] == {"document": "b.pdf", "why": "corrupt"}

    def test_the_failure_list_is_bounded(self):
        """A corpus where everything failed must not return a ten-thousand-entry
        list inside a summary somebody prints."""
        from app.docs.benchmark import _throughput

        out = _throughput([
            _r(name=f"{i}.pdf", ok=False, elapsed_ms=1, failure="x") for i in range(200)
        ])
        assert len(out["failures"]) <= 20
        assert out["failure_rate"] == 1.0


class TestItIsWiredIntoTheSummary:
    def test_run_corpus_returns_throughput(self):
        from app.docs import benchmark

        # `ast.unparse` normalises the dict-key quotes to single.
        assert "'throughput': _throughput(results)" in _body(benchmark.run_corpus)

    def test_an_empty_corpus_does_not_divide_by_zero(self):
        from app.docs.benchmark import _throughput

        assert _throughput([])["documents"] == 0

    def test_zero_elapsed_does_not_divide_by_zero(self):
        """Every document read from a warm cache in under a millisecond is a
        real case on a fast machine."""
        from app.docs.benchmark import _throughput

        out = _throughput([_r(ok=True, page_count=3, elapsed_ms=0)])
        assert out["docs_per_minute"] is None
        assert out["pages_per_minute"] is None

    def test_cost_per_document_is_deliberately_elsewhere(self):
        """Conversion is deterministic and makes no model call, so its cost is
        compute time — which this measures. Token cost lands in synthesis and is
        answered per product by the usage ledger, not by a corpus fixture."""
        from app.docs import benchmark

        assert "products/{id}/cost" in inspect.getsource(benchmark._throughput)

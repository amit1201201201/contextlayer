"""What a bulk write costs in round trips, and why that is a correctness issue.

Adopting fifteen concepts took **39 seconds** against Neon and the browser gave
up at 30. The write had already succeeded — so the UI reported failure for a
completed action, and the obvious next move was to retry something that had
already happened.

The cost was not computation. A remote Postgres answers in ~270 ms, and the
accept ran roughly 150 statements: forty of them were **ledger** work, three per
concept and three per edge, because every `write_concept` took an advisory lock,
read the chain head and inserted an entry.

The platform's own rule for bulk work already said what to do — *one ledger
entry per operation, not N* — and the pack importer was not following it.
"""

from __future__ import annotations

import inspect

import pytest

pytestmark = pytest.mark.graph


def test_the_write_path_can_defer_its_ledger_entry():
    from app.graph import repository

    for fn in (repository.write_concept, repository.write_edge):
        assert "record_ledger" in inspect.signature(fn).parameters, (
            f"{fn.__name__} must let a bulk caller batch the ledger, or every "
            "bulk operation pays three round trips per row"
        )
        assert inspect.signature(fn).parameters["record_ledger"].default is True, (
            "defaulting to False would silently drop the ledger for ordinary "
            "single writes, which is the opposite trade"
        )


def test_pack_accept_batches_the_ledger():
    from app.graph import pack_import

    src = inspect.getsource(pack_import.accept)
    assert src.count("record_ledger=False") == 2, (
        "both the concept and the edge loop must defer; deferring one leaves "
        "half the cost and half the entries"
    )


def test_pack_accept_still_writes_exactly_one_entry():
    """Deferring is only safe if a summary entry replaces the ones suppressed.

    The chain is what makes the ledger evidence rather than a log — an operation
    that writes nothing to it is unauditable, which is worse than slow.
    """
    from app.graph import pack_import

    src = inspect.getsource(pack_import.accept)
    assert src.count("_ledger.write(") == 1
    assert 'event_type="ontology.pack.accepted"' in src
    for field in ("concepts_written", "concepts_skipped", "edges_written", "edges_skipped"):
        assert field in src, f"the summary entry must carry {field}"
    assert '"paths": sorted(by_path)' in src, (
        "one entry replacing fifteen must name what it wrote, or the detail is "
        "simply lost rather than consolidated"
    )


def test_the_summary_entry_is_written_after_the_rows():
    """Ordering matters: an entry claiming fifteen concepts, written before a
    failure at concept nine, records something that never happened."""
    from app.graph import pack_import

    src = inspect.getsource(pack_import.accept)
    assert src.index("record_ledger=False") < src.index("_ledger.write(")


def test_the_client_allows_a_bulk_write_to_take_its_time(frontend_src):
    """A 30-second ceiling meant for ordinary requests, applied to an operation
    that is inherently tens of seconds, converts slow successes into reported
    failures."""
    api = frontend_src / "lib" / "api.ts"
    text = api.read_text(encoding="utf-8")
    assert "BULK_WRITE_TIMEOUT_MS" in text
    for call in ("acceptOntologyImport", "proposeOntologyImport", "bulkApply"):
        idx = text.index(call)
        window = text[idx : idx + 400]
        assert "BULK_WRITE_TIMEOUT_MS" in window, (
            f"{call} is a bulk write and must not use the default request ceiling"
        )

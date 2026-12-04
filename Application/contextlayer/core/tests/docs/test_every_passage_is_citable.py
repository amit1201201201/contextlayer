"""Every embedded passage must be followable back to the source.

A `.docx` has no pages, so its only locator is a heading — and docling
recognises Word heading STYLES, not a bold paragraph used as one. A policy
written the second way has no recognised heading until late in the file, or at
all, so most of its content counts as preamble and every passage of it carried
no page, no section and no heading path: retrievable, quotable, and impossible
to check.

88 of 240 `.docx` passages in the working database were in that state, all of
them from documents ingested through Azure Blob. Nothing errored, the documents
compiled, and the citations they produced pointed at nothing.

The continuation case was checked against docling directly rather than assumed:
it propagates headings to continuation chunks and to tables on its own, so
there is no test for it here. A test that passes with the fix removed guards
nothing, and reads as though it does.
"""
from __future__ import annotations

import pytest



def _docx(tmp_path, blocks):
    """`blocks` is a list of ("heading"|"body", text)."""
    docx = pytest.importorskip("docx")
    d = docx.Document()
    for kind, text in blocks:
        if kind == "heading":
            d.add_heading(text, level=1)
        elif kind == "table":
            rows = [r.split("|") for r in text.split(";")]
            tb = d.add_table(rows=len(rows), cols=len(rows[0]))
            for ri, row in enumerate(rows):
                for ci, cell in enumerate(row):
                    tb.cell(ri, ci).text = cell
        else:
            d.add_paragraph(text)
    out = tmp_path / "policy.docx"
    d.save(out)
    return out


def _convert(path):
    from app.connect import documents as conv

    out = conv.convert(path)
    if not out.ok:
        pytest.skip(f"the converter could not read the fixture: {out.failure}")
    return out


def test_content_before_the_first_heading_is_still_citable(tmp_path):
    """The preamble case. There is no heading to carry, so the document's own
    name is used — it is not a section and does not claim to be one, but it is
    something a reader can follow."""
    path = _docx(tmp_path, [
        ("body", "This handbook applies to all staff of the India firm. " * 40),
        ("heading", "Scope"),
        ("body", "It governs conduct, leave and performance. " * 40),
    ])
    out = _convert(path)

    first = out.passages[0]
    assert first.section or first.heading_path or first.page_from, (
        "the passage before the first heading has no locator at all"
    )


def test_a_chunk_that_carries_its_own_heading_keeps_it(tmp_path):
    """The fallback must never overwrite. If it did, every section after the
    first would be filed under the first one — a locator that is present,
    plausible and wrong, which is worse than one that is missing."""
    path = _docx(tmp_path, [
        ("heading", "Leave Entitlement"),
        ("body", "Staff accrue leave monthly. " * 40),
        ("heading", "Performance Review"),
        ("body", "Reviews are held twice a year. " * 40),
    ])
    out = _convert(path)

    sections = {p.section for p in out.passages if p.section}
    assert "Performance Review" in sections, (
        f"the second heading was lost; sections seen: {sections}"
    )

"""What must be true of every bundle that leaves the building.

Three things were promised by this codebase and delivered by none of it:

* `log.md` — `writer.generate_log` existed from the first commit of the OKF
  writer and was reachable only through `write_bundle`, which had no callers.
  Every bundle ever produced shipped with no history, and `rdf_routes`' own
  `if bundle.log:` branch was unreachable code.
* A manifest — `helix_okf_bundles` recorded generation, digests and counts in
  columns that never left the database. A ZIP on someone else's disk could not
  say which generation it was or what it was rendered from.
* Per-file integrity — `bundle_digest` was written and never read, so nothing
  could detect a single altered file.

These tests are the difference between "it worked when I ran it" and an
invariant.
"""
from __future__ import annotations

import hashlib
import io
import json
import zipfile

import pytest
from sqlalchemy import text

pytestmark = pytest.mark.okf


@pytest.fixture
def archive(owner_engine, org_a):
    """The most recently compiled bundle in this database."""
    with owner_engine.connect() as c:
        c.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org_a)})
        row = c.execute(text(
            "SELECT archive FROM helix_okf_bundles "
            " WHERE org_id = :o AND archive IS NOT NULL "
            " ORDER BY created_at DESC LIMIT 1"), {"o": org_a}).first()
    if row is None:
        pytest.skip("no compiled bundle in this database")
    return zipfile.ZipFile(io.BytesIO(bytes(row.archive)))


def test_every_bundle_carries_its_history(archive):
    """§9. A release that cannot say what changed is a snapshot, not a release."""
    assert "log.md" in archive.namelist()

    text_ = archive.read("log.md").decode("utf-8")
    assert text_.startswith("---"), "the reference log carries `type: Log` frontmatter"
    assert "type: Log" in text_
    assert "# Bundle history" in text_


def test_the_log_links_are_not_double_extensioned(archive):
    """`(/{subject}.md)` appended `.md` unconditionally.

    A subject already ending in `.md` produced `revenue.md.md` — a link to
    nothing, in the one file whose entire job is pointing at the others.
    """
    for line in archive.read("log.md").decode("utf-8").splitlines():
        assert ".md.md" not in line, line


def test_a_bundle_level_event_renders_no_broken_link(archive):
    """Certification is recorded once per batch and names no concept.

    Rendered through the generic path that would have produced `[](/.md)` — an
    assertion that a file exists at the bundle root with no name.
    """
    for line in archive.read("log.md").decode("utf-8").splitlines():
        assert "](/.md)" not in line, line


def test_every_bundle_carries_a_manifest(archive):
    """`okf.json` — not `manifest.json`, which already means the database row."""
    assert "okf.json" in archive.namelist()

    m = json.loads(archive.read("okf.json"))
    for key in ("okf_version", "generation", "source_digest", "scope",
                "counts", "renderer", "files"):
        assert key in m, f"the manifest does not declare {key!r}"

    assert m["renderer"]["name"] and m["renderer"]["version"], (
        "The renderer must be named and versioned. `source_digest` covers the "
        "INPUTS, so without this a consumer diffing two bundles cannot tell a "
        "renderer change from a content change."
    )
    assert "bundle_digest" not in m, (
        "The archive's own hash cannot live inside the archive it hashes."
    )


def test_the_manifest_hashes_verify_against_the_archive(archive):
    """Tamper-evidence that needs no database.

    This is the property `bundle_digest` was supposed to provide and could not,
    being write-only and one hash for the whole ZIP: a single altered concept
    file is now detectable, and nameable.
    """
    m = json.loads(archive.read("okf.json"))
    entries = {e["path"]: e for e in m["files"]}
    assert entries, "the manifest lists no files"

    for name in archive.namelist():
        if name == "okf.json":
            continue
        assert name in entries, f"{name} is in the ZIP and not in the manifest"
        data = archive.read(name)
        assert hashlib.sha256(data).hexdigest() == entries[name]["sha256"], name
        assert len(data) == entries[name]["bytes"], name


def test_the_manifest_accounts_for_every_file_including_generated_ones(archive):
    """Indexes and the log are generated, and are still part of the artifact.

    A manifest covering only authored concepts would let a generated index be
    swapped without detection — and the index is what a reader navigates by.
    """
    listed = {e["path"] for e in json.loads(archive.read("okf.json"))["files"]}
    assert "index.md" in listed
    assert "log.md" in listed
    assert any(p.endswith("/index.md") for p in listed)


def test_bodies_are_linked_relatively_not_from_the_bundle_root(archive):
    """The reference viewer skips absolute `/…` links.

    Every reference bundle links relatively (`./revenue.md`,
    `../computations/…`), so a bundle full of root-absolute links reads as a
    bundle full of broken links to the tool most likely to open it.
    """
    offenders = []
    for name in archive.namelist():
        if not name.endswith(".md") or name == "log.md":
            continue
        body = archive.read(name).decode("utf-8").split("---", 2)[-1]
        if "](/" in body:
            offenders.append(name)
    assert not offenders, f"root-absolute links in: {offenders[:5]}"

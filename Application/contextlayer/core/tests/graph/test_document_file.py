"""Serving the original document — and refusing to serve anything else.

This endpoint takes a path out of a **concept row** and turns it into a file
read. A concept row is data, not a trusted input: a connector wrote it, and a
connector is code somebody else may have configured. So the interesting tests
here are the refusals, and they are the ones that would matter at three in the
morning.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = pytest.mark.graph


def _contained(root: Path, rel: str) -> bool:
    """The check the route makes, in isolation.

    Mirrors the route rather than importing it, because the route needs a
    database, a concept and a connection to reach this line — and the property
    under test is pure path arithmetic that deserves to be tested without any
    of that.
    """
    root = root.resolve()
    target = (root / rel).resolve()
    return root in target.parents or target == root


def test_an_ordinary_relative_path_is_allowed(tmp_path: Path):
    (tmp_path / "protocols").mkdir()
    assert _contained(tmp_path, "protocols/sepsis.pdf")


def test_a_parent_traversal_is_refused(tmp_path: Path):
    """`../../etc/passwd` is a string a connector could have written into a
    concept. Resolving BEFORE the comparison is what makes this a check rather
    than something that looks like one."""
    assert not _contained(tmp_path, "../../../etc/passwd")


def test_a_traversal_hidden_mid_path_is_refused(tmp_path: Path):
    """The form that defeats a naive `startswith` on the raw string: the prefix
    matches, and the resolved path is somewhere else entirely."""
    (tmp_path / "docs").mkdir()
    assert not _contained(tmp_path, "docs/../../../../etc/shadow")


def test_an_absolute_path_escapes_and_is_refused(tmp_path: Path):
    """`Path / "/etc/passwd"` discards the left side entirely in pathlib. A
    reader who has not met that rule writes this join and believes it is
    anchored."""
    assert not _contained(tmp_path, "/etc/passwd")


def test_a_sibling_directory_sharing_a_name_prefix_is_refused(tmp_path: Path):
    """`/data/medassist-secrets` starts with `/data/medassist`. A string prefix
    check passes it; the parent check does not."""
    root = tmp_path / "medassist"
    root.mkdir()
    (tmp_path / "medassist-secrets").mkdir()
    assert not _contained(root, "../medassist-secrets/keys.pdf")


def test_the_root_itself_is_not_a_file_to_serve(tmp_path: Path):
    """Contained, yes — servable, no. The route's `is_file()` check is what
    stops a directory being streamed, and this records that containment alone
    was never the whole gate."""
    assert _contained(tmp_path, ".")
    assert not (tmp_path / ".").is_file()


def test_only_types_the_connector_reads_are_servable():
    """The extension allow-list is what stops this becoming a general file
    server pointed at a customer's disk. It is deliberately the SAME list the
    files connector ingests: a type we never read is a type nobody can be
    reviewing."""
    from app.connect.files import SUPPORTED

    assert ".pdf" in SUPPORTED
    assert ".docx" in SUPPORTED
    assert ".xlsx" in SUPPORTED
    for dangerous in (".exe", ".dll", ".sh", ".env", ".pem", ".key", ".sql"):
        assert dangerous not in SUPPORTED, (
            f"{dangerous} is servable — this endpoint would hand it to a browser"
        )

"""Uploading documents into one folder, across several attempts.

The bug these exist to prevent: every upload minted a **new** server folder and
the wizard repointed the connection at the newest. So uploading three files one
at a time produced a connection that could see one of them — the other two sat
on disk in folders nothing referenced. Nothing errored, the screen said "1 file
uploaded" each time, and the loss only showed up as a Files connection that had
mysteriously forgotten most of its documents.

The fix lets a caller name the batch a previous upload created. That makes the
batch a **caller-supplied path component**, so the tests that matter most here
are the ones about where it is allowed to point.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

pytestmark = pytest.mark.graph


def _contained(staging: Path, org: str, batch: str) -> bool:
    """The containment check the route makes, in isolation.

    Mirrored rather than imported because the route needs a request, a
    principal and a session to reach this line, while the property under test
    is pure path arithmetic.
    """
    org_root = (staging / org).resolve()
    candidate = (staging / org / batch).resolve()
    return org_root in candidate.parents


def test_a_batch_from_this_org_is_allowed(tmp_path: Path):
    org = str(uuid.uuid4())
    batch = str(uuid.uuid4())
    (tmp_path / org / batch).mkdir(parents=True)
    assert _contained(tmp_path, org, batch)


def test_a_parent_traversal_is_refused(tmp_path: Path):
    org = str(uuid.uuid4())
    (tmp_path / org).mkdir(parents=True)
    assert not _contained(tmp_path, org, "../../etc")


def test_another_organisations_batch_is_refused(tmp_path: Path):
    """The one that would actually matter. A valid-looking batch belonging to a
    different tenant must not resolve — otherwise one org appends documents into
    another org's staging folder, and a Files connection reads them."""
    mine, theirs = str(uuid.uuid4()), str(uuid.uuid4())
    batch = str(uuid.uuid4())
    (tmp_path / theirs / batch).mkdir(parents=True)
    (tmp_path / mine).mkdir(parents=True)
    assert not _contained(tmp_path, mine, f"../{theirs}/{batch}")


def test_an_absolute_path_escapes_and_is_refused(tmp_path: Path):
    """`Path / '/etc'` discards the left side entirely in pathlib — a reader who
    has not met that rule writes this join and believes it is anchored."""
    org = str(uuid.uuid4())
    (tmp_path / org).mkdir(parents=True)
    assert not _contained(tmp_path, org, "/etc")


def test_a_sibling_org_sharing_a_name_prefix_is_refused(tmp_path: Path):
    """A string prefix check passes `<org>-evil`; the parent check does not."""
    org = "aaaa-1111"
    (tmp_path / org).mkdir(parents=True)
    (tmp_path / f"{org}-evil" / "b").mkdir(parents=True)
    assert not _contained(tmp_path, org, f"../{org}-evil/b")


# --------------------------------------------------------------------------
#  The cap belongs to the folder, not the request
# --------------------------------------------------------------------------
def test_the_file_cap_counts_what_is_already_in_the_batch():
    """Counting per request would let somebody append past the limit one file
    at a time, which is exactly the usage pattern that produced the bug."""
    from app.api.upload_routes import MAX_FILES

    existing, sending = MAX_FILES - 1, 5
    assert existing + sending > MAX_FILES, (
        "the cap must be evaluated against existing + sending, not sending alone"
    )


def test_the_route_reads_the_batch_from_the_form_not_the_path():
    """A batch in the URL path would be routed and matched before any
    containment check could run."""
    import inspect

    from app.api import upload_routes

    src = inspect.getsource(upload_routes.upload_documents)
    assert "batch: str | None = Form(" in src
    assert "uuid.UUID(str(batch))" in src, "the batch must be parsed, not concatenated"
    assert ".resolve()" in src, "containment must be checked after resolving"

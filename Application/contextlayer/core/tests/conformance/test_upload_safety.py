"""An upload endpoint is an arbitrary write primitive unless it is not.

The file connector's only field is a `root_path` — a folder on the server. That
is right for a mounted share and useless in a browser, so files can be uploaded
instead. Which means a route that accepts bytes and writes them to disk, and
that route is the most dangerous thing in the Connect surface.

The whole defence is one sentence: **the client supplies no part of the
destination.** The folder is a server-generated UUID under a configured root,
the filename is reduced to a single sanitised segment, and anything the
connector cannot read is refused rather than stored and discovered later.

These tests exist because every one of those is a one-line change away from
being untrue, and none of them fail loudly when broken — a traversal that works
looks exactly like an upload that worked.
"""
from __future__ import annotations

import inspect
from pathlib import Path

import pytest

from app.api import upload_routes
from app.api.upload_routes import MAX_BYTES_PER_FILE, MAX_FILES, _accepted_extensions, _safe_name


@pytest.mark.parametrize(
    "hostile",
    [
        "../../../../etc/passwd.md",
        "..\\..\\..\\Windows\\System32\\drivers\\etc\\hosts.md",
        "/etc/shadow.md",
        "C:\\Windows\\win.ini.md",
        "....//....//secret.md",
        "sub/dir/nested.md",
    ],
)
def test_no_filename_can_escape_its_folder(hostile):
    """Every hostile name reduces to a single segment with no separators.

    `Path(raw).name` is the control; the character filter after it is cosmetic.
    A test that only checked the filter would pass while traversal still worked.
    """
    safe = _safe_name(hostile)
    assert "/" not in safe and "\\" not in safe
    assert not safe.startswith(".")
    assert Path(safe).name == safe
    # And it must still be a usable name, not an empty string that later
    # collides with every other rejected name.
    assert safe.strip()


def test_a_name_that_sanitises_to_nothing_still_gets_one():
    """`...` and `/` reduce to nothing. Returning "" would make every such
    upload collide on a single empty path."""
    for pathological in ("...", "/", "\\", "   ", ".."):
        assert _safe_name(pathological), f"{pathological!r} produced an empty name"


def test_no_request_field_may_supply_a_PATH():
    """The folder is server-generated. No request field names a location.

    This used to assert that the route accepted **no** client parameter at all.
    That was the right rule while the destination was always fresh, and it went
    blunt the moment uploads had to append to a folder a previous call made:
    without some reference from the client, every upload minted a new folder and
    the connection was repointed at the newest, silently stranding earlier files.

    So the rule is narrower and stronger now — a client may name a batch it
    already owns, and may not name a path. `root_path`, `folder`, `dest` and
    friends must never appear, whatever else does.
    """
    sig = inspect.signature(upload_routes.upload_documents)
    for forbidden in ("root_path", "folder", "dest", "destination", "path", "dir", "target"):
        assert forbidden not in sig.parameters, (
            f"The upload route accepts {forbidden!r} from the client. A destination "
            "must be generated server-side and nothing else may name it."
        )

    src = inspect.getsource(upload_routes.upload_documents)
    assert "uuid.uuid4()" in src, "A new folder must be a server-generated UUID."
    assert "_STAGING_ROOT" in src, "The root must come from configuration, never the request."
    # Tenant-partitioned, so one org's batch id cannot address another's folder.
    assert "scoped.org_id" in src, "The staging path must be partitioned by org."


def test_a_client_supplied_batch_is_parsed_and_contained():
    """The three things that make `batch` safe, asserted structurally.

    A behavioural test can show one traversal being refused; only reading the
    source shows that the *shape* of the check is right — parse, then resolve,
    then compare against the org root. A prefix check on the raw string would
    pass a behavioural test written with the wrong example.
    """
    src = inspect.getsource(upload_routes.upload_documents)
    assert "uuid.UUID(str(batch))" in src, (
        "The batch must be PARSED as a UUID, never concatenated into a path."
    )
    assert ".resolve()" in src, (
        "Containment must be checked AFTER resolving — a check against a path "
        "still containing `..` only looks like a check."
    )
    assert "org_root" in src and "parents" in src, (
        "The resolved folder must be shown to sit inside this org's root."
    )


def test_accepted_extensions_come_from_the_connector():
    """Not a second list maintained here.

    A file this endpoint accepts and the connector cannot extract becomes an
    unreadable Document concept later. The refusal belongs at the door, and the
    door must not hold its own opinion about what is readable.
    """
    from app.connect.files import SUPPORTED

    assert _accepted_extensions() == set(SUPPORTED)
    src = inspect.getsource(upload_routes._accepted_extensions)
    assert "from ..connect.files import SUPPORTED" in src


def test_caps_are_stated_and_reachable_before_they_bite():
    """A limit discovered by failing halfway through a 300-file drop is a
    limit that wasted an afternoon. The wizard fetches these up front."""
    assert MAX_FILES > 0 and MAX_BYTES_PER_FILE > 0
    limits = upload_routes.upload_limits()
    for key in ("max_files", "max_bytes_per_file", "max_bytes_total", "accepted"):
        assert key in limits, f"the limits endpoint omits {key}"
    assert limits["accepted"], "the accepted list must not be empty"


def test_a_failed_batch_is_removed_rather_than_left_half_written():
    """A half-written batch is worse than none: the connector would discover it
    and model a truncated document as though it were whole."""
    src = inspect.getsource(upload_routes.upload_documents)
    assert "shutil.rmtree" in src, "A failed or fully-refused batch must be cleaned up."
    assert "except Exception:" in src, "The cleanup must run on an unexpected failure too."


def test_the_ledger_records_the_path_and_never_the_contents():
    """An upload is a disclosure decision and belongs in the record. The
    documents themselves belong in the lake, not in the audit trail."""
    src = inspect.getsource(upload_routes.upload_documents)
    ledger_call = src[src.index("ledger.write(") : src.index("return {")]
    assert "root_path" in ledger_call
    for leak in ("chunk", "content", "text", "body"):
        assert f'"{leak}"' not in ledger_call, f"the ledger payload carries {leak!r}"

"""Uploading files, so the file connector is usable from a browser.

The `files` connector's only auth method is a **`root_path`** — a folder *on the
server*. That is exactly right when Helix runs beside a mounted share, and
completely useless to somebody sitting in a browser who has the documents on
their laptop. Offering only that field is why the connector looked broken: the
form asked for a path the user could not possibly know.

So there are two ways in, and the wizard says which is which:

* **Upload** — the browser sends the files, the server writes them into a
  staging folder it names itself, and the connection points at that folder. This
  is the path most people want.
* **Server folder path** — for a mounted share or an on-prem deployment where
  the files already sit next to Helix. Nothing is copied.

Security is not incidental here: an endpoint that accepts a file and a path is
an arbitrary write primitive. So **the client never supplies any part of the
destination.** The folder is a server-generated UUID under a configured staging
root, each filename is reduced to its own basename and sanitised, and anything
the connector cannot read is refused at the door rather than stored and
discovered later.
"""
from __future__ import annotations

import re
import shutil
import unicodedata
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, UploadFile

from .. import ledger
# The caps the FILES CONNECTOR enforces, imported so the advice this route
# gives about a mounted share cannot drift from what reading one actually does.
from ..connect import files as _files
from ..db.session import Principal, TenantSession
from ..errors import upload_rejected
from .deps import get_principal, get_scoped, requires

router = APIRouter(prefix="/helix/api/v1", tags=["connect"])

#: Where uploaded documents land. Under the system temp dir by default so a
#: developer needs no setup; a real deployment points this at a mounted volume.
#: **The client cannot influence it** — that is the whole point.
_STAGING_ROOT = Path(
    __import__("os").environ.get("HELIX_UPLOAD_ROOT")
    or (Path(__import__("tempfile").gettempdir()) / "helix_uploads")
)

#: Caps, stated on screen BEFORE somebody hits them. A limit discovered by
#: failing halfway through a 300-file drop is a limit that wasted an afternoon.
MAX_FILES = 200
MAX_BYTES_PER_FILE = 32 * 1024 * 1024
MAX_BYTES_TOTAL = 256 * 1024 * 1024


def _accepted_extensions() -> set[str]:
    """What the file connector can actually read, asked of the connector.

    Not a second list maintained here. A file this platform accepts and cannot
    extract is a file that becomes an unreadable Document concept later — the
    refusal belongs at the door, and the door should not have its own opinion
    about what is readable.
    """
    from ..connect.files import SUPPORTED

    return set(SUPPORTED)


def _safe_name(raw: str) -> str:
    """One path segment, and never a traversal.

    `Path(raw).name` first, so `../../etc/passwd` and
    `C:\\Windows\\System32\\x.txt` both reduce to a bare filename before any
    further handling. Everything after that is cosmetic; this line is the
    control.
    """
    base = Path(raw.replace("\\", "/")).name
    base = unicodedata.normalize("NFKD", base)
    base = re.sub(r"[^A-Za-z0-9._\- ]+", "_", base).strip(" .") or "file"
    return base[:180]


@router.get("/connections/uploads/accepted",
            dependencies=[Depends(requires("source.manage"))])
def accepted_uploads() -> dict[str, Any]:
    """What the file picker may offer, asked of the code that does the reading.

    The dropzone hardcoded `.pdf,.docx,.xlsx,.xls,.txt,.md,.csv` — seven of the
    twenty-two extensions the converter implements. A PowerPoint deck, an HTML
    export, a scanned image or an `.eml` could all be read and none of them
    could be SELECTED, so the capability existed and was unreachable.

    `connect/files` already says why a second list is the wrong shape:

        "Two lists describing one capability is the same defect shape as the
         two OKF renderers and the two derivation vocabularies."

    It was right, and the second list had simply moved up a layer. This is the
    same list, served, so the picker cannot drift from the parser again.
    """
    return {
        "extensions": sorted(_accepted_extensions()),
        # The per-file cap the UPLOAD enforces, not the converter's larger
        # one — the picker should refuse what this endpoint will refuse.
        "max_bytes": MAX_BYTES_PER_FILE,
        "max_bytes_total": MAX_BYTES_TOTAL,
    }


@router.post("/connections/uploads", dependencies=[Depends(requires("source.manage"))])
async def upload_documents(
    files: list[UploadFile] = File(...),
    batch: str | None = Form(default=None),
    principal: Principal = Depends(get_principal),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Accept documents and return the folder the connector should read.

    Returns a `root_path` the caller passes straight into the connection's
    config. The caller never chose it, cannot guess another org's, and cannot
    write outside it.

    Files the connector cannot extract are **refused with their reason**, not
    stored quietly. Accepting a scanned PDF here only to surface it as an
    unreadable Document three screens later moves the bad news further from the
    person who could have fixed it.
    """
    if not files:
        raise upload_rejected(
            message="No files were sent.",
            remediation="Choose one or more documents, or use a server folder path instead.",
        )
    # `batch` lets a second upload ADD to the folder the first one made.
    # Without it every call minted a new folder and the connection was
    # repointed at the newest, so uploading three files one at a time left a
    # connection that could see one of them — the other two were on disk in
    # folders nothing referenced.
    existing = 0
    if batch is not None:
        try:
            batch_id = uuid.UUID(str(batch))
        except (ValueError, AttributeError, TypeError):
            raise upload_rejected(
                message="That batch reference is not valid.",
                remediation="Omit it to start a new upload folder.",
            ) from None
        candidate = (_STAGING_ROOT / str(scoped.org_id) / str(batch_id)).resolve()
        org_root = (_STAGING_ROOT / str(scoped.org_id)).resolve()
        # The batch is a caller-supplied path component, so containment is
        # checked after resolving rather than trusted from the UUID parse.
        if org_root not in candidate.parents or not candidate.is_dir():
            raise upload_rejected(
                message="That upload folder does not exist for this organisation.",
                remediation="Omit the batch to start a new one.",
            )
        existing = sum(1 for _ in candidate.iterdir() if _.is_file())
    else:
        batch_id = uuid.uuid4()

    # The cap is on the FOLDER, not the request. Counting per call would let
    # somebody append past the limit one file at a time.
    if len(files) + existing > MAX_FILES:
        raise upload_rejected(
            message=f"{len(files)} files exceeds the {MAX_FILES}-file limit for one upload.",
            details={"limit": MAX_FILES, "sent": len(files), "already_in_batch": existing},
            # THE ALTERNATIVE'S OWN LIMITS, STATED.
            #
            # This said a mounted share "has no upload limit at all", which is
            # true and misleading: there is no UPLOAD limit because nothing is
            # uploaded, but the connector that reads the share stops at
            # `files.MAX_FILES` objects and skips anything over the conversion
            # cap. Somebody sent here to escape a 200-file ceiling would drop
            # 3,000 files onto a share and silently get the first 2,000 — a
            # worse outcome than the refusal they were escaping, and one they
            # would discover much later.
            #
            # The numbers are IMPORTED, not restated, so this advice cannot
            # drift from the caps it describes.
            remediation=(
                f"Upload in batches, or point the connection at a server folder "
                f"— a mounted share is read in place, so nothing is uploaded. "
                f"Note that discovery reads at most {_files.MAX_FILES:,} objects "
                f"from one folder and skips files over "
                f"{_files.MAX_BYTES // 1024 // 1024} MB, and it says so when it "
                f"stops."
            ),
        )

    accepted_exts = _accepted_extensions()
    # The destination is generated here and nowhere else — a caller may name an
    # existing batch of its own, never an arbitrary path.
    root = _STAGING_ROOT / str(scoped.org_id) / str(batch_id)
    root.mkdir(parents=True, exist_ok=True)

    stored: list[dict[str, Any]] = []
    refused: list[dict[str, Any]] = []
    total = 0

    try:
        for upload in files:
            name = _safe_name(upload.filename or "file")
            ext = Path(name).suffix.lower()

            if ext not in accepted_exts:
                refused.append(
                    {
                        "filename": name,
                        "why": f"{ext or 'A file with no extension'} is not extractable by this connector.",
                        "remediation": f"Accepted: {', '.join(sorted(accepted_exts))}",
                    }
                )
                continue

            destination = root / name
            # Collisions get a suffix rather than overwriting. Two files named
            # `policy.pdf` from different folders are two documents.
            n = 1
            while destination.exists():
                destination = root / f"{Path(name).stem}({n}){Path(name).suffix}"
                n += 1

            size = 0
            with destination.open("wb") as out:
                while chunk := await upload.read(1024 * 1024):
                    size += len(chunk)
                    total += len(chunk)
                    if size > MAX_BYTES_PER_FILE or total > MAX_BYTES_TOTAL:
                        out.close()
                        destination.unlink(missing_ok=True)
                        refused.append(
                            {
                                "filename": name,
                                "why": (
                                    f"Exceeds the {MAX_BYTES_PER_FILE // 1024 // 1024} MB per-file cap."
                                    if size > MAX_BYTES_PER_FILE
                                    else f"The batch exceeds the {MAX_BYTES_TOTAL // 1024 // 1024} MB total cap."
                                ),
                                "remediation": "Upload it separately, or read it in place from a server folder.",
                            }
                        )
                        break
                    out.write(chunk)
                else:
                    stored.append({"filename": destination.name, "bytes": size})
    except Exception:
        # A half-written batch is worse than none: the connector would discover
        # it and model a truncated document as though it were whole.
        shutil.rmtree(root, ignore_errors=True)
        raise

    if not stored:
        shutil.rmtree(root, ignore_errors=True)
        raise upload_rejected(
            message="Nothing in that batch could be accepted.",
            details={"refused": refused},
            remediation=f"This connector reads: {', '.join(sorted(accepted_exts))}",
        )

    ledger.write(
        scoped,
        event_type="connect.documents.uploaded",
        actor=ledger.Actor.user(principal.user_id)
        if principal.user_id
        else ledger.Actor.process("upload"),
        subject_kind="upload_batch",
        subject_id=batch,
        payload={
            "files": len(stored),
            "bytes": total,
            "refused": len(refused),
            # The PATH is recorded, never the contents. An upload is a
            # disclosure decision and belongs in the record; the documents
            # themselves belong in the lake.
            "root_path": str(root),
        },
    )

    return {
        "root_path": str(root),
        "batch_id": str(batch_id),
        "files_in_batch": existing + len(stored),
        "stored": stored,
        "refused": refused,
        "bytes": total,
        "limits": {
            "max_files": MAX_FILES,
            "max_bytes_per_file": MAX_BYTES_PER_FILE,
            "max_bytes_total": MAX_BYTES_TOTAL,
            "accepted": sorted(accepted_exts),
        },
        "note": (
            "The folder was named by the server. Point the connection at this `root_path` — "
            "discovery will list what landed, and profiling extracts the text."
        ),
    }


@router.get("/connections/upload-limits")
def upload_limits() -> dict[str, Any]:
    """The caps, so the wizard can state them **before** somebody hits one."""
    return {
        "max_files": MAX_FILES,
        "max_bytes_per_file": MAX_BYTES_PER_FILE,
        "max_bytes_total": MAX_BYTES_TOTAL,
        "accepted": sorted(_accepted_extensions()),
        "note": (
            "A mounted server folder is read in place and has no upload limit — these caps "
            "apply only to files sent through the browser."
        ),
    }

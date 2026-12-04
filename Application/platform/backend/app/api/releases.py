"""/platform/v1/releases — release management for both products.

MOVED FROM `agentcore/api/releases.py`, which is 1,174 lines. This is a
fraction of that, and the difference is all subtraction rather than lost
behaviour:

  * `POST /bump` and `POST /bump-with-details` are stubs there -- both raise
    400 unconditionally. They are not ported.
  * Three of the remaining handlers are cross-region proxy wrappers that
    forward to REGION_GATEWAY_URL when the caller names another region. The
    control plane IS the central plane; there is nothing to forward to.
  * `GET /{id}/packages` and `GET /{id}/package-comparison` are separate
    endpoints there, the second 220 lines long. Here they are one query: the
    snapshot LEFT JOINs what the service currently reports, so the page gets
    released-vs-current in the response it was already fetching.
  * `agentcore_release_detail` has no writer anywhere and is not ported.

WHAT A RELEASE IS. A version number, a document, and a frozen copy of the
package set for one product at the moment it was cut. The frozen copy is why
this ships next to packages: `platform_packages` is replaced on every service
boot, so a release that pointed at live rows would lose its history the next
time anything restarted.
"""
from __future__ import annotations

import hashlib
import io
from datetime import date, datetime, timezone
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import text

from app.api.tenancy import _engine, fail
from app.db.session import operator_tx
from app.deps.auth import current_principal, require_operator
from packaging.version import parse as _parse

router = APIRouter(prefix="/platform/v1/releases", tags=["releases"])

App = Literal["agentcore", "helix"]
BumpType = Literal["major", "minor", "patch"]

# AgentCore's convention, kept because the page reads it directly: the active
# release is the row that has not been closed, and "not closed" is spelled as
# a date far enough away that ORDER BY and BETWEEN keep working on it.
ACTIVE_END_DATE = date(9999, 12, 31)

DOCX = ("application/vnd.openxmlformats-officedocument"
        ".wordprocessingml.document")

# Postgres will TOAST anything up to a gigabyte, so this bound is about what a
# release document plausibly IS, not about what the column can hold. It is the
# difference between rejecting a mistake and storing it forever.
MAX_DOCUMENT_BYTES = 25 * 1024 * 1024

RELEASE_COLUMNS = """
    id, app, version, major, minor, patch, release_notes,
    document_file_name, document_content_type, document_size, document_hash,
    document_uploaded_by, document_uploaded_at,
    start_date, end_date, created_by, created_at, updated_at,
    (end_date = DATE '9999-12-31')      AS is_active,
    (document_bytes IS NOT NULL)        AS has_document
"""


class ReleaseOut(BaseModel):
    id: UUID
    app: str
    version: str
    major: int
    minor: int
    patch: int
    release_notes: str | None = None
    document_file_name: str | None = None
    document_content_type: str | None = None
    document_size: int | None = None
    document_hash: str | None = None
    document_uploaded_by: UUID | None = None
    document_uploaded_at: datetime | None = None
    start_date: date
    end_date: date
    created_by: UUID | None = None
    created_at: datetime
    updated_at: datetime
    is_active: bool
    has_document: bool
    package_count: int = 0


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------
@router.get("", response_model=list[ReleaseOut])
async def list_releases(request: Request, app: App | None = None,
                        operator: dict = Depends(require_operator)) -> Any:
    async with operator_tx(_engine(request)) as conn:
        rows = (await conn.execute(text(f"""
            SELECT {RELEASE_COLUMNS},
                   (SELECT COUNT(*) FROM platform_release_packages p
                     WHERE p.release_id = r.id) AS package_count
              FROM platform_releases r
             WHERE (CAST(:app AS text) IS NULL OR app = CAST(:app AS text))
             ORDER BY app, major DESC, minor DESC, patch DESC
        """), {"app": app})).mappings().all()
    return [dict(r) for r in rows]


@router.get("/current")
async def current_release(request: Request, app: App = "agentcore",
                          operator: dict = Depends(require_operator)) -> Any:
    """The active release for one product, or null before the first one."""
    async with operator_tx(_engine(request)) as conn:
        row = await _active(conn, app)
    return dict(row) if row else None


@router.get("/current-version")
async def current_version(request: Request, app: App = "agentcore",
                          principal: dict = Depends(current_principal)) -> Any:
    """The version string the console header shows.

    NOT operator-only, and that is deliberate rather than an oversight: every
    signed-in user sees the release number in the avatar menu, so gating it on
    require_operator would blank it for everyone who is not the operator. It
    reveals a version number and nothing else.
    """
    async with operator_tx(_engine(request)) as conn:
        row = await _active(conn, app)
    return {"app": app, "version": row["version"] if row else ""}


@router.get("/{release_id}", response_model=ReleaseOut)
async def get_release(release_id: UUID, request: Request,
                      operator: dict = Depends(require_operator)) -> Any:
    async with operator_tx(_engine(request)) as conn:
        row = (await conn.execute(text(f"""
            SELECT {RELEASE_COLUMNS},
                   (SELECT COUNT(*) FROM platform_release_packages p
                     WHERE p.release_id = r.id) AS package_count
              FROM platform_releases r WHERE id = :id
        """), {"id": release_id})).mappings().first()
    if row is None:
        raise fail(404, "not_found", "release_not_found",
                   "No release with that id.")
    return dict(row)


@router.get("/{release_id}/packages")
async def release_packages(release_id: UUID, request: Request,
                           service: str | None = None,
                           package_type: Literal["managed", "transitive"] | None = None,
                           operator: dict = Depends(require_operator)) -> Any:
    """What was installed when this release was cut, against what is installed now.

    The LEFT JOIN is the whole comparison. AgentCore computes this in a
    separate 220-line endpoint that fetches both sides and diffs them in
    Python; the join gives the same answer, and `status` is then four
    comparisons rather than a function.

    `removed` is the case the join cannot see from this direction -- a package
    that was in the release and is no longer reported comes back with a null
    current_version, which is exactly what the UI needs to label it.
    """
    async with operator_tx(_engine(request)) as conn:
        rel = (await conn.execute(
            text("SELECT app FROM platform_releases WHERE id = :id"),
            {"id": release_id})).mappings().first()
        if rel is None:
            raise fail(404, "not_found", "release_not_found",
                       "No release with that id.")

        rows = (await conn.execute(text("""
            SELECT s.id, s.release_id, s.service_name, s.name,
                   s.version       AS released_version,
                   s.version_spec  AS released_version_spec,
                   s.package_type, s.required_by, s.source, s.captured_at,
                   c.version       AS current_version,
                   c.version_spec  AS current_version_spec
              FROM platform_release_packages s
              LEFT JOIN LATERAL (
                    SELECT version, version_spec FROM platform_packages c
                     WHERE c.app = :app
                       AND c.service_name = s.service_name
                       AND c.name = s.name
                     ORDER BY c.reported_at DESC LIMIT 1
              ) c ON TRUE
             WHERE s.release_id = :id
               AND (CAST(:svc AS text) IS NULL
                    OR s.service_name = CAST(:svc AS text))
               AND (CAST(:ptype AS text) IS NULL
                    OR s.package_type = CAST(:ptype AS text))
             ORDER BY s.name, s.service_name
        """), {"id": release_id, "app": rel["app"], "svc": service,
               "ptype": package_type})).mappings().all()

    return [{**dict(r), "status": _status(r["released_version"],
                                          r["current_version"])}
            for r in rows]


def _status(released: str | None, current: str | None) -> str:
    """upgraded / downgraded / unchanged / removed.

    `packaging` parses PEP 440, so 1.10.0 sorts above 1.9.0 -- the reason this
    is not a string comparison. A version it cannot parse (a git sha, a local
    build tag) is not an error: fall back to equality and report `changed`,
    because refusing to render the row would hide the very packages most worth
    looking at.
    """
    if current is None:
        return "removed"
    if released == current:
        return "unchanged"
    try:
        return "upgraded" if _parse(current) > _parse(released) else "downgraded"
    except Exception:  # noqa: BLE001 -- InvalidVersion, and anything it wraps
        return "changed"


# ---------------------------------------------------------------------------
# The document
# ---------------------------------------------------------------------------
@router.get("/{release_id}/document/download")
async def download_document(release_id: UUID, request: Request,
                            operator: dict = Depends(require_operator)) -> Any:
    name, content_type, blob = await _document(request, release_id)
    return StreamingResponse(
        io.BytesIO(blob), media_type=content_type or DOCX,
        headers={"Content-Disposition": f'attachment; filename="{name}"',
                 "Content-Length": str(len(blob))})


@router.get("/{release_id}/document/preview")
async def preview_document(release_id: UUID, request: Request,
                           operator: dict = Depends(require_operator)) -> Any:
    """The document rendered to HTML, for the viewer tab.

    ponytail: python-docx renders headings, paragraphs and tables -- not
    images, columns or styling. AgentCore's higher-fidelity path is the Office
    Web viewer, which needs the file to be reachable at a public URL, which
    means Azure Blob plus a user-delegation SAS plus azure-identity and
    azure-storage-blob. That is a lot of moving parts for a preview of a
    release note. If fidelity turns out to matter, the upgrade is to add the
    SAS branch here; nothing else changes.
    """
    name, _content_type, blob = await _document(request, release_id)
    return {"file_name": name, "has_document": True,
            "html": _docx_to_html(blob), "office_viewer_url": None}


async def _document(request: Request, release_id: UUID) -> tuple[str, str, bytes]:
    async with operator_tx(_engine(request)) as conn:
        row = (await conn.execute(text("""
            SELECT document_file_name, document_content_type, document_bytes
              FROM platform_releases WHERE id = :id
        """), {"id": release_id})).mappings().first()
    if row is None:
        raise fail(404, "not_found", "release_not_found",
                   "No release with that id.")
    if row["document_bytes"] is None:
        raise fail(404, "not_found", "no_document",
                   "That release has no document attached.")
    return (row["document_file_name"] or "release.docx",
            row["document_content_type"] or DOCX,
            bytes(row["document_bytes"]))


def _docx_to_html(blob: bytes) -> str:
    """Paragraphs, headings and tables. Everything escaped.

    The escaping is not optional: the document is uploaded by a human and
    rendered into the operator console with dangerouslySetInnerHTML on the
    other side, so an unescaped `<script>` in a release note would run with
    the operator's session.
    """
    from html import escape

    try:
        import docx
    except ImportError:  # pragma: no cover -- declared in pyproject
        return "<p>Preview is unavailable: python-docx is not installed.</p>"

    try:
        document = docx.Document(io.BytesIO(blob))
    except Exception as exc:  # noqa: BLE001 -- any malformed upload
        return f"<p>This document could not be read: {escape(str(exc))}</p>"

    out: list[str] = []
    for para in document.paragraphs:
        body = escape(para.text.strip())
        if not body:
            continue
        style = (para.style.name or "").lower()
        if style.startswith("heading"):
            level = style.replace("heading", "").strip() or "2"
            tag = f"h{min(int(level) + 1, 6)}" if level.isdigit() else "h3"
            out.append(f"<{tag}>{body}</{tag}>")
        elif "list" in style:
            out.append(f"<li>{body}</li>")
        else:
            out.append(f"<p>{body}</p>")

    for table in document.tables:
        rows = "".join(
            "<tr>" + "".join(f"<td>{escape(c.text.strip())}</td>"
                             for c in row.cells) + "</tr>"
            for row in table.rows)
        out.append(f"<table>{rows}</table>")

    return "\n".join(out) or "<p>This document has no readable text.</p>"


# ---------------------------------------------------------------------------
# Cutting a release
# ---------------------------------------------------------------------------
@router.post("/bump-with-document", status_code=201)
async def bump_with_document(
    request: Request,
    app: App = Form(...),
    bump_type: BumpType = Form(...),
    release_notes: str | None = Form(default=None),
    document_file: UploadFile = File(...),
    operator: dict = Depends(require_operator),
) -> Any:
    """Close the active release for this app and open the next one.

    ONE TRANSACTION. The close, the insert and the package snapshot go
    together or not at all -- a partial run would leave the product with no
    active release, which is the state `GET /current-version` renders as a
    blank version number in every user's menu.
    """
    name = (document_file.filename or "").strip()
    if not name.lower().endswith(".docx"):
        raise fail(400, "invalid_request", "not_a_docx",
                   "Only .docx release documents are accepted.")
    blob = await document_file.read()
    if not blob:
        raise fail(400, "invalid_request", "empty_document",
                   "The uploaded release document is empty.")
    if len(blob) > MAX_DOCUMENT_BYTES:
        raise fail(413, "invalid_request", "document_too_large",
                   f"The document is {len(blob) // 1024}KB; the limit is "
                   f"{MAX_DOCUMENT_BYTES // (1024 * 1024)}MB.")

    digest = hashlib.sha256(blob).hexdigest()
    actor = operator.get("person_id")
    now = datetime.now(timezone.utc)

    async with operator_tx(_engine(request)) as conn:
        clash = (await conn.execute(text("""
            SELECT version FROM platform_releases
             WHERE app = :app AND document_hash = :hash
        """), {"app": app, "hash": digest})).scalar()
        if clash:
            raise fail(409, "conflict", "duplicate_document",
                       f"That exact document was already published as "
                       f"{clash}. Bumping again would create two releases "
                       f"with identical notes.")

        active = await _active(conn, app)
        # The FIRST release is 1.0.0 whatever was asked for. AgentCore bumps
        # from a 1.0.0 base instead, so its first-ever patch release is 1.0.1
        # and its first-ever major is 2.0.0 -- a product that has never shipped
        # arriving at version 2 is the kind of thing nobody notices until it is
        # in a changelog.
        major, minor, patch = (
            _bump((active["major"], active["minor"], active["patch"]), bump_type)
            if active else (1, 0, 0))
        version = f"{major}.{minor}.{patch}"

        exists = (await conn.execute(text(
            "SELECT 1 FROM platform_releases WHERE app = :app AND version = :v"
        ), {"app": app, "v": version})).scalar()
        if exists:
            raise fail(409, "conflict", "version_exists",
                       f"{app} {version} already exists.")

        if active:
            await conn.execute(text("""
                UPDATE platform_releases
                   SET end_date = :today, updated_at = :now
                 WHERE id = :id
            """), {"today": now.date(), "now": now, "id": active["id"]})

        release_id = (await conn.execute(text("""
            INSERT INTO platform_releases
              (app, version, major, minor, patch, release_notes,
               document_file_name, document_content_type, document_size,
               document_hash, document_bytes, document_uploaded_by,
               document_uploaded_at, start_date, end_date, created_by,
               created_at, updated_at)
            VALUES (:app, :v, :maj, :min, :pat, :notes, :fname, :ctype, :size,
                    :hash, :blob, :actor, :now, :today, :far, :actor,
                    :now, :now)
            RETURNING id
        """), {"app": app, "v": version, "maj": major, "min": minor,
               "pat": patch, "notes": release_notes, "fname": name,
               "ctype": document_file.content_type or DOCX, "size": len(blob),
               "hash": digest, "blob": blob, "actor": actor, "now": now,
               "today": now.date(), "far": ACTIVE_END_DATE})).scalar()

        captured = len((await conn.execute(text("""
            INSERT INTO platform_release_packages
              (release_id, service_name, name, version, version_spec,
               package_type, required_by, source)
            SELECT :rid, service_name, name, version, version_spec,
                   package_type, required_by, source
              FROM platform_packages WHERE app = :app
            ON CONFLICT ON CONSTRAINT uq_platform_release_packages_identity
            DO NOTHING
            RETURNING 1
        """), {"rid": release_id, "app": app})).fetchall())

    return {"id": str(release_id), "app": app, "version": version,
            "packages_captured": captured}


def _bump(current: tuple[int, int, int], how: BumpType) -> tuple[int, int, int]:
    major, minor, patch = current
    if how == "major":
        return major + 1, 0, 0
    if how == "minor":
        return major, minor + 1, 0
    return major, minor, patch + 1


async def _active(conn: Any, app: str) -> Any:
    """The open release for one product.

    ORDER BY semver rather than created_at: two rows can only both be open
    through a manual edit, and when that happens the higher version is the one
    the product is actually running.
    """
    return (await conn.execute(text(f"""
        SELECT {RELEASE_COLUMNS} FROM platform_releases r
         WHERE app = :app AND end_date = DATE '9999-12-31'
         ORDER BY major DESC, minor DESC, patch DESC
         LIMIT 1
    """), {"app": app})).mappings().first()

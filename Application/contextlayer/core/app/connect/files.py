"""The local files and folders connector.

Unstructured sources are the half of the estate that structured connectors
cannot reach: the policy PDF, the process note, the spreadsheet somebody
maintains by hand. This connector discovers them as objects the same way the
SQL connector discovers tables, so a document lands in the same plan, gets the
same classification proposals, and is reviewed at the same gate.

Two rules that separate this from a document-loading script:

* **A file that yields no extractable text is a REPORTED FAILURE naming the
  file.** The POC fell back to a latin-1 decode, which turns a scanned PDF into
  a page of mojibake and ingests it as though it were prose — the concept then
  looks real, cites a real filename, and means nothing. Deliberately not ported.

* **Discovery reads structure only.** Filename, size, type, page or row count.
  The text itself is `profile`, a separate elevation — because the contents of
  `redundancy_list_q3.xlsx` are a disclosure and its existence is metadata.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any, Iterable

from .spi import (
    AuthMethod,
    Capabilities,
    Connector,
    DiscoveredObject,
    HealthResult,
    ProfileResult,
    SilentFailure,
    TestResult,
)

#: What this connector will attempt. An extension outside this set is listed as
#: discovered-but-unsupported rather than skipped silently, so a folder of 400
#: files does not quietly become 12.
TEXT_EXTS = {".txt", ".md", ".markdown", ".rst", ".log"}
TABULAR_EXTS = {".csv", ".tsv", ".xlsx", ".xls"}

#: **Derived from the converter, never restated.**
#:
#: This was `{".pdf", ".docx"}` — a second, shorter list than the one
#: `documents.SUPPORTED` actually implements. The consequence was not a
#: degraded read but no read at all: a PPTX, an HTML page or a scanned image
#: was classified `unsupported` at DISCOVERY and never reached the converter
#: that could have handled it. The catalogue said "unsupported" about a file
#: the build could read.
#:
#: Two lists describing one capability is the same defect shape as the two OKF
#: renderers and the two derivation vocabularies. So there is one list, and it
#: belongs to the module that does the work. Tabular and text extensions keep
#: their own classification because they have dedicated profiling paths — a
#: spreadsheet is read for its COLUMNS here, not converted to prose.
#:
#: `documents` is safe to import at module scope: its heavy parsers are loaded
#: lazily inside `convert`, so this costs nothing when no document is read.
from .documents import MAX_BYTES  # noqa: E402,F401
from .documents import SUPPORTED as _CONVERTIBLE  # noqa: E402
from . import tabular  # noqa: E402

DOC_EXTS = _CONVERTIBLE - TEXT_EXTS - TABULAR_EXTS
SUPPORTED = TEXT_EXTS | TABULAR_EXTS | DOC_EXTS

#: Bounded on purpose. A folder handed to a connector is often a mount, and a
#: mount can be a terabyte — discovery must return rather than walk a NAS.
#:
#: `MAX_BYTES` is imported rather than restated for the same reason `DOC_EXTS`
#: is derived: the size the CATALOGUE advertises as readable and the size the
#: CONVERTER will actually attempt must be one number.
MAX_FILES = 2_000


def _fingerprint(path: "Path", size: int) -> str:
    """`size:mtime_ns` as a stable hex digest, or the size alone if stat fails.

    Deliberately cheap. See the call site for why this is not a content digest.
    """
    import hashlib

    try:
        mtime_ns = path.stat().st_mtime_ns
    except OSError:
        mtime_ns = 0
    return hashlib.sha256(f"{size}:{mtime_ns}".encode()).hexdigest()


class FilesConnector(Connector):
    """A directory of documents, read in place."""

    kind = "files"
    version = "1.0.0"

    #: The most objects one discovery will return. Declared on the class rather
    #: than kept as instance state because connectors are SHARED SINGLETONS in
    #: `_REGISTRY` — a per-instance "was I truncated?" flag would be a race
    #: between two tenants discovering at the same moment. The route compares
    #: this against what it got back and says so; see `discovery_cap` on the
    #: base `Connector`.
    discovery_cap = MAX_FILES
    display_name = "Local Files & Folders"
    package_type = "connector"

    def capabilities(self) -> Capabilities:
        return Capabilities(
            # A folder listing gives modification times, so incremental capture
            # by watermark genuinely works.
            incremental=True,
            change_feed=False,
            pushdown=False,
            schema_evolution=True,
            # A file that disappears from a listing IS observable — unlike a
            # deleted database row under watermark polling. Snapshot diff on a
            # directory is cheap and complete, so this is honestly True.
            deletes_detectable=True,
            capture_tier="T5",
        )

    def auth_methods(self) -> list[AuthMethod]:
        return [
            AuthMethod(
                key="filesystem_path",
                label="Local folder path",
                secretless=True,
                fields=[
                    {"name": "root_path", "type": "string", "required": True},
                    {"name": "recursive", "type": "bool", "default": True},
                    {"name": "include_globs", "type": "string", "required": False},
                ],
            )
        ]

    # ------------------------------------------------------------------ #
    def _root(self, config: dict[str, Any]) -> Path | None:
        """The configured folder, or ``None`` when none was given.

        ``None`` rather than ``Path("")``, and the distinction is not stylistic.
        ``Path("")`` is ``Path(".")``, whose ``str()`` is ``"."`` — **truthy** —
        so a guard written as ``if not str(root)`` passes, and the walk then
        starts from the current working directory. A connection saved with a
        misspelled key therefore scanned the server's own install directory,
        virtualenv included, instead of failing.

        The failure was invisible in every way that matters: no error, no empty
        result, just a discovery that ran for a very long time and returned
        thousands of objects nobody asked for.
        """
        raw = str(config.get("root_path") or "").strip()
        if not raw:
            return None
        return Path(raw).expanduser().resolve()

    def test(self, config: dict[str, Any]) -> TestResult:
        """Reachability, and whether we could write — measured, not assumed."""
        root = self._root(config)
        if root is None:
            return TestResult(
                ok=False,
                detail=("No folder path was given. Set `root_path` — an unset root used "
                        "to resolve to the current working directory and scan it."),
            )
        if not root.exists():
            return TestResult(ok=False, detail=f"Path does not exist: {root}")
        if not root.is_dir():
            return TestResult(ok=False, detail=f"Path is not a directory: {root}")
        if not os.access(root, os.R_OK):
            return TestResult(ok=False, detail=f"Permission denied reading: {root}")

        # Read-only is a property of the filesystem, not of our intention. A
        # folder Helix can write to is reported as writable even though nothing
        # ever will — the same standard the SQL connector is held to.
        writable = os.access(root, os.W_OK)

        supported = 0
        unsupported: list[str] = []
        for i, p in enumerate(self._walk(root, config)):
            if i >= 200:
                break
            if p.suffix.lower() in SUPPORTED:
                supported += 1
            else:
                unsupported.append(p.suffix.lower() or "(no extension)")

        detail = f"{supported} readable file(s) found under {root}"
        if unsupported:
            kinds = sorted(set(unsupported))[:6]
            detail += f"; {len(unsupported)} unsupported ({', '.join(kinds)})"

        return TestResult(
            ok=True,
            detail=detail,
            read_only_verified=not writable,
            permitted_operations=["read"] if not writable else ["read", "write"],
        )

    def _walk(self, root: Path, config: dict[str, Any]) -> Iterable[Path]:
        recursive = bool(config.get("recursive", True))
        it = root.rglob("*") if recursive else root.glob("*")
        seen = 0
        for p in it:
            if seen >= MAX_FILES:
                return
            if not p.is_file() or p.name.startswith("."):
                continue
            seen += 1
            yield p

    def discover(self, config: dict[str, Any]) -> list[DiscoveredObject]:
        """Each file becomes one object. **Names and shapes, never contents.**"""
        root = self._root(config)
        if root is None:
            # Never fall through to the process's working directory.
            raise SilentFailure(
                "This connection has no folder path configured. Set `root_path`."
            )
        out: list[DiscoveredObject] = []

        for path in self._walk(root, config):
            ext = path.suffix.lower()
            try:
                size = path.stat().st_size
            except OSError:
                continue

            supported = ext in SUPPORTED

            # ---- A SPREADSHEET THAT IS A TABLE IS DISCOVERED AS ONE -------- #
            #
            # Every tabular file used to be catalogued by its METADATA —
            # filename, extension, size_bytes, relative_path — and routed down
            # the prose path. The conversion there is good: docling keeps each
            # row bound to its headers, so the sheet is citable and a question
            # about it can be answered.
            #
            # What it could never be is QUERIED. `Job_Grade_Matrix_2026.xlsx`
            # holds the minimum salary per grade, and "which employees are paid
            # below the minimum for their grade" is a join between that sheet
            # and `employees` — one the planner could not write, because the
            # sheet was in the catalogue with four metadata columns and none of
            # them was `grade`.
            #
            # SHAPE decides, not the extension. `tabular.sniff` measures: a
            # header row whose cells are all present and distinct, data beneath
            # it, consistent arity, two columns or more. A `.xlsx` of meeting
            # notes fails that and keeps the prose path it has today. See
            # `connect/tabular.py`.
            #
            # AND IT IS ALSO STILL A DOCUMENT. The `continue` that used to sit
            # here made the two paths exclusive: a workbook that sniffed as a
            # table produced tables INSTEAD OF prose, never as well. That is the
            # wrong trade, because the two answer different questions about the
            # same bytes. `Job_Grade_Matrix_2026.xlsx` as a table answers "which
            # employees are paid below the minimum for their grade" -- a join.
            # The same file as a document answers "what does a G6 get" -- a
            # citation. Dropping the prose path also dropped the sheet out of
            # retrieval entirely: a table concept carries a column list as its
            # body and no passages, so nothing in it is quotable.
            #
            # Both objects can coexist. They do not collide on
            # `uq_helix_discovered_objects (org, connection, schema, name)` --
            # the table is named `job_grade_matrix_2026` and the document
            # `Job_Grade_Matrix_2026.xlsx` -- and the two planners already route
            # `table` and `spreadsheet` independently, `spreadsheet` being one of
            # compose's DOCUMENT_KINDS.
            sheet_tables: list[str] = []
            if supported and ext in TABULAR_EXTS and size <= MAX_BYTES:
                sheets = tabular.sniff(path)
                if sheets:
                    out.extend(_table_objects(path, root, size, sheets))
                    sheet_tables = [sh.identifier for sh in sheets]

            kind = (
                "document"
                if ext in DOC_EXTS
                else "spreadsheet"
                if ext in TABULAR_EXTS
                else "text"
                if ext in TEXT_EXTS
                else "unsupported"
            )

            obj = DiscoveredObject(
                object_kind=kind,
                object_name=path.name,
                schema_name=str(path.parent.relative_to(root)) if path.parent != root else None,
            )
            # A file has no columns; its "shape" is its metadata. Modelled as
            # columns so the same classification rules run over documents and
            # tables without a second code path.
            obj.columns = [
                {"name": "filename", "type": "text", "value_sample": path.name},
                {"name": "extension", "type": "text", "value_sample": ext},
                {"name": "size_bytes", "type": "bigint", "value_sample": size},
                {"name": "relative_path", "type": "text",
                 "value_sample": str(path.relative_to(root))},
            ]
            # THE FINGERPRINT THAT MAKES A MODIFIED FILE VISIBLE.
            #
            # A file's "columns" above are its metadata, and their NAMES never
            # change — so the rediscovery diff, which compared name sets, saw a
            # rewritten document as identical to its old self. `capture()`
            # computed exactly this hash and the scheduler never called it, so
            # the one signal that could tell them apart was produced by a method
            # nothing invoked.
            #
            # Size and mtime rather than a content digest: discovery walks the
            # whole folder on every pass, and reading 1,000 files to hash them
            # would turn a catalogue refresh into a full corpus read. A rewrite
            # that preserves both to the nanosecond is not a case worth paying
            # for on every sweep.
            # NAME THE TABLES THIS FILE ALSO PRODUCED. Without it a steward
            # meets `Job_Grade_Matrix_2026.xlsx` and `job_grade_matrix_2026` in
            # the same catalogue with nothing saying they are one file read two
            # ways, and the reasonable conclusion is that one of them is a
            # mistake. Mirrors the `_source_file` marker `_table_objects` writes
            # in the other direction, so the pair is navigable from either side.
            if sheet_tables:
                obj.columns.append({
                    "name": "_also_tables", "type": "text",
                    "value_sample": ", ".join(sheet_tables),
                })
            obj.content_hash = _fingerprint(path, size)
            if not supported:
                # Listed, not hidden. A folder of 400 files quietly becoming 12
                # is how a lake ends up missing the thing somebody asked about.
                obj.columns.append(
                    {"name": "_unsupported", "type": "text",
                     "value_sample": f"{ext or 'no extension'} is not extractable"}
                )
            if size > MAX_BYTES:
                obj.columns.append(
                    {"name": "_oversize", "type": "text",
                     "value_sample": f"{size // 1024 // 1024} MB exceeds the {MAX_BYTES // 1024 // 1024} MB read cap"}
                )
            out.append(obj)

        return out

    def profile(
        self, config: dict[str, Any], *, objects: Iterable[str], sample_limit: int = 20
    ) -> list[ProfileResult]:
        """Extract text. **A separate elevation from discovery.**

        A file that yields nothing readable is reported as a failure NAMING the
        file, never decoded with a lossy fallback and ingested as prose. The
        failure is returned as a row of its own rather than an omission, so a
        steward sees *"this PDF is a scan"* instead of a file that silently
        vanished between discovery and the lake.
        """
        root = self._root(config)
        if root is None:
            # Never fall through to the process's working directory.
            raise SilentFailure(
                "This connection has no folder path configured. Set `root_path`."
            )
        wanted = set(objects)
        paths = list(self._walk(root, config))
        by_name = {p.name: p for p in paths if p.name in wanted}

        out: list[ProfileResult] = []
        # ---- TABULAR SHEETS PROFILE AS TABLES ----------------------------- #
        #
        # One `ProfileResult` per COLUMN, which is what makes the sheet
        # answerable rather than merely queryable. RECONCILE turns these sample
        # values into `frontmatter.column_values`, and that is the line on the
        # planner's catalogue card that stops it inventing a filter: it can read
        # that `grade` holds `G4, G5, G6` and that none of them is the word it
        # was about to write. A queryable table with no profiled values is a
        # table every question misses by one string.
        remaining: set[str] = set()
        for name in wanted:
            if name in by_name:
                remaining.add(name)
                continue
            path, sheet = _locate_table(paths, name)
            if path is None or sheet is None:
                remaining.add(name)
                continue
            rows = tabular.rows(
                path, sheet_name=sheet.sheet_name, limit=tabular.SNIFF_ROWS
            )
            for column in sheet.columns:
                if column["name"].startswith("_"):
                    continue
                values = [r.get(column["name"]) for r in rows]
                present = [v for v in values if str(v).strip() != ""]
                distinct = {str(v) for v in present}
                out.append(ProfileResult(
                    object_name=name,
                    column_name=column["name"],
                    row_count=len(rows),
                    distinct_count=len(distinct),
                    null_fraction=(
                        round(1 - len(present) / len(values), 4) if values else None
                    ),
                    # Bounded, and marked masked like every other data-plane
                    # read: profiling that returns a whole sheet has quietly
                    # become an extraction.
                    sample_values=sorted(distinct)[:sample_limit],
                    masked=True,
                ))
        wanted = remaining

        for name in wanted:
            path = by_name.get(name)
            if path is None:
                out.append(
                    ProfileResult(
                        object_name=name,
                        column_name="_missing",
                        sample_values=["No longer present in the folder."],
                        masked=False,
                    )
                )
                continue

            text, note = _extract(path)
            if not text.strip():
                out.append(
                    ProfileResult(
                        object_name=name,
                        column_name="_extraction_failed",
                        sample_values=[note or "No extractable text."],
                        masked=False,
                    )
                )
                continue

            out.append(
                ProfileResult(
                    object_name=name,
                    column_name="text",
                    row_count=len(text.splitlines()),
                    # The excerpt is BOUNDED and marked masked: profiling is the
                    # data plane, and a profile call that returns a whole policy
                    # document has quietly become an extraction.
                    sample_values=[text[: 400 * sample_limit]],
                    masked=True,
                )
            )
        return out

    def read(self, config: dict[str, Any], spec: dict[str, Any]) -> Iterable[dict[str, Any]]:
        """Full extraction of one file — the ingestion path, not the preview."""
        root = self._root(config)
        if root is None:
            # Never fall through to the process's working directory.
            raise SilentFailure(
                "This connection has no folder path configured. Set `root_path`."
            )
        name = spec.get("object_name")

        # A TABLE OBJECT IS NAMED BY ITS IDENTIFIER, NOT ITS FILENAME.
        #
        # Discovery emits `t_7a__quarterly_revenue` for a tabular sheet, and the
        # walk below matches on `path.name` — so without this branch a caller
        # asking to read a discovered table matched no file, yielded nothing,
        # and got a silent empty rather than an error. A reader that returns
        # zero rows for a table that exists is the worst available outcome: it
        # is indistinguishable from an empty table.
        if name and not Path(str(name)).suffix:
            path, sheet = _locate_table(list(self._walk(root, config)), str(name))
            if path is not None and sheet is not None:
                yield from tabular.rows(
                    path, sheet_name=sheet.sheet_name, limit=tabular.MAX_QUERY_ROWS
                )
                return

        # THE FOLDER, when the caller knows it.
        #
        # This matched on `path.name` alone. Discovery stores each file's folder
        # in `schema_name` precisely because basenames collide — two
        # `policy.pdf` under `hr/` and `finance/` are two different documents —
        # and the read path then threw that away and took whichever the walk
        # yielded first. The wrong document was converted, its passages were
        # written against the right concept, and every citation pointed at text
        # from a file the reader never named. Nothing anywhere raised.
        folder = spec.get("schema_name")

        matches = [p for p in self._walk(root, config) if p.name == name]
        if folder:
            wanted = (root / str(folder) / str(name)).resolve()
            matches = [p for p in matches if p.resolve() == wanted]

        # AMBIGUITY IS AN OUTCOME, NOT A COIN FLIP. A caller that did not supply
        # a folder, against a root holding two files of this name, has asked a
        # question with no answer. Picking one is how the wrong document gets
        # cited; saying so is how it gets fixed.
        if len(matches) > 1:
            yield {
                "object_name": name,
                "path": "",
                "text": "",
                "chars": 0,
                "extraction": "ambiguous",
                "error": (
                    f"{len(matches)} files are named {name!r} under this source "
                    f"({', '.join(sorted(str(p.parent.relative_to(root)) for p in matches))}). "
                    f"Re-run discovery so the read carries the folder."
                ),
            }
            return

        for path in matches:
            text, note = _extract(path)
            # The PATH is always yielded, including when this connector's own
            # extractor found nothing.
            #
            # It used to return early here with an error, which meant a scanned
            # PDF — no text layer, nothing for `pypdf` to find — never reached
            # the stage that could OCR it. Every scanned document in the estate
            # was recorded as an unreadable draft while being perfectly
            # readable. The connector reports what IT could extract; deciding
            # whether that is the last word belongs to the converter.
            yield {
                "object_name": name,
                "path": str(path),
                "text": text,
                "chars": len(text),
                "extraction": note,
                "error": None if text.strip() else (note or "no extractable text layer"),
            }
            return

    def fetch_rows(
        self,
        config: dict[str, Any],
        statement: str,
        *,
        limit: int = 5000,
        params: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Run the validated SELECT over the sheets it names.

        **Why an engine at all.** `dataquery._execute` refuses any connector
        without `fetch_rows` — `CONSUMPTION_NOT_QUERYABLE_SOURCE` — so a
        spreadsheet was catalogued, chunked and citable, and structurally unable
        to answer a question that needed a filter or a join. A folder is not a
        database and cannot be sent SQL, so the SQL is executed HERE, over rows
        this connector reads.

        **SQLite, in memory, built per call and discarded.** No new dependency
        (it is in the standard library), no file on disk, no state surviving the
        call, and no path by which one question's data reaches another's. The
        schema the planner qualified with is `ATTACH`-ed under its own name, so
        `"public"."job_grade_matrix"` resolves natively rather than by rewriting
        the caller's SQL — rewriting a statement after it was validated would
        mean the thing that ran was not the thing that was checked.

        **The statement arrives already constrained.** `gateway.validate_sql`
        has proved it is one SELECT, over catalogued tables and columns only,
        with no CTE, subquery, union, or unsafe function, and with a LIMIT
        attached. This transpiles that PostgreSQL to SQLite rather than
        reinterpreting it, so the dialect change cannot widen what was approved.

        **Writes are impossible, not merely unattempted.** The connection is
        opened on an in-memory database that contains only the rows just loaded,
        and every statement is executed through `sqlite3` with
        `authorizer` denying anything that is not a read. The customer's file is
        opened `read_only=True` and never written under any path.
        """
        import sqlite3  # noqa: PLC0415

        import sqlglot  # noqa: PLC0415
        from sqlglot import exp  # noqa: PLC0415

        root = self._root(config)
        if root is None:
            raise SilentFailure(
                "This connection has no folder path configured. Set `root_path`."
            )

        try:
            parsed = sqlglot.parse_one(statement, read="postgres")
        except Exception as exc:  # noqa: BLE001
            raise SilentFailure(f"The query could not be parsed: {exc}") from exc

        wanted: list[tuple[str | None, str]] = []
        for table in parsed.find_all(exp.Table):
            key = (table.db or None, table.name)
            if key not in wanted:
                wanted.append(key)
        if not wanted:
            raise SilentFailure("The query names no table.")

        paths = list(self._walk(root, config))
        db = sqlite3.connect(":memory:")
        try:
            attached: set[str] = set()
            for schema, name in wanted:
                path, sheet = _locate_table(paths, name)
                if path is None or sheet is None:
                    raise SilentFailure(
                        f"{name!r} is no longer a readable table in this folder. "
                        f"Re-run discovery for this source."
                    )
                rows = tabular.rows(
                    path, sheet_name=sheet.sheet_name,
                    limit=min(int(limit), tabular.MAX_QUERY_ROWS),
                )
                _materialise(db, schema, name, sheet, rows, attached)

            # Only now, once the data is in place: deny everything that is not
            # a read, for the statement itself.
            db.set_authorizer(_read_only_authorizer)
            sql = sqlglot.transpile(statement, read="postgres", write="sqlite")[0]
            cursor = db.execute(sql, params or {})
            columns = [d[0] for d in (cursor.description or [])]
            return [dict(zip(columns, row)) for row in cursor.fetchall()]
        except sqlite3.Error as exc:
            raise SilentFailure(f"The query could not be run over this folder: {exc}") from exc
        finally:
            db.close()

    def capture(self, config: dict[str, Any], cursor: str | None) -> Iterable[dict[str, Any]]:
        """Snapshot diff by content hash — T5.

        A directory listing makes deletions genuinely observable, which is why
        this connector can claim `deletes_detectable` honestly where the
        watermark-polling SQL connector cannot.
        """
        root = self._root(config)
        if root is None:
            # Never fall through to the process's working directory.
            raise SilentFailure(
                "This connection has no folder path configured. Set `root_path`."
            )
        for path in self._walk(root, config):
            try:
                stat = path.stat()
            except OSError:
                continue
            yield {
                "object_name": path.name,
                "content_hash": hashlib.sha256(
                    f"{path}:{stat.st_size}:{stat.st_mtime_ns}".encode()
                ).hexdigest(),
                "modified_at": stat.st_mtime,
            }

    def health(self, config: dict[str, Any]) -> HealthResult:
        root = self._root(config)
        if root is None:
            # Never fall through to the process's working directory.
            raise SilentFailure(
                "This connection has no folder path configured. Set `root_path`."
            )
        return HealthResult(
            reachable=root.exists() and root.is_dir(),
            detail=None if root.exists() else f"{root} is not reachable",
        )

    def generate_grant_script(self, config: dict[str, Any]) -> str:
        root = self._root(config)
        if root is None:
            # Never fall through to the process's working directory.
            raise SilentFailure(
                "This connection has no folder path configured. Set `root_path`."
            )
        return (
            "# Helix reads this folder in place and never writes to it.\n"
            "# Grant read-only access to the account running the platform:\n"
            "#\n"
            f"#   Linux/macOS:  chmod -R a+rX '{root}'\n"
            f"#   Windows:      icacls \"{root}\" /grant \"IIS_IUSRS:(OI)(CI)(RX)\"\n"
            "#\n"
            "# Read-only is the FILESYSTEM's guarantee, not ours. If the platform\n"
            "# account can write here, the connection reports itself as\n"
            "# write-capable however carefully this connector behaves."
        )


#: SQLite type per catalogued type. Deliberately coarse: the declared type is
#: the catalogue's claim, and SQLite's affinity rules do the rest. Getting this
#: wrong in the permissive direction (calling a number text) makes a comparison
#: fail loudly; getting it wrong the other way would make one succeed on a value
#: it should not have accepted.
_SQLITE_TYPE = {
    "bigint": "INTEGER", "integer": "INTEGER", "double precision": "REAL",
    "numeric": "REAL", "boolean": "INTEGER",
}


def _materialise(db, schema: str | None, name: str, sheet, rows, attached: set[str]) -> None:
    """Create and fill one sheet's table inside the in-memory database.

    The schema is `ATTACH`-ed under the name the planner used, so a
    schema-qualified reference resolves without touching the validated SQL.
    """
    import sqlite3  # noqa: PLC0415

    prefix = ""
    if schema:
        if schema not in attached:
            # A schema name reaches `ATTACH` as an identifier, so it is bounded
            # to the same identifier shape everything else here is. Discovery
            # produced it from a folder name; a folder cannot be trusted to be
            # an identifier just because it usually is.
            if not schema.replace("_", "").isalnum():
                raise SilentFailure(f"{schema!r} is not a usable schema name.")
            db.execute(f"ATTACH DATABASE ':memory:' AS \"{schema}\"")
            attached.add(schema)
        prefix = f'"{schema}".'

    columns = [c for c in sheet.columns if not c["name"].startswith("_")]
    ddl = ", ".join(
        f'"{c["name"]}" {_SQLITE_TYPE.get(str(c.get("type") or "").lower(), "TEXT")}'
        for c in columns
    )
    db.execute(f'CREATE TABLE {prefix}"{name}" ({ddl})')

    names = [c["name"] for c in columns]
    placeholders = ", ".join("?" for _ in names)
    db.executemany(
        f'INSERT INTO {prefix}"{name}" VALUES ({placeholders})',
        [tuple(_bind(row.get(n)) for n in names) for row in rows],
    )


def _bind(value: Any) -> Any:
    """One cell, as SQLite can store it. Dates become ISO text, not epochs."""
    import datetime as _dt  # noqa: PLC0415

    if isinstance(value, (_dt.datetime, _dt.date)):
        return value.isoformat()
    if value == "":
        # An empty cell is ABSENT, not the empty string. `WHERE tier IS NULL`
        # and `WHERE tier = ''` are different questions and a reader that
        # conflates them answers the wrong one.
        return None
    return value


def _read_only_authorizer(action: int, *_args) -> int:
    """Deny anything that is not a read, at the engine rather than in a denylist.

    `validate_sql` has already proved this statement is a bounded SELECT, so
    this is defence in depth — the same stance `postgres.fetch_rows` takes with
    `SET TRANSACTION READ ONLY`, where the keyword denylist upstream is only the
    assertion that we never asked for more.

    Allowed: SELECT, reading a column, calling a function, and recursion — the
    four SQLite needs to run any SELECT at all. INSERT, UPDATE, DELETE, ATTACH,
    PRAGMA and every DDL action fall through to DENY by omission, which is the
    right default here: a new SQLite action code should arrive denied.
    """
    import sqlite3  # noqa: PLC0415

    allowed = {
        sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ,
        sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE,
    }
    return sqlite3.SQLITE_OK if action in allowed else sqlite3.SQLITE_DENY


def _table_objects(
    path: Path, root: Path, size: int, sheets: list[Any]
) -> list[DiscoveredObject]:
    """One `DiscoveredObject` per tabular sheet, with its REAL columns.

    **`object_name` is the identifier, not the filename.** `dataquery._resource`
    refuses an object name that is not a plain SQL identifier — correctly, since
    that name reaches generated SQL — and `Job_Grade_Matrix_2026.xlsx` carries
    dots that would have to be quoted or stripped somewhere less careful. The
    file it came from is recorded in a `_source_file` column so the read path
    can find it again without a second naming convention to keep in step, and so
    a steward reading the catalogue can see which file this table is.
    """
    out: list[DiscoveredObject] = []
    for sheet in sheets:
        obj = DiscoveredObject(
            object_kind="table",
            object_name=sheet.identifier,
            schema_name=str(path.parent.relative_to(root)) if path.parent != root else None,
            columns=[dict(c) for c in sheet.columns],
            # A floor, never presented as a count: the sniff stops at
            # `SNIFF_ROWS`, and a sheet that hit the cap has at least this many
            # rows rather than exactly this many.
            row_count_estimate=sheet.row_estimate,
        )
        obj.columns.append({
            "name": "_source_file", "type": "text",
            "value_sample": str(path.relative_to(root)),
        })
        if sheet.sheet_name:
            obj.columns.append({
                "name": "_source_sheet", "type": "text",
                "value_sample": sheet.sheet_name,
            })
        obj.content_hash = _fingerprint(path, size)
        out.append(obj)
    return out


def _locate_table(paths: Iterable[Path], object_name: str):
    """The file and sheet behind a discovered table identifier.

    Resolved by re-deriving the identifier from the files on disk rather than by
    storing a path: a stored path goes stale the moment a folder is reorganised,
    and the identifier is a pure function of the name, so re-deriving it cannot
    drift from what discovery wrote.
    """
    for path in paths:
        if path.suffix.lower() not in TABULAR_EXTS:
            continue
        for sheet in tabular.sniff(path):
            if sheet.identifier == object_name:
                return path, sheet
    return None, None


def _extract(path: Path) -> tuple[str, str]:
    """Text plus a note on how it was obtained, or why it could not be.

    Every branch either returns real text or says plainly what stopped it. There
    is deliberately no encoding fallback: turning bytes into characters that
    were never characters produces confident nonsense.
    """
    ext = path.suffix.lower()
    try:
        if ext in TEXT_EXTS:
            return path.read_text(encoding="utf-8", errors="strict"), ""
        if ext in (".csv", ".tsv"):
            lines = path.read_text(encoding="utf-8", errors="strict").splitlines()[:200]
            return "\n".join(lines), f"first {len(lines)} rows"
        if ext in (".xlsx", ".xls"):
            try:
                import openpyxl

                wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
                parts = []
                for ws in wb.worksheets[:5]:
                    parts.append(f"# {ws.title}")
                    for row in ws.iter_rows(max_row=60, values_only=True):
                        parts.append(" | ".join("" if c is None else str(c) for c in row))
                return "\n".join(parts), "openpyxl, first 5 sheets"
            except ImportError:
                return "", "openpyxl is not installed on this deployment."
        if ext == ".pdf":
            try:
                from pypdf import PdfReader

                reader = PdfReader(str(path))
                text = "\n".join((pg.extract_text() or "") for pg in reader.pages[:60])
                if not text.strip():
                    return "", (
                        "The PDF has no text layer — it is most likely a scan. "
                        "OCR is not performed here."
                    )
                return text, f"pypdf, {min(len(reader.pages), 60)} page(s)"
            except ImportError:
                return "", "pypdf is not installed on this deployment."
        if ext == ".docx":
            try:
                import docx

                d = docx.Document(str(path))
                return "\n".join(p.text for p in d.paragraphs), "python-docx"
            except ImportError:
                return "", "python-docx is not installed on this deployment."
    except UnicodeDecodeError:
        return "", (
            "The file is not valid UTF-8. It was NOT re-decoded with a lossy fallback, "
            "because that produces text that looks like prose and is not."
        )
    except Exception as exc:  # noqa: BLE001
        return "", f"{type(exc).__name__} while reading."

    return "", f"{ext or 'This file type'} is not extractable."

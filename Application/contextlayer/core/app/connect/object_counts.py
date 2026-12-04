"""How many THINGS a set of discovered objects represents.

One number, defined once, because it was defined six times and disagreed with
itself. The blob-shaped connectors group what they find by virtual directory
and emit one ``DiscoveredObject`` per folder, carrying the files in ``columns``.
For a database ``columns`` are fields *of* the object; for these it **is** the
object list. So ``count(*)`` answers "how many folders", which nobody asked --
six files at a container root discovered correctly and were then reported as
"1 object" beside a ``files`` source reporting 8 for 8 files.

Two connectors, one column, two units, and no error anywhere: the count was
accurate and unreadable. That is the failure mode this module exists to stop
recurring, so the rule lives here and every surface imports it rather than
carrying its own copy of a CASE expression.
"""
from __future__ import annotations

# ``prefix``  -> azure_blob, gcs, objectstore, sftp
# ``folder``  -> box, dropbox
#
# Kinds where one row is a CONTAINER of files rather than a thing in its own
# right. Everything else -- table, view, document, spreadsheet, endpoint -- is
# already one row per real object.
CONTAINER_OBJECT_KINDS: tuple[str, ...] = ("prefix", "folder")

_KINDS_SQL = ", ".join(f"'{k}'" for k in CONTAINER_OBJECT_KINDS)

# The same rule as SQL, for the several endpoints that report the number as a
# correlated subquery. Format with the alias of `helix_connections` in scope:
#
#     OBJECT_COUNT_SQL.format(conn="c")
#
# `::int` IS LOAD-BEARING. `count(*)` is a bigint and serialises as a JSON
# number, but SUM() over it returns NUMERIC, which reaches a browser as a
# STRING -- and a KPI tile that adds those gets "0" + "6" + "10" = "0610"
# rather than 16. A right-looking table and a wrong total, with a 200 either
# way.
#
# The `type <> 'notice'` guard matters too: a truncated listing prepends a
# `__TRUNCATED__` pseudo-entry to `columns`, and counting it would inflate the
# total by one on exactly the sources whose count is already suspect.
OBJECT_COUNT_SQL = f"""(
    SELECT COALESCE(SUM(
        CASE WHEN o.object_kind IN ({_KINDS_SQL})
             THEN (SELECT count(*)
                     FROM jsonb_array_elements(COALESCE(o.columns, '[]'::jsonb)) f
                    WHERE COALESCE(f->>'type', '') <> 'notice')
             ELSE 1
        END), 0)::int
      FROM helix_discovered_objects o
     WHERE o.connection_id = {{conn}}.id
       AND o.disappeared_at IS NULL
)"""


# TABULAR vs DOCUMENT, for screens that ask "databases and tables" separately
# from "knowledge files".
#
# The Compose dialog split those two buckets on `connector_kind !== 'files'`,
# which is a guess about the CONNECTOR rather than a fact about what it found.
# It put an Azure Blob container of six policy PDFs under "2 database(s) · 16
# table(s)" and then said "Knowledge files: none connected" directly beneath —
# the same six documents, described twice, one of them wrong. (Its own docstring
# records that exact bug being fixed for the `files` connector and no other.)
#
# The connector cannot answer this; the DISCOVERY can. A source is tabular to
# the extent it found tables and views, and documentary to the extent it found
# anything else. A `files` source that discovers a workbook as both a table and
# a document is genuinely both, and counting it in both places is the honest
# answer rather than a rounding error.
TABULAR_OBJECT_KINDS: tuple[str, ...] = ("table", "view")

_TABULAR_SQL = ", ".join(f"'{k}'" for k in TABULAR_OBJECT_KINDS)

TABULAR_COUNT_SQL = f"""(
    SELECT count(*)::int
      FROM helix_discovered_objects o
     WHERE o.connection_id = {{conn}}.id
       AND o.disappeared_at IS NULL
       AND o.object_kind IN ({_TABULAR_SQL})
)"""

# Everything that is not a table or a view, with containers expanded to the
# files they hold -- so a bucket of six PDFs reports six, not one.
DOCUMENT_COUNT_SQL = f"""(
    SELECT COALESCE(SUM(
        CASE WHEN o.object_kind IN ({_KINDS_SQL})
             THEN (SELECT count(*)
                     FROM jsonb_array_elements(COALESCE(o.columns, '[]'::jsonb)) f
                    WHERE COALESCE(f->>'type', '') <> 'notice')
             ELSE 1
        END), 0)::int
      FROM helix_discovered_objects o
     WHERE o.connection_id = {{conn}}.id
       AND o.disappeared_at IS NULL
       AND o.object_kind NOT IN ({_TABULAR_SQL})
)"""


def item_count(kind: str | None, columns: list | int | None) -> int:
    """How many things one discovered object represents.

    One for an ordinary object; for a container, the number of files inside.
    Accepts ``columns`` either as the raw list or as an already-taken length,
    because the discover response carries the length and an ORM row the list.
    """
    n = columns if isinstance(columns, int) else len(columns or [])
    return n if kind in CONTAINER_OBJECT_KINDS else 1

"""Deleting an object and everything the database says belongs to it.

**Why this is derived from the live schema rather than written out.** A lake has
32 tables referencing it directly and more behind those — concept revisions
under concepts, plan items under plans, messages under threads. A hand-written
list is correct on the day it is written and silently wrong the first time
somebody adds a table: the delete succeeds, orphan rows survive with a
`lake_id` pointing at nothing, and the next aggregate query counts them.

So the closure is read from `information_schema` at call time, which cannot go
stale, and `test_teardown.py` asserts every foreign key into the parent is
reachable from it.

**The FKs deliberately do not cascade** — that is a decision this module works
around rather than one it should change. `ON DELETE CASCADE` on
`helix_concepts.lake_id` would mean any careless statement takes a graph with
it. Making deletion explicit, ordered and refusable is the point; the database
refusing to help is the safety rail, not an obstacle.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: Identifiers are interpolated into SQL because a table name cannot be bound as
#: a parameter. They come from `information_schema`, so they are already the
#: database's own words — but this is asserted rather than assumed, because
#: "it came from the catalogue" is exactly the reasoning that makes the one
#: injection that matters invisible.
_IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")

#: How deep the FK graph is walked. Six is far beyond anything in this schema;
#: the cap exists so a cycle raises instead of recursing forever.
MAX_DEPTH = 6


def _safe(*names: str) -> None:
    for n in names:
        if not _IDENT.match(n):
            raise ValueError(f"refusing to interpolate {n!r} as an SQL identifier")


#: Read from `pg_catalog`, **not** `information_schema`, and the difference is
#: not stylistic.
#:
#: `information_schema.constraint_column_usage` only reports constraints on
#: tables the current role owns, and this platform's tenancy model *requires*
#: the connected role to be a non-owner — the conformance suite asserts it. So
#: the information_schema version of this query returned an empty set under the
#: application role while returning 32 rows under the migration role. The
#: teardown then deleted the parent and nothing else, and the only symptom was
#: a foreign-key violation on a table nobody had been told about.
#:
#: `pg_catalog` is visible regardless of ownership. It also lets the column
#: pairs be correlated by ordinal position, which `information_schema` cannot
#: do — a composite `(org_id, lake_id) → (org_id, id)` foreign key joins as a
#: cross product there and needs filtering by hand to avoid pairing `org_id`
#: with `id`.
_CHILDREN_SQL = """
SELECT c.conrelid::regclass::text AS child, a.attname AS col
  FROM pg_constraint c
  JOIN pg_class parent ON parent.oid = c.confrelid
  JOIN LATERAL unnest(c.conkey)  WITH ORDINALITY AS k(attnum, ord) ON TRUE
  JOIN LATERAL unnest(c.confkey) WITH ORDINALITY AS f(attnum, ord) ON f.ord = k.ord
  JOIN pg_attribute a  ON a.attrelid  = c.conrelid  AND a.attnum  = k.attnum
  JOIN pg_attribute fa ON fa.attrelid = c.confrelid AND fa.attnum = f.attnum
 WHERE c.contype = 'f'
   AND parent.relname = :parent
   AND fa.attname = 'id'
   AND a.attname <> 'org_id'
   AND c.conrelid <> c.confrelid
 GROUP BY 1, 2
 ORDER BY 1
"""


def children_of(scoped: "TenantSession", table: str) -> list[tuple[str, str]]:
    """Every `(child_table, child_column)` holding a foreign key into `table`.

    Self-references are excluded: a table pointing at itself is handled by the
    single DELETE over that table, and recursing into it would loop.
    """
    _safe(table)
    rows = scoped.session.execute(sqltext(_CHILDREN_SQL), {"parent": table}).all()
    return [(r.child, r.col) for r in rows]


def _may(scoped: "TenantSession", table: str, privilege: str) -> bool:
    """Whether the connected role holds `privilege` on `table`.

    Some tables are deliberately out of the application role's reach —
    `helix_connection_credentials` has no DELETE at all, because a credential
    ledger you can erase is not a ledger. A teardown that assumed uniform
    grants died with `InsufficientPrivilege` halfway through, having already
    deleted the tables it reached first.
    """
    _safe(table)
    return bool(
        scoped.session.execute(
            sqltext("SELECT has_table_privilege(current_user, :t, :p)"),
            {"t": table, "p": privilege},
        ).scalar_one()
    )


def count_dependents(
    scoped: "TenantSession", table: str, *, where: str, params: dict[str, Any]
) -> dict[str, int]:
    """What would be destroyed, per table, without destroying anything.

    This is what the refusal shows the operator. "This will delete 1,412 rows"
    tells them nothing; *"84 concepts, 212 edges, 3 products"* tells them
    whether they meant it.
    """
    out: dict[str, int] = {}
    # A table can be reachable by more than one path — `helix_source_bindings`
    # hangs off both the lake and its products. Counting per path reported 15
    # bindings where there were 6, and an inflated consequence figure is a
    # refusal the operator learns to disbelieve.
    seen: set[tuple[str, str]] = set()

    def walk(t: str, clause: str, depth: int) -> None:
        if depth > MAX_DEPTH:
            return
        for child, col in children_of(scoped, t):
            _safe(child, col)
            sub = f"{col} IN (SELECT id FROM {t} WHERE {clause})"
            if (child, sub) in seen:
                continue
            seen.add((child, sub))
            if not _may(scoped, child, "SELECT"):
                # Counted as unknown rather than zero. Reporting "0 rows" for a
                # table we cannot read would understate the consequence on the
                # exact screen an operator uses to decide.
                out.setdefault(f"{child} (unreadable)", 0)
                continue
            n = scoped.session.execute(
                sqltext(f"SELECT count(*) FROM {child} WHERE {sub}"), params
            ).scalar_one()
            if n:
                out[child] = out.get(child, 0) + n
            walk(child, sub, depth + 1)

    walk(table, where, 0)
    return out


def delete_tree(
    scoped: "TenantSession", table: str, *, where: str, params: dict[str, Any]
) -> dict[str, int]:
    """Delete the rows matching `where`, and everything that hangs off them.

    Depth-first: a child's own children go before it, or the FK refuses. Returns
    what was removed, per table, so the caller can put real numbers on the
    ledger entry rather than "deleted".
    """
    removed: dict[str, int] = {}

    def walk(t: str, clause: str, depth: int) -> None:
        if depth > MAX_DEPTH:
            raise RuntimeError(
                f"foreign-key graph deeper than {MAX_DEPTH} below {table} — "
                "refusing to recurse further, which usually means a cycle"
            )
        _safe(t)
        for child, col in children_of(scoped, t):
            _safe(child, col)
            walk(child, f"{col} IN (SELECT id FROM {t} WHERE {clause})", depth + 1)

        if not _may(scoped, t, "DELETE"):
            # Refuse rather than skip. If this table holds rows belonging to
            # what is being torn down, skipping leaves orphans behind a
            # "deleted" that reported success — and the caller has no way to
            # know. If it holds none, the FK will not object and we can move on.
            readable = _may(scoped, t, "SELECT")
            outstanding = (
                scoped.session.execute(
                    sqltext(f"SELECT count(*) FROM {t} WHERE {clause}"), params
                ).scalar_one()
                if readable
                else None
            )
            if outstanding:
                raise PermissionError(
                    f"{outstanding} row(s) in {t} belong to this object and the "
                    f"application role has no DELETE on it. Refusing to report a "
                    f"deletion that would leave them orphaned."
                )
            return

        n = scoped.session.execute(
            sqltext(f"DELETE FROM {t} WHERE {clause}"), params
        ).rowcount
        if n:
            removed[t] = removed.get(t, 0) + n

    walk(table, where, 0)
    return removed

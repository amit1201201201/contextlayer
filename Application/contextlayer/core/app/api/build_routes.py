"""The write surface — creating a connection, a lake and a context product.

The previous build shipped 25 read endpoints and 6 writes, none of which could
create anything. That is the whole reason the product read as hard-coded: it was
a viewer over one seeded fixture, so every screen was necessarily a screen about
the same imaginary lake.

This module is the other half. It carries the create-and-inspect path of the
core flow:

    connector catalogue -> create connection -> test -> discover
      -> create lake -> bind sources -> create product

Two rules hold throughout, and both are the point rather than decoration:

* **Read-only is measured, never asserted.** `test` attempts a write inside a
  transaction it then rolls back, and records what the source actually said. A
  checkbox labelled "read only" that nobody verified is worse than no checkbox,
  because it is believed.
* **Classification proposes here; the BUILD applies it.** Discovery routes
  columns through `app.connect.classify`, whose output lands as a *suggestion*
  on the discovered object. Nothing in THIS module writes a sensitivity onto a
  concept — but `graph/compile_stages.py` seeds every concept's sensitivity from
  that suggestion, so the proposal is enforced from the first build onward.

  That distinction was stated as "it never applies", which read as a governing
  rule of the system rather than a fact about one module, and it was wrong at
  the level anybody cares about. A steward confirms or raises the class in
  Atlas; until they do, the machine's suggestion is live — defaulting to
  `internal`, never `public`, so an unclassified column starts closed. A
  steward's own decision survives later builds: `repository.write_concept` will
  raise a sensitivity and never lower one.
"""
from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel, Field
from sqlalchemy import text as sqltext

from .. import ledger
from .notify import notify
from ..connect import classify
from ..connect.object_counts import (
    DOCUMENT_COUNT_SQL,
    OBJECT_COUNT_SQL,
    TABULAR_COUNT_SQL,
    item_count,
)
from ..db.session import Principal, TenantSession
from ..errors import connector_unknown, key_taken, not_found, workspace_absent
from .deps import CapabilitiesClient, get_capabilities, get_scoped, requires, get_principal

router = APIRouter(prefix="/helix/api/v1", tags=["build"])

log = logging.getLogger("helix.api.build")


# --------------------------------------------------------------------------- #
#  Helpers
# --------------------------------------------------------------------------- #
_KEY_RE = re.compile(r"[^a-z0-9]+")

# The objects-count subquery, with `c` as the helix_connections alias. Built
# once here so the board and the detail page cannot drift apart; the rule
# itself lives in app/connect/object_counts.py.
OBJ_COUNT = OBJECT_COUNT_SQL.format(conn="c")
# The same set, split the way the Compose dialog asks about it: what the
# source found as TABLES, and what it found as FILES.
TABULAR_COUNT = TABULAR_COUNT_SQL.format(conn="c")
DOCUMENT_COUNT = DOCUMENT_COUNT_SQL.format(conn="c")



def _slug(name: str) -> str:
    """A stable key from a display name.

    Keys are how a lake is referenced in a scope path and a git tree, so they
    are derived once at creation and never re-derived from a renamed label.
    """
    return _KEY_RE.sub("_", name.strip().lower()).strip("_")[:60] or "untitled"


def _one(scoped: TenantSession, sql: str, **params: Any):
    return scoped.session.execute(sqltext(sql), params).first()


#: The org's own workspace, when nothing else can name one.
#:
#: Derived rather than random, and the difference matters: the same org always
#: yields the same id, so two environments bootstrapped from the same org agree,
#: and a real control plane can reconcile against a value it can recompute
#: rather than one it has to be told.
_WORKSPACE_NS = uuid.UUID("6f1b6a2e-0d3a-5a9f-9c1e-3b7d5a2f4c88")


def bootstrap_workspace(org_id: uuid.UUID) -> uuid.UUID:
    """The workspace a fresh estate starts in."""
    return uuid.uuid5(_WORKSPACE_NS, f"helix:workspace:{org_id}")


def _resolve_workspace(scoped: TenantSession, explicit: uuid.UUID | None) -> uuid.UUID:
    """The workspace this object is created into.

    **A workspace is a control-plane entity, not a Helix table.** Helix stores
    `workspace_id` as a reference and never owns the record, which is why there
    is no `helix_workspaces` to query — organisations, domains and workspaces
    live behind `/platform/v1` on the control plane.

    Resolved in three steps, most authoritative first:

    1. An explicit value on the request, when the caller holds bindings in more
       than one workspace and has chosen.
    2. The workspace of an object already in the caller's scope. This is the
       ordinary case — a second lake goes beside the first.
    3. **The organisation's workspace, from the control plane** -- the rows
       platform migration 0025 creates, which is where a workspace has always
       belonged.
    4. **Nothing.** There is no fallback: an organisation without a workspace
       is a fault, and this refuses rather than inventing an id the control
       plane has never recorded.

    Step 3 used to be a refusal, on the reasoning that inventing an id creates a
    row the control plane has never heard of. That reasoning is right when a
    control plane exists to be asked, and wrong here: there is none, nothing in
    this product creates a workspace, and the refusal's own remediation —
    *"an administrator creates the first workspace"* — named an action that does
    not exist anywhere. The result was an estate with no lakes and no
    connections that could never acquire either. A first run and a wiped estate
    look identical to this function, and both were bricked.

    So the fallback derives instead of refusing. It is deterministic, so it is
    reproducible and reconcilable; every later object still copies it through
    step 2, so an estate never ends up with two.
    """
    if explicit is not None:
        return explicit

    # 1b. THE CALLER'S OWN WORKSPACE. Step 2 reads the whole organisation (and everything, on a connection that
    # bypasses row-level security), so an HR workspace admin's lake went into whichever workspace's lake came back
    # first -- Default -- where HR cannot see it, and a second try then said "already in use". A binding at or under
    # a workspace names it; an org-wide binding (a super admin) names none and falls through as before.
    scopes = [s for s in (scoped.visible_scopes() or ()) if s]
    if scopes:
        own = _one(
            scoped,
            """
            SELECT id FROM platform_org_units
             WHERE kind = 'workspace' AND status = 'active'
               AND scope_path @> ANY(CAST(:scopes AS ltree[]))
             ORDER BY nlevel(scope_path) DESC, created_at
             LIMIT 1
            """,
            scopes="{" + ",".join(scopes) + "}",
        )
        if own is not None:
            return own.id

    row = _one(
        scoped,
        """
        SELECT workspace_id FROM helix_lakes
        UNION ALL SELECT workspace_id FROM helix_connections
        LIMIT 1
        """,
    )
    if row is not None and row.workspace_id:
        return row.workspace_id

    # 4. THE CONTROL PLANE'S OWN ANSWER, which now exists.
    #
    # Step 3 below derives an id, and the comment above explains why that was
    # better than refusing. It was still a workspace the control plane had never
    # heard of. Platform migration 0025 creates those rows -- reusing the SAME
    # derived id, so nothing in this product had to be rewritten -- and this
    # reads them.
    #
    # A direct SELECT rather than an HTTP call: it is one database, the row is
    # authoritative rather than a projection, and `platform_org_units` carries
    # FORCE ROW LEVEL SECURITY with `org_id = app_current_org()`, so a scoped
    # session sees its own organisation's units and nothing else. Helix READS
    # here and never writes -- the ownership rule is about writes.
    unit = _one(
        scoped,
        """
        SELECT id FROM platform_org_units
         WHERE kind = 'workspace' AND status = 'active'
         ORDER BY (key = 'default') DESC, created_at
         LIMIT 1
        """,
    )
    if unit is not None and unit.id:
        return unit.id

    # 5. NO FALLBACK. The derivation used to live here and is gone.
    #
    # It existed because nothing created workspaces, so inventing an id was
    # better than refusing. Both halves of that are now false: platform
    # migration 0025 backfilled every organisation, and `POST /orgs` creates a
    # default workspace in the same transaction as the organisation itself. An
    # org with no workspace is therefore a real fault, not a first run.
    #
    # It also has to go before the foreign key on `helix_*.workspace_id` can be
    # added: a derived id names a row that does not exist, and the constraint
    # would reject the write -- turning what was a safety net into a crash.
    #
    # Refusing here says which fault it is. The constraint would say
    # "violates foreign key", 40 lines lower, about a column nobody was
    # thinking about.
    # `workspace_absent` already existed, and its remediation -- "an
    # administrator creates the first workspace" -- was the exact line the old
    # comment here called out as naming an action that did not exist anywhere.
    # It exists now: POST /platform/v1/orgs/{org_id}/workspaces. The error was
    # right and the product was missing; reusing it is better than inventing a
    # second way to say the same thing.
    raise workspace_absent()


_KEY_LABEL = {"helix_lakes": "lake", "helix_context_products": "context product", "helix_connections": "connection"}

# The owner's name and their highest Helix role, read from the binding as the lake portfolio reads it.
_OWNER_COLS = """
       COALESCE(own.display_name, ownp.display_name, own.email::text) AS owner,
       (SELECT r.key FROM platform_role_bindings b
          JOIN platform_roles r ON r.id = b.role_id AND r.app = 'helix'
         WHERE b.subject_id = t.owner_user_id AND b.revoked_at IS NULL
           AND (b.valid_to IS NULL OR b.valid_to > now())
         ORDER BY array_position(ARRAY['super_admin','workspace_admin','reviewer','creator','consumer'], r.key::text)
         LIMIT 1) AS role"""
_OWNER_JOINS = """
  LEFT JOIN platform_principals own ON own.id = t.owner_user_id
  LEFT JOIN platform_persons ownp ON ownp.id = own.person_id"""


def _refuse_a_taken_key(scoped: TenantSession, table: str, key: str, name: str) -> None:
    """Refuse a key already in use -- naming who made the existing one, with their role, where and when.

    Keys are unique across the organisation but people only see their own workspaces, so "already in use" alone
    sent an HR admin looking for a lake they could not see. Connections carry no owner; they say where and when.
    """
    owned = table != "helix_connections"
    row = _one(
        scoped,
        f"""
        SELECT t.created_at, w.name AS workspace, w.scope_path::text AS workspace_path,
               {_OWNER_COLS if owned else "NULL AS owner, NULL AS role"}
          FROM {table} t
          LEFT JOIN platform_org_units w ON w.id = t.workspace_id
          {_OWNER_JOINS if owned else ""}
         WHERE t.key = :k
        """,
        k=key,
    )
    if row is None:
        return
    what = _KEY_LABEL[table]
    who = f" by {row.owner}" + (f" ({row.role.replace('_', ' ').title()})" if row.role else "") if row.owner else ""
    where = f" in {row.workspace}" if row.workspace else ""
    when = f" on {row.created_at:%d %b %Y}" if row.created_at else ""
    scopes = [s for s in (scoped.visible_scopes() or ()) if s]
    hidden = bool(scopes and row.workspace_path) and not any(
        row.workspace_path == s or row.workspace_path.startswith(s + ".") for s in scopes)
    raise key_taken(
        message=f'A {what} named "{name}" already exists — created{who}{where}{when}.',
        remediation=("It is in a workspace you cannot see. " if hidden else "")
        + "Choose a different name, or ask its owner or an administrator to rename or delete it.",
        kind=what.replace(" ", "_"), key=key, owner=row.owner, owner_role=row.role, workspace=row.workspace,
        created_at=row.created_at.isoformat() if row.created_at else None,
    )


# --------------------------------------------------------------------------- #
#  Connectors — the registry, never a frontend constant
# --------------------------------------------------------------------------- #
@router.get("/connectors", dependencies=[Depends(get_principal)])
def list_connectors() -> dict[str, Any]:
    # F15 · AUTHENTICATED, THOUGH IT READS NOTHING. This served a static
    # registry with no dependency of any kind, so it answered anyone who
    # could reach the port. Not a data leak -- there is no tenant data here
    # -- but it discloses which connectors a deployment supports, which is
    # free reconnaissance. Only signed-in screens ever ask for it, so
    # requiring a principal costs nothing and closes the disclosure.
    """What this deployment can actually connect to.

    The list is served rather than hardcoded in the UI, so a connector that is
    registered but not installed cannot be offered in a wizard that will then
    fail at the test step.
    """
    from ..connect import registry_entries

    return {"connectors": registry_entries()}


# --------------------------------------------------------------------------- #
#  Connections
# --------------------------------------------------------------------------- #
class ConnectionIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    connector_kind: str
    config: dict[str, Any] = Field(default_factory=dict)
    auth_method: str | None = None
    #: Secret material. Held only long enough to reach the vault seam; never
    #: stored on the connection row and never returned by any endpoint.
    secret: dict[str, Any] | None = None
    usage_scopes: list[str] | None = None
    #: Control-plane workspace. Required only when the caller holds bindings in
    #: more than one and must choose.
    workspace_id: uuid.UUID | None = None


def _paired_with(obj: Any) -> str | None:
    """The sibling object this one was read out of, or produced.

    `_also_tables` is written on the document half of a workbook and
    `_source_file` on each table half, so the pair is navigable from either
    side. Returns the marker's value, or None for an object with no sibling.
    """
    for col in (getattr(obj, "columns", None) or []):
        if col.get("name") in ("_also_tables", "_source_file"):
            value = str(col.get("value_sample") or "").strip()
            if value:
                return value
    return None


@router.post("/connections", status_code=201, dependencies=[Depends(requires("source.manage"))])
def create_connection(
    body: ConnectionIn, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """Register a source. Creation does not imply it works — `:test` decides."""
    from ..connect import get_connector

    try:
        connector = get_connector(body.connector_kind)
    except KeyError:
        raise connector_unknown(requested=body.connector_kind) from None

    ws = _resolve_workspace(scoped, body.workspace_id)
    key = _slug(body.name)

    _refuse_a_taken_key(scoped, "helix_connections", key, body.name)

    _caps = connector.capabilities().as_dict()

    # The secret goes to the vault seam and the row keeps only a reference.
    credential_ref = None
    if body.secret:
        from ..connect import vault

        credential_ref = vault.put(scoped, scope=f"connection:{key}", material=body.secret)

    row = _one(
        scoped,
        """
        INSERT INTO helix_connections
            (org_id, workspace_id, key, name, connector_kind, connector_version,
             auth_method, credential_ref, config, usage_scopes, capabilities,
             capture_tier, status)
        VALUES
            (helix_current_org(), :ws, :key, :name, :kind, :ver,
             :auth, :cref, CAST(:cfg AS jsonb), CAST(:scopes AS jsonb),
             CAST(:caps AS jsonb), :tier, 'draft')
        RETURNING id, key, name, connector_kind, status
        """,
        ws=ws,
        key=key,
        name=body.name,
        kind=body.connector_kind,
        ver=getattr(connector, "version", "1.0.0"),
        auth=body.auth_method,
        cref=credential_ref,
        # Connector calls receive `config` plus vault material, not the
        # connection row's auth_method column.  Carry the non-secret method in
        # config as well so a secretless connector (Azure managed identity in
        # particular) can select its real authentication path at runtime.
        cfg=_json({**body.config, "auth_method": body.auth_method}),
        scopes=_json(body.usage_scopes or []),
        caps=_json(_caps),
        # The TIER CODE (T1..T6), not the human label. The label is for the UI;
        # the column is a controlled vocabulary the schema enforces.
        tier=_caps.get("capture_tier", "T5"),
    )
    scoped.session.commit()

    return {
        "id": str(row.id),
        "key": row.key,
        "name": row.name,
        "connector_kind": row.connector_kind,
        "status": row.status,
        "next": "POST /connections/{id}:test",
    }


@router.post("/connections/{connection_id}:test", dependencies=[Depends(requires("source.manage"))])
def test_connection(
    connection_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """Reach the source and report what it said.

    `read_only_verified` is **measured**: the connector attempts a write inside
    a transaction it rolls back, and records the refusal. A failure names its
    class and carries a copy-ready least-privilege grant script, because "could
    not connect" with no next step is a dead end rather than a diagnosis.
    """
    from ..connect import get_connector, vault

    conn = _one(
        scoped,
        "SELECT id, key, name, connector_kind, config, credential_ref, auth_method "
        "FROM helix_connections WHERE id = :i",
        i=connection_id,
    )
    if conn is None:
        raise not_found(message="No such connection.")

    try:
        connector = get_connector(conn.connector_kind)
    except KeyError:
        raise connector_unknown(requested=conn.connector_kind) from None

    config = dict(conn.config or {})
    if conn.auth_method:
        config.setdefault("auth_method", conn.auth_method)
    if conn.credential_ref:
        config |= vault.get(scoped, conn.credential_ref)

    result = connector.test(config)

    # The test row carries the full refusal envelope, not just a boolean:
    # "could not connect" with no reason_code and no remediation is a dead end
    # rather than a diagnosis, and this row is what the failure ROUTE renders.
    started = _now()
    grant_script = result.grant_script or connector.generate_grant_script(config)
    _one(
        scoped,
        """
        INSERT INTO helix_connection_tests
            (org_id, connection_id, ok, read_only_verified, failure_class,
             failure_detail, reason_code, remediation, grant_script,
             tested_by, started_at, finished_at, trigger)
        VALUES (helix_current_org(), :c, :ok, :ro, :fc,
                :detail, :rc, :rem, :gs,
                :by, :started, now(), 'manual')
        RETURNING id
        """,
        c=connection_id,
        ok=result.ok,
        ro=result.read_only_verified,
        fc=None if result.ok else _failure_class(result.detail),
        detail=result.detail or None,
        rc=None if result.ok else _failure_class(result.detail).upper(),
        rem=None if result.ok else _remediation_for(_failure_class(result.detail), result.detail),
        gs=None if result.ok else grant_script,
        by=scoped.principal.user_id,
        started=started,
    )
    if result.ok:
        scoped.session.execute(
            sqltext(
                "UPDATE helix_connections SET status = 'active', activated_at = now(), "
                "read_only_verified = :ro WHERE id = :i"
            ),
            {"i": connection_id, "ro": getattr(result, "read_only_verified", False)},
        )
    scoped.session.commit()

    return {
        "ok": result.ok,
        "read_only_verified": result.read_only_verified,
        "permitted_operations": result.permitted_operations,
        "detail": result.detail,
        "failure_class": None if result.ok else _failure_class(result.detail),
        "remediation": None if result.ok else _remediation_for(_failure_class(result.detail), result.detail),
        # The grant script rides on a FAILURE so the fix is one copy away.
        "grant_script": None if result.ok else grant_script,
    }


class CaptureDeclarationIn(BaseModel):
    """A steward's row-capture decision for one discovered entity."""

    mode: str = Field(min_length=1, max_length=16)
    cursor_column: str | None = None
    key_column: str | None = None


@router.get("/connections/{connection_id}/objects/{object_id}/capture",
            dependencies=[Depends(requires("source.manage"))], tags=["pulse"])
def capture_options(
    connection_id: uuid.UUID, object_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """What this entity's rows could be captured by, and what is declared.

    The candidates are a proposal from discovery. Nothing polls until a mode is
    declared, because the failure mode of a wrong cursor is silence rather than
    an error — rows change, the poll returns nothing, and freshness still reads
    as current.
    """
    row = _one(
        scoped,
        "SELECT object_name, schema_name, capture_mode, cursor_column, "
        "       key_column, cursor_candidates, capture_declared_at "
        "  FROM helix_discovered_objects "
        " WHERE id = :o AND connection_id = :c",
        o=object_id, c=connection_id,
    )
    if row is None:
        raise not_found(message="No such discovered object on this connection.")

    return {
        "object": row.object_name,
        "schema": row.schema_name,
        "declared": {
            "mode": row.capture_mode,
            "cursor_column": row.cursor_column,
            "key_column": row.key_column,
            "declared_at": row.capture_declared_at.isoformat()
            if row.capture_declared_at else None,
            "detects_deletes": row.capture_mode == "snapshot",
        },
        "candidates": row.cursor_candidates or {},
        "modes": {
            "none": "Rows are not captured. The default.",
            "watermark": ("Poll a monotonic column. Sees inserts and updates. "
                          "Cannot see deletes — the row is gone, so no cursor "
                          "value moves."),
            "snapshot": ("Enumerate the key set and diff it. Detects deletes. "
                         "Costs a full read, so it suits small entities."),
        },
    }


@router.put("/connections/{connection_id}/objects/{object_id}/capture",
            dependencies=[Depends(requires("source.manage"))], tags=["pulse"])
def declare_capture(
    connection_id: uuid.UUID, object_id: uuid.UUID,
    body: CaptureDeclarationIn,
    principal: Principal = Depends(get_principal),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Declare how this entity's rows are captured. **A human decision.**

    Discovery proposes; a steward disposes. The database refuses a declaration
    that would poll nothing — `watermark` without a cursor column, `snapshot`
    without a key — so a half-made choice cannot be stored and then silently do
    no work.
    """
    from ..pulse import rowcapture  # noqa: PLC0415

    out = rowcapture.declare(
        scoped, object_id=object_id, mode=body.mode,
        cursor_column=body.cursor_column, key_column=body.key_column,
        declared_by=principal.user_id,
    )
    scoped.session.commit()
    return out


@router.post("/connections/{connection_id}:discover", dependencies=[Depends(requires("source.manage"))])
def discover_connection(
    connection_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Read the source's STRUCTURE — not its rows.

    Discovery is control-plane: names, types and keys. Row counts and sampled
    values are `profile`, a separate call requiring the same elevation as
    reading a concept, because *a table named `layoff_candidates_2026` is a
    disclosure with zero rows attached*.

    Zero objects is reported as a **silent-failure warning**, never as
    "connected successfully" — an empty discovery almost always means missing
    metadata grants rather than an empty database.
    """
    from ..connect import get_connector, spi, vault

    conn = _one(
        scoped,
        "SELECT id, key, name, connector_kind, config, credential_ref, auth_method "
        "FROM helix_connections WHERE id = :i",
        i=connection_id,
    )
    if conn is None:
        raise not_found(message="No such connection.")

    try:
        connector = get_connector(conn.connector_kind)
    except KeyError:
        raise connector_unknown(requested=conn.connector_kind) from None

    config = dict(conn.config or {})
    if conn.auth_method:
        config.setdefault("auth_method", conn.auth_method)
    if conn.credential_ref:
        config |= vault.get(scoped, conn.credential_ref)

    objects = connector.discover(config)

    warning: str | None = None
    try:
        spi.check_discovery_result(objects, source_name=conn.name)
    except spi.SilentFailure as exc:
        warning = str(exc)

    # A BOUNDED discovery must say it was bounded. `files` stops at 2,000
    # objects and returned silently, so file 2,001 onward was not
    # missing-and-reported — it was simply absent, from a catalogue that looked
    # complete. Reported as a warning rather than an error because a truncated
    # catalogue is still a usable one; what it must not be is a quiet one.
    cap = getattr(connector, "discovery_cap", None)
    if cap and len(objects) >= cap:
        truncated = (
            f"Discovery reached the {cap:,}-object limit. Narrow the source or "
            f"split it across connections."
        )
        warning = f"{warning} {truncated}" if warning else truncated

    # Classification is tenant-owned and PROPOSES. The rules carry no domain
    # vocabulary of their own — a shipped default domain list would be exactly
    # the hardcoding this engine exists to remove.
    # Pass the connection's own scope: a caller supplying none gets org-wide
    # rules ONLY, which is the fail-safe reading — applying a workspace's naming
    # convention to an object whose position is unknown is exactly the
    # cross-scope bleed the predicate exists to stop, and RLS will not catch it
    # because both rows belong to the same tenant.
    # A connection belongs to a WORKSPACE, not to a lake -- one source can feed
    # several lakes. The change event routes to the lake that actually derived
    # meaning from this connection, which is the lake holding a sub-ontology for
    # it. Where no lake has read this source yet there is nothing to re-derive,
    # so no event is raised: a queue entry with nothing downstream of it is
    # noise that makes the real ones harder to see.
    lakes_for_events = [
        r.lake_id for r in scoped.session.execute(
            sqltext("SELECT DISTINCT lake_id FROM helix_sub_ontologies "
                    " WHERE connection_id = :c AND lake_id IS NOT NULL"),
            {"c": connection_id},
        ).all()
    ]

    # A new tenant has no classification-rule import screen yet. Without this
    # bootstrap, every discovery evaluates zero rules and writes NULL plus an
    # empty explanation back to every object — rerunning can never repair it.
    # Generic signals remain proposals; a steward still confirms meaning.
    # Use the principal carried by the tenant session. Pulse invokes this route
    # function directly for scheduled rediscovery, where FastAPI does not
    # resolve dependency defaults; `principal=Depends(...)` would therefore be
    # a Depends object rather than an actor.
    classify.ensure_default_ruleset(scoped, created_by=scoped.principal.user_id)
    rules = classify.load_rules(scoped, scope_path=(scoped.principal.scope_paths or (None,))[0])
    names = [o.object_name for o in objects]
    prefixes = classify.configured_prefixes(rules) or classify.infer_prefixes(names)

    # What we knew BEFORE this discovery, so a structural change can be
    # detected rather than silently overwritten. Read first, because the upsert
    # below is what destroys the evidence.
    #
    # This closes a real gap: Pulse's whole gated-derivation machinery keys off
    # `helix_change_events`, and nothing on the discovery path ever emitted one.
    # A column appearing in a source therefore updated the catalogue and raised
    # NOTHING -- no drift event, no review item, no gate. The rule this platform
    # states is "data flows; meaning waits for a human", and a schema change is
    # meaning-level. It was flowing.
    # THE SNAPSHOT, WITH EVERYTHING THE COMPARISON NEEDS.
    #
    # This used to read only the column NAMES, which is why a column whose TYPE
    # changed, an object that had been REMOVED, and a file whose CONTENT changed
    # were all invisible. `columns` and `content_hash` come back whole and
    # `spi.diff_schema` does the comparing — one implementation, not two.
    previous = [
        {"object_name": r.object_name, "schema_name": r.schema_name,
         "columns": r.columns or [], "content_hash": r.content_hash,
         "object_kind": r.object_kind}
        for r in scoped.session.execute(
            sqltext("SELECT schema_name, object_name, object_kind, columns, "
                    "       content_hash "
                    "  FROM helix_discovered_objects "
                    " WHERE connection_id = :c AND disappeared_at IS NULL"),
            {"c": connection_id},
        ).all()
    ]

    from ..connect.spi import diff_schema  # noqa: PLC0415
    from ..pulse import rowcapture  # noqa: PLC0415

    #: `object_removed` and `content_changed` are what the old inline diff could
    #: not produce at all. `_DRIFT_OPS` maps the helper's vocabulary onto the
    #: `op` a change event carries.
    changes = diff_schema(previous, objects)
    drift: list[dict[str, Any]] = [
        {
            "entity": c["object_name"],
            "change": c["change_kind"],
            # THE CHANGE KIND GOES INSIDE `detail` TOO.
            #
            # `risk.classify` reads `detail["change"]`, while this only ever put
            # the kind in `op`. So every event classified as though nothing
            # structural had happened, and `object_added` in particular never
            # reached the branch that would have gated it. The event looked
            # right in the Pulse tab and was inert in the planner.
            "detail": {
                **(c.get("detail") or {}),
                "change": c["change_kind"],
                "breaking": c.get("breaking", False),
                # Object name alone is not an identity in PostgreSQL or in a
                # recursive document folder. Pulse must refresh the exact
                # object that discovery diffed.
                "schema_name": c.get("schema_name"),
                "object_kind": c.get("object_kind"),
            },
        }
        for c in changes
    ]

    stored: list[dict[str, Any]] = []
    for obj in objects:
        # Structure only. `samples` stays empty because sampled VALUES are data
        # plane and discovery is control plane — profiling them is a separate
        # call at a separate elevation.
        proposal = classify.classify_object(
            columns=obj.columns or [],
            rules=rules,
            object_name=obj.object_name,
            schema_name=getattr(obj, "schema_name", None),
        )

        row = _one(
            scoped,
            """
            INSERT INTO helix_discovered_objects
                (org_id, connection_id, object_kind, schema_name, object_name,
                 columns, declared_foreign_keys, content_hash,
                 cursor_candidates, first_seen_at, last_seen_at)
            VALUES
                (helix_current_org(), :c, :kind, :schema, :name,
                 CAST(:cols AS jsonb), CAST(:fks AS jsonb), :chash,
                 CAST(:cands AS jsonb), now(), now())
            -- Re-discovery is CONSTANTLY re-run: on a schedule, after a drift
            -- alert, and whenever a steward re-tests. It must be idempotent, and
            -- `first_seen_at` must survive so "when did this table appear?" stays
            -- answerable. A vanished object is revived rather than duplicated.
            ON CONFLICT ON CONSTRAINT uq_helix_discovered_objects
            DO UPDATE SET last_seen_at = now(),
                          object_kind = EXCLUDED.object_kind,
                          columns = EXCLUDED.columns,
                          declared_foreign_keys = EXCLUDED.declared_foreign_keys,
                          content_hash = EXCLUDED.content_hash,
                          -- Candidates refresh with the shape; the steward's
                          -- DECLARATION (capture_mode/cursor_column) is
                          -- deliberately absent, so a rediscovery cannot undo a
                          -- human decision.
                          cursor_candidates = EXCLUDED.cursor_candidates,
                          disappeared_at = NULL
            RETURNING id
            """,
            c=connection_id,
            kind=obj.object_kind,
            schema=getattr(obj, "schema_name", None),
            name=obj.object_name,
            cols=_json(obj.columns or []),
            fks=_json(getattr(obj, "declared_foreign_keys", []) or []),
            chash=getattr(obj, "content_hash", None),
            cands=_json(rowcapture.infer_candidates(
                obj.columns or [], getattr(obj, "declared_foreign_keys", []) or [])),
        )

        # The proposal is attached through the classification module's own
        # writer, which touches exactly two columns and nothing else. Writing
        # the suggestion inline here would put a second author on the waiting
        # room and let the two drift.
        classify.record_proposal(scoped, discovered_object_id=row.id, proposal=proposal)

        stored.append(
            {
                "id": str(row.id),
                "kind": obj.object_kind,
                "schema": getattr(obj, "schema_name", None),
                "name": obj.object_name,
                "title": classify.title_for(obj.object_name, prefixes=prefixes),
                "columns": len(obj.columns or []),
                # THE OTHER HALF OF THE SAME FILE.
                #
                # A workbook that sniffs as a table is discovered TWICE on
                # purpose — once queryable, once readable — and without saying
                # so the catalogue shows 8 rows for 6 files and the honest
                # reading is "something duplicated them". The connector already
                # writes the markers; they just never reached the screen.
                "paired_with": _paired_with(obj),
                "suggested_sensitivity": proposal.sensitivity,
                "confidence": proposal.confidence,
                "evidence": proposal.evidence[:6],
                "rules_evaluated": proposal.rules_evaluated,
            }
        )

    # TOMBSTONE WHAT IS GONE.
    #
    # `disappeared_at` existed on the row and nothing ever set it on this path,
    # so a dropped table and a deleted document stayed in the catalogue forever
    # — still selectable as a product source, still counted in coverage, still
    # implying evidence that no longer exists. The revival case is already
    # handled: the upsert above clears `disappeared_at` when an object returns.
    seen_keys = {(getattr(o, "schema_name", None) or "", o.object_name)
                 for o in objects}
    vanished = [p for p in previous
                if (p["schema_name"] or "", p["object_name"]) not in seen_keys]
    if vanished:
        # Keys joined on a unit separator rather than a row-constructor against
        # a 2-D array: PostgreSQL has no `(a, b) = ANY(text[][])` operator, and
        # a nested array reaches psycopg as a malformed literal.  cannot
        # occur in an identifier, so the join is unambiguous.
        scoped.session.execute(
            sqltext(
                "UPDATE helix_discovered_objects SET disappeared_at = now() "
                " WHERE connection_id = :c AND disappeared_at IS NULL "
                "   AND COALESCE(schema_name, '') || '' || object_name "
                "       = ANY(:keys)"
            ),
            {"c": connection_id,
             "keys": [f"{p['schema_name'] or ''}{p['object_name']}"
                      for p in vanished]},
        )

    # Emitted BEFORE the commit, in the same transaction as the catalogue
    # update: a change event that survives while the row it describes rolls
    # back is worse than no event at all. `schema_change` is in MEANING_LEVEL,
    # so Pulse queues the derivation as `gated` and opens a review item rather
    # than running it -- data flows, meaning waits for a human.
    raised = 0
    if drift and lakes_for_events:
        from ..pulse.events import ChangeEvent, emit  # noqa: PLC0415

        raised = emit(scoped, [
            ChangeEvent(
                connection_id=connection_id,
                lake_id=lake_id,
                kind="schema_change",
                entity=d["entity"],
                op=d["change"],
                # Snapshot diff: it needs no change signal from the source at
                # all, which is why it works against every connector we have.
                capture_tier="T5",
                detail=d["detail"],
            )
            for lake_id in lakes_for_events
            for d in drift
        ])

    scoped.session.commit()

    return {
        "discovered": len(stored),
        # WHAT THE READER WOULD COUNT. `discovered` is the number of catalogue
        # rows and stays as it is -- callers and tests depend on it. `items` is
        # the same set counted the way the person who just connected a bucket
        # counts it, so the wizard's badge can agree with the Objects column on
        # the connections board instead of saying 1 where that says 6.
        "items": sum(item_count(o["kind"], o["columns"]) for o in stored),
        "objects": stored,
        "inferred_prefixes": prefixes,
        "warning": warning,
        "schema_drift": drift,
        "drift_events_raised": raised,
        # THE NOTE SAYS WHAT ACTUALLY HAPPENS.
        #
        # It used to end "Nothing has been written to a concept", and that was
        # false in the direction that matters: the build seeds each concept's
        # `sensitivity` from this suggestion (`compile_stages.py` does it at
        # three separate writes). A reader who believed the note would think a
        # steward had classified every concept they saw.
        #
        # The BEHAVIOUR is the right one and is deliberately not being changed.
        # Ignoring the suggestion would mean a column the rules flagged as `pii`
        # arriving at the graph as `internal` — under-classified by default,
        # which is the failure that actually costs something. Seeding from it
        # fails safe in both directions: a flagged column starts restricted, and
        # an unflagged one starts `internal` rather than `public`.
        #
        # So the fix is to stop the note from promising a stricter thing than
        # the system does, and to say where the human decision really sits.
        "note": (
            "Sensitivity suggestions are enforced until a steward confirms or "
            "changes them in Atlas."
        ),
        "drift_note": (
            "A structural change is MEANING-level: it lands on the change queue "
            "and Pulse gates the derivation behind a human. The catalogue row "
            "updates either way -- what waits is the meaning, not the metadata."
            if drift else
            "No structural change since the last discovery."
        ),
    }


# --------------------------------------------------------------------------- #
#  Lakes
# --------------------------------------------------------------------------- #
class LakeIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    description: str | None = None
    domain_tags: list[str] = Field(default_factory=list)
    workspace_id: uuid.UUID | None = None


@router.post("/lakes", status_code=201, dependencies=[Depends(requires("compile.run"))])
def create_lake(body: LakeIn, scoped: TenantSession = Depends(get_scoped)) -> dict[str, Any]:
    """Create a Context Lake — a project container, not an environment.

    A Lake has no stages. It is continuously curated and always current; the
    *products* built inside it are what compile, version and promote.
    """
    ws = _resolve_workspace(scoped, body.workspace_id)
    key = _slug(body.name)

    _refuse_a_taken_key(scoped, "helix_lakes", key, body.name)

    # THE LAKE HANGS OFF ITS WORKSPACE, not off the caller's binding.
    #
    # This used the caller's own scope prefix, on the reasoning that the binding
    # says where they may create. True, and it is the wrong parent: the binding
    # is usually at ORG level, so a lake in the `default` workspace was given
    # `org.pwc.finance` -- a path with no `default` in it. The workspace the
    # lake actually belongs to was invisible in its own scope path, two lakes in
    # different workspaces could produce the same path, and `org.pwc.finance`
    # named a node no table owned.
    #
    # The workspace is a real `platform_org_units` row now (platform migration
    # 0025/0026), so its path is the lineage to descend from. Enforcement is
    # unchanged: ltree ancestry means an org-scoped binding still covers
    # everything beneath it.
    #
    # Falls back to the caller's prefix when the workspace has no row yet --
    # the same one-release window the derived workspace id keeps.
    unit_path = _one(
        scoped,
        "SELECT scope_path::text AS scope_path FROM platform_org_units "
        " WHERE id = :ws",
        ws=ws,
    )
    parent = (unit_path.scope_path if unit_path is not None and unit_path.scope_path
              else (scoped.principal.scope_paths or ("org",))[0])
    row = _one(
        scoped,
        """
        INSERT INTO helix_lakes
            (org_id, workspace_id, key, name, description, scope_path,
             domain_tags, status, owner_user_id)
        VALUES (helix_current_org(), :ws, :key, :name, :desc,
                CAST(:scope AS ltree), CAST(:tags AS jsonb), 'active', :owner)
        RETURNING id, key, name, description, status, scope_path::text AS scope_path
        """,
        ws=ws,
        key=key,
        name=body.name,
        desc=body.description,
        scope=f"{parent}.{key}",
        tags=_json(body.domain_tags),
        # Same omission as products: the column was there and nothing wrote it.
        owner=scoped.principal.user_id,
    )

    # THE BELL. Addressed to the person who made it: this is a confirmation,
    # not a request, and it is the same shape AgentCore uses for "Agent X
    # approved successfully". Best effort — `notify` never raises, because the
    # lake exists whether or not anybody is told.
    notify(scoped, recipient=scoped.principal.user_id, kind="lake.created",
           subject_type="lake", subject_id=row.id,
           title=f'Lake "{row.name}" created.', link=f"/lakes/{row.id}")

    # THE ORG'S TYPE REGISTRY, seeded on its first lake.
    #
    # Nothing in the application ever wrote a node or edge type — the only
    # seeder was `scripts/seed_lake.py`, which hardcodes the demo org id. So an
    # org created through the product had EMPTY registries, and its first
    # compile failed on a foreign key the moment it tried to write anything.
    #
    # Here, because a lake is the first Helix object an org makes and every
    # later write needs the types. Idempotent, so a second lake costs one
    # indexed lookup per type and changes nothing.
    from ..graph.registry_seed import ensure_registry  # noqa: PLC0415

    seeded = ensure_registry(scoped)
    if seeded["node_types"] or seeded["edge_types"]:
        log.info("seeded the type registry for a new org: %s", seeded)

    scoped.session.commit()

    return {
        "id": str(row.id),
        "key": row.key,
        "name": row.name,
        "description": row.description,
        "status": row.status,
        "scope_path": row.scope_path,
    }


# --------------------------------------------------------------------------- #
#  Context products
# --------------------------------------------------------------------------- #
class ProductIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    description: str | None = None
    #: Which of the lake's concepts this product exposes. Empty means "all",
    #: which is a legitimate starting point for a first product.
    concept_selector: dict[str, Any] = Field(default_factory=dict)
    #: True when this product compiles meaning of its own, overlaying the
    #: lake-shared layer rather than inheriting it wholesale.
    owns_meaning_layer: bool = False


@router.post("/lakes/{lake_id}/products", status_code=201, dependencies=[Depends(requires("compile.run"))])
def create_product(
    lake_id: uuid.UUID, body: ProductIn, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """Create a Context Product inside a Lake — the curated, servable slice.

    **A product begins with no version at all.** `helix_product_versions` only
    admits `test` and `prod`, because a version starts life as a frozen Test
    candidate; Dev is the Lake itself. So "this product in Dev" is the lake's
    live meaning plus this product's selector, recorded on the product row as
    a dev manifest — never as a version row with a third stage.
    """
    lake = _one(
        scoped,
        "SELECT id, workspace_id, name FROM helix_lakes WHERE id = :l AND org_id = helix_current_org()",
        l=lake_id,
    )
    if lake is None:
        raise not_found(message="No such lake.")

    key = _slug(body.name)
    _refuse_a_taken_key(scoped, "helix_context_products", key, body.name)

    row = _one(
        scoped,
        """
        INSERT INTO helix_context_products
            (org_id, lake_id, workspace_id, key, name, description,
             concept_selector, owns_meaning_layer, listing_state, owner_user_id)
        VALUES (helix_current_org(), :l, :ws, :key, :name, :desc,
                CAST(:sel AS jsonb), :owns, 'draft', :owner)
        RETURNING id, key, name, description, listing_state, owns_meaning_layer
        """,
        l=lake_id,
        ws=lake.workspace_id,
        key=key,
        name=body.name,
        desc=body.description,
        sel=_json(body.concept_selector),
        owns=body.owns_meaning_layer,
        # WHO MADE IT. The column existed and neither create path ever wrote
        # it, so every product in the database was ownerless -- which is why
        # "only the owner may edit this" could not be enforced: there was
        # nothing to compare against, and My Work counted 41 assets with no
        # accountable human. It is settable afterwards by PATCH, so a handover
        # is still an ordinary edit rather than a migration.
        owner=scoped.principal.user_id,
    )
    notify(scoped, recipient=scoped.principal.user_id, kind="product.created",
           subject_type="product", subject_id=row.id,
           title=f'Context product "{row.name}" created in {lake.name}.',
           link=f"/products/{row.id}")
    scoped.session.commit()

    return {
        "id": str(row.id),
        "key": row.key,
        "name": row.name,
        "description": row.description,
        "listing_state": row.listing_state,
        "owns_meaning_layer": row.owns_meaning_layer,
        "lake": {"id": str(lake.id), "name": lake.name},
        "stage": "dev",
        "note": (
            "Dev is the Lake itself — this product has no frozen version yet. "
            "A version is cut at the Dev→Test freeze."
        ),
    }


def _now():
    from datetime import datetime, timezone

    return datetime.now(timezone.utc)


#: Classify a connection failure into the schema's own vocabulary
#: (``FAILURE_CLASSES``: network · auth · permission · tls · quota · timeout ·
#: unknown). Every class names a DIFFERENT fix — an auth failure and a
#: permission failure look identical in a red toast and need opposite
#: responses, which is the whole reason the failure gets a route of its own
#: rather than a dismissible notification.
def _failure_class(detail: str) -> str:
    d = (detail or "").lower()
    if "password" in d or "authentication failed" in d or "role" in d and "does not exist" in d:
        return "auth"
    if "permission denied" in d or "must be owner" in d or "privilege" in d:
        return "permission"
    if "ssl" in d or "certificate" in d or "tls" in d:
        return "tls"
    if "timeout" in d or "timed out" in d:
        return "timeout"
    if "too many" in d or "quota" in d or "connection limit" in d:
        return "quota"
    if (
        "could not translate host" in d
        or "name or service not known" in d
        or "connection refused" in d
        or "connection failed" in d
        or "unsupported startup parameter" in d
    ):
        return "network"
    return "unknown"


def _remediation_for(failure_class: str, detail: str = "") -> str:
    if "unsupported startup parameter" in (detail or "").lower():
        return (
            "This server is behind a connection pooler that rejects startup "
            "parameters. Connect to the direct (non-pooled) endpoint, or remove "
            "options from the URL."
        )
    return {
        "auth": "Check the username and password. The credential is stored write-only, so re-enter it rather than trying to read it back.",
        "permission": "Run the least-privilege grant script below as a database owner, then test again.",
        "network": "The server could not be reached. Check the host, the port, and whether this deployment's egress addresses are allow-listed.",
        "timeout": "The source did not answer in time. Check firewall rules and whether the server is under load.",
        "tls": "The TLS handshake failed. Confirm the sslmode this source requires.",
        "quota": "The server refused a new connection because a limit was reached. Retry, or raise the connection limit for this user.",
        "unknown": "The source refused the connection without a recognised reason. The detail line carries exactly what it said.",
    }.get(failure_class, "See the detail line for what the source reported.")


def _json(value: Any) -> str:
    import json

    return json.dumps(value)


def _sync_status(
    *, connector_kind: str | None, capture_tier: str | None, config: dict | None,
    last_synced_at: datetime | None,
) -> dict[str, Any]:
    """`sync_interval_seconds` / `last_synced_at` / `next_sync_due_at` — the
    schedule facts both the connection detail page and the connections board
    show next to the Sync frequency control. Computed here once so the two
    pages can never quote a different next-sync time for the same connection
    than `pulse/schedule.py::due` actually uses to decide who is overdue.
    """
    from ..pulse import schedule  # noqa: PLC0415

    interval = schedule.effective_interval_seconds(
        connector_kind=connector_kind, capture_tier=capture_tier, config=config
    )
    next_due = (
        last_synced_at + timedelta(seconds=interval) if last_synced_at is not None else None
    )
    return {
        "sync_interval_seconds": interval,
        "last_synced_at": last_synced_at.isoformat() if last_synced_at else None,
        "next_sync_due_at": next_due.isoformat() if next_due else None,
    }


# --------------------------------------------------------------------------- #
#  Reads the Catalogue renders from
# --------------------------------------------------------------------------- #
@router.get("/connections", tags=["build"])
def list_connections(
    status: str | None = None,
    connector_kind: str | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Every bound source, with its LAST TEST beside it.

    The test result rides on the row rather than sitting a click away, because
    the two questions an operator opens this board to ask — *is it reachable*
    and *is it genuinely read-only* — are both answers from the last test, and
    a board that makes you open each row to find out is a list, not a board.
    """
    clauses, params = ["1=1"], {}
    if status:
        clauses.append("c.status = :st")
        params["st"] = status
    if connector_kind:
        clauses.append("c.connector_kind = :ck")
        params["ck"] = connector_kind

    rows = scoped.session.execute(
        sqltext(
            f"""
            SELECT c.id, c.key, c.name, c.connector_kind, c.connector_version,
                   c.status, c.capture_tier, c.read_only_verified, c.auth_method,
                   c.capabilities, c.config, c.created_at, c.activated_at, c.paused_at,
                   c.paused_reason, c.credential_ref IS NOT NULL AS has_credential,
                   -- One rule, one definition: app/connect/object_counts.
                   -- A bucket is one catalogue row holding its files, so
                   -- counting rows reports folders, not objects.
                   {OBJ_COUNT} AS objects,
                   {TABULAR_COUNT} AS tabular_objects,
                   {DOCUMENT_COUNT} AS document_objects,
                   t.ok            AS last_test_ok,
                   t.read_only_verified AS last_test_read_only,
                   t.failure_class AS last_test_failure_class,
                   t.remediation   AS last_test_remediation,
                   t.finished_at   AS last_tested_at,
                   w.last_captured_at AS last_synced_at
            FROM helix_connections c
            LEFT JOIN LATERAL (
                SELECT ok, read_only_verified, failure_class, remediation, finished_at
                FROM helix_connection_tests
                WHERE connection_id = c.id
                ORDER BY created_at DESC LIMIT 1
            ) t ON TRUE
            -- Same structural watermark `pulse/schedule.py::due` reads
            -- (entity = '__schema__'), so the board's "next sync" agrees
            -- with what the scheduler will actually do.
            LEFT JOIN LATERAL (
                SELECT max(last_captured_at) AS last_captured_at
                  FROM helix_capture_watermarks x
                 WHERE x.org_id = c.org_id AND x.connection_id = c.id
                   AND x.entity = '__schema__'
            ) w ON TRUE
            WHERE {' AND '.join(clauses)}
            -- NEWEST FIRST. This is the board the Context Connect page reads,
            -- and a source somebody has just connected landing wherever its
            -- name sorts is the one row they came back to confirm.
            ORDER BY c.created_at DESC NULLS LAST, c.id DESC
            """
        ),
        params,
    ).all()

    return {
        "connections": [
            {
                "id": str(r.id),
                "key": r.key,
                "name": r.name,
                "connector_kind": r.connector_kind,
                "connector_version": r.connector_version,
                "status": r.status,
                "capture_tier": r.capture_tier,
                "read_only_verified": r.read_only_verified,
                "auth_method": r.auth_method,
                "capabilities": r.capabilities or {},
                "schemas": (r.config or {}).get("schemas", []),
                "has_credential": r.has_credential,
                "objects": r.objects,
                # Split so a screen can say "tables" and "files"
                # without guessing from the connector kind.
                "tabular_objects": r.tabular_objects,
                "document_objects": r.document_objects,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "activated_at": r.activated_at.isoformat() if r.activated_at else None,
                "paused_at": r.paused_at.isoformat() if r.paused_at else None,
                "paused_reason": r.paused_reason,
                "last_test": (
                    None
                    if r.last_test_ok is None
                    else {
                        "ok": r.last_test_ok,
                        "read_only_verified": r.last_test_read_only,
                        "failure_class": r.last_test_failure_class,
                        "remediation": r.last_test_remediation,
                        "at": r.last_tested_at.isoformat() if r.last_tested_at else None,
                    }
                ),
                **_sync_status(
                    connector_kind=r.connector_kind, capture_tier=r.capture_tier,
                    config=r.config, last_synced_at=r.last_synced_at,
                ),
            }
            for r in rows
        ]
    }


@router.get("/connections/{connection_id}", tags=["build"])
def get_connection(
    connection_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """One source, with its full test history and its non-secret configuration.

    The board answers *is it up*. This answers the two questions that follow —
    *what does it hold* and *has it been reliable* — and the second one needs
    history rather than a latest row: a source that has failed four times this
    week and passed once is not the same source as one that has always passed,
    and the board cannot tell them apart.

    **The configuration is filtered, not trusted to be clean.** Connection
    config is a free-form JSON column that connectors write, so anything
    key-shaped is dropped on the way out rather than on the way in — a
    connector added later cannot leak a secret through this route by storing it
    under a name nobody thought to exclude here.
    """
    row = _one(
        scoped,
        f"""
        SELECT c.id, c.key, c.name, c.connector_kind, c.connector_version,
               c.status, c.capture_tier, c.read_only_verified, c.auth_method,
               c.capabilities, c.config, c.activated_at, c.paused_at,
               c.paused_reason, c.created_at,
               c.credential_ref IS NOT NULL AS has_credential,
               {OBJ_COUNT} AS objects
        FROM helix_connections c
        WHERE c.id = :i
        """,
        i=connection_id,
    )
    if row is None:
        raise not_found(message="No such connection.")

    # When Pulse will next look at this source's shape — the number the
    # `pulse_interval_seconds` dropdown promises but never showed. Read from
    # the same watermark `schedule.due()` reads. `entity = '__schema__'` is
    # the reserved structural watermark (see `pulse/schedule.py::mark_read`)
    # — never a row-capture one.
    last_synced_at = scoped.session.execute(
        sqltext(
            """
            SELECT last_captured_at FROM helix_capture_watermarks
             WHERE connection_id = :c AND entity = '__schema__'
            """
        ),
        {"c": connection_id},
    ).scalar()

    tests = scoped.session.execute(
        sqltext(
            """
            SELECT id, ok, read_only_verified, failure_class, failure_detail,
                   reason_code, remediation, grant_script, latency_ms,
                   server_version, started_at, finished_at, trigger
            FROM helix_connection_tests
            WHERE connection_id = :c
            ORDER BY created_at DESC
            LIMIT 20
            """
        ),
        {"c": connection_id},
    ).all()

    # What a compile made of this source. Shown here because it is the honest
    # answer to "can I delete this?" — and the delete button lives on this page.
    derived = scoped.session.execute(
        sqltext(
            """
            SELECT s.namespace, l.name AS lake, l.id AS lake_id
              FROM helix_sub_ontologies s
              JOIN helix_lakes l ON l.org_id = s.org_id AND l.id = s.lake_id
             WHERE s.org_id = helix_current_org() AND s.connection_id = :c
             ORDER BY l.name, s.namespace
            """
        ),
        {"c": connection_id},
    ).mappings().all()

    return {
        "id": str(row.id),
        "key": row.key,
        "name": row.name,
        "connector_kind": row.connector_kind,
        "connector_version": row.connector_version,
        "status": row.status,
        "capture_tier": row.capture_tier,
        "read_only_verified": row.read_only_verified,
        "auth_method": row.auth_method,
        "capabilities": row.capabilities or {},
        "config": _public_config(row.config),
        "has_credential": row.has_credential,
        "objects": row.objects,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "activated_at": row.activated_at.isoformat() if row.activated_at else None,
        "paused_at": row.paused_at.isoformat() if row.paused_at else None,
        "paused_reason": row.paused_reason,
        **_sync_status(
            connector_kind=row.connector_kind, capture_tier=row.capture_tier,
            config=row.config, last_synced_at=last_synced_at,
        ),
        "compiled_into": [
            {"namespace": d["namespace"], "lake": d["lake"], "lake_id": str(d["lake_id"])}
            for d in derived
        ],
        "tests": [
            {
                "id": str(t.id),
                "ok": t.ok,
                "read_only_verified": t.read_only_verified,
                "failure_class": t.failure_class,
                "failure_detail": t.failure_detail,
                "reason_code": t.reason_code,
                "remediation": t.remediation,
                # The single most useful artefact a failed permission test can
                # produce, so it rides on the row rather than a second fetch.
                "grant_script": t.grant_script,
                "latency_ms": t.latency_ms,
                "server_version": t.server_version,
                "at": t.finished_at.isoformat() if t.finished_at else None,
                "trigger": t.trigger,
            }
            for t in tests
        ],
    }


#: Config keys whose VALUE is a secret. Matched as substrings on a lowercased
#: key, so `aws_secret_access_key` and `sasl_password` are both caught.
_SECRETISH = ("password", "secret", "token", "key", "credential", "passphrase", "sas", "dsn")


def _public_config(config: dict[str, Any] | None) -> dict[str, Any]:
    """Configuration with anything secret-shaped removed.

    An **allow-nothing-that-looks-like-a-secret** filter rather than a list of
    known-safe keys, because the failure modes are not symmetrical: omitting a
    harmless field from a display is a cosmetic bug, and including a credential
    is a disclosure. Secrets are supposed to live in the vault and be referenced
    by `credential_ref` — this exists for the connector that ignores that.
    """
    out: dict[str, Any] = {}
    for k, v in (config or {}).items():
        low = str(k).lower()
        if any(s in low for s in _SECRETISH):
            continue
        # A connection string carries its own password inline, so the whole
        # value goes rather than an attempt to rewrite it.
        if isinstance(v, str) and "://" in v and "@" in v:
            continue
        out[k] = v
    return out


class ConnectionConfigIn(BaseModel):
    """The one connection-config setting exposed for editing after creation:
    the Pulse re-discovery interval override.

    `pulse_interval_seconds: null` clears the override so the connection falls
    back to its `capture_tier`'s default cadence (`app/pulse/schedule.py`).
    Omitting the field entirely leaves whatever is stored untouched — this is
    a narrow settings patch, not a replace-the-whole-config PUT, so a caller
    that only wants to touch the interval cannot accidentally blank out
    fields a connector itself wrote.

    Bounds mirror `schedule.due()`'s own clamp: below a minute is an
    accidental denial-of-service against the source, and above a day is no
    longer a useful Pulse. Validated here too so a bad value is refused with
    a clear reason instead of being silently clamped later.
    """

    pulse_interval_seconds: int | None = Field(default=None, ge=60, le=86_400)

    #: Corrected non-secret configuration (host, database, schema list, ...)
    #: and/or the auth method it belongs to. Present together when a failed
    #: `:test` was caused by something other than the secret — a stale host,
    #: a renamed database — and the wizard's "Change credentials" step sends
    #: the whole re-collected form rather than a partial diff.
    config: dict[str, Any] | None = None
    auth_method: str | None = None

    #: New secret material to replace what is stored. Never merged into the
    #: old envelope — see `vault.rotate`: a fresh envelope is written and the
    #: old one is superseded, so the credential that authorised a past ingest
    #: is still on record after the fix.
    secret: dict[str, Any] | None = None


@router.patch(
    "/connections/{connection_id}",
    tags=["build"],
    dependencies=[Depends(requires("source.manage"))],
)
def update_connection_config(
    connection_id: uuid.UUID,
    body: ConnectionConfigIn,
    scoped: TenantSession = Depends(get_scoped),
    principal=Depends(get_principal),
) -> dict[str, Any]:
    """Adjust this connection's own settings, or correct what a failed test
    named as the cause.

    A wrong password or a stale host used to have no fix short of deleting
    the connection and starting over — `POST /connections` refuses a repeat
    of the same name, so retrying from the wizard's credentials step just
    turned "fix the password" into a name collision. This is the other half:
    the SAME connection row gets corrected config and/or a rotated secret,
    then `:test` runs again against it.

    `model_fields_set` distinguishes *left alone* from *explicitly cleared*,
    the same way `update_lake` does: a field this request never mentions is
    untouched, and `pulse_interval_seconds: null` removes that override
    rather than writing a literal `null` into `config`.
    """
    from ..connect import vault  # noqa: PLC0415

    touched = body.model_fields_set & {
        "pulse_interval_seconds", "config", "auth_method", "secret",
    }
    if not touched:
        return {"connection_id": str(connection_id), "changed": []}

    conn = _one(
        scoped,
        "SELECT key, config, credential_ref, auth_method "
        "FROM helix_connections WHERE id = :i",
        i=connection_id,
    )
    if conn is None:
        raise not_found(message="No such connection.")

    changed: list[str] = []

    if "pulse_interval_seconds" in touched:
        if body.pulse_interval_seconds is None:
            scoped.session.execute(
                sqltext(
                    """
                    UPDATE helix_connections
                       SET config = config - 'pulse_interval_seconds', updated_at = now()
                     WHERE id = :i
                    """
                ),
                {"i": connection_id},
            )
        else:
            scoped.session.execute(
                sqltext(
                    """
                    UPDATE helix_connections
                       SET config = config
                               || jsonb_build_object('pulse_interval_seconds',
                                                      CAST(:v AS int)),
                           updated_at = now()
                     WHERE id = :i
                    """
                ),
                {"i": connection_id, "v": body.pulse_interval_seconds},
            )
        changed.append("pulse_interval_seconds")

    if "config" in touched or "auth_method" in touched:
        # Replace the connector's own fields wholesale — the credentials step
        # resends everything it collected, and merging would leave the very
        # field being corrected (a stale host, say) sitting underneath the
        # new one. `pulse_interval_seconds` is owned by the field above, not
        # by the credentials step, so it is carried over rather than dropped.
        next_config = dict(body.config or {})
        preserved = (conn.config or {}).get("pulse_interval_seconds")
        if preserved is not None and "pulse_interval_seconds" not in next_config:
            next_config["pulse_interval_seconds"] = preserved
        next_auth = body.auth_method if "auth_method" in touched else conn.auth_method
        next_config["auth_method"] = next_auth
        scoped.session.execute(
            sqltext(
                """
                UPDATE helix_connections
                   SET config = CAST(:cfg AS jsonb), auth_method = :auth, updated_at = now()
                 WHERE id = :i
                """
            ),
            {"cfg": _json(next_config), "auth": next_auth, "i": connection_id},
        )
        changed.append("config")

    if "secret" in touched and body.secret:
        new_ref = vault.rotate(
            scoped, conn.credential_ref, scope=f"connection:{conn.key}",
            material=body.secret,
            reason=f"corrected by user {principal.user_id} after a failed test",
        )
        scoped.session.execute(
            sqltext(
                "UPDATE helix_connections SET credential_ref = :ref, updated_at = now() "
                "WHERE id = :i"
            ),
            {"ref": new_ref, "i": connection_id},
        )
        changed.append("secret")

    scoped.session.commit()

    from .. import ledger  # noqa: PLC0415

    if "pulse_interval_seconds" in changed:
        ledger.write(
            scoped, event_type="connection.pulse_interval.updated",
            actor=ledger.Actor.user(principal.user_id),
            subject_kind="connection", subject_id=connection_id,
            payload={"pulse_interval_seconds": body.pulse_interval_seconds},
        )
    if "config" in changed or "secret" in changed:
        ledger.write(
            scoped, event_type="connection.credentials.corrected",
            actor=ledger.Actor.user(principal.user_id),
            subject_kind="connection", subject_id=connection_id,
            payload={"fields": [f for f in changed if f in ("config", "secret")]},
        )

    return {"connection_id": str(connection_id), "changed": changed}


@router.get("/connections/{connection_id}/objects", tags=["build"])
def list_discovered_objects(
    connection_id: uuid.UUID,
    limit: int = 500,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """What discovery found, with each classification PROPOSAL and its evidence.

    `suggested_sensitivity` is rendered as a suggestion awaiting a steward, never
    as a fact. The evidence travels with it so the steward can see *which rule
    fired on which column and why* rather than being asked to trust a label.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT id, object_kind, schema_name, object_name, columns,
                   declared_foreign_keys, suggested_sensitivity,
                   classification_evidence, first_seen_at, last_seen_at,
                   disappeared_at
            FROM helix_discovered_objects
            WHERE connection_id = :c AND disappeared_at IS NULL
            ORDER BY schema_name NULLS FIRST, object_name
            LIMIT :lim
            """
        ),
        {"c": connection_id, "lim": limit},
    ).all()

    return {
        "objects": [
            {
                "id": str(r.id),
                "kind": r.object_kind,
                "schema": r.schema_name,
                "name": r.object_name,
                "columns": r.columns or [],
                # Same marker as the wizard: a workbook discovered as both a
                # table and a document has to say so, or the catalogue reads as
                # having duplicated it.
                "paired_with": next(
                    (
                        str(c.get("value_sample") or "").strip()
                        for c in (r.columns or [])
                        if c.get("name") in ("_also_tables", "_source_file")
                        and str(c.get("value_sample") or "").strip()
                    ),
                    None,
                ),
                "foreign_keys": r.declared_foreign_keys or [],
                "suggested_sensitivity": r.suggested_sensitivity,
                "evidence": (r.classification_evidence or {}).get("evidence", []),
                "confidence": (r.classification_evidence or {}).get("confidence"),
                "first_seen_at": r.first_seen_at.isoformat() if r.first_seen_at else None,
            }
            for r in rows
        ],
        "note": (
            "Sensitivity suggestions require steward review in Atlas."
        ),
    }


# --------------------------------------------------------------------------- #
#  Profiling — the data plane
# --------------------------------------------------------------------------- #

#: Profiles, cached in-process by object id.
#:
#: A profile costs four round trips to the customer's database, and a reader
#: comparing six tables walks back and forth between them. Re-running the whole
#: pass on every navigation would make the screen feel broken and would put
#: avoidable load on somebody else's production database for no new information
#: — the underlying rows do not move on a ten-minute timescale.
#:
#: Deliberately in-process rather than a table: a profile is a *reading*, not a
#: governed fact, and persisting readings invites somebody to quote a
#: three-week-old distinct count in a design review. It expires with the worker.
_PROFILE_CACHE: dict[str, dict[str, Any]] = {}
_PROFILE_TTL_SECONDS = 900


def _cache_key(object_id: uuid.UUID, sample_rows: int) -> str:
    return f"{object_id}:{sample_rows}"


@router.get("/connections/{connection_id}/objects/{object_id}/profile", tags=["build"])
def get_object_profile(
    connection_id: uuid.UUID,
    object_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """The last profile of this object, if one is still cached.

    Separate from the POST so a screen can open instantly on a profile somebody
    already paid for, and show an explicit "not profiled yet" state otherwise —
    rather than silently launching a data-plane read because a page loaded.
    """
    import time

    hit = _PROFILE_CACHE.get(_cache_key(object_id, 20))
    if hit and time.time() - hit["__at"] < _PROFILE_TTL_SECONDS:
        return {"profile": hit["profile"], "cached": True, "profiled_at": hit["profiled_at"]}
    return {"profile": None, "cached": False, "profiled_at": None}


@router.post("/connections/{connection_id}/objects/{object_id}:profile", tags=["build"], dependencies=[Depends(requires("source.manage"))])
def profile_object(
    connection_id: uuid.UUID,
    object_id: uuid.UUID,
    sample_rows: int = 20,
    refresh: bool = False,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Read this object's ROWS and return its statistical profile.

    This is the data plane, and it is a different act from discovery in every
    way that matters: it reads values, it costs the source real work, and what
    comes back can disclose business content. It is therefore an explicit call a
    person makes against one named object, never a background sweep — and every
    run is ledgered with the object it touched.

    What comes back, per column: completeness, cardinality, extrema, quartiles,
    standard deviation, top values, a bucketed distribution, string-length
    bounds, pattern coverage, and the findings those imply — candidate key,
    constant, sparse, blank-not-null, untrimmed, undeclared enumeration.
    """
    import time

    from ..connect import get_connector, profiling, vault

    obj = _one(
        scoped,
        "SELECT id, connection_id, object_kind, schema_name, object_name, columns "
        "FROM helix_discovered_objects WHERE id = :i AND connection_id = :c",
        i=object_id,
        c=connection_id,
    )
    if obj is None:
        raise not_found(message="No such discovered object on this connection.")

    key = _cache_key(object_id, sample_rows)
    hit = _PROFILE_CACHE.get(key)
    if hit and not refresh and time.time() - hit["__at"] < _PROFILE_TTL_SECONDS:
        return {"profile": hit["profile"], "cached": True, "profiled_at": hit["profiled_at"]}

    conn = _one(
        scoped,
        "SELECT id, name, connector_kind, config, credential_ref "
        "FROM helix_connections WHERE id = :i",
        i=connection_id,
    )
    if conn is None:
        raise not_found(message="No such connection.")

    # A document or spreadsheet has no rows to aggregate over. Saying which
    # kinds profile, rather than returning an empty result, is the difference
    # between "this source cannot be profiled" and "this table is empty".
    if obj.object_kind not in ("table", "view", "materialized_view"):
        return {
            "profile": None,
            "cached": False,
            "profiled_at": None,
            "not_applicable": (
                f"A {obj.object_kind} has no rows to aggregate. Column profiling "
                f"applies to tables and views; extraction coverage for documents "
                f"is on the Passages surface."
            ),
        }

    try:
        connector = get_connector(conn.connector_kind)
    except KeyError:
        raise connector_unknown(requested=conn.connector_kind) from None
    if not hasattr(connector, "_engine"):
        return {
            "profile": None,
            "cached": False,
            "profiled_at": None,
            "not_applicable": (
                f"The {conn.connector_kind} connector does not expose a SQL "
                f"engine, so column statistics cannot be computed against it."
            ),
        }

    config = dict(conn.config or {})
    if conn.credential_ref:
        config |= vault.get(scoped, conn.credential_ref)

    started = time.time()
    try:
        profile = profiling.profile_table(
            connector._engine(config),
            schema=obj.schema_name,
            table=obj.object_name,
            columns=list(obj.columns or []),
            sample_rows=max(0, min(int(sample_rows), 100)),
        )
    except Exception as exc:  # noqa: BLE001 — reported, never swallowed
        # The reason travels back. "Profiling failed" with no cause is the
        # message that turns a missing SELECT grant into a support ticket.
        return {
            "profile": None,
            "cached": False,
            "profiled_at": None,
            "error": f"{type(exc).__name__}: {str(exc)[:400]}",
        }

    profile["elapsed_ms"] = round((time.time() - started) * 1000)
    profiled_at = datetime.now(timezone.utc).isoformat()
    _PROFILE_CACHE[key] = {"profile": profile, "profiled_at": profiled_at, "__at": time.time()}

    # Ledgered: a data-plane read against a named object, attributed to whoever
    # asked for it. The counts themselves are not written — only that they were
    # taken, from what, and by whom.
    try:
        ledger.write(
            scoped,
            event_type="connection.profiled",
            actor=ledger.Actor.user(scoped.principal.user_id),
            subject_kind="discovered_object",
            subject_id=obj.id,
            payload={
                "connection": conn.name,
                "object": obj.object_name,
                "schema": obj.schema_name,
                "rows_scanned": profile.get("row_count"),
                "columns": profile.get("column_count"),
                "sample_rows": sample_rows,
                "elapsed_ms": profile["elapsed_ms"],
            },
        )
        scoped.session.commit()
    except Exception:  # noqa: BLE001 — a ledger outage must not lose the read
        scoped.session.rollback()

    return {"profile": profile, "cached": False, "profiled_at": profiled_at}


# --------------------------------------------------------------------------- #
#  Autopilot — drafting a plan from the real discovered schema
# --------------------------------------------------------------------------- #
class DraftPlanIn(BaseModel):
    thread_id: uuid.UUID
    #: Which bound sources this compile reads. Empty means every source bound
    #: to the lake's workspace — the ordinary case for a first plan.
    connection_ids: list[uuid.UUID] | None = None
    #: `lake` writes the shared meaning layer; `product` writes a product-owned
    #: overlay that wins over the shared layer on the same path.
    compile_scope: str = "lake"
    target_product_id: uuid.UUID | None = None


@router.post("/lakes/{lake_id}/autopilot/plan:draft", tags=["autopilot"], dependencies=[Depends(requires("compile.run"))])
def draft_plan(
    lake_id: uuid.UUID,
    body: DraftPlanIn,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Draft a Composition Plan grounded in what discovery actually found.

    **Nothing here is generic.** The items come from the customer's own object
    names, declared foreign keys and classification proposals, so the same code
    produces a lending plan, a claims plan or a clinical plan without knowing
    which it is looking at.

    The plan is an artefact, not a chat message: versioned, diffable, and
    approvable. Nothing executes until a human approves it.
    """
    from .. import ledger
    from ..autopilot import compose, plan as plan_service

    lake = _one(scoped, "SELECT id, name FROM helix_lakes WHERE id = :l", l=lake_id)
    if lake is None:
        raise not_found(message="No such lake.")

    # Same precedence as the compile itself — caller, then the product's own
    # selection, then every active source. A plan drafted from a wider set than
    # the compile will read produces items for objects that never arrive, and
    # the mismatch surfaces as a plan whose promises quietly go unmet.
    from .product_routes import scope_connection_ids  # noqa: PLC0415

    connection_ids = body.connection_ids or scope_connection_ids(
        scoped,
        lake_id=lake_id,
        product_id=body.target_product_id if body.compile_scope == "product" else None,
    )

    drafted = compose.draft_plan_items(
        scoped,
        lake_id=lake_id,
        connection_ids=connection_ids,
        brief=_latest_brief(scoped, body.thread_id),
        # So the naming pass sees the vocabulary THIS product adopted, rather
        # than the lake's — the whole point of a product-owned meaning layer.
        product_id=body.target_product_id if body.compile_scope == "product" else None,
    )

    if not drafted["items"]:
        # Compiling nothing successfully is the worst available outcome,
        # because it looks like a pass. Refuse loudly instead.
        from ..errors import plan_empty

        raise plan_empty(
            details={
                "connections_considered": len(connection_ids),
                "hint": (
                    "Run discovery on at least one active connection first — a plan is derived "
                    "from discovered structure, and there is none yet."
                ),
            }
        )

    result = plan_service.draft(
        scoped,
        thread_id=body.thread_id,
        lake_id=lake_id,
        items=drafted["items"],
        actor=ledger.Actor(actor_type="user", actor_id=str(scoped.principal.user_id)),
        will_not_do=drafted["will_not_do"],
        open_questions=drafted["open_questions"],
        reconciliation_findings=drafted["reconciliation_findings"],
        compile_scope=body.compile_scope,
        target_product_id=body.target_product_id,
        summary=drafted["summary"],
    )
    scoped.session.commit()
    return result


def _latest_brief(scoped: TenantSession, thread_id: uuid.UUID) -> dict[str, Any] | None:
    row = _one(
        scoped,
        """
        SELECT intent_summary, synonyms, exclusions, sensitivity_directives
        FROM helix_autopilot_briefs WHERE thread_id = :t
        ORDER BY version DESC LIMIT 1
        """,
        t=thread_id,
    )
    if row is None:
        return None
    return {
        "prose": row.intent_summary,
        "structured": {
            "synonyms": row.synonyms or [],
            "exclusions": row.exclusions or [],
            "sensitivity_directives": row.sensitivity_directives or [],
        },
    }


#: Everything that hangs off a connection, in an order that respects the keys.
#: Written out rather than relying on ON DELETE CASCADE, because these FKs
#: deliberately do not cascade — a source disappearing must not silently take
#: its discovery history with it unless somebody asked for that.
_CONNECTION_CHILDREN = (
    "helix_schema_drift_events",
    "helix_freshness_slos",
    "helix_capture_watermarks",
    "helix_change_events",
    "helix_connection_tests",
    "helix_discovered_objects",
)


@router.delete("/connections/{connection_id}", dependencies=[Depends(requires("source.manage"))])
def delete_connection(
    connection_id: uuid.UUID,
    force: bool = False,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Remove a source, its discovery history, and its stored credential.

    **Refused by default once a compile has read it.** A source that produced
    concepts is the answer to *"which system said this?"*, and that question is
    asked precisely when somebody is disputing a number. Deleting the connection
    leaves the concepts in place with their provenance pointing at nothing —
    they still look grounded, and the grounding is gone.

    So the refusal names what was derived, and `force=true` is the deliberate
    override for the case the operator actually means: tearing down a fixture,
    or removing a source connected in error.

    **The credential is destroyed either way**, through the vault seam. A key
    whose connection no longer exists is a secret nobody is managing.
    """
    from .. import ledger  # noqa: PLC0415
    from ..connect import vault  # noqa: PLC0415
    from ..errors import invalid_action  # noqa: PLC0415

    conn = _one(
        scoped,
        "SELECT id, key, name, connector_kind, credential_ref "
        "FROM helix_connections WHERE id = :i",
        i=connection_id,
    )
    if conn is None:
        raise not_found(message="No such connection.")

    derived = scoped.session.execute(
        sqltext(
            """
            SELECT s.namespace, l.name AS lake
              FROM helix_sub_ontologies s
              JOIN helix_lakes l ON l.org_id = s.org_id AND l.id = s.lake_id
             WHERE s.org_id = helix_current_org() AND s.connection_id = :c
             ORDER BY l.name, s.namespace
            """
        ),
        {"c": connection_id},
    ).mappings().all()

    if derived and not force:
        raise invalid_action(
            message=(
                f"{conn.name} has been compiled into "
                f"{len(derived)} namespace{'' if len(derived) == 1 else 's'}. "
                f"Deleting it would leave those concepts grounded in a source "
                f"that no longer exists."
            ),
            details={
                "namespaces": [
                    {"lake": d["lake"], "namespace": d["namespace"]} for d in derived
                ],
                "why": (
                    "'Which system said this?' is asked exactly when somebody is "
                    "disputing a number. Concepts whose source is gone still look "
                    "grounded, and are not."
                ),
                "remediation": "Delete the lake first, or repeat with force=true.",
            },
        )

    counts: dict[str, int] = {}
    for table in _CONNECTION_CHILDREN:
        counts[table] = scoped.session.execute(
            sqltext(f"DELETE FROM {table} WHERE connection_id = :c"),
            {"c": connection_id},
        ).rowcount

    # The sub-ontology is MEANING and survives its source: the namespace still
    # explains where those concepts came from even once the connection is gone.
    # Only the pointer is cleared, so nothing dangles.
    if derived:
        counts["helix_sub_ontologies (unlinked)"] = scoped.session.execute(
            sqltext(
                "UPDATE helix_sub_ontologies SET connection_id = NULL "
                " WHERE connection_id = :c"
            ),
            {"c": connection_id},
        ).rowcount

    key_removed = False
    if conn.credential_ref:
        key_removed = vault.forget(
            scoped, conn.credential_ref, reason=f"connection {conn.name!r} deleted"
        )

    scoped.session.execute(
        sqltext("DELETE FROM helix_connections WHERE id = :i"), {"i": connection_id}
    )

    ledger.write(
        scoped,
        event_type="connection.deleted",
        actor=ledger.Actor(actor_type="user", actor_id=str(scoped.principal.user_id)),
        subject_kind="connection",
        subject_id=connection_id,
        payload={
            "key": conn.key,
            "name": conn.name,
            "connector_kind": conn.connector_kind,
            "forced": bool(force and derived),
            "namespaces_orphaned": [d["namespace"] for d in derived],
            "removed": {k: v for k, v in counts.items() if v},
        },
    )
    scoped.session.commit()

    return {
        "deleted": True,
        "name": conn.name,
        "key_removed": key_removed,
        "removed": {k: v for k, v in counts.items() if v},
        "namespaces_orphaned": [d["namespace"] for d in derived],
        "note": (
            "The connection, its discovery history and its stored key are gone. "
            "Any sub-ontology it produced survives — the namespace is still how a "
            "reader knows where those concepts came from."
        ),
    }


# --------------------------------------------------------------------------- #
#  Deletion — lakes and products
# --------------------------------------------------------------------------- #
#: Consequences worth naming individually in a refusal. Everything else is
#: rolled into "and N other rows", because a refusal listing fifty table names
#: is a wall the operator scrolls past rather than a warning they read.
_HEADLINE = {
    "helix_concepts": "concept",
    "helix_edges": "typed edge",
    "helix_context_products": "context product",
    "helix_product_versions": "frozen version",
    "helix_sub_ontologies": "source namespace",
    "helix_decision_rules": "decision rule",
    "helix_consumption_grants": "consumer grant",
    "helix_certifications": "certification",
    "helix_autopilot_threads": "Autopilot thread",
    "helix_proposals": "open proposal",
}


def _consequences(counts: dict[str, int]) -> dict[str, Any]:
    """What deletion costs, in the reader's words rather than table names."""
    named = [
        {"what": label, "count": counts[table]}
        for table, label in _HEADLINE.items()
        if counts.get(table)
    ]
    other = sum(n for t, n in counts.items() if t not in _HEADLINE)
    return {"named": named, "other_rows": other, "total_rows": sum(counts.values())}


def _delete_object(
    scoped: TenantSession,
    *,
    table: str,
    row_id: uuid.UUID,
    name: str,
    kind: str,
    force: bool,
    lake_id: uuid.UUID | None,
) -> dict[str, Any]:
    """Refuse, or delete the whole tree. One implementation for both kinds.

    **Refused by default whenever anything hangs off it.** A lake that has been
    compiled is somebody's answer to *"where did this number come from?"*, and
    that question gets asked precisely when it is being disputed. `force=true`
    is the deliberate override for what an operator usually means: tearing down
    a fixture, or removing something created in error.

    The ledger entry is written **before** the delete, carrying the counts, so
    the record of what was destroyed survives the destruction. Writing it
    afterwards would mean a failure between the two leaves a deletion nobody
    can see.
    """
    from .. import ledger  # noqa: PLC0415
    from ..errors import invalid_action  # noqa: PLC0415
    from ..graph import teardown  # noqa: PLC0415

    where, params = "id = :rid", {"rid": row_id}
    counts = teardown.count_dependents(scoped, table, where=where, params=params)
    cost = _consequences(counts)

    if counts and not force:
        detail = ", ".join(f"{c['count']} {c['what']}{'' if c['count'] == 1 else 's'}"
                           for c in cost["named"]) or f"{cost['total_rows']} rows"
        raise invalid_action(
            message=(
                f"{name} still holds {detail}. Deleting it destroys them, and the "
                f"provenance of anything that cited them goes with it."
            ),
            details={**cost, "hint": "Re-send with ?force=true to delete anyway."},
        )

    ledger.write(
        scoped,
        event_type=f"{kind}.deleted",
        subject_kind=kind,
        subject_id=row_id,
        lake_id=lake_id,
        actor=ledger.Actor.user(scoped.principal.user_id),
        payload={"name": name, "destroyed": counts, "forced": bool(counts)},
    )

    try:
        removed = teardown.delete_tree(scoped, table, where=where, params=params)
    except PermissionError as exc:
        # Not a crash — a retention rule doing its job. `helix_app_rw` has no
        # DELETE on the bitemporal tables, deliberately: retention enforced by
        # GRANT survives a careless statement in a way convention does not.
        # Surfacing it as a 500 made a designed refusal look like an outage.
        from ..errors import retained_by_privilege  # noqa: PLC0415

        scoped.session.rollback()
        raise retained_by_privilege(
            message=str(exc).split(". Refusing")[0] + ".",
            details={"object": name, "kind": kind, **cost},
        ) from exc

    scoped.session.commit()
    return {
        "deleted": kind,
        "id": str(row_id),
        "name": name,
        "rows_removed": removed,
        "total_rows": sum(removed.values()),
    }


@router.delete("/lakes/{lake_id}", tags=["build"], dependencies=[Depends(requires("lake.delete"))])
def delete_lake(
    lake_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
    caps: CapabilitiesClient = Depends(get_capabilities),
) -> dict[str, Any]:
    """Delete a Context Lake with every product in it -- `POST /lakes/{id}/deletion` without a typed name.

    It used to tear the row tree down, which the retained tables refuse and which looped on "Delete anyway". One
    deletion now, with one set of rules (docs/agent-product-deletion-plan.md, D4): owner / workspace admin / super
    admin; anything in Prod needs the lake's name typed, so that goes through the delete dialog. The connections stay:
    they belong to the workspace.
    """
    from .lake_deletion_routes import LakeDeletionIn, delete_lake as delete_lake_completely  # noqa: PLC0415

    return delete_lake_completely(lake_id, LakeDeletionIn(), scoped, principal, caps)


@router.delete("/products/{product_id}", tags=["build"], dependencies=[Depends(requires("product.delete"))])
def delete_product(
    product_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
    caps: CapabilitiesClient = Depends(get_capabilities),
) -> dict[str, Any]:
    """Delete a Context Product completely -- `POST /products/{id}/deletion` with `delete_product`.

    It used to tear the row tree down, which the retained tables refuse and which left grants pointing at nothing.
    One deletion now, with one set of rules: owner / workspace admin / super admin, and a product with anything in
    Prod needs its name typed, so that goes through the delete dialog (docs/agent-product-deletion-plan.md, D2).
    """
    from .product_deletion_routes import DeletionIn, delete_versions  # noqa: PLC0415

    return delete_versions(product_id, DeletionIn(delete_product=True), scoped, principal, caps)

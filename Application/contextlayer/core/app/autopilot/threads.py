"""Threads, messages and structured memory — the session spine.

The brief, the plan, the execution narration, the mediation decisions and the
resident conversation are all rows hanging off one thread id. This module
creates that spine.

Two implementation details are load-bearing rather than incidental:

**``seq`` is allocated under a row lock, not a retry loop.** Two concurrent
posts must not collide on the unique constraint, and *"catch 23505 and try
again"* is a design that usually works — which is precisely the kind of thing
that fails under the load of a real streaming session. ``SELECT … FOR UPDATE``
on the thread row makes it always work.

**Memory supersedes by writing, never by updating.** ``UPDATE … SET value``
destroys the answer to *"what did we decide in August?"*, which is the question
``as_of`` exists to answer and the reason memory is structured at all.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable

from sqlalchemy import text as sqltext

from .. import ledger
from ..db.session import TenantSession
from ..errors import brief_no_sources, not_found, thread_exists

MEMORY_KINDS = ("decision", "preference", "definition", "constraint", "open_question")


# --------------------------------------------------------------------------- #
#  Threads
# --------------------------------------------------------------------------- #
def _current_row(
    scoped: TenantSession,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
):
    """The live thread row for one LAYER, or None. One thread per layer.

    It used to be one thread per lake, and the damage was not merely a shared
    conversation. `plan.draft` supersedes by `WHERE thread_id = :t`, so two
    products resolving to the same thread meant Product B drafting a plan
    silently flipped Product A's **approved** plan to `superseded` — and A's
    next compile then 409'd on a plan it had already signed off.

    EXACT LAYER, and this is the one place the overlay form would be the bug
    rather than the fix: a thread is a conversation spine, not overlay
    content, so a product must NOT inherit the lake's thread. The lake cockpit
    passes None and still resolves the NULL row, so nothing is lost for it.
    """
    return scoped.session.execute(
        sqltext(
            """
            SELECT id, state, owner_user_id, title, created_at, last_active_at
            FROM helix_autopilot_threads
            WHERE lake_id = :lake
              AND product_id IS NOT DISTINCT FROM :prod
              AND state <> 'archived'
            """
        ),
        {"lake": lake_id, "prod": product_id},
    ).first()


def current_thread(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
) -> dict[str, Any] | None:
    """Read the lake's live thread WITHOUT creating one.

    `open_thread` is get-or-create, which makes it the wrong call for a page
    load: merely opening a tab would become a write, and would be refused
    outright for a principal that may read a lake but not open threads. So
    restoring the Compose tab had no route it could call, and every tab switch
    presented a lake with months of conversation on it as "No thread open."
    """
    row = _current_row(scoped, lake_id, product_id)
    return None if row is None else _thread_dict(row, created=False)


def open_thread(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID,
    workspace_id: uuid.UUID,
    owner_user_id: uuid.UUID,
    actor: ledger.Actor,
    if_absent: bool = True,
    title: str | None = None,
    product_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """**Idempotent.** A second call returns the same thread with 200.

    ``409`` is reserved for an explicit create with ``if_absent=False``. Making
    the common path idempotent matters because a UI that reconnects — which an
    SSE client does constantly — must not create a second thread each time.
    """
    existing = _current_row(scoped, lake_id, product_id)

    if existing is not None:
        if not if_absent:
            raise thread_exists(details={"thread_id": str(existing.id)})
        return _thread_dict(existing, created=False)

    thread_id = uuid.uuid4()
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_autopilot_threads
              (id, org_id, lake_id, product_id, workspace_id, title, state,
               owner_user_id, last_active_at, data_class)
            VALUES (:id, :org, :lake, :prod, :ws, :title, 'briefing', :owner,
                    now(), 'content')
            """
        ),
        {"id": thread_id, "org": scoped.org_id, "lake": lake_id,
         "prod": product_id, "ws": workspace_id,
         "title": title, "owner": owner_user_id},
    )

    ledger.write(
        scoped, event_type="lake.autopilot.thread_opened", actor=actor,
        subject_kind="autopilot_thread", subject_id=thread_id, lake_id=lake_id,
        payload={"opened_by": str(owner_user_id)},
    )

    row = scoped.session.execute(
        sqltext(
            "SELECT id, state, owner_user_id, title, created_at, last_active_at "
            "FROM helix_autopilot_threads WHERE id = :id"
        ),
        {"id": thread_id},
    ).first()
    return _thread_dict(row, created=True)


def archive_thread(
    scoped: TenantSession, *, thread_id: uuid.UUID, actor: ledger.Actor
) -> None:
    """Archiving **frees the lake** for a new thread.

    The shipped schema's total unique constraint meant an archived thread
    occupied the lake's only slot forever, so a second thread could never be
    opened. The partial index fixes that; this is the path that exercises it.
    """
    scoped.session.execute(
        sqltext(
            "UPDATE helix_autopilot_threads "
            "SET state = 'archived', archived_at = now(), last_active_at = now() "
            "WHERE id = :id"
        ),
        {"id": thread_id},
    )
    ledger.write(
        scoped, event_type="lake.autopilot.thread_archived", actor=actor,
        subject_kind="autopilot_thread", subject_id=thread_id, payload={},
    )


def _thread_dict(row, *, created: bool) -> dict[str, Any]:
    return {
        "id": str(row.id), "state": row.state, "title": row.title,
        # Recorded, and explicitly NOT an authorisation input.
        "opened_by": str(row.owner_user_id),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "last_active_at": row.last_active_at.isoformat() if row.last_active_at else None,
        "created": created,
    }


# --------------------------------------------------------------------------- #
#  Messages — durable chat storage
# --------------------------------------------------------------------------- #
def post_message(
    scoped: TenantSession,
    *,
    thread_id: uuid.UUID,
    role: str,
    content_md: str | None = None,
    attachments: dict[str, Any] | None = None,
    tool_call: dict[str, Any] | None = None,
    tool_result_ref: str | None = None,
    model_registry_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Append one message. ``seq`` under ``FOR UPDATE``.

    The lock is on the **thread row**, so concurrent posts to one thread
    serialise while posts to different threads do not — which is the property a
    retry loop cannot give you, because a retry loop serialises nothing and
    simply loses less often.
    """
    locked = scoped.session.execute(
        sqltext("SELECT id FROM helix_autopilot_threads WHERE id = :id FOR UPDATE"),
        {"id": thread_id},
    ).first()
    if locked is None:
        raise not_found(message="No such thread.")

    seq = scoped.session.execute(
        sqltext(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM helix_autopilot_messages "
            "WHERE thread_id = :t"
        ),
        {"t": thread_id},
    ).scalar_one()

    message_id = uuid.uuid4()
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_autopilot_messages
              (id, org_id, thread_id, seq, role, content_md, attachments,
               tool_call, tool_result_ref, model_registry_id, data_class)
            VALUES (:id, :org, :t, :seq, :role, :body, CAST(:att AS jsonb),
                    CAST(:tc AS jsonb), :ref, :model, 'content')
            """
        ),
        {
            "id": message_id, "org": scoped.org_id, "t": thread_id, "seq": seq,
            "role": role, "body": content_md,
            "att": json.dumps(attachments) if attachments else None,
            "tc": json.dumps(tool_call) if tool_call else None,
            "ref": tool_result_ref, "model": model_registry_id,
        },
    )
    scoped.session.execute(
        sqltext("UPDATE helix_autopilot_threads SET last_active_at = now() WHERE id = :id"),
        {"id": thread_id},
    )

    return {"id": str(message_id), "seq": seq, "role": role}


def read_messages(
    scoped: TenantSession, *, thread_id: uuid.UUID, after_seq: int = 0, limit: int = 200
) -> list[dict[str, Any]]:
    """Read forward from a sequence number.

    ``after_seq`` is what SSE reconnection maps ``Last-Event-ID`` onto, so a
    client that drops mid-stream resumes exactly where it left off rather than
    replaying the conversation or missing part of it.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT id, seq, role, content_md, attachments, tool_call,
                   tool_result_ref, created_at
            FROM helix_autopilot_messages
            WHERE thread_id = :t AND seq > :after
            ORDER BY seq LIMIT :lim
            """
        ),
        {"t": thread_id, "after": after_seq, "lim": limit},
    ).all()

    return [
        {
            "id": str(r.id), "seq": r.seq, "role": r.role, "content_md": r.content_md,
            "attachments": r.attachments, "tool_call": r.tool_call,
            "tool_result_ref": r.tool_result_ref,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


# --------------------------------------------------------------------------- #
#  Structured memory
# --------------------------------------------------------------------------- #
def remember(
    scoped: TenantSession,
    *,
    thread_id: uuid.UUID,
    kind: str,
    key: str,
    value: dict[str, Any],
    source: str | None = None,
    source_ref: uuid.UUID | None = None,
    created_by: uuid.UUID | None = None,
) -> uuid.UUID:
    """Write a decision object. Supersession is **a write plus a pointer**.

    *"The rule we discussed yesterday"* resolves because decisions are rows with
    kinds and validity — not because something scraped a transcript, which
    breaks the moment anyone rephrases anything.
    """
    if kind not in MEMORY_KINDS:
        raise ValueError(f"unknown memory kind {kind!r}")

    new_id = uuid.uuid4()
    now = datetime.now(timezone.utc)

    # Close the previous entry rather than overwriting it. The old row keeps its
    # value, which is what makes as_of answerable.
    scoped.session.execute(
        sqltext(
            """
            UPDATE helix_autopilot_memory
            SET valid_to = :now, superseded_by_id = :new
            WHERE thread_id = :t AND kind = :k AND key = :key AND valid_to IS NULL
            """
        ),
        {"now": now, "new": new_id, "t": thread_id, "k": kind, "key": key},
    )

    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_autopilot_memory
              (id, org_id, thread_id, kind, key, value, source, source_ref,
               valid_from, created_by, data_class)
            VALUES (:id, :org, :t, :k, :key, CAST(:v AS jsonb), :src, :ref,
                    :now, :by, 'content')
            """
        ),
        {
            "id": new_id, "org": scoped.org_id, "t": thread_id, "k": kind,
            "key": key, "v": json.dumps(value, default=str), "src": source,
            "ref": source_ref, "now": now, "by": created_by,
        },
    )
    return new_id


def resolve_memory(
    scoped: TenantSession,
    *,
    thread_id: uuid.UUID,
    kind: str | None = None,
    as_of: datetime | None = None,
) -> list[dict[str, Any]]:
    """What was decided — now, or **as of** any past moment.

    ``as_of`` is one extra predicate and makes *"what did we decide in
    August?"* answerable, so it goes in now rather than as a retrofit that would
    require the history this design already keeps.
    """
    if as_of is None:
        where = "m.valid_to IS NULL"
        params: dict[str, Any] = {"t": thread_id}
    else:
        where = "m.valid_from <= :as_of AND (m.valid_to IS NULL OR m.valid_to > :as_of)"
        params = {"t": thread_id, "as_of": as_of}

    if kind:
        where += " AND m.kind = :kind"
        params["kind"] = kind

    rows = scoped.session.execute(
        sqltext(
            f"""
            SELECT m.id, m.kind, m.key, m.value, m.source, m.valid_from, m.valid_to
            FROM helix_autopilot_memory m
            WHERE m.thread_id = :t AND {where}
            ORDER BY m.kind, m.key
            """
        ),
        params,
    ).all()

    return [
        {
            "id": str(r.id), "kind": r.kind, "key": r.key, "value": r.value,
            "source": r.source,
            "valid_from": r.valid_from.isoformat() if r.valid_from else None,
            "valid_to": r.valid_to.isoformat() if r.valid_to else None,
        }
        for r in rows
    ]


# --------------------------------------------------------------------------- #
#  Briefs
# --------------------------------------------------------------------------- #
def post_brief(
    scoped: TenantSession,
    *,
    thread_id: uuid.UUID,
    lake_id: uuid.UUID,
    prose: str,
    actor: ledger.Actor,
    created_by: uuid.UUID,
    extract=None,
    uploaded_file_refs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Versioned intent. **Never updated in place.**

    Refuses against a lake with no bound connection: informed clarifying
    questions are impossible without a discovered schema, and asking uninformed
    ones is exactly what makes an Autopilot feel like a chatbot rather than a
    colleague.
    """
    # THE SOURCE GATE, routed through the one ladder that owns this question.
    #
    # It used to be a hand-rolled count with NO parameter dict at all: every
    # active connection in the ORGANISATION that had any discovered object,
    # anywhere. It then reported `details={"lake_id": ...}` for a lake the
    # query never touched — so a brief on an empty lake passed because some
    # other lake in the org had a source, and the error, had it fired, would
    # have named the wrong scope.
    #
    # `resolve_sources` is the existing product -> lake -> nothing ladder
    # (product_routes.py). Delegating rather than re-inlining it is what keeps
    # the inheritance step: a product that has chosen nothing reads its lake's
    # selection, and a hand-written predicate reliably forgets that and
    # over-narrows instead.
    #
    # Imported inside the function, as compile_routes and build_routes already
    # do — product_routes imports nothing from app.autopilot, so there is no
    # cycle to create.
    from ..api.product_routes import resolve_sources  # noqa: PLC0415

    # The product comes from the THREAD, never from the request body. Putting
    # it on BriefPost would be the smuggle-identity-in-the-body pattern this
    # whole correction exists to remove.
    product_id = scoped.session.execute(
        sqltext("SELECT product_id FROM helix_autopilot_threads WHERE id = :t"),
        {"t": thread_id},
    ).scalar()

    _, selection = resolve_sources(scoped, lake_id=lake_id, product_id=product_id)

    # Two distinct conditions, and the original gate conflated them badly.
    # `resolve_sources` answers "has this scope CHOSEN sources"; the docstring
    # above promises something else as well — that a discovered schema exists,
    # because that is what makes the clarifying questions informed rather than
    # generic. So both are asked, over the CHOSEN set rather than the org.
    #
    # `disappeared_at IS NULL` is the half every sibling query has and this one
    # did not: a connection whose objects have all vanished from the source
    # satisfied the old gate forever.
    discovered = 0
    if selection["bound_ids"]:
        discovered = scoped.session.execute(
            sqltext(
                """
                SELECT count(*) FROM helix_discovered_objects o
                 WHERE o.org_id = :org
                   AND o.connection_id = ANY(:ids)
                   AND o.disappeared_at IS NULL
                """
            ),
            {"org": scoped.org_id, "ids": list(selection["bound_ids"])},
        ).scalar_one()

    if not selection["chosen"] or not selection["bound_ids"] or not discovered:
        raise brief_no_sources(
            details={
                "lake_id": str(lake_id),
                "product_id": str(product_id) if product_id else None,
                "available_in_catalogue": selection["available"],
            },
            remediation=(
                "Connect a source first, through the Guided Connection Creation "
                "Wizard. The Autopilot inspects the discovered schema before it "
                "asks anything, so that its questions are informed rather than "
                "generic."
            ),
        )

    version = scoped.session.execute(
        sqltext(
            "SELECT COALESCE(MAX(version), 0) + 1 FROM helix_autopilot_briefs "
            "WHERE thread_id = :t"
        ),
        {"t": thread_id},
    ).scalar_one()

    # Structured extraction is lossy by nature, so the RAW PROSE is kept
    # verbatim: a mis-extraction must always be recoverable by a human reading
    # what was actually said.
    structured = extract(prose) if extract else {}

    brief_id = uuid.uuid4()
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_autopilot_briefs
              (id, org_id, thread_id, version, intent_summary, synonyms,
               exclusions, sensitivity_directives, uploaded_file_refs,
               created_by, data_class)
            VALUES (:id, :org, :t, :v, :prose, CAST(:syn AS jsonb),
                    CAST(:exc AS jsonb), CAST(:sens AS jsonb),
                    CAST(:files AS jsonb), :by, 'content')
            """
        ),
        {
            "id": brief_id, "org": scoped.org_id, "t": thread_id, "v": version,
            "prose": prose,
            "syn": json.dumps(structured.get("synonyms") or []),
            "exc": json.dumps(structured.get("exclusions") or []),
            "sens": json.dumps(structured.get("sensitivity_directives") or []),
            "files": json.dumps(uploaded_file_refs or []),
            "by": created_by,
        },
    )

    # The brief is the FIRST WRITER INTO MEMORY, not a second store. Keeping the
    # two separate would mean two sources of truth for "what did they tell us".
    seeded = 0
    for syn in structured.get("synonyms") or []:
        remember(scoped, thread_id=thread_id, kind="definition",
                 key=str(syn.get("term") or syn), value=syn,
                 source="brief", source_ref=brief_id, created_by=created_by)
        seeded += 1
    for exc in structured.get("exclusions") or []:
        remember(scoped, thread_id=thread_id, kind="constraint",
                 key=str(exc.get("subject") or exc), value=exc,
                 source="brief", source_ref=brief_id, created_by=created_by)
        seeded += 1
    for sens in structured.get("sensitivity_directives") or []:
        remember(scoped, thread_id=thread_id, kind="constraint",
                 key=f"sensitivity:{sens.get('subject') or sens}", value=sens,
                 source="brief", source_ref=brief_id, created_by=created_by)
        seeded += 1

    scoped.session.execute(
        sqltext("UPDATE helix_autopilot_threads SET state = 'planning' WHERE id = :id"),
        {"id": thread_id},
    )

    ledger.write(
        scoped, event_type="lake.autopilot.brief_posted", actor=actor,
        subject_kind="autopilot_thread", subject_id=thread_id, lake_id=lake_id,
        payload={"version": version, "memory_seeded": seeded,
                 "files": len(uploaded_file_refs or [])},
    )

    return {
        "id": str(brief_id), "version": version,
        "structured": structured,
        "memory_seeded": seeded,
        # Echoed back so the UI's right rail can show what the machine heard,
        # beside the prose, before anything is acted on.
        "intent_summary": prose,
    }

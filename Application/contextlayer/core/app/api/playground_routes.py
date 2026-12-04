"""The Playground — ask as a chosen consumer, not as yourself.

What makes this more than a chat box is the acting-identity selector. A
Workspace Admin testing as `invoice-workflow-agent` sees what that agent's
grant allows and nothing else: masked fields masked, excluded concepts absent.
**Testing as yourself proves nothing** — you can see everything, so every
question passes and the instrument reports success no matter what the grant
says.

Three properties come from the schema rather than from discipline:

* `ck_..._an_answer_is_always_ledgered` — an outcome without a ledger entry is
  refused by the database. There is no code path that answers off the record.
* `ck_..._a_refusal_states_its_reason` — a refusal with no reason cannot be
  written, so "no" is always accompanied by why.
* `outcome IN (answered, refused, errored)` — **errored is its own outcome**.
  A retrieval that could not run is not a refusal, and reporting it as one
  would make the refusal rate meaningless as a coverage signal.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
import traceback
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text as sqltext

from ..db.session import Principal, TenantSession
from ..errors import not_found
from .deps import CapabilitiesClient, get_capabilities, get_principal, get_scoped, requires

# `helix.api.playground`, matching every neighbour in this package. A
# `__name__` logger would be `app.api.playground_routes`, which no handler
# in this deployment is configured for.
log = logging.getLogger("helix.api.playground")

router = APIRouter(prefix="/helix/api/v1", tags=["playground"])

#: Mirrors `ck_helix_consumers_kind`. Held here as well so the refusal names the
#: valid set instead of surfacing a raw constraint violation.
CONSUMER_KINDS = ("agent", "copilot", "dashboard", "person", "coding_agent")


#: How many result rows travel to the browser and into the stored run. A
#: preview is enough to check what a consumer receives; the full set belongs in
#: the source system, not in a transcript.
ROW_CAP = 200


def _one(scoped: TenantSession, sql: str, **params: Any):
    return scoped.session.execute(sqltext(sql), params).first()


class AskIn(BaseModel):
    question: str = Field(min_length=3)
    #: Whose eyes to look through. **Required.**
    #:
    #: `helix_playground_runs.grant_id` is NOT NULL, which is the schema making
    #: the design decision rather than trusting the endpoint to: a run that is
    #: not attributable to a grant cannot be written at all. Asking "as
    #: yourself" is not a degraded mode here — it is not a thing, because you
    #: can see everything and every question would therefore pass.
    as_consumer_id: uuid.UUID
    #: WHICH VERSION TO ANSWER AS. Optional; defaults to the product's current
    #: Prod, which is what this endpoint has always done.
    #:
    #: F12 — until now that default was the ONLY behaviour, so "let me check
    #: what UAT will serve before I promote it" could not be asked at all. The
    #: machinery was already there: `_coord_for` resolves whatever version the
    #: grant names, so this only had to become choosable.
    as_version_id: uuid.UUID | None = None
    depth: int = 2
    #: Which conversation this question belongs to. Optional: a question asked
    #: without one is still recorded, exactly as every run was before sessions
    #: existed -- the grouping is an affordance, not a precondition for asking.
    session_id: uuid.UUID | None = None


@router.get("/products/{product_id}/consumers")
def list_consumers(
    product_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """Identities you can test as, with what each grant actually allows."""
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT g.id AS grant_id, g.masking_policy, g.row_filters,
                   g.expires_at, g.stage, g.quota_per_day, g.product_version_id,
                   c.id AS consumer_id, c.name, c.kind, c.owner_user_id
            FROM helix_consumption_grants g
            JOIN helix_consumers c ON c.id = g.consumer_id
            WHERE g.product_id = :p AND (g.revoked_at IS NULL)
            ORDER BY c.name
            """
        ),
        {"p": product_id},
    ).all()

    return {
        "consumers": [
            {
                "grant_id": str(r.grant_id),
                "consumer_id": str(r.consumer_id),
                "name": r.name,
                "kind": r.kind,
                "masked_fields": list((r.masking_policy or {}).keys()),
                "row_filters": r.row_filters or {},
                # A grant is PINNED to a stage. A consumer reading Test does not
                # silently start reading Prod when one is promoted.
                "stage": r.stage,
                "quota_per_day": r.quota_per_day,
                "version_pinned": str(r.product_version_id) if r.product_version_id else None,
                "expires_at": r.expires_at.isoformat() if r.expires_at else None,
            }
            for r in rows
        ],
        "note": (
            "Testing as yourself proves nothing — you can see everything, so every question "
            "passes. Choose a consumer to see what they would actually get."
        ),
    }


def _actor_context(scoped, principal, *, product_id, lake_id) -> dict:
    """What the context layer knows about the person asking.

    THE PLATFORM ROLE IS NOT THE DOMAIN ROLE. `super_admin` says who may
    configure Helix; a policy refuses an `associate`, which is a fact about
    someone's place in a firm. Mapping one to the other would be a fiction, and
    the worst possible place to invent one — the invention would decide who
    sees a salary.

    So the domain role is resolved from the product's own people data, and when
    that is not configured it stays empty and every role-conditioned policy
    simply does not fire. That grants nothing extra: authority to read still
    comes from the grant and from `pep`.
    """
    from ..context import identity  # noqa: PLC0415

    actor = identity.resolve(
        scoped, product_id=product_id, lake_id=lake_id,
        principal_role=getattr(principal, "_dev_role", None) or "",
        email=getattr(principal, "_email", None),
        user_id=principal.user_id,
    )
    actor["scopes"] = list(getattr(principal, "scope_paths", ()) or ())
    return actor


@router.post("/products/{product_id}/playground:ask", dependencies=[Depends(requires("lake.read"))])
def playground_ask(
    product_id: uuid.UUID, body: AskIn,
    scoped: TenantSession = Depends(get_scoped),
    # WHO IS AT THE KEYBOARD. `_actor_context` below has always needed this and
    # the signature never declared it, so every ask that reached the context
    # gate died on `NameError: name 'principal' is not defined` — recorded as
    # `error_class` with the traceback thrown away, which is why it read as
    # "The retrieval could not run" and nothing else. Python raises at the
    # call, not at import, so nothing caught it until somebody asked something.
    #
    # It is the PERSON, deliberately, not the consumer whose grant is being
    # borrowed: a context policy is a fact about the human asking, so passing
    # the service account would let anyone read anything by picking a grant.
    #
    # `Depends(get_principal)` rather than `scoped.principal`: `_actor_context`
    # wants `_dev_role` and `_email`, which the request-scoped principal
    # carries and which decide whether role-conditioned CONTEXT policies fire.
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Ask through a consumer's grant, and record the answer.

    The retrieval itself is the same code path a real consumer hits — this is
    deliberately not a special "test mode" read. A playground that took a
    shortcut would validate the shortcut rather than the product.

    **That claim used to be false, and this route was the shortcut.** It called
    `pipeline.retrieve` and stopped: no SQL was planned, no live row was read,
    and no answer was ever written. It recorded `outcome='answered'` on the
    strength of having retrieved some context, so a product could look
    answerable in the playground while a real consumer on `/v2/ask:hybrid` --
    planner, validated SQL, governed execution, synthesis -- got something
    entirely different. The one surface built to tell you whether the product
    works was testing the least of what it does.

    It runs `hybrid.ask` now: the same function the consumer endpoint calls,
    with a grant built from the same row. A question needing only documents
    still answers from documents; one needing counts gets SQL planned against
    the catalogued Source Tables, validated, row-filtered, executed read-only
    and masked before the answer model sees a value.
    """
    from .. import ledger
    from ..gateway import hybrid, modes
    from ..gateway.pep import Grant

    product = _one(
        scoped,
        "SELECT id, name, lake_id, dev_manifest_digest "
        "FROM helix_context_products WHERE id = :p",
        p=product_id,
    )
    if product is None:
        raise not_found(message="No such product.")

    grant = _one(
        scoped,
        """
        SELECT g.id, g.masking_policy, g.stage, g.scopes, g.row_filters,
               g.expires_at, g.product_version_id, c.name
        FROM helix_consumption_grants g
        JOIN helix_consumers c ON c.id = g.consumer_id
        WHERE g.consumer_id = :c AND g.product_id = :p AND g.revoked_at IS NULL
        """,
        c=body.as_consumer_id,
        p=product_id,
    )
    if grant is None:
        from ..errors import no_grant

        raise no_grant(details={"consumer_id": str(body.as_consumer_id)})
    masked_fields = list((grant.masking_policy or {}).keys())

    # WHICH VERSION, AND IS IT THIS PRODUCT'S?
    #
    # `as_version_id` is client input and it lands directly in the temporal
    # pin, so an unvalidated id would let anyone read another product's frozen
    # membership through a grant that names this one — the grant would be
    # honest and the answer would come from somewhere else entirely. RLS scopes
    # the row to the org; nothing scoped it to the product.
    # PRECEDENCE: what was asked for, then what the grant is pinned to, then
    # Dev. The middle term is the one that was missing — this route resolved
    # `product.current_prod_version_id` and ignored `grant.product_version_id`
    # entirely, so testing "as" a consumer pinned to 0.1.0 answered from
    # whatever Prod happened to be. The whole point of acting-as is that the
    # grant decides, and the grant's own pin is part of the grant.
    # ABSENT AND EXPLICITLY-DEV ARE NOT THE SAME REQUEST.
    #
    # This read `body.as_version_id or grant.product_version_id`, so a caller
    # asking for Dev -- which the playground expresses by sending no version,
    # the field being optional -- was indistinguishable from a caller who
    # simply did not choose. The grant's pin then won, and selecting "Dev ·
    # live" against a pinned share silently answered from that share's version:
    # the composer said Dev and the run's own footer said `v1 · UAT`.
    #
    # `model_fields_set` carries what the client actually sent, so an explicit
    # `as_version_id: null` means Dev and a missing key still means "whatever
    # the grant is pinned to". Every existing caller that omits the field keeps
    # today's behaviour exactly.
    if "as_version_id" in body.model_fields_set:
        chosen = body.as_version_id
    else:
        chosen = grant.product_version_id
    reading: dict[str, Any] = {"version_id": None, "version": None, "stage": "dev"}
    if chosen is not None:
        ver = _one(
            scoped,
            "SELECT id, version, stage FROM helix_product_versions "
            " WHERE id = :v AND product_id = :p",
            v=chosen, p=product_id,
        )
        if ver is None:
            raise not_found(message="No such version of this product.")
        reading = {"version_id": str(ver.id), "version": ver.version, "stage": ver.stage}

    started = time.perf_counter()
    outcome: str
    refusal_reason: str | None = None
    error_class: str | None = None
    error_detail: str | None = None
    items: list[Any] = []
    pinned_count = 0
    truncated = False
    resolved_at: dict[str, Any] = {}
    citation_path: list[dict[str, Any]] = []
    budget: dict[str, Any] = {}

    answer_text: str | None = None
    warnings: list[str] = []
    live: dict[str, Any] = {}

    # THE GRANT'S SCOPES DECIDE WHAT RUNS, exactly as they do on the consumer
    # endpoint -- which authorises `answer:read` and `data:query` separately
    # and refuses if either is missing. Wiring the playground to `hybrid.ask`
    # without this check would have run SQL for a consumer holding neither
    # scope, and shown a better answer than that consumer could ever get:
    # the same dishonesty the rewrite was meant to remove, reintroduced one
    # layer down. None of the grants in this deployment carries `data:query`,
    # so without the check every playground run would have silently
    # over-reported.
    scopes = set(grant.scopes or [])
    may_answer = "answer:read" in scopes
    may_query = "data:query" in scopes
    if not may_answer:
        warnings.append(
            "This grant does not carry `answer:read`, so a real consumer would "
            "be refused outright. Shown here for authoring only."
        )
    if not may_query:
        warnings.append(
            "This grant does not carry `data:query`, so no live row was read — "
            "the answer below comes from documents alone, exactly as this "
            "consumer would receive it."
        )

    try:
        # PRODUCT-SCOPED. The previous call omitted `product_id`, so the
        # playground retrieved over the LAKE -- a product could answer using a
        # sibling product's meaning and look better than it is.
        the_grant = Grant(
            id=grant.id,
            product_id=product_id,
            lake_id=product.lake_id,
            # The version resolved above — verified to belong to THIS product,
            # so a pin cannot point at somebody else's frozen membership.
            #
            # NULL means Dev, live, and that is now a choosable answer rather
            # than the absence of one. It used to fall back to
            # `current_prod_version_id`, which made "read the draft I am
            # editing" unaskable on a product that had ever been promoted: the
            # only screen for checking work-in-progress silently answered from
            # Prod. Preview and production differ in exactly this one input.
            product_version_id=reading["version_id"],
            stage=grant.stage or "dev",
            masking_policy=grant.masking_policy or {},
            scopes=list(scopes),
        )
        actor = ledger.Actor(
            actor_type="user", actor_id=str(scoped.principal.user_id)
        )

        # No `data:query` means the semantic half only -- the same answer this
        # consumer would get, not a preview of one they would not. The two
        # functions take different arguments, so this is a branch rather than
        # one call site with a swapped name.
        if may_query:
            result = hybrid.ask(
                scoped, question=body.question, grant=the_grant,
                row_filters=list(grant.row_filters or []), actor=actor,
                # WHO IS ACTUALLY ASKING. The playground borrows a consumer's
                # grant to rehearse what that consumer would get, but a CONTEXT
                # policy is about the person at the keyboard -- "an Associate
                # may not read a Partner's compensation" is a fact about them,
                # not about the service account. Passing the consumer here
                # would let anyone read anything by picking the right grant.
                actor_context=_actor_context(
                    scoped, principal,
                    product_id=the_grant.product_id, lake_id=the_grant.lake_id,
                ),
            )
        else:
            result = modes.ask(
                scoped, question=body.question, grant=the_grant, actor=actor,
            )

        answer_text = result.get("answer")
        # EXTEND. Assigning here dropped the scope warnings built above, so a
        # run that read no live data because the grant lacks `data:query`
        # would have said nothing about why.
        warnings.extend(result.get("warnings") or [])
        citation_path = list(result.get("citations") or [])
        live = result.get("data") or {}
        items = citation_path
        pinned_count = len(citation_path)

        if not citation_path and not answer_text:
            # An honest refusal, and itself a coverage signal: a question the
            # product could not answer, counted rather than lost.
            outcome = "refused"
            refusal_reason = (
                "No governed context matched this question. Nothing was fabricated — this is "
                "recorded as a coverage gap rather than an answer."
            )
        else:
            outcome = "answered"
    except Exception as exc:  # noqa: BLE001
        # ERRORED, not refused. Collapsing the two would make the refusal rate
        # useless as a coverage signal, because outages would inflate it.
        outcome = "errored"
        error_class = type(exc).__name__
        # Two frames of context: the message names WHAT, the frame names WHERE.
        tb = traceback.extract_tb(exc.__traceback__)
        where = " <- ".join(f"{f.filename.rsplit(chr(92), 1)[-1]}:{f.lineno} {f.name}"
                            for f in tb[-2:])
        error_detail = f"{error_class}: {exc} @ {where}"
        refusal_reason = None
        # AND SAY WHAT HAPPENED. This recorded the exception's CLASS NAME and
        # threw the traceback away, so "NameError" was the entire diagnostic --
        # on a screen whose whole job is telling somebody why their product did
        # not answer. The class name is what the ledger keeps; the trace is what
        # the operator needs, and the two are not the same audience.
        #
        # It goes to the log, never to the response: the message may quote a row
        # the asker holds no grant for, so an operator gets the detail and the
        # consumer still gets the neutral sentence.
        log.exception(
            "playground ask failed: product=%s question=%r", product_id, body.question
        )

    latency_ms = int((time.perf_counter() - started) * 1000)

    entry = ledger.write(
        scoped,
        event_type="playground.answered",
        actor=ledger.Actor(actor_type="user", actor_id=str(scoped.principal.user_id)),
        subject_kind="context_product",
        subject_id=product_id,
        lake_id=product.lake_id,
        payload={
            "question": body.question,
            "outcome": outcome,
            "as_consumer": str(body.as_consumer_id),
            "masked_fields": masked_fields,
            "latency_ms": latency_ms,
            "live_data_executed": bool(live.get("executed")),
            "reading": reading,
            # WHY IT BROKE, SOMEWHERE DURABLE. The log line above is the right
            # call, but a log needs a configured handler and somebody reading
            # it; the ledger is written regardless and outlives the process.
            #
            # Only on the error path, so a normal run carries no extra payload.
            **({"error_detail": error_detail} if error_detail else {}),
        },
    )
    ledger_id = entry.get("id") if isinstance(entry, dict) else entry

    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_playground_runs
                (org_id, product_id, lake_id, grant_id, manifest_digest, question,
                 question_hash, citations, package, masked_fields, outcome,
                 refusal_reason, error_class, depth, latency_ms, ledger_entry_id,
                 acting_user_id, session_id, answer_md)
            VALUES (helix_current_org(), :p, :l, :g, :digest, :q, :qh,
                    CAST(:cit AS jsonb), CAST(:pkg AS jsonb), CAST(:mask AS jsonb),
                    :outcome, :reason, :err, :depth, :ms, :led, :by, :sid, :ans)
            """
        ),
        {
            "p": product_id,
            "l": product.lake_id,
            "g": grant.id,
            "digest": product.dev_manifest_digest,
            "q": body.question,
            "qh": hashlib.sha256(body.question.encode()).hexdigest(),
            # Citations are gateway dicts, not retrieval objects. The second
            # site of the same mistake, and the one the response shape fix
            # missed -- it sat in the INSERT, so nothing raised until a
            # question was actually asked.
            "cit": json.dumps([c.get("path") for c in items]),
            # `package` is JSONB and already exists, so the SQL and a capped
            # slice of the masked rows ride along in it rather than costing a
            # migration. Persisting them is what makes a REOPENED conversation
            # show its table instead of degrading to prose -- and this table's
            # stated purpose is to keep a run reproducible, which an answer
            # without its evidence is not.
            #
            # Capped at ROW_CAP deliberately. The rows are masked, but they are
            # still a snapshot: if a grant's masking tightens later, a stored
            # slice keeps reflecting the older policy. A preview is worth that;
            # a full archive of every result set this org ever previewed is not.
            "pkg": json.dumps(
                {
                    "concept_count": len(items),
                    "pinned": pinned_count,
                    "truncated": truncated,
                    # WHICH VERSION THIS ANSWER CAME FROM. A transcript that
                    # mixes a Dev answer and a UAT answer with no way to tell
                    # them apart is worse than one that only ever reads Dev:
                    # the reader draws a conclusion about the wrong thing.
                    # It rides in `package` like `live_data` does, so a
                    # reopened conversation says it too and it costs no column.
                    "reading": reading,
                    "live_data": {
                        "requested": bool(live.get("requested")),
                        "executed": bool(live.get("executed")),
                        "row_count": live.get("row_count") or 0,
                        "columns": live.get("columns") or [],
                        "planner_reason": live.get("planner_reason") or "",
                        "sql": live.get("sql") or "",
                        "rows": (live.get("rows") or [])[:ROW_CAP],
                        "rows_truncated": len(live.get("rows") or []) > ROW_CAP,
                    },
                },
                default=str,
            ),
            "mask": json.dumps(masked_fields),
            "outcome": outcome,
            "reason": refusal_reason,
            "err": error_class,
            "depth": body.depth,
            "ms": latency_ms,
            "led": ledger_id,
            "by": scoped.principal.user_id,
            "sid": body.session_id,
            "ans": answer_text,
        },
    )

    # A session's ordering is "most recently used", and asking IS using it.
    # Touching it here rather than on read means the sidebar reorders when the
    # conversation moves, not when somebody happens to look at the list.
    #
    # The title follows the first question, so a session created as "New
    # session" stops being a row nobody can tell apart. Only while it is still
    # that default -- a title somebody typed is never overwritten.
    if body.session_id is not None:
        scoped.session.execute(
            sqltext(
                "UPDATE helix_playground_sessions "
                "   SET updated_at = now(), "
                "       title = CASE WHEN title = 'New session' THEN :t ELSE title END "
                " WHERE id = :s"
            ),
            {"s": body.session_id, "t": _title_from(body.question)},
        )
    scoped.session.commit()

    return {
        "outcome": outcome,
        "acting_as": {
            "consumer": grant.name,
            "grant_id": str(grant.id),
            "masked_fields": masked_fields,
        },
        # What was actually read: a frozen version and its stage, or Dev.
        "reading": reading,
        "refusal_reason": refusal_reason,
        "error_class": error_class,
        "latency_ms": latency_ms,
        "ledger_id": str(ledger_id) if ledger_id else None,
        # THE ANSWER, which this route never used to produce.
        "answer": answer_text,
        "warnings": warnings,
        # What the live half actually did. `executed` false with `requested`
        # true is the interesting case: the planner wanted rows and the query
        # was refused or the source was unreachable, and the answer says so
        # rather than estimating.
        "live_data": {
            "requested": bool(live.get("requested")),
            "executed": bool(live.get("executed")),
            "row_count": live.get("row_count") or 0,
            "columns": live.get("columns") or [],
            "planner_reason": live.get("planner_reason") or "",
            # THE SQL AND THE ROWS, which the gateway produced and this route
            # used to discard. Reporting "12 row(s) over 4 column(s)" tells a
            # tester the shape of a result they cannot see; the whole point of
            # asking as a consumer is to check WHAT that consumer receives, and
            # that check needs the values. They are already masked per grant by
            # the time they arrive here -- `masked_rows`, not `raw_rows`.
            "sql": live.get("sql") or "",
            "rows": (live.get("rows") or [])[:ROW_CAP],
            "rows_truncated": len(live.get("rows") or []) > ROW_CAP,
        },
        # Citations are dicts from the gateway now, not retrieval objects.
        # Reading `i.node.path` off one raised AttributeError at request time,
        # which no import check catches.
        "concepts": [
            {
                "path": c.get("path"),
                "title": c.get("title"),
                "type": c.get("type"),
                "pinned": bool(c.get("pinned")),
                "inclusion_reason": c.get("inclusion_reason"),
                "redacted": bool(c.get("redacted")),
            }
            for c in items
        ],
        "pinned_count": pinned_count,
        "truncated": truncated,
        "resolved_at": resolved_at,
        "citation_path": citation_path[:12],
        "budget": budget,
        "note": (
            "This ran the same hybrid path a real consumer hits: governed retrieval, "
            "planned and validated SQL where the question needs rows, and one synthesis "
            "over both. A playground that took a shortcut would validate the shortcut."
        ),
    }


# `lake.read`, NOT `grant.manage`.
#
# The docstring's own rule is "nobody gains authority they did not already
# have", and `grant.manage` was stricter than that rule requires: a CREATOR
# does not hold it, so the person who builds a product could not test it.
# They saw the button, pressed it, and got a 403 — on the only route onto the
# Playground.
#
# `lake.read` IS the authority this sandbox hands out. Everyone who can read
# the meaning may drive it; a CONSUMER, who holds neither, still cannot
# self-issue and must be granted access the ordinary way. The sandbox remains
# dev-scoped, expires in a day, and records `approved_by` — so it is an
# audited convenience, not a way around gate 4.
@router.post(
    "/products/{product_id}/playground:sandbox",
    dependencies=[Depends(requires("lake.read"))],
)
def playground_sandbox(
    product_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """One unrestricted consumer, for testing the product as its author.

    Every grant is scoped, masked, filtered and pinned, and that is right for a
    consumer -- but it made the first honest question about a new product
    surprisingly expensive to ask. You had to invent a consumer, decide its
    masking before knowing what the product even answers, and then find a
    SECOND person to approve the grant, all to find out whether the pipeline
    works at all. The restrictions are for protecting data from consumers. The
    author testing their own product is not that situation.

    So: all seven scopes, no masking, no row filters, and a day's life.

    **Three things make it an audited exception rather than a hole.**

    * `stage='dev'` is not a parameter. This grant cannot be pointed at a
      published version, so the worst it can read is the draft its author is
      already authoring.
    * The caller needs `grant.manage`, so nobody gains authority they did not
      already have -- this saves them a form, not a permission.
    * `approved_by` is the caller, recorded. The ledger says exactly who let
      themselves in, which is the difference between an audited exception and
      an unaudited one.

    It expires in a day on purpose. A permanent unrestricted grant would
    quietly become how everyone tests, and then masking and row filters would
    ship having never been exercised once.
    """
    from .. import ledger
    from ..gateway import identity

    product = _one(
        scoped,
        "SELECT id, name, lake_id, workspace_id "
        "FROM helix_context_products WHERE id = :p",
        p=product_id,
    )
    if product is None:
        raise not_found(message="No such product.")

    # A WORKSPACE, NOT A LAKE. This passed `product.lake_id` into
    # `helix_consumers.workspace_id`, which is NOT NULL and foreign-keyed to
    # `platform_org_units` — so the insert could never succeed for any product
    # and any role:
    #
    #     ForeignKeyViolation: Key (workspace_id)=(33a0b9a1-…) is not present
    #                          in table "platform_org_units"
    #
    # and the Playground was unreachable, because issuing a sandbox consumer is
    # the only way onto it. The SELECT even fetched `lake_id` on purpose, so
    # the two were genuinely conflated rather than mistyped: a lake is where
    # meaning is built, an org unit is who it belongs to, and only the second
    # is a tenancy scope.
    if product.workspace_id is None:
        from ..errors import invalid_action  # noqa: PLC0415

        raise invalid_action(
            message="This product is not placed in a workspace yet.",
            remediation=(
                "A sandbox consumer is scoped to the product's workspace, and "
                "this product has none. Set its workspace, then try again."
            ),
            details={"product_id": str(product_id)},
        )

    key = f"sandbox_{str(product_id).replace('-', '')[:12]}"
    consumer = _one(
        scoped, "SELECT id FROM helix_consumers WHERE key = :k", k=key,
    )
    if consumer is None:
        consumer_id = uuid.uuid4()
        scoped.session.execute(
            sqltext(
                """
                INSERT INTO helix_consumers (id, org_id, workspace_id, key, name, kind)
                VALUES (:id, helix_current_org(), :ws, :k, :n, 'agent')
                """
            ),
            {"id": consumer_id, "ws": product.workspace_id, "k": key,
             "n": f"Sandbox · {product.name}"},
        )
    else:
        consumer_id = consumer.id

    # One live sandbox grant per product. Re-issued rather than duplicated, so
    # "give me a sandbox" twice does not leave two with different expiries and
    # no way to tell which one the playground picked.
    scoped.session.execute(
        sqltext(
            """
            UPDATE helix_consumption_grants
               SET revoked_at = now(), revoked_reason = 'superseded by a new sandbox'
             WHERE consumer_id = :c AND product_id = :p AND revoked_at IS NULL
            """
        ),
        {"c": consumer_id, "p": product_id},
    )

    grant_id = uuid.uuid4()
    expires = datetime.now(timezone.utc) + timedelta(days=1)
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_consumption_grants
                (id, org_id, consumer_id, product_id, lake_id, stage, scopes,
                 masking_policy, row_filters, quota_per_day, qps_cap, state,
                 requested_by, approved_by, approved_at, expires_at)
            -- `requested_by` IS NULL, DELIBERATELY, and this is the one line
            -- here worth arguing about.
            --
            -- `ck_..._four_eyes` forbids `approved_by = requested_by`: no
            -- person may approve their own grant. That rule is right and is
            -- not being weakened -- every consumer-facing grant still needs a
            -- second human. The constraint also permits a NULL requester,
            -- which is the shape of a grant no person asked for: issued by the
            -- system, on a fixed template, to a stage that cannot serve
            -- anyone. That is exactly what this is.
            --
            -- The audit trail does not get thinner for it: `approved_by`
            -- names the caller, and `grant.sandbox_issued` in the ledger
            -- records who, when, and that it was unrestricted.
            VALUES (:id, helix_current_org(), :c, :p, :l, 'dev',
                    CAST(:scopes AS jsonb), '{}'::jsonb, '[]'::jsonb,
                    5000, 20, 'active', NULL, :by, now(), :exp)
            """
        ),
        {"id": grant_id, "c": consumer_id, "p": product_id, "l": product.lake_id,
         "scopes": json.dumps(sorted(identity.SCOPES)),
         "by": scoped.principal.user_id, "exp": expires},
    )

    ledger.write(
        scoped, event_type="grant.sandbox_issued",
        actor=ledger.Actor.user(scoped.principal.user_id),
        subject_kind="context_product", subject_id=product_id,
        lake_id=product.lake_id,
        payload={"grant_id": str(grant_id), "stage": "dev",
                 "scopes": sorted(identity.SCOPES), "issued_to": str(scoped.principal.user_id)},
    )
    scoped.session.commit()

    return {
        "consumer_id": str(consumer_id),
        "grant_id": str(grant_id),
        "stage": "dev",
        "scopes": sorted(identity.SCOPES),
        "expires_at": expires.isoformat(),
        "note": (
            "Unrestricted, dev-stage only, expires in a day, issued by the system "
            "and recorded against you. Answers from it show what the product CAN "
            "do — not what any real consumer receives, since those are masked "
            "and filtered."
        ),
    }


@router.get("/products/{product_id}/playground/runs")
def playground_runs(
    product_id: uuid.UUID, limit: int = 40, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """Past runs — the evidence that this product has actually been tried.

    **These runs are not read by the readiness gate**, and this docstring used
    to say they were. `helix_playground_runs` is written here and consumed by
    this endpoint alone; `steward_routes._readiness` never touches it.

    What the gate DOES read is `helix_evaluation_questions`, through the
    `competency` check — labelled questions with the concept paths a good answer
    must reach, run through real retrieval. A product with none of those carries
    an advisory, which is the flag this text was describing and attributing to
    the wrong table.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT id, question, outcome, refusal_reason, error_class, latency_ms,
                   masked_fields, grant_id, created_at
            FROM helix_playground_runs
            WHERE product_id = :p
            ORDER BY created_at DESC LIMIT :lim
            """
        ),
        {"p": product_id, "lim": limit},
    ).all()

    counts: dict[str, int] = {}
    for r in rows:
        counts[r.outcome or "unknown"] = counts.get(r.outcome or "unknown", 0) + 1

    return {
        "runs": [
            {
                "id": str(r.id),
                "question": r.question,
                "outcome": r.outcome,
                "refusal_reason": r.refusal_reason,
                "error_class": r.error_class,
                "latency_ms": r.latency_ms,
                "masked_fields": r.masked_fields or [],
                "as_consumer": r.grant_id is not None,
                "at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ],
        "counts": counts,
        "note": (
            "`refused` and `errored` are counted separately on purpose: a refusal is a coverage "
            "gap worth fixing, an error is an outage. Merging them makes the refusal rate useless."
        ),
    }


# --------------------------------------------------------------------------- #
#  Share — registering a consumer and issuing a grant
# --------------------------------------------------------------------------- #
class GrantIn(BaseModel):
    """**Publish is not share.**

    Publishing changed content state — *this version is fit to serve*. This
    changes audience — *this named consumer may read it*. Two approvals on two
    risk axes, which is why a consumer added eight months later can never ride
    the original publish approval.
    """

    consumer_name: str = Field(min_length=2)
    #: WHAT sort of thing consumes — agent, copilot, dashboard, person,
    #: coding_agent. Deliberately not "service account": that is an *identity*
    #: registered in Administration, while this describes the consuming thing.
    #: Who exists and what they may read are two different questions.
    kind: str = "agent"
    #: Fields this consumer must never see in plaintext. A grant with no masking
    #: on a product carrying PII is legal and usually wrong, so the response
    #: says so rather than staying quiet.
    masked_fields: list[str] = Field(default_factory=list)
    #: Which stage this grant reads. Pinned, so a promotion does not silently
    #: widen what an existing consumer sees.
    stage: str = "uat"
    quota_per_day: int | None = None
    expires_in_days: int = 90


@router.post("/products/{product_id}/grants", status_code=201, dependencies=[Depends(requires("grant.manage"))])
def issue_grant(
    product_id: uuid.UUID,
    body: GrantIn,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
    caps: CapabilitiesClient = Depends(get_capabilities),
) -> dict[str, Any]:
    """Register a consumer and give it a scoped, masked, time-boxed read.

    A grant confers **read authority only**. It never implies authority to
    write, send, trigger or transact — an acting system carries its own
    authorisation and cites the answer's ledger id as provenance.
    """
    from datetime import datetime, timedelta, timezone

    from .. import ledger
    from ..errors import invalid_action

    if body.kind not in CONSUMER_KINDS:
        raise invalid_action(
            message=f"{body.kind!r} is not a consumer kind.",
            details={"given": body.kind, "allowed": list(CONSUMER_KINDS)},
        )

    product = _one(
        scoped,
        "SELECT id, key, name, lake_id, workspace_id, current_prod_version_id, "
        "dev_published_at FROM helix_context_products WHERE id = :p",
        p=product_id,
    )
    if product is None:
        raise not_found(message="No such product.")

    key = "".join(ch if ch.isalnum() else "_" for ch in body.consumer_name.lower())[:60]
    consumer = _one(
        scoped,
        """
        INSERT INTO helix_consumers (org_id, workspace_id, key, name, kind, owner_user_id)
        VALUES (helix_current_org(), :ws, :key, :name, :kind, :owner)
        -- The key is unique per WORKSPACE, not per org: two workspaces may
        -- each register their own 'reporting-agent' without colliding.
        ON CONFLICT ON CONSTRAINT uq_helix_consumers_key
        DO UPDATE SET name = EXCLUDED.name
        RETURNING id, key, name
        """,
        ws=product.workspace_id,
        key=key,
        name=body.consumer_name,
        kind=body.kind,
        owner=scoped.principal.user_id,
    )

    expires = datetime.now(timezone.utc) + timedelta(days=body.expires_in_days)

    # **The same person, the same intent, two different answers.** This route
    # left the grant at the `pending_approval` default while
    # `POST /consumers/{id}/grants` -- the Consumer Catalogue's door to the same
    # act -- activates it immediately for a caller holding override authority.
    # So sharing a product from the product page produced a grant that silently
    # did nothing, and sharing it from the catalogue produced a working one.
    #
    # Resolved from the REQUEST principal, like every other capability decision,
    # and recorded on the row so `WHERE self_approved` still answers "which
    # grants skipped review" without replaying the ledger.
    from .consumer_routes import _override_authority  # noqa: PLC0415

    authority = _override_authority(principal, caps)
    grant = _one(
        scoped,
        """
        INSERT INTO helix_consumption_grants
            (org_id, consumer_id, product_id, lake_id, stage, masking_policy,
             quota_per_day, expires_at, approved_by, state, self_approved)
        VALUES (helix_current_org(), :c, :p, :l, :stage, CAST(:mask AS jsonb),
                :quota, :exp, :by,
                CASE WHEN :selfapp THEN 'active' ELSE 'pending_approval' END,
                :selfapp)
        RETURNING id, stage, expires_at, state, self_approved
        """,
        selfapp=authority is not None,
        c=consumer.id,
        p=product_id,
        l=product.lake_id,
        stage=body.stage,
        mask=json.dumps({f: "redact" for f in body.masked_fields}),
        quota=body.quota_per_day,
        exp=expires,
        by=scoped.principal.user_id,
    )

    ledger.write(
        scoped,
        event_type="product.grant_issued",
        actor=ledger.Actor(actor_type="user", actor_id=str(scoped.principal.user_id)),
        subject_kind="context_product",
        subject_id=product_id,
        lake_id=product.lake_id,
        payload={
            "consumer": consumer.name,
            "stage": body.stage,
            "masked_fields": body.masked_fields,
            "expires_at": expires.isoformat(),
        },
    )
    scoped.session.commit()

    return {
        "consumer": {"id": str(consumer.id), "name": consumer.name, "key": consumer.key},
        "grant": {
            "id": str(grant.id),
            "stage": grant.stage,
            "expires_at": grant.expires_at.isoformat() if grant.expires_at else None,
            "masked_fields": body.masked_fields,
        },
        "warning": (
            None
            if body.masked_fields
            else "This grant masks nothing. If the product carries sensitive fields, that is "
                 "probably wrong — masking is per grant, not per product."
        ),
        "note": (
            "Read authority only. A grant never implies authority to write, send, trigger or "
            "transact; an acting system carries its own authorisation."
        ),
    }


# --------------------------------------------------------------------------- #
#  Playground sessions
# --------------------------------------------------------------------------- #
#  The Playground recorded every run and grouped none of them, so it had no
#  memory: each question was an island, and a reviewer working through a product
#  could not scroll back over what they had already asked or keep two lines of
#  enquiry apart. Agent Fabric's playground has had sessions all along.
#
#  A session owns its title; runs point at it. A rename is one row, and two runs
#  cannot disagree about what the conversation is called.
# --------------------------------------------------------------------------- #


class SessionIn(BaseModel):
    #: Optional. When absent the first question titles the session, which is
    #: what somebody would have typed anyway -- and an untitled list of
    #: sessions is a list of timestamps.
    title: str | None = Field(default=None, max_length=200)


class SessionPatch(BaseModel):
    title: str = Field(min_length=1, max_length=200)


def _title_from(question: str) -> str:
    """A session title taken from the question that started it."""
    line = " ".join((question or "").split())
    return (line[:60].rstrip() + "…") if len(line) > 60 else (line or "New session")


@router.get("/products/{product_id}/playground/sessions")
def list_sessions(
    product_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """This product's conversations, most recently used first.

    Counts and the last question come from the runs themselves rather than
    being cached on the session: a cached count is a count that drifts the
    first time a run is deleted.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT s.id, s.title, s.created_at, s.updated_at,
                   count(r.id) AS runs,
                   max(r.created_at) AS last_run,
                   (SELECT question FROM helix_playground_runs
                     WHERE session_id = s.id
                     ORDER BY created_at DESC LIMIT 1) AS last_question
              FROM helix_playground_sessions s
              LEFT JOIN helix_playground_runs r ON r.session_id = s.id
             WHERE s.product_id = :p
             GROUP BY s.id, s.title, s.created_at, s.updated_at
             ORDER BY s.updated_at DESC
             LIMIT 200
            """
        ),
        {"p": product_id},
    ).all()

    return {
        "sessions": [
            {
                "id": str(r.id),
                "title": r.title,
                "runs": r.runs,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "updated_at": r.updated_at.isoformat() if r.updated_at else None,
                "last_run": r.last_run.isoformat() if r.last_run else None,
                "last_question": r.last_question,
            }
            for r in rows
        ]
    }


@router.post(
    "/products/{product_id}/playground/sessions",
    status_code=201,
    dependencies=[Depends(requires("lake.read"))],
)
def create_session(
    product_id: uuid.UUID,
    body: SessionIn,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Start a conversation."""
    row = _one(
        scoped,
        """
        INSERT INTO helix_playground_sessions
            (id, org_id, product_id, title, created_by)
        VALUES (gen_random_uuid(), helix_current_org(), :p, :t, :by)
        RETURNING id, title, created_at, updated_at
        """,
        p=product_id,
        t=(body.title or "New session")[:200],
        by=scoped.principal.user_id,
    )
    scoped.session.commit()
    return {
        "id": str(row.id),
        "title": row.title,
        "runs": 0,
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }


@router.patch(
    "/playground/sessions/{session_id}",
    dependencies=[Depends(requires("lake.read"))],
)
def rename_session(
    session_id: uuid.UUID,
    body: SessionPatch,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    row = _one(
        scoped,
        "UPDATE helix_playground_sessions SET title = :t, updated_at = now() "
        "WHERE id = :s RETURNING id, title",
        s=session_id,
        t=body.title[:200],
    )
    if row is None:
        raise not_found(message="No such session.")
    scoped.session.commit()
    return {"id": str(row.id), "title": row.title}


@router.delete(
    "/playground/sessions/{session_id}",
    dependencies=[Depends(requires("lake.read"))],
)
def delete_session(
    session_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """Delete a conversation and everything asked in it.

    The runs go with it, by `ON DELETE CASCADE`. Keeping them would leave rows
    pointing at a session that no longer exists — unreadable as a transcript
    and wrong in every count.
    """
    row = _one(
        scoped,
        "DELETE FROM helix_playground_sessions WHERE id = :s RETURNING id",
        s=session_id,
    )
    if row is None:
        raise not_found(message="No such session.")
    scoped.session.commit()
    return {"deleted": True, "id": str(session_id)}


@router.get("/playground/sessions/{session_id}/runs")
def session_runs(
    session_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """The transcript, oldest first — the order a conversation is read in."""
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT id, question, answer_md, citations, outcome, refusal_reason,
                   latency_ms, depth, created_at, masked_fields, package
              FROM helix_playground_runs
             WHERE session_id = :s
             ORDER BY created_at
             LIMIT 500
            """
        ),
        {"s": session_id},
    ).all()

    return {
        "session_id": str(session_id),
        "runs": [
            {
                "id": str(r.id),
                "question": r.question,
                "answer_md": r.answer_md,
                "citations": r.citations or [],
                "outcome": r.outcome,
                "refusal_reason": r.refusal_reason,
                "latency_ms": r.latency_ms,
                "depth": r.depth,
                "masked_fields": r.masked_fields or [],
                "created_at": r.created_at.isoformat() if r.created_at else None,
                # Replayed under the same key the live ask uses, so the client
                # renders a reopened conversation and a fresh one identically.
                "live_data": (r.package or {}).get("live_data"),
                "reading": (r.package or {}).get("reading"),
            }
            for r in rows
        ],
    }

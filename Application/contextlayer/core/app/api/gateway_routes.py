"""REST v2 — the consumption surface, and the only door to a context product.

Everything a consuming agent touches is here, and every operation passes the
same enforcement point. The cheapest path for an agent is therefore also the
most governed one, which is the only arrangement that survives contact with a
team under deadline.

**Versioned at `/v2`** because this is a published contract with outside
consumers. Breaking it silently is not an option available to us, so the version
is in the path rather than in a header nobody sets.

**Bearer tokens, never a product token.** Authentication resolves a service
account and its frozen scopes. There is no query parameter, header or body field
that lets a caller name a product they hold no grant for.

Both consumption modes live here:

* **Mode 1 · `ask`** — room service. One tool, the whole pipeline server-side,
  `{answer, citations, confidence, product_version, ledger_id}`. Ninety percent
  of consumers need nothing else.
* **Hybrid · `ask-hybrid`** — the same cited context plus current source rows.
  The bound model authors SQL; catalogue/FK validation, CBAC filters, read-only
  execution and masking decide whether that proposal may become data.
* **Mode 2 · primitives** — the buffet. `index`, `search`, `get_concept`,
  `traverse`. Their model does the thinking; the same policy door applies.

The one write a consumer has is a **vote**. Not an edit — a signal.
"""

from __future__ import annotations

import time
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Header, Request, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import text as sqltext

from ..db.session import Principal, TenantSession, unit_of_work
from ..errors import HelixError
from ..gateway import dataquery, identity, modes, pep
from ..ledger import Actor
from .deps import get_consumer_scoped

router = APIRouter(prefix="/v2", tags=["consumption"])


# --------------------------------------------------------------------------- #
#  Authentication
# --------------------------------------------------------------------------- #
class TokenRequest(BaseModel):
    """OAuth 2.0 client credentials.

    `grant_type` is accepted and validated rather than ignored: a client library
    that sends the wrong one should be told, not silently accommodated into a
    habit that breaks when we add a second flow.
    """

    grant_type: str = Field(default="client_credentials")
    client_id: str = Field(min_length=8, max_length=200)
    client_secret: str = Field(min_length=8, max_length=400)
    #: Optional. Omitted, the token is pinned to whatever stage the account's
    #: grants cover — a consumer with only Test grants cannot accidentally
    #: obtain a Prod-looking token.
    stage: str | None = None
    expires_in: int = Field(default=identity.DEFAULT_TTL_SECONDS, ge=60, le=86_400)


def _consumer(request: Request, scoped: TenantSession) -> identity.ConsumerPrincipal:
    """Resolve the bearer token, or refuse with a reason a developer can act on."""
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        raise identity.ConsumerDenied(
            "consumption.no_credentials",
            "This endpoint requires a bearer token.",
            "POST /v2/oauth/token with your client id and secret, then send "
            "'Authorization: Bearer <token>'.",
        )
    return identity.resolve_token(scoped, auth.split(" ", 1)[1].strip())


async def _token_request(request: Request) -> TokenRequest:
    """The client-credentials request in any form OAuth allows (G7): a form body (RFC 6749 §4.4) with the client
    authenticated in it or by HTTP Basic (§2.3.1), or a JSON body. The discovery document has always advertised
    client_secret_basic and client_secret_post; only JSON used to work, so standard OAuth clients failed."""
    import base64  # noqa: PLC0415
    from urllib.parse import unquote_plus  # noqa: PLC0415

    from pydantic import ValidationError  # noqa: PLC0415

    ctype = request.headers.get("content-type", "")
    try:
        if "application/x-www-form-urlencoded" in ctype or "multipart/form-data" in ctype:
            data: dict[str, Any] = {k: v for k, v in (await request.form()).items() if isinstance(v, str)}
        else:
            data = await request.json() if (await request.body()) else {}
    except Exception:  # noqa: BLE001 -- an unreadable body is the client's error, said plainly below
        data = {}
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("basic "):
        try:
            client_id, _, client_secret = base64.b64decode(auth[6:].strip()).decode().partition(":")
        except Exception:  # noqa: BLE001
            client_id = client_secret = ""
        data.setdefault("client_id", unquote_plus(client_id))
        data.setdefault("client_secret", unquote_plus(client_secret))
    if isinstance(data.get("expires_in"), str) and data["expires_in"].isdigit():
        data["expires_in"] = int(data["expires_in"])
    try:
        return TokenRequest(**data)
    except ValidationError as exc:
        raise HelixError(code="consumption.invalid_request", status=400,
                         message="The token request is missing or has invalid fields.",
                         remediation="Send grant_type=client_credentials with client_id and client_secret, as a form "
                                     "body, with HTTP Basic, or as JSON.") from exc


@router.post("/oauth/token")
async def issue_token(
    request: Request,
    response: Response,
    x_helix_org: str | None = Header(default=None, alias="X-Helix-Org"),
) -> dict[str, Any]:
    """Exchange the ID card for a day pass.

    Deliberately **unauthenticated by the platform's human session** — this is
    how a machine authenticates, and requiring a human session first would make
    every headless consumer impossible. The client secret is the credential.
    """
    body = await _token_request(request)
    if body.grant_type != "client_credentials":
        raise HelixError(
            code="consumption.unsupported_grant_type", status=400,
            message=f"{body.grant_type!r} is not supported.",
            remediation="Use grant_type=client_credentials. Machines "
                        "authenticate directly against Helix; the enterprise "
                        "IdP authenticates humans.",
        )

    from fastapi.concurrency import run_in_threadpool  # noqa: PLC0415

    token = await run_in_threadpool(_mint_for, body)
    # Told, not implied. A cache that outlives the token produces 401s that look
    # like an outage.
    response.headers["Cache-Control"] = "no-store"
    return token


def _mint_for(body: TokenRequest) -> dict[str, Any]:
    # The org is resolved from the client id itself, so a caller cannot mint a
    # token into an org it does not belong to by setting a header.
    with unit_of_work(Principal(
        user_id=uuid.UUID(int=0),
        org_id=_org_for_client(body.client_id),
        scope_paths=("root",), actor_kind="system",
    )) as scoped:
        try:
            token = identity.mint_token(
                scoped, client_id=body.client_id,
                client_secret=body.client_secret,
                ttl_seconds=body.expires_in, stage=body.stage,
            )
        except identity.ConsumerDenied as exc:
            raise HelixError(code=exc.code, status=401, message=exc.message,
                             remediation=exc.remediation) from exc
    return token


def _org_for_client(client_id: str) -> uuid.UUID:
    """Which org a client id belongs to, read without a tenant context.

    The one deliberate exception to tenant scoping, and it has to be: the token
    endpoint is the moment BEFORE we know who is calling. It reads exactly one
    column from one row by a unique key and returns no data — a caller learns
    only whether authentication then succeeds, which they were about to find
    out anyway.
    """
    from ..db.session import get_engine

    # A definer function (0086): the app role has no tenant context here, so it may not read the table itself.
    with get_engine().connect() as c:
        org = c.execute(sqltext("SELECT helix_org_for_client(:c)"), {"c": client_id}).scalar()
    if org is None:
        # The same refusal the wrong secret produces, so client ids cannot be
        # enumerated by comparing error messages.
        raise HelixError(
            code="consumption.invalid_client", status=401,
            message="Client authentication failed.",
            remediation="Check the client id and secret.",
        )
    return org


# --------------------------------------------------------------------------- #
#  Discovery — what may I read?
# --------------------------------------------------------------------------- #
@router.get("/consume/products")
def my_products(
    request: Request, scoped: TenantSession = Depends(get_consumer_scoped)
) -> dict[str, Any]:
    """Every product this token may read, with the policy that applies.

    Returned so an agent can orient without guessing, and so a developer
    debugging a 403 can see the grant they actually hold rather than the one
    they believe they hold.
    """
    consumer = _consumer(request, scoped)
    out = []
    for g in consumer.grants:
        # THE VERSION THIS GRANT IS PINNED TO, in the same query. A consumer
        # picking a product needs to know which release answers for it -- the
        # id was already in the grant and only the readable number was missing.
        # LEFT JOIN rather than a second round trip, and rather than N+1 of
        # them once a credential holds several grants.
        row = scoped.session.execute(
            sqltext("SELECT p.name, p.description, v.version AS version "
                    "  FROM helix_context_products p "
                    "  LEFT JOIN helix_product_versions v ON v.id = :vid "
                    " WHERE p.org_id = :org AND p.id = :id"),
            {"org": consumer.org_id, "id": g["product_id"],
             "vid": g.get("product_version_id")},
        ).first()
        masking = pep.MaskingPolicy(g.get("masking_policy") or {})
        out.append({
            "product_id": str(g["product_id"]),
            "name": row.name if row else "(unavailable)",
            "description": row.description if row else None,
            "stage": g.get("stage"),
            #: Which release answers, and whether it is fixed. An unpinned grant
            #: follows its stage, so a version number would be a promise the
            #: grant does not make.
            "product_version_id": (str(g["product_version_id"])
                                   if g.get("product_version_id") else None),
            "version": (row.version if row else None) if g.get("product_version_id") else None,
            "pinned": bool(g.get("product_version_id")),
            "scopes": g.get("scopes") or [],
            # The policy is disclosed, not hidden. A consumer that knows
            # salaries come back banded writes better prompts than one that
            # discovers it from a confusing answer.
            "policy": masking.describe(),
            "row_filters": [
                f"{f.get('field')} {f.get('op','=')} {f.get('value')}"
                for f in (g.get("row_filters") or [])
            ],
            "daily_quota": g.get("quota_per_day"),
            "expires_at": g["expires_at"].isoformat() if g.get("expires_at") else None,
        })
    return {"products": out, "stage": consumer.stage,
            "consumer": consumer.name, "scopes": sorted(consumer.scopes)}


# --------------------------------------------------------------------------- #
#  Mode 1 · ask
# --------------------------------------------------------------------------- #
class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    product_id: uuid.UUID
    #: Idempotency: a retried question must not bill twice or produce two
    #: ledger entries that look like two different questions.
    idempotency_key: str | None = Field(default=None, max_length=200)


@router.post("/consume/ask")
def ask(
    body: AskRequest, request: Request, scoped: TenantSession = Depends(get_consumer_scoped)
) -> dict[str, Any]:
    """One tool. The whole pipeline runs server-side."""
    started = time.monotonic()
    consumer = _consumer(request, scoped)
    decision = pep.authorise(scoped, consumer, product_id=body.product_id,
                             scope="answer:read")

    if not decision.allowed:
        pep.record_call(scoped, consumer, surface="rest_v2", operation="ask",
                        outcome="refused", product_id=body.product_id)
        # The refusal decides its own status and carries its retry hint —
        # see `Decision.as_error`. Hard-coding 403 here told a rate-limited
        # client "forbidden" and threw away the one number that would have
        # helped it.
        raise decision.as_error()

    grant = decision.as_grant()
    result = modes.ask(
        scoped, question=body.question, grant=grant,
        actor=Actor("service_account", str(consumer.service_account_id)),
        request_id=body.idempotency_key,
    )

    ms = int((time.monotonic() - started) * 1000)
    pep.record_call(
        scoped, consumer, surface="rest_v2", operation="ask",
        outcome=result.get("outcome", "answer"), product_id=body.product_id,
        grant_id=grant.id, latency_ms=ms, actions=decision.actions,
        ledger_entry_id=(uuid.UUID(result["ledger_id"])
                         if result.get("ledger_id") else None),
    )
    result["latency_ms"] = ms
    return result


class HybridAskRequest(BaseModel):
    """A question that may require both accepted meaning and current rows."""

    question: str = Field(min_length=1, max_length=4000)
    product_id: uuid.UUID
    idempotency_key: str | None = Field(default=None, max_length=200)

    @field_validator("question")
    @classmethod
    def meaningful_question(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("question must contain non-whitespace text")
        return value


@router.post("/consume/ask-hybrid")
def ask_hybrid(
    body: HybridAskRequest, request: Request,
    scoped: TenantSession = Depends(get_consumer_scoped),
) -> dict[str, Any]:
    """Answer from documents/policies and governed live PostgreSQL together.

    This operation needs both authorities.  ``answer:read`` alone must not
    become an implicit database grant, and ``data:query`` alone must not expose
    document meaning through a synthesised answer.
    """
    started = time.monotonic()
    consumer = _consumer(request, scoped)
    answer_decision = pep.authorise(
        scoped, consumer, product_id=body.product_id, scope="answer:read"
    )
    data_decision = pep.authorise(
        scoped, consumer, product_id=body.product_id, scope="data:query"
    )
    for decision in (answer_decision, data_decision):
        if not decision.allowed:
            pep.record_call(
                scoped, consumer, surface="rest_v2", operation="ask_hybrid",
                outcome="refused", product_id=body.product_id,
            )
            raise decision.as_error()

    from ..gateway import hybrid  # noqa: PLC0415

    grant = answer_decision.as_grant()
    result = hybrid.ask(
        scoped, question=body.question, grant=grant,
        row_filters=data_decision.row_filters,
        actor=Actor("service_account", str(consumer.service_account_id)),
        request_id=body.idempotency_key,
        # A consumer has no human role, and inventing one would be worse than
        # having none: a policy conditioned on `role` must simply not fire
        # rather than fire on a guess. What it DOES carry is its identity and
        # stage, which a policy can legitimately condition on.
        actor_context={
            "actor_kind": "service_account",
            "consumer_id": str(consumer.service_account_id),
            "stage": grant.stage,
        },
    )
    ms = int((time.monotonic() - started) * 1000)
    pep.record_call(
        scoped, consumer, surface="rest_v2", operation="ask_hybrid",
        outcome=result.get("outcome", "answer"), product_id=body.product_id,
        grant_id=grant.id, latency_ms=ms,
        actions=answer_decision.actions + data_decision.actions,
        ledger_entry_id=(uuid.UUID(result["ledger_id"])
                         if result.get("ledger_id") else None),
    )
    result["latency_ms"] = ms
    return result


# --------------------------------------------------------------------------- #
#  Mode 2 · primitives
# --------------------------------------------------------------------------- #
def _primitive(
    request: Request, scoped: TenantSession, product_id: uuid.UUID,
    scope: str, operation: str,
):
    """Shared door for every primitive.

    One function rather than four copies: a policy check duplicated per endpoint
    is a policy check that will differ per endpoint the first time one is edited.
    """
    started = time.monotonic()
    consumer = _consumer(request, scoped)
    decision = pep.authorise(scoped, consumer, product_id=product_id, scope=scope)
    if not decision.allowed:
        pep.record_call(scoped, consumer, surface="rest_v2", operation=operation,
                        outcome="refused", product_id=product_id)
        # The refusal decides its own status and carries its retry hint —
        # see `Decision.as_error`. Hard-coding 403 here told a rate-limited
        # client "forbidden" and threw away the one number that would have
        # helped it.
        raise decision.as_error()
    return consumer, decision, started


@router.get("/consume/products/{product_id}/index")
def product_index(
    product_id: uuid.UUID, request: Request,
    scoped: TenantSession = Depends(get_consumer_scoped),
) -> dict[str, Any]:
    """The product's table of contents — where the bundle's index surfaces."""
    consumer, decision, started = _primitive(
        request, scoped, product_id, "index:read", "index")
    out = modes.index(scoped, grant=decision.as_grant())
    pep.record_call(scoped, consumer, surface="rest_v2", operation="index",
                    outcome="answer", product_id=product_id,
                    grant_id=decision.as_grant().id,
                    latency_ms=int((time.monotonic() - started) * 1000))
    return out


@router.get("/consume/products/{product_id}/metrics")
def product_metrics(
    product_id: uuid.UUID, request: Request,
    scoped: TenantSession = Depends(get_consumer_scoped),
) -> dict[str, Any]:
    """The certified metrics registry — every approved number with its recipe.

    Added because it existed on MCP and nowhere else, which made "the same
    governed contract behind every transport" untrue depending on how a consumer
    connected. An agent could read the sanctioned formula for a metric; a REST
    consumer building a dashboard could not, and would compute its own — which
    is precisely the divergence the registry exists to prevent.

    Same scope as the index (`index:read`): the registry is a table of contents
    over metrics, it carries recipes rather than values, and reading a formula
    is not reading a number.
    """
    consumer, decision, started = _primitive(
        request, scoped, product_id, "index:read", "metrics")
    out = modes.metrics(scoped, grant=decision.as_grant())
    pep.record_call(scoped, consumer, surface="rest_v2", operation="metrics",
                    outcome="answer", product_id=product_id,
                    grant_id=decision.as_grant().id,
                    latency_ms=int((time.monotonic() - started) * 1000))
    return out


@router.get("/consume/products/{product_id}/search")
def product_search(
    product_id: uuid.UUID, q: str, request: Request, limit: int = 10,
    scoped: TenantSession = Depends(get_consumer_scoped),
) -> dict[str, Any]:
    consumer, decision, started = _primitive(
        request, scoped, product_id, "search:read", "search")
    out = modes.search(scoped, query=q, grant=decision.as_grant(),
                       limit=min(limit, 50))
    pep.record_call(scoped, consumer, surface="rest_v2", operation="search",
                    outcome="answer", product_id=product_id,
                    grant_id=decision.as_grant().id,
                    latency_ms=int((time.monotonic() - started) * 1000))
    return out


@router.get("/consume/products/{product_id}/concepts/{path:path}")
def product_concept(
    product_id: uuid.UUID, path: str, request: Request,
    scoped: TenantSession = Depends(get_consumer_scoped),
) -> dict[str, Any]:
    consumer, decision, started = _primitive(
        request, scoped, product_id, "concept:read", "get_concept")
    out = modes.get_concept(scoped, path=path, grant=decision.as_grant())
    pep.record_call(scoped, consumer, surface="rest_v2", operation="get_concept",
                    outcome="answer", product_id=product_id,
                    grant_id=decision.as_grant().id,
                    latency_ms=int((time.monotonic() - started) * 1000))
    return out


class QueryRequest(BaseModel):
    """A governed row read. Note what is ABSENT: there is no `sql` field.

    The consumer names a concept the product already exposes and, optionally,
    columns. Helix resolves the table and builds the statement. Accepting raw
    SQL would make every row filter defeatable by a subquery or a UNION — the
    filters would become advisory, which is exactly what they must never be.
    """

    product_id: uuid.UUID
    concept_path: str
    columns: list[str] | None = None
    limit: int | None = None
    idempotency_key: str | None = None


@router.post("/consume/query")
def consume_query(
    body: QueryRequest, request: Request,
    scoped: TenantSession = Depends(get_consumer_scoped),
) -> dict[str, Any]:
    """Read rows from the table behind a concept, under this grant's policy.

    **The operation `data:query` was granted for.** That scope has been in the
    frozen `identity.SCOPES` set, advertised to the grant UI as "Run governed
    SQL", passing validation and reaching human approval — and no door checked
    it. `pep.sql_predicate` built row-filter predicates that nothing injected.
    An approver could grant an authority that mapped to nothing, and a product
    owner could set row filters that never applied.
    """
    consumer, decision, started = _primitive(
        request, scoped, body.product_id, "data:query", "query")

    grant = decision.as_grant()
    result = dataquery.run(
        scoped, grant=grant,
        # From the DECISION, never from the request. The filters are the
        # product owner's, and a consumer that could supply its own would be
        # setting the policy it is subject to.
        row_filters=decision.row_filters,
        actor=Actor("service_account", str(consumer.service_account_id)),
        concept_path=body.concept_path,
        columns=body.columns,
        limit=body.limit,
        request_id=body.idempotency_key,
    )
    pep.record_call(
        scoped, consumer, surface="rest_v2", operation="query",
        outcome="answer", product_id=body.product_id, grant_id=grant.id,
        latency_ms=int((time.monotonic() - started) * 1000),
        actions=decision.actions,
        ledger_entry_id=(uuid.UUID(result["ledger_id"])
                         if result.get("ledger_id") else None),
    )
    return result


class TraverseRequest(BaseModel):
    product_id: uuid.UUID
    from_path: str
    depth: int = Field(default=2, ge=1, le=3)
    edge_types: list[str] | None = None


@router.post("/consume/traverse")
def product_traverse(
    body: TraverseRequest, request: Request,
    scoped: TenantSession = Depends(get_consumer_scoped),
) -> dict[str, Any]:
    consumer, decision, started = _primitive(
        request, scoped, body.product_id, "traverse:read", "traverse")
    out = modes.traverse(scoped, grant=decision.as_grant(),
                         from_path=body.from_path, depth=body.depth,
                         edge_types=body.edge_types)
    pep.record_call(scoped, consumer, surface="rest_v2", operation="traverse",
                    outcome="answer", product_id=body.product_id,
                    grant_id=decision.as_grant().id,
                    latency_ms=int((time.monotonic() - started) * 1000))
    return out


# --------------------------------------------------------------------------- #
#  Feedback — the only write a consumer has
# --------------------------------------------------------------------------- #
class FeedbackRequest(BaseModel):
    vote: str = Field(pattern="^(up|down)$")
    reason: str | None = Field(default=None, max_length=1000)


@router.post("/consume/answers/{ledger_id}/feedback")
def answer_feedback(
    ledger_id: uuid.UUID, body: FeedbackRequest, request: Request,
    scoped: TenantSession = Depends(get_consumer_scoped),
) -> dict[str, Any]:
    """Vote on an answer.

    Keyed to the ledger id, which already pins version, citations, persona and
    maskings — so a vote is one field over existing state rather than new
    capture.

    **A signal, never an edit.** A down-vote changes nothing in the graph. It
    clusters into eval-case candidates and feeds the learning loop, where a
    human decides whether anything should change. A platform where consumer
    votes silently edited meaning would be a platform where the loudest
    consumer writes the ontology.
    """
    consumer = _consumer(request, scoped)
    consumer.require("feedback:write")

    # The shared implementation — see `modes.record_feedback`. This route and
    # the MCP `rate_answer` tool used to be two copies that agreed on success
    # and disagreed on refusal.
    return modes.record_feedback(
        scoped, ledger_entry_id=ledger_id, vote=body.vote, reason=body.reason,
        org_id=consumer.org_id, service_account_id=consumer.service_account_id,
        # The PRINCIPAL, so the grant behind the answer is re-checked. Without
        # it this route enforced only the token's scope list, and a consumer
        # whose product grant had been revoked kept writing feedback.
        principal=consumer,
    )

"""What the estate costs, from what it actually spent.

`helix_model_calls` has recorded provider, model, product, slot and token counts
since models were wired in. It could never say what any of it cost, because a
price is not a fact about a call — it is a commercial term somebody agreed, it
differs per model, and it changes.

**Nothing here invents a rate.** A model with no price entered is reported as
UNPRICED with its token counts intact, never as costing zero. Zero is a number
somebody would put in a budget; "unpriced" is a number they would go and fix.
That distinction is the whole reason this module exists rather than a `COALESCE`
in the query.

**A call is costed at the rate in force when it happened.** Prices supersede
rather than overwrite, so changing today's rate never restates last month's
bill. The join below picks the latest price whose `effective_from` is at or
before the call — which is the arithmetic an invoice does.

**Agent attribution is an ALLOCATION and is labelled as one.** Model spend is
measured against a PRODUCT: the runtime knows which product a retrieval or an
induction was for. It does not know which consumer caused it — a product's
graph is built once and answers everybody. So a consumer's share is its share of
that product's consumption calls, and the payload says `allocated` so nobody
reads it as metered.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text as sqltext

from ..db.session import Principal, TenantSession
from .deps import get_principal, get_scoped, requires

router = APIRouter(prefix="/helix/api/v1", tags=["finops"])


#: The rate in force at the moment of the call, as a joinable expression.
#:
#: `DISTINCT ON` rather than a window function: it is the shortest way to say
#: "the newest row not after this timestamp", and Postgres reads it straight off
#: the index this table was created with.
_PRICE_AT = """
    LEFT JOIN LATERAL (
        SELECT p.input_per_million, p.output_per_million, p.currency
          FROM helix_model_prices p
         WHERE p.provider = m.provider
           AND p.model_name = m.model_name
           AND p.effective_from <= m.created_at
         ORDER BY p.effective_from DESC
         LIMIT 1
    ) price ON TRUE
"""

#: Tokens are quoted per million everywhere a provider publishes a price, so the
#: division lives in one place rather than in each caller.
_COST = """
    (COALESCE(m.prompt_tokens, 0) / 1000000.0) * COALESCE(price.input_per_million, 0)
  + (COALESCE(m.completion_tokens, 0) / 1000000.0) * COALESCE(price.output_per_million, 0)
"""


def _window(since: str | None, until: str | None) -> tuple[str, dict[str, Any]]:
    """A time window as SQL, defaulting to everything.

    Written as a clause rather than baked into each query so the summary, the
    per-model breakdown and the per-consumer allocation cannot drift into
    reporting different periods on the same screen.
    """
    where, params = [], {}
    if since:
        where.append("m.created_at >= CAST(:since AS timestamptz)")
        params["since"] = since
    if until:
        where.append("m.created_at < CAST(:until AS timestamptz)")
        params["until"] = until
    return (" AND " + " AND ".join(where) if where else ""), params


# --------------------------------------------------------------------------- #
#  Prices
# --------------------------------------------------------------------------- #

class PriceBody(BaseModel):
    provider: str = Field(min_length=1)
    model_name: str = Field(min_length=1)
    model_type: str = Field(default="llm", pattern="^(llm|embedding)$")
    input_per_million: float = Field(ge=0)
    #: Absent for an embedding model. Zero would claim output is free rather
    #: than that there is none.
    output_per_million: float | None = Field(default=None, ge=0)
    currency: str = Field(default="USD", min_length=1, max_length=8)
    note: str | None = None
    #: When this rate starts applying. Omitted, the server decides — see
    #: `set_price`, where the FIRST rate for a model reaches back and every
    #: later one starts now.
    effective_from: str | None = None


@router.get("/finops/prices", dependencies=[Depends(requires("lake.read"))])
def list_prices(scoped: TenantSession = Depends(get_scoped)) -> dict[str, Any]:
    """Every model this estate has CALLED or REGISTERED, and what it costs.

    Both halves matter. Listing only priced models hides the ones that need a
    price, which is the list somebody opens this page to act on; listing only
    the catalogue hides a model that was called before anybody registered it,
    and that model is still on the bill.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            WITH seen AS (
                SELECT provider, model_name,
                       count(*) AS calls,
                       sum(COALESCE(prompt_tokens, 0)) AS input_tokens,
                       sum(COALESCE(completion_tokens, 0)) AS output_tokens,
                       max(created_at) AS last_call
                  FROM helix_model_calls
                 GROUP BY provider, model_name
            ),
            registered AS (
                SELECT DISTINCT provider, model_name, model_type
                  FROM helix_models
                 WHERE status <> 'retired'
            ),
            known AS (
                SELECT provider, model_name FROM seen
                UNION
                SELECT provider, model_name FROM registered
            )
            SELECT k.provider, k.model_name,
                   COALESCE(r.model_type, 'llm') AS model_type,
                   COALESCE(s.calls, 0) AS calls,
                   COALESCE(s.input_tokens, 0) AS input_tokens,
                   COALESCE(s.output_tokens, 0) AS output_tokens,
                   s.last_call,
                   (r.provider IS NOT NULL) AS registered,
                   p.id AS price_id, p.input_per_million, p.output_per_million,
                   p.currency, p.effective_from, p.note
              FROM known k
              LEFT JOIN seen s
                     ON s.provider = k.provider AND s.model_name = k.model_name
              LEFT JOIN registered r
                     ON r.provider = k.provider AND r.model_name = k.model_name
              LEFT JOIN LATERAL (
                  SELECT * FROM helix_model_prices q
                   WHERE q.provider = k.provider AND q.model_name = k.model_name
                   ORDER BY q.effective_from DESC LIMIT 1
              ) p ON TRUE
             ORDER BY COALESCE(s.input_tokens, 0) + COALESCE(s.output_tokens, 0) DESC,
                      k.provider, k.model_name
            """
        )
    ).mappings().all()

    return {
        "models": [
            {
                "provider": r["provider"], "model_name": r["model_name"],
                "model_type": r["model_type"],
                "registered": r["registered"],
                "calls": r["calls"],
                "input_tokens": r["input_tokens"],
                "output_tokens": r["output_tokens"],
                "last_call": r["last_call"].isoformat() if r["last_call"] else None,
                "priced": r["price_id"] is not None,
                "input_per_million": float(r["input_per_million"]) if r["input_per_million"] is not None else None,
                "output_per_million": float(r["output_per_million"]) if r["output_per_million"] is not None else None,
                "currency": r["currency"],
                "effective_from": r["effective_from"].isoformat() if r["effective_from"] else None,
                "note": r["note"],
            }
            for r in rows
        ]
    }


@router.put("/finops/prices", dependencies=[Depends(requires("model.manage"))])
def set_price(
    body: PriceBody,
    principal: Principal = Depends(get_principal),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Record what a model costs.

    **Inserts, never updates.** Editing the rate in place would restate every
    call already costed against it — August's bill would change because
    September's contract did. A new row takes effect from its own date;
    everything before it keeps the rate it was charged at.

    **THE FIRST RATE FOR A MODEL REACHES BACK TO ITS FIRST CALL.** Defaulting it
    to `now()` was correct and useless: every call already made is older than
    the price, so an estate that had just entered its rates reported a cost of
    zero across six hundred calls — a successful-looking nothing, and the exact
    failure this module's docstring says it will not have.

    A first rate has no predecessor, so backdating it restates nothing: there
    was no earlier figure to contradict. Every LATER rate starts now, because
    that one genuinely would rewrite history. A caller who knows better can say
    `effective_from` outright.
    """
    starts = scoped.session.execute(
        sqltext(
            """
            SELECT CASE
                     -- Somebody said when. Their answer wins.
                     WHEN CAST(:asked AS timestamptz) IS NOT NULL
                       THEN CAST(:asked AS timestamptz)
                     -- A rate already exists, so this one supersedes it and
                     -- must not reach back over calls that rate covered.
                     WHEN EXISTS (SELECT 1 FROM helix_model_prices q
                                   WHERE q.provider = :provider
                                     AND q.model_name = :model)
                       THEN now()
                     -- The first rate for this model. Reach back to its first
                     -- call so the history it has already run up is costed.
                     ELSE COALESCE(
                            (SELECT min(created_at) FROM helix_model_calls c
                              WHERE c.provider = :provider
                                AND c.model_name = :model),
                            now())
                   END AS starts
            """
        ),
        {"asked": body.effective_from, "provider": body.provider,
         "model": body.model_name},
    ).scalar()

    row = scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_model_prices
                (org_id, provider, model_name, model_type, input_per_million,
                 output_per_million, currency, note, set_by, effective_from)
            VALUES (helix_current_org(), :provider, :model, :type, :inp,
                    :outp, :currency, :note, :by, :starts)
            -- Two rates cannot take effect at the same instant. A second save
            -- in the same tick is the same intent, so it replaces rather than
            -- raising at somebody who pressed the button twice.
            ON CONFLICT (org_id, provider, model_name, effective_from)
            DO UPDATE SET input_per_million = EXCLUDED.input_per_million,
                          output_per_million = EXCLUDED.output_per_million,
                          model_type = EXCLUDED.model_type,
                          currency = EXCLUDED.currency,
                          note = EXCLUDED.note,
                          updated_at = now()
            RETURNING id, effective_from
            """
        ),
        {"provider": body.provider, "model": body.model_name,
         "type": body.model_type, "inp": body.input_per_million,
         "outp": body.output_per_million if body.model_type == "llm" else None,
         "currency": body.currency, "note": body.note,
         "by": principal.user_id, "starts": starts},
    ).mappings().first()
    scoped.session.commit()
    scoped.renew_context()
    return {
        "id": str(row["id"]),
        "effective_from": row["effective_from"].isoformat(),
        "note": ("Applies to calls from this date on. An earlier rate, if there "
                 "was one, still covers everything before it."),
    }


# --------------------------------------------------------------------------- #
#  Spend
# --------------------------------------------------------------------------- #

@router.get("/finops/summary", dependencies=[Depends(requires("lake.read"))])
def finops_summary(
    since: str | None = None,
    until: str | None = None,
    product_id: uuid.UUID | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Tokens and money, by product, by model, by slot, and over time.

    One read, because these are four cuts of one set of rows and a screen that
    fetched them separately could show four different periods.
    """
    window, params = _window(since, until)
    if product_id:
        window += " AND m.product_id = :pid"
        params["pid"] = product_id

    totals = scoped.session.execute(
        sqltext(
            f"""
            SELECT count(*) AS calls,
                   sum(COALESCE(m.prompt_tokens, 0)) AS input_tokens,
                   sum(COALESCE(m.completion_tokens, 0)) AS output_tokens,
                   sum(COALESCE(m.reasoning_tokens, 0)) AS reasoning_tokens,
                   sum({_COST}) AS cost,
                   -- WHAT THE FIGURE DOES NOT COVER. Tokens whose model has no
                   -- price contribute nothing to `cost`, so a total with a
                   -- large unpriced share is not a total at all.
                   count(*) FILTER (WHERE price.input_per_million IS NULL) AS unpriced_calls,
                   sum(COALESCE(m.prompt_tokens, 0) + COALESCE(m.completion_tokens, 0))
                     FILTER (WHERE price.input_per_million IS NULL) AS unpriced_tokens
              FROM helix_model_calls m
              {_PRICE_AT}
             WHERE TRUE {window}
            """
        ),
        params,
    ).mappings().first() or {}

    by_product = scoped.session.execute(
        sqltext(
            f"""
            SELECT p.id, p.name,
                   count(*) AS calls,
                   sum(COALESCE(m.prompt_tokens, 0)) AS input_tokens,
                   sum(COALESCE(m.completion_tokens, 0)) AS output_tokens,
                   sum({_COST}) AS cost,
                   count(*) FILTER (WHERE price.input_per_million IS NULL) AS unpriced_calls
              FROM helix_model_calls m
              {_PRICE_AT}
              LEFT JOIN helix_context_products p ON p.id = m.product_id
             WHERE TRUE {window}
             GROUP BY p.id, p.name
             ORDER BY sum({_COST}) DESC NULLS LAST,
                      sum(COALESCE(m.prompt_tokens, 0)) DESC
            """
        ),
        params,
    ).mappings().all()

    by_model = scoped.session.execute(
        sqltext(
            f"""
            SELECT m.provider, m.model_name,
                   count(*) AS calls,
                   sum(COALESCE(m.prompt_tokens, 0)) AS input_tokens,
                   sum(COALESCE(m.completion_tokens, 0)) AS output_tokens,
                   sum({_COST}) AS cost,
                   bool_or(price.input_per_million IS NULL) AS has_unpriced
              FROM helix_model_calls m
              {_PRICE_AT}
             WHERE TRUE {window}
             GROUP BY m.provider, m.model_name
             ORDER BY sum({_COST}) DESC NULLS LAST
            """
        ),
        params,
    ).mappings().all()

    #: What the spend was FOR. `slot` is the platform's own word for the job a
    #: model was doing — retrieval, induction, synthesis — and it is the cut
    #: that answers "why is this product expensive".
    by_slot = scoped.session.execute(
        sqltext(
            f"""
            SELECT COALESCE(m.slot, 'unattributed') AS slot,
                   count(*) AS calls,
                   sum(COALESCE(m.prompt_tokens, 0) + COALESCE(m.completion_tokens, 0)) AS tokens,
                   sum({_COST}) AS cost
              FROM helix_model_calls m
              {_PRICE_AT}
             WHERE TRUE {window}
             GROUP BY 1
             ORDER BY sum({_COST}) DESC NULLS LAST
            """
        ),
        params,
    ).mappings().all()

    daily = scoped.session.execute(
        sqltext(
            f"""
            SELECT date_trunc('day', m.created_at) AS day,
                   count(*) AS calls,
                   sum(COALESCE(m.prompt_tokens, 0)) AS input_tokens,
                   sum(COALESCE(m.completion_tokens, 0)) AS output_tokens,
                   sum({_COST}) AS cost
              FROM helix_model_calls m
              {_PRICE_AT}
             WHERE TRUE {window}
             GROUP BY 1
             ORDER BY 1
            """
        ),
        params,
    ).mappings().all()

    def money(v: Any) -> float:
        return round(float(v or 0), 4)

    return {
        "totals": {
            "calls": totals.get("calls") or 0,
            "input_tokens": totals.get("input_tokens") or 0,
            "output_tokens": totals.get("output_tokens") or 0,
            "reasoning_tokens": totals.get("reasoning_tokens") or 0,
            "cost": money(totals.get("cost")),
            "unpriced_calls": totals.get("unpriced_calls") or 0,
            "unpriced_tokens": totals.get("unpriced_tokens") or 0,
        },
        "by_product": [
            {"id": str(r["id"]) if r["id"] else None,
             "name": r["name"] or "Not attributed to a product",
             "calls": r["calls"], "input_tokens": r["input_tokens"],
             "output_tokens": r["output_tokens"], "cost": money(r["cost"]),
             "unpriced_calls": r["unpriced_calls"]}
            for r in by_product
        ],
        "by_model": [
            {"provider": r["provider"], "model_name": r["model_name"],
             "calls": r["calls"], "input_tokens": r["input_tokens"],
             "output_tokens": r["output_tokens"], "cost": money(r["cost"]),
             "has_unpriced": r["has_unpriced"]}
            for r in by_model
        ],
        "by_slot": [
            {"slot": r["slot"], "calls": r["calls"], "tokens": r["tokens"],
             "cost": money(r["cost"])}
            for r in by_slot
        ],
        "daily": [
            {"day": r["day"].date().isoformat(), "calls": r["calls"],
             "input_tokens": r["input_tokens"], "output_tokens": r["output_tokens"],
             "cost": money(r["cost"])}
            for r in daily
        ],
    }


@router.get("/finops/consumers", dependencies=[Depends(requires("lake.read"))])
def finops_by_consumer(
    since: str | None = None,
    until: str | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """What each consumer's use of a product is worth — as an ALLOCATION.

    Model spend is measured against a product, not a consumer: the runtime knows
    a retrieval was for `HR Use Case Product`, and a product's graph is built
    once and answers everybody. So this divides each product's spend across its
    consumers by their share of that product's consumption calls.

    That is an apportionment, not a measurement, and the payload says so. A
    screen that presented it as metered would invite somebody to bill on it.
    """
    window, params = _window(since, until)

    spend = scoped.session.execute(
        sqltext(
            f"""
            SELECT m.product_id, sum({_COST}) AS cost,
                   sum(COALESCE(m.prompt_tokens, 0) + COALESCE(m.completion_tokens, 0)) AS tokens
              FROM helix_model_calls m
              {_PRICE_AT}
             WHERE m.product_id IS NOT NULL {window}
             GROUP BY m.product_id
            """
        ),
        params,
    ).mappings().all()
    by_product = {str(r["product_id"]): r for r in spend}

    cwin, cparams = [], {}
    if since:
        cwin.append("k.created_at >= CAST(:since AS timestamptz)")
        cparams["since"] = since
    if until:
        cwin.append("k.created_at < CAST(:until AS timestamptz)")
        cparams["until"] = until
    cclause = (" AND " + " AND ".join(cwin)) if cwin else ""

    calls = scoped.session.execute(
        sqltext(
            f"""
            SELECT k.product_id, k.service_account_id,
                   a.name AS consumer, p.name AS product,
                   count(*) AS calls
              FROM helix_consumption_calls k
              LEFT JOIN helix_service_accounts a ON a.id = k.service_account_id
              LEFT JOIN helix_context_products p ON p.id = k.product_id
             WHERE k.product_id IS NOT NULL {cclause}
             GROUP BY k.product_id, k.service_account_id, a.name, p.name
             ORDER BY count(*) DESC
            """
        ),
        cparams,
    ).mappings().all()

    per_product_calls: dict[str, int] = {}
    for r in calls:
        key = str(r["product_id"])
        per_product_calls[key] = per_product_calls.get(key, 0) + r["calls"]

    rows = []
    for r in calls:
        key = str(r["product_id"])
        total = per_product_calls.get(key, 0)
        share = (r["calls"] / total) if total else 0
        spent = by_product.get(key)
        rows.append({
            "consumer": r["consumer"] or "Unknown consumer",
            "consumer_id": str(r["service_account_id"]) if r["service_account_id"] else None,
            "product": r["product"] or "Unknown product",
            "product_id": key,
            "calls": r["calls"],
            "share": round(share, 4),
            "allocated_cost": round(float(spent["cost"] or 0) * share, 4) if spent else 0.0,
            "allocated_tokens": int(float(spent["tokens"] or 0) * share) if spent else 0,
        })
    rows.sort(key=lambda x: x["allocated_cost"], reverse=True)

    return {
        "rows": rows,
        # SAID IN THE PAYLOAD, not only in a tooltip somebody may not open.
        "basis": ("Allocated. Model spend is measured per product; a consumer's "
                  "share is its share of that product's consumption calls."),
    }

"""What each model call cost, keyed to the thing that caused it.

`Completion` has always reported `prompt_tokens`, `completion_tokens`,
`latency_ms` and `model_name`. Every consumer did `return out.text or ""` and
discarded the rest — so the platform had token BUDGETS and no token ACCOUNTING.
It could refuse a call for being too large and could not say what a build cost.

**Recording, not pricing.** `record` stores tokens, which are facts the provider
reported. `cost` applies a rate card at READ time. Multiplying at write time
would freeze one day's price into a permanent row, and a rate correction — or
simply a negotiated discount — could never be applied to history.

**One writer.** Everything goes through `record`, called from the single
completion seam in `graph.induct`. A second call site would be a second thing to
forget, and an accounting table that is right except for one caller is not an
accounting table.

**A failure to record must never fail the call.** A model call that succeeded
and whose bookkeeping row did not land is an under-count; a model call that was
rolled back because its bookkeeping row failed is lost work. The first is a
known, logged inaccuracy — the second is a broken build.
"""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

log = logging.getLogger("helix.model.usage")

#: Per-million-token rates, by substring of the model name, most specific first.
#:
#: DEFAULTS ONLY, and deliberately overridable per deployment: a rate card is a
#: commercial fact that changes without any code change, and every real customer
#: has negotiated terms. `helix_model_rates` in settings overrides an entry;
#: an unmatched model reports tokens with `priced: false` rather than guessing,
#: because a confidently wrong cost is worse than a stated unknown.
DEFAULT_RATES: tuple[tuple[str, float, float], ...] = (
    # (name fragment, $/1M prompt, $/1M completion)
    ("gpt-5-mini", 0.25, 2.00),
    ("gpt-5", 1.25, 10.00),
    ("gpt-4.1-mini", 0.40, 1.60),
    ("gpt-4.1", 2.00, 8.00),
    ("gpt-4o-mini", 0.15, 0.60),
    ("gpt-4o", 2.50, 10.00),
    ("o4-mini", 1.10, 4.40),
    ("claude-opus", 15.00, 75.00),
    ("claude-sonnet", 3.00, 15.00),
    ("claude-haiku", 0.80, 4.00),
    ("text-embedding-3-large", 0.13, 0.0),
    ("text-embedding-3-small", 0.02, 0.0),
)


def flush(scoped: "TenantSession", complete: Any, *, stage: str | None = None) -> int:
    """Drain a completer's usage buffer into the ledger. Returns rows written.

    **Called from the caller's own thread, never from inside the closure.** The
    completer is shared by the ontology engine's three concurrent passes, and a
    SQLAlchemy session written from several threads corrupts — far worse than
    being slow. So the closure buffers plain values and this writes them once
    the concurrent section is over.

    Draining is destructive: flushing twice must not double-count, and a caller
    that flushes in a `finally` after an exception should still record whatever
    ran before the failure.
    """
    sink = getattr(complete, "usage_sink", None)
    if not sink:
        return 0

    # WHO answered is remembered before the list is emptied.
    #
    # Four callers read `usage_sink[-1]["model_name"]` to record which model
    # produced an ontology, an enrichment, a graph or an answer — and all four
    # read it AFTER calling this, by which point the drain below had emptied
    # the list. Every one of them stored NULL, so the platform could not say
    # which model built a graph somebody was about to release.
    #
    # Remembered here rather than fixed at each call site: the ordering hazard
    # is invisible from the caller, four out of four got it wrong, and a fifth
    # would too. `model_of` reads this or the live sink, so either order works.
    try:
        complete.last_model_name = sink[-1].get("model_name")
    except Exception:  # noqa: BLE001 - accounting must never fail the work
        pass

    # Taken off the list before anything can fail, so a write error cannot
    # leave rows queued for a second attempt that would duplicate them.
    pending, sink[:] = list(sink), []

    written = 0
    for call in pending:
        try:
            _write(scoped, call, stage=stage)
            written += 1
        except Exception:  # noqa: BLE001
            # See the module docstring: an under-count is a logged inaccuracy,
            # a rolled-back build is lost work.
            log.warning("could not record model usage for slot %s",
                        call.get("slot"), exc_info=True)
    return written


def _write(scoped: "TenantSession", call: dict[str, Any], *, stage: str | None) -> None:
    """One row. `outcome` distinguishes three states that cost differently:

    * `ok` — the model answered.
    * `degraded` — it fell back. **This still cost money**: the provider billed
      for whatever was produced before it stopped, so recording only successes
      understates spend at exactly the moment something is going wrong.
    * `failed` — nothing came back at all.
    """
    fallback = call.get("fallback_reason")
    outcome = "ok" if not fallback else ("degraded" if call.get("has_text") else "failed")

    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_model_calls
                (org_id, lake_id, product_id, job_id, slot, stage,
                 model_name, served_by_model, provider, prompt_tokens,
                 completion_tokens, reasoning_tokens, latency_ms, outcome,
                 fallback_reason)
            VALUES (helix_current_org(), :lake, :prod, :job, :slot, :stage,
                    :model, :served, :provider, :pt, :ct, :rt, :ms, :outcome, :why)
            """
        ),
        {
            "lake": call.get("lake_id"), "prod": call.get("product_id"),
            "job": call.get("job_id"), "slot": call.get("slot") or "unknown",
            "stage": stage,
            "model": call.get("model_name"),
            # WHAT ANSWERED, when a fallback chain routed the call elsewhere.
            # `model_name` stays what was ASKED FOR: the two are different
            # questions and billing the fallback to the primary answers
            # neither. NULL whenever the primary served.
            "served": call.get("served_by_model"),
            "provider": call.get("provider"),
            "pt": int(call.get("prompt_tokens") or 0),
            "ct": int(call.get("completion_tokens") or 0),
            "rt": int(call.get("reasoning_tokens") or 0),
            "ms": int(call.get("latency_ms") or 0),
            "outcome": outcome,
            "why": str(fallback)[:500] if fallback else None,
        },
    )


def rate_for(model_name: str | None, *, rates=None) -> tuple[float, float] | None:
    """The ($/1M prompt, $/1M completion) rate for a model, or None if unpriced.

    Longest matching fragment wins, so `gpt-5-mini` is not priced as `gpt-5`.
    Getting that backwards would overstate a mini model's cost eightfold — and
    the tuple order alone would make it depend on declaration order, which is
    not a property anybody should have to remember.
    """
    if not model_name:
        return None
    name = model_name.lower()
    best: tuple[int, float, float] | None = None
    for fragment, prompt_rate, completion_rate in (rates or DEFAULT_RATES):
        if fragment in name and (best is None or len(fragment) > best[0]):
            best = (len(fragment), prompt_rate, completion_rate)
    return (best[1], best[2]) if best else None


def summarise(
    scoped: "TenantSession",
    *,
    product_id: uuid.UUID | None = None,
    job_id: uuid.UUID | None = None,
    lake_id: uuid.UUID | None = None,
    since_days: int = 30,
) -> dict[str, Any]:
    """What this product, build or lake has spent on models.

    Broken down BY SLOT, because that is the actionable axis: "synthesis is 80%
    of a build" is a decision somebody can act on, and "this org used 4M tokens"
    is not.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT slot, model_name, outcome,
                   count(*)                    AS calls,
                   sum(prompt_tokens)          AS prompt_tokens,
                   sum(completion_tokens)      AS completion_tokens,
                   sum(reasoning_tokens)       AS reasoning_tokens,
                   sum(latency_ms)             AS latency_ms
              FROM helix_model_calls
             WHERE org_id = helix_current_org()
               AND created_at >= now() - make_interval(days => :days)
               AND (CAST(:prod AS uuid) IS NULL OR product_id = CAST(:prod AS uuid))
               AND (CAST(:job  AS uuid) IS NULL OR job_id     = CAST(:job  AS uuid))
               AND (CAST(:lake AS uuid) IS NULL OR lake_id    = CAST(:lake AS uuid))
             GROUP BY slot, model_name, outcome
             ORDER BY sum(prompt_tokens + completion_tokens) DESC
            """
        ),
        {"prod": product_id, "job": job_id, "lake": lake_id, "days": since_days},
    ).all()

    by_slot: dict[str, dict[str, Any]] = {}
    total_cost = 0.0
    unpriced: set[str] = set()

    for r in rows:
        rate = rate_for(r.model_name)
        cost = None
        if rate is not None:
            cost = (
                (r.prompt_tokens or 0) / 1_000_000 * rate[0]
                + (r.completion_tokens or 0) / 1_000_000 * rate[1]
            )
            total_cost += cost
        elif r.model_name:
            unpriced.add(r.model_name)

        s = by_slot.setdefault(r.slot, {
            "calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
            "reasoning_tokens": 0, "degraded": 0, "failed": 0,
            "cost_usd": 0.0, "models": [],
        })
        s["calls"] += r.calls
        s["prompt_tokens"] += r.prompt_tokens or 0
        s["completion_tokens"] += r.completion_tokens or 0
        s["reasoning_tokens"] += r.reasoning_tokens or 0
        if r.outcome == "degraded":
            s["degraded"] += r.calls
        elif r.outcome == "failed":
            s["failed"] += r.calls
        if cost:
            s["cost_usd"] = round(s["cost_usd"] + cost, 4)
        if r.model_name and r.model_name not in s["models"]:
            s["models"].append(r.model_name)

    return {
        "window_days": since_days,
        "by_slot": by_slot,
        "total_cost_usd": round(total_cost, 4),
        "total_calls": sum(s["calls"] for s in by_slot.values()),
        # STATED, never folded into the total. A model with no rate contributes
        # zero to a sum, and a zero that means "unknown" reads as "free".
        "unpriced_models": sorted(unpriced),
        "note": (
            "Costs are estimates from a default rate card and exclude any "
            "negotiated terms. Token counts are what the provider reported."
            + (f" {len(unpriced)} model(s) have no rate and are counted in "
               f"tokens but not in cost." if unpriced else "")
        ),
    }


def model_of(complete: Any) -> str | None:
    """Which model last answered through this completer.

    Correct BEFORE `flush` (the sink still holds the call) and AFTER it (flush
    remembered it on the way past). Callers should not have to know which side
    of the drain they are on — that is exactly the distinction every one of them
    got wrong.
    """
    sink = getattr(complete, "usage_sink", None) or []
    if sink:
        return sink[-1].get("model_name")
    return getattr(complete, "last_model_name", None)

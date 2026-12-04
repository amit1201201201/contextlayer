"""Point-of-use model choice — the caller picks, the platform resolves.

Task slots stop being something a user binds in the Catalogue. Instead the
UI sends `X-Helix-Model: <registration key>` and every model-assisted step
resolves that registration — whoever registered it (creator, workspace
admin, super admin), as long as it is active in this org's catalogue, which
RLS already scopes.

Two disciplines survive the change:

* **The judge carve-out is absolute.** `eval.judge` NEVER honours the
  header — the person requesting a promotion must not pick the model that
  grades it. The judge resolves from its admin-bound slot alone.
* **Slots remain as the platform default.** No header → the old slot
  resolution runs; no slot either → the deterministic fallback each call
  site already declares. Nothing gets a new failure mode.
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any

from sqlalchemy import text as sqltext

preferred_model: ContextVar[str | None] = ContextVar("preferred_model", default=None)

#: Slots the header may never override.
CARVED_OUT = {"eval.judge"}

#: Slots that need an EMBEDDING model rather than a chat model.
#:
#: These are the reason for the capability guard below. The picker is one
#: control expressing one preference — "reason with this model" — and a
#: reasoning preference says nothing about which vector space the index should
#: be written into. Letting it through meant choosing `gpt-5.4-mini` to think
#: with sent the embedding job to a chat endpoint, and the provider answered
#: 403 "not allowed to generate embeddings from this model": a raw vendor error
#: for a choice the user was never actually offered.
EMBEDDING_SLOTS = {"index.embed"}


def _is_embedding(row) -> bool:
    """Whether this registration is an embedding model.

    Capability first, then the model name — the same two-step signal used
    wherever else the platform has to tell the kinds apart, because the
    operator types the model name into a free-text field and a deployment can
    be called anything.
    """
    from .client import is_embedding_model  # noqa: PLC0415

    caps = getattr(row, "capabilities", None) or {}
    if isinstance(caps, dict) and caps.get("embedding"):
        return True
    return is_embedding_model(row.model_name)


def override_row(scoped: Any, slot_key: str, *, lake: Any = None, product: Any = None):
    """The registration the caller chose, or None to fall through to slots.

    Returns a row shaped exactly like the slot lookups' (`base_url`,
    `model_name`, `credential_ref`), so call sites can write
    `row = override_row(scoped, slot) or <existing slot SQL>`.

    **The choice is honoured only where it is meaningful.** Two guards:

    * `eval.judge` never honours it — the person requesting a promotion must
      not pick the model that grades it.
    * A slot's *kind* must match the chosen model's kind. Embedding slots take
      embedding models and nothing else; every other slot takes chat models and
      nothing else. A mismatch falls through to normal resolution rather than
      failing, because the user expressed a preference about reasoning and the
      platform should not turn that into a broken index — or into a chat call
      aimed at `text-embedding-3-small`, which is the same bug facing the other
      way.
    """
    if slot_key in CARVED_OUT:
        return None

    key = preferred_model.get()
    if key:
        row = scoped.session.execute(
            sqltext(
                "SELECT id, key, provider, base_url, model_name, credential_ref, "
                "       status, capabilities "
                "FROM helix_models "
                "WHERE key = :k AND status IN ('active', 'registered') LIMIT 1"
            ),
            {"k": key},
        ).first()
        if row is not None and _is_embedding(row) is (slot_key in EMBEDDING_SLOTS):
            return row

    # No per-call choice, or one that did not fit the slot. Fall to the scope,
    # passing any explicit lake/product straight through.
    return scope_row(scoped, slot_key, lake=lake, product=product)


# ---------------------------------------------------------------------------
#  The scope's own choice — a lake, or a product inside it
# ---------------------------------------------------------------------------

#: The lake and product this request is operating inside, set by middleware from
#: the route's own path parameters.
#:
#: A ContextVar rather than an argument threaded through every signature: the
#: model is resolved four levels below the route, in functions that take a
#: session and nothing else (`slot_extractor(scoped)`, `completer(...)`,
#: `resolve_model(scoped)`). Passing a lake id down to them would mean changing
#: those signatures and every caller of them, in service of a value that is
#: constant for the whole request — which is what a context variable is for, and
#: what `preferred_model` above already does for the same reason.
active_lake: ContextVar[str | None] = ContextVar("active_lake", default=None)
active_product: ContextVar[str | None] = ContextVar("active_product", default=None)


def scope_row(scoped: Any, slot_key: str, *, lake: Any = None, product: Any = None):
    """The model this LAKE (or product) is built with, if it has chosen one.

    Resolution is the same ladder every overlay in this platform walks:

        the product's choice → its lake's choice → (caller falls through to
        the org's slot mapping, then to its own deterministic fallback)

    A scope that has expressed no opinion returns `None` and everything
    downstream behaves exactly as it did before scope bindings existed.

    The kind guard from `override_row` applies here too and for the same
    reason, but it can only ever fire on a stale row: the API refuses to write
    an embedding model into a chat slot. If a registration's capabilities are
    edited after the fact, this is what stops a compile sending prose to an
    embedding endpoint.
    """
    if slot_key in CARVED_OUT:
        return None

    # EXPLICIT SCOPE WINS OVER THE CONTEXT VARIABLE.
    #
    # `active_lake` / `active_product` are set by middleware from the request
    # path, and a ContextVar does not survive into a worker thread or a
    # detached background task. The ontology engine runs in both, so
    # `scope_row` returned None there, `completer` fell through to the ORG slot
    # mapping — which the Model Fabric never writes — and the engine reported
    # "No model is reachable" over a lake that had chosen one.
    #
    # The caller already knows its lake and product; taking them as arguments
    # removes the dependency on where the code happens to be running.
    lake = str(lake) if lake else active_lake.get()
    product = str(product) if product else active_product.get()

    # A product route carries no lake in its path. Resolving it here rather
    # than in the middleware is deliberate: the middleware runs before routing
    # and has no session, and a product that inherits its lake's model is the
    # ordinary case rather than the exception.
    if not lake and product:
        found = scoped.session.execute(
            sqltext("SELECT lake_id FROM helix_context_products WHERE id = :p"),
            {"p": product},
        ).scalar()
        lake = str(found) if found else None

    if not lake:
        return None
    row = scoped.session.execute(
        sqltext(
            """
            SELECT r.id, r.key, r.provider, r.base_url, r.model_name,
                   r.credential_ref, r.status, r.capabilities
              FROM helix_model_bindings b
              JOIN helix_models r
                ON r.org_id = b.org_id AND r.id = b.model_endpoint_id
             WHERE b.lake_id = :lake
               AND b.slot_key = :slot
               AND r.status IN ('active', 'registered')
               AND (b.product_id = :product OR b.product_id IS NULL)
             -- The product's own row wins; NULLS LAST puts the lake's under it.
             ORDER BY b.product_id NULLS LAST
             LIMIT 1
            """
        ),
        {"lake": lake, "slot": slot_key, "product": product},
    ).first()
    if row is None:
        return None
    if _is_embedding(row) is not (slot_key in EMBEDDING_SLOTS):
        return None
    return row

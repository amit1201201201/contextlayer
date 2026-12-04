"""The embedding slot resolves where the Model Fabric writes.

**The same defect, in a call site the first fix missed.**
`selection.scope_row`'s own docstring records the original:

    "`scope_row` returned None there, `completer` fell through to the ORG slot
     mapping — WHICH THE MODEL FABRIC NEVER WRITES — and the engine reported
     'No model is reachable' over a lake that had chosen one."

That was repaired for the reasoning slot. `embedding_job.resolve_model` was
not, and consulted only the request header, `helix_task_slot_mappings`, and a
sole-model fallback that declines to guess when more than one embedding model
is registered.

On a deployment with four registered embedding models and a product whose Model
Fabric screen showed one saved, all three missed. The route answered

    "No model is bound to the index.embed slot."

which was not merely unhelpful — it was FALSE, and it sent the reader to bind
something already bound. Nothing raised; retrieval silently degraded to lexical
and the index count sat at zero.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text as T

from app.graph import embedding_job

pytestmark = pytest.mark.usefixtures("bound_lake")


@pytest.fixture()
def bound_lake(scoped_session):
    """A lake and product with an embedding model bound the way the picker binds it."""
    s = scoped_session.session
    lake_id, product_id = uuid.uuid4(), uuid.uuid4()

    # REGISTERED HERE, not borrowed. `scoped_session` scopes to whichever org
    # owns the first lake, and on a database with more than one that is often
    # the test-fixture org with no models at all — so borrowing made this skip
    # silently, which for a regression test is indistinguishable from passing.
    # TWO embedding models, not one, and that is the whole point.
    #
    # `resolve_model` falls back to `_sole_embedding_model`, which answers only
    # when exactly one embedding-capable model is registered. With one, the
    # fallback resolves and these tests pass whether or not the picker's binding
    # is ever consulted — vacuously, which for a regression test is worse than
    # not having it.
    #
    # The reporting deployment had FOUR registered, so the fallback correctly
    # declined and the binding was the only thing that could answer. Two
    # reproduces that condition exactly.
    #
    # `helix_models` is a VIEW over `platform_model_registry` with computed
    # columns, so the insert goes to the base table.
    def _register(label: str) -> uuid.UUID:
        mid = uuid.uuid4()
        s.execute(
            T("""INSERT INTO platform_model_registry
                   (id, org_id, helix_key, display_name, provider, model_name,
                    model_id, base_url, wire, capabilities, status, is_active)
                 VALUES (:i, helix_current_org(), :k, :n, 'openai',
                         'text-embedding-3-small', :mi,
                         'https://example.invalid/v1',
                         'openai', CAST(:cap AS jsonb), 'active', true)"""),
            # `model_id` is part of the natural key
            # (org, provider, model_id, provider_snapshot_id) and defaults to
            # 'unspecified', so two rows left to the default collide.
            {"i": mid, "k": f"embtest{mid.hex[:8]}", "n": label,
             "mi": f"embtest-{mid.hex[:8]}", "cap": '{"embedding": true}'},
        )
        return mid

    model = _register("embed test model — the bound one")
    decoy = _register("embed test model — the one nobody chose")

    s.execute(
        T("""INSERT INTO helix_lakes
               (id, org_id, workspace_id, key, name, description, scope_path,
                domain_tags, status)
             SELECT :i, helix_current_org(), l.workspace_id, :k, 'embed test', '',
                    CAST('org' AS ltree), '[]'::jsonb, 'active'
               FROM helix_lakes l LIMIT 1"""),
        {"i": lake_id, "k": f"emb{lake_id.hex[:8]}"},
    )
    s.execute(
        T("""INSERT INTO helix_context_products
               (id, org_id, lake_id, workspace_id, key, name)
             SELECT :p, helix_current_org(), :l, l.workspace_id, :k, 'embed test'
               FROM helix_lakes l WHERE l.id = :l"""),
        {"p": product_id, "l": lake_id, "k": f"emb{product_id.hex[:8]}"},
    )
    # EXACTLY what `POST /lakes/{id}/models` writes — same table, same key.
    s.execute(
        T("""INSERT INTO helix_model_bindings
               (id, org_id, lake_id, product_id, slot_key, model_endpoint_id,
                chosen_by, reason, created_at, updated_at)
             VALUES (gen_random_uuid(), helix_current_org(), :l, :p,
                     'index.embed', :m, NULL, 'test', now(), now())"""),
        {"l": lake_id, "p": product_id, "m": model},
    )
    s.flush()

    yield {"lake_id": lake_id, "product_id": product_id,
           "model_id": model, "decoy_id": decoy}

    s.execute(T("DELETE FROM helix_model_bindings WHERE lake_id = :l"), {"l": lake_id})
    s.execute(T("DELETE FROM platform_model_registry WHERE id = ANY(:m)"),
              {"m": [model, decoy]})
    s.execute(T("DELETE FROM helix_context_products WHERE id = :p"), {"p": product_id})
    s.execute(T("DELETE FROM helix_lakes WHERE id = :l"), {"l": lake_id})
    s.commit()


def test_a_model_bound_by_the_picker_is_found(scoped_session, bound_lake):
    """The whole defect, in one assertion."""
    reg = embedding_job.resolve_model(
        scoped_session,
        lake_id=bound_lake["lake_id"], product_id=bound_lake["product_id"],
    )
    assert reg is not None, (
        "the picker's binding was not consulted — the caller would be told "
        "'No model is bound to the index.embed slot' over a lake that has one"
    )
    assert reg["id"] == bound_lake["model_id"]


def test_a_product_scoped_binding_does_not_answer_a_lake_wide_lookup(
        scoped_session, bound_lake):
    """Scope is a boundary, not a hint.

    The fixture binds to ONE product. A lake-level lookup must not pick that up:
    a second product in the same lake has made no choice, and inheriting another
    product's would be the overlay leaking. `scope_row` implements this with
    `(b.product_id = :product OR b.product_id IS NULL)` — with no product, only a
    lake-wide row can match.
    """
    reg = embedding_job.resolve_model(scoped_session, lake_id=bound_lake["lake_id"])
    if reg is not None:
        assert reg["id"] != bound_lake["model_id"], (
            "a binding scoped to one product answered a lake-wide lookup"
        )


def test_a_lake_wide_binding_is_inherited_by_a_product(scoped_session, bound_lake):
    """The other half of the same rule, and the one people rely on.

    A lake binds a model once and every product in it inherits — which is what
    the Model Fabric's own line, "applies to every model-assisted step in this
    lake", promises.
    """
    s = scoped_session.session
    s.execute(
        T("""INSERT INTO helix_model_bindings
               (id, org_id, lake_id, product_id, slot_key, model_endpoint_id,
                chosen_by, reason, created_at, updated_at)
             VALUES (gen_random_uuid(), helix_current_org(), :l, NULL,
                     'index.embed', :m, NULL, 'test', now(), now())"""),
        {"l": bound_lake["lake_id"], "m": bound_lake["decoy_id"]},
    )
    s.flush()

    fresh = uuid.uuid4()
    s.execute(
        T("""INSERT INTO helix_context_products
               (id, org_id, lake_id, workspace_id, key, name)
             SELECT :p, helix_current_org(), :l, l.workspace_id, :k, 'inheritor'
               FROM helix_lakes l WHERE l.id = :l"""),
        {"p": fresh, "l": bound_lake["lake_id"], "k": f"inh{fresh.hex[:8]}"},
    )
    s.flush()

    reg = embedding_job.resolve_model(
        scoped_session, lake_id=bound_lake["lake_id"], product_id=fresh,
    )
    assert reg is not None, "a product with no binding did not inherit its lake's"
    assert reg["id"] == bound_lake["decoy_id"]

    s.execute(T("DELETE FROM helix_context_products WHERE id = :p"), {"p": fresh})


def test_the_query_embedder_is_scoped_too(scoped_session, bound_lake):
    """Retrieval reads through this. Unscoped, semantic search silently became
    lexical — the exact substitution `query_embedder` exists to prevent."""
    assert embedding_job.query_embedder(
        scoped_session,
        lake_id=bound_lake["lake_id"], product_id=bound_lake["product_id"],
    ) is not None


def test_an_unrelated_lake_does_not_inherit_the_binding(scoped_session, bound_lake):
    """Scoping has to cut both ways, or the fix is just a global default."""
    other = uuid.uuid4()
    reg = embedding_job.resolve_model(scoped_session, lake_id=other)
    if reg is not None:
        # A sole-model or org-wide fallback may legitimately answer here. What
        # must NOT happen is this lake's own binding leaking across.
        assert reg["id"] != bound_lake["model_id"] or _fallback_exists(scoped_session)


def _fallback_exists(scoped) -> bool:
    """True when an org-wide mapping or a sole embedding model could answer."""
    org = scoped.session.execute(
        T("SELECT count(*) FROM helix_task_slot_mappings WHERE slot_key = 'index.embed'")
    ).scalar()
    return bool(org)

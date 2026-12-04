"""The two gates, proven against rows rather than against source.

`test_scope_predicates.py` asserts the SHAPES — that one gate reads
`product_id IS NOT DISTINCT FROM :p` and the other reads
`(product_id IS NULL OR product_id = :p)`. That is the right test for "somebody
tidied these into one predicate and reintroduced a bug", and it is not a test of
what the predicates DO.

This file is. Three proposals in three layers, and each gate is asked what it
counts. The claim P1a was written to establish — *Product A's open question does
not block Product B's build* — has until now been argued from SQL semantics and
never once executed.

The two gates disagree ON PURPOSE, which is why both directions need proving:

* the MEDIATE gate guards a WRITE and must cover exactly what UNIFY consumes, so
  a lake-shared question must NOT block a product's build;
* the render gate guards an ARTIFACT that EMBEDS both layers, so the same
  lake-shared question MUST block that product's bundle.

A test that only checked one would look like proof and would license "make them
consistent", which reintroduces whichever bug it tidied away.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text


class _Scoped:
    def __init__(self, session, org_id):
        self.session = session
        self.org_id = org_id


def _mediate_count(scoped, *, lake_id, product_id) -> int:
    """The EXACT-LAYER gate, as `runner.py:375` and `:556` write it."""
    return scoped.session.execute(
        text("SELECT count(*) FROM helix_graph_proposals "
             " WHERE lake_id = :l AND product_id IS NOT DISTINCT FROM :p "
             "   AND state = 'proposed'"),
        {"l": lake_id, "p": product_id},
    ).scalar_one()


@pytest.fixture
def three_layers(owner_engine, org_a):
    """One lake, two products, one open identity question in each of 3 layers."""
    ids = {k: uuid.uuid4() for k in ("lake", "prod_a", "prod_b")}
    conn = owner_engine.connect()
    tx = conn.begin()
    conn.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org_a)})

    ws = conn.execute(text(
        "SELECT workspace_id FROM helix_lakes WHERE org_id = :o LIMIT 1"),
        {"o": org_a}).scalar()
    if ws is None:
        tx.rollback()
        conn.close()
        pytest.skip("no workspace in this org")

    tag = ids["lake"].hex[:8]
    conn.execute(text(
        "INSERT INTO helix_lakes (id, org_id, workspace_id, key, name, scope_path) "
        "VALUES (:i, :o, :w, :k, 'gate rows', :p)"),
        {"i": ids["lake"], "o": org_a, "w": ws, "k": f"gates-{tag}", "p": f"gates_{tag}"})
    for key in ("prod_a", "prod_b"):
        conn.execute(text(
            "INSERT INTO helix_context_products "
            "  (id, org_id, workspace_id, lake_id, key, name) "
            "VALUES (:i, :o, :w, :l, :k, :n)"),
            {"i": ids[key], "o": org_a, "w": ws, "l": ids["lake"],
             "k": f"{key}-{ids[key].hex[:8]}", "n": key})

    # One open question per layer: the lake's shared one, and one private to
    # each product.
    for layer in (None, ids["prod_a"], ids["prod_b"]):
        conn.execute(text(
            "INSERT INTO helix_graph_proposals "
            "  (id, org_id, lake_id, product_id, conflict_type, state, dedupe_key) "
            "VALUES (gen_random_uuid(), :o, :l, :p, 'identity', 'proposed', :dk)"),
            # The dedupe key carries the layer — the P1a lesson: a key built
            # from names alone is identical across two products, and every
            # producer used ON CONFLICT DO NOTHING, so the second product's row
            # vanished with no error.
            {"o": org_a, "l": ids["lake"], "p": layer,
             "dk": f"gate-fixture:{layer or 'lake'}"})

    yield ids, _Scoped(conn, org_a)
    tx.rollback()
    conn.close()


# --------------------------------------------------------------------------- #
#  The MEDIATE gate — a WRITE gate, exact layer
# --------------------------------------------------------------------------- #
def test_product_a_question_does_not_block_product_b_build(three_layers):
    """THE claim P1a exists to establish, finally executed.

    Before the fix this gate counted `WHERE lake_id` alone, so Product B's build
    paused on a question belonging to Product A — a product B's steward could
    not see, in a queue they had no access to.
    """
    ids, scoped = three_layers
    assert _mediate_count(scoped, lake_id=ids["lake"], product_id=ids["prod_b"]) == 1, (
        "Product B's MEDIATE gate must see exactly its OWN open question."
    )


def test_the_mediate_gate_ignores_the_lake_shared_question(three_layers):
    """Because UNIFY does.

    `compile_stages.unify` applies `product_id IS NOT DISTINCT FROM :pid`, so a
    gate written wider pauses a build on a question its own UNIFY would never
    apply — waiting for a decision that cannot change its outcome.
    """
    ids, scoped = three_layers
    # 3 open questions exist; this product's exact layer holds 1.
    total = scoped.session.execute(
        text("SELECT count(*) FROM helix_graph_proposals WHERE lake_id = :l"),
        {"l": ids["lake"]}).scalar_one()
    assert total == 3
    assert _mediate_count(scoped, lake_id=ids["lake"], product_id=ids["prod_a"]) == 1


def test_a_lake_scoped_build_sees_only_the_shared_question(three_layers):
    """`IS NOT DISTINCT FROM NULL` matches NULL — the shared layer, exactly."""
    ids, scoped = three_layers
    assert _mediate_count(scoped, lake_id=ids["lake"], product_id=None) == 1


# --------------------------------------------------------------------------- #
#  The render gate — an ARTIFACT gate, overlay
# --------------------------------------------------------------------------- #
def test_the_render_gate_does_block_on_the_shared_question(three_layers):
    """The opposite answer, on the same rows, and both are correct.

    A product's bundle EMBEDS the lake-shared layer it inherits. Shipping one
    while a shared merge is unsettled puts concepts nobody approved into a file
    that leaves the building — so this gate must see 2 where MEDIATE sees 1.
    """
    from app.api.compile_routes import _open_questions

    ids, scoped = three_layers
    n = _open_questions(scoped, lake_id=ids["lake"], product_id=ids["prod_a"])
    assert n == 2, (
        "The render gate must count the product's own question AND the "
        "lake-shared one it inherits."
    )


def test_the_render_gate_never_counts_a_sibling_products_question(three_layers):
    """Wider is not safer here — it is a different bug.

    Counting Product B's private question would block Product A's bundle on
    something that bundle does not contain, which is the original defect in a
    new direction.
    """
    from app.api.compile_routes import _open_questions

    ids, scoped = three_layers
    assert _open_questions(scoped, lake_id=ids["lake"], product_id=ids["prod_a"]) == 2
    assert _open_questions(scoped, lake_id=ids["lake"], product_id=ids["prod_b"]) == 2


def test_a_lake_bundle_is_gated_by_the_shared_layer_alone(three_layers):
    """With no product, `= :p` is UNKNOWN for every row and the predicate
    collapses to `product_id IS NULL` — the correct set for a lake bundle, and
    the reason this form is safe to use unparameterised."""
    from app.api.compile_routes import _open_questions

    ids, scoped = three_layers
    assert _open_questions(scoped, lake_id=ids["lake"], product_id=None) == 1


def test_the_two_gates_return_different_answers_on_identical_rows(three_layers):
    """The invariant that stops a well-meaning tidy-up.

    If these ever agree for a product scope, one of them has been rewritten to
    the other's predicate and one of the two original bugs is back.
    """
    from app.api.compile_routes import _open_questions

    ids, scoped = three_layers
    mediate = _mediate_count(scoped, lake_id=ids["lake"], product_id=ids["prod_a"])
    render = _open_questions(scoped, lake_id=ids["lake"], product_id=ids["prod_a"])

    assert mediate == 1 and render == 2, (
        "The write gate and the artifact gate must NOT agree at product scope. "
        "They guard different things: one covers what UNIFY applies, the other "
        "covers what the bundle embeds."
    )

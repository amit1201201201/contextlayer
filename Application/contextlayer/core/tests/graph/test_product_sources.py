"""Which sources a product compiles from.

The defect: `/products/{id}/overview` listed sources from
`SELECT … FROM helix_connections WHERE status = 'active'` — no product filter,
no lake filter, not even a workspace filter — while the caption beside it said
connections bind to the lake. `helix_connections` has `workspace_id` and no
`lake_id`, so both the query and the sentence were wrong, and they were wrong in
ways that agreed with each other.

Underneath, the compiler had always accepted a `connection_ids` subset and
threaded it to `compose.draft_plan_items()`. Nothing ever passed one. So a
product-scoped compile read every source in the organisation and the screen
reported that as intended behaviour.
"""

from __future__ import annotations

import uuid

import pytest

pytestmark = pytest.mark.graph


LAKE = uuid.uuid4()
PRODUCT = uuid.uuid4()


def test_no_rows_anywhere_means_nothing_is_read():
    """The Catalogue is supply; a scope states demand.

    Approving a connector for a workspace is not the same act as deciding a
    lake reads it. The old default — "no rows means read everything" — made an
    admin unable to widen the catalogue without silently widening every lake in
    it, and gave a Creator a brand-new lake with six databases already attached.
    """
    from app.api.product_routes import resolve_sources

    a, b = uuid.uuid4(), uuid.uuid4()
    rows, sel = resolve_sources(
        _Scoped(reachable=[_Row(a), _Row(b)]), lake_id=LAKE, product_id=PRODUCT
    )
    assert sel["chosen"] is False
    assert sel["bound_ids"] == set()
    assert sel["bound"] == 0
    assert sel["available"] == 2, "the shelf is still reported — you pick from it"
    assert len(rows) == 2, "the catalogue's offer is returned, just not bound"
    assert "Pick from the 2 approved in your Catalogue" in sel["note"]


def test_a_new_lake_does_not_claim_sources_nobody_bound_to_it():
    """The regression that started this.

    A brand-new lake reported "BOUND SOURCES 3" because the query behind that
    panel was `FROM helix_connections ORDER BY name` — no workspace filter, no
    lake filter, no status filter. The number looked deliberate because the
    panel was titled *Bound sources*.
    """
    from app.api.product_routes import resolve_sources

    _, sel = resolve_sources(
        _Scoped(reachable=[_Row(uuid.uuid4()) for _ in range(3)]), lake_id=LAKE
    )
    assert sel["chosen"] is False, "an untouched lake has chosen nothing"
    assert sel["bound"] == 0, "and therefore reads nothing"
    assert sel["available"] == 3, "while still being offered three"


def test_a_product_inherits_its_lakes_selection():
    """The middle rung. A lake that has narrowed to two sources must not have
    its products silently reading all five."""
    from app.api.product_routes import resolve_sources

    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    scoped = _Scoped(reachable=[_Row(a), _Row(b), _Row(c)], at_lake={a, b})

    _, sel = resolve_sources(scoped, lake_id=LAKE, product_id=PRODUCT)
    assert sel["bound_ids"] == {a, b}
    assert sel["explicit"] is False, "the product itself has not chosen"
    assert sel["inherited_from"] == "lake"


def test_a_products_own_choice_outranks_its_lakes():
    from app.api.product_routes import resolve_sources

    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    scoped = _Scoped(reachable=[_Row(a), _Row(b), _Row(c)], at_lake={a, b}, at_product={c})

    _, sel = resolve_sources(scoped, lake_id=LAKE, product_id=PRODUCT)
    assert sel["bound_ids"] == {c}
    assert sel["explicit"] is True
    assert sel["inherited_from"] is None


def test_a_lake_choosing_marks_itself_explicit():
    from app.api.product_routes import resolve_sources

    a, b = uuid.uuid4(), uuid.uuid4()
    _, sel = resolve_sources(_Scoped(reachable=[_Row(a), _Row(b)], at_lake={a}), lake_id=LAKE)
    assert sel["explicit"] is True
    assert sel["bound"] == 1 and sel["reachable"] == 2


def test_a_products_selection_does_not_leak_into_the_lakes():
    """Asked for the lake, a product's rows must not answer.

    They are stored in one table separated only by a nullable column, so this
    is exactly the confusion the schema invites.
    """
    from app.api.product_routes import resolve_sources

    a, b = uuid.uuid4(), uuid.uuid4()
    scoped = _Scoped(reachable=[_Row(a), _Row(b)], at_product={a})

    _, sel = resolve_sources(scoped, lake_id=LAKE)
    assert sel["explicit"] is False, "the LAKE has chosen nothing"
    assert sel["bound_ids"] == set(), "and a product's rows must not answer for it"


def test_an_excluded_source_is_still_returned_marked_unbound():
    """It stays on the screen. Hiding an excluded source makes the exclusion
    invisible on the one page that owns the decision, and the operator cannot
    tell 'I excluded it' from 'it is not there'."""
    from app.api.product_routes import resolve_sources

    a, b = uuid.uuid4(), uuid.uuid4()
    rows, sel = resolve_sources(
        _Scoped(reachable=[_Row(a), _Row(b)], at_product={a}), lake_id=LAKE, product_id=PRODUCT
    )
    assert {r.id for r in rows} == {a, b}, "both remain visible"
    assert b not in sel["bound_ids"]


def test_the_compile_reads_the_scopes_selection():
    """`scope_connection_ids` is what the compile route and the plan drafter
    both call, so the two cannot drift into a plan drafted from more sources
    than the run reads."""
    from app.api.product_routes import scope_connection_ids

    a, b = uuid.uuid4(), uuid.uuid4()
    got = scope_connection_ids(
        _Scoped(reachable=[_Row(a), _Row(b)], at_product={b}), lake_id=LAKE, product_id=PRODUCT
    )
    assert got == [b]


def test_neither_compile_path_falls_back_to_every_connection():
    """The fallthrough that made the bug invisible: both paths ended in
    `SELECT id FROM helix_connections WHERE status = 'active'`, so a scope that
    had chosen was overruled by the default it was meant to replace."""
    import inspect

    from app.api import build_routes, compile_routes

    for fn in (compile_routes.compile_lake, build_routes.draft_plan):
        src = inspect.getsource(fn)
        assert "scope_connection_ids" in src, f"{fn.__name__} must resolve through the ladder"
        assert "WHERE status = 'active'" not in src, (
            f"{fn.__name__} still has a raw all-connections fallback"
        )


def test_every_read_after_a_commit_renews_the_tenant_context():
    """`app.org_id` is transaction-local, so `commit()` drops it.

    A read after the commit then fails with 'tenant context not set' — but the
    write has already landed. The caller sees a 500 for an action that
    succeeded and retries it, which is the worst available failure shape and
    the reason this is asserted rather than left to review.
    """
    import inspect

    from app.api import product_routes

    # Both scopes share one writer — two copies would be two writers of one
    # rule, the mistake that already cost this codebase a duplicated mediation
    # path. So the assertions belong on `_set_sources`, not on either door.
    src = inspect.getsource(product_routes._set_sources)
    commit = src.index("scoped.session.commit()")
    assert "scoped.renew_context()" in src[commit:], (
        "a read follows the commit in this route; without renew_context() it "
        "raises InvalidAuthorizationSpecification after the write succeeded"
    )
    assert src.index("scoped.renew_context()") > commit, "renewal must FOLLOW the commit"


def test_unbinding_supersedes_rather_than_deletes():
    """Concepts already authored from a source are grounded in it, and 'which
    system said this?' is asked precisely when somebody is disputing a number."""
    import inspect

    from app.api import product_routes

    # Both scopes share one writer — two copies would be two writers of one
    # rule, the mistake that already cost this codebase a duplicated mediation
    # path. So the assertions belong on `_set_sources`, not on either door.
    src = inspect.getsource(product_routes._set_sources)
    assert "UPDATE helix_source_bindings" in src
    assert "unbound_at = now()" in src
    # The STATEMENT, not the word — the docstring explains why a delete would be
    # wrong, and a bare substring check flags its own rationale.
    assert "DELETE FROM HELIX_SOURCE_BINDINGS" not in src.upper()


# --------------------------------------------------------------------------
#  Stubs — the resolver is pure enough to test without a database, which is
#  the point: its logic is set arithmetic, and a live-DB test would prove
#  the JOIN rather than the default.
# --------------------------------------------------------------------------
class _Row:
    def __init__(self, cid):
        self.id = cid
        self.name = str(cid)[:8]
        self.connector_kind = "postgres"
        self.capture_tier = "T4"
        self.status = "active"
        self.objects = 3


class _Scoped:
    def __init__(self, reachable, at_lake=None, at_product=None):
        self.session = _Session(reachable, at_lake or set(), at_product or set())
        self.org_id = uuid.uuid4()


class _Session:
    def __init__(self, reachable, at_lake, at_product):
        self._reachable = reachable
        self._at_lake, self._at_product = at_lake, at_product

    def execute(self, stmt, params=None):
        if "helix_source_bindings" not in str(stmt):
            return _Result(self._reachable)
        # The resolver distinguishes the two levels by the product_id it binds,
        # so the stub does too — a stub that ignored it would pass the
        # inheritance tests without the resolver ever being right.
        chosen = self._at_product if (params or {}).get("p") is not None else self._at_lake
        return _Result([(c,) for c in chosen])


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


def test_compiling_with_nothing_chosen_is_refused_not_empty():
    """A run over zero sources succeeds and produces an empty graph, which is
    the worst available outcome because it looks like a pass.

    This is also what makes the Catalogue/lake distinction enforceable: if an
    unchosen scope quietly compiled everything approved, choosing would be
    decoration.
    """
    from app.api.product_routes import scope_connection_ids
    from app.errors import HelixError

    scoped = _Scoped(reachable=[_Row(uuid.uuid4()), _Row(uuid.uuid4())])
    with pytest.raises(HelixError) as exc:
        scope_connection_ids(scoped, lake_id=LAKE)

    assert exc.value.code == "compile.sources.unchosen"
    assert exc.value.details["available_in_catalogue"] == 2, (
        "the refusal must say how many the Catalogue offers, or it sends the "
        "operator nowhere"
    )

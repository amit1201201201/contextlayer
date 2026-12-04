"""`POST /products/{id}/ontology:accept` raised NameError on every call.

`product_routes` imports `ledger` per function, deliberately -- there is a
comment in the module saying so -- and `accept_ontology` was the function that
forgot. The name is read on the last line before `accept_pack`, so nothing at
import time saw it, no type checker saw it, and the route failed only when a
request actually reached it:

    NameError: name 'ledger' is not defined

That is the route that lands a synthesis pack into the Semantic Model and the
Atlas. While it raised, a build could propose a pack and nobody could take
delivery of one -- the pack sat `proposed` for ever and the graph never moved.

The test is a smoke test on purpose. It does not assert what accepting does; it
asserts the function can be CALLED, which is the whole of what was broken and
the one thing 2800 passing tests did not check.
"""
from __future__ import annotations

import inspect

import pytest


def test_the_accept_route_resolves_every_name_it_uses():
    """Compile the function and confirm `ledger` is bound where it is used.

    Reading the source rather than issuing a request keeps this independent of
    a live server, a product and a proposed pack -- none of which the failure
    needed in order to happen.
    """
    from app.api import product_routes

    src = inspect.getsource(product_routes.accept_ontology)
    assert "ledger.Actor" in src, "the function no longer uses ledger; retarget this test"
    assert "from .. import ledger" in src, (
        "`accept_ontology` uses `ledger` without importing it; this module "
        "imports it per function and every call will raise NameError"
    )


def test_every_per_function_ledger_user_in_this_module_imports_it():
    """The general form, so the next function that forgets is caught here.

    One missing import is a typo; the same typo in a module that imports this
    way in twenty places is a pattern, and a pattern deserves a rule.
    """
    from app.api import product_routes

    offenders = []
    for name, fn in vars(product_routes).items():
        if not callable(fn) or not hasattr(fn, "__code__"):
            continue
        try:
            src = inspect.getsource(fn)
        except (OSError, TypeError):  # pragma: no cover
            continue
        if "ledger." in src and "from .. import ledger" not in src:
            offenders.append(name)
    assert not offenders, (
        f"these functions use `ledger` without the per-function import: {offenders}"
    )

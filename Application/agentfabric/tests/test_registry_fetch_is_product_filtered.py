"""Both ways of reading the model registry must filter by sub-product.

`platform_model_registry` is one table serving Context Helix and Agent Fabric.
A read that does not name a product returns the other product's models, and
those models fail in a way that points nowhere useful: their credentials are
resolved through the other product's path, so they list fine, they are
selectable on the canvas, and the first inference reports a missing key.

There are TWO functions that read it -- a sync one and an async one, doing the
same job in two colours. The filter was added to the async one and not the
sync one, and the sync one is what both canvas dropdowns and the long-term
memory summariser call. The symptom was a Model Registry page showing one model
beside a component dropdown offering two.

So this does not test the filter's behaviour -- the service applies it and has
its own tests. It tests that neither reader can go back to asking for
everything by default, which is the mistake that actually happened.
"""

from __future__ import annotations

import inspect

import pytest

MODULE = "agentcore.services.model_service_client"

#: Every function here reads the shared registry on behalf of Agent Fabric.
#: `_fetch_registry_models_from_control_plane` is deliberately absent: the
#: control plane scopes by org through a different route and takes no
#: `products`, so requiring one would be requiring a parameter it cannot use.
READERS = (
    "fetch_registry_models",
    "fetch_registry_models_async",
    "_fetch_registry_models_from_model_service",
)


@pytest.mark.parametrize("name", READERS)
def test_the_reader_defaults_to_agent_fabrics_own_models(name: str) -> None:
    module = pytest.importorskip(MODULE)
    fn = getattr(module, name)
    signature = inspect.signature(fn)

    assert "products" in signature.parameters, (
        f"{name}() reads the shared model registry and takes no `products` "
        f"argument, so it returns Context Helix's models too. Add "
        f"`products: str | None = \"agentfabric\"` and forward it as a query "
        f"parameter."
    )
    assert signature.parameters["products"].default == "agentfabric", (
        f"{name}() must DEFAULT to Agent Fabric's models. A default of None "
        f"filters nothing, and every existing call site omits the argument -- "
        f"which is exactly how the filter came to be absent from the reader "
        f"the canvas uses."
    )


@pytest.mark.parametrize("name", READERS)
def test_the_reader_actually_sends_the_parameter(name: str) -> None:
    """A parameter that is accepted and dropped is worse than no parameter:
    the signature says the read is filtered and the request is not."""
    module = pytest.importorskip(MODULE)
    source = inspect.getsource(getattr(module, name))

    assert 'params["products"]' in source or "products=products" in source, (
        f"{name}() accepts `products` and never puts it on the request. Either "
        f"forward it to the service or pass it down to the reader that does."
    )

"""The Context Layer: what governs the meaning, beside what the meaning is.

The Semantic Model says *what the enterprise knows*. This says *under what
circumstances that knowledge may be interpreted or acted upon* — and, at
request time, assembles the small governed set of it that one question needs.

Three parts, deliberately separate:

* :mod:`app.context.artifacts` — the taxonomy and the shape of one artifact.
* :mod:`app.context.agents`    — specialised readers. One agent per KIND of
  instruction, because "extract context from these documents" is a prompt that
  returns a paragraph, while "find every statement of who may not see what" is
  one that returns a list you can check.
* :mod:`app.context.resolve`   — the runtime. Deterministic, and it runs BEFORE
  any protected value is fetched.

That last ordering is the whole point and is worth stating once, here:

    Fetching a salary and then asking a model whether it should have been
    fetched is not a control. The value is already in the model's working
    context, and every later refusal is a request that it please forget.

So `resolve` decides from identity, intent and policy alone, and only an ALLOW
reaches the data gateway.
"""

from . import agents, artifacts, authoring, identity, registry, resolve, subjects, understand  # noqa: F401

__all__ = ["agents", "artifacts", "authoring", "identity", "registry", "resolve", "subjects", "understand"]

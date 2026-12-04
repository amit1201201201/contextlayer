"""A real tenant session for the compile tests.

Re-exported from `tests.context.conftest` rather than copied, for the reason
`tests/graph/conftest.py` gives: two hand-written copies of a fixture that sets
`app.org_id`, picks an org and rolls back drift apart, and the one that gains a
cleanup is never the one the other directory is using.
"""
from __future__ import annotations

from tests.context.conftest import scoped_session  # noqa: F401

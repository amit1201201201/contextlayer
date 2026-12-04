"""A real tenant session for the gateway tests.

Re-exported from `tests.context.conftest` rather than copied, for the reason
stated in `tests/graph/conftest.py`: a second hand-written copy of a fixture
that sets `app.org_id`, picks an org and rolls back is the kind of duplicate
that drifts silently.
"""
from __future__ import annotations

from tests.context.conftest import scoped_session  # noqa: F401

"""A real tenant session for the graph tests.

Re-exported from `tests.context.conftest` rather than copied. Two directories
now need a live PostgreSQL session — the Context Layer tests and these — and a
second hand-written copy of a fixture that sets `app.org_id`, picks an org and
rolls back is the kind of duplicate that drifts silently: one of them gains a
cleanup the other lacks, and the tests that use the older one start leaving rows
behind in a shared database.

`pytest` discovers fixtures by name in the conftest chain, so importing the
function under the same name is all that is required.
"""
from __future__ import annotations

from tests.context.conftest import scoped_session  # noqa: F401

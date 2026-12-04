"""Make psycopg's async driver usable on Windows. Import first, before asyncio runs.

    import _loop_policy  # noqa: F401

Python on Windows defaults to `ProactorEventLoop`, and psycopg refuses it:

    psycopg.InterfaceError: Psycopg cannot use the 'ProactorEventLoop' to run
    in async mode.

So every async test against the control plane fails at connect time on a
Windows developer machine, before a single assertion runs. That is a
DEVELOPER-ENVIRONMENT problem, not a product one -- the service deploys on
Linux, where the selector loop is already the default and this is a no-op.

It lives here rather than in app/ deliberately: the application should not
carry a workaround for an operating system it does not run on, and burying it
in `main.py` would make it look like a production requirement.
"""

from __future__ import annotations

import asyncio
import sys

if sys.platform == "win32":
    # WindowsSelectorEventLoopPolicy exists only on Windows, hence the guard.
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

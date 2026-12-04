"""The durable product build — one job, one stream, one place it is driven from.

`stages.py` holds the work; `executor.py` drives it; `narrate.py` owns the
event vocabulary; `pack.py` persists the one stage whose output has nowhere
else to go.

The split exists for a specific future: the stages are a pure function of
`(scoped, job_id)` and know nothing about how they were scheduled, so P5 can
replace the FastAPI `BackgroundTasks` driver with a leased `helix_worker`
without touching them. `executor.run_build` is the seam.
"""

from .executor import run_build  # noqa: F401
from .narrate import TERMINAL_KIND, emit, emit_completed  # noqa: F401
from .pack import read_live_pack, write_pack  # noqa: F401
from .stages import STAGES  # noqa: F401

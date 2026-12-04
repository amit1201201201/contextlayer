"""`EXPECTED_HEAD` must be the lineage's actual head.

The constant it guards carries this warning in its own comment: *"adding a
migration and forgetting this line takes every instance out of the load
balancer."* That is precisely what happened — three times, unnoticed, because
nothing checked. `/readyz` returned 503 with `migration_mismatch`, which reads
like a database problem and is in fact a one-line source problem.

A comment describing a rule is not the rule. This is.
"""
from __future__ import annotations

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

BACKEND = Path(__file__).resolve().parents[1]


def test_expected_head_is_the_head_on_disk():
    from app.main import EXPECTED_HEAD

    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "alembic"))
    heads = ScriptDirectory.from_config(cfg).get_heads()

    # A FORKED LINEAGE IS ITS OWN FAILURE, and it is reported as that rather
    # than as a mismatched constant -- merging main-platform has forked this
    # lineage before, and "EXPECTED_HEAD is wrong" would be the wrong fix.
    assert len(heads) == 1, (
        f"the platform lineage has {len(heads)} heads {sorted(heads)} — it has "
        f"forked, and no single EXPECTED_HEAD can be correct until it is merged"
    )
    assert EXPECTED_HEAD == heads[0], (
        f"EXPECTED_HEAD is {EXPECTED_HEAD!r} but the lineage head is "
        f"{heads[0]!r}. /readyz will report migration_mismatch and every "
        f"instance will stay out of the load balancer."
    )

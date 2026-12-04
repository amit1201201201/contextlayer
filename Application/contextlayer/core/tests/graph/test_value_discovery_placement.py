"""The value sweep runs as a job, and never inside a compile stage.

This is a placement decision with a measurement behind it, so it is asserted
rather than left to a comment somebody trims.

`cheap_pass` promises: "Schema and sampled values only. NO FULL TABLE READS.
Runs before the user approves anything, so it must be cheap enough to run while
they wait." Put the sweep inside it and a fifteen-table cloud estate spent 518
seconds in RECONCILE behind a progress bar naming a different activity, which
reads as a hang. Bounding it to 107 seconds did not fix that and introduced a
worse fault: the budget truncated the estate and silently dropped the strongest
pair in it, because a cap applied mid-sweep removes whatever sorted last.

The work was right and the placement was wrong. It has its own job now, which
streams.
"""

from __future__ import annotations

import ast
import inspect
import textwrap

from app.graph import reconcile


def test_cheap_pass_does_not_profile_values_by_default() -> None:
    """The parameter exists; the default is what keeps a compile fast."""
    sig = inspect.signature(reconcile.cheap_pass)
    param = sig.parameters.get("profile_values")
    assert param is not None, (
        "`profile_values` is gone -- if the sweep moved back inline, the "
        "compile has an unbounded network read in a stage that must be instant"
    )
    assert param.default is False, (
        "value profiling defaults ON inside cheap_pass. Measured: 518s inline, "
        "107s bounded, and the bound silently dropped the 94% pair."
    )


def test_the_sweep_is_reachable_as_a_job() -> None:
    """A durable job, so it survives a refresh and can narrate."""
    from app.build import discovery_job

    assert hasattr(discovery_job, "run_discovery"), (
        "the discovery entry point is gone; the sweep has nowhere to run that "
        "is allowed to take a minute"
    )
    params = inspect.signature(discovery_job.run_discovery).parameters
    for required in ("org_id", "user_id", "job_id"):
        assert required in params, (
            f"`run_discovery` is missing {required!r} -- the worker's handler "
            "table maps a kind to one callable shape, and this must match "
            "`run_synthesis` and `run_build`"
        )


def test_the_job_narrates_while_it_reads() -> None:
    """Silence is what made the inline version look broken.

    A minute of work with nothing on screen is indistinguishable from a hang.
    The sweep must hand a progress callback down, not just emit at the ends.
    """
    from app.build import discovery_job

    tree = ast.parse(textwrap.dedent(inspect.getsource(discovery_job.run_discovery)))
    calls = [
        n for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and getattr(n.func, "id", None) == "propose_by_value"
    ]
    assert calls, "the job no longer runs the sweep"
    assert any(k.arg == "emit" for c in calls for k in c.keywords), (
        "`propose_by_value` is called without `emit`, so the job goes quiet "
        "for the whole read and the screen says nothing for a minute"
    )


def test_the_sweep_is_bounded() -> None:
    """Bounded, still. An unbounded read of a customer's production source is
    an incident, not a diagnostic -- the job relaxes the budget, it does not
    remove it."""
    from app.build import discovery_job

    tree = ast.parse(textwrap.dedent(inspect.getsource(discovery_job.run_discovery)))
    kwargs = {
        k.arg
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and getattr(n.func, "id", None) == "propose_by_value"
        for k in n.keywords
    }
    assert "budget" in kwargs, (
        "the job calls the sweep with no read budget at all"
    )

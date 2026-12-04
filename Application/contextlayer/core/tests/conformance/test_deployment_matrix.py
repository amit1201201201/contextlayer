"""The deployment matrix may not report better than the truth.

A capability report is only worth having if it cannot flatter the deployment.
These are the ways it could, each of which has been a real defect somewhere in
this package:

1. A feature claims `verified` on the strength of a module being importable.
   Importable is inventory, not evidence — so `verified` requires `evidence`.
2. A feature is `optional-missing` without naming which extra supplies it,
   leaving an operator with a true statement they cannot act on.
3. An availability probe raises instead of answering, which is how
   `InProcessStore.available()` behaved on precisely the deployment where the
   answer was "no": its `__init__` imported pyoxigraph.
4. The word `capabilities` gets reused for this, colliding with the control
   plane's authorisation client and making both harder to reason about.

No database and no network.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

CORE = Path(__file__).resolve().parents[2]
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from app.deployment import STATES, environment, feature_matrix  # noqa: E402

pytestmark = pytest.mark.conformance


def test_every_feature_uses_a_declared_state():
    for f in feature_matrix()["features"]:
        assert f["state"] in STATES, f"{f['key']} reports unknown state {f['state']!r}"


def test_verified_requires_evidence():
    """`verified` is the only state that is a claim about behaviour.

    Every other state describes inventory or configuration and can be read off
    the filesystem. This one asserts something was exercised, so it has to say
    what exercised it — otherwise it is the same "the diagram proves the
    platform runs" mistake the matrix exists to prevent.
    """
    for f in feature_matrix()["features"]:
        if f["state"] == "verified":
            assert f["evidence"], (
                f"{f['key']} claims verified with no evidence. Either probe it "
                "for real and record what answered, or report unverified."
            )


def test_optional_missing_names_the_extra_that_supplies_it():
    for f in feature_matrix()["features"]:
        if f["state"] == "optional-missing":
            assert f["extra"], (
                f"{f['key']} is optional-missing but names no extra, so an "
                "operator is told it is off and not how to turn it on."
            )


def test_no_feature_is_silently_absent():
    """Every state carries a human-readable detail, including the good ones."""
    for f in feature_matrix()["features"]:
        assert f["detail"] and len(f["detail"]) > 20, f"{f['key']} has no usable detail"


def test_neo4j_reports_planned_until_it_reaches_parity():
    """Named explicitly because a picker offering it is the failure mode.

    It must reach the OKF/PostgreSQL path's release, evidence, tenant and
    as-of guarantees before this changes.
    """
    states = {f["key"]: f["state"] for f in feature_matrix()["features"]}
    assert states["store.neo4j"] == "planned"
    assert states["compile.neo4j_graphrag"] == "planned"


def test_availability_probes_answer_rather_than_raise():
    """The probes must be callable on a deployment that lacks the dependency.

    Simulated by blocking the imports, because the machine running this
    probably has them — and the bug only appears when it does not.
    """
    import builtins

    blocked_names = {"pyoxigraph", "sqlglot", "rdflib", "pyshacl"}
    real_import = builtins.__import__

    def blocked(name, *a, **kw):
        if name.split(".")[0] in blocked_names:
            raise ImportError(f"No module named {name!r}")
        return real_import(name, *a, **kw)

    saved = {m: sys.modules.pop(m) for m in list(sys.modules)
             if m.split(".")[0] in blocked_names}
    builtins.__import__ = blocked
    try:
        from app.compile.rdf_store import InProcessStore
        from app.graph.column_lineage import available as columns_available

        # Both call shapes: method_fuseki asks an INSTANCE, and constructing
        # that instance is what used to raise.
        for probe in (InProcessStore.available(),
                      InProcessStore().available(),
                      columns_available()):
            ok, why = probe
            assert ok is False
            assert why and "not installed" in why

        # And the matrix itself must survive it.
        matrix = feature_matrix()
        assert matrix["summary"]["optional-missing"] >= 2
    finally:
        builtins.__import__ = real_import
        sys.modules.update(saved)


def test_the_environment_record_carries_no_secrets():
    """It reports whether things are configured, never what they are.

    An ops route is reachable by anyone who can reach the port. A service key
    or an internal hostname leaving through it is a worse outcome than the
    operator not knowing the bucket name.
    """
    env = environment()
    flat = repr(env)
    for forbidden in ("http://", "https://", "postgresql", "password", "secret"):
        assert forbidden not in flat.lower(), (
            f"{forbidden!r} appears in the environment record: {flat[:400]}"
        )
    assert isinstance(env["control_plane_key_set"], bool)
    assert env["python"].count(".") == 2


def test_the_route_is_not_called_capabilities():
    """`capabilities` means principal authorisation in this codebase.

    Two different questions sharing one word is how a reader ends up answering
    the wrong one.
    """
    from app.main import app

    # `app.routes` mixes Route objects with _IncludedRouter entries, which
    # carry no `.path`. getattr rather than an isinstance check so this keeps
    # working across Starlette versions.
    paths = {p for r in app.routes if (p := getattr(r, "path", None))}
    assert "/deployment" in paths
    assert not any(
        p.endswith("/capabilities") for p in paths
    ), "the deployment matrix must not be served under a /capabilities path"

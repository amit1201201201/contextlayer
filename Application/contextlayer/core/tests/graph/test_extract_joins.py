"""EXTRACT must write the joins the source itself declares.

**The bug this exists to prevent, which shipped and hid.** Connectors emit two
foreign-key shapes — a hand-written one gives `{column, references_table,
references_column}`, SQLAlchemy reflection gives `{constrained_columns,
referred_table, referred_columns}`. `extract()` read only the first, so every
Postgres source produced **zero** join edges.

It hid because nothing looked broken. The plan drafted "7 joins from declared
keys" — correct, drafted from the same rows through a different reader. The
Lineage tab drew seven arrows — correct, it normalises. Only the compile wrote
none, and a graph of disconnected concepts reads as a modelling problem rather
than a parsing bug.

Fourteen `join_rule` plan items were drafted across real runs and not one edge
was ever written by a compile. Every edge in the estate came from adopting an
ontology pack.
"""

from __future__ import annotations

import inspect

import pytest

pytestmark = pytest.mark.graph


HAND_WRITTEN = {"column": "patient_id", "references_table": "patients", "references_column": "id"}
REFLECTED = {
    "constrained_columns": ["patient_id"],
    "referred_table": "patients",
    "referred_columns": ["id"],
}


def test_both_connector_shapes_normalise_to_the_same_join():
    """Neither shape is simply better — the reflected one carries composite
    keys the other cannot express — so the reader normalises rather than the
    writers being made to agree retroactively."""
    from app.graph.lineage import _normalise_fk

    a, b = _normalise_fk(HAND_WRITTEN), _normalise_fk(REFLECTED)
    assert a is not None and b is not None
    assert a["table"] == b["table"] == "patients"
    assert a["columns"] == b["columns"] == [{"from": "patient_id", "to": "id"}]


def test_a_composite_key_survives_normalisation():
    """Two columns, two pairs. Flattening a composite key to its first column
    would write a join that is quietly wrong rather than absent."""
    from app.graph.lineage import _normalise_fk

    fk = _normalise_fk(
        {
            "constrained_columns": ["org_id", "patient_id"],
            "referred_table": "patients",
            "referred_columns": ["org_id", "id"],
        }
    )
    assert fk["columns"] == [
        {"from": "org_id", "to": "org_id"},
        {"from": "patient_id", "to": "id"},
    ]


def test_extract_normalises_rather_than_reading_one_shape():
    """The fix, asserted on the source.

    `fk.get("references_table")` is what shipped: correct for one connector,
    silently empty for the other, and no error either way.
    """
    from app.graph import compile_stages

    src = inspect.getsource(compile_stages.extract)
    assert "_normalise_fk" in src, "EXTRACT must normalise both connector shapes"
    assert 'fk.get("references_table")' not in src, (
        "reading one shape directly is the defect: Postgres sources produce "
        "zero joins and nothing errors"
    )


def test_extract_reports_the_joins_it_wrote():
    """Silence is what let this hide. A stage that writes relationships and
    narrates nothing about them cannot be seen to have written none."""
    from app.graph import compile_stages

    src = inspect.getsource(compile_stages.extract)
    assert "joins_written" in src
    assert "join(s) written from keys the source itself declares" in src


def test_only_source_local_joins_are_written():
    """A join to a table in ANOTHER source is a cross-source identity claim,
    which is MEDIATE's decision and a human's to make. EXTRACT resolves targets
    only within the namespace it is writing."""
    from app.graph import compile_stages

    src = inspect.getsource(compile_stages.extract)
    assert 'by_object_name.get((target_schema, fk["table"]))' in src, (
        "targets must resolve through this source's own object map, never a "
        "lookup across every discovered object"
    )

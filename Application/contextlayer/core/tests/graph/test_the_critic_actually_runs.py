"""The critic runs, and running it does not take the build down.

`app/graph/critic.py` had zero production callers for its whole life — its only
importer was its own unit test. Wiring it in was a two-line job and it failed
twice over, in the same block, on a real build:

  · it read `Fix.path` and `Fix.remedy`. The fields are `subject` and
    `suggestion`, so the first call raised `AttributeError`;
  · its `except` handler assigned into `result`, which is created a hundred
    lines further down — so handling that error raised `UnboundLocalError`,
    and the build died at SYNTHESIZE after every pass had succeeded.

Neither was visible to an import check, to a type checker, or to any test,
because nothing anywhere CALLED the block. That is the whole lesson: code
reachable only from a long pipeline is untested code until something short
calls it. This file is that something short.
"""
from __future__ import annotations

import importlib
from dataclasses import dataclass, field

import pytest

pytestmark = pytest.mark.graph

engine = importlib.import_module("app.graph.ontology_engine.engine")
critic = importlib.import_module("app.graph.critic")


@dataclass
class _Verified:
    """The shape `critique_of` reads off a `Verified`."""

    entities: list = field(default_factory=list)
    metrics: list = field(default_factory=list)
    relationships: list = field(default_factory=list)


def _sample():
    return _Verified(
        entities=[
            {"name": "Employee", "definition": "one person employed by the business"},
            {"name": "Department", "definition": "an organisational unit"},
        ],
        metrics=[{"name": "Headcount", "definition": "how many people are employed"}],
        relationships=[{"from": "Employee", "verb": "assigned_to", "to": "Department"}],
    )


def test_it_returns_a_report_rather_than_raising():
    """The first failure, stated plainly: calling it at all."""
    out = engine.critique_of(_sample(), [])
    assert isinstance(out, dict)
    assert "error" not in out, out.get("error")
    assert out["checked"] == 3


def test_every_fix_uses_the_fields_that_exist():
    """`Fix` has `severity`, `subject`, `problem`, `suggestion` — not `path`
    and `remedy`. Asserted against the dataclass so a rename fails here rather
    than in a build."""
    fields = {f.name for f in critic.Fix.__dataclass_fields__.values()}
    assert {"severity", "subject", "problem", "suggestion"} <= fields

    v = _Verified(
        entities=[{"name": "Employee", "definition": ""},
                  {"name": "Employee", "definition": "a duplicate title"}],
    )
    out = engine.critique_of(v, [])
    assert out["fixes"], "the critic found nothing wrong with a duplicated title"
    for fix in out["fixes"]:
        assert set(fix) == {"severity", "subject", "problem", "suggestion"}


def test_a_duplicate_title_is_reported():
    """One of the two checks that exist nowhere else in the codebase."""
    v = _Verified(entities=[
        {"name": "Pay Grade", "definition": "a band of seniority"},
        {"name": "Pay Grade", "definition": "the same thing again"},
    ])
    out = engine.critique_of(v, [])
    assert any("title" in f["problem"].lower() for f in out["fixes"])


def test_document_records_are_critiqued_too():
    """Rules and glossary terms are the bulk of a pack; excluding them would
    leave the critic looking at a tenth of what was proposed."""
    v = _Verified(entities=[{"name": "Employee", "definition": "a person"}])
    docs = [
        {"kind": "business_rule", "title": "Leave is approved", "statement": "x"},
        {"kind": "glossary_term", "title": "Calibration", "statement": "y"},
        {"kind": "attribute", "title": "Rating", "statement": "z"},
        {"kind": "relationship", "title": "not a concept", "statement": "ignored"},
    ]
    out = engine.critique_of(v, docs)
    assert out["checked"] == 4, "expected 1 entity + 3 concept-shaped document records"


def test_it_is_called_from_synthesize_after_result_exists():
    """The second failure was placement, not logic: the block assigned into
    `result` before `result` was created, so its own error handler raised."""
    import inspect

    src = inspect.getsource(engine.synthesize)
    made = src.index("result = v.as_dict()")
    used = src.index("critique_of(")
    assert made < used, (
        "the critic is called before `result` exists again — its except branch "
        "will raise UnboundLocalError while handling any error it hits"
    )


def test_a_failing_critic_does_not_lose_the_build(monkeypatch):
    """Non-fatal, and it says so. A build that modelled the business correctly
    must not be thrown away because a report about it could not be written."""
    monkeypatch.setattr(
        critic, "deterministic_pass",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    out = engine.critique_of(_sample(), [])
    assert "error" in out and "boom" in out["error"]

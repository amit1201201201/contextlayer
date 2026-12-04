"""Layered modules — what a change to one actually reaches.

The claim a layered ontology makes is that a rebuild can be proportionate: a
change to a leaf cannot affect what it inherits from, and a change to a shared
core reaches everything below. That claim is only worth anything if the closure
is computed rather than assumed, and if "changed" and "affected" stay separate —
telling a reviewer that something they never touched was edited is how a diff
stops being read.

`dirty_set` is a pure function of two inventories, so it is tested directly.
"""
from __future__ import annotations

import uuid

import pytest

from app.ontology import modules
from app.ontology.modules import Module


def _m(ns, layer=1, digest="a", depends_on=()):
    return Module(namespace=ns, layer=layer, concepts=1, digest=digest,
                  depends_on=list(depends_on))


def test_nothing_changed_means_nothing_rebuilds():
    before = [_m("core", 0), _m("leaf", 1, depends_on=["core"])]
    out = modules.dirty_set(before, list(before))

    assert out["changed"] == []
    assert out["affected"] == []
    assert out["rebuild_fraction"] == 0.0


def test_a_change_below_does_not_reach_what_it_inherits_from():
    """The whole point of layering.

    Editing a product's own extension must not mark the shared core dirty —
    otherwise every edit rebuilds everything and the layers are decoration.
    """
    before = [_m("core", 0), _m("leaf", 1, depends_on=["core"])]
    after = [_m("core", 0), _m("leaf", 1, digest="b", depends_on=["core"])]

    out = modules.dirty_set(before, after)
    assert out["changed"] == ["leaf"]
    assert "core" not in out["affected"]
    assert "core" in out["unchanged"]


def test_a_change_above_reaches_everything_that_depends_on_it():
    before = [_m("core", 0), _m("mid", 1, depends_on=["core"]),
              _m("leaf", 1, depends_on=["mid"])]
    after = [_m("core", 0, digest="b"), _m("mid", 1, depends_on=["core"]),
             _m("leaf", 1, depends_on=["mid"])]

    out = modules.dirty_set(before, after)
    assert out["changed"] == ["core"]
    assert set(out["affected"]) == {"mid", "leaf"}, (
        "the closure must be transitive — leaf depends on core through mid"
    )


def test_changed_and_affected_are_reported_separately():
    """A module whose dependency moved may need re-evaluating and was NOT
    edited. Merging the two tells a reviewer they changed something they did
    not touch."""
    before = [_m("core", 0), _m("leaf", 1, depends_on=["core"])]
    after = [_m("core", 0, digest="b"), _m("leaf", 1, depends_on=["core"])]

    out = modules.dirty_set(before, after)
    assert out["changed"] == ["core"]
    assert out["affected"] == ["leaf"]
    assert "leaf" not in out["changed"]


def test_a_dependency_cycle_terminates():
    """A hand-authored graph can absolutely contain one.

    A cycle is a real thing to report, not a reason for the planner to stop
    responding — so the closure is bounded by the module count rather than
    trusting the graph to be acyclic.
    """
    before = [_m("a", 1, depends_on=["b"]), _m("b", 1, depends_on=["a"])]
    after = [_m("a", 1, digest="x", depends_on=["b"]), _m("b", 1, depends_on=["a"])]

    out = modules.dirty_set(before, after)   # must return, not hang
    assert out["changed"] == ["a"]
    assert out["affected"] == ["b"]


def test_a_new_module_counts_as_changed():
    """Its digest went from absent to present. A module that appeared and was
    reported unchanged would ship unreviewed."""
    out = modules.dirty_set([_m("core", 0)], [_m("core", 0), _m("new", 1)])
    assert "new" in out["changed"]


def test_a_removed_module_counts_as_changed():
    """Removal is a change to what the bundle contains, and anything that
    depended on it now points at nothing."""
    out = modules.dirty_set([_m("core", 0), _m("gone", 1)], [_m("core", 0)])
    assert "gone" in out["changed"]


def test_the_rebuild_fraction_is_reported():
    """A proportionate rebuild is the claim; a number nobody can check is not
    evidence for it."""
    before = [_m("a", 1), _m("b", 1), _m("c", 1), _m("d", 1)]
    after = [_m("a", 1, digest="x"), _m("b", 1), _m("c", 1), _m("d", 1)]

    assert modules.dirty_set(before, after)["rebuild_fraction"] == 0.25


def test_the_digest_is_over_content_not_time():
    """It must move when meaning moves and not when a timestamp does.

    A digest that included `updated_at` would mark every module dirty on every
    touch, and the layering would save nothing.
    """
    import inspect

    src = inspect.getsource(modules.inventory)
    assert "content_hash" in src
    assert "updated_at" not in src, (
        "a time column in the digest makes every touch look like a change"
    )

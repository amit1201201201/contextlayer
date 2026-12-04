"""The sweep engine's laws, held by tests that need no database.

The live proof is `scripts/medassist_seed_rules.py` (25 checks against the
real Neon sources). These tests hold the *semantics* — the parts that were
actually wrong once, plus the refusals that make the engine honest.
"""

from __future__ import annotations

import pytest

from app.errors import HelixError
from app.graph.rule_sweep import (
    MAX_JOINED_ROWS,
    SweepSpec,
    Unevaluable,
    build_inputs,
    _join,
)


def spec(**over) -> SweepSpec:
    base = {
        "sources": [
            {"alias": "rx", "connection": "a", "sql": "SELECT 1"},
            {"alias": "drug", "connection": "b", "sql": "SELECT 2"},
        ],
        "joins": [{"on": [["rx.drug_code", "drug.agent_code"]], "kind": "left"}],
        "inputs": {"drug_class": "drug.drug_class"},
        "key": ["rx.rx_id"],
    }
    base.update(over)
    return SweepSpec.parse(base)


# --------------------------------------------------------------------------- #
#  Spec validation — malformed bindings refuse at save, not at patrol time
# --------------------------------------------------------------------------- #
def test_spec_refuses_write_keywords_in_source_sql():
    with pytest.raises(HelixError):
        spec(sources=[{"alias": "rx", "connection": "a",
                       "sql": "SELECT 1; DROP TABLE patients"}])


def test_spec_refuses_missing_dedup_key():
    with pytest.raises(HelixError) as e:
        spec(key=[])
    assert "identity" in str(e.value.message).lower() or "key" in str(e.value.message).lower()


def test_spec_refuses_unknown_join_kind():
    with pytest.raises(HelixError):
        spec(joins=[{"on": [["a.x", "b.y"]], "kind": "cross"}])


def test_evidence_defaults_to_key():
    s = spec()
    assert s.evidence == ["rx.rx_id"]


# --------------------------------------------------------------------------- #
#  The in-process join — the join SQL cannot make
# --------------------------------------------------------------------------- #
def rows(alias: str, items: list[dict]) -> list[dict]:
    return [{f"{alias}.{k}": v for k, v in r.items()} for r in items]


def test_inner_join_drops_unmatched_and_left_keeps_them():
    rowsets = {
        "rx": rows("rx", [
            {"rx_id": "RX-1", "drug_code": "AMOX"},
            {"rx_id": "RX-2", "drug_code": "NIMES"},   # discontinued agent
        ]),
        "drug": rows("drug", [{"agent_code": "AMOX", "drug_class": "Aminopenicillin"}]),
    }
    left = _join(spec(), rowsets)
    assert len(left) == 2
    orphan = next(r for r in left if r["rx.drug_code"] == "NIMES")
    assert "drug.drug_class" not in orphan  # kept, but with no partner columns

    inner = _join(
        spec(joins=[{"on": [["rx.drug_code", "drug.agent_code"]], "kind": "inner"}]),
        rowsets,
    )
    assert [r["rx.rx_id"] for r in inner] == ["RX-1"]


def test_multi_key_join_matches_on_the_tuple():
    s = spec(joins=[{"on": [["rx.pair_a", "drug.pair_a"],
                            ["rx.pair_b", "drug.pair_b"]], "kind": "inner"}])
    rowsets = {
        "rx": rows("rx", [{"rx_id": "1", "pair_a": "A", "pair_b": "B"},
                          {"rx_id": "2", "pair_a": "A", "pair_b": "C"}]),
        "drug": rows("drug", [{"pair_a": "A", "pair_b": "B", "severity": "major"}]),
    }
    out = _join(s, rowsets)
    assert len(out) == 1 and out[0]["drug.severity"] == "major"


def test_join_fanout_is_capped_not_silently_sampled():
    many = rows("rx", [{"rx_id": str(i), "k": 1} for i in range(300)])
    fan = rows("drug", [{"k": 1, "v": i} for i in range(300)])
    s = spec(joins=[{"on": [["rx.k", "drug.k"]], "kind": "inner"}])
    assert 300 * 300 > MAX_JOINED_ROWS
    with pytest.raises(HelixError):
        _join(s, {"rx": many, "drug": fan})


# --------------------------------------------------------------------------- #
#  Input mapping — dependency-resolved, never order-dependent
# --------------------------------------------------------------------------- #
def test_inputs_resolve_by_dependency_not_declaration_order():
    """The regression that actually happened: jsonb re-orders object keys, so
    `daily_mg` (referencing @doses_per_day) came back BEFORE `doses_per_day`
    after one round-trip through the database."""
    s = spec(inputs={
        # jsonb order: shortest key first — daily_mg before doses_per_day.
        "daily_mg": {"kind": "product", "of": ["rx.dose_mg", "@doses_per_day"]},
        "doses_per_day": {"kind": "map", "from": "rx.frequency",
                          "table": {"twice daily": 2}},
    })
    row = {"rx.dose_mg": 500, "rx.frequency": "twice daily"}
    assert build_inputs(s, row)["daily_mg"] == 1000.0


def test_map_without_default_is_unevaluable_not_zero():
    s = spec(inputs={"doses_per_day": {"kind": "map", "from": "rx.frequency",
                                       "table": {"once daily": 1}}})
    with pytest.raises(Unevaluable):
        build_inputs(s, {"rx.frequency": "every 6 hours"})


def test_map_default_is_used_when_declared():
    s = spec(inputs={"classes": {"kind": "map", "from": "rx.substance",
                                 "table": {"Penicillin": ["Aminopenicillin"]},
                                 "default": []}})
    assert build_inputs(s, {"rx.substance": "Latex"})["classes"] == []


def test_missing_join_partner_is_unevaluable():
    with pytest.raises(Unevaluable):
        build_inputs(spec(), {"rx.rx_id": "RX-2"})  # no drug.* columns at all


def test_null_column_is_unevaluable_not_none():
    with pytest.raises(Unevaluable):
        build_inputs(spec(), {"drug.drug_class": None})


def test_cyclic_inputs_refuse():
    s = spec(inputs={"a": {"kind": "product", "of": ["@b", "@b"]},
                     "b": {"kind": "product", "of": ["@a", "@a"]}})
    with pytest.raises(HelixError):
        build_inputs(s, {})


def test_non_numeric_product_operand_is_unevaluable():
    s = spec(inputs={"daily": {"kind": "product",
                               "of": ["rx.dose_mg", "rx.freq"]}})
    with pytest.raises(Unevaluable):
        build_inputs(s, {"rx.dose_mg": 500, "rx.freq": "twice daily"})

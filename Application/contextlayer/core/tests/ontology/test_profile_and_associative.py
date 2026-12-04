"""Ontology engineering as a MECHANISM, with no domain in the product.

A generic platform carries the *shape* of an ontology requirements
specification and knows nothing about any industry. A vertical is a customer's
row in `helix_ontology_profiles`, authored by a steward — never a module in this
repository, because shipping domain content makes a product into a collection of
use cases and the second customer in the same industry still has to change all
of it.

Two mechanisms are tested here:

* the **profile**, which overrides decisions the engine currently makes by
  hardcoded default, and changes nothing when absent;
* **associative-class detection**, which reads schema shape and is therefore the
  same test for every domain.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field

import pytest
from sqlalchemy import text

from app.ontology import associative, profile as profile_mod


class _Scoped:
    def __init__(self, session, org_id):
        self.session = session
        self.org_id = org_id


# --------------------------------------------------------------------------- #
#  Synthetic schemas — deliberately from NO real domain
# --------------------------------------------------------------------------- #
@dataclass
class _Col:
    name: str


@dataclass
class _Table:
    name: str
    columns: list = field(default_factory=list)
    foreign_keys: list = field(default_factory=list)


def _t(name, cols, fks=()):
    return _Table(
        name=name,
        columns=[_Col(c) for c in cols],
        foreign_keys=[{"table": f, "columns": []} for f in fks],
    )


def test_a_join_carrying_its_own_attributes_is_a_candidate():
    """The positive case, in a domain that does not exist.

    `alpha_beta_link` connects two things and records when the link held and
    what kind it was — which an edge cannot carry. Nothing about this test
    knows what alpha or beta are, which is the point.
    """
    tables = [
        _t("alpha_beta_link",
           ["link_id", "alpha_id", "beta_id", "valid_from", "valid_to", "link_type"],
           fks=["alpha", "beta"]),
    ]
    found = associative.detect(tables)
    assert len(found) == 1
    assert found[0].table == "alpha_beta_link"
    assert found[0].temporal is True
    assert set(found[0].connects) == {"alpha", "beta"}


def test_a_pure_join_table_is_correctly_left_as_an_edge():
    """Promoting every junction would double the entity count with concepts
    nobody asked for. A table with only keys IS a relationship."""
    tables = [_t("alpha_beta", ["alpha_id", "beta_id"], fks=["alpha", "beta"])]
    assert associative.detect(tables) == []


def test_a_measure_table_is_not_promoted():
    """Attributes that are neither temporal nor descriptive are usually
    measures. Promoting a fact table would model a metric as an entity."""
    tables = [_t("alpha_beta_facts",
                 ["alpha_id", "beta_id", "quantity", "amount", "weight"],
                 fks=["alpha", "beta"])]
    assert associative.detect(tables) == []


def test_a_self_reference_is_not_a_link():
    """A manager column pointing back at the same table is a hierarchy.

    Counted as a link it inflates every self-referencing entity to two — which
    on a real estate promoted a person table into a relationship between the
    two things its rows merely belong to.
    """
    tables = [_t("thing",
                 ["thing_id", "parent_thing_id", "name", "status", "created_date"],
                 fks=["thing", "other"])]
    found = associative.detect(tables)
    assert not found, (
        "a table linking only itself and one other is not a junction"
    )


def test_confidence_never_claims_certainty():
    """This reads schema SHAPE. It cannot read what a column name means.

    An earlier version scored the ratio of relational to descriptive attributes
    to separate an associative class from an entity that references others. It
    demoted a genuine associative class and left an obvious entity at maximum
    confidence — a heuristic tuned until it fit one dataset. The honest answer
    is a capped hint the proposing pass can overrule.
    """
    tables = [
        _t("alpha_beta_link",
           ["link_id", "alpha_id", "beta_id", "valid_from", "link_type"],
           fks=["alpha", "beta"]),
    ]
    for c in associative.detect(tables):
        assert c.confidence <= 0.7, (
            "a structural hint presented at near-certainty invites a reviewer "
            "to accept it without looking"
        )


def test_the_detector_names_no_domain():
    """The guard against the mistake this module exists to avoid.

    Any industry term in here would make the product a use case rather than a
    platform — and the next customer in that industry would still need it
    changed.
    """
    import ast
    import inspect

    # The whole module INCLUDING prose. A domain name in a comment is not a
    # functional dependency, but it is the first step toward one — and the
    # instruction here is that this product carries no use case at all.
    src = inspect.getsource(associative).lower()
    for term in ("payroll", "payslip", "employee", "patient", "invoice",
                 "gratuity", "clinical", "salary", "healthcare"):
        assert term not in src, f"the detector names a domain: {term!r}"

    # And no domain vocabulary reachable as DATA — a constant list of industry
    # terms would be a use case wearing a heuristic's clothes.
    tree = ast.parse(inspect.getsource(associative))
    literals = [
        n.value.lower() for n in ast.walk(tree)
        if isinstance(n, ast.Constant) and isinstance(n.value, str)
    ]
    for lit in literals:
        assert "payroll" not in lit and "patient" not in lit, lit


def test_the_profile_module_names_no_domain():
    import inspect

    src = inspect.getsource(profile_mod).lower()
    for term in ("payroll", "payslip", "patient", "clinical", "gratuity",
                 "salary", "invoice"):
        assert term not in src, f"the profile module names a domain: {term!r}"


# --------------------------------------------------------------------------- #
#  The profile
# --------------------------------------------------------------------------- #
@pytest.fixture
def lake(owner_engine, org_a):
    ids = {k: uuid.uuid4() for k in ("lake", "prod")}
    conn = owner_engine.connect()
    tx = conn.begin()
    conn.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org_a)})

    ws = conn.execute(text(
        "SELECT workspace_id FROM helix_lakes WHERE org_id = :o LIMIT 1"),
        {"o": org_a}).scalar()
    if ws is None:
        tx.rollback(); conn.close()
        pytest.skip("no workspace in this org")

    tag = ids["lake"].hex[:8]
    conn.execute(text(
        "INSERT INTO helix_lakes (id, org_id, workspace_id, key, name, scope_path) "
        "VALUES (:i, :o, :w, :k, 'profile fixture', :p)"),
        {"i": ids["lake"], "o": org_a, "w": ws, "k": f"prof-{tag}", "p": f"prof_{tag}"})
    conn.execute(text(
        "INSERT INTO helix_context_products (id, org_id, workspace_id, lake_id, key, name) "
        "VALUES (:i, :o, :w, :l, :k, 'Profile Product')"),
        {"i": ids["prod"], "o": org_a, "w": ws, "l": ids["lake"], "k": f"pp-{tag}"})

    yield ids, _Scoped(conn, org_a)
    tx.rollback()
    conn.close()


def _write(scoped, ids, *, product_id, state="active", **cols):
    payload = {
        "o": scoped.org_id, "l": ids["lake"], "p": product_id, "s": state,
        "preds": json.dumps(cols.get("allowed_predicates") or []),
        "conv": json.dumps(cols.get("naming_conventions") or {}),
        "dom": cols.get("domain"),
    }
    scoped.session.execute(text(
        "INSERT INTO helix_ontology_profiles "
        "  (org_id, lake_id, product_id, domain, allowed_predicates, "
        "   naming_conventions, state, approved_by, approved_at) "
        "VALUES (:o, :l, :p, :dom, CAST(:preds AS jsonb), CAST(:conv AS jsonb), :s, "
        "        CASE WHEN :s = 'active' THEN :o ELSE NULL END, "
        "        CASE WHEN :s = 'active' THEN now() ELSE NULL END)"),
        payload)


def test_no_profile_changes_nothing(lake):
    """The normal case, and the one that lets this ship without a form.

    A product that never opens the profile screen must behave exactly as it did
    before — otherwise adding the table would be adding a required input.
    """
    ids, scoped = lake
    assert profile_mod.active_profile(
        scoped, lake_id=ids["lake"], product_id=ids["prod"]) is None


def test_an_unapproved_profile_does_not_constrain_the_engine(lake):
    """`draft` is written; `active` is approved.

    If a draft narrowed the verb list, the review would be optional in the one
    place a profile has teeth.
    """
    ids, scoped = lake
    _write(scoped, ids, product_id=ids["prod"], state="draft",
           allowed_predicates=["part_of"])
    assert profile_mod.active_profile(
        scoped, lake_id=ids["lake"], product_id=ids["prod"]) is None


def test_an_empty_predicate_list_means_everything_not_nothing(lake):
    """The failure this would otherwise cause is silent and total.

    Reading an unset list as a prohibition would mute the engine the moment
    anybody saved a profile, and it would look like a model that stopped
    proposing relationships.
    """
    ids, scoped = lake
    _write(scoped, ids, product_id=ids["prod"], domain="anything")
    p = profile_mod.active_profile(scoped, lake_id=ids["lake"], product_id=ids["prod"])

    registry = ["part_of — a", "governs — b", "measures — c"]
    assert p.narrow_verbs(registry) == registry


def test_a_profile_can_only_narrow_never_widen(lake):
    """The type system stays the floor.

    A profile cannot authorise a verb the registry forbids between two node
    types — it intersects, never substitutes. Otherwise a customer could write
    a profile that proposes edges the write path then refuses.
    """
    ids, scoped = lake
    _write(scoped, ids, product_id=ids["prod"],
           allowed_predicates=["part_of", "not_in_registry"])
    p = profile_mod.active_profile(scoped, lake_id=ids["lake"], product_id=ids["prod"])

    assert p.narrow_verbs(["part_of — a", "governs — b"]) == ["part_of — a"]


def test_a_product_inherits_the_lakes_profile(lake):
    """The overlay, on the profile itself: a product uses its own if it has
    one, otherwise the lake's shared answers."""
    ids, scoped = lake
    _write(scoped, ids, product_id=None, domain="whatever the customer said")

    p = profile_mod.active_profile(scoped, lake_id=ids["lake"], product_id=ids["prod"])
    assert p is not None and p.domain == "whatever the customer said"


def test_the_products_own_profile_wins_over_the_lakes(lake):
    ids, scoped = lake
    _write(scoped, ids, product_id=None, domain="lake answer")
    _write(scoped, ids, product_id=ids["prod"], domain="product answer")

    p = profile_mod.active_profile(scoped, lake_id=ids["lake"], product_id=ids["prod"])
    assert p.domain == "product answer"


def test_an_active_profile_must_have_been_approved(lake):
    """Otherwise "active" means "written"."""
    ids, scoped = lake
    with pytest.raises(Exception):
        scoped.session.execute(text(
            "INSERT INTO helix_ontology_profiles (org_id, lake_id, state) "
            "VALUES (:o, :l, 'active')"),
            {"o": scoped.org_id, "l": ids["lake"]})


def test_the_prompt_omits_fields_nobody_filled(lake):
    """`Domain: None` teaches the model that the domain is unknown, which is
    worse than not raising the subject."""
    ids, scoped = lake
    _write(scoped, ids, product_id=ids["prod"])
    p = profile_mod.active_profile(scoped, lake_id=ids["lake"], product_id=ids["prod"])

    assert "None" not in p.as_prompt()

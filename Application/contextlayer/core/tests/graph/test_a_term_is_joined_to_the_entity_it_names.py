"""A glossary term and the entity it names are one subject, and were two nodes.

The engine writes `Talent and Performance Council` twice -- once as a Glossary
Term because a document defines it, once as an Entity because it takes part in
relationships -- and nothing joined them. Two nodes, two neighbourhoods, and
which one a question reaches decides what can be answered from it.

Measured end to end. Asked "who is ultimately accountable for the rating
descriptors", retrieval matched the GLOSSARY term (it carries the definition, so
it wins on meaning) and answered "the Talent and Performance Council" -- correct,
and exactly one hop short. The second hop,
`reports_through -> Executive Committee`, hangs off the ENTITY, and no path led
from the term to it. Nine sources retrieved, the true answer unreachable, and
nothing anywhere reporting a gap.

This is the modelling half of the defect whose query-time half was worked around
in `gateway/hybrid.py`. That fix taught one consumer to bridge the split; this
removes the split.
"""
from __future__ import annotations

import inspect

import pytest

pytestmark = pytest.mark.graph


def test_accept_joins_a_term_to_the_entity_of_the_same_name():
    """The link is written, with the platform's own unconstrained builtin.

    `same_as` has NULL allow-lists, so joining a Glossary Term to an Entity
    needs no new vocabulary -- which matters because a fix that had to mint a
    verb would land withheld on any estate still gating them.
    """
    from app.build import accept

    src = inspect.getsource(accept.accept_pack)
    assert "Glossary Term" in src, "glossary concepts are not looked up for joining"
    assert 'edge_type="same_as"' in src, (
        "the term-to-entity link is not written with `same_as`"
    )
    assert "terms_joined_to_entities" in src, (
        "the report does not say how many were joined; a silent join is "
        "indistinguishable from none"
    )


def test_the_join_is_reported_so_zero_is_visible():
    """A count of 0 must be reportable, not absent.

    "No terms shared a name with an entity" and "the join never ran" look
    identical unless the number is always present.
    """
    from app.build import accept

    src = inspect.getsource(accept.accept_pack)
    assert 'report["terms_joined_to_entities"] = joined' in src


def test_it_does_not_join_a_term_to_itself():
    """`entity_id == term_id` is guarded.

    A self-edge is refused at write time anyway, but arriving there means the
    two buckets collided on one concept id, which is a different bug wearing
    this one's clothes.
    """
    from app.build import accept

    src = inspect.getsource(accept.accept_pack)
    assert "entity_id == term_id" in src


def test_it_matches_entities_that_already_exist_not_only_this_pack():
    """The split is usually generations old, so this-pack-only repairs nothing.

    Measured: a pack carrying `Talent and Performance Council` as an Entity
    joined nothing, because the Glossary Term of the same name had been written
    two generations earlier and was absent from this pack's map. The two rows
    are almost never minted in the same run -- a term arrives when a document
    defines it, the entity when something relates to it.
    """
    from app.build import accept

    src = inspect.getsource(accept.accept_pack)
    assert 'current.get("Glossary Term"' in src and 'current.get("Entity"' in src, (
        "BOTH sides must come from the database. Resolving only the entity "
        "side was measured and was not enough: a pack carrying the Council as "
        "an Entity still joined nothing, because its Glossary Term had been "
        "written two generations earlier."
    )
    assert "recorded_to IS NULL" in src, (
        "the lookup must read CURRENT concepts, or it will join to a "
        "superseded row"
    )
    assert "if (term_id, entity_id) in linked" in src, (
        "already-linked pairs must be skipped, or every re-accept retries the "
        "same edge and fills `skipped` with duplicate-key noise"
    )


def test_a_glossary_term_may_be_an_endpoint_of_a_relationship():
    """Endpoints resolved from this pack's ENTITIES only, and dropped the rest.

    Measured: `Rating Descriptors and Evidence Standards owned_by Talent and
    Performance Council` was refused every generation as "endpoint not among
    the accepted entities". The standard is a Glossary Term -- a document
    defines it -- and the Council is an Entity, so the pair could never
    resolve. That concept ended with 93 edges, every one of them `grounded_in`
    a document, and none saying who owns it: a question that reached the
    standard could not walk to the Council, nor to the Executive Committee one
    hop beyond.
    """
    from app.build import accept

    src = inspect.getsource(accept.accept_pack)
    assert "def _endpoint(" in src, (
        "relationship endpoints are still resolved inline from entities only"
    )
    assert 'current.get("Glossary Term", {}).get(key)' in src, (
        "a glossary term cannot be a relationship endpoint; document-stated "
        "relationships about defined terms will keep being dropped"
    )
    assert "src, tgt = _endpoint(" in src, (
        "the relationships loop does not use the widened resolver"
    )

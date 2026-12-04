"""Ontology engineering — mechanisms, never domains.

Nothing in this package knows what industry a customer is in. What it knows is
the SHAPE of an ontology requirements specification, how to detect structures —
associative classes, identity candidates — from whatever schema is in front of
it, and how to hold terminology so that what people call a thing is searchable.

A vertical is a row in `helix_ontology_profiles`, authored by a steward. It is
never a module in this repository: shipping domain content would make a generic
product into a collection of use cases, and the second customer in the same
industry would still need all of it changed.
"""

from .profile import OntologyProfile, active_profile  # noqa: F401

__all__ = ["OntologyProfile", "active_profile"]

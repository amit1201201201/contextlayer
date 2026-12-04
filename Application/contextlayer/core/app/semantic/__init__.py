"""Deterministic semantic processing: no model is called from this package.

Everything here is a function of its input and its version. That is what makes
the P3 exit criterion — *re-running a deterministic stage on unchanged input is
byte-identical* — a testable claim rather than a hope, and it is why these
modules live apart from `app/graph/ontology_engine/`, where a model decides.
"""

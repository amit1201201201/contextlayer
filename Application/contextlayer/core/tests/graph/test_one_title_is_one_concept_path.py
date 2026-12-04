"""A concept's PATH is its identity, so two spellings are two concepts.

`write_concept` finds an existing concept by path. Two writers that slug one
title differently therefore do not update one row -- they create two, each with
its own edges, and nothing errors.

WHAT WAS IN THE DATABASE:

    entities/payslip-line   part_of   entities/payslip
    entities/payslip_line   part_of   entities/payslip

`ontology_engine/engine` and `graph/document_authoring` slugged with a HYPHEN;
`build/accept` and `graph/compile_stages` with an UNDERSCORE. That put
`Payslip Line -> part_of -> Payslip` on screen twice, which reads as a rendering
fault and is not one: the read layer de-duplicates by concept id and there were
genuinely two. `Absence Record`, `Human Capital Policy Handbook`,
`assessment cycle` and dozens of rules were split the same way.

`engine._slug` carried the docstring "One definition, two callers" -- it had
been consolidated WITHIN its module while diverging from the module beside it,
which is exactly the failure a per-module helper invites.

Nothing here is domain-specific. It is a string rule, and the same split would
have hit "Journal Entry" or "Adverse Event".
"""
from __future__ import annotations

import inspect

import pytest

pytestmark = pytest.mark.graph

TITLES = [
    "Payslip Line", "Absence Record", "Human Capital Policy Handbook",
    "assessment cycle", "Talent and Performance Council",
    # Deliberately awkward: a real hyphen, an ampersand, punctuation, casing.
    "Long-term absence", "Human Capital — Policy & Governance",
    "HC-POL-021", "Effective (median) rating",
]


def _writers():
    """Every module that turns a concept TITLE into a path segment."""
    from app.build import accept
    from app.graph import compile_stages, document_authoring
    from app.graph.ontology_engine import engine
    return {
        "build/accept": accept._slug,
        "graph/compile_stages": compile_stages._slug,
        "graph/document_authoring": document_authoring._slug,
        "ontology_engine/engine": engine._slug,
    }


@pytest.mark.parametrize("title", TITLES)
def test_every_concept_path_writer_agrees(title):
    """THE REGRESSION. One title, one segment, whichever stage got there first."""
    got = {name: fn(title) for name, fn in _writers().items()}
    assert len(set(got.values())) == 1, (
        f"writers disagree on {title!r}: {got}. A path is a concept's identity, "
        f"so this writes the same subject twice."
    )


def test_the_shared_function_is_what_they_all_use():
    """Agreement by coincidence is not agreement.

    Four helpers that happen to hold the same regex today drift the moment one
    is edited. Each must DELEGATE, so there is one place to change.
    """
    offenders = [
        name for name, fn in _writers().items()
        if "concept_slug" not in inspect.getsource(fn)
    ]
    assert not offenders, (
        f"these re-implement the rule instead of calling `naming.concept_slug`: "
        f"{offenders}"
    )


def test_a_title_that_is_only_punctuation_still_gets_a_path():
    from app.graph.naming import concept_slug
    assert concept_slug("—  &  —") == "untitled"
    assert concept_slug("") == "untitled"


def test_variants_covers_both_historical_spellings():
    """The reconciliation needs to find rows written before this was closed."""
    from app.graph.naming import variants
    assert variants("Payslip Line") == {"payslip_line", "payslip-line"}


def test_no_concept_in_this_database_is_split_across_spellings(scoped_session):
    """The property, over real data."""
    from sqlalchemy import text as T

    # EVERY ORG, NOT THIS SESSION'S. `scoped_session` picks the first org with a
    # lake, which on this machine is the FIXTURE org -- 952 concepts, none of
    # them split -- while the real tenant next to it held forty split titles.
    # Scoped to the session, this assertion was green over the wrong rows.
    #
    # This is a data-integrity property of the whole table, so it is checked
    # over the whole table. The connection these tests use is a superuser one,
    # so RLS does not narrow it; that is normally a hazard and here it is
    # exactly what the check needs.
    n = scoped_session.session.execute(
        T("SELECT count(*) FROM helix_concepts WHERE recorded_to IS NULL")
    ).scalar_one()
    if n < 50:
        pytest.skip(f"this database holds {n} concepts; nothing to prove")

    rows = scoped_session.session.execute(
        T(
            """
            SELECT title, org_id, count(DISTINCT path) AS paths,
                   string_agg(DISTINCT path, ' ; ') AS which
              FROM helix_concepts
             WHERE recorded_to IS NULL
             GROUP BY title, org_id, product_id
            HAVING count(DISTINCT path) > 1
            """
        )
    ).mappings().all()

    # WITHIN ONE FOLDER. `entities/career-coach` and `glossary/career_coach`
    # share a title and are NOT a slug split -- a term and the entity it names
    # are two concepts on purpose, joined by `same_as`. Comparing leaves alone
    # reported that pair as a defect.
    def _folder(path):
        return path.rsplit("/", 1)[0] if "/" in path else ""

    def _leaf(path):
        return path.rsplit("/", 1)[-1]

    split = []
    for r in rows:
        paths = r["which"].split(" ; ")
        for folder in {_folder(p) for p in paths}:
            here = [p for p in paths if _folder(p) == folder]
            if len({_leaf(p) for p in here}) > 1 and                len({_leaf(p).replace("-", "_") for p in here}) == 1:
                split.append(r)
                break
    assert not split, (
        "these titles exist under both spellings of one slug: "
        + "; ".join(f"{r['title']} -> {r['which']}" for r in split[:5])
    )

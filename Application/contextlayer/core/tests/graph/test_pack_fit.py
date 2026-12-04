"""Fitting a Hub pack to the estate that would adopt it.

Adoption used to be a bulk copy: filter the source RDF by namespace, write
whatever survived. Schema.org Health's 72 clinical classes all landed in a lake
whose EHR evidences maybe a dozen of them, and the other sixty sat in the graph
grounded in nothing, owned by nobody, ranked past by every retrieval.

The scoring is deliberately deterministic. A steward deciding what enters their
graph is owed a reason they can check, and *"the model thought it was relevant"*
is not one — the same reason reconciliation counts value overlap in SQL rather
than asking a model to estimate it.
"""

from __future__ import annotations

import pytest

from app.graph import pack_fit
from app.graph.pack_fit import GROUNDED, RELATED, UNEVIDENCED, _tokens

pytestmark = pytest.mark.graph


# ---------------------------------------------------------------------------
#  Tokenisation — where a scorer quietly goes wrong
# ---------------------------------------------------------------------------
def test_camel_case_is_split():
    """`AnatomicalStructure` arriving as one token matches nothing, and the
    whole pack reads as unevidenced for a reason that is our bug."""
    assert _tokens("AnatomicalStructure") == {"anatomical", "structure"}


def test_plurals_fold_but_short_words_are_left_alone():
    """`patients` → `patient` is the case that matters. `status` → `statu` is
    the case that must never happen."""
    assert "patient" in _tokens("patients")
    assert _tokens("status") == set(), "a stopword, and not stemmed to 'statu'"
    assert "gas" in _tokens("gas"), "four letters or fewer keep their s"


def test_stopwords_carry_no_signal():
    """Every pack has an 'Entity' and every schema has an 'id'. Matching on
    those produces confident nonsense."""
    assert _tokens("Medical Entity Type Code") == {"medical"}


def test_digits_and_fragments_are_dropped():
    assert _tokens("v2_tbl_01") == {"tbl"}


# ---------------------------------------------------------------------------
#  Tiering
# ---------------------------------------------------------------------------
def _report(concepts, objects):
    scoped = _Scoped(objects)
    return pack_fit.fit_pack(scoped, concepts=concepts)


def test_a_table_name_match_is_grounded():
    """`Patient` against a `patients` table: the customer has this thing, and
    they call it this."""
    r = _report(
        [{"path": "med/entities/patient", "title": "Patient"}],
        [("patients", ["id", "mrn", "birth_date"])],
    )
    assert r.fits[0].tier == GROUNDED
    assert "patients" in r.fits[0].why


def test_a_column_only_match_is_related_not_grounded():
    """`Allergy` against `encounters.allergy_flag` is real evidence that the
    concept matters here — but it is an attribute, not an entity, and that
    distinction is exactly what a steward should see before promoting it."""
    r = _report(
        [{"path": "med/entities/allergy", "title": "Allergy"}],
        [("encounters", ["id", "allergy_flag"])],
    )
    assert r.fits[0].tier == RELATED
    assert "encounters.allergy_flag" in r.fits[0].why


def test_no_match_is_reported_not_filtered():
    """Unevidenced concepts still come back. A steward modelling ahead of the
    data is doing something legitimate; they are simply not selected by
    default."""
    r = _report(
        [{"path": "med/entities/veterinary_practice", "title": "Veterinary Practice"}],
        [("patients", ["id", "mrn"])],
    )
    f = r.fits[0]
    assert f.tier == UNEVIDENCED
    assert f.as_dict()["recommended"] is False
    assert len(r.fits) == 1, "reported, never dropped"


def test_a_token_the_whole_pack_uses_does_not_ground_everything():
    """In Schema.org Health nearly every path contains 'medical'. If one table
    mentions medicine, matching on that token makes all 72 concepts look
    grounded — which is worse than no scoring at all, because it is confident."""
    concepts = [
        {"path": f"med/entities/medical_thing_{i}", "title": f"Medical Thing {i}"}
        for i in range(10)
    ]
    concepts.append({"path": "med/entities/patient", "title": "Patient"})
    r = _report(concepts, [("medical_patients", ["id"])])

    by_path = {f.path: f for f in r.fits}
    assert by_path["med/entities/patient"].tier == GROUNDED
    grounded = sum(1 for f in r.fits if f.tier == GROUNDED)
    assert grounded < len(concepts), "'medical' must not ground the entire pack"


def test_an_empty_estate_says_so_rather_than_blaming_the_pack():
    """Zero discovered objects is the honest reason a whole pack reads as
    unevidenced. Without saying so, a steward concludes the pack is a poor
    match for their business."""
    r = _report([{"path": "med/entities/patient", "title": "Patient"}], [])
    assert r.objects_considered == 0
    assert "Connect and discover a source first" in r.headline
    assert all(f.tier == UNEVIDENCED for f in r.fits)


def test_the_recommendation_is_a_selection_not_a_filter():
    r = _report(
        [
            {"path": "a/patient", "title": "Patient"},
            {"path": "a/whale", "title": "Whale"},
        ],
        [("patients", ["id"])],
    )
    d = r.as_dict()
    assert d["recommended_paths"] == ["a/patient"]
    assert len(d["concepts"]) == 2, "both are still offered"
    assert d["counts"] == {GROUNDED: 1, RELATED: 0, UNEVIDENCED: 1}


def test_sampled_values_are_never_read():
    """Names only. Reading values is the `profile()` side of the
    discover/profile boundary and needs the same elevation as reading a
    concept — a pack preview must not quietly cross it."""
    import inspect

    src = inspect.getsource(pack_fit._vocabulary)
    # The CODE, not the prose — the docstring explains why values are off
    # limits, and a bare substring check flags its own rationale.
    body = src[src.index('"""', src.index('"""') + 3) :]
    assert "sample" not in body.lower()
    assert "SELECT o.object_name, o.columns" in body


# ---------------------------------------------------------------------------
#  Stubs
# ---------------------------------------------------------------------------
class _Scoped:
    def __init__(self, objects):
        self.session = _Session(objects)
        self.org_id = "org"


class _Session:
    def __init__(self, objects):
        self._objects = objects

    def execute(self, stmt, params=None):
        return _Result(
            [
                _Row(name, [{"name": c} for c in cols])
                for name, cols in self._objects
            ]
        )


class _Row:
    def __init__(self, object_name, columns):
        self.object_name = object_name
        self.columns = columns
        self.source_name = "test-source"
        self.connection_id = "conn-1"


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows

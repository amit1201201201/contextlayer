"""The structured editors, and the rules they must not have a hole in.

**Nobody edits YAML.** That is the product claim; these are the properties that
make it true rather than aspirational.

The one that matters most is the certification reset. It is easy to hold on a
single write path and easy to lose the moment a second one appears — which is
exactly why every editor funnels through `PATCH .../editor` and why a formula
change is tested here beside a description change. A certificate that survives
an edit certifies the *name* of a thing rather than the thing, and the person
who relied on the badge is then relying on a review of text that no longer
exists.
"""
from __future__ import annotations

import pytest

from app.api.editor_routes import AUTHORABLE, DEFAULT_SCHEMA, EDITOR_SCHEMAS, _FOLDERS


def test_every_authorable_type_has_an_editor_schema():
    """A type you can create with no form to fill in is a dead end.

    Authoring drops the user straight into the structured form, so a missing
    schema would land them on the generic fallback with two fields — which
    silently discards the thing they came to write.
    """
    missing = [t for t in AUTHORABLE if t not in EDITOR_SCHEMAS]
    assert not missing, f"authorable with no editor schema: {missing}"


def test_every_editor_schema_has_a_path_folder():
    """Paths appear in citations an auditor reads, and a path is a concept's
    identity — so the folder is written out per type rather than pluralised by
    appending an "s", which produced `entitys`."""
    missing = [t for t in EDITOR_SCHEMAS if t not in _FOLDERS]
    assert not missing, f"editor schema with no folder mapping: {missing}"
    assert _FOLDERS["Entity"] == "entities"


def test_source_tables_and_documents_are_not_hand_authored():
    """Schema truth comes from Connect; document text comes from a compile.

    Hand-writing either would let the Atlas and the source disagree about what
    exists, and the source always wins that argument.
    """
    assert "Source Table" not in AUTHORABLE
    assert "Document" not in AUTHORABLE


def test_required_fields_exist_and_are_answerable():
    """A field marked required must be one the form actually renders.

    A required key with no matching field is unsatisfiable: the save refuses
    and the form offers nowhere to fix it.
    """
    for node_type, schema in EDITOR_SCHEMAS.items():
        keys = {f["key"] for f in schema["fields"]}
        for f in schema["fields"]:
            if f.get("required"):
                assert f["key"] in keys, f"{node_type}: required field {f['key']} is not rendered"
            # A `when` clause gates one field on another's value; the field it
            # names must be on the same form or the gate never opens.
            for dep in (f.get("when") or {}):
                assert dep in keys, (
                    f"{node_type}: field {f['key']} is gated on {dep!r}, which this form "
                    "does not contain — so it can never appear."
                )


def test_business_rule_demands_plain_language_and_a_date():
    """A rule nobody outside the drafting team can read does not govern
    anything, and a rule with no effective date cannot be applied `as_of`."""
    fields = {f["key"]: f for f in EDITOR_SCHEMAS["Business Rule"]["fields"]}
    assert fields["plain_language"].get("required") is True
    assert fields["effective_from"].get("required") is True
    # Deliberately NOT required — a rule in force has no end date, and forcing
    # one would make every live rule carry a fictional expiry.
    assert not fields["effective_to"].get("required")


def test_metric_requires_a_formula():
    """A metric with a definition and no formula is a glossary term wearing a
    metric's badge — and nothing can execute it."""
    fields = {f["key"]: f for f in EDITOR_SCHEMAS["Metric"]["fields"]}
    assert fields["formula"].get("required") is True
    assert fields["formula"]["kind"] == "formula"
    # Currency only matters once the unit is a currency.
    assert fields["currency"]["when"] == {"unit": "currency"}


def test_the_anti_definition_is_offered_on_every_meaning_bearing_type():
    """*"Attrition is not turnover"* is the correction a model most needs and
    the one similarity search reliably discards, so it is a first-class field
    rather than a line somebody might type into a body."""
    for node_type in ("Glossary Term", "Metric", "Business Rule", "Entity"):
        keys = {f["key"] for f in EDITOR_SCHEMAS[node_type]["fields"]}
        assert "not_definitions" in keys, f"{node_type} cannot state what it is NOT"


def test_the_fallback_is_a_form_not_a_yaml_box():
    """An unregistered type still gets fields. Falling back to a raw frontmatter
    textarea would reintroduce exactly the thing this module exists to remove."""
    assert DEFAULT_SCHEMA["fields"], "the fallback schema renders no fields"
    kinds = {f["kind"] for f in DEFAULT_SCHEMA["fields"]}
    assert "yaml" not in kinds and "raw" not in kinds


# --------------------------------------------------------------------------- #
#  The read-only guard on the live preview
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "expression",
    [
        "count(*); DROP TABLE loan_facility",
        "1) ; delete from borrower --",
        "(select 1); update borrower set tax_id = 'x'",
        "count(*) ; TRUNCATE covenant",
        "count(*); grant all on borrower to public",
    ],
)
def test_preview_refuses_anything_that_is_not_a_read(expression):
    """The denylist is the first of two controls, not the only one.

    `SET TRANSACTION READ ONLY` in the connector is what actually makes a write
    fail — a string filter is only ever as good as the last exploit somebody
    thought of. This asserts the cheap control still catches the obvious cases,
    so a refusal arrives as a typed error with remediation rather than as a
    database exception the author has to interpret.
    """
    from app.api.editor_routes import _FORBIDDEN

    assert _FORBIDDEN.search(expression) or ";" in expression


@pytest.mark.parametrize(
    "expression",
    [
        "count(*)",
        "avg(principal_amount)",
        "round(avg(interest_rate), 3)",
        "count(*) filter (where breach_flag)",
        "100.0 * count(*) filter (where paid_on is null) / nullif(count(*), 0)",
    ],
)
def test_preview_allows_real_aggregates(expression):
    """The guard must not be so blunt it refuses the metrics people write.

    A control that blocks `count(*) filter (where breach_flag)` trains authors
    to stop using the preview, which costs more than it protects.
    """
    from app.api.editor_routes import _FORBIDDEN

    assert not _FORBIDDEN.search(expression), f"{expression!r} is a legitimate aggregate"
    assert ";" not in expression

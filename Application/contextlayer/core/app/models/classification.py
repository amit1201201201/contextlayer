"""Classification is a **tenant-owned ruleset**, not a list of business words.

This table exists to delete a specific defect. The POC decided what a table
*meant* from literals compiled into the product::

    _PREFIX = ("<dept>_", "<dept>_", "v_")
    if name.startswith("<dept>_"):  return "<Department>"
    if "salary" in name:            return "confidential"

The placeholders stand in for two department names one customer happened to use;
they are written this way so that no copy of them survives in this lineage.

Three separate failures live in those three lines, and only the first is
obvious:

* **It is wrong for every customer who does not name things that way.** A
  customer whose warehouse is prefixed ``core_`` / ``ops_`` gets ``General`` for
  its entire estate, and nothing in the product says so.
* **It is unauditable.** A steward cannot see, change, or disagree with a rule
  that exists only in a Python file. "Why is this table Confidential?" has no
  answer to give them, and a label nobody can interrogate is a label nobody
  should trust.
* **It is invisible when it is right for the wrong reason.** A table carrying
  one of those prefixes for an unrelated reason is labelled confidently and
  incorrectly, and confident-and-incorrect is strictly worse than absent — an
  absent label gets curated, a wrong one gets believed.

So the rules move into the tenant's own data, under the tenant's own RLS, with
provenance and an owner. **A new tenant starts with this table EMPTY**, and an
empty ruleset produces *no* suggestion — never ``internal``, never a guessed
domain. :mod:`app.connect.classify` is where that promise is kept.

Three properties are worth stating because each is a decision, not a detail:

**The vocabulary of signals is generic; the vocabulary of meaning is the
tenant's.** A rule matches on things every dataset has — a column name, a
declared type, the shape of sampled values, cardinality — and asserts things
only the customer can know: their sensitivity label, their domain name, their
tags. The engine ships knowing how to look, never what it will find.

**Precedence is ``priority``, not a ladder we invented.** Helix does not rank
``public`` < ``internal`` < ``confidential`` < ``pii`` when resolving a
conflict, because ranking them is itself an opinion about the customer's risk
model. The first rule to match in the tenant's declared order wins, and every
rule it out-ranked is still recorded as evidence, so a disagreement is visible
rather than lost.

**A rule that asserts nothing is a defect, and the database says so.** The
``asserts_something`` check refuses a row with no sensitivity, no domain and no
tags: a rule that matches thousands of columns and changes nothing is
indistinguishable from a rule that is quietly broken.
"""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    Text,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from ..db.base import HelixBase
from ..db.types import JSONBType, Ltree, PctT, SensitivityT, UUIDType
from ._mixins import (
    DataClassMixin,
    TenantMixin,
    TimestampMixin,
    tenant_unique,
)

#: How a rule looks at an object — **never what it expects to find there**.
#:
#: Every kind here is a property of data in general rather than of any industry:
#: a name, a declared type, the shape of a sampled value, how many distinct
#: values there are, and what earlier rules already concluded. That is the whole
#: catalogue, and it is deliberately small — a match kind is a capability the
#: engine must implement, so the set grows only when a signal genuinely cannot
#: be expressed by the existing ones.
MATCH_KINDS: dict[str, str] = {
    # Structure — the control plane. Evaluable with zero access to values.
    "object_name_regex": "regex over 'schema.object' and over the bare object name",
    "column_name_regex": "regex over a column name, lowercased",
    "column_type": "regex over the declared column type, lowercased",
    # Shape — requires profiling, which is the DATA plane and separately elevated.
    "value_regex": "regex over sampled values; fires on a fraction, not one hit",
    "cardinality": "a comparison over distinct/row counts, e.g. 'distinct <= 12'",
    # Composition — lets a ruleset be layered instead of repeated.
    "tag": "regex over tags asserted by HIGHER-priority rules on the same target",
    # Naming only. Carries no meaning and may assert none.
    "object_name_prefix": "a LITERAL prefix stripped from display titles",
}

#: Where a rule came from, which is the question a steward asks second (the
#: first being "what matched?"). ``builtin`` rows arrived from a shipped pack an
#: admin explicitly imported — they are still tenant rows, editable and
#: deletable; nothing about them is privileged. ``steward`` marks a rule written
#: in response to a confirmed or rejected suggestion, which is the trail that
#: makes the ruleset improve rather than accumulate.
RULE_PROVENANCE = ("builtin", "tenant", "steward")

#: The platform's sensitivity vocabulary, mirroring the ``helix_sensitivity_t``
#: domain declared by migration ``0000_helix_conventions``. This is a
#: *platform* vocabulary — it says how carefully a thing must be handled, not
#: what business it belongs to — so it is the one list that is not tenant-owned.
SENSITIVITY_VALUES = ("public", "internal", "confidential", "pii")


class ClassificationRule(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """One tenant-owned rule: *when this signal appears, suggest this meaning.*

    The row is the whole explanation. Everything a steward needs in order to
    agree or disagree — what was looked at, what was asserted, how sure the
    author was, who wrote it and where it came from — is on the record they can
    open, and :mod:`app.connect.classify` copies it into the evidence rather
    than paraphrasing it.

    ``data_class`` keeps the mixin's ``content`` default rather than being
    relaxed to ``operational_metadata``. A pattern is configuration, so the
    relaxation would be defensible — but a steward is perfectly capable of
    pasting a real identifier into a regex box, and the two mistakes are not
    symmetric: treating configuration as content is conservative, treating
    content as metadata is a residency violation.
    """

    __tablename__ = "helix_classification_rules"

    #: Where the rule applies, as an ltree prefix. ``NULL`` means org-wide.
    #:
    #: This is layer-3 scoping, evaluated in the repository layer exactly like
    #: ``helix_lakes.scope_path`` — RLS answers "which org?" and has no opinion
    #: beyond that, so without this predicate one workspace's naming convention
    #: silently classifies another's tables inside the same tenant.
    scope_path: Mapped[str | None] = mapped_column(Ltree, nullable=True)

    #: What a steward sees in a list. Not an identifier — two rules may share it.
    label: Mapped[str | None] = mapped_column(Text)

    match_kind: Mapped[str] = mapped_column(Text, nullable=False)

    #: The regex, comparison expression, or literal prefix — interpreted
    #: according to ``match_kind``. Stored as written so the steward reading the
    #: evidence sees the same text they typed.
    pattern: Mapped[str] = mapped_column(Text, nullable=False)

    #: For ``value_regex`` only: the share of sampled values that must match
    #: before the rule fires. One matching value in two hundred is a coincidence;
    #: firing on it is how a column of free text becomes "pii" forever.
    #: ``NULL`` defers to the engine's documented default.
    min_match_fraction: Mapped[float | None] = mapped_column(PctT())

    # ----------------------------------------------------------------- #
    #  What the rule asserts. All three are optional; at least one is
    #  required, and the database enforces that rather than trusting the
    #  form that wrote the row.
    # ----------------------------------------------------------------- #
    assigns_sensitivity: Mapped[str | None] = mapped_column(SensitivityT())

    #: The tenant's own word. Helix ships none and infers none: a domain
    #: vocabulary is the customer's organisational language, and a default here
    #: would be precisely the hardcoded guess this table exists to delete.
    assigns_domain: Mapped[str | None] = mapped_column(Text)

    #: A JSON array of strings. Free-form by design, with one convention the
    #: shipped pack follows: ``pii_category:<kind>`` (``pii_category:email``,
    #: ``pii_category:government_id``) so a tag rule can act on the category
    #: without re-stating every pattern that detects one.
    assigns_tags: Mapped[list] = mapped_column(
        JSONBType, nullable=False, server_default=text("'[]'::jsonb")
    )

    #: How sure the *author* is, 0–1. It is carried into the suggestion
    #: untouched and never combined across rules into a number nobody can
    #: reconstruct — a confidence a steward cannot trace back to a decision
    #: somebody made is decoration.
    confidence: Mapped[float] = mapped_column(
        PctT(), nullable=False, server_default=text("0.5")
    )

    #: Lower runs first and wins ties. This is the tenant's precedence, and it
    #: is the only precedence: see the module docstring on why the sensitivity
    #: vocabulary is deliberately left unranked.
    priority: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("100")
    )

    #: Disabling beats deleting. A rule that produced suggestions stewards have
    #: already acted on is part of the audit trail of those decisions.
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )

    provenance: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'tenant'")
    )

    #: Which imported pack a ``builtin`` row came from, so a later import can
    #: recognise its own rows instead of duplicating them beside a steward's
    #: edits.
    ruleset_key: Mapped[str | None] = mapped_column(Text)

    #: Free text shown to the steward as part of *why*. The rule's own words
    #: beat any sentence the engine could assemble from the pattern.
    rationale: Mapped[str | None] = mapped_column(Text)

    created_by: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    #: Set when a steward last confirmed a suggestion this rule produced. A
    #: rule that has fired ten thousand times and been confirmed never is the
    #: single most useful thing to show on a rules screen.
    last_confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        tenant_unique("helix_classification_rules"),
        # The natural key. NULLS NOT DISTINCT is required, not cosmetic: without
        # it two org-wide rules (scope_path IS NULL) with the same kind and
        # pattern stop colliding, and a re-import of the shipped pack silently
        # doubles every rule in the tenant.
        Index(
            "helix_classification_rules_uk",
            "org_id",
            "scope_path",
            "match_kind",
            "pattern",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        # The load path: enabled rules for one org in precedence order.
        Index(
            "ix_helix_classification_rules_eval",
            "org_id",
            "priority",
            postgresql_where=text("enabled"),
        ),
        Index(
            "ix_helix_classification_rules_scope",
            "scope_path",
            postgresql_using="gist",
        ),
        CheckConstraint(
            "match_kind IN ('object_name_regex','column_name_regex','column_type',"
            "'value_regex','cardinality','tag','object_name_prefix')",
            name="match_kind",
        ),
        CheckConstraint(
            "provenance IN ('builtin','tenant','steward')", name="provenance"
        ),
        CheckConstraint("length(btrim(pattern)) > 0", name="pattern_not_blank"),
        # The same bound the engine applies, stated where it cannot drift from
        # it. Python's `re` has no timeout, so a pattern's length is the only
        # cheap bound on backtracking cost — and an unbounded pattern in the
        # unique index below would eventually exceed btree's row limit and fail
        # the insert with an error about pages that explains nothing.
        CheckConstraint("length(pattern) <= 512", name="pattern_length_bounded"),
        CheckConstraint("priority >= 0", name="priority_non_negative"),
        CheckConstraint("jsonb_typeof(assigns_tags) = 'array'", name="tags_are_an_array"),
        # A rule that matches and asserts nothing is not a no-op, it is a defect
        # wearing a no-op's clothes: it looks configured on the rules screen and
        # changes nothing in the suggestions. The one exception is the naming
        # prefix, whose entire job is to assert no meaning at all.
        CheckConstraint(
            "match_kind = 'object_name_prefix'"
            " OR assigns_sensitivity IS NOT NULL"
            " OR assigns_domain IS NOT NULL"
            " OR jsonb_array_length(assigns_tags) > 0",
            name="asserts_something",
        ),
        # A naming prefix is not a place to hide a classification.
        CheckConstraint(
            "match_kind <> 'object_name_prefix'"
            " OR (assigns_sensitivity IS NULL AND assigns_domain IS NULL"
            "     AND jsonb_array_length(assigns_tags) = 0)",
            name="prefix_rules_assert_no_meaning",
        ),
        # min_match_fraction belongs to value sampling and nothing else.
        CheckConstraint(
            "min_match_fraction IS NULL OR match_kind = 'value_regex'",
            name="match_fraction_is_for_value_rules",
        ),
        {
            "comment": (
                "TENANT-OWNED classification rules. Ships EMPTY for a new tenant; "
                "an empty ruleset yields NO suggestion rather than a default one."
            )
        },
    )


__all__ = [
    "ClassificationRule",
    "MATCH_KINDS",
    "RULE_PROVENANCE",
    "SENSITIVITY_VALUES",
]

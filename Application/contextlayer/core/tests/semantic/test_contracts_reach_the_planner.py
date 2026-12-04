"""The declared contract had one writer and no readers.

`NORMALIZE` has run on every build since P3, writing a row per column into
`helix_column_normalizations` — canonical form, dimension, currency evidence,
the exemplars that prove the transform, and a review item for every column
nobody could settle. Measured on this branch before these tests existed:

    grep -rn "helix_column_normalizations" app/
    app/semantic/normalize.py     <- the only file

    grep -rn "normalization" app/api/ frontend/src/
    (nothing)

So the planner was shown `amount numeric`, wrote `SUM(amount)`, and returned a
figure that added sterling to euros — while a row in the database said, in as
many words, that nothing in the estate declares which currency that column
holds. The declaration was not missing. It was unread.

These tests hold the reading end shut. Three properties, and the first is the
one that decays quietly:

* **The catalogue card actually carries the note.** A contract loaded into
  `Source` and never rendered is the same defect one layer along, and it would
  pass every test written about `planner_note` alone. Asserted on `_source_card`
  output, which is what the model is handed.
* **The note is rationed.** A note per column is a card whose notes get skipped.
* **An advisory is attached to the statement that runs**, not to the shape of
  the SQL — grouping by the currency column removes it, because grouping makes
  the total correct.
"""

from __future__ import annotations

import ast
import inspect
import textwrap
import uuid

import pytest


def _body(fn) -> str:
    """Source with the docstring dropped, so a test cannot pass on a comment."""
    src = textwrap.dedent(inspect.getsource(fn))
    tree = ast.parse(src)
    node = tree.body[0]
    if (node.body and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)):
        node.body = node.body[1:]
    return ast.unparse(tree)


def _contract(name, dimension, *, state="declared", code=None, evidence=None,
              form="decimal", currency=None, sample_rows=0, unparsed=0):
    from app.semantic.contracts import ColumnContract

    warnings = ()
    if code:
        warnings = ({"code": code, "message": "…", "evidence": evidence or {}},)
    return ColumnContract(
        column_name=name, family="numeric", dimension=dimension,
        canonical_form=form, state=state, canonical_currency=currency,
        sample_rows=sample_rows, unparsed_rows=unparsed, warnings=warnings,
    )


@pytest.fixture
def payroll():
    """One table whose money column carries its currency per row, and one whose
    money column carries no currency at all."""
    from app.gateway.hybrid import Source

    source = Source(
        uuid.uuid4(), "payroll/tables/payslips", "Payslips", "Monthly pay",
        uuid.uuid4(), "hr", "payslips",
        ("id", "amount", "currency", "net_pay", "headcount"), (),
        column_types={
            "id": "bigint", "amount": "numeric", "currency": "text",
            "net_pay": "numeric", "headcount": "integer",
        },
    )
    source.column_contracts.update({
        "amount": _contract("amount", "money", code="currency_from_sibling",
                            evidence={"column": "currency"}),
        "net_pay": _contract("net_pay", "money", state="ambiguous",
                             code="unresolved_currency"),
        "headcount": _contract("headcount", "unknown"),
        "id": _contract("id", "dimensionless"),
    })
    return source


# --------------------------------------------------------------------------- #
#  1 · The note reaches the model, and only when it is worth reaching it
# --------------------------------------------------------------------------- #
class TestTheCardCarriesTheContract:
    def test_the_unresolved_currency_is_on_the_card_the_planner_reads(self, payroll):
        """Not `planner_note` in isolation — `_source_card`, which is the thing
        serialised into the prompt."""
        from app.gateway.hybrid import _source_card

        line = next(c for c in _source_card(payroll)["columns"]
                    if c.startswith("net_pay "))
        assert "numeric" in line, "the declared type must survive the annotation"
        assert "currency" in line.lower()
        assert "SUM" in line, "the planner is told what NOT to do, not merely informed"

    def test_the_per_row_currency_names_the_column_to_group_by(self, payroll):
        from app.gateway.hybrid import _source_card

        line = next(c for c in _source_card(payroll)["columns"]
                    if c.startswith("amount "))
        assert "`currency`" in line, (
            "naming the sibling is the whole value — 'group by something' is "
            "not an instruction a planner can follow"
        )

    def test_an_ordinary_column_gains_nothing(self, payroll):
        """The rationing rule. `id bigint dimensionless/decimal` tells the
        planner strictly less than `id bigint` already did, and a card where
        every line is annotated is a card whose annotations are skipped."""
        from app.gateway.hybrid import _source_card

        columns = _source_card(payroll)["columns"]
        assert "id bigint" in columns
        assert "headcount integer" in columns

    def test_a_source_with_no_contracts_renders_exactly_as_before(self):
        """Every product built before NORMALIZE ran has no declarations at all,
        and must not acquire an empty annotation because of it."""
        from app.gateway.hybrid import Source, _source_card

        bare = Source(
            uuid.uuid4(), "p/tables/t", "T", "", uuid.uuid4(), "s", "t",
            ("a",), (), column_types={"a": "text"},
        )
        assert _source_card(bare)["columns"] == ["a text"]

    def test_the_categorical_values_are_not_displaced_by_the_note(self, payroll):
        """Two annotations on one column, both of which stop a different bug.
        The value list was added first and must survive the contract landing
        beside it."""
        from app.gateway.hybrid import _source_card

        payroll.column_values["currency"] = ["GBP", "EUR"]
        line = next(c for c in _source_card(payroll)["columns"]
                    if c.startswith("currency "))
        assert "'GBP'" in line and "'EUR'" in line


# --------------------------------------------------------------------------- #
#  2 · The advisory belongs to the statement, not to the column
# --------------------------------------------------------------------------- #
class TestTheAdvisoryFollowsTheQuery:
    def test_an_ungrouped_total_over_a_per_row_currency_is_flagged(self, payroll):
        from app.gateway.hybrid import validate_sql

        out = validate_sql("SELECT SUM(p.amount) AS total FROM hr.payslips p",
                           [payroll], row_filters=[])
        assert out.advisories, "this total adds different currencies together"
        assert "currency" in out.advisories[0]

    def test_grouping_by_the_currency_column_removes_it(self, payroll):
        """Because grouping makes the answer correct. An advisory that survived
        the fix would teach people to ignore advisories."""
        from app.gateway.hybrid import validate_sql

        out = validate_sql(
            "SELECT p.currency, SUM(p.amount) AS total FROM hr.payslips p "
            "GROUP BY p.currency",
            [payroll], row_filters=[],
        )
        assert out.advisories == ()

    def test_an_unresolved_currency_cannot_be_grouped_away(self, payroll):
        """There is no column to group by. The estate does not know, and no SQL
        the planner can write makes it know."""
        from app.gateway.hybrid import validate_sql

        out = validate_sql(
            "SELECT p.currency, SUM(p.net_pay) AS total FROM hr.payslips p "
            "GROUP BY p.currency",
            [payroll], row_filters=[],
        )
        assert len(out.advisories) == 1
        assert "net_pay" in out.advisories[0]

    def test_counting_rows_of_mixed_currency_is_not_flagged(self, payroll):
        """COUNT is the one aggregate a currency cannot corrupt: it returns the
        number of rows, which is what was asked."""
        from app.gateway.hybrid import validate_sql

        out = validate_sql("SELECT COUNT(p.amount) AS n FROM hr.payslips p",
                           [payroll], row_filters=[])
        assert out.advisories == ()

    def test_selecting_the_column_without_aggregating_is_not_flagged(self, payroll):
        """Returning the rows is exactly what a caller should do when the
        currency is unknown, so it must not be discouraged."""
        from app.gateway.hybrid import validate_sql

        out = validate_sql("SELECT p.amount, p.currency FROM hr.payslips p",
                           [payroll], row_filters=[])
        assert out.advisories == ()

    def test_the_planner_writing_a_different_case_is_still_covered(self, payroll):
        """Discovery recorded `amount`; nothing stops the model writing
        `AMOUNT`. A contract missed on a spelling difference is a contract that
        silently does not apply."""
        from app.gateway.hybrid import validate_sql

        out = validate_sql("SELECT SUM(p.AMOUNT) AS total FROM hr.payslips p",
                           [payroll], row_filters=[])
        assert out.advisories

    def test_an_uncontracted_source_produces_no_advisories(self):
        from app.gateway.hybrid import Source, validate_sql

        bare = Source(
            uuid.uuid4(), "p/tables/t", "T", "", uuid.uuid4(), "s", "t",
            ("a",), (), column_types={"a": "numeric"},
        )
        out = validate_sql("SELECT SUM(t.a) FROM s.t t", [bare], row_filters=[])
        assert out.advisories == ()


# --------------------------------------------------------------------------- #
#  3 · The wiring itself — the half that was missing, not the half that worked
# --------------------------------------------------------------------------- #
class TestTheContractIsActuallyLoaded:
    """`classify` was correct for a year while `profile=` was never passed to
    it (see `tests/ontology/test_profile_reaches_the_build.py`). Every test
    above would pass against a `_catalogue` that never reads a declaration,
    because they hand the contracts in by hand."""

    def test_the_catalogue_reads_the_declarations(self):
        from app.gateway import hybrid

        body = _body(hybrid._catalogue)
        assert "contracts.for_objects" in body, (
            "the planner's catalogue must load the declared contract; without "
            "this call every Source arrives with an empty one"
        )
        assert "column_contracts" in body

    def test_the_advisories_are_computed_where_the_columns_are_resolved(self):
        """Not from the rendered SQL afterwards. A second parse is a second
        reader of the same statement that can disagree with the first."""
        from app.gateway import hybrid

        assert "contracts.advisories" in _body(hybrid.validate_sql)

    def test_the_advisories_reach_the_person_asking(self):
        from app.gateway import hybrid

        body = _body(hybrid.ask)
        assert "validated.advisories" in body, (
            "an advisory computed and dropped is worse than none — it reads as "
            "a checked answer"
        )
        assert "cannot_be_promised" in body, (
            "the answer model must carry the caveat into the prose; the "
            "envelope's warnings list is not what anybody reads"
        )

    def test_the_answer_prompt_demands_the_caveat_be_stated(self):
        assert "cannot_be_promised" in hybrid_answer_prompt()


def hybrid_answer_prompt() -> str:
    from app.gateway.hybrid import ANSWER_PROMPT

    return ANSWER_PROMPT

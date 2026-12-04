"""A guessed literal value must be repairable, on BOTH planner paths.

`absence_type = 'sick leave'` against a column whose values are `sick_leave` is
valid SQL. It returns zero rows and no error, so nothing anywhere reports a
problem -- the answer says nobody took sick leave, which is false and sounds
measured. This is the worst shape a defect can take in this system, and it is
why the repair exists.

Two things are asserted, because the first version of the repair had both wrong:
it read the SQL with a REGEX that silently matched nothing, and it lived on one
of the two planner paths.
"""

from __future__ import annotations

import ast
import inspect
import textwrap

from app.gateway import hybrid


class TestFiltersComeFromTheAST:
    """`validate_sql` already parses the statement. Parse it once, properly."""

    def test_simple_equality(self) -> None:
        assert hybrid._literal_filters(
            "SELECT a FROM t WHERE t.absence_type = 'sick leave'"
        ) == {"absence_type"}

    def test_in_list(self) -> None:
        """The regex saw only the first element of an IN list."""
        assert hybrid._literal_filters(
            "SELECT a FROM t WHERE t.kind IN ('a', 'b', 'c')"
        ) == {"kind"}

    def test_like_and_inequality(self) -> None:
        """Neither was matched at all before."""
        assert hybrid._literal_filters("SELECT a FROM t WHERE t.name LIKE 'x%'") == {"name"}
        assert hybrid._literal_filters("SELECT a FROM t WHERE t.st <> 'open'") == {"st"}

    def test_numbers_are_not_vocabulary(self) -> None:
        """A numeric comparison has no spelling to get wrong."""
        assert hybrid._literal_filters("SELECT a FROM t WHERE t.n = 5") == set()

    def test_unparseable_sql_yields_nothing(self) -> None:
        """A repair path must not raise on input it cannot read."""
        assert hybrid._literal_filters("this is not sql") == set()


class TestBothPlannerPathsRepair:
    """One bug gets one repair.

    The retry was written inside `_plan_side` only, so a CROSS-SOURCE question
    recovered from a guessed enum value while a SINGLE-SOURCE question with the
    identical defect returned nothing -- on the commoner path of the two. That
    was where the fix happened to be written, not a decision about where it
    belonged.
    """

    @staticmethod
    def _calls(fn) -> int:
        tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
        return sum(
            1 for n in ast.walk(tree)
            if isinstance(n, ast.Call)
            and getattr(n.func, "id", None) == "_retry_with_real_values"
        )

    def test_the_federated_half_repairs(self) -> None:
        assert self._calls(hybrid._plan_side) == 1

    def test_the_main_path_repairs(self) -> None:
        assert self._calls(hybrid.ask) == 1, (
            "`ask` does not call the repair, so a single-source question whose "
            "planner guessed an enum value silently answers 'none'"
        )

    def test_the_repair_is_bounded_to_one_attempt(self) -> None:
        """One extra read on an empty result -- never a loop."""
        src = textwrap.dedent(inspect.getsource(hybrid._retry_with_real_values))
        tree = ast.parse(src)
        loops = [n for n in ast.walk(tree) if isinstance(n, (ast.For, ast.While))]
        assert not loops, (
            "the repair contains a loop; it must make exactly one further "
            "attempt, or a question with no answer costs unbounded reads"
        )

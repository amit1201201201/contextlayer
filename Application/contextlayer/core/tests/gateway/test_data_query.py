"""The governed data query — three advertisements with nothing behind them.

One gap, visible in three places, all confirmed against the code:

* **`pep.sql_predicate`** — a row-filter SQL builder with zero production
  callers, while `authorise` recorded a `PolicyAction` claiming the filter was
  "applied to governed SQL before execution".
* **`data:query`** — a scope in the frozen `identity.SCOPES` set, advertised to
  the grant UI as "Run governed SQL", passing validation and reaching human
  approval, and checked by no door.
* **`query_data`** — listed in the MCP primitives surface as a tool that did not
  exist.

An approver could therefore grant an authority that mapped to nothing, and a
product owner could set row filters that never applied. A permission that maps
to nothing is worse than a missing feature: it makes an access review
meaningless.

**The consumer never supplies SQL.** They name a concept the product already
exposes. Accepting raw SQL would make every row filter defeatable by a subquery
or a UNION.
"""

from __future__ import annotations

import ast
import inspect
import textwrap


def _body(fn) -> str:
    src = textwrap.dedent(inspect.getsource(fn))
    tree = ast.parse(src)
    node = tree.body[0]
    if (node.body and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)):
        node.body = node.body[1:]
    return ast.unparse(tree)


class TestTheScopeNowHasAnOperation:
    def test_a_door_checks_data_query(self):
        """REGRESSION: every scope check in the codebase was enumerated and
        none was `data:query`."""
        from app.api import gateway_routes

        assert '"data:query"' in inspect.getsource(gateway_routes)

    def test_the_rest_route_exists(self):
        from app.api import gateway_routes

        assert '"/consume/query"' in inspect.getsource(gateway_routes)

    def test_the_mcp_tool_exists_and_is_scoped(self):
        """It was advertised in the primitives surface and had no handler.

        The tool is `query_table` since the catalogue was renamed for callers:
        `query_data` said what it returned to somebody who already knew the
        product, and `query_table` says what it reads to somebody who does not.
        The invariant is unchanged -- the tool exists, it is gated on
        `data:query`, and it has a handler.
        """
        from app.api import mcp_routes

        src = inspect.getsource(mcp_routes)
        assert '"name": "query_table"' in src
        assert '"scope": "data:query"' in src
        assert 'if tool == "query_table"' in src

    def test_the_scope_is_still_grantable(self):
        from app.gateway import identity

        assert "data:query" in identity.SCOPES

    def test_both_transports_share_one_implementation(self):
        """Two copies of a governed read is how one transport comes to apply a
        row filter the other does not — the divergence already found in
        feedback and in metrics."""
        from app.api import gateway_routes, mcp_routes

        for mod in (gateway_routes, mcp_routes):
            assert "dataquery.run(" in inspect.getsource(mod), mod.__name__


class TestSqlPredicateFinallyHasACaller:
    def test_it_is_called(self):
        from app.gateway import dataquery

        assert "sql_predicate(" in _body(dataquery.run)

    def test_the_predicate_goes_into_the_statement_before_execution(self):
        """Filtering after the fact means the rows were already read."""
        from app.gateway import dataquery

        body = _body(dataquery.run)
        assert body.index("sql_predicate(") < body.index("WHERE ")
        assert body.index("WHERE ") < body.index("_execute(")

    def test_field_masking_happens_after(self):
        """The predicate needed the real values; the consumer does not."""
        from app.gateway import dataquery

        body = _body(dataquery.run)
        assert body.index("_execute(") < body.index("apply_masking(")

    def test_filters_come_from_the_decision_not_the_request(self):
        """A consumer that could supply its own filters would be setting the
        policy it is subject to."""
        from app.api import gateway_routes, mcp_routes

        for mod in (gateway_routes, mcp_routes):
            src = inspect.getsource(mod)
            assert "decision.row_filters" in src, mod.__name__
            assert "row_filters=" in src, mod.__name__

    def test_the_request_model_has_no_sql_field(self):
        """The whole design. Raw SQL would make row filters advisory."""
        from app.api.gateway_routes import QueryRequest

        fields = set(QueryRequest.model_fields)
        assert not fields & {"sql", "statement", "query", "where"}
        assert "concept_path" in fields


class TestTheTableComesFromTheConceptNotTheCaller:
    def test_the_object_is_read_off_the_concepts_provenance(self):
        """So a consumer cannot name a table the product does not model."""
        from app.gateway import dataquery

        body = _body(dataquery._resource)
        assert "frontmatter" in body and "sources" in body

    def test_the_concept_lookup_is_layer_scoped(self):
        """A consumer holding a grant for one product must not name a path
        belonging to another product in the same lake and read its rows."""
        from app.gateway import dataquery

        assert "_layer_predicate(" in _body(dataquery._concept)

    def test_only_a_source_table_is_queryable(self):
        from app.gateway import dataquery

        assert "'Source Table'" in _body(dataquery._concept)

    def test_a_missing_concept_and_a_wrong_type_refuse_identically(self):
        """Distinguishing them would let a consumer enumerate what exists."""
        from app.gateway import dataquery

        body = _body(dataquery._concept)
        assert body.count("CONSUMPTION_NOT_QUERYABLE") == 1
        assert "or row.node_type != 'Source Table'" in body


class TestSensitivityIsCheckedBeforeAnyRowIsRead:
    def test_a_concept_the_grant_cannot_read_cannot_be_queried(self):
        """Otherwise the cheapest way past a masking policy is to ask for the
        rows instead of the description."""
        from app.gateway import dataquery

        body = _body(dataquery.run)
        assert "masking.may_read(concept)" in body
        assert body.index("may_read(concept)") < body.index("_execute(")


class TestIdentifiersCannotBeInjected:
    def test_columns_are_validated_against_what_discovery_found(self):
        from app.gateway import dataquery

        assert "Unknown column" in _body(dataquery._select_list)

    def test_an_injection_attempt_is_refused_as_an_unknown_column(self):
        from app.errors import HelixError
        from app.gateway.dataquery import _select_list

        try:
            _select_list(["city; DROP TABLE x"], ["city", "pincode"])
        except HelixError as exc:
            assert "Unknown column" in exc.message
        else:  # pragma: no cover
            raise AssertionError("an injected identifier must be refused")

    def test_a_known_column_passes_and_is_canonicalised(self):
        """Case-insensitive match, but the DISCOVERED spelling is emitted."""
        from app.gateway.dataquery import _select_list

        assert _select_list(["CITY"], ["city", "pincode"]) == ["city"]

    def test_select_star_is_never_emitted(self):
        """A column added to the source between builds would otherwise be
        served before anybody classified its sensitivity — how a new PII column
        leaks on the day it ships."""
        from app.gateway import dataquery

        body = _body(dataquery.run)
        assert "SELECT *" not in body
        assert "projection" in body

    def test_no_columns_means_every_discovered_column(self):
        from app.gateway.dataquery import _select_list

        assert _select_list(None, ["a", "b"]) == ["a", "b"]

    def test_the_object_name_must_be_an_identifier(self):
        from app.gateway import dataquery

        assert "_IDENT.fullmatch(name)" in _body(dataquery._resource)


class TestBounds:
    def test_there_is_a_ceiling(self):
        """A consumer-facing query with no ceiling is a way to pull a whole
        table over the wire one request at a time."""
        from app.gateway.dataquery import DEFAULT_ROWS, MAX_ROWS

        assert 0 < DEFAULT_ROWS <= MAX_ROWS <= 1000

    def test_the_limit_is_clamped_not_trusted(self):
        from app.gateway import dataquery

        assert "min(int(limit or DEFAULT_ROWS), MAX_ROWS)" in _body(dataquery.run)

    def test_the_read_is_read_only_and_time_bounded(self):
        """Reused rather than reimplemented, so a consumer query cannot be less
        constrained than an internal sweep."""
        from app.connect import postgres

        src = inspect.getsource(postgres.PostgresConnector.fetch_rows)
        assert "SET TRANSACTION READ ONLY" in src
        assert "statement_timeout" in src

    def test_values_are_bound_never_interpolated(self):
        from app.connect import postgres

        assert "params or {}" in _body(postgres.PostgresConnector.fetch_rows)

    def test_a_source_kind_that_cannot_do_this_says_so(self):
        from app.gateway import dataquery

        assert "does not support governed" in _body(dataquery._execute)


class TestWhatWasAppliedIsDisclosed:
    def test_the_response_says_whether_a_filter_ran(self):
        """A consumer that received 12 rows must be able to tell "there are 12"
        from "your grant filters the rest away"."""
        from app.gateway import dataquery

        body = _body(dataquery.run)
        assert "'row_filters_applied'" in body
        assert "'predicate_applied'" in body

    def test_field_actions_are_disclosed(self):
        from app.gateway import dataquery

        assert "'field_actions'" in _body(dataquery.run)

    def test_truncation_is_disclosed(self):
        from app.gateway import dataquery

        assert "'truncated'" in _body(dataquery.run)

    def test_the_call_is_ledgered(self):
        from app.gateway import dataquery

        body = _body(dataquery.run)
        assert "ledger.write(" in body
        assert "'gateway.queried'" in body

    def test_it_asserts_read_only_authority(self):
        from app.gateway import dataquery

        assert "read_only" in _body(dataquery.run)

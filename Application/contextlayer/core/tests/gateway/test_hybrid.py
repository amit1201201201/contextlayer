"""The LLM authors SQL; deterministic controls decide whether it may run."""
from __future__ import annotations

import uuid

import pytest

from app.gateway.hybrid import Source, _plan_json, validate_sql


@pytest.fixture
def catalogue():
    connection = uuid.uuid4()
    employee = Source(
        uuid.uuid4(), "hr/tables/hr--employees", "Employees", "Staff records",
        connection, "hr", "employees", ("id", "region", "notice_end"),
        ({
            "constraint_name": "fk_employee_notice",
            "constrained_columns": ["id"],
            "referred_schema": "hr", "referred_table": "notices",
            "referred_columns": ["employee_id"],
        },),
    )
    notices = Source(
        uuid.uuid4(), "hr/tables/hr--notices", "Notices", "Notice records",
        connection, "hr", "notices", ("employee_id", "days_left"), (),
    )
    return [employee, notices]


def test_valid_join_is_qualified_filtered_parameterised_and_bounded(catalogue):
    out = validate_sql(
        "SELECT e.id, n.days_left FROM hr.employees e "
        "JOIN hr.notices n ON e.id = n.employee_id WHERE e.id = 4",
        catalogue,
        row_filters=[{"field": "region", "op": "=", "value": "APAC"}],
    )
    assert '"e"."region" = :rf_0' in out.sql
    assert out.params == {"rf_0": "APAC"}
    assert out.sql.endswith("LIMIT 200")
    assert {s.table for s in out.sources} == {"employees", "notices"}


@pytest.mark.parametrize("sql", [
    "SELECT * FROM hr.employees",
    "SELECT secret FROM hr.employees",
    "SELECT id FROM other.employees",
    "SELECT id FROM hr.employees; SELECT id FROM hr.employees",
    "SELECT id FROM hr.employees -- trust me",
    "SELECT id FROM hr.employees WHERE id IN (SELECT employee_id FROM hr.notices)",
    "SELECT pg_read_file('/etc/passwd') FROM hr.employees",
])
def test_unsafe_or_uncatalogued_sql_is_rejected(catalogue, sql):
    with pytest.raises(ValueError):
        validate_sql(sql, catalogue, row_filters=[])


def test_join_must_be_a_complete_declared_foreign_key(catalogue):
    with pytest.raises(ValueError, match="foreign key"):
        validate_sql(
            "SELECT e.id FROM hr.employees e JOIN hr.notices n "
            "ON e.notice_end = n.days_left",
            catalogue, row_filters=[],
        )


def test_cross_connection_query_is_refused(catalogue):
    """Two databases cannot be joined in one statement -- and the refusal has
    to say which tables clashed.

    This asserted the old wording, "one source connection", which named nothing
    a reader could act on. Someone hitting it on the Playground saw a raw
    ValueError and could only conclude the product was broken; the truth was
    that their question spanned two connected sources, which is a fact about
    their estate rather than a fault. Assert the refusal AND that it identifies
    the tables, because an unactionable error is most of the way to no error at
    all.
    """
    other = Source(
        uuid.uuid4(), "x", "Other", "", uuid.uuid4(), "x", "other",
        ("employee_id",), (),
    )
    with pytest.raises(ValueError) as exc:
        validate_sql(
            "SELECT e.id FROM hr.employees e JOIN x.other o "
            "ON e.id = o.employee_id",
            [*catalogue, other], row_filters=[],
        )

    message = str(exc.value)
    assert "employees" in message and "other" in message, (
        f"the refusal does not name the tables that clashed: {message}"
    )
    assert "database" in message.lower(), (
        f"the refusal does not say WHY the join is impossible: {message}"
    )


def test_absent_policy_column_fails_closed(catalogue):
    with pytest.raises(ValueError, match="absent"):
        validate_sql(
            "SELECT e.id FROM hr.employees e",
            catalogue,
            row_filters=[{"field": "country_code", "value": "IN"}],
        )


def test_shared_policy_column_is_applied_to_every_matching_join_alias(catalogue):
    # Both sides carry employee_id in many real HR schemas. With no explicit
    # target, enforcing on both is safer than choosing one or refusing the
    # otherwise-valid business question.
    employee = Source(
        catalogue[0].concept_id, catalogue[0].concept_path,
        catalogue[0].title, catalogue[0].description,
        catalogue[0].connection_id, "hr", "employees",
        ("id", "employee_id", "region", "notice_end"),
        catalogue[0].foreign_keys,
    )
    out = validate_sql(
        "SELECT e.id, n.days_left FROM hr.employees e "
        "JOIN hr.notices n ON e.id = n.employee_id",
        [employee, catalogue[1]],
        row_filters=[{"field": "employee_id", "value": "E-17"}],
    )
    assert '"e"."employee_id" = :rf_0_0' in out.sql
    assert '"n"."employee_id" = :rf_0_1' in out.sql
    assert out.params == {"rf_0_0": "E-17", "rf_0_1": "E-17"}


def test_count_star_is_safe_but_select_star_is_not(catalogue):
    out = validate_sql(
        "SELECT count(*) AS employees FROM hr.employees",
        catalogue, row_filters=[],
    )
    assert "COUNT(*)" in out.sql


def test_planner_contract_is_json_not_prose():
    assert _plan_json('{"needs_data": false, "sql": null, "reason": "policy only"}')[
        "needs_data"
    ] is False
    with pytest.raises(ValueError):
        _plan_json("I think you should query employees")


def test_hybrid_is_one_shared_rest_mcp_and_agent_builder_operation():
    import inspect

    from app.api import gateway_routes, mcp_routes

    assert "/consume/ask-hybrid" in inspect.getsource(gateway_routes)
    tools = {item["name"]: item for item in mcp_routes._tools("Product", "policy")}
    assert tools["ask_with_live_data"]["requires"] == ["answer:read", "data:query"]

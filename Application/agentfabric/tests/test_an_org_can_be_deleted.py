"""Deleting an organisation is restorable and stops what it runs (deletion plan U3).

Root sets the organisation's status to `soft_deleted` in the control plane. Every outside run path refuses it, and a
sweep stops (and, on restore, restarts exactly) its running deployments and triggers. The member-deleting org route
is gone. The full flow is checked end to end; these pin the rules.
"""
from pathlib import Path

CORE = Path(__file__).resolve().parents[1] / "backend" / "base" / "agentcore"


def _src(rel):
    return (CORE / rel).read_text(encoding="utf-8")


def test_the_member_deleting_org_route_is_gone():
    assert not (CORE / "api" / "organizations.py").exists()
    assert "organizations_router" not in _src("api/router.py")


def test_every_outside_run_path_asks_whether_the_org_is_still_there():
    run = _src("api/endpoints.py")
    resolver = run[run.index("async def _resolve_agent_data_for_env("):run.index("async def _resolve_agent_data_for_env(") + 1500]
    assert "await refuse_if_org_deleted(agent_id)" in resolver          # run API, schedules, triggers
    assert "agent_org_active(agent_id)" in _src("services/teams/bot_handler.py")
    assert "org_is_active(agent.org_id)" in _src("api/a2a.py")
    assert _src("services/trigger/service.py").count("if not await agent_org_active(agent_id):") == 2   # no polling


def test_the_sweep_records_what_it_stops_and_restarts_only_that():
    sweep = _src("services/org_suspension.py")
    assert "status = 'soft_deleted'" in sweep and "INSERT INTO agentcore_org_suspension" in sweep
    assert "UPDATE {TABLES[r.kind]} SET is_active = true" in sweep and "DELETE FROM agentcore_org_suspension" in sweep
    assert "pg_try_advisory_xact_lock" in sweep and "AGENTCORE_IS_POD" in sweep
    assert "_org_suspension_sweep" in _src("main.py")


def test_a_coded_apps_triggers_stop_with_the_org_too():
    """The sweep found triggers through their agent only; a coded app's triggers have no agent."""
    sweep = _src("services/org_suspension.py")
    assert "LEFT JOIN agentcore_coded_app c ON c.id = t.coded_app_id" in sweep
    assert "COALESCE(a.org_id, c.org_id) = ANY(:o)" in sweep

# Router for base api
from fastapi import APIRouter

from agentcore.api.api_key import router as api_key_router
from agentcore.api.chat import router as chat_router
from agentcore.api.endpoints import router as endpoints_router
from agentcore.api.files_agent import router as files_router
from agentcore.api.files_user import router as files_router_user
from agentcore.api.agent import router as agents_router
from agentcore.api.agent_deletion import router as agent_deletion_router
from agentcore.api.project_deletion import router as project_deletion_router
from agentcore.api.user_removal import router as user_removal_router
from agentcore.api.registry import router as registry_router
from agentcore.api.mcp_config import router as mcp_router_config
from agentcore.api.monitor import router as monitor_router
from agentcore.api.observability import router as observability_router
from agentcore.api.observability_provisioning import router as observability_provisioning_router
from agentcore.api.evaluation import router as evaluation_router
from agentcore.api.projects import router as projects_router
from agentcore.api.publish import router as publish_router
from agentcore.api.approvals import router as approvals_router
from agentcore.api.starter_projects import router as starter_projects_router
from agentcore.api.store import router as store_router
from agentcore.api.users import router as users_router
from agentcore.api.validate import router as validate_router
from agentcore.api.variable import router as variables_router
from agentcore.api.departments import router as departments_router
from agentcore.api.approvals import router as approvals_router
from agentcore.api.cache import router as cache_router
from agentcore.api.control_panel import router as control_panel_router
from agentcore.api.dashboard import router as dashboard_router
from agentcore.api.knowledge_bases import router as knowledge_bases_router
from agentcore.api.model_registry import router as model_registry_router
from agentcore.api.orchestrator import router as orchestrator_router
from agentcore.api.vector_db_catalogue import router as vector_db_catalogue_router
from agentcore.api.guardrails_catalogue import router as guardrails_catalogue_router
from agentcore.api.help_support import router as help_support_router
from agentcore.api.connector_catalogue import router as connector_catalogue_router
from agentcore.api.outlook_connector import router as outlook_connector_router
from agentcore.api.sharepoint_connector import router as sharepoint_connector_router
from agentcore.api.sharepoint_user import router as sharepoint_user_router
from agentcore.api.outlook_orch import router as outlook_orch_router
from agentcore.api.a2a import router as a2a_router
from agentcore.api.packages import router as packages_router
from agentcore.api.teams import router as teams_router
from agentcore.api.triggers import router as triggers_router
from agentcore.api.human_in_loop import router as hitl_router
from agentcore.api.mcp_registry import router as mcp_registry_router
from agentcore.api.metrics_dashboard import router as metrics_dashboard_router
from agentcore.api.tags import router as tags_router
from agentcore.api.cost_limits import router as cost_limits_router
from agentcore.api.semantic_search import router as semantic_search_router
from agentcore.api.copilot import router as copilot_router
from agentcore.api.composer import router as composer_router
from agentcore.api.coded_app_llm import PREFIXES as CODED_APP_GATEWAY_PREFIXES, router as coded_app_llm_router
from agentcore.api.coded_apps import router as coded_apps_router
# outlook_chat removed — replaced by outlook_orch (MiBuddy-compatible port)

router = APIRouter(
    prefix="/api",
)

router.include_router(chat_router)
router.include_router(approvals_router)
router.include_router(endpoints_router)
router.include_router(validate_router)
router.include_router(agents_router)
router.include_router(agent_deletion_router)
router.include_router(project_deletion_router)
router.include_router(user_removal_router)
router.include_router(users_router)
router.include_router(api_key_router)
router.include_router(variables_router)
router.include_router(files_router)
router.include_router(monitor_router)
router.include_router(projects_router)
router.include_router(publish_router)
router.include_router(registry_router)
router.include_router(starter_projects_router)
router.include_router(store_router)
router.include_router(observability_router)
router.include_router(observability_provisioning_router)
router.include_router(evaluation_router)
router.include_router(files_router_user)
router.include_router(mcp_router_config)
router.include_router(departments_router)
router.include_router(approvals_router)
router.include_router(control_panel_router)
router.include_router(dashboard_router)
router.include_router(cache_router)
router.include_router(knowledge_bases_router)
router.include_router(model_registry_router)
router.include_router(orchestrator_router)
router.include_router(vector_db_catalogue_router)
router.include_router(guardrails_catalogue_router)
router.include_router(help_support_router)
router.include_router(connector_catalogue_router)
router.include_router(outlook_connector_router)
router.include_router(sharepoint_connector_router)
router.include_router(sharepoint_user_router)
router.include_router(outlook_orch_router)
router.include_router(a2a_router)
router.include_router(packages_router)
router.include_router(teams_router)
router.include_router(triggers_router)
router.include_router(hitl_router)
router.include_router(mcp_registry_router)
router.include_router(metrics_dashboard_router)
router.include_router(tags_router)
router.include_router(cost_limits_router)
router.include_router(semantic_search_router)
router.include_router(copilot_router)
router.include_router(composer_router)
router.include_router(coded_apps_router)  # 404s unless CODED_APPS_ENABLED
from agentcore.api.sdk_packages import router as sdk_packages_router  # noqa: E402

router.include_router(sdk_packages_router)  # the SDK's package gateway: Agent Helix accounts, never Azure credentials
from agentcore.api.coded_app_signin import router as coded_app_signin_router  # noqa: E402

router.include_router(coded_app_signin_router)  # coded apps sign people in with Agent Helix accounts (404s unless on)
import agentcore.api.coded_app_gateway_data  # noqa: E402,F401 -- registers the gateway's data routes (Phase 3)
from agentcore.api.coded_agent_protocols import router as coded_agent_protocols_router  # noqa: E402

router.include_router(coded_agent_protocols_router)  # coded agents over A2A and MCP (SDK plan, Phase 4)

for _prefix in CODED_APP_GATEWAY_PREFIXES:  # the apps' gateway (plan 5.1); 404s unless CODED_APPS_ENABLED
    router.include_router(coded_app_llm_router, prefix=_prefix)
# outlook_chat router removed — see outlook_orch_router above

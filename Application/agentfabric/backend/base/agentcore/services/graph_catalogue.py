"""Knowledge graphs in the vector-DB catalogue (SDK plan, Phase 3; decided 2026-10-31).

A graph's only identity used to be the free-text `graph_kb_id` typed into a canvas Neo4jGraphStore node, with no
record of who owns it. Graphs are now recorded like Pinecone indexes:
- on UAT publish, a row for each graph the agent uses, owned by the agent's organisation and department;
- on each PROD copy, a row pointing back at its UAT source.

Coded apps can then bind a graph by name, and the gateway searches exactly that graph. Unlike the Pinecone tracker,
a graph is matched within its own organisation, so another organisation publishing the same id never takes the
row over.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlmodel import select

from agentcore.services.coded_apps.bindings import GRAPH_PROVIDER
from agentcore.services.database.models.vector_db_catalogue.model import VectorDBCatalogue


def graph_ids(snapshot: dict) -> list[str]:
    """The graph_kb_id of every Neo4jGraphStore node in an agent snapshot."""
    found = []
    for node in snapshot.get("nodes", []):
        data = node.get("data", {})
        if data.get("type") != "Neo4jGraphStore":
            continue
        field = data.get("node", {}).get("template", {}).get("graph_kb_id", {})
        value = (field.get("value") if isinstance(field, dict) else field) or "default"
        if str(value) not in found:
            found.append(str(value))
    return found


async def track_graph(session, *, graph_kb_id: str, environment: str, org_id, dept_id, agent_id=None,
                      agent_name: str | None = None, source_graph_kb_id: str | None = None) -> VectorDBCatalogue:
    """Create or refresh the catalogue row for one graph (the caller commits)."""
    now = datetime.now(timezone.utc)
    row = (await session.exec(select(VectorDBCatalogue).where(
        VectorDBCatalogue.provider == GRAPH_PROVIDER, VectorDBCatalogue.index_name == graph_kb_id,
        VectorDBCatalogue.environment == environment, VectorDBCatalogue.org_id == org_id).limit(1))).first()
    source = None
    if source_graph_kb_id:
        source = (await session.exec(select(VectorDBCatalogue).where(
            VectorDBCatalogue.provider == GRAPH_PROVIDER, VectorDBCatalogue.index_name == source_graph_kb_id,
            VectorDBCatalogue.environment == "uat", VectorDBCatalogue.org_id == org_id).limit(1))).first()
    if row is None:
        row = VectorDBCatalogue(name=f"graph/{graph_kb_id}", provider=GRAPH_PROVIDER, deployment="Neo4j",
                                dimensions="", index_type="knowledge-graph", status="connected", vector_count="0",
                                is_custom=False, environment=environment, index_name=graph_kb_id, created_at=now,
                                description=f"Knowledge graph used by agent '{agent_name}'" if agent_name else None)
    row.org_id, row.dept_id, row.agent_id, row.agent_name, row.updated_at = org_id, dept_id, agent_id, agent_name, now
    if source is not None:
        row.source_entry_id, row.dept_id = source.id, source.dept_id
    session.add(row)
    await session.flush()
    return row

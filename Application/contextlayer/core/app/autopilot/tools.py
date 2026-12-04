"""The Autopilot tool belt — twelve governed tools.

The Autopilot is itself a governed agent whose tools are **platform APIs**, not
privileged internals. Every call is allow/denied against the **acting human's**
capabilities and ledgered like any consumer's, because the platform's own agent
lives under the platform's own observability.

Two absences are deliberate and load-bearing:

* **No tool edits computation text.** The parameter-only surface is what makes
  attestation mechanical — the agent may supply *values* for declared
  parameters and has no API path to the SQL itself. A tool that could edit it
  would make the attester's provenance check meaningless.
* **No tool approves anything.** It prepares. Approval routes reject its token
  before reading the body.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from sqlalchemy import text as sqltext

from .. import ledger
from ..db.session import TenantSession
from ..errors import capability_denied


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    #: The capability the ACTING HUMAN must hold. Never a capability the
    #: Autopilot holds, because it holds none of its own.
    requires: str
    writes: bool = False


TOOL_BELT: dict[str, Tool] = {
    "inspect_schema": Tool(
        "inspect_schema",
        "Read discovered structure — names, types, relationships. Control plane.",
        requires="lake.read",
    ),
    "profile_source": Tool(
        "profile_source",
        "Row counts, distinct values, bounded masked samples. DATA PLANE — needs "
        "the same elevation as reading a concept.",
        requires="concept.read",
    ),
    "draft_plan": Tool(
        "draft_plan",
        "Draft a Composition Plan from the brief and the discovered schema.",
        requires="lake.compile",
    ),
    "compile": Tool(
        "compile",
        "Run the staged compile against an approved plan.",
        requires="lake.compile", writes=True,
    ),
    "reconcile": Tool(
        "reconcile",
        "Run the Reconciliation Agent and read its proposals. Writes proposals, "
        "never edges.",
        requires="lake.compile", writes=True,
    ),
    "create_concept": Tool(
        "create_concept", "Author a concept through the Atlas write service.",
        requires="concept.write", writes=True,
    ),
    "edit_concept": Tool(
        "edit_concept",
        "Supersede a concept. Refused on a load-bearing one — that rides a proposal.",
        requires="concept.write", writes=True,
    ),
    "delete_concept": Tool(
        "delete_concept",
        "Retire a concept and detach any sanctioned computation. Never a DELETE.",
        requires="concept.write", writes=True,
    ),
    "ingest_files": Tool(
        "ingest_files",
        "Push uploads through the same document pipeline Atlas add-files uses. "
        "One pipeline, another door.",
        requires="concept.write", writes=True,
    ),
    "link": Tool(
        "link", "Create a typed edge, validated against the vocabulary.",
        requires="concept.write", writes=True,
    ),
    "run_evals": Tool(
        "run_evals", "Run the golden suite against the current lake.",
        requires="lake.read",
    ),
    "search_graph": Tool(
        "search_graph", "Seed and walk the graph the way the Gateway does.",
        requires="lake.read",
    ),
}

#: Reference tools. Deterministic arithmetic belongs here, never in the model --
#: the no-LLM-math law. A model that computes a working-day count is guessing.
REFERENCE_TOOLS = {
    "fx_rate": "Effective-dated FX rates.",
    "fiscal_calendar": "Working days, period boundaries, holidays.",
    "tax_table": "Effective-dated statutory slabs.",
}


def invoke(
    scoped: TenantSession,
    *,
    tool_name: str,
    arguments: dict[str, Any],
    acting_user_id: uuid.UUID,
    acting_capabilities: frozenset[str],
    thread_id: uuid.UUID | None,
    lake_id: uuid.UUID | None,
    handler: Callable[..., Any],
    actor: ledger.Actor,
) -> Any:
    """Run one tool, checked and ledgered.

    The capability check is against ``acting_capabilities`` — resolved for the
    request principal — and never against anything derived from the thread. That
    is the whole governance ceiling in one parameter.
    """
    tool = TOOL_BELT.get(tool_name)
    if tool is None:
        raise capability_denied(
            message=f"{tool_name!r} is not in the Autopilot's tool belt.",
            details={"available": sorted(TOOL_BELT)},
            remediation=(
                "The belt is a closed set. Adding a tool is a deliberate act, "
                "not a configuration change."
            ),
        )

    if "*" not in acting_capabilities and tool.requires not in acting_capabilities:
        # The ceiling. The Autopilot holds the acting person's permissions
        # EXACTLY: if Maya cannot publish, her Autopilot cannot publish.
        raise capability_denied(
            message=(
                f"The acting user lacks '{tool.requires}', which "
                f"'{tool_name}' needs."
            ),
            details={"tool": tool_name, "requires": tool.requires},
            remediation=(
                "The Autopilot holds your permissions exactly and never more. "
                "Request the capability, then retry."
            ),
        )

    started = datetime.now(timezone.utc)
    outcome, error_code = "ok", None
    try:
        return handler(**arguments)
    except Exception as exc:  # noqa: BLE001
        outcome = "error"
        error_code = getattr(exc, "code", type(exc).__name__)
        raise
    finally:
        duration = int((datetime.now(timezone.utc) - started).total_seconds() * 1000)
        _record(
            scoped, tool_name=tool_name, arguments=arguments,
            acting_user_id=acting_user_id, thread_id=thread_id, lake_id=lake_id,
            outcome=outcome, error_code=error_code, duration_ms=duration, actor=actor,
        )


def _record(
    scoped, *, tool_name, arguments, acting_user_id, thread_id, lake_id,
    outcome, error_code, duration_ms, actor,
) -> None:
    import json

    entry_id = ledger.write(
        scoped, event_type="autopilot.tool_invoked", actor=actor,
        subject_kind="autopilot_thread", subject_id=thread_id, lake_id=lake_id,
        payload={"tool": tool_name, "outcome": outcome, "error_code": error_code,
                 "duration_ms": duration_ms},
    )

    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_tool_invocations
              (id, org_id, thread_id, lake_id, tool_name, acting_as_user_id,
               actor_kind, arguments, outcome, error_code, duration_ms,
               ledger_entry_id, data_class)
            VALUES (:id, :org, :t, :lake, :tool, :user, :kind,
                    CAST(:args AS jsonb), :outcome, :err, :ms, :ledger, 'content')
            """
        ),
        {
            "id": uuid.uuid4(), "org": scoped.org_id, "t": thread_id, "lake": lake_id,
            "tool": tool_name,
            # NEVER null for an autopilot act. The CHECK on the table refuses it,
            # because an unattributable AI act is what dual attribution exists
            # to prevent.
            "user": acting_user_id, "kind": actor.actor_type,
            "args": json.dumps(_redact(arguments), default=str),
            "outcome": outcome, "err": error_code, "ms": duration_ms,
            "ledger": entry_id,
        },
    )


_SENSITIVE_ARG_KEYS = {"password", "token", "secret", "credential", "api_key", "dsn"}


def _redact(arguments: dict[str, Any]) -> dict[str, Any]:
    """Arguments are logged; credentials are not.

    A tool-invocation log that captures a connection string turns the audit
    trail into a credential store.
    """
    return {
        k: ("[redacted]" if any(s in k.lower() for s in _SENSITIVE_ARG_KEYS) else v)
        for k, v in (arguments or {}).items()
    }


def describe_belt() -> dict[str, Any]:
    """What the Autopilot can do, for the UI and for the audit trail."""
    return {
        "tools": [
            {"name": t.name, "description": t.description,
             "requires": t.requires, "writes": t.writes}
            for t in TOOL_BELT.values()
        ],
        "reference_tools": REFERENCE_TOOLS,
        "absences": [
            "No tool edits computation text. The agent supplies parameter VALUES "
            "only — that parameter-only surface is what makes attestation "
            "mechanical rather than a judgement call.",
            "No tool approves anything. The Autopilot prepares; approval routes "
            "reject its token before reading the body.",
            "No tool holds its own permissions. Every call is checked against "
            "the acting human's capabilities, resolved per request.",
        ],
    }

"""The workflows — what a coding agent should DO with a Context Product.

**The gap this fills.** A tool list tells an agent what it *can* call. It does
not tell it what building something actually involves, in what order, or where a
human has to say yes. Handed eleven read tools and *"build me an outbound
collections agent using the Debt Collection product and the Oracle warehouse"*, a
capable model will improvise a plausible order, skip the parts it cannot see the
need for, and produce something that runs and is ungoverned: no scope
confirmation, no evaluation, no registration, no idea which product version it
was built against.

MCP has a primitive for exactly this and Helix was not using it. **Prompts are
the workflow.** `prompts/list` is the menu of things this server knows how to
help you build; `prompts/get` returns the staged playbook the client agent then
executes, using the tools as its verbs. The agent stays in charge — it decides
how to satisfy each stage — but the *shape* of the job, and every gate in it,
comes from the platform that owns the governance.

**Why the playbook is data and not prose.** Each stage carries `id`, `title`,
`intent`, the `tools` that serve it, `done_when`, and — where it matters — a
`gate`. A client that only renders text still gets a readable plan; a client that
parses structure can drive a to-do list, show progress, and stop at the gates.
Writing this as one paragraph would have made the gates advisory, and an
advisory gate is not a gate.

**Three rules every workflow here obeys, because the platform does:**

* **A human confirms scope before anything is built.** Not because the model
  cannot choose, but because the person is accountable for what the agent is
  later allowed to say. The gate is `confirm_scope`, and it is in every
  build workflow.
* **Nothing is written by a workflow.** These playbooks read context and emit
  artefacts into the CALLER's workspace — a repo, a canvas, a notebook. Anything
  that would change Helix goes through the approval engine as a proposal, which
  is on the other side of this door. A workflow that could grant itself access
  would be a way around the gate rather than a way through it.
* **The evaluation stage is not optional and not last-minute.** An agent that
  has never been measured against the product's golden suite is a demo. The
  stage names the suite and the pinned stage to run it against.

**Every workflow states the product version it was built from.** An artefact
that cannot say which version of which product it encodes cannot be audited when
the product changes — which is precisely the week somebody asks.
"""

from __future__ import annotations

from typing import Any

#: A stage's `gate`, when it has one. `human` means the client agent must stop
#: and get an answer from the person driving it; `platform` means the action is
#: a proposal that a Helix approver will decide on, asynchronously.
GATE_HUMAN = "human"
GATE_PLATFORM = "platform"


def _stage(
    ident: str, title: str, intent: str, *,
    tools: list[str] | None = None,
    resources: list[str] | None = None,
    done_when: str = "",
    gate: str | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": ident, "title": title, "intent": intent,
        "tools": tools or [], "done_when": done_when,
    }
    if resources:
        out["resources"] = resources
    if gate:
        out["gate"] = gate
    return out


# --------------------------------------------------------------------------- #
#  The shared opening and closing stages
# --------------------------------------------------------------------------- #
def _discover(domain_hint: str) -> list[dict[str, Any]]:
    """Find the context before deciding anything about it.

    Two stages rather than one because tables and prose are found differently
    and a build that reads only one of them is the common failure: an agent
    grounded in the warehouse alone knows every number and none of the rules
    that govern it, and will state a figure the policy forbids.
    """
    return [
        _stage(
            "discover_products",
            "Find the context products in play",
            f"List the Context Products this token can reach and pick the ones "
            f"covering {domain_hint}. Read each product's index before choosing "
            f"— a name is not coverage.",
            tools=["search_products", "list_concepts"],
            resources=["helix://products"],
            done_when="Every candidate product is named, with the reason it is a "
                      "candidate and what it appears to cover.",
        ),
        _stage(
            "discover_structure",
            "Read the structured context",
            "Walk the entities, metrics and source tables. `list_metrics` is the "
            "one that stops a number being re-derived: a certified metric already "
            "carries the organisation's definition, and recomputing it in your own "
            "SQL produces a second answer to a settled question.",
            tools=["list_concepts", "list_metrics", "search_concepts", "get_concept",
                   "traverse_graph"],
            done_when="The entities, their join keys, and the certified metrics "
                      "are listed with their concept paths.",
        ),
        _stage(
            "discover_governance",
            "Read the rules, definitions and policies",
            "Search for the Business Rules, Glossary Terms and Documents that "
            "govern this domain. These are what make the agent's answers "
            "defensible — and what constrain them. A clause under an exclusions "
            "heading means the opposite of the same words under a coverage "
            "heading, so read the section, not just the sentence.",
            tools=["search_concepts", "get_concept", "ask_question"],
            done_when="The governing rules and definitions are listed with their "
                      "concept paths and the documents they came from.",
        ),
    ]


def _confirm() -> dict[str, Any]:
    return _stage(
        "confirm_scope",
        "Confirm the scope with the person",
        "STOP. Show the human what you found — products, entities, metrics, "
        "rules — and ask them to confirm what is in scope and what is not. Do "
        "not proceed on an assumption. They are accountable for what this agent "
        "will later be allowed to say; you are not.",
        done_when="The human has explicitly confirmed the in-scope products, "
                  "entities and rules, and named anything to exclude.",
        gate=GATE_HUMAN,
    )


def _access() -> dict[str, Any]:
    return _stage(
        "request_access",
        "Request any access you do not already hold",
        "If a chosen product is not in this token's grants, file the request "
        "through Helix rather than working around it. The owning workspace "
        "approves it in the platform, where the approval is recorded. You "
        "cannot grant yourself context, and a build that proceeds without the "
        "grant will fail at the door later, in production, in front of a user.",
        tools=["request_product_access"],
        done_when="Either every product is already granted, or the request is "
                  "filed and its id is reported to the human.",
        gate=GATE_PLATFORM,
    )


def _evaluate(what: str) -> list[dict[str, Any]]:
    return [
        _stage(
            "evaluate",
            f"Measure the {what} before shipping it",
            "Run the product's golden suite against what you built, through a "
            "Test-pinned grant. An agent that has never been measured is a demo. "
            "Report the score and the failures — not a claim that it works.",
            tools=["list_evaluations", "run_evaluation"],
            done_when="The suite has run and the pass rate and every failure are "
                      "reported to the human.",
        ),
        _stage(
            "record_provenance",
            "Stamp what this was built from",
            "Write the product ids, their product_version_ids and the concept "
            "paths you used into the artefact itself. An agent that cannot say "
            "which version of which product it encodes cannot be audited when "
            "the product changes — which is the week somebody asks.",
            tools=["describe_product"],
            done_when="Every generated artefact names its source product, "
                      "version and concept paths.",
        ),
    ]


# --------------------------------------------------------------------------- #
#  The workflows
# --------------------------------------------------------------------------- #
def _build_agent(args: dict[str, Any]) -> dict[str, Any]:
    domain = str(args.get("domain") or "the domain you were asked about")
    kind = str(args.get("agent_kind") or "conversational")
    framework = str(args.get("framework") or "the framework in this workspace")

    #: The stages that differ by what is being built. A voice agent needs turn
    #: design and barge-in handling that a batch job has no use for; a batch job
    #: needs a schedule and a failure policy a chat agent never thinks about.
    #: Handing every build the same middle section is how a collections dialler
    #: ends up architected like a chatbot.
    by_kind = {
        "conversational": [
            _stage("design_turns", "Design the conversation",
                   "Map the questions this agent must answer to the tools that "
                   "answer them. Prefer `ask_context` for anything definitional "
                   "and `ask_hybrid` where a live number is needed — the split "
                   "matters, because a definition answered from live rows is a "
                   "number presented as a policy.",
                   tools=["ask_question", "ask_with_live_data"],
                   done_when="Each intent maps to a named tool and a worked example."),
            _stage("design_refusals", "Decide what it must refuse",
                   "Name the questions this agent must NOT answer, and what it "
                   "says instead. An agent with no refusal policy answers "
                   "everything, including the things whose answer is somebody's "
                   "job to give.",
                   done_when="The refusal cases and their wording are written down."),
        ],
        "autonomous": [
            _stage("design_objective", "State the objective and the stopping rule",
                   "An autonomous agent needs a goal AND a condition under which "
                   "it stops and hands back. Without the second it either loops "
                   "or improvises past its remit.",
                   done_when="The objective, the stopping rule and the hand-back "
                             "path are written down."),
            _stage("design_authority", "Bound what it may do without asking",
                   "List the actions it may take unattended and the actions that "
                   "need a human. Anything that spends money, contacts a "
                   "customer, or changes a record belongs in the second list "
                   "unless somebody has explicitly said otherwise.",
                   done_when="Every action is classified as unattended or gated, "
                             "and the human has agreed the split.",
                   gate=GATE_HUMAN),
            _stage("design_recovery", "Decide what happens when it is wrong",
                   "Retries, escalation, and the audit record. An autonomous "
                   "agent without a recovery path turns one bad decision into a "
                   "run of them.",
                   done_when="Retry, escalation and audit behaviour are specified."),
        ],
        "voice": [
            _stage("design_turns", "Design the call flow",
                   "Opening, identification, the business exchange, and the "
                   "close. Every branch that states a figure or an obligation "
                   "must be traceable to a governed concept — read out loud, an "
                   "uncited number is indistinguishable from a promise.",
                   tools=["ask_question", "list_metrics"],
                   done_when="The call flow is mapped with the governing concept "
                             "behind every stated figure."),
            _stage("design_compliance", "Apply the rules that govern speaking to a person",
                   "Disclosure, consent, permitted contact hours, recording "
                   "notices and the required stop-on-request behaviour. These are "
                   "in the product as Business Rules; read them rather than "
                   "recalling them, because they are jurisdictional and they "
                   "change.",
                   tools=["search_concepts", "get_concept"],
                   done_when="Every compliance rule is quoted with its concept "
                             "path and mapped to a point in the call flow."),
            _stage("design_handoff", "Decide when it stops talking and a person starts",
                   "Dispute, hardship, vulnerability, and anything the rules say "
                   "a human must handle. Name the trigger and the transfer.",
                   done_when="The escalation triggers and the transfer path are "
                             "specified.",
                   gate=GATE_HUMAN),
        ],
        "workflow": [
            _stage("design_steps", "Map the steps and their data",
                   "Each step: what it reads, what it decides, what it emits. "
                   "Keep the governed reads separate from the decisions so the "
                   "decision logic can be reviewed on its own.",
                   tools=["list_concepts", "query_table", "ask_with_live_data"],
                   done_when="Every step names its inputs, its rule and its output."),
            _stage("design_schedule", "Decide when it runs and what happens if it fails",
                   "A schedule, a window, and a failure policy. A nightly job "
                   "with no failure policy is a job that silently stops.",
                   done_when="Trigger, window, retry and alerting are specified."),
        ],
    }
    middle = by_kind.get(kind, by_kind["conversational"])

    return {
        "title": f"Build a {kind} agent on Helix context",
        "summary": (
            f"Build a {kind} agent for {domain}, grounded in governed Context "
            f"Products, using {framework}. Read the context, confirm the scope "
            f"with a person, generate the agent, measure it, and stamp what it "
            f"was built from."
        ),
        "stages": [
            *_discover(domain),
            _confirm(),
            _access(),
            *middle,
            _stage(
                "generate",
                "Generate the agent",
                f"Write the agent for {framework}. Ground every governed claim "
                f"in a Helix tool call rather than baking the text into a "
                f"prompt: a definition copied into a system prompt is a fork of "
                f"the definition, and it will not change when the product does. "
                f"Fetch the bundle resources for the skills and semantic models "
                f"rather than writing your own from what you read.",
                tools=["export_agent_bundle", "get_concept", "list_metrics"],
                resources=["helix://product/{product_id}/bundle"],
                done_when="The agent runs against the Gateway and answers one "
                          "real question end to end.",
            ),
            *_evaluate("agent"),
            _stage(
                "register",
                "Register the consumer",
                "Report the agent to the human with its product bindings, its "
                "evaluation score, and what it will refuse. Registration is what "
                "makes utilization feedback flow back to the product owners — an "
                "unregistered consumer is invisible to the people whose context "
                "it depends on.",
                tools=["describe_product"],
                done_when="The human has the summary, the bindings and the score.",
            ),
        ],
    }


def _build_analytics(args: dict[str, Any]) -> dict[str, Any]:
    domain = str(args.get("domain") or "the domain you were asked about")
    surface = str(args.get("surface") or "a dashboard")
    return {
        "title": f"Build {surface} on Helix context",
        "summary": (
            f"Build {surface} for {domain} whose every measure is a certified "
            f"metric rather than a re-derivation."
        ),
        "stages": [
            *_discover(domain),
            _confirm(),
            _access(),
            _stage(
                "adopt_metrics",
                "Use the certified metrics, do not re-derive them",
                "This is the whole point of building analytics on a context "
                "layer. A dashboard that recomputes `attrition` in its own SQL "
                "has created a second definition, and the two will disagree "
                "within a quarter. Take the formula and the grain from "
                "`list_metrics`; where a measure you need has no certified "
                "metric, say so rather than inventing one.",
                tools=["list_metrics", "get_concept"],
                done_when="Every measure maps to a certified metric path, or is "
                          "explicitly flagged as uncertified with a reason.",
            ),
            _stage(
                "adopt_semantics",
                "Take the joins and the grain from the product",
                "Entities, their approved join keys and their grain come from "
                "the graph, not from guessing at foreign keys. A join Helix has "
                "not approved is one a human never agreed produces a meaningful "
                "row.",
                tools=["traverse_graph", "list_concepts", "get_concept"],
                done_when="Every join used is an approved relationship, named by path.",
            ),
            _stage(
                "generate",
                f"Generate {surface}",
                "Emit the semantic model, the queries and the layout. Validate "
                "every query through `query_data` before shipping it — a "
                "dashboard whose SQL was never run is a dashboard that breaks "
                "in front of its audience.",
                tools=["query_table", "ask_with_live_data"],
                resources=["helix://product/{product_id}/semantic-model"],
                done_when="Every panel has run and returned rows, or its failure "
                          "is reported.",
            ),
            _stage(
                "reconcile",
                "Prove the numbers match the source of truth",
                "Compare each headline figure against the same metric asked "
                "through `ask_hybrid`. A discrepancy is a finding, not a "
                "rounding difference to be smoothed over.",
                tools=["ask_with_live_data", "query_table"],
                done_when="Each headline figure agrees with the governed answer, "
                          "or the discrepancy is reported with both numbers.",
            ),
            *_evaluate(surface),
        ],
    }


def _explore(args: dict[str, Any]) -> dict[str, Any]:
    question = str(args.get("question") or "what this product covers")
    return {
        "title": "Explore a Context Product",
        "summary": (
            f"Understand what the governed context can and cannot answer about "
            f"{question}, before committing to build anything on it."
        ),
        "stages": [
            *_discover(question),
            _stage(
                "probe",
                "Ask the questions you actually care about",
                "Put the real questions to `ask_context` and `ask_hybrid` and "
                "read the citations, not just the prose. An answer with thin "
                "citations is a coverage gap wearing a confident sentence.",
                tools=["ask_question", "ask_with_live_data"],
                done_when="Each question has an answer and its citations have "
                          "been read.",
            ),
            _stage(
                "report_gaps",
                "Say what is NOT there",
                "Name the questions this context cannot answer and what would "
                "have to be added. This is the most useful thing you can hand "
                "back — a build that discovers the gap in week three is a build "
                "that has already been costed wrongly.",
                tools=["check_product_health"],
                done_when="The covered and uncovered questions are listed "
                          "separately, with what each gap would need.",
            ),
        ],
    }


def _integrate_source(args: dict[str, Any]) -> dict[str, Any]:
    system = str(args.get("system") or "the source system")
    return {
        "title": f"Ground an agent in Helix context plus {system}",
        "summary": (
            f"Combine governed context from Helix with live rows from {system}, "
            f"so the agent's numbers are current and its meaning is approved."
        ),
        "stages": [
            *_discover(f"{system} and the business domain it serves"),
            _stage(
                "map_source",
                f"Map {system} to the governed model",
                f"For every table in {system}, find whether Helix already models "
                f"it. Where it does, use the governed entity and its approved "
                f"joins. Where it does not, that is a gap to report — an agent "
                f"reading an unmodelled table is reading columns nobody has "
                f"agreed the meaning of.",
                tools=["list_concepts", "get_concept", "traverse_graph"],
                done_when="Every source table is either mapped to a governed "
                          "entity or listed as unmodelled.",
            ),
            _confirm(),
            _access(),
            _stage(
                "design_freshness",
                "Decide what happens between refreshes",
                f"If {system} updates daily, the agent must say how current its "
                f"numbers are. An answer that looks live and is a day old is the "
                f"failure mode nobody catches until a decision is made on it.",
                tools=["describe_product"],
                done_when="The freshness contract is stated and surfaced in the "
                          "agent's answers.",
            ),
            _stage(
                "generate",
                "Generate the grounded agent",
                "Route definitional questions to `ask_context` and numeric ones "
                "to `ask_hybrid`, which plans governed SQL and federates across "
                "sources on human-approved keys. Do not write your own SQL "
                "against the source: the governed path applies masking and row "
                "filters that a direct connection does not.",
                tools=["ask_with_live_data", "query_table", "export_agent_bundle"],
                done_when="The agent answers one definitional and one numeric "
                          "question end to end, both cited.",
            ),
            *_evaluate("integration"),
        ],
    }


#: `name -> (definition, argument spec, builder)`. The argument spec is what a
#: client renders as a form and what `completion/complete` autocompletes over.
WORKFLOWS: dict[str, dict[str, Any]] = {
    "build_agent": {
        "title": "Build an agent on this context",
        "description": (
            "The full journey for building a production agent grounded in "
            "governed context: discover the products, confirm scope with a "
            "human, design for the KIND of agent (conversational, autonomous, "
            "voice or workflow), generate it, measure it against the golden "
            "suite, and stamp what it was built from. Use this rather than "
            "improvising an order — the gates are where the governance lives."
        ),
        "arguments": [
            {"name": "domain", "description": "The business domain, e.g. 'debt "
             "collections' or 'HR operations'.", "required": True},
            {"name": "agent_kind", "description": "conversational | autonomous | "
             "voice | workflow. Changes the design stages.", "required": False},
            {"name": "framework", "description": "Target framework, e.g. "
             "LangGraph, Agent Fabric, CrewAI.", "required": False},
        ],
        "build": _build_agent,
    },
    "build_analytics": {
        "title": "Build a dashboard, report or semantic model",
        "description": (
            "Build BI on governed context, where every measure is a certified "
            "metric rather than a re-derivation. The stage that matters is "
            "`adopt_metrics`: a dashboard that recomputes a metric in its own "
            "SQL has created a second definition of it."
        ),
        "arguments": [
            {"name": "domain", "description": "The business domain.", "required": True},
            {"name": "surface", "description": "dashboard | report | semantic "
             "model | notebook.", "required": False},
        ],
        "build": _build_analytics,
    },
    "explore_context": {
        "title": "Explore what this context can answer",
        "description": (
            "Understand coverage before committing to build. Ends by naming "
            "what is NOT there, which is the finding that changes a plan."
        ),
        "arguments": [
            {"name": "question", "description": "What you want the context to "
             "answer.", "required": False},
        ],
        "build": _explore,
    },
    "ground_in_source": {
        "title": "Combine this context with a live source system",
        "description": (
            "For agents that need current numbers AND approved meaning — an "
            "Oracle, SAP or warehouse alongside the governed model. Maps the "
            "source tables to governed entities, names the unmodelled ones, and "
            "makes the freshness contract explicit."
        ),
        "arguments": [
            {"name": "system", "description": "The source system, e.g. 'Oracle "
             "EBS' or 'Snowflake'.", "required": True},
            {"name": "domain", "description": "The business domain.", "required": False},
        ],
        "build": _integrate_source,
    },
}


def listing() -> list[dict[str, Any]]:
    """`prompts/list` — the menu, without the playbooks."""
    return [
        {
            "name": name,
            "title": spec["title"],
            "description": spec["description"],
            "arguments": spec["arguments"],
        }
        for name, spec in WORKFLOWS.items()
    ]


def render(name: str, args: dict[str, Any], *, product_note: str = "") -> dict[str, Any]:
    """`prompts/get` — the playbook, as both structure and prose.

    Both, deliberately. A client that renders only `messages` still sees a
    readable plan with its gates; a client that reads `_meta.stages` can drive a
    checklist and stop where it is told to. Returning only one of the two would
    make this workflow useful to half the clients that ask for it.
    """
    spec = WORKFLOWS.get(name)
    if spec is None:
        raise KeyError(name)

    plan = spec["build"](args or {})
    lines: list[str] = [
        f"# {plan['title']}", "", plan["summary"], "",
    ]
    if product_note:
        lines += [product_note, ""]
    lines += [
        "Work through the stages in order. Where a stage carries a gate, STOP "
        "and satisfy it before continuing — the gates are the governance, and "
        "an agent built past them is one nobody has agreed to.", "",
    ]
    for index, stage in enumerate(plan["stages"], start=1):
        marker = ""
        if stage.get("gate") == GATE_HUMAN:
            marker = "  **[STOP — a person must answer]**"
        elif stage.get("gate") == GATE_PLATFORM:
            marker = "  **[STOP — Helix must approve]**"
        lines.append(f"## Step {index} — {stage['title']}{marker}")
        lines.append(stage["intent"])
        if stage.get("tools"):
            lines.append(f"*Tools:* {', '.join('`' + t + '`' for t in stage['tools'])}")
        if stage.get("resources"):
            lines.append(f"*Resources:* {', '.join('`' + r + '`' for r in stage['resources'])}")
        if stage.get("done_when"):
            lines.append(f"*Done when:* {stage['done_when']}")
        lines.append("")

    return {
        "description": plan["summary"],
        "messages": [{
            "role": "user",
            "content": {"type": "text", "text": "\n".join(lines)},
        }],
        # The machine-readable half. Clients that drive a to-do list read this;
        # the Atlan-style numbered checklist is exactly this array rendered.
        "_meta": {
            "helix.workflow": name,
            "helix.stages": plan["stages"],
            "helix.gates": [s["id"] for s in plan["stages"] if s.get("gate")],
        },
    }

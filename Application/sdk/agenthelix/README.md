# agenthelix

CLI and SDK for building, running and deploying coded agents and apps on Agent Helix.

## Install

In your project folder, with your **Agent Helix account** (no Azure account involved):

```bash
python -m venv .venv && source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install agenthelix --index-url https://<platform>/api/sdk/pypi/simple/   # asks your Agent Helix email + password
helix auth --url https://<platform>                          # signs the CLI in, same account
```

`<platform>` is the address you open Agent Helix at; the app page's "Deploy from your terminal" box fills it in.

- **Who may install:** every active Agent Helix account. A deactivated account is refused.
- **Where the packages live:** on the platform's private Azure Artifacts feed. The platform reaches it with its own
  read-only token, so you never need an Azure account, and dependencies come through the same address.
- **Later:** `helix upgrade` installs the newest CLI and SDK, using your `helix auth` sign-in with no password prompt.
- **Deployed apps:** when the platform builds your app's image, it installs `agenthelix` from the same private feed
  by itself. A generated Dockerfile already declares that. An app with its own Dockerfile adds `ARG PIP_INDEX_URL`
  (and `ARG UV_INDEX_URL` for uv) before its install step.

The package is only code. To use the platform, an app also needs its own platform key (`HELIX_API_KEY`), which Agent
Fabric issues per app, and the gateway checks every call against that app's bindings.

**Publishing** (maintainers): bump `version` in `pyproject.toml` (each version can be published once), run
`uv build --wheel`, then
`twine upload --repository-url https://pkgs.dev.azure.com/agenthelix/agenthelix/_packaging/agenthelix-sdk/pypi/upload/ dist/*`
with a Packaging (Read & write) token.

One install brings everything: the SDK, the `helix` CLI, the LangChain and LangGraph adapters (`langchain-openai`,
`langgraph`) and the OpenTelemetry exporter (used only when `OTEL_EXPORTER_OTLP_ENDPOINT` is set; see Traces).

## The CLI

```bash
helix auth                   # sign in with your Agent Helix account (also: helix login)
helix init                   # write helix.yaml for an existing repo (or --template to start a new one:
                             #   python-api, web-api, langgraph-agent, rag-app)
helix validate               # check helix.yaml and the repo against the platform rules
helix catalog [models|embeddings|guardrails]   # what YOU may use, and in which stages
helix dev                    # run the whole app locally on http://localhost:8080, with a local app key
helix deploy --env dev       # upload, build and deploy: --env dev or uat (without --env: UAT);
                             #   PROD only through helix promote and approval
helix status | promote | rollback | secrets | access | jobs | activity
helix dockerfile <service>   # show or write the Dockerfile Agent Helix builds with
helix schema                 # JSON schema for editor autocomplete
```

`helix catalog` lists what the Agent Fabric pages show you. A model marked private is yours alone and can't be
used by apps.

## What the platform gives your app

Once deployed, or run with `helix dev`, the app gets `HELIX_LLM_BASE_URL` and `HELIX_API_KEY`. Every call goes
through the platform's Capability Gateway, under `/api/helix/v1` (`/api/llm/v1` is the same gateway under its older
name).

Each call is checked against what the app may use in its stage:

- **PROD** apps use PROD-enabled models.
- **DEV**, **UAT** and **local** runs use UAT models.
- Only models and guardrails shared with the app's department or organisation are allowed, never someone's private
  one.

Calls are rate-limited and counted per app. Usage shows on the app page. Admins can also stop an app:

| Control | Who | What the app sees |
|---|---|---|
| **Suspend** the app (app page, Settings) | department admin of the app, super admin | every call refused with `app_suspended` until resumed |
| **Daily limit** for the app or one binding (app page, Settings) | department admin of the app, super admin | `quota_exceeded` (429) until midnight UTC; not retried |
| **Switch off** a resource for every app (Coded Apps, Resources) | super admin; department admin for what their department owns | `resource_switched_off`; bindings stay |

```python
from agenthelix import approvals, catalog, embeddings, guardrails, llm, trace

catalog.list("models")              # what THIS app may call here: also "embeddings", "guardrails"
llm.models()                        # the chat model names

with trace.span("answer", kind="agent", input=question) as span:
    check = guardrails.check(question, guardrail="pii-mask")
    if check.blocked:
        return "I can't help with that."
    reply = llm.chat(check.text, model="gpt-6.1-sol")       # or set HELIX_MODEL
    span.output = reply.text

vectors = embeddings.embed(["a", "b"], model="text-embedding-3-large")
decision = approvals.ask("Send this offer letter?", context=draft)   # a person decides, in the HITL inbox
```

- **Failures:** a refused call raises `HelixError`, carrying the platform's own message and `code`. Throttling and
  brief outages are retried with back-off.
- **Guardrails:** they fail closed. `fail_open=True` lets text through when the guardrail service is down, and the
  trace says so. `@guardrails.guard("pii-mask", output=True)` checks a function's first text argument before it
  runs and its text result after (sync or async); a block raises `GuardrailBlocked`.
- **Context Helix:** `agenthelix.context` asks a governed Context Helix product. Its docstring covers the
  configuration.

## Platform resources an app binds

Models and guardrails need nothing: an app uses any its department may.

Everything else is **bound** to the app. A binding covers local, DEV and UAT runs. PROD gets it with the next
approved promotion, which the approver sees in the request.

```bash
helix bind mcp jira --tools search_issues,get_issue        # an MCP server, limited to these tools
helix bind context-product "HR Policy"                    # a Context Helix product, pinned to its UAT release;
                                                          # its read access lasts as long as the binding
helix bind connector hr-db                                # a database: read-only
helix bind connector hr-outlook --mode write              # write: INSERT/UPDATE/DELETE, Outlook send
helix bind knowledge-base hr/handbook --embedding text-embedding-3-large
helix bind graph graph/hr_graph --embedding text-embedding-3-large
helix bindings | helix unbind <kind> <name>
helix policy --env prod [--project <id>]                 # what the app may use there, what is refused and why,
                                                          # and whether the next promotion passes (writes nothing)
helix catalog connectors | knowledge-bases | graphs        # what you may bind
```

`helix bind` also records the binding in `helix.yaml` under `uses:`, and `helix deploy` binds anything listed there.

Each call is re-checked:
- the binding exists;
- the resource is still shared with the app's department or organisation;
- it is offered at the app's stage.

An unbound resource is refused with `not_bound`. A revoked binding stops working on the next call.

```python
from agenthelix import connectors, context, mcp, ocr, retrieval

mcp.call("jira", "search_issues", query="open bugs")          # or mcp.connection("jira") for any MCP client
context.ask("Probation for G5?", product="HR Policy")         # no Helix credentials in the app
context.query("hr_db/tables/public--employees", product="HR Data", limit=50)   # rows; no SQL, policy applies
context.ask_live("How many employees joined in 2025?", product="HR Data")    # live data + definitions
connectors.query("hr-db", "select name from staff")           # one SELECT; credentials never reach the app
connectors.list_files("hr-sharepoint", "Policies"); connectors.send_mail("hr-outlook", to="a@b.c", subject="Hi")
retrieval.search("hr/handbook", "probation period", k=5)     # the platform picks index, namespace and embedding
retrieval.graph_search("graph/hr_graph", "who approves leave?")
ocr.read("scan.pdf")                                          # Document Intelligence; nothing to bind
```

What each resource gets in PROD:

| Resource | In PROD |
|---|---|
| Context product | Pinned to its PROD release at each promotion |
| Knowledge base or graph | Reads its PROD copy, made when the agent that owns it goes to PROD |
| Guardrail | Runs the version pinned at the promotion |
| Resource shared with the whole organisation | Needs a super admin to approve the PROD release |

## LangChain and LangGraph

```python
from agenthelix.langchain import ChatHelix, HelixEmbeddings, HelixTracer, guardrail

chat = ChatHelix(model="gpt-6.1-sol", temperature=0)      # a ChatOpenAI pointed at the gateway with the app's key
emb = HelixEmbeddings(model="text-embedding-3-large")     # an OpenAIEmbeddings, the same way

chain = guardrail("pii-mask") | chat                      # raises GuardrailBlocked when the guardrail blocks
chain.invoke("...", config={"callbacks": [HelixTracer()]})

graph = builder.compile()                                 # any LangGraph graph
graph.invoke(state, config={"callbacks": [HelixTracer()]})

from agenthelix.langchain import HelixRetriever, mcp_tools
retriever = HelixRetriever("hr/handbook", k=5)            # a bound knowledge base as a LangChain retriever
tools = mcp_tools("jira")                                 # a bound MCP server's allowed tools as LangChain tools
```

- **Tools and structured output:** tool calling, structured output and streaming work as with `ChatOpenAI`.
- **Traces:** `HelixTracer` records each chain, LangGraph node, model call, tool and retriever as a span. The spans
  nest under the current `trace.span`, if there is one.

## Agents and multi-agent patterns

```bash
helix bind agent hr-triage                                # a published canvas agent (its UAT/PROD release, never the draft)
helix init my-team --template langgraph-agent             # a LangGraph supervisor team with the agent contract
```

```python
from agenthelix import agents
from agenthelix.langchain import ChatHelix, agent_runnable, mcp_tools
from agenthelix.patterns import hierarchical, supervisor, worker_pool
from langgraph.prebuilt import create_react_agent

agents.invoke("hr-triage", "My laptop was stolen")        # {"output", "session_id"}
for piece in agents.stream("hr-triage", "My laptop was stolen"):   # the answer as it is written
    print(piece, end="")
team = supervisor(ChatHelix(), {"researcher": create_react_agent(ChatHelix(), mcp_tools("jira")),
                                "triage": agent_runnable("hr-triage")})
team.invoke({"messages": [("user", "Summarise open HR tickets")]})
```

Every model, tool and agent call inside a pattern goes through the gateway, so policy applies per call.

Coded agents (`agent: true`) can be reached by other agents in two ways:
- **A2A:** `/api/a2a/coded/<app-id>/.well-known/agent.json`, so a canvas A2A node can call them;
- **MCP:** `/api/mcp/coded/<app-id>`, a server with one `ask` tool.

Either way, the caller must be someone who may chat with the app.

The platform says who is asking: each request body carries `user` (`id`, `email`, `name`, `person_id`), and
`agent.caller(body)` returns it (trust it only after `agent.authorized(...)`), so an agent can answer for that
person.

## Identity and keys

```bash
helix keys rotate --env uat        # new platform key; the old one stops; running services restart to read it
helix login --device               # sign in from any device with a code (Entra; --tenant / --client-id)
```

**App tokens.** Once token exchange is configured on the platform, a deployed app needs no long-lived secret:
- the SDK trades the app's managed identity for 15-minute app tokens automatically;
- `HELIX_API_KEY` stays only for OpenAI-compatible clients and the agent contract.

**On-behalf-of calls.** A call carrying the front door's signed user assertion (`X-Helix-User-Assertion`) is narrowed
to what that person may use too.

## TypeScript

`Application/sdk/agenthelix-ts` (`@agenthelix/sdk`) is the same runtime for Node apps. It has `llm` (with
`stream`), `embeddings`, `guardrails`, `trace`, `catalog`, `mcp`, `context` (with `query` and `askLive`),
`connectors`, `retrieval`, `ocr`, `approvals`, `agents` (with `stream`) and `agent`, the agent contract
(`authorized`, `caller`, `events`) for a Node service with `agent: true`. Run `npm run build` to build it and
`npm test` to test it.

It is on the same private feed. In the app, add a `.npmrc`:

```
@agenthelix:registry=https://pkgs.dev.azure.com/agenthelix/agenthelix/_packaging/agenthelix-sdk/npm/registry/
always-auth=true
```

Sign in once with `npx vsts-npm-auth -config .npmrc` on Windows; elsewhere, put a Packaging (Read) PAT in your
user `~/.npmrc` as Azure DevOps' "Connect to feed" page shows. Then run `npm install @agenthelix/sdk`. Its
`publishConfig` points only at this feed, so `npm publish` can never reach the public npm registry.

## Traces

Spans from `trace.span`, from the SDK's own calls and from `HelixTracer` go to two places:
- the app page's **Traces** tab;
- **Observability**: the Langfuse project of the app's department, or its organisation's when the department has
  none. The app's owner and the admins over it see them there. They are tagged `coded-app`, `app:<name>` and the
  stage.

Tracing never breaks the app. When the platform can't be reached, spans are dropped and counted; the count goes
with the next batch that arrives, and the Traces tab shows it. `HELIX_TRACE=off` turns tracing off.

**OpenTelemetry.** With `agenthelix[otel]` installed and `OTEL_EXPORTER_OTLP_ENDPOINT` set (or a tracer provider the
app set up itself), every span is also an OpenTelemetry span, nested the same way. Names, kinds, models, token counts
and status go; inputs and outputs don't, since they may carry personal data.

See `docs/sdk-expansion-plan.md` for where this is going (bindings, MCP, Context Helix, retrieval, connectors,
agents).

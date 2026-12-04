"""MCP — the protocol surface, kept apart from the HTTP route that serves it.

`api/mcp_routes.py` was the whole implementation: transport, tool catalogue,
dispatch and rendering in one 742-line module answering three JSON-RPC methods.
That was fine while MCP meant "tools over POST". It stopped being fine when the
protocol grew resources, prompts, completions and a transport with a session
lifecycle — and when the same server had to be mounted both per-product and
across an org.

So the protocol lives here and the route stays a route:

* `protocol` — version negotiation, JSON-RPC envelopes, sessions, capabilities
* `tools`     — the catalogue, with annotations and output schemas
* `resources` — `helix://` URIs and their templates
* `workflows` — prompts: the staged playbooks a coding agent executes
* `server`    — dispatch, shared by every transport that mounts it
"""

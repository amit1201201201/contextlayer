"""What Helix says its own address is must not be a constant.

Every consumption path is bootstrapped from an address Helix publishes about
itself: `client-config` names the MCP endpoint and the token URL, and Agent
Fabric's registration READS that answer rather than assembling its own -- which
is the right design, and it means a wrong answer here is not a cosmetic
documentation defect. It is a registration that authenticates against the
local deployment and then fails listing tools against a host that was never
going to answer, reporting a URL nobody typed.

It shipped wrong twice, in two different shapes:

  * `https://helix.pwc.com`, hard-coded, so a laptop told Agent Fabric to
    connect to production;
  * `https://<your-helix-host>/mcp/v1/{key}` -- a placeholder the reader was
    expected to substitute, on a route that no longer exists.

Both were in generated snippets, which are generated precisely so they cannot
drift from the server. A constant defeats the reason for generating them.

The RDF namespaces under `app/compile` and `app/graph` are deliberately NOT in
scope. `https://helix.pwc.com/ns/` there is an IRI -- an identifier that must
never change, because changing it rewrites every subject in the graph. Only
`app/api` is scanned, and only for addresses a client is expected to CONNECT to.
"""

from __future__ import annotations

import inspect
import re
from pathlib import Path

API = Path(__file__).resolve().parents[2] / "app" / "api"

#: A hard-coded deployment address in a routing layer.
_HARD_CODED_HOST = re.compile(r'"https?://(?!\{)[a-z0-9.-]*(?:pwc\.com|<)[^"]*"', re.I)


def test_no_route_module_hard_codes_this_deployments_address():
    offenders: list[str] = []

    for path in sorted(API.glob("*.py")):
        for number, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(), start=1
        ):
            stripped = line.strip()
            # The prose explaining THIS defect quotes the offending URL. A
            # scanner that reads its own documentation as evidence reports the
            # fix as the bug.
            if stripped.startswith("#") or stripped.startswith("--"):
                continue
            for hit in _HARD_CODED_HOST.findall(line):
                offenders.append(f"{path.name}:{number}: {hit}")

    assert not offenders, (
        "A route module names a deployment address as a constant. Whatever it "
        "says is what Agent Fabric will try to connect to, from every "
        "environment. Derive it from the request via `_public_base`, and let "
        "`public_base_url` override it where a proxy hides the real host.\n  "
        + "\n  ".join(offenders)
    )


def test_both_config_endpoints_derive_their_base():
    """Named, because these are the two that are read by a machine."""
    from app.api import catalogue_routes, mcp_routes

    for fn in (mcp_routes.client_config, catalogue_routes.mcp_client_config):
        source = inspect.getsource(fn)
        assert "_public_base(request)" in source, (
            f"{fn.__name__} builds a published URL without asking "
            f"`_public_base`, so it cannot be right in more than one "
            f"environment"
        )


class TestThePublicBase:
    def test_it_answers_with_the_request_when_nothing_is_configured(self, monkeypatch):
        """The laptop case, and the reason the default is blank rather than a
        guess at a production hostname."""
        from app.api import mcp_routes
        from app.config import get_settings

        monkeypatch.setattr(get_settings(), "public_base_url", "", raising=False)
        request = type("R", (), {"base_url": "http://localhost:8100/"})()

        assert mcp_routes._public_base(request) == "http://localhost:8100"

    def test_the_setting_wins_when_a_proxy_hides_the_real_host(self, monkeypatch):
        """The mirror. Behind a gateway the request's own host is the INTERNAL
        one, and publishing that sends consumers somewhere they cannot route
        to -- just as wrong, in the other direction."""
        from app.api import mcp_routes
        from app.config import get_settings

        monkeypatch.setattr(
            get_settings(), "public_base_url", "https://helix.example.com/",
            raising=False)
        request = type("R", (), {"base_url": "http://10.0.0.4:8100/"})()

        assert mcp_routes._public_base(request) == "https://helix.example.com"

    def test_the_published_endpoint_is_the_streamable_one(self):
        """`/v2/mcp/{id}`, not the retired `/mcp/v1/{key}`.

        The bare `/v2/mcp/{id}` is the legacy JSON-RPC route and mcp-service
        appends `/rpc` itself; what matters here is that the path and the key
        are the current ones, because a client pasting this gets no session
        header from the old shape and reads it as a failed handshake.
        """
        from app.api import catalogue_routes

        source = inspect.getsource(catalogue_routes.mcp_client_config)
        # Comments stripped: the one explaining this defect names the retired
        # route, and a test that reads the explanation as evidence fails on the
        # fix.
        code = " ".join(
            line for line in source.splitlines() if not line.strip().startswith("#")
        )
        assert "/v2/mcp/" in code
        assert "/mcp/v1/" not in code

"""A 401 from the MCP surface must say where to authenticate.

Helix serves both OAuth discovery documents — RFC 9728's
`/.well-known/oauth-protected-resource` and RFC 8414's
`/.well-known/oauth-authorization-server`. Claude Code, Cursor and VS Code all
run the client-credentials flow themselves once they find them, and keep the
token in the OS keychain where it refreshes without anybody's help.

**They find them by reading `resource_metadata` off the 401.** Without that
header the documents are unreachable in practice: correct, served, and asked
for by nobody. The failure is silent — nothing errors, a human just ends up
minting a token by hand and pasting it into a file where it expires within the
hour and often gets committed.

So the assertion is on the HEADER, not on the documents. The documents were
already there and already right; the header is what makes them do anything.
"""
from __future__ import annotations

import os

import pytest

_URL = os.environ.get("HELIX_DATABASE_URL") or os.environ.get("HELIX_MIGRATION_DATABASE_URL")
needs_db = pytest.mark.skipif(not _URL, reason="HELIX_DATABASE_URL is not set.")

PRODUCT = "00000000-0000-4000-8000-000000000001"


@pytest.fixture
def client(monkeypatch):
    from fastapi.testclient import TestClient

    from app import config

    monkeypatch.setenv("HELIX_APP_ENV", "dev")
    config.get_settings.cache_clear()
    from app.main import app

    yield TestClient(app, raise_server_exceptions=False)
    config.get_settings.cache_clear()


@needs_db
def test_an_unauthenticated_mcp_call_advertises_where_to_get_a_token(client):
    res = client.post(f"/v2/mcp/{PRODUCT}",
                      json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert res.status_code == 401, res.status_code

    hdr = res.headers.get("www-authenticate", "")
    assert hdr, (
        "the 401 carries no WWW-Authenticate, so an MCP client has nothing "
        "telling it to look for the discovery document — the OAuth flow never "
        "starts and a human mints the token by hand"
    )
    assert "resource_metadata=" in hdr, (
        f"WWW-Authenticate is {hdr!r} — a bare realm identifies the server but "
        f"does not say where its metadata lives, which is the part RFC 9728 "
        f"clients follow"
    )
    assert "/.well-known/oauth-protected-resource" in hdr, hdr


@needs_db
def test_the_advertised_document_actually_answers(client):
    """The pointer and the document are two halves of one promise.

    A header naming a path that 404s is worse than no header: the client starts
    a flow, fails at the first hop, and reports an auth error against a server
    that is working.
    """
    res = client.post(f"/v2/mcp/{PRODUCT}",
                      json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    hdr = res.headers.get("www-authenticate", "")
    path = hdr.split('resource_metadata="', 1)[1].split('"', 1)[0]
    meta = client.get(path[path.index("/.well-known"):])
    assert meta.status_code == 200, f"{path} answered {meta.status_code}"

    body = meta.json()
    issuer = body["authorization_servers"][0]
    assert issuer, body
    # And the issuer's own document names the grant this deployment issues.
    served = client.get("/.well-known/oauth-authorization-server").json()
    assert "client_credentials" in served["grant_types_supported"], served
    assert served["token_endpoint"].endswith("/v2/oauth/token"), served

"""The SDK's package gateway: Agent Helix accounts install `agenthelix`; the Azure feed's token never leaves the platform.

- no credentials: 401 with `WWW-Authenticate: Basic`, so pip asks for the Agent Helix email and password;
- `email:password` is checked by the control plane's sign-in, once per ten minutes (pip makes dozens of requests);
- `__token__:<access token>` is checked like any platform token;
- file links on the feed's pages go through the gateway, keep the file name and the sha256 fragment, and a download
  link can only ever reach the feed's own organisation.
"""
import base64
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from conftest import requires_agentcore_api, run_async


def _request(auth=None, headers=None):
    h = dict(headers or {})
    if auth is not None:
        h["authorization"] = "Basic " + base64.b64encode(auth.encode()).decode()
    return SimpleNamespace(headers=h, url=SimpleNamespace(path="/api/sdk/pypi/simple/agenthelix/", scheme="http"))


@pytest.fixture
def gateway(monkeypatch):
    from agentcore.api import sdk_packages
    from agentcore.services import http_client

    calls = []

    class _CP:
        async def post(self, url, json, timeout):
            calls.append(json["email"])
            ok = json["password"] == "right"
            return SimpleNamespace(status_code=200 if ok else 401,
                                   json=lambda: {} if ok else {"error": {"message": "Invalid email or password."}})

    monkeypatch.setattr(http_client, "client", lambda: _CP())
    monkeypatch.setattr(sdk_packages, "_password_ok", {})
    return sdk_packages, calls


@requires_agentcore_api
def test_no_credentials_asks_for_the_agent_helix_sign_in(gateway):
    gw, _ = gateway
    with pytest.raises(HTTPException) as refused:
        run_async(gw.authorized(_request()))
    assert refused.value.status_code == 401
    assert refused.value.headers["WWW-Authenticate"].startswith("Basic")


@requires_agentcore_api
def test_email_and_password_are_checked_by_the_platform_once(gateway):
    gw, calls = gateway
    run_async(gw.authorized(_request("dev@pwc.com:right")))
    run_async(gw.authorized(_request("DEV@pwc.com:right")))          # the next 40 requests of the same install
    assert calls == ["dev@pwc.com"]
    with pytest.raises(HTTPException) as refused:
        run_async(gw.authorized(_request("dev@pwc.com:wrong")))
    assert refused.value.status_code == 401 and "Invalid email or password" in refused.value.detail


@requires_agentcore_api
def test_a_platform_token_is_checked_like_any_other(gateway, monkeypatch):
    gw, calls = gateway
    from agentcore.services.auth import platform_identity

    async def verify(token):
        if token != "good-token":
            raise HTTPException(status_code=401)
        return {"sub": "x"}

    monkeypatch.setattr(platform_identity, "verify_platform_token", verify)
    run_async(gw.authorized(_request("__token__:good-token")))
    with pytest.raises(HTTPException) as refused:
        run_async(gw.authorized(_request("__token__:stale")))
    assert refused.value.status_code == 401 and "expired" in refused.value.detail
    assert calls == []                                                 # never a password check for a token


@requires_agentcore_api
def test_feed_links_go_through_the_gateway_and_keep_name_and_hash():
    from agentcore.api import sdk_packages as gw

    page = ('<a href="https://pkgs.dev.azure.com/agenthelix/p1/_packaging/f1/pypi/download/agenthelix/0.3.2/'
            'agenthelix-0.3.2-py3-none-any.whl#sha256=abc" data-requires-python="&gt;=3.11">x</a>'
            '<a href="https://evil.example/x.whl">y</a>')
    out = gw.rewrite(page, "https://pkgs.dev.azure.com/agenthelix/agenthelix/_packaging/agenthelix-sdk/pypi/simple/agenthelix/",
                     "/api/sdk/pypi")
    assert 'href="/api/sdk/pypi/download/' in out and "/agenthelix-0.3.2-py3-none-any.whl#sha256=abc" in out
    assert 'data-requires-python="&gt;=3.11"' in out
    assert 'href="https://evil.example/x.whl"' in out                  # not ours: left alone, never proxied
    ref = out.split("/api/sdk/pypi/download/", 1)[1].split("/", 1)[0]
    assert gw._unref(ref).startswith("https://pkgs.dev.azure.com/agenthelix/")


@requires_agentcore_api
def test_a_download_link_cannot_reach_anywhere_but_the_feed():
    from agentcore.api import sdk_packages as gw

    for target in ("https://evil.example/agenthelix.whl", "http://169.254.169.254/metadata",
                   "https://pkgs.dev.azure.com/someone-else/x.whl"):
        with pytest.raises(HTTPException) as refused:
            gw._unref(gw._ref(target))
        assert refused.value.status_code == 404


@requires_agentcore_api
def test_a_build_pass_opens_the_gateway_for_an_hour_and_nothing_else(gateway, monkeypatch):
    import time

    gw, calls = gateway
    monkeypatch.setenv("AGENTCORE_INTERNAL_SECRET", "s3cret")
    good = gw.build_pass()
    run_async(gw.authorized(_request(f"__build__:{good}")))
    for bad in (gw.build_pass(now=time.time() - 2 * gw.BUILD_PASS_SECONDS),     # expired
                good[:-1] + ("0" if good[-1] != "0" else "1"),                  # tampered
                "9999999999.forged"):
        with pytest.raises(HTTPException) as refused:
            run_async(gw.authorized(_request(f"__build__:{bad}")))
        assert refused.value.status_code == 401
    assert calls == []


@requires_agentcore_api
def test_builds_get_the_gateway_only_where_azure_can_reach_it(monkeypatch):
    from agentcore.api import sdk_packages as gw

    monkeypatch.setenv("AGENTCORE_INTERNAL_SECRET", "s3cret")
    monkeypatch.delenv("CODED_APPS_SDK_INDEX_URL", raising=False)
    assert gw.build_index_url() is None                                        # a laptop platform: default index
    monkeypatch.setenv("CODED_APPS_SDK_INDEX_URL", "https://agenthelix.example.io/api/sdk/pypi/simple/")
    url = gw.build_index_url()
    assert url.startswith("https://__build__:") and url.endswith("@agenthelix.example.io/api/sdk/pypi/simple/")


@requires_agentcore_api
def test_an_image_build_installs_the_sdk_from_the_platform(monkeypatch):
    from agentcore.api import sdk_packages
    from agentcore.services.coded_apps import azure, pipeline

    sent = {}

    async def arm(method, path, version, body=None):
        sent.update(body or {})
        return {"runId": "r1"}

    async def follow(*_a):
        return {"status": "Succeeded", "outputImages": [{"digest": "sha256:abc"}]}

    monkeypatch.setattr(azure, "arm", arm)
    monkeypatch.setattr(pipeline, "_follow", follow)
    monkeypatch.setattr(pipeline, "_registry", lambda: "rg/registry")
    monkeypatch.setattr(sdk_packages, "build_index_url", lambda: "https://__build__:p@x/api/sdk/pypi/simple/")
    run_async(pipeline.build("https://src", "Dockerfile", "repo:tag", lambda *_a: None))
    args = {a["name"]: a for a in sent["arguments"]}
    assert set(args) == {"PIP_INDEX_URL", "UV_INDEX_URL"} and all(a["isSecret"] for a in args.values())


@requires_agentcore_api
def test_the_metadata_pip_checks_first_is_the_feeds_metadata_file():
    from agentcore.api import sdk_packages as gw

    wheel = "https://pkgs.dev.azure.com/agenthelix/p/_packaging/f/pypi/download/agenthelix/0.3.3/agenthelix-0.3.3-py3-none-any.whl"
    ref = gw._ref(wheel)
    assert gw.upstream_file(ref, "agenthelix-0.3.3-py3-none-any.whl") == wheel
    assert gw.upstream_file(ref, "agenthelix-0.3.3-py3-none-any.whl.metadata") == wheel + ".metadata"

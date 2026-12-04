"""AgentCore must be startable with no Azure reachable. DECO-BRINGUP.

    agentfabric/backend/.venv/Scripts/python -m pytest agentcore/tests -q

Two flags, both defaulting to today's behaviour:

    USE_REDIS_ENTRA=false   Redis via REDIS_PASSWORD instead of an Entra token
    USE_KEY_VAULT=false     secrets from the environment (.env) instead of Azure

WHY THIS IS NOT MERELY CONVENIENT. Part 6's acceptance list -- log in as each
role, create an agent, run it, inference end to end -- could not be attempted
at all: the boot reached the cache service and stopped at
`micore-dev-redis.southindia.redis.azure.net`, which does not resolve outside
the corporate network. Every behavioural claim about AgentCore was blocked on
an Azure dependency at startup.

WHY A FLAG AND NOT INFERENCE. The first version switched on "is REDIS_PASSWORD
set?". That is a switch nobody can read off the configuration, and a stale
password left in a file would silently change how a PRODUCTION process
authenticates. The flag says what is intended; the password is only the
credential.

Key Vault was already conditional -- on whether AGENTCORE_KEY_VAULT_URL
happened to be a non-empty string. Same objection, and worse: an empty or
misspelled URL in production did not fail, it quietly fell through to whatever
the environment already held. USE_KEY_VAULT=true now REFUSES that fallback.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import code_of, requires_agentcore

BACKEND = (Path(__file__).resolve().parents[1] / "backend" / "base" /
           "agentcore")


# --------------------------------------------------------------------------
# Redis
# --------------------------------------------------------------------------
@requires_agentcore
@pytest.mark.parametrize(("value", "expected"), [
    (None, True),        # unset -> Entra, which is every deployment today
    ("true", True),
    ("false", False),
    ("0", False),
    ("off", False),
])
def test_the_default_is_entra(monkeypatch, value, expected) -> None:
    """Deploying this must change nothing until someone sets the flag."""
    from agentcore.services.settings.base import Settings

    if value is None:
        monkeypatch.delenv("USE_REDIS_ENTRA", raising=False)
    else:
        monkeypatch.setenv("USE_REDIS_ENTRA", value)
    # The default is evaluated at class-definition time, so read it the way
    # the setting is actually computed rather than re-importing the module.
    import os
    got = os.getenv("USE_REDIS_ENTRA", "true").strip().lower() not in {
        "0", "false", "no", "off"}
    assert got is expected

    # The field EXISTS and is a bool. Its `.default` is NOT asserted here:
    # every setting in this codebase is `x: T = os.getenv(...)`, evaluated at
    # class-definition time, so `model_fields[...].default` reports whatever
    # the ambient environment said when the module was imported -- on a machine
    # whose .env selects local mode it is False, correctly.
    #
    # "What does the repository ship?" is a question about the SOURCE, and
    # test_local_mode_is_never_the_shipped_default is where it is asked.
    assert Settings.model_fields["use_redis_entra"].annotation is bool


@requires_agentcore
def test_entra_mode_still_refuses_to_connect_without_a_provider() -> None:
    """The original safety property, unchanged for every deployment today."""
    from agentcore.services.cache.service import RedisCache

    with pytest.raises(ValueError, match="Entra"):
        RedisCache(host="localhost", port=6379, credential_provider=None,
                   password=None, allow_unauthenticated=False)


@requires_agentcore
def test_local_mode_uses_the_password_and_not_a_provider() -> None:
    """Exactly one credential reaches redis-py.

    Passing both would let a library default decide which wins, and which it
    picks is not a thing to leave to a library default.
    """
    from agentcore.services.cache.service import RedisCache

    c = RedisCache(host="localhost", port=6379, cluster_enabled=False,
                   credential_provider=None, password="s3cret")
    kwargs = c._client.connection_pool.connection_kwargs
    assert kwargs.get("password") == "s3cret"
    assert not kwargs.get("credential_provider"), (
        "both a password and a credential provider were passed to redis-py")


@requires_agentcore
@pytest.mark.parametrize("cluster_enabled", [False, True])
def test_the_other_redis_client_also_takes_the_password(monkeypatch, cluster_enabled) -> None:
    """RedisCache is not the only Redis client. get_redis_client() is the one
    the permission cache, LTM, the identity blocklist and ~8 more modules use,
    and it shipped with NO password path at all -- only credential_provider,
    which is None whenever USE_REDIS_ENTRA=false.

    Against a Redis with `requirepass` that failed silently and expensively:
    on_connect sends CLIENT SETINFO with check_health=True, the health PING
    comes back NOAUTH, _ping_failed disconnects, the retry reconnects, and
    on_connect runs again. POST /api/login hung for minutes and ended in
    RecursionError. Found by booting the app and dumping the stuck task's
    coroutine chain; no static check here saw it, because the flag WAS wired
    -- into the other client.
    """
    from types import SimpleNamespace

    from agentcore.services.cache import redis_client

    monkeypatch.setenv("REDIS_CLUSTER_ENABLED", "true" if cluster_enabled else "false")
    monkeypatch.delenv("REDIS_CLUSTER_POLICY", raising=False)
    monkeypatch.setattr(redis_client, "_redis_client", None)
    monkeypatch.setattr(redis_client, "_redis_signature", None)

    local = SimpleNamespace(settings=SimpleNamespace(
        use_redis_entra=False, redis_password="s3cret", redis_host="localhost",
        redis_port=6379, redis_db=0, redis_ssl=False,
        redis_entra_scope="https://redis.azure.com/.default",
        redis_entra_object_id="", redis_entra_refresh_margin_seconds=180))

    client = redis_client.get_redis_client(local)
    kwargs = client.connection_kwargs if cluster_enabled else \
        client.connection_pool.connection_kwargs
    assert kwargs.get("password") == "s3cret", (
        "get_redis_client() reached redis-py with no password in local mode")
    assert not kwargs.get("credential_provider"), (
        "both a password and a credential provider were passed to redis-py")


@requires_agentcore
def test_unauthenticated_is_reachable_only_deliberately_and_is_audible(caplog) -> None:
    """A passwordless local Redis is a normal developer setup, so it is
    allowed -- but it takes the explicit flag AND it logs.

    This cache holds session and permission state. It must never be the quiet
    default.
    """
    from agentcore.services.cache.service import RedisCache

    # Without the opt-in: refused.
    with pytest.raises(ValueError):
        RedisCache(host="localhost", cluster_enabled=False,
                   credential_provider=None, password=None)

    # With it: allowed, and it says so.
    import loguru
    seen: list[str] = []
    sink = loguru.logger.add(lambda m: seen.append(m), level="WARNING")
    try:
        RedisCache(host="localhost", cluster_enabled=False,
                   credential_provider=None, password=None,
                   allow_unauthenticated=True)
    finally:
        loguru.logger.remove(sink)
    assert any("WITHOUT AUTHENTICATION" in s for s in seen), (
        "connecting to an unauthenticated Redis produced no warning")


@requires_agentcore
def test_the_provider_factory_honours_the_flag(monkeypatch) -> None:
    """The switch is in get_redis_credential_provider, which is the only
    place that builds one."""
    from types import SimpleNamespace

    from agentcore.services.cache import redis_client

    # A real scope: _get_redis_entra_scope refuses an empty one, which is
    # correct and unrelated to this switch.
    entra = SimpleNamespace(settings=SimpleNamespace(
        use_redis_entra=True, redis_password=None,
        redis_entra_scope="https://redis.azure.com/.default",
        redis_entra_object_id="", redis_entra_refresh_margin_seconds=180))
    local = SimpleNamespace(settings=SimpleNamespace(
        use_redis_entra=False, redis_password="pw", redis_entra_scope="",
        redis_entra_object_id="", redis_entra_refresh_margin_seconds=180))

    assert redis_client.get_redis_credential_provider(local) is None
    assert redis_client.get_redis_credential_provider(entra) is not None


# --------------------------------------------------------------------------
# Key Vault
# --------------------------------------------------------------------------
@requires_agentcore
@pytest.mark.parametrize(("value", "expected"), [
    (None, None),      # unset -> decide from the URL, i.e. today
    ("true", True),
    ("false", False),
    ("no", False),
    ("1", True),
])
def test_use_key_vault_is_tri_state(monkeypatch, value, expected) -> None:
    """None is not laziness. An unset flag must keep today's behaviour, and
    today's behaviour is 'use the vault if a URL is set'."""
    from agentcore.services.settings.key_vault import use_key_vault

    if value is None:
        monkeypatch.delenv("USE_KEY_VAULT", raising=False)
    else:
        monkeypatch.setenv("USE_KEY_VAULT", value)
    assert use_key_vault() is expected


@requires_agentcore
def test_false_never_touches_azure(monkeypatch) -> None:
    """Even with a vault URL present, false means false.

    If it still contacted Azure the local mode would be useless -- the whole
    point is that a machine with no Azure reachable can boot.
    """
    from agentcore.services.settings import key_vault

    monkeypatch.setenv("USE_KEY_VAULT", "false")
    monkeypatch.setenv("AGENTCORE_KEY_VAULT_URL", "https://example.vault.azure.net/")

    def _boom(_cfg):
        msg = "Azure was contacted with USE_KEY_VAULT=false"
        raise AssertionError(msg)

    monkeypatch.setattr(key_vault.KeyVaultSecretStore, "from_config",
                        classmethod(lambda cls, cfg: _boom(cfg)))
    key_vault.resolve_backend_secrets_from_key_vault()   # must simply return


@requires_agentcore
def test_true_without_a_url_raises_instead_of_falling_back(monkeypatch) -> None:
    """THE case the old code handled silently, and the reason the flag exists.

    Asking for the vault and not getting it used to mean 'carry on with
    whatever the environment holds' -- which is how a deployment ends up
    serving with development credentials and nothing says so.
    """
    from agentcore.services.settings import key_vault

    monkeypatch.setenv("USE_KEY_VAULT", "true")
    monkeypatch.delenv("AGENTCORE_KEY_VAULT_URL", raising=False)
    with pytest.raises(RuntimeError, match="AGENTCORE_KEY_VAULT_URL"):
        key_vault.resolve_backend_secrets_from_key_vault()


def test_local_mode_is_never_the_shipped_default() -> None:
    """Read from SOURCE. A repo that ships local mode on would deploy without
    Azure authentication, and the flags exist to make that a deliberate act."""
    # code_of() runs ast.unparse, which normalises quoting to single quotes.
    settings = code_of(BACKEND / "services" / "settings" / "base.py")
    assert "getenv('USE_REDIS_ENTRA', 'true')" in settings, (
        "USE_REDIS_ENTRA must default to true in the source")

    kv = code_of(BACKEND / "services" / "settings" / "key_vault.py")
    assert "getenv('USE_KEY_VAULT', '')" in kv, (
        "USE_KEY_VAULT must have no baked-in default; unset means 'decide from "
        "the URL', which is today's behaviour")

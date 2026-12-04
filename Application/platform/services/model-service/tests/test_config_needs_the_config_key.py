"""GET /models/{id}/config returns decrypted provider keys, so the shared sidecar key is not enough (G2)."""
import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.auth import verify_config_key


def _check(given, configured):
    return asyncio.run(verify_config_key(given, SimpleNamespace(config_key=configured)))


def test_no_config_key_configured_means_no_credentials():
    with pytest.raises(HTTPException) as refused:
        _check("anything", "")
    assert refused.value.status_code == 503


@pytest.mark.parametrize("given", [None, "", "wrong"])
def test_without_the_right_key_the_route_refuses(given):
    with pytest.raises(HTTPException) as refused:
        _check(given, "the-config-key")
    assert refused.value.status_code == 403


def test_the_right_key_passes():
    assert _check("the-config-key", "the-config-key") is None


def test_the_route_asks_for_it():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "app" / "routers" / "registry.py").read_text(encoding="utf-8")
    route = src[src.index('@router.get("/models/{model_id}/config")'):]
    assert "Depends(verify_config_key)" in route[:600]

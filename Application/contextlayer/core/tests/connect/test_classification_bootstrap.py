from __future__ import annotations

import inspect
import os
import uuid

# This unit test exercises rule-bootstrap control flow with a fake session. It
# must not contact deployment infrastructure merely because importing the app
# package also imports Settings.
os.environ["HELIX_USE_KEY_VAULT"] = "false"

from app.api import build_routes
from app.connect import classify


class _ExistsResult:
    def __init__(self, value: bool) -> None:
        self.value = value

    def scalar_one(self) -> bool:
        return self.value


class _Session:
    def __init__(self, configured: bool) -> None:
        self.configured = configured
        self.statements: list[str] = []

    def execute(self, statement):
        self.statements.append(str(statement))
        return _ExistsResult(self.configured)


class _Scoped:
    def __init__(self, configured: bool) -> None:
        self.session = _Session(configured)


def test_first_discovery_imports_generic_rules(monkeypatch) -> None:
    scoped = _Scoped(configured=False)
    actor = uuid.uuid4()
    rules = [object()]
    received: dict[str, object] = {}

    monkeypatch.setattr(classify, "load_default_ruleset", lambda: rules)

    def fake_import(current, supplied, **kwargs):
        received.update(scoped=current, rules=supplied, **kwargs)
        return {"imported": 1}

    monkeypatch.setattr(classify, "import_ruleset", fake_import)

    assert classify.ensure_default_ruleset(scoped, created_by=actor) == {"imported": 1}
    assert received == {
        "scoped": scoped,
        "rules": rules,
        "created_by": actor,
        "provenance": "builtin",
        "ruleset_key": "helix.generic-signals",
    }


def test_existing_tenant_configuration_is_never_replaced(monkeypatch) -> None:
    scoped = _Scoped(configured=True)

    def unexpected_import(*_args, **_kwargs):
        raise AssertionError("an existing tenant ruleset must not be replaced")

    monkeypatch.setattr(classify, "import_ruleset", unexpected_import)

    result = classify.ensure_default_ruleset(scoped)

    assert result["imported"] == 0
    assert "helix_classification_rules" in scoped.session.statements[0]


def test_discovery_uses_the_scoped_principal_for_worker_rediscovery() -> None:
    """The Pulse worker calls the route function without FastAPI injection."""
    signature = inspect.signature(build_routes.discover_connection)
    source = inspect.getsource(build_routes.discover_connection)

    assert "principal" not in signature.parameters
    assert "created_by=scoped.principal.user_id" in source

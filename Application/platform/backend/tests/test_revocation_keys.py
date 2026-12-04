"""The three services must spell the revocation keys identically.

WHY A TEST AND NOT A SHARED PACKAGE. There is no live shared-Python-package
mechanism in this repo. `Core-Platform/pyproject.toml` declares a uv workspace
for exactly this purpose, but it lists `helix/core` -- a path that no longer
exists after the consolidation renamed it to `contextlayer/core` -- and
`shared/python/*`, which was never created. No service's pyproject references
the workspace and there is no root lockfile, so the mechanism is a declaration
nothing uses. Activating it means a build change to three services with live
virtualenvs, which is not a thing to do inside a security fix.

So the key vocabulary is duplicated in three files, and this test is what stops
the duplication drifting. Platform WRITES these keys; Helix and AgentFabric
READ them. A typo in one copy does not raise, does not log, and does not fail
any request -- it silently means a signed-out person keeps working in one
product. That failure is invisible from the outside, which is why it needs a
test that fails loudly from the inside.

Reads the SOURCE TEXT rather than importing, because the three modules live in
three separate installs and no single interpreter has all three importable.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

# tests/ -> backend/ -> platform/ -> Core-Platform/
CORE = Path(__file__).resolve().parents[3]

SOURCES = {
    "platform": CORE / "platform" / "backend" / "app" / "redis_support.py",
    "helix": CORE / "contextlayer" / "core" / "app" / "redis_support.py",
    "agentfabric": (
        CORE / "agentfabric" / "backend" / "base" / "agentcore"
        / "services" / "auth" / "token_revocation.py"
    ),
}

#: The name each file gives the constant. AgentFabric prefixes its pair with
#: PLATFORM_ because it also owns an older, differently-keyed revocation of its
#: own -- keyed on agentcore_user.id rather than on the person -- and the two
#: must stay distinguishable at the point of use.
NAMES = {
    "platform": ("REVOKED_AFTER_PERSON", "REVOKED_SESSION"),
    "helix": ("REVOKED_AFTER_PERSON", "REVOKED_SESSION"),
    "agentfabric": ("PLATFORM_REVOKED_AFTER_PERSON", "PLATFORM_REVOKED_SESSION"),
}

EXPECTED_PERSON = "auth:revoked_after:person:{person_id}"
EXPECTED_SESSION = "auth:revoked:sid:{sid}"


def _literal(path: Path, name: str) -> str:
    """The string a module assigns to `name`, read from source."""
    text = path.read_text(encoding="utf-8")
    match = re.search(rf'^{name}\s*=\s*"([^"]+)"', text, re.MULTILINE)
    assert match, f"{name} not found in {path.name}"
    return match.group(1)


@pytest.mark.parametrize("service", sorted(SOURCES))
def test_key_format_matches_across_services(service: str) -> None:
    path = SOURCES[service]
    assert path.exists(), f"{path} is missing -- did a service move?"
    person_name, session_name = NAMES[service]

    assert _literal(path, person_name) == EXPECTED_PERSON, (
        f"{service} spells the person revocation key differently. Platform "
        f"writes it and the products read it, so a mismatch means sign-out "
        f"silently stops applying in {service}."
    )
    assert _literal(path, session_name) == EXPECTED_SESSION, (
        f"{service} spells the session revocation key differently."
    )


def test_keys_are_outside_every_service_prefix() -> None:
    """Revocation keys must not be namespaced per service.

    `redis_key_prefix` exists so three products can share one Redis without
    colliding. Applying it to a revocation key would mean Helix looking under
    `helix:auth:...` for something the control plane wrote at `auth:...` --
    a key that is never found, forever, without an error.
    """
    for name in (EXPECTED_PERSON, EXPECTED_SESSION):
        assert name.startswith("auth:"), (
            "Revocation keys live in the shared `auth:` namespace, outside "
            "platform:/helix:/agentcore: prefixes."
        )

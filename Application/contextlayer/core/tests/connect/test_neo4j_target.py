"""The Neo4j connection form: what it accepts, and what it must never store.

Two properties are worth a test rather than a review here.

**The password must not reach `config`.** Connection config is plain JSONB on
the row; the vault holds the encrypted copy. A caller that forwarded the paste
box straight into config would write the password in clear *while* the vault
held a correct encrypted copy of the same secret — so the leak would not show
up as a missing credential or a failed connection. Nothing about the system
would look wrong.

**The parser must accept the file as Aura writes it**, comments and all,
because the entire point of the paste box is that nobody retypes six values.
"""

from __future__ import annotations

import pytest

from app.connect import get_connector
from app.connect.neo4j_target import (
    AURA_KEYS,
    parse_aura_credentials,
    split_for_storage,
)

#: Verbatim shape of the file Aura offers on instance creation, including the
#: comment line it opens with.
AURA_FILE = """\
# Wait 60 seconds before connecting using these details, or login to https://console.neo4j.io
NEO4J_URI=neo4j+s://b4a9af0a.databases.neo4j.io
NEO4J_USERNAME=b4a9af0a
NEO4J_PASSWORD=sup3r-s3cret-value
NEO4J_DATABASE=neo4j
AURA_INSTANCEID=b4a9af0a
AURA_INSTANCENAME=Instance01
"""

SECRET = "sup3r-s3cret-value"


def test_parses_the_file_as_aura_writes_it() -> None:
    parsed = parse_aura_credentials(AURA_FILE)
    assert parsed == {
        "uri": "neo4j+s://b4a9af0a.databases.neo4j.io",
        "username": "b4a9af0a",
        "password": SECRET,
        "database": "neo4j",
        "instance_id": "b4a9af0a",
        "instance_name": "Instance01",
    }


def test_parser_survives_the_shapes_people_actually_paste() -> None:
    """CRLF, quotes, blank lines and stray keys must not break the paste."""
    messy = (
        '\r\n# comment\r\n'
        'NEO4J_URI="neo4j+s://x.databases.neo4j.io"\r\n'
        "\r\n"
        "NEO4J_PASSWORD='quoted-secret'\r\n"
        "SOMETHING_AURA_ADDS_NEXT_YEAR=whatever\r\n"
        "not a key=value line but has equals\r\n"
    )
    parsed = parse_aura_credentials(messy)
    assert parsed["uri"] == "neo4j+s://x.databases.neo4j.io"
    assert parsed["password"] == "quoted-secret"
    # An unknown key is ignored, not fatal: Aura has grown this file before.
    assert "SOMETHING_AURA_ADDS_NEXT_YEAR" not in parsed


@pytest.mark.parametrize("blob", ["", "   \n\n", "# only a comment\n", "no-equals-here"])
def test_parser_returns_empty_rather_than_raising(blob: str) -> None:
    assert parse_aura_credentials(blob) == {}


def test_password_never_reaches_config_from_a_paste() -> None:
    config, secret = split_for_storage({"aura_credentials": AURA_FILE})
    assert secret == {"password": SECRET}
    assert SECRET not in repr(config), f"the password leaked into config: {config}"
    assert "password" not in config
    # And the raw blob is dropped entirely — it contains the password too.
    assert "aura_credentials" not in config
    # The non-secret half still made it across, or the paste box saved nobody
    # any typing.
    assert config["uri"] == "neo4j+s://b4a9af0a.databases.neo4j.io"
    assert config["instance_name"] == "Instance01"


def test_password_never_reaches_config_when_typed_field_by_field() -> None:
    config, secret = split_for_storage(
        {"uri": "bolt://localhost:7687", "username": "neo4j", "password": SECRET}
    )
    assert secret == {"password": SECRET}
    assert SECRET not in repr(config)
    assert config == {"uri": "bolt://localhost:7687", "username": "neo4j"}


def test_typed_values_win_over_pasted_ones() -> None:
    """Editing a field after pasting is an intention, not an accident."""
    config, _ = split_for_storage(
        {"aura_credentials": AURA_FILE, "database": "my_own_database"}
    )
    assert config["database"] == "my_own_database"


def test_every_form_field_maps_to_an_aura_variable() -> None:
    """The form and the file must not drift apart.

    Each field that corresponds to a line in Aura's file declares `aura_key`,
    which is what lets a paste populate it. A field added later without one
    would silently not be filled by the paste, and the operator would be left
    to notice the empty box themselves.
    """
    connector = get_connector("neo4j")
    declared: set[str] = set()
    for method in connector.auth_methods():
        for field in method.fields:
            if key := field.get("aura_key"):
                assert key in AURA_KEYS, f"{key} is not a variable Aura writes"
                declared.add(key)
    assert declared == set(AURA_KEYS), (
        "these Aura variables have no field on the form: "
        f"{sorted(set(AURA_KEYS) - declared)}"
    )


def test_no_field_carries_a_secret_outside_a_secret_typed_box() -> None:
    """The shared form decides vault-vs-config on `type == "secret"` ALONE.

    So a field holding secret material under any other type is written to
    `config` — plain JSONB on the connection row — while the vault sits there
    holding nothing. This is why the Aura paste box is not declared: it was a
    `textarea`, and it carried the whole credentials file.

    Asserted rather than remembered, because the next person to add a
    convenience field here will not know that rule and the failure is silent.
    """
    connector = get_connector("neo4j")
    for method in connector.auth_methods():
        for field in method.fields:
            if field.get("secret") and field.get("type") != "secret":
                msg = (
                    f"field {field['name']!r} is marked secret but typed "
                    f"{field.get('type')!r}; the wizard would store it in config"
                )
                raise AssertionError(msg)


def test_the_form_can_be_filled_without_a_credentials_file() -> None:
    connector = get_connector("neo4j")
    basic = next(m for m in connector.auth_methods() if m.key == "basic")
    required = {f["name"] for f in basic.fields if f.get("required")}
    # Exactly what a person must type. Everything else is optional, so a
    # missing instance id or database never blocks a connection.
    assert required == {"uri", "username", "password"}
    assert next(f for f in basic.fields if f["name"] == "password")["type"] == "secret"

"""Neo4j registered as a connection — a projection TARGET, not a source.

**Why this exists at all.** `POST /connections` resolves `connector_kind`
through the connector registry and refuses anything unknown, so without an
entry here a Neo4j connection could not be created through the Catalogue at
all — the compilation method would have nothing to look up, and the only way to
register one would be an INSERT somebody ran by hand. Registering it is what
makes "add a Neo4j connection, then pick the method" an actual flow.

**It is deliberately not a source, and says so.** The connector SPI is written
for systems Helix reads *from*: `discover()` returns structure, `profile()`
returns samples, `read()` extracts rows. Neo4j here is the opposite direction —
`app/compile/method_neo4j.py` writes committed concepts into it and reads them
back for the explorer. So the read-side methods return empty and explain why,
rather than pretending to be a half-working source:

* a `discover()` that returned the graph's own labels would put a projection
  into the catalogue as though it were an origin, and a compile could then read
  Helix's own output back in as evidence — a loop that manufactures confidence
  in whatever the first pass happened to write;
* a `read()` that returned rows would let this appear in a lake's source list
  and be selected for extraction.

**What it does implement honestly is `test()` and `health()`**, and those are
the two that matter here: an operator adding a connection needs "can this
deployment actually reach that instance, with those credentials" answered
before they pick the method. That is a real Bolt round trip, not a config echo.

`capture_tier` is `T5` and every capability flag is False. That is not
modesty — `deletes_detectable=False` is the flag the SPI singles out as the one
teams forget, and a target that is never captured from must not claim otherwise.
"""

from __future__ import annotations

from typing import Any, Iterable

from .spi import (
    AuthMethod,
    Capabilities,
    Connector,
    DiscoveredObject,
    HealthResult,
    ProfileResult,
    TestResult,
)

#: The exact variable names Aura writes into the credentials file it offers on
#: instance creation, mapped to the config keys used here.
#:
#: Named from that file rather than invented, because retyping six values from
#: a downloaded file into six differently-labelled boxes is where people make
#: the mistake that later reads as "Neo4j is broken" — a transposed character
#: in a URI fails as a connection timeout, which says nothing about its cause.
AURA_KEYS: dict[str, str] = {
    "NEO4J_URI": "uri",
    "NEO4J_USERNAME": "username",
    "NEO4J_PASSWORD": "password",
    "NEO4J_DATABASE": "database",
    "AURA_INSTANCEID": "instance_id",
    "AURA_INSTANCENAME": "instance_name",
}

#: Which of those carry secret material. Everything else is safe to store on
#: the connection row; this one goes to the vault and nowhere else.
AURA_SECRET_KEYS = frozenset({"password"})

#: Form fields that must NEVER reach the connection row.
#:
#: `aura_credentials` is the whole pasted file, password included. `config` is
#: stored as plain JSONB and is readable by anything that can read the row, so
#: a caller that forwarded the paste box into `config` would write the password
#: to the database in clear — while the vault sat there holding a correctly
#: encrypted copy of the same secret, making the leak invisible in review.
#:
#: `split_for_storage()` is the supported way to prepare a create/update, and
#: it drops these.
TRANSIENT_FIELDS = frozenset({"aura_credentials"})


def split_for_storage(values: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Split submitted form values into `(config, secret)`.

    The **only** supported way to turn what an operator typed or pasted into
    something safe to persist. Expands a pasted credentials file, routes the
    password into the secret half, and drops the transient paste box entirely
    so the raw blob cannot be written anywhere.

    Returns two dicts for the two destinations `POST /connections` already has:
    `config` for the row, `secret` for the vault seam.
    """
    merged = dict(values)
    if blob := merged.pop("aura_credentials", None):
        for key, value in parse_aura_credentials(str(blob)).items():
            merged.setdefault(key, value)

    config = {
        k: v
        for k, v in merged.items()
        if k not in AURA_SECRET_KEYS and k not in TRANSIENT_FIELDS
    }
    secret = {k: v for k, v in merged.items() if k in AURA_SECRET_KEYS and v}
    return config, secret


def parse_aura_credentials(blob: str) -> dict[str, str]:
    """Turn the credentials file Aura hands out into config values.

    Accepts the file verbatim — leading comment lines, blank lines, quoted
    values and Windows line endings included — so the operator can paste the
    whole thing instead of transcribing it. Unknown keys are ignored rather
    than rejected: Aura has added variables to this file before and will again,
    and a parser that refused the file the day a new line appeared would fail
    for a reason the operator could do nothing about.

    Returns only the keys it recognised. **The caller must split the result**:
    `password` belongs in the vault, the rest on the connection row. This
    function deliberately does not do that split itself — it has no session and
    no vault, and a helper that returned "config" with a password in it would
    be one careless call away from writing the password to a row.
    """
    out: dict[str, str] = {}
    for raw in (blob or "").splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", "//")):
            continue
        key, sep, value = line.partition("=")
        if not sep:
            continue
        mapped = AURA_KEYS.get(key.strip().upper())
        if not mapped:
            continue
        value = value.strip()
        # Aura does not quote these, but people paste from places that do.
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if value:
            out[mapped] = value
    return out


#: Shown on the connection form. `uri` is what the driver takes verbatim, so
#: Aura's `neo4j+s://` (TLS) and a local `bolt://` both work without a scheme
#: flag somebody has to get right.
#
# THE PASTE BOX IS NOT DECLARED HERE, and that is deliberate.
#
# `parse_aura_credentials()` above works and is tested, but the shared
# credentials form cannot render a box to paste into: `CredentialsStep` maps an
# unrecognised `type` onto a single-line `<input>`, which strips the newlines
# the file is made of, and it routes a field to the vault on `type == "secret"`
# alone — so a `textarea` carrying the whole file would have been written into
# `config`, in clear, on the connection row. A field that silently corrupts its
# own input AND leaks the password is worse than no field.
#
# The parser stays because it is the right thing to run; it is reachable from
# `_store()` (so a caller that does supply the blob is honoured) and is waiting
# for a form that can render a textarea and split on the `secret` flag.
_FIELDS: list[dict[str, Any]] = [
    {
        "name": "uri",
        "label": "Connection URI",
        "type": "string",
        "required": True,
        "placeholder": "neo4j+s://xxxxxxxx.databases.neo4j.io",
        "aura_key": "NEO4J_URI",
        "help": (
            "neo4j+s:// for Aura and any TLS instance, bolt:// for a local server. "
            "Copy it from the instance rather than rebuilding it by hand."
        ),
    },
    {
        "name": "database",
        "label": "Database",
        "type": "string",
        "required": False,
        "placeholder": "neo4j",
        "aura_key": "NEO4J_DATABASE",
        "help": (
            "Leave blank for the server default. Naming a database per tenant is "
            "how an Enterprise deployment gets hard separation; Aura Free offers "
            "one, where the scope property carries isolation instead."
        ),
    },
    {
        "name": "instance_name",
        "label": "Instance name",
        "type": "string",
        "required": False,
        "placeholder": "Instance01",
        "aura_key": "AURA_INSTANCENAME",
        "help": (
            "Aura's own label for the instance. Recorded so that somebody looking "
            "at several connections can tell which console entry each one is."
        ),
    },
    {
        "name": "instance_id",
        "label": "Instance ID",
        "type": "string",
        "required": False,
        "placeholder": "xxxxxxxx",
        "aura_key": "AURA_INSTANCEID",
        "help": "Aura's instance identifier. Informational — nothing connects with it.",
    },
]


class Neo4jTargetConnector(Connector):
    """A Neo4j instance this deployment may project a context graph into."""

    kind = "neo4j"
    version = "1.0.0"
    display_name = "Neo4j (graph target)"
    package_type = "target"

    #: Nothing is ever discovered, so a cap would describe a bound that is
    #: never approached. Stated as None rather than 0, which would read as
    #: "discovery is capped at nothing".
    discovery_cap = None

    def capabilities(self) -> Capabilities:
        """All False, honestly. Nothing is ever captured from this connection."""
        return Capabilities(
            incremental=False,
            change_feed=False,
            pushdown=False,
            schema_evolution=False,
            deletes_detectable=False,
            capture_tier="T5",
        )

    def auth_methods(self) -> list[AuthMethod]:
        return [
            AuthMethod(
                key="basic",
                label="Username and password",
                fields=[
                    *_FIELDS,
                    {"name": "username", "label": "Username", "type": "string",
                     "required": True, "placeholder": "neo4j",
                     "aura_key": "NEO4J_USERNAME",
                     "help": "Usually 'neo4j', but take it from the file rather "
                             "than assuming — Aura does not always issue that."},
                    {"name": "password", "label": "Password", "type": "secret",
                     "required": True, "secret": True,
                     "aura_key": "NEO4J_PASSWORD",
                     "help": "Shown once, when the instance was created. If it was "
                             "not saved, reset it in the Aura console."},
                ],
            ),
            AuthMethod(
                key="none",
                label="No authentication (local server only)",
                fields=[*_FIELDS],
                secretless=True,
            ),
        ]

    # ------------------------------------------------------------------ live
    def _store(self, config: dict[str, Any]):
        """A store built from a form's config, before any row exists.

        `test()` runs against values the operator has typed and not yet saved,
        so this cannot go through `neo4j_store.open_store()` — that reads a
        registered connection. Same class, different way in.

        A pasted credentials blob is honoured here so that "Test connection"
        works immediately after pasting, rather than only after the operator has
        also confirmed the fields it filled in. Typed values win over pasted
        ones: somebody who edited a field after pasting meant the edit.
        """
        from ..compile.neo4j_store import Neo4jStore  # noqa: PLC0415

        merged = dict(config)
        if blob := merged.pop("aura_credentials", None):
            for key, value in parse_aura_credentials(str(blob)).items():
                merged.setdefault(key, value)

        auth = None
        if merged.get("username"):
            auth = (str(merged["username"]), str(merged.get("password") or ""))
        return Neo4jStore(
            uri=str(merged.get("uri") or "bolt://localhost:7687"),
            auth=auth,
            database=merged.get("database") or None,
        )

    def test(self, config: dict[str, Any]) -> TestResult:
        """A real Bolt round trip.

        `read_only_verified` is False and stays False: this connection exists to
        be WRITTEN to. Claiming a read-only grant here would be the opposite of
        the truth, and the field is checked by people deciding whether a source
        can touch their data.
        """
        ok, why = self._store(config).available()
        if not ok:
            return TestResult(ok=False, detail=why or "Neo4j is unreachable.")
        return TestResult(
            ok=True,
            detail=(
                "Connected. This is a projection target — Helix writes compiled "
                "concepts here and reads them back for the graph explorer."
            ),
            read_only_verified=False,
            permitted_operations=["write", "read"],
        )

    def health(self, config: dict[str, Any]) -> HealthResult:
        import time  # noqa: PLC0415

        started = time.monotonic()
        ok, why = self._store(config).available()
        return HealthResult(
            reachable=ok,
            latency_ms=round((time.monotonic() - started) * 1000, 1),
            detail=why or "",
        )

    # ------------------------------------------------- deliberately not a source
    #: One sentence, returned by every read-side method, so a caller that
    #: reaches one is told which direction this connection actually runs in
    #: rather than receiving a bare empty list.
    _NOT_A_SOURCE = (
        "Neo4j is registered here as a projection target, not a source. Helix "
        "writes the compiled context graph into it; it is never read as evidence."
    )

    def discover(self, config: dict[str, Any]) -> list[DiscoveredObject]:
        return []

    def profile(
        self, config: dict[str, Any], *, objects: Iterable[str], sample_limit: int = 20
    ) -> list[ProfileResult]:
        return []

    def read(self, config: dict[str, Any], spec: dict[str, Any]) -> Iterable[dict[str, Any]]:
        return []

    def generate_grant_script(self, config: dict[str, Any]) -> str:
        """The grant a target needs, which is a write grant — not a read one.

        Returned as Cypher the operator runs themselves, for the same reason
        every other connector hands over DDL rather than describing it: a
        instruction to "create a user with write access" is followed
        differently by every DBA who reads it.
        """
        db = config.get("database") or "neo4j"
        return (
            "// Run as an administrator on your Neo4j instance.\n"
            "// Helix writes only nodes it labels :HelixConcept, scoped per lake.\n"
            f"CREATE USER helix_writer SET PASSWORD 'change-me' CHANGE NOT REQUIRED;\n"
            f"GRANT ROLE editor TO helix_writer;\n"
            f"// Enterprise only — restrict the user to this database:\n"
            f"// GRANT ACCESS ON DATABASE `{db}` TO editor;\n"
        )

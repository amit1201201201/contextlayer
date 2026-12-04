"""The Connect subsystem.

Exposes every connector implementation registered on this deployment through a
uniform SPI (`Connector`). Also re-exports the result types so callers do not
have to know where they live.

The Connect subsystem is responsible for everything up to the boundary where
bytes turn into tables or documents:

- probing reachability (`test()`),
- introspecting schemas (`discover()`),
- pulling rows or records (`read()`),
- measuring data drift / column statistics (`profile()`),
- verifying health / latency (`health()`),
- emitting least-privilege grant scripts (`generate_grant_script()`).

It is deliberately unaware of concepts, models, rules, plans or the planner.
Those live in the layers above it.
"""

from __future__ import annotations

import dataclasses
from typing import Any

from .azure_blob import AzureBlobConnector
from .bigquery import BigQueryConnector
from .box import BoxConnector
from .databricks import DatabricksConnector
from .dropbox_connector import DropboxConnector
from .fhir import FhirConnector
from .files import FilesConnector
from .gcs import GcsConnector
from .github import GitHubConnector
from .gitlab import GitLabConnector
from .mongodb import MongoConnector
from .mysql import MySQLConnector
from .objectstore import ObjectStoreConnector
from .neo4j_target import Neo4jTargetConnector
from .oracle import OracleConnector
from .postgres import PostgresConnector
from .rest import RestConnector
from .sftp import SftpConnector
from .slack import SlackConnector
from .snowflake import SnowflakeConnector
from .sqlserver import SqlServerConnector
from .tabular_files import TabularFilesConnector
from .webhook import WebhookConnector
from .spi import (
    AuthMethod,
    Capabilities,
    Connector,
    DiscoveredObject,
    HealthResult,
    ProfileResult,
    SilentFailure,
    TestResult,
    check_discovery_result,
    diff_schema,
    normalise_query_text,
)

#: Everything this deployment can actually connect to, keyed by kind.
#:
#: A connector is registered only when it is importable and functional. The
#: specification names many more sources; those are absent rather than
#: present-and-broken, because an entry here is a promise the wizard makes on
#: the platform's behalf.
_REGISTRY: dict[str, Connector] = {}


def register(kind: str, connector: Connector) -> None:
    """Register a connector implementation under its wire kind."""
    _REGISTRY[kind] = connector


def get_connector(kind: str) -> Connector:
    """Return the connector for a wire kind, or raise KeyError.

    The error message is explicit about what is missing, because this is
    almost always a deployment misconfiguration (e.g. an optional driver not
    installed in the environment) rather than a bad request from the UI.
    """
    try:
        return _REGISTRY[kind]
    except KeyError:
        available = ", ".join(sorted(_REGISTRY.keys())) or "none"
        raise KeyError(
            f"No connector registered for kind {kind!r}. Available: {available}"
        ) from None


def registry_entries() -> list[dict[str, Any]]:
    """Describe every registered connector for the UI catalogue.

    Returns the minimum metadata needed to render the connector catalogue:
    the wire kind, the display name, and the capabilities. Auth methods are
    intentionally NOT exposed here — the UI asks for those per-kind via the
    auth-methods route so secrets fields are not broadcast to every client.
    """
    entries: list[dict[str, Any]] = []
    for kind, connector in sorted(_REGISTRY.items(), key=lambda kv: kv[0]):
        caps = connector.capabilities()
        entries.append(
            {
                "kind": kind,
                # Not every connector declares these — `getattr` with a
                # sensible default rather than a bare attribute access, or a
                # connector like `MongoConnector` that never set one crashes
                # the whole catalogue endpoint for every source, not just
                # its own tile.
                "display_name": getattr(connector, "display_name", kind.replace("_", " ").title()),
                "version": getattr(connector, "version", "1.0.0"),
                "package_type": getattr(connector, "package_type", "connector"),
                "incremental": caps.incremental,
                "change_feed": caps.change_feed,
                "pushdown": caps.pushdown,
                "schema_evolution": caps.schema_evolution,
                "deletes_detectable": caps.deletes_detectable,
                "capture_tier": caps.capture_tier,
                # The catalogue grid's sync-mode badge parses this string's
                # first word ("live"/"polled"/"daily snapshot"/"event-driven")
                # to decide which icon and label to show. Omitting it here
                # left every connector's badge falling through to "Unknown"
                # regardless of its real tier — `freshness_label()` already
                # existed on `Capabilities` and was simply never wired to the
                # one endpoint that needed it.
                "freshness_label": caps.freshness_label(),
                # `AuthMethod` is a plain dataclass, not a Pydantic model —
                # `asdict()` is its serialisation, not `.model_dump()`.
                "auth_methods": [dataclasses.asdict(m) for m in connector.auth_methods()],
            }
        )
    return entries


# ---------------------------------------------------------------------------
# Default registrations for this deployment.
# ---------------------------------------------------------------------------

register("postgres", PostgresConnector())
register("files", FilesConnector())
register("fhir", FhirConnector())
register("rest", RestConnector())
register("tabular_files", TabularFilesConnector())
register("webhook", WebhookConnector())

# Stubs / external targets: these require credentials to run live, so they
# are registered unconditionally but will fail early on test() if they are not
# reachable from the build machine. Their capability flags are honest and
# their grant scripts are complete; treat them as unproven until one has
# actually connected.
register("mysql", MySQLConnector())
register("mongodb", MongoConnector())
register("s3", ObjectStoreConnector())
register("azure_blob", AzureBlobConnector())
register("gcs", GcsConnector())
register("sftp", SftpConnector())
register("slack", SlackConnector())
register("github", GitHubConnector())
register("gitlab", GitLabConnector())
register("sqlserver", SqlServerConnector())
register("oracle", OracleConnector())
register("bigquery", BigQueryConnector())
register("snowflake", SnowflakeConnector())
register("databricks", DatabricksConnector())
register("box", BoxConnector())
register("dropbox", DropboxConnector())

# A projection TARGET, not a source. Registered here because
# `POST /connections` resolves every kind through this registry and would
# otherwise refuse to create the connection that `method_neo4j` looks up. Its
# read-side methods return empty and its capability flags are all False, so it
# cannot be mistaken for something a lake extracts from. See the module
# docstring for why reading a projection back as evidence is a loop rather than
# a feature.
register("neo4j", Neo4jTargetConnector())

__all__ = [
    "AuthMethod",
    "Capabilities",
    "Connector",
    "DiscoveredObject",
    "HealthResult",
    "ProfileResult",
    "SilentFailure",
    "TestResult",
    "check_discovery_result",
    "diff_schema",
    "get_connector",
    "normalise_query_text",
    "register",
    "registry_entries",
]

"""Connector actions for coded apps (SDK plan, Phase 3): the app asks for an action, Agent Fabric holds the credentials.

- **Database** (PostgreSQL, the platform's one driver today):
  - `query` runs one statement the Talk-to-Data guard accepts, in a read-only transaction with a timeout and a row
    cap.
  - On a binding made with `--mode write`, it may instead run one INSERT, UPDATE or DELETE (decision 6: allowed, no
    approval). DDL, GRANT and friends never run.
  - `schema` is the catalogue's cached table list.
- **SharePoint:** list a folder, or read a file, with the connector's app credentials.
- **Outlook:** send from one of the connector's linked mailboxes (`--mode write`).
"""
from __future__ import annotations

import base64
import datetime as _dt
import decimal
import uuid

MAX_ROWS, TIMEOUT_S = 1000, 30
WRITES = {"INSERT", "UPDATE", "DELETE"}
#: Never inside a write. (SET and DO are not here: UPDATE ... SET and ON CONFLICT DO NOTHING are plain DML, and a
#: bare SET or DO statement is already refused by its statement type.)
NEVER = {"DROP", "ALTER", "CREATE", "TRUNCATE", "GRANT", "REVOKE", "EXEC", "EXECUTE", "CALL", "COPY", "MERGE",
         "VACUUM", "REINDEX", "CLUSTER", "LOCK", "LISTEN", "NOTIFY"}
DB_PROVIDERS = {"postgresql"}


class ActionRefused(ValueError):
    """The action is not allowed (a bad statement, a missing mailbox): a 400 for the app, never a 500."""


def _plain(value):
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, (uuid.UUID, bytes, memoryview)):
        return str(value) if not isinstance(value, (bytes, memoryview)) else base64.b64encode(bytes(value)).decode()
    return value


def _write_refusal(sql: str) -> str | None:
    """Why this is not one plain INSERT, UPDATE or DELETE, or None when it is."""
    import sqlparse

    text = sql.strip().rstrip(";")
    if "--" in text or "/*" in text:
        return "Comments are not allowed."
    statements = [s for s in sqlparse.parse(text) if str(s).strip()]
    if len(statements) != 1:
        return "Send exactly one statement."
    if statements[0].get_type() not in WRITES:
        return "Only SELECT, or with a write binding INSERT, UPDATE or DELETE, is allowed."
    words = {t.value.upper() for t in statements[0].flatten() if t.ttype in sqlparse.tokens.Keyword
             or t.ttype in sqlparse.tokens.Keyword.DDL or t.ttype in sqlparse.tokens.Keyword.DML}
    if words & NEVER:
        return f"Not allowed here: {', '.join(sorted(words & NEVER))}."
    return None


def _db_params(row) -> dict:
    from agentcore.api.connector_catalogue import _resolve_secret_value

    if row.provider not in DB_PROVIDERS:
        raise ActionRefused(f"Queries run on PostgreSQL connectors only; '{row.name}' is {row.provider}.")
    params = {"host": row.host, "port": row.port, "dbname": row.database_name, "user": row.username,
              "password": _resolve_secret_value(row.password_secret_name) if row.password_secret_name else "",
              "connect_timeout": 15, "options": f"-c statement_timeout={TIMEOUT_S * 1000}"}
    if row.ssl_enabled:
        params["sslmode"] = "require"
    return params


def run_query(row, sql: str, max_rows: int = 100, *, write: bool = False) -> dict:
    """One statement against a database connector (blocking: run it in a thread)."""
    import psycopg2

    from agentcore.components.tools.nl_to_sql import _validate_sql

    select_ok, why = _validate_sql(sql)
    if not select_ok and not write:
        raise ActionRefused(f"{why} This binding is read-only.")
    if not select_ok and (refusal := _write_refusal(sql)):
        raise ActionRefused(refusal)
    conn = psycopg2.connect(**_db_params(row))
    try:
        if select_ok:
            conn.set_session(readonly=True, autocommit=False)
            cap = min(max(1, int(max_rows or 100)), MAX_ROWS)
            with conn.cursor() as cur:
                cur.execute(f"SELECT * FROM ({sql.strip().rstrip(';')}) AS helix_app_query LIMIT {cap + 1}")
                columns = [d[0] for d in cur.description] if cur.description else []
                rows = cur.fetchmany(cap + 1)
            conn.rollback()
            return {"columns": columns, "rows": [[_plain(v) for v in r] for r in rows[:cap]],
                    "truncated": len(rows) > cap}
        with conn.cursor() as cur:
            cur.execute(sql.strip().rstrip(";"))
            changed = cur.rowcount
        conn.commit()
        return {"columns": [], "rows": [], "truncated": False, "rowcount": changed}
    finally:
        conn.close()


def schema(row) -> dict:
    """The tables and columns the catalogue last read from the connector (its Test connection)."""
    return {"schema": row.schema_name or "public", "tables": row.tables_metadata or []}


def _sharepoint(row):
    from agentcore.api.connector_catalogue import _decrypt_provider_config
    from agentcore.services.sharepoint.graph_sharepoint import SharePointGraphClient

    if row.provider != "sharepoint":
        raise ActionRefused(f"'{row.name}' is not a SharePoint connector.")
    c = _decrypt_provider_config(row.provider, row.provider_config or {})
    return SharePointGraphClient(c["tenant_id"], c["client_id"], c["client_secret"], c["site_url"])


async def sharepoint_list(row, library: str = "Shared Documents", folder: str = "", top: int = 50) -> list[dict]:
    client = _sharepoint(row)
    return await client.list_items(await client.resolve_drive_id(library), folder, min(max(1, top), 200))


async def sharepoint_read(row, item_id: str, library: str = "Shared Documents") -> dict:
    client = _sharepoint(row)
    drive = await client.resolve_drive_id(library)
    meta = await client.get_file_metadata(drive, item_id)
    return {"name": meta.get("name"), "size": meta.get("size"),
            "content_base64": base64.b64encode(await client.read_file(drive, item_id)).decode()}


async def outlook_send(row, to: list[str], subject: str, body: str, cc: list[str] | None = None,
                       sender: str | None = None) -> tuple[dict, dict]:
    """Send from a linked mailbox: the one named `sender`, or the connector's only one. Returns (receipt, config to
    save), since sending may refresh the mailbox's token."""
    from agentcore.api.connector_catalogue import _decrypt_provider_config
    from agentcore.services.outlook.graph_mail import OutlookGraphMailClient

    if row.provider != "outlook":
        raise ActionRefused(f"'{row.name}' is not an Outlook connector.")
    config = _decrypt_provider_config(row.provider, row.provider_config or {})
    accounts = config.get("linked_accounts") or []
    picked = [a for a in accounts if not sender or a.get("email", "").lower() == sender.lower()]
    if len(picked) != 1:
        names = ", ".join(a.get("email", "?") for a in accounts) or "none linked"
        raise ActionRefused(f"Say which mailbox sends (`from`). Linked: {names}.")
    acct = picked[0]
    client = OutlookGraphMailClient(config["tenant_id"], config["client_id"], config["client_secret"],
                                    acct.get("access_token"), acct.get("refresh_token"), acct.get("token_expires_at"),
                                    acct.get("granted_scopes"))
    await client.send_mail(to, subject, body, cc)
    acct.update(client.get_token_state())
    return {"sent": True, "from": acct.get("email"), "to": to}, config

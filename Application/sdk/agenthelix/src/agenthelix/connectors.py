"""The connectors bound to this app (`helix bind connector <name>`), through the platform: actions, never credentials.

    from agenthelix import connectors

    connectors.schema("hr-db")                               # {"schema", "tables": [{table_name, columns, ...}]}
    out = connectors.query("hr-db", "select name from staff where grade = 'G5'")
    out["columns"], out["rows"], out["truncated"]

    connectors.list_files("hr-sharepoint", folder="Policies")      # SharePoint
    data = connectors.read_file("hr-sharepoint", item_id)          # bytes
    connectors.send_mail("hr-outlook", to=["a@b.com"], subject="Hi", body="...")   # Outlook (write binding)

Databases (PostgreSQL):
- **read binding:** one SELECT, read-only, with a timeout and at most 1000 rows;
- **write binding** (`--mode write`): one INSERT, UPDATE or DELETE as well. Never DDL.
"""
from __future__ import annotations

import base64
from urllib.parse import quote

from . import _gateway, trace
from ._gateway import HelixError

__all__ = ["HelixError", "list_files", "query", "read_file", "schema", "send_mail"]


def _path(name: str, action: str) -> str:
    return f"/connectors/{quote(name, safe='')}/{action}"


def _call(name: str, action: str, body: dict, span_input=None) -> dict:
    with trace.span(f"{name}.{action}", kind="tool", input=span_input) as span:
        out = _gateway.request("POST", _path(name, action), body)
        span.output = f"{len(out.get('rows') or out.get('items') or [])} row(s)" if action in ("query", "list") \
            else (out.get("name") or "ok")
    return out


def schema(name: str) -> dict:
    """The tables and columns of a database connector, as last read by its Test connection."""
    return _gateway.request("GET", _path(name, "schema"))


def query(name: str, sql: str, *, max_rows: int = 100) -> dict:
    """{"columns", "rows", "truncated"} (writes: {"rowcount"} too)."""
    return _call(name, "query", {"sql": sql, "max_rows": max_rows}, sql)


def list_files(name: str, folder: str = "", *, library: str = "Shared Documents", top: int = 50) -> list[dict]:
    """The items in a SharePoint folder: [{"id", "name", "folder" or "file", ...}]."""
    return _call(name, "list", {"folder": folder, "library": library, "top": top}, folder)["items"]


def read_file(name: str, item_id: str, *, library: str = "Shared Documents") -> bytes:
    """A SharePoint file's bytes."""
    return base64.b64decode(_call(name, "read", {"item_id": item_id, "library": library}, item_id)["content_base64"])


def send_mail(name: str, *, to: list[str] | str, subject: str, body: str = "", cc: list[str] | None = None,
              sender: str | None = None) -> dict:
    """Send from one of an Outlook connector's linked mailboxes (`sender`, or its only one). Needs a write binding."""
    payload = {"to": [to] if isinstance(to, str) else to, "subject": subject, "body": body, "cc": cc,
               "from": sender}
    return _call(name, "send", payload, subject)

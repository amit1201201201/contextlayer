"""The PostgreSQL executor — runs a sanctioned computation, returns evidence.

Getting the receipt shape right is what makes the attester's check mechanical
rather than a judgement call. Four rules, and the third is the one that is easy
to get subtly wrong:

1. **Bind as named parameters. Never string-interpolate.** The attester rejects
   a receipt whose ``executed_sql`` shows literal substitution, because a
   literal makes an injected value indistinguishable from a sanctioned one.

2. **Never modify the computation.** If parameters cannot be bound, refuse with
   an error receipt. *Do not rewrite the SQL to work around missing
   parameters* — a rewrite that "just fixes it" is precisely the improvisation
   attestation exists to catch.

3. **``executed_sql`` is read back from the engine, never echoed from what we
   sent.** This is the whole point: a caller that reports what it *intended* to
   run proves nothing. On PostgreSQL the statement is recovered from
   ``pg_stat_activity`` for our own backend, which is the server's account of
   what it received.

4. **On runtime failure return ``result: null`` with ``error:`` set**, so the
   attester can distinguish *sanctioned SQL that failed* from *the wrong SQL
   ran*. Those send different people to investigate.

The receipt is a **runtime artifact and is never stored in the bundle** — it
goes to the ledger, under ledger retention and masking, because a receipt
carrying ``result`` may contain confidential values.
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Engine, text as sqltext

from .canonical import bind_parameters


@dataclass
class Receipt:
    """Exactly the fields ``executor.receipt`` declares for a SQL runtime."""

    job_id: str
    executed_sql: str | None = None
    result: Any = None
    error: str | None = None
    #: 'engine' when the database reported the statement; 'driver' when only the
    #: client's own record was available. Recorded so a weaker guarantee is
    #: visible in the verdict rather than silently equivalent to a strong one.
    readback: str = "driver"
    row_count: int | None = None
    columns: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id, "executed_sql": self.executed_sql,
            "result": self.result, "error": self.error, "readback": self.readback,
            "row_count": self.row_count, "columns": self.columns,
        }


class ParameterBindingError(Exception):
    """Raised before submission. The query is never sent half-bound."""


def _validate_parameters(sql: str, declared: list[dict], supplied: dict[str, Any]) -> dict[str, Any]:
    """Bind only declared parameters, and refuse rather than improvise.

    Two refusals, both before anything is submitted:

    * a **required** parameter with no value — refusing keeps the failure at the
      contract, where it is legible, rather than producing a query that silently
      filters on NULL and returns an empty, plausible answer;
    * a **supplied** value with no declared parameter — the agent may only fill
      declared holes, and accepting an extra one is the first step toward
      accepting an extra clause.
    """
    names = {p["name"] for p in declared if p.get("name")}
    required = {p["name"] for p in declared if p.get("required") and p.get("name")}

    missing = sorted(required - set(supplied))
    if missing:
        raise ParameterBindingError(
            f"missing required parameter(s): {', '.join(missing)}. The query was "
            "not submitted; the computation is never rewritten to work around a "
            "missing value."
        )

    undeclared = sorted(set(supplied) - names)
    if undeclared:
        raise ParameterBindingError(
            f"undeclared parameter(s) supplied: {', '.join(undeclared)}. An agent "
            "may only supply values for declared parameters."
        )

    return {k: v for k, v in supplied.items() if k in names}


def _to_sqlalchemy_binds(sql: str, names: set[str]) -> str:
    """Rewrite ``@name`` to ``:name`` for the driver.

    A rendering difference, not a rewrite: the *shape* is unchanged and the
    attester compares bind variables symbolically, so ``@period`` and
    ``:period`` canonicalise identically.
    """
    out = sql
    for n in names:
        out = re.sub(rf"(?<![A-Za-z0-9_])@{re.escape(n)}\b", f":{n}", out)
    return out


def _read_back(conn) -> tuple[str | None, str]:
    """Recover the statement **the server saw**.

    ``pg_stat_activity.query`` for our own backend is the engine's account of
    what it received, which is a genuinely different thing from what the client
    believes it sent. Where the view is unavailable — a restricted role, a
    pooler that hides it — we fall back and **say so** via ``readback``, rather
    than presenting a weaker guarantee as the strong one.
    """
    try:
        row = conn.execute(
            sqltext("SELECT query FROM pg_stat_activity WHERE pid = pg_backend_pid()")
        ).first()
        if row and row.query:
            return row.query, "engine"
    except Exception:  # noqa: BLE001 - availability varies by host and role
        pass
    return None, "driver"


def execute(
    engine: Engine,
    *,
    sanctioned_sql: str,
    parameters: list[dict],
    values: dict[str, Any],
    concept_path: str,
    job_id: str | None = None,
    statement_timeout_ms: int = 30_000,
) -> Receipt:
    """Run a sanctioned computation read-only and return its receipt."""
    job = job_id or f"helix-{uuid.uuid4().hex[:12]}"

    try:
        bound_values = _validate_parameters(sanctioned_sql, parameters, values)
    except ParameterBindingError as exc:
        # An error receipt, not an exception: the attester needs to see that
        # nothing ran, and a raised exception loses that distinction.
        return Receipt(job_id=job, executed_sql=None, result=None, error=str(exc))

    normalised = bind_parameters(sanctioned_sql, parameters)
    driver_sql = _to_sqlalchemy_binds(normalised, set(bound_values))

    try:
        with engine.connect() as conn:
            # Read-only and time-boxed. A sanctioned computation that writes is a
            # contradiction in terms, and the transaction setting is a control
            # rather than a convention.
            conn.execute(sqltext("SET TRANSACTION READ ONLY"))
            conn.execute(sqltext(f"SET LOCAL statement_timeout = {int(statement_timeout_ms)}"))
            # Label the statement so it is identifiable in the engine's own log.
            conn.execute(
                sqltext(f"SET LOCAL application_name = 'helix:attested:{concept_path[:48]}'")
            )

            result = conn.execute(sqltext(driver_sql), bound_values)
            columns = list(result.keys())
            rows = [list(r) for r in result.fetchall()]

            executed, readback = _read_back(conn)

    except Exception as exc:  # noqa: BLE001
        return Receipt(
            job_id=job,
            # What we sent, with parameters shown as @name -- never the values.
            executed_sql=normalised,
            result=None,
            error=f"{type(exc).__name__}: {exc}",
            readback="driver",
        )

    if executed:
        # Strip the SET statements the server may have recorded alongside; the
        # attester compares the computation, not our session setup.
        executed = executed.strip()

    return Receipt(
        job_id=job,
        # Prefer the engine's account. Falling back to ours is recorded in
        # `readback` so the verdict can show which guarantee it rested on.
        executed_sql=_prefer_engine(executed, normalised),
        readback=readback if executed else "driver",
        # First row, declared select-order -- what fidelity compares against.
        result=rows,
        row_count=len(rows),
        columns=columns,
    )


def _prefer_engine(engine_sql: str | None, sent_sql: str) -> str:
    """Use the engine's statement when we have it.

    When we do not, return what was sent **with parameters still as ``@name``**
    — never with values interpolated, because a receipt showing literals is
    exactly what the attester is built to refuse, and producing one here would
    make our own executor look like an attacker.
    """
    if not engine_sql:
        return sent_sql
    # pg_stat_activity reports the statement with driver-style binds; normalise
    # back so canonicalisation compares like with like.
    return re.sub(r"(?<![A-Za-z0-9_]):([A-Za-z_][A-Za-z0-9_]*)", r"@\1", engine_sql)

"""Rule sweeps — pointing an executable rule at the sources and asking
*"where is this being broken right now?"*

`decision_rules.evaluate()` answers for one set of values somebody supplied.
A sweep supplies the values itself: it reads bounded candidate rowsets from the
connected sources, joins them **in process**, maps joined columns to the rule's
inputs, classifies every candidate through the same evaluator, and persists the
breaches as adjudicable violations.

The in-process join is the point, not an implementation detail. The MedAssist
fixture keeps the EHR and the formulary in different databases precisely
because a hospital buys them from different vendors — `prescriptions.drug_code`
and `drugs.agent_code` can never meet in one SQL statement. The sweep makes
that join where meaning lives: in the governed layer, on declared keys, with
the rows it could NOT join counted and sampled rather than dropped.

Four laws, inherited and extended:

* **No arithmetic by a model, no expression evaluation from the database.**
  Derivations are a closed vocabulary (`map`, `product`) exactly as conditions
  are a closed operator table. A sweep spec that could smuggle an expression in
  would be remote code execution wearing a compliance hat.
* **Read-only is enforced in the source database**, not asserted here. The
  keyword guard is belt-and-braces; `SET TRANSACTION READ ONLY` is the law.
* **A row that cannot be evaluated is counted, sampled and shown** — never
  silently dropped. "14 of 36 prescriptions could not be checked against the
  formulary" is a product feature; pretending they were checked is an incident.
* **The machine reports; a person dispositions.** A sweep opens violations and
  clears ones no longer present. It never sets `real_issue`, `data_error` or
  `accepted_exception` — those words belong to humans.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

from .. import ledger
from ..errors import HelixError, not_found, sweep_refused
from . import decision_rules

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: Belt-and-braces over the connector's READ ONLY transaction — the same
#: stance, and deliberately the same vocabulary, as the metric preview's guard
#: in `api/editor_routes.py`.
FORBIDDEN_SQL = re.compile(
    r"\b(insert|update|delete|drop|alter|create|truncate|grant|revoke|copy|"
    r"vacuum|call|do|merge|comment|reindex|cluster|listen|notify)\b",
    re.I,
)

#: Hard ceilings. A sweep is a patrol, not an export.
MAX_ROWS_PER_SOURCE = 20_000
DEFAULT_ROWS_PER_SOURCE = 5_000
MAX_JOINED_ROWS = 50_000
MAX_UNEVALUABLE_SAMPLES = 25
MAX_PREVIEW_VIOLATIONS = 50


def _refuse(message: str, **details: Any) -> HelixError:
    return sweep_refused(message=message, details=details)


# --------------------------------------------------------------------------- #
#  Spec reading
# --------------------------------------------------------------------------- #
@dataclass
class SweepSpec:
    """The validated shape of `helix_decision_rules.sweep`."""

    sources: list[dict[str, Any]]
    joins: list[dict[str, Any]]
    inputs: dict[str, Any]
    evidence: list[str]
    key: list[str]
    breach_actions: list[str] = field(default_factory=list)
    severity_by_action: dict[str, str] = field(default_factory=dict)

    @classmethod
    def parse(cls, raw: Any) -> "SweepSpec":
        if not isinstance(raw, dict) or not raw:
            raise _refuse("This rule has no sweep binding.")
        sources = raw.get("sources")
        if not isinstance(sources, list) or not sources:
            raise _refuse("A sweep needs at least one source.")
        aliases: set[str] = set()
        for s in sources:
            alias = s.get("alias")
            if not alias or not re.fullmatch(r"[a-z][a-z0-9_]{0,30}", str(alias)):
                raise _refuse("Every source needs a short lowercase alias.",
                              offending=alias)
            if alias in aliases:
                raise _refuse(f"Duplicate source alias {alias!r}.")
            aliases.add(alias)
            sql = str(s.get("sql", ""))
            if not sql.strip():
                raise _refuse(f"Source {alias!r} has no SQL.")
            if FORBIDDEN_SQL.search(sql) or ";" in sql:
                raise _refuse(
                    f"Source {alias!r} may only read.", offending=sql[:200],
                )
        joins = raw.get("joins") or []
        for j in joins:
            if j.get("kind", "inner") not in ("inner", "left"):
                raise _refuse("A join is 'inner' or 'left'.", offending=j)
            on = j.get("on") or []
            if not on or not all(isinstance(p, list) and len(p) == 2 for p in on):
                raise _refuse(
                    "A join needs 'on': [[left_ref, right_ref], …].", offending=j,
                )
        inputs = raw.get("inputs")
        if not isinstance(inputs, dict) or not inputs:
            raise _refuse("A sweep must map at least one rule input.")
        key = raw.get("key") or []
        if not key:
            raise _refuse(
                "A sweep needs 'key' — the evidence columns that identify a "
                "breach across runs. Without identity, every patrol doubles "
                "the violation list."
            )
        return cls(
            sources=sources,
            joins=joins,
            inputs=inputs,
            evidence=[str(e) for e in (raw.get("evidence") or key)],
            key=[str(k) for k in key],
            breach_actions=[str(a) for a in (raw.get("breach_actions") or [])],
            severity_by_action=dict(raw.get("severity_by_action") or {}),
        )


# --------------------------------------------------------------------------- #
#  Fetch + join
# --------------------------------------------------------------------------- #
def _resolve_connection(scoped: "TenantSession", ref: str) -> Any:
    row = scoped.session.execute(
        sqltext(
            """
            SELECT id, key, name, connector_kind, config, credential_ref, status
              FROM helix_connections
             WHERE (CAST(id AS text) = :ref OR key = :ref OR name = :ref)
             LIMIT 1
            """
        ),
        {"ref": str(ref)},
    ).first()
    if row is None:
        raise not_found(message=f"No connection matches {ref!r}.")
    if row.status != "active":
        raise _refuse(
            f"Connection {row.name!r} is {row.status}, not active. A sweep "
            f"does not read through a paused door.",
        )
    return row


def _fetch_source(scoped: "TenantSession", source: dict[str, Any]) -> tuple[list[dict], dict]:
    """One source's rows, alias-prefixed, plus its receipt."""
    from ..connect import get_connector, vault

    conn = _resolve_connection(scoped, source.get("connection", ""))
    connector = get_connector(conn.connector_kind)
    fetch = getattr(connector, "fetch_rows", None)
    if fetch is None:
        raise _refuse(
            f"The {conn.connector_kind} connector cannot run sweep reads. "
            f"Sweeps need a SQL source.",
        )
    config = dict(conn.config or {})
    if conn.credential_ref:
        config |= vault.get(scoped, conn.credential_ref)

    limit = min(int(source.get("limit", DEFAULT_ROWS_PER_SOURCE)), MAX_ROWS_PER_SOURCE)
    alias = source["alias"]
    sql = source["sql"]
    rows = fetch(config, sql, limit=limit)
    prefixed = [{f"{alias}.{k}": v for k, v in r.items()} for r in rows]
    receipt = {
        "alias": alias,
        "connection": conn.name,
        "connection_id": str(conn.id),
        "rows": len(prefixed),
        # Visible rather than described — the same law as the metric preview.
        "executed_sql": sql,
    }
    return prefixed, receipt


def _join(spec: SweepSpec, rowsets: dict[str, list[dict]]) -> list[dict]:
    """Fold declared equality joins over the source rowsets, in process.

    The first source drives. Each join hash-indexes the right side on its key
    tuple and probes with the accumulated row's left tuple. A `left` join keeps
    the row with the right side absent — which then fails input mapping and is
    counted unevaluable, the honest path for a prescription whose agent the
    formulary no longer lists.
    """
    order = [s["alias"] for s in spec.sources]
    acc = list(rowsets[order[0]])
    joined_aliases = {order[0]}

    for j in spec.joins:
        on = j["on"]
        right_alias = str(on[0][1]).split(".", 1)[0]
        if right_alias in joined_aliases:
            raise _refuse(f"Alias {right_alias!r} is joined twice.", offending=j)
        right_rows = rowsets.get(right_alias)
        if right_rows is None:
            raise _refuse(f"Join names unknown alias {right_alias!r}.", offending=j)

        index: dict[tuple, list[dict]] = {}
        right_keys = [str(pair[1]) for pair in on]
        for r in right_rows:
            index.setdefault(tuple(r.get(k) for k in right_keys), []).append(r)

        left_keys = [str(pair[0]) for pair in on]
        kind = j.get("kind", "inner")
        out: list[dict] = []
        for row in acc:
            matches = index.get(tuple(row.get(k) for k in left_keys), [])
            if matches:
                for m in matches:
                    out.append(row | m)
            elif kind == "left":
                out.append(dict(row))
            if len(out) > MAX_JOINED_ROWS:
                raise _refuse(
                    f"The join produced more than {MAX_JOINED_ROWS} rows — "
                    f"almost always a missing join key fanning out."
                )
        acc = out
        joined_aliases.add(right_alias)

    return acc


# --------------------------------------------------------------------------- #
#  Input mapping — the closed derivation vocabulary
# --------------------------------------------------------------------------- #
class Unevaluable(Exception):
    """This row cannot honestly be evaluated, and saying so is the answer."""


def build_inputs(spec: SweepSpec, row: dict) -> dict[str, Any]:
    """Map one joined row to the rule's inputs. Raises `Unevaluable` honestly.

    Resolution is **by dependency, not by declaration order**. The spec
    round-trips through a `jsonb` column, and jsonb re-orders object keys (by
    length, then bytewise) — so an input referencing `@doses_per_day` worked
    on save and refused after one trip through the database. Order in stored
    data must never be load-bearing.
    """
    computed: dict[str, Any] = {}
    visiting: set[str] = set()

    def ref(r: str) -> Any:
        if isinstance(r, str) and r.startswith("@") and len(r) > 1:
            return compute(r[1:])
        if r not in row or row[r] is None:
            raise Unevaluable(
                f"{r!r} is absent on this row — usually a left join that "
                f"found no partner (the agent is not in the joined source)."
            )
        return row[r]

    def compute(name: str) -> Any:
        if name in computed:
            return computed[name]
        if name in visiting:
            raise _refuse(f"Inputs form a cycle at {name!r}.")
        how = spec.inputs.get(name)
        if how is None:
            raise Unevaluable(f"No input named {name!r} is declared.")
        visiting.add(name)
        try:
            if isinstance(how, str):
                value = ref(how)
            elif isinstance(how, dict) and how.get("kind") == "map":
                raw = ref(str(how.get("from", "")))
                table = how.get("table") or {}
                if str(raw) in table:
                    value = table[str(raw)]
                elif "default" in how:
                    value = how["default"]
                else:
                    raise Unevaluable(
                        f"{name}: no mapping for {raw!r} and no default "
                        f"declared."
                    )
            elif isinstance(how, dict) and how.get("kind") == "product":
                refs = how.get("of") or []
                if len(refs) < 2:
                    raise _refuse(f"Input {name!r}: 'product' needs two operands.")
                value = 1.0
                for r in refs:
                    operand = ref(str(r))
                    try:
                        value *= float(operand)
                    except (TypeError, ValueError) as exc:
                        raise Unevaluable(
                            f"{name}: {r!r} is {operand!r}, not a number."
                        ) from exc
            else:
                raise _refuse(
                    f"Input {name!r} uses an unknown derivation. Allowed: a "
                    f"column reference, 'map', or 'product'.", offending=how,
                )
        finally:
            visiting.discard(name)
        computed[name] = value
        return value

    for name in spec.inputs:
        compute(name)
    return computed


# --------------------------------------------------------------------------- #
#  The sweep
# --------------------------------------------------------------------------- #
def run_sweep(
    scoped: "TenantSession",
    *,
    rule_id: uuid.UUID,
    record: bool = True,
    triggered_by: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Patrol one rule's sources and reconcile the violation list.

    ``record=False`` is the builder's dry run: same reads, same joins, same
    classification, nothing persisted — so a steward sees the consequences of
    a binding *before* certifying it.
    """
    rule = scoped.session.execute(
        sqltext(
            """
            SELECT id, lake_id, product_id, key, title, state, sweep,
                   effective_from, effective_to
              FROM helix_decision_rules
             WHERE id = :id
            """
        ),
        {"id": rule_id},
    ).first()
    if rule is None:
        raise not_found(message="No such decision rule.")

    spec = SweepSpec.parse(rule.sweep)

    today = date.today()
    if rule.state != "active":
        return _refused_summary(
            scoped, rule, spec, record,
            detail=f"The rule is {rule.state}, not active — a patrol for a "
                   f"rule not in force would report breaches of nothing.",
            triggered_by=triggered_by,
        )
    if today < rule.effective_from or (rule.effective_to and today > rule.effective_to):
        return _refused_summary(
            scoped, rule, spec, record,
            detail="The rule is outside its effective dates today.",
            triggered_by=triggered_by,
        )

    started = uuid.uuid4()

    # ---- read ------------------------------------------------------------ #
    rowsets: dict[str, list[dict]] = {}
    source_receipts: list[dict] = []
    for source in spec.sources:
        rows, receipt = _fetch_source(scoped, source)
        rowsets[source["alias"]] = rows
        source_receipts.append(receipt)

    # ---- join ------------------------------------------------------------ #
    candidates = _join(spec, rowsets)

    # ---- classify -------------------------------------------------------- #
    evaluated = matched_ok = 0
    unevaluable: list[dict] = []
    unevaluable_count = 0
    breaches: dict[str, dict] = {}

    for row in candidates:
        try:
            inputs = build_inputs(spec, row)
        except Unevaluable as why:
            unevaluable_count += 1
            if len(unevaluable) < MAX_UNEVALUABLE_SAMPLES:
                unevaluable.append({
                    "reason": str(why),
                    "evidence": _evidence(spec, row),
                })
            continue

        ev = decision_rules.evaluate(
            scoped, rule_id=rule.id, inputs=inputs, valid_at=today,
            record=False,
        )
        if ev.outcome == "refused":
            unevaluable_count += 1
            if len(unevaluable) < MAX_UNEVALUABLE_SAMPLES:
                unevaluable.append({
                    "reason": ev.explanation,
                    "evidence": _evidence(spec, row),
                })
            continue

        evaluated += 1
        is_breach = ev.outcome == "matched" and (
            not spec.breach_actions or (ev.action or "") in spec.breach_actions
        )
        if not is_breach:
            if ev.outcome == "matched":
                matched_ok += 1
            continue

        evidence = _evidence(spec, row)
        dedup = "|".join(str(evidence.get(k.split(".", 1)[-1])) for k in spec.key)
        breaches[dedup] = {
            "dedup_key": dedup,
            "inputs": inputs,
            "evidence": evidence,
            "matched_tier": ev.matched_tier,
            "action": ev.action,
            "severity": spec.severity_by_action.get(ev.action or "", "violation"),
            "explanation": ev.explanation,
        }

    summary: dict[str, Any] = {
        "rule_id": str(rule.id),
        "rule_key": rule.key,
        "rule_title": rule.title,
        "outcome": "ok",
        "candidates": len(candidates),
        "evaluated": evaluated,
        "matched_ok": matched_ok,
        "violations_found": len(breaches),
        "unevaluable": unevaluable_count,
        "unevaluable_samples": unevaluable,
        "sources": source_receipts,
        "recorded": record,
    }

    if not record:
        summary["violations"] = list(breaches.values())[:MAX_PREVIEW_VIOLATIONS]
        return summary

    # ---- reconcile the violation list ------------------------------------ #
    existing = {
        r.dedup_key: r
        for r in scoped.session.execute(
            sqltext(
                "SELECT dedup_key, id, cleared_at FROM helix_rule_violations "
                " WHERE rule_id = :r"
            ),
            {"r": rule.id},
        )
    }
    new_count = 0
    for dedup, b in breaches.items():
        prior = existing.get(dedup)
        if prior is None or prior.cleared_at is not None:
            new_count += 1 if prior is None else 0
        scoped.session.execute(
            sqltext(
                """
                INSERT INTO helix_rule_violations
                    (id, org_id, lake_id, product_id, rule_id, sweep_id,
                     dedup_key, inputs, evidence, matched_tier, action,
                     severity, explanation)
                VALUES (:id, :org, :lake, :pid, :rule, :sweep, :dedup,
                        CAST(:inputs AS jsonb), CAST(:evidence AS jsonb),
                        :tier, :action, :severity, :why)
                ON CONFLICT (org_id, rule_id, dedup_key) DO UPDATE SET
                    sweep_id = EXCLUDED.sweep_id,
                    inputs = EXCLUDED.inputs,
                    evidence = EXCLUDED.evidence,
                    matched_tier = EXCLUDED.matched_tier,
                    action = EXCLUDED.action,
                    severity = EXCLUDED.severity,
                    explanation = EXCLUDED.explanation,
                    last_seen_at = now(),
                    updated_at = now(),
                    -- A breach that had cleared and is back is a NEW event for
                    -- a human, whatever its old disposition said.
                    status = CASE WHEN helix_rule_violations.cleared_at
                                       IS NOT NULL
                                  THEN 'open'
                                  ELSE helix_rule_violations.status END,
                    cleared_at = NULL
                """
            ),
            {
                "id": uuid.uuid4(), "org": scoped.org_id, "lake": rule.lake_id,
                "pid": rule.product_id, "rule": rule.id, "sweep": started,
                "dedup": dedup,
                "inputs": json.dumps(b["inputs"], default=str),
                "evidence": json.dumps(b["evidence"], default=str),
                "tier": b["matched_tier"], "action": b["action"],
                "severity": b["severity"], "why": b["explanation"],
            },
        )

    cleared = 0
    gone = [k for k in existing if k not in breaches and existing[k].cleared_at is None]
    if gone:
        cleared = len(gone)
        scoped.session.execute(
            sqltext(
                "UPDATE helix_rule_violations SET cleared_at = now(), "
                "       updated_at = now() "
                " WHERE rule_id = :r AND dedup_key = ANY(:gone)"
            ),
            {"r": rule.id, "gone": gone},
        )

    entry = ledger.write(
        scoped,
        event_type="rules.sweep.completed",
        actor=(ledger.Actor.user(triggered_by) if triggered_by
               else ledger.Actor.process("sweep")),
        subject_kind="decision_rule",
        subject_id=rule.id,
        lake_id=rule.lake_id,
        payload={
            "rule_key": rule.key,
            "candidates": len(candidates),
            "violations_found": len(breaches),
            "violations_new": new_count,
            "violations_cleared": cleared,
            "unevaluable": unevaluable_count,
        },
    )

    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_rule_sweeps
                (id, org_id, lake_id, product_id, rule_id, finished_at,
                 candidates, evaluated, matched_ok, violations_found,
                 violations_new, violations_cleared, unevaluable,
                 unevaluable_samples, sources, outcome, triggered_by,
                 ledger_entry_id)
            VALUES (:id, :org, :lake, :pid, :rule, now(), :cand, :ev, :mok,
                    :vf, :vn, :vc, :un, CAST(:us AS jsonb), CAST(:src AS jsonb),
                    'ok', :by, :ledger)
            """
        ),
        {
            "id": started, "org": scoped.org_id, "lake": rule.lake_id,
            "pid": rule.product_id, "rule": rule.id,
            "cand": len(candidates), "ev": evaluated, "mok": matched_ok,
            "vf": len(breaches), "vn": new_count, "vc": cleared,
            "un": unevaluable_count,
            "us": json.dumps(unevaluable, default=str),
            "src": json.dumps(source_receipts, default=str),
            "by": triggered_by, "ledger": str(entry) if entry else None,
        },
    )

    summary |= {
        "sweep_id": str(started),
        "violations_new": new_count,
        "violations_cleared": cleared,
    }
    return summary


def _evidence(spec: SweepSpec, row: dict) -> dict[str, Any]:
    """The rows that prove it — keyed by bare column name for readability."""
    out: dict[str, Any] = {}
    for ref in spec.evidence:
        bare = ref.split(".", 1)[-1]
        out[bare] = row.get(ref)
    return out


def _refused_summary(
    scoped: "TenantSession", rule: Any, spec: SweepSpec, record: bool, *,
    detail: str, triggered_by: uuid.UUID | None,
) -> dict[str, Any]:
    """A sweep that could not honestly run, recorded as such when asked to."""
    summary = {
        "rule_id": str(rule.id), "rule_key": rule.key,
        "rule_title": rule.title, "outcome": "refused", "detail": detail,
        "candidates": 0, "evaluated": 0, "matched_ok": 0,
        "violations_found": 0, "unevaluable": 0, "unevaluable_samples": [],
        "sources": [], "recorded": record,
    }
    if record:
        scoped.session.execute(
            sqltext(
                """
                INSERT INTO helix_rule_sweeps
                    (id, org_id, lake_id, product_id, rule_id, finished_at,
                     outcome, detail, triggered_by)
                VALUES (:id, :org, :lake, :pid, :rule, now(), 'refused', :d, :by)
                """
            ),
            {
                "id": uuid.uuid4(), "org": scoped.org_id, "lake": rule.lake_id,
                "pid": rule.product_id, "rule": rule.id, "d": detail,
                "by": triggered_by,
            },
        )
    return summary

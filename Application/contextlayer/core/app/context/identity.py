"""Who is asking — in the vocabulary the POLICIES use.

There are two identity vocabularies in this product and they never meet:

    Platform RBAC   super_admin, department_admin, developer, consumer
                    who may CONFIGURE Helix and Agent Fabric

    Context RBAC    associate, manager, partner, chairperson
                    what the person ASKING is

`platform_role` is carried here for the ledger and is NEVER matched on — a
policy compares against `role`, and `role` comes only from the organisation's
own people data. A mapping between the two would be a fiction, and this is the
worst place in the product to invent one: the invention decides who sees a
salary.

WHY STEPS, AND NOT ONE QUERY
----------------------------
Real answers span sources. On this deployment:

    hr_core.employees.work_email          the address the session signed in with
    hr_core.job_assignments.grade         'G4'
    hr_payroll.pay_grades.grade_label     'Associate'

Two databases. No single statement reaches both — and the policy says
"Associate" while the assignment says "G4" — so the lookup is a short pipeline,
each step running against the connection behind its own concept and threading
its values into the next.

That the last hop is a join the SEMANTIC MODEL ALREADY KNOWS ABOUT is the point:
the identity lookup walks the same cross-source path every governed answer
walks, rather than a private one that could quietly disagree with it.

CONFIGURED, NEVER SNIFFED
-------------------------
Which table holds people, which column their address, how a grade becomes a
role — these differ per organisation. Absent an `identity_binding` this resolves
the platform identity ONLY and says so, and every role-conditioned policy simply
does not fire. That grants nothing: authority to read still comes from the grant
and from `pep`. The failure mode is a policy not applying, which is visible in
`considered`, rather than one applying to the wrong person, which is not.
"""
from __future__ import annotations

import logging
import re
import uuid
from typing import Any

from sqlalchemy import text as sqltext

log = logging.getLogger(__name__)

#: A step's SQL is admin-authored and runs read-only, but the VALUES come from
#: the request and reach it only as bound parameters — never as text.
_PARAM = re.compile(r":([a-z_][a-z0-9_]*)")

#: The shape of `helix_context_products.concept_selector -> identity_binding`.
EXAMPLE_BINDING: dict[str, Any] = {
    "steps": [
        {
            "concept": "employees",
            "sql": (
                "SELECT ja.grade AS grade, e.dept_code AS department, "
                "       e.location_code AS geography, "
                "       e.employee_no AS employee_id "
                "  FROM public.employees e "
                "  LEFT JOIN public.job_assignments ja "
                "         ON ja.employee_no = e.employee_no "
                " WHERE lower(e.work_email) = lower(:email)"
            ),
        },
        {
            "concept": "pay_grades",
            "sql": (
                "SELECT grade_label AS role FROM public.pay_grades "
                " WHERE grade_code = :grade"
            ),
        },
    ]
}


def binding_for(scoped, product_id: uuid.UUID) -> dict[str, Any] | None:
    """Read off the product's own settings.

    Kept in `concept_selector` rather than a new column: one optional JSON
    object per feature is how a table grows a field a quarter. Namespaced under
    `identity_binding` so it cannot collide with the selector's own keys.
    """
    row = scoped.session.execute(
        sqltext("SELECT concept_selector FROM helix_context_products WHERE id = :p"),
        {"p": product_id},
    ).mappings().first()
    selector = (row or {}).get("concept_selector") or {}
    binding = selector.get("identity_binding") if isinstance(selector, dict) else None
    return binding if isinstance(binding, dict) and binding.get("steps") else None


def resolve(
    scoped,
    *,
    product_id: uuid.UUID | None,
    lake_id: uuid.UUID,
    principal_role: str | None = None,
    email: str | None = None,
    user_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """The actor, as the policies would describe them."""
    actor: dict[str, Any] = {
        "user_id": str(user_id) if user_id else None,
        "email": email,
        #: For the ledger. NEVER matched on — see the module docstring.
        "platform_role": principal_role or "",
        #: Empty until the lookup succeeds. A policy conditioned on `role`
        #: compares against this, so empty means "does not fire" rather than
        #: "matches everything".
        "role": "",
        "identity_resolved": False,
    }
    if not product_id or not email:
        actor["identity_note"] = (
            "No signed-in address, so no domain role. Role-conditioned "
            "policies will not fire."
        )
        return actor

    binding = binding_for(scoped, product_id)
    if not binding:
        actor["identity_note"] = (
            "This product has no identity_binding, so Helix cannot say what "
            "grade the person asking holds. Role-conditioned policies will not "
            "fire. Configure it in Settings to enable them."
        )
        return actor

    try:
        found = _walk(scoped, lake_id=lake_id, product_id=product_id,
                      binding=binding, email=email)
    except Exception as exc:  # noqa: BLE001
        # NAMED, NEVER SWALLOWED. A failed lookup that quietly returned "no
        # role" is a control that stopped working and told nobody.
        log.warning("identity: lookup failed for %s: %s", email, exc)
        actor["identity_note"] = f"Identity lookup failed: {exc}"
        return actor

    if not found or not found.get("role"):
        actor.update({k: v for k, v in (found or {}).items() if k != "role"})
        actor["identity_note"] = (
            f"{email} resolved no role in this product's people data."
        )
        return actor

    actor.update(found)
    actor["role"] = str(found["role"]).strip().lower()
    actor["identity_resolved"] = True
    return actor


def _connection_for(scoped, *, lake_id: uuid.UUID, product_id: uuid.UUID,
                    concept: str):
    """The connection behind a concept, via the provenance every query uses.

    Read from `frontmatter.physical_source`, the same place
    `gateway.dataquery._resource` reads it. Two ways to find one table is two
    ways to disagree about which table it is, and the one nobody is watching
    would be the wrong one.
    """
    row = scoped.session.execute(
        sqltext(
            """
            SELECT c.frontmatter
              FROM helix_concepts c
             WHERE c.lake_id = :lake
               AND (c.product_id IS NULL OR c.product_id = :pid)
               AND c.recorded_to IS NULL
               AND c.lifecycle <> 'retired'
               AND lower(c.title) = lower(:name)
             LIMIT 1
            """
        ),
        {"lake": lake_id, "pid": product_id, "name": concept},
    ).mappings().first()
    if row is None:
        return None
    physical = (row["frontmatter"] or {}).get("physical_source") or {}
    connection_id = physical.get("connection_id")
    if not connection_id:
        return None
    return scoped.session.execute(
        sqltext(
            "SELECT connector_kind, config, credential_ref "
            "  FROM helix_connections WHERE id = :c"
        ),
        {"c": connection_id},
    ).mappings().first()


def _walk(scoped, *, lake_id: uuid.UUID, product_id: uuid.UUID,
          binding: dict[str, Any], email: str) -> dict[str, Any]:
    """Run the steps in order, threading each one's values into the next."""
    from ..connect import get_connector, vault

    values: dict[str, Any] = {"email": email}
    for index, step in enumerate(binding.get("steps") or []):
        concept = str(step.get("concept") or "").strip()
        statement = str(step.get("sql") or "").strip()
        if not concept or not statement:
            continue

        conn = _connection_for(scoped, lake_id=lake_id, product_id=product_id,
                               concept=concept)
        if conn is None:
            # A LATER STEP MAY BE OPTIONAL. Failing the whole walk here would
            # turn one unreachable lookup table into "this person has no role",
            # which is a different and much larger claim.
            log.info("identity: step %s names concept %r with no source",
                     index, concept)
            continue

        cfg = dict(conn["config"] or {})
        if conn["credential_ref"]:
            cfg.update(vault.get(scoped, conn["credential_ref"]))

        wanted = set(_PARAM.findall(statement))
        missing = wanted - set(values)
        if missing:
            # A step whose inputs no earlier step produced is skipped, not
            # guessed at: binding NULL into `grade_code = :grade` matches
            # nothing and would read as "no such person".
            log.info("identity: step %s needs %s, which no earlier step produced",
                     index, sorted(missing))
            continue

        rows = get_connector(str(conn["connector_kind"])).fetch_rows(
            cfg, statement, limit=2,
            params={k: values[k] for k in wanted},
        ) or []
        if not rows:
            continue
        if len(rows) > 1:
            # AMBIGUOUS IS NOT RESOLVED. Two people on one address means the
            # product cannot say which is asking, and taking the first would
            # settle an access question by row order.
            log.warning("identity: %s matched %s rows at step %s",
                        email, len(rows), index)
            return {}
        values.update({k: v for k, v in rows[0].items() if v is not None})

    return {k: v for k, v in values.items() if k != "email"}

"""
`_schema/` — per-type JSON Schema, emitted into an exported bundle.

Plain OKF says a `type` may be any string and a consumer MUST tolerate unknown
ones. That is right for interoperability and useless for a team trying to keep
its own bundle tidy: nothing stops one author writing `Metric` and another
`metric`, or a Metric shipping without the unit that makes it comparable.

The **okf-schema** project (MIT) solves this by putting a JSON Schema per type
in a `_schema/` directory inside the bundle, discovered by the `type` field. We
adopt the convention, because it is the missing half — and because a bundle
carrying its own contracts can be checked by anyone, with their tooling, without
our platform.

**We are the natural producer of these.** The schemas are not hand-written: they
are generated from the node-type registry and the SHACL shapes that already
govern every concept on the way in. So the exported `_schema/` is not a
description of what we hope the bundle contains — it is the same constraint the
editor enforced, serialised.

Two deliberate choices where we differ from okf-schema:

**`additionalProperties: true`, always.** okf-schema is explicit that it is
opinionated and knowingly stricter than OKF permits. We are not: SPEC §4.1 says
producers MAY include any additional keys and consumers MUST NOT reject
documents with unrecognised fields, so a schema of ours that forbade them would
make our own exports non-conformant.

**`type` is `const`, never `enum` across all types.** Each schema pins its own
type value. A single schema enumerating every known type would make a bundle
carrying one new type fail wholesale, which is the exact failure §4.1 forbids.
"""

from __future__ import annotations

import json
import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

from . import shapes_bridge

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: Frontmatter every concept may carry, from SPEC §4.1 and §5. Shared by every
#: generated schema so a type-specific file only has to describe what is
#: special about that type.
_COMMON: dict[str, Any] = {
    "title": {"type": "string", "description": "Human-readable display name (§4.1)."},
    "description": {"type": "string",
                    "description": "One-sentence summary, used by index generators "
                                   "and search snippets (§4.1)."},
    "resource": {"type": "string",
                 "description": "URI identifying the underlying asset. Absent for "
                                "abstract concepts (§4.1)."},
    "tags": {"type": "array", "items": {"type": "string"},
             "description": "Cross-cutting categorisation (§4.1)."},
    "status": {"type": "string", "enum": ["draft", "stable", "deprecated"],
               "description": "Lifecycle. Absent means stable (§5.4)."},
    "stale_after": {"type": "string", "format": "date",
                    "description": "Absolute date; stale on or after it (§5.5)."},
    "generated": {
        "type": "object",
        "description": "How the current content was produced (§5.2).",
        "properties": {
            "by": {"type": "string",
                   "description": "Actor: <producer>/<version>, human:<id>, or "
                                  "process:<id> (§7)."},
            "at": {"type": "string", "format": "date-time"},
        },
        "required": ["by"],
        "additionalProperties": True,
    },
    "verified": {
        "description": "Verification events. A bare mapping MUST be read as a "
                       "one-element list (§5.2).",
        "oneOf": [
            {"type": "object"},
            {"type": "array", "items": {"type": "object"}},
        ],
    },
    "sources": {
        "type": "array",
        "description": "Materials this concept derives from (§5.1).",
        "items": {
            "type": "object",
            "properties": {
                "resource": {"type": "string",
                             "description": "A followable artifact OR a scope "
                                            "descriptor the consumer cannot follow."},
                "id": {"type": "string",
                       "description": "Stable key for per-claim footnote "
                                      "attribution. Keyed, never positional."},
                "title": {"type": "string"},
                "author": {"type": "string", "description": "Authority signal (§7)."},
                "usage_count": {"type": "integer",
                                "description": "Adoption and liveness. Read as trend, "
                                               "not as a score."},
                "last_modified": {"type": "string", "format": "date"},
            },
            "required": ["resource"],
            "additionalProperties": True,
        },
    },
    "usage_window": {
        "type": "object",
        "description": "Frames every usage_count with a date range (§5.1).",
        "properties": {"from": {"type": "string", "format": "date"},
                       "to": {"type": "string", "format": "date"}},
        "additionalProperties": True,
    },
    "not": {
        "type": "array",
        "description": "Anti-definitions: what this concept is NOT, why, and what "
                       "to use instead. Retrieved with the concept and rendered "
                       "above the definition.",
        "items": {
            "type": "object",
            "properties": {"term": {"type": "string"}, "why": {"type": "string"},
                           "instead": {"type": "string"}},
            "required": ["term"],
            "additionalProperties": True,
        },
    },
}

#: The §10 contract, added only to the Attested Computation schema. `runtime` is
#: required there and meaningless elsewhere, so it lives on one schema rather
#: than being an optional key on all of them.
_COMPUTATION: dict[str, Any] = {
    "runtime": {"type": "string",
                "description": "REQUIRED for this type. Says how to run the "
                               "computation and therefore what `parameters` mean "
                               "(§10.2)."},
    "parameters": {
        "type": "array",
        "description": "The typed, named holes an agent may fill. It may supply "
                       "VALUES only; it MUST NOT author or edit the computation.",
        "items": {
            "type": "object",
            "properties": {"name": {"type": "string"}, "type": {"type": "string"},
                           "required": {"type": "boolean"}},
            "required": ["name"],
            "additionalProperties": True,
        },
    },
    "computation": {"type": "string",
                    "description": "Path to a file holding the computation, used "
                                   "INSTEAD of an inline body fence. Never both."},
    "executor": {
        "type": "object",
        "properties": {
            "resource": {"type": "string"},
            "receipt": {"type": "array", "items": {"type": "string"},
                        "description": "Fields a run must return — the evidence the "
                                       "attester inspects."},
        },
        "additionalProperties": True,
    },
    "attester": {
        "type": "object",
        "description": "Deterministic check. No LLM. Runs consumer-side.",
        "properties": {"resource": {"type": "string"}},
        "additionalProperties": True,
    },
}


def slug(node_type: str) -> str:
    """`Attested Computation` -> `attested-computation`, the file stem."""
    return node_type.strip().lower().replace(" ", "-").replace("_", "-")


def schema_for(
    node_type: str,
    *,
    description: str | None = None,
    shape: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """A JSON Schema for one node type, from the registry and its SHACL shape."""
    properties: dict[str, Any] = {
        # `const`, so this file describes THIS type. An enum across all known
        # types would fail a whole bundle for carrying one new one.
        "type": {"type": "string", "const": node_type,
                 "description": "OKF concept type (§4.1)."},
        **_COMMON,
    }
    if node_type == "Attested Computation":
        properties.update(_COMPUTATION)

    required = ["type"]  # §11.2, and nothing more by default
    for rule in shape or []:
        prop = rule.get("path")
        if not prop:
            continue
        if prop not in properties:
            properties[prop] = {"description": rule.get("message", "")}
        if rule.get("min_length"):
            properties[prop] = {**properties[prop], "type": "string",
                                "minLength": rule["min_length"]}
        # Only a Violation becomes `required`. A Warning lowers a scorecard and
        # a schema has no way to say "lowers a scorecard" — promoting one to
        # required would turn advice into a hard failure for every external
        # tool reading this file.
        if rule.get("severity") == "Violation" and prop not in required:
            required.append(prop)

    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": f"./_schema/{slug(node_type)}.schema.json",
        "title": f"OKF {node_type} concept",
        "description": (description
                        or f"Frontmatter contract for a {node_type} concept, "
                           f"generated from the platform's node-type registry."),
        "type": "object",
        # SPEC §4.1: producers MAY include any additional keys and consumers
        # MUST NOT reject unrecognised fields. A schema of ours that closed this
        # would make our own exports non-conformant.
        "additionalProperties": True,
        "properties": properties,
        "required": required,
    }


def generate(scoped: "TenantSession") -> dict[str, str]:
    """Every registered node type as `_schema/<slug>.schema.json`.

    Returns filename to JSON text, so a caller can write them into a bundle or
    serve them without this module knowing about either.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT DISTINCT key, description
              FROM helix_node_type_registry
             WHERE org_id = :org
             ORDER BY key
            """
        ),
        {"org": scoped.org_id},
    ).all()

    out: dict[str, str] = {}
    for row in rows:
        doc = schema_for(row.key, description=row.description,
                         shape=shapes_bridge.shape_for(row.key))
        out[f"{slug(row.key)}.schema.json"] = json.dumps(doc, indent=2) + "\n"

    # An index so a human opening `_schema/` sees what is there, and so a tool
    # can enumerate the contracts without guessing filenames from type strings.
    out["index.json"] = json.dumps({
        "okf_version": "0.2",
        "generated_by": "helix",
        "note": (
            "One schema per node type, discovered by a concept's `type` field. "
            "Every schema allows additional properties: OKF §4.1 requires it, "
            "and a closed schema would make these exports non-conformant."
        ),
        "types": {r.key: f"{slug(r.key)}.schema.json" for r in rows},
    }, indent=2) + "\n"
    return out

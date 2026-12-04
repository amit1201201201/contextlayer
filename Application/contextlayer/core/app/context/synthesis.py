"""The Context Synthesis Agent — the bridge between a document and the model.

Nine readers return findings that name things in the DOCUMENT'S words. A lexical
matcher then binds every mention that equals a concept title or alias. What is
left over is the interesting part: `compensation information` where the model
says `Compensation`, `salary` where it says `Pay Grade`, `rating` where it says
`Performance Review`.

Those are the bindings a keyword scan cannot make and a model makes easily, and
until they exist the instruction they belong to sits in the registry, approved,
matching nothing at runtime.

THE ONE RULE, AGAIN
-------------------
    The model may only ADD bindings. It can never remove one.

Identical to the rule in `understand`, and for the same reason. What the model
returns is UNIONED with what the lexical matcher found, never substituted for
it, so the failure modes stay asymmetric on purpose:

  * a binding it invents  -> a policy is consulted that need not have been. It
    shows in the registry as a binding a reviewer can strike out before
    approving, and the worst case is a refusal somebody can appeal.

  * a binding it misses   -> the lexical findings are untouched, and the mention
    is reported unbound with a control the reviewer can use to bind it by hand.

The mirror design — letting a model DROP a binding — turns a miss into a control
that silently never fires, which is indistinguishable from permission.

NAMES IN, IDS OUT
-----------------
The model returns concept NAMES. Every one is checked against the real rows
before it becomes a binding: a name that is not in the vocabulary resolves to
nothing and is logged, never matched to the closest thing. Approximately right
is the wrong target when the result decides which access policy is consulted.
"""
from __future__ import annotations

import logging
from typing import Any, Callable

from . import prompt_library
from .artifacts import Artifact, Binding

log = logging.getLogger(__name__)

#: Mentions sent in one call. The whole point is cross-mention context — the
#: model reads "salary" beside the finding it came from — so these go together
#: rather than one per call, and the cap keeps the reply inside the budget.
BATCH = 24

#: Below this the binding is not applied. A reviewer can bind an unbound
#: mention in one click; an over-confident wrong binding is one they have to
#: notice first.
FLOOR = 0.5


def _unbound_mentions(artifacts: list[Artifact]) -> list[dict[str, Any]]:
    """Every mention the lexical pass could not resolve, with its context."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for art in artifacts:
        for b in art.unbound:
            mention = b.mention.strip()
            key = mention.lower()
            if not mention or key in seen:
                continue
            seen.add(key)
            out.append({
                "mention": mention,
                "role": b.role,
                "from_finding": art.statement[:180],
                "kind": art.kind,
            })
    return out


def _render(mentions: list[dict[str, Any]]) -> str:
    return "\n".join(
        f'  - "{m["mention"]}"  (as {m["role"]}, from a {m["kind"]}: '
        f'"{m["from_finding"]}")'
        for m in mentions
    )


def _parse(raw: Any) -> list[dict[str, Any]]:
    # Shared extractor -- see `model/jsonish`.
    from ..model.jsonish import parse_object  # noqa: PLC0415

    parsed = parse_object(raw, require=lambda o: "bindings" in o) or parse_object(raw)
    if parsed is None:
        return []
    found = parsed.get("bindings")
    return [b for b in found if isinstance(b, dict)] if isinstance(found, list) else []


def link(
    complete: Callable[[str], Any],
    artifacts: list[Artifact],
    *,
    vocabulary: list[tuple[str, Any]],
    narrate: Callable[[str, dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Propose bindings for what the lexical pass could not resolve.

    Mutates `artifacts` in place, adding bindings only. Never raises: a failure
    here leaves the lexical bindings exactly as they were, which is a smaller
    registry rather than a wrong one.
    """
    say = narrate or (lambda *_a, **_k: None)
    pending = _unbound_mentions(artifacts)
    if not pending or not vocabulary:
        say("synthesis", {"proposed": 0, "applied": 0,
                          "note": "nothing left unbound" if not pending
                                  else "this product models no concepts yet"})
        return {"proposed": 0, "applied": 0, "bindings": []}

    say("synthesis_start", {"mentions": len(pending),
                            "vocabulary": len(vocabulary)})

    #: Lower-cased name -> (name as the model holds it, its concept id). The
    #: reply is checked against this, so a name the model improved resolves to
    #: NOTHING rather than to whatever is closest — and the id comes from the
    #: row, never from the model, which is never asked for one.
    known: dict[str, tuple[str, Any]] = {}
    for name, concept_id in vocabulary:
        key = str(name).strip().lower()
        if key:
            known.setdefault(key, (str(name).strip(), concept_id))

    proposed: list[dict[str, Any]] = []
    for start in range(0, len(pending), BATCH):
        batch = pending[start:start + BATCH]
        prompt = prompt_library.fill(
            "synthesis",
            mentions=_render(batch),
            vocabulary="\n".join(
                f"  - {n}" for n in sorted({v[0] for v in known.values()})[:200]),
        )
        try:
            raw = complete(prompt)
        except Exception as exc:  # noqa: BLE001
            # NAMED, NEVER SWALLOWED. A synthesis pass that quietly did nothing
            # leaves artifacts unbound with no sign that anything was tried.
            log.warning("context/synthesis: batch failed: %s", exc)
            say("synthesis_degraded", {"why": f"{type(exc).__name__}"})
            continue
        proposed.extend(_parse(raw))

    # ---- apply, deterministically -----------------------------------------
    wanted = {m["mention"].strip().lower() for m in pending}
    resolved: dict[str, list[tuple[str, Any]]] = {}
    for item in proposed:
        mention = str(item.get("mention") or "").strip()
        if mention.lower() not in wanted:
            # A mention the model reworded cannot be matched back to the finding
            # it came from. Dropped rather than fuzzily rejoined.
            log.info("context/synthesis: %r is not one of the mentions asked about",
                     mention)
            continue
        try:
            confidence = float(item.get("confidence") or 0)
        except (TypeError, ValueError):
            confidence = 0.0
        if confidence < FLOOR:
            continue
        hits = [known[str(c).strip().lower()]
                for c in (item.get("concepts") or [])
                if str(c).strip().lower() in known]
        if hits:
            resolved.setdefault(mention.lower(), []).extend(hits)

    applied = 0
    detail: list[dict[str, Any]] = []
    for art in artifacts:
        for b in list(art.unbound):
            hits = resolved.get(b.mention.strip().lower())
            if not hits:
                continue
            # ONE BINDING PER CONCEPT. A mention genuinely about two concepts —
            # "salary" reaching both Pay Grade and Payslip — becomes two
            # bindings, because the runtime matches on ANY overlap and binding
            # only the first would leave half the questions ungoverned.
            #
            # The first fills the mention's own binding; the rest are appended,
            # so nothing the lexical pass resolved is disturbed.
            seen_ids = {str(x.concept_id) for x in art.bindings if x.concept_id}
            for index, (name, concept_id) in enumerate(hits):
                if str(concept_id) in seen_ids:
                    continue
                seen_ids.add(str(concept_id))
                if index == 0 and b.concept_id is None:
                    b.concept_id = concept_id
                else:
                    art.bindings.append(
                        Binding(mention=b.mention, role=b.role,
                                concept_id=concept_id)
                    )
                applied += 1
                detail.append({"mention": b.mention, "concept": name,
                               "artifact": art.title})

    say("synthesis_done", {"proposed": len(proposed), "applied": applied,
                           "bindings": detail[:12]})
    return {"proposed": len(proposed), "applied": applied, "bindings": detail}

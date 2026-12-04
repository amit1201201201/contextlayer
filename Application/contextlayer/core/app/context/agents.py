"""Specialised readers. One agent per kind of instruction.

**Why not one prompt.** "Extract the context from these documents" returns a
summary — fluent, plausible, and impossible to check. "Find every statement of
who may NOT see what, and quote the sentence" returns a list, and a list can be
counted, bound to concepts, shown to a reviewer and refused. The difference is
not prompt quality; it is that a narrow question has a checkable answer.

**Why not LangGraph here.** It would work, and for a graph with branching and
retries it would earn its place. This orchestration is a fan-out over
independent readers followed by one linking pass — a shape that needs no new
dependency, and taking one would cost the property this codebase is strictest
about: every model call goes through the Model Catalogue slot, so it is
approved, metered and attributable. A framework that opens its own client is an
ungoverned call nobody is metering. The concurrency here is `ThreadPoolExecutor`
over the injected `complete`, which keeps that seam intact.

**Each agent cites, or it is discarded.** An artifact whose `quote` is not
present in the passages it was given is dropped, not lowered in confidence — a
policy the product cannot show you the sentence for is one nobody can defend
when it refuses somebody.
"""
from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from . import prompt_library
from .artifacts import Artifact, Binding, ROLES, normalise_role

log = logging.getLogger(__name__)

#: Passages handed to one agent call. Small for the same reason the ontology
#: engine batches small: the JSON contract is what makes these checkable, and a
#: batch that overruns the output budget truncates mid-object and loses the
#: whole call.
BATCH = 6

#: Agents run concurrently; they are independent readings of the same text.
MAX_WORKERS = 4

#: A quote must actually appear in the source. Compared on collapsed
#: whitespace, because a model reflows line breaks and that is not fabrication.
_WS = re.compile(r"\s+")


def _norm(text: str) -> str:
    return _WS.sub(" ", str(text or "")).strip().lower()


@dataclass(frozen=True)
class Agent:
    """One reader, and the single question it asks."""

    key: str
    label: str
    kind: str
    #: What this agent is looking for, in the words a reviewer would use. Shown
    #: in the UI beside its findings, so the reader can judge whether the agent
    #: was even asked the right question.
    looks_for: str
    #: The reader's full brief lives in `prompts/<key>.txt`. It is deliberately
    #: NOT duplicated here: two statements of what an agent looks for are two
    #: things to keep in step, and the one nobody edits is the one that is
    #: wrong. `looks_for` is the one-line label a reviewer sees beside the
    #: findings; the prompt file is the specification.
    enforcing: bool = False


AGENTS: tuple[Agent, ...] = (
    Agent(
        key="guardrail", label="Guardrail Agent", kind="guardrail",
        looks_for="What must never happen, whoever asks",
        enforcing=True,
    ),
    Agent(
        key="policy", label="Policy Agent", kind="policy",
        looks_for="Who may do what, under which conditions",
        enforcing=True,
    ),
    Agent(
        key="authority", label="Role & Authority Agent", kind="authority",
        looks_for="What a role is entitled to",
        enforcing=True,
    ),
    Agent(
        key="exception", label="Exception Agent", kind="exception",
        looks_for="Carve-outs from a rule that would otherwise refuse",
        enforcing=True,
    ),
    Agent(
        key="approval", label="Approval Agent", kind="approval",
        looks_for="Who else must agree before something completes",
    ),
    Agent(
        key="terminology", label="Terminology Agent", kind="terminology",
        looks_for="Aliases, acronyms and house language",
    ),
    Agent(
        key="temporal", label="Temporal Agent", kind="temporal",
        looks_for="Effective dates, expiry and deadlines",
    ),
    Agent(
        key="procedure", label="Procedure Agent", kind="procedure",
        looks_for="Steps, and who performs them",
    ),
    Agent(
        key="anti_pattern", label="Anti-pattern Agent", kind="anti_pattern",
        looks_for="What has gone wrong before",
    ),
)

#: The prompt each reader is given, composed from its own brief and the shared
#: output contract. See `prompt_library` for why these live in files.
_PROMPT_FOR = prompt_library.compose

#: Checked once, at import. A reader whose prompt failed to load reports zero
#: findings, and zero findings from a policy document is a conclusion somebody
#: will act on.
prompt_library.verify(tuple(a.key for a in AGENTS))


def _parse(raw: Any) -> list[dict[str, Any]]:
    # Shared extractor: a reasoning model's working discusses the JSON it is
    # about to emit, so first-brace-to-last-brace spans prose. See
    # `model/jsonish`.
    from ..model.jsonish import parse_object  # noqa: PLC0415

    parsed = parse_object(raw, require=lambda o: "findings" in o) or parse_object(raw)
    if parsed is None:
        return []
    found = parsed.get("findings")
    return [f for f in found if isinstance(f, dict)] if isinstance(found, list) else []


def _artifact(agent: Agent, item: dict[str, Any], *, document: str | None,
              corpus: str) -> Artifact | None:
    """One finding, as an artifact — or None if it does not survive checking."""
    title = str(item.get("title") or "").strip()
    statement = str(item.get("statement") or "").strip()
    quote = str(item.get("quote") or "").strip()
    if not title or not statement:
        return None

    # THE CITATION IS NOT OPTIONAL. An artifact whose quote is not in the source
    # is dropped rather than de-rated: a policy the product cannot show the
    # sentence for is one nobody can defend when it refuses somebody, and a
    # low-confidence fabrication is still a fabrication.
    if not quote or _norm(quote) not in corpus:
        log.info("context/%s: dropped %r — quote not found in source", agent.key, title)
        return None

    # THE ROLE IS COERCED INTO VOCABULARY HERE, at the boundary where model
    # output stops being model output. The DB enforces the same five values with
    # a CHECK, and a CHECK violation mid-run rolls back every artifact extracted
    # before it — three documents lost to one binding that came back
    # `department`, a SCOPE tier the contract lists four lines from the roles.
    bindings = []
    for m in (item.get("mentions") or []):
        if not isinstance(m, dict) or not str(m.get("name") or "").strip():
            continue
        role, corrected = normalise_role(m.get("role"))
        if corrected:
            log.info(
                "context/%s: %r role %r is not one of %s — read as %r",
                agent.key, title, corrected, sorted(ROLES), role,
            )
        bindings.append(Binding(mention=str(m.get("name")).strip(), role=role))

    scope = str(item.get("scope") or "global").strip() or "global"
    effect = item.get("effect") if isinstance(item.get("effect"), dict) else {}

    return Artifact(
        kind=agent.kind,
        title=title[:200],
        statement=statement,
        quote=quote,
        condition=item.get("condition") if isinstance(item.get("condition"), dict) else {},
        effect=effect,
        bindings=bindings,
        scope=scope,
        jurisdiction=(str(item["jurisdiction"]).strip()
                      if item.get("jurisdiction") else None),
        authority=(str(item["authority"]).strip() if item.get("authority") else None),
        effective_from=_date(item.get("effective_from")),
        effective_to=_date(item.get("effective_to")),
        source_document=document,
        extracted_by=agent.key,
        confidence=_confidence(item.get("confidence")),
    )


def _date(value: Any):
    from datetime import date as _d
    try:
        return _d.fromisoformat(str(value)[:10]) if value else None
    except (TypeError, ValueError):
        return None


def _confidence(value: Any) -> float | None:
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return None


#: One unit of work for a reader: the document it came from, that document's own
#: text for the quote check, and the passages to read.
Unit = tuple[str | None, str, list[dict[str, Any]]]


def plan_batches(rows: list[dict[str, Any]]) -> list[Unit]:
    """Group passages BY DOCUMENT, then batch within each document.

    An artifact is only defensible if the file it cites is the file its quote is
    in. Both callers used to build their batches like this:

        corpus   = _norm(" ".join(... for p in rows))          # every document
        document = next((str(p["document"]) for p in rows ...), None)  # the first

    With three files uploaded together that stamps the FIRST document's name on
    every artifact from all three. Nothing fails: the run succeeds, the counts
    look right, and two thirds of the citations name a document that does not
    contain the sentence. A reviewer opening it to check a payroll procedure
    will not find it — and `quote` beside `source_document` is the whole reason
    either column exists.

    The corpus is scoped per document for the same reason. A sentence that
    appears in a DIFFERENT file is not evidence for this one, and a shared
    corpus accepted it as though it were.

    Grouping also stops the model being shown several unrelated documents glued
    into one string, which is a worse read of each of them.

    This lives here, and both the plain reader and the orchestrated graph call
    it, because the batching was duplicated in two modules and so was the bug.
    """
    by_document: dict[str | None, list[dict[str, Any]]] = {}
    for row in rows:
        key = str(row["document"]) if row.get("document") else None
        by_document.setdefault(key, []).append(row)

    units: list[Unit] = []
    for document, doc_rows in by_document.items():
        corpus = _norm(" ".join(str(p.get("text") or "") for p in doc_rows))
        for i in range(0, len(doc_rows), BATCH):
            units.append((document, corpus, doc_rows[i:i + BATCH]))
    return units


def run(
    complete: Callable[[str], Any],
    passages: Iterable[dict[str, Any]],
    *,
    only: Iterable[str] | None = None,
    max_workers: int | None = None,
) -> dict[str, Any]:
    """Read the passages with every agent, concurrently.

    Returns the artifacts and a PER-AGENT REPORT. The report is not decoration:
    an agent that returned nothing and an agent that failed look identical in a
    flat list of results, and the difference is the whole question of whether
    this document has no guardrails or whether nobody looked for them.
    """
    rows = [p for p in passages if str(p.get("text") or "").strip()]
    if not rows:
        return {"artifacts": [], "reports": {}, "degraded": "No readable text."}

    units = plan_batches(rows)
    wanted = [a for a in AGENTS if only is None or a.key in set(only)]

    def _one(agent: Agent) -> tuple[str, list[Artifact], str | None]:
        out: list[Artifact] = []
        failures = 0
        for document, doc_corpus, batch in units:
            text = "\n\n".join(str(p.get("text") or "") for p in batch)
            try:
                raw = complete(_PROMPT_FOR(agent.key, text=text))
            except Exception as exc:  # noqa: BLE001
                # NAMED, NEVER SWALLOWED. A failed agent that reports zero
                # findings is a document that looks clean because nobody read it.
                failures += 1
                log.warning(
                    "context/%s: batch of %s failed: %s", agent.key, document, exc,
                )
                continue
            for item in _parse(raw):
                art = _artifact(agent, item, document=document, corpus=doc_corpus)
                if art is not None:
                    out.append(art)
        degraded = (
            f"{failures} of {len(units)} batch(es) could not be read"
            if failures else None
        )
        return agent.key, out, degraded

    # The ceiling comes from the model. A free tier is rate-limited, and an
    # agent whose call is refused with a 429 reports "degraded" -- which reads
    # as "this agent found nothing", not "this agent never ran". See
    # `model/pacing.py`.
    from ..model import pacing  # noqa: PLC0415

    if max_workers is None:
        max_workers = min(MAX_WORKERS, pacing.pace_of(complete).max_concurrency)

    artifacts: list[Artifact] = []
    reports: dict[str, Any] = {}
    with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
        # ORDERED BY AGENT, not by completion. A reviewer's list whose order
        # depends on which network call returned first is a list that reads
        # differently on every refresh.
        for key, found, degraded in pool.map(_one, wanted):
            artifacts.extend(found)
            reports[key] = {"found": len(found), "degraded": degraded}

    return {"artifacts": artifacts, "reports": reports, "degraded": None}

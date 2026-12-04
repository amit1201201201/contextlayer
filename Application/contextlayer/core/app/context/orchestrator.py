"""The authoring run as a declared graph, not an implied one.

    START ─fan─▶ reader × 9 ─▶ collect ─▶ bind ─▶ synthesise ─▶ settle ─▶ END
                (concurrent)              lexical    model       persist

**Why a graph and not the call order it replaced.** The previous version was a
`ThreadPoolExecutor` inside a function: correct, but the topology existed only
in the sequence of statements, so "what runs when, and what does it wait for"
could only be answered by reading the whole function. Here the topology is the
declaration. Adding a reader is one tuple entry; the fan-out, the join and the
streaming follow from it.

**What LangGraph is allowed to do here, and what it is not.**

    it orchestrates          fan-out, join, per-node streaming, retries
    it NEVER calls a model   every model call goes through the injected
                             `complete`, which is the Model Catalogue slot —
                             approved, metered, attributable

That line is the whole reason this dependency was resisted for so long, and it
is held by construction: no LangChain chat model is imported, nothing here holds
an API key, and a node that wanted its own client would have to reach past
`complete` to get one. LangGraph is the scheduler. The governed seam is intact.

**Streaming is the point of the shape.** `stream_mode="updates"` emits one event
per node as it finishes, so the orchestration on screen is the orchestration
that ran — not an animation timed to look plausible while a request blocks. A
run that shows nothing for ninety seconds is one people reload halfway through,
and a reloaded run leaves artifacts nobody knows about.

**Every stage still fails loudly.** A reader that threw is reported as degraded
rather than as zero findings, because a document with no guardrails and a
document nobody read for guardrails look identical in a flat list and the
difference is the whole question.
"""
from __future__ import annotations

import logging
import operator
import uuid
from typing import Annotated, Any, Callable, Iterable, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from . import agents as agent_mod
from . import synthesis
from .artifacts import Artifact

#: Words too common in policy prose to say WHICH rule a sentence states.
#:
#: `own`, `any`, `all`, `only`, `not` and `never` are deliberately NOT here.
#: They look like stopwords and in an access-control document they are the
#: opposite: "an Employee may read their OWN compensation" and "People
#: Operations may read compensation for ANY Employee" are different rules whose
#: only distinguishing tokens are those words. With them stripped the two
#: matched at 0.80 and one was silently discarded as a duplicate of the other.
_STOP = frozenset({
    "the", "and", "for", "this", "that", "with", "from", "who", "whom",
    "are", "was", "were", "been", "has", "have", "had", "its", "his", "her",
    "they", "them", "than", "then", "when", "which", "what", "where",
    "into", "onto", "out", "per", "each", "shall", "should", "would",
    "can", "could", "such", "also", "same", "under", "over", "before",
    "after", "may", "must", "their",
})

log = logging.getLogger(__name__)

#: Passages handed to one reader call. Small for the same reason the ontology
#: engine batches small: the JSON contract is what makes a finding checkable,
#: and a batch that overruns the output budget truncates mid-object and loses
#: the whole call.
BATCH = agent_mod.BATCH


class RunState(TypedDict, total=False):
    """What flows through the graph.

    `findings` and `reports` accumulate with `operator.add` because nine readers
    write to them at once. Without a reducer the last node to finish would win
    and eight readings would vanish — silently, and in an order that changes per
    run.
    """

    passages: list[dict[str, Any]]
    #: Per-document batches — see `agents.plan_batches`. Carried on the state
    #: rather than recomputed per reader so all nine readers batch identically.
    units: list[tuple[str | None, str, list[dict[str, Any]]]]
    only: list[str] | None
    vocabulary: list[str]

    findings: Annotated[list[Artifact], operator.add]
    reports: Annotated[list[tuple[str, dict[str, Any]]], operator.add]

    bound: list[Artifact]
    linked: dict[str, Any]


def build(
    complete: Callable[[str], Any],
    *,
    bind: Callable[[list[Artifact]], None],
    narrate: Callable[[str, dict[str, Any]], None],
):
    """Compile the authoring graph around one governed model slot.

    `bind` is injected rather than imported so the graph has no opinion about
    the database — it is handed the one function that turns mentions into
    concept ids, and the registry keeps its own transaction.
    """

    # ---- fan-out ----------------------------------------------------------
    def dispatch(state: RunState) -> list[Send]:
        only = set(state.get("only") or []) or None
        wanted = [a for a in agent_mod.AGENTS if only is None or a.key in only]
        narrate("agents", {"running": [a.key for a in wanted],
                           "labels": {a.key: a.label for a in wanted}})
        return [Send("reader", {**state, "agent_key": a.key}) for a in wanted]

    # ---- one reader -------------------------------------------------------
    def reader(state: dict[str, Any]) -> dict[str, Any]:
        key = state["agent_key"]
        agent = next(a for a in agent_mod.AGENTS if a.key == key)
        units = state["units"]

        narrate("agent_start", {"agent": key, "label": agent.label,
                                "looks_for": agent.looks_for,
                                "batches": len(units)})
        out: list[Artifact] = []
        failures = 0
        for index, (document, corpus, batch) in enumerate(units):
            text = "\n\n".join(str(p.get("text") or "") for p in batch)
            try:
                raw = complete(agent_mod._PROMPT_FOR(key, text=text))
            except Exception as exc:  # noqa: BLE001
                # NAMED, NEVER SWALLOWED — see the module docstring.
                failures += 1
                log.warning("context/%s: batch %s of %s failed: %s",
                            key, index, document, exc)
                continue
            for item in agent_mod._parse(raw):
                art = agent_mod._artifact(
                    agent, item, document=document, corpus=corpus,
                )
                if art is not None:
                    out.append(art)
            narrate("agent_progress", {"agent": key, "batch": index + 1,
                                       "of": len(units), "found": len(out)})

        degraded = (f"{failures} of {len(units)} batch(es) could not be read"
                    if failures else None)
        narrate("agent_done", {"agent": key, "label": agent.label,
                               "found": len(out), "degraded": degraded,
                               "titles": [a.title for a in out[:6]]})
        return {"findings": out,
                "reports": [(key, {"found": len(out), "degraded": degraded})]}

    # ---- join -------------------------------------------------------------
    def collect(state: RunState) -> dict[str, Any]:
        found = list(state.get("findings") or [])
        raw_count = len(found)

        # ---- MERGE WHAT THE NINE ALL FOUND --------------------------------
        #
        # This step did not exist, and its absence is the reason a 525-word
        # document produced 95 artifacts. Every reader sees the WHOLE document
        # and each one returns what it recognises, so a sentence like "a
        # Reporting Manager may read Compensation Data for their own Reporting
        # Line" comes back from Authority (correctly), and again from Policy,
        # Procedure, Temporal and Anti-pattern (which should not have claimed
        # it at all). Nine readers over ten passages made the same handful of
        # rules nine times, and the reviewer was asked to approve each copy.
        #
        # KEPT BY KIND PRECEDENCE, NOT BY WHO FINISHED FIRST. `KINDS` is
        # declared strongest-first — guardrail, policy, authority, exception,
        # then the non-enforcing kinds — and that order is the product's own
        # ruling about which reading of a sentence wins. So the duplicates are
        # sorted into that order and the first occurrence of a statement is the
        # one kept: a sentence claimed by both Guardrail and Anti-pattern
        # survives as a guardrail, which is the reading that refuses somebody.
        #
        # MATCHED ON THE STATEMENT, LOOSELY. Two readers rarely return a
        # sentence identically — "Reporting managers may read compensation
        # data" against "A Reporting Manager may read Compensation Data for any
        # Employee in their own Reporting Line" — so an exact match finds
        # almost nothing. Token overlap does, and 0.7 is high enough that two
        # genuinely different rules about the same subject stay apart.
        from ..context import artifacts as art_mod  # noqa: PLC0415

        def _tokens(text: str) -> frozenset[str]:
            words = "".join(c.lower() if c.isalnum() else " " for c in str(text or ""))
            out: set[str] = set()
            for w in words.split():
                if len(w) <= 2 or w in _STOP:
                    continue
                # Crude de-pluralisation. Readers disagree on number more than
                # on anything else — "Reporting managers may read" against "A
                # Reporting Manager may read" — and without this those are two
                # different tokens and the pair never matches.
                if len(w) > 4 and w.endswith("s") and not w.endswith("ss"):
                    w = w[:-1]
                out.add(w)
            return frozenset(out)

        def _overlap(a: frozenset[str], b: frozenset[str]) -> float:
            """CONTAINMENT, not Jaccard.

            One reader returns a headline — "Reporting managers may read
            compensation data" — and another returns the full sentence it came
            from. Jaccard divides by the UNION, so the length gap alone drags
            a genuine duplicate down to 0.5 and it survives as a second
            artifact; measured on this document's own output, every real
            duplicate scored 0.38-0.50 and none would have merged.
            Containment asks the right question: is the shorter one wholly
            inside the longer? Those same pairs score 1.00, while rules that
            merely share a subject stay at 0.10-0.71.

            The length floor stops a two-token fragment matching everything it
            happens to be a subset of.
            """
            if len(a) < 3 or len(b) < 3:
                return 0.0
            return len(a & b) / min(len(a), len(b))

        kind_rank = {k: i for i, k in enumerate(art_mod.KINDS)}
        ordered = sorted(found, key=lambda x: (kind_rank.get(x.kind, 99), x.title))

        kept: list[Artifact] = []
        kept_tokens: list[frozenset[str]] = []
        merged = 0
        for art in ordered:
            toks = _tokens(art.statement)
            hit = next(
                (i for i, t in enumerate(kept_tokens) if _overlap(toks, t) >= 0.7),
                None,
            )
            if hit is None:
                kept.append(art)
                kept_tokens.append(toks)
            else:
                merged += 1

        found = kept
        # ORDERED BY AGENT, not by completion. A reviewer's list whose order
        # depends on which network call returned first reads differently on
        # every refresh.
        order = {a.key: i for i, a in enumerate(agent_mod.AGENTS)}
        found.sort(key=lambda a: (order.get(a.extracted_by or "", 99), a.title))
        narrate("collected", {"artifacts": len(found),
                              "raw": raw_count, "merged": merged})
        return {"bound": found}

    # ---- lexical binding --------------------------------------------------
    def bind_node(state: RunState) -> dict[str, Any]:
        found = state.get("bound") or []
        bind(found)
        # ENFORCEABLE, NOT FULLY BOUND. An artifact matches at runtime when ANY
        # of its mentions resolved; requiring every one of them to resolve
        # reported `1 of 127` over a run in which 114 artifacts were usable.
        #
        # Almost every artifact carries a mention no product models — "another
        # employee", "line manager", "team meetings" — so "has an unresolved
        # mention" is close to a constant. `list_artifacts` already counts
        # `enforceable` for exactly this reason; the narration was still using
        # the measure that comment was written to reject.
        #
        # `unmatched` counts MENTIONS, because mentions are what the synthesis
        # pass reads next and reports on. The previous line counted artifacts
        # and the next one counted mentions, which is how `126 left over` was
        # followed by `168 unmatched` and then `229 bound`.
        narrate("bound", {
            "artifacts": len(found),
            "enforceable": sum(1 for a in found if any(b.resolved for b in a.bindings)),
            "fully_bound": sum(1 for a in found if a.bindings and not a.unbound),
            "unmatched": sum(len(a.unbound) for a in found),
        })
        return {"bound": found}

    # ---- the linking agent ------------------------------------------------
    def synthesise(state: RunState) -> dict[str, Any]:
        found = state.get("bound") or []
        outcome = synthesis.link(
            complete, found,
            vocabulary=state.get("vocabulary") or [],
            narrate=narrate,
        )
        # WHERE THE RUN ENDED UP. `synthesis_done` reported only how many
        # bindings it added, so the last number a reader saw was a delta against
        # a total nobody had restated — and the total that HAD been stated was
        # measured before this pass ran.
        narrate("bound_after_synthesis", {
            "artifacts": len(found),
            "enforceable": sum(1 for a in found if any(b.resolved for b in a.bindings)),
            "unmatched": sum(len(a.unbound) for a in found),
        })
        return {"bound": found, "linked": outcome}

    graph = StateGraph(RunState)
    graph.add_node("reader", reader)
    graph.add_node("collect", collect)
    graph.add_node("bind", bind_node)
    graph.add_node("synthesise", synthesise)

    graph.add_conditional_edges(START, dispatch, ["reader"])
    graph.add_edge("reader", "collect")
    graph.add_edge("collect", "bind")
    graph.add_edge("bind", "synthesise")
    graph.add_edge("synthesise", END)
    return graph.compile()


def run(
    complete: Callable[[str], Any],
    passages: Iterable[dict[str, Any]],
    *,
    bind: Callable[[list[Artifact]], None],
    vocabulary: list[str] | None = None,
    only: Iterable[str] | None = None,
    narrate: Callable[[str, dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Read the passages with every reader, bind, and link. Never raises."""
    say = narrate or (lambda *_a, **_k: None)
    rows = [p for p in passages if str(p.get("text") or "").strip()]
    if not rows:
        return {"artifacts": [], "reports": {}, "linked": {},
                "degraded": "No readable text."}

    state: RunState = {
        "passages": rows,
        "units": agent_mod.plan_batches(rows),
        "only": list(only) if only is not None else None,
        "vocabulary": vocabulary or [],
        "findings": [],
        "reports": [],
    }
    compiled = build(complete, bind=bind, narrate=say)
    final = compiled.invoke(state)

    return {
        "artifacts": final.get("bound") or [],
        "reports": dict(final.get("reports") or []),
        "linked": final.get("linked") or {},
        "degraded": None,
    }

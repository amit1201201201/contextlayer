"""The parts of the Context Studio that fail quietly.

Every check here covers something that produces a SUCCESSFUL run while being
wrong — a reader with no prompt reports zero findings, a kind with no folder
lands in the wrong place, a verb the registry does not know is an edge that
never appears. None of those raise, and a flat result looks identical either
way.
"""
from __future__ import annotations

import uuid

import pytest

from app.context import agents as agent_mod
from app.context import orchestrator, prompt_library, sync
from app.context.artifacts import KINDS


# --------------------------------------------------------------------------- #
#  The prompts
# --------------------------------------------------------------------------- #
def test_every_reader_has_a_prompt_file():
    """A missing prompt is a reader that runs and finds nothing.

    Which reads exactly like a document with no guardrails in it — a conclusion
    somebody will act on. Verified at import too; asserted here so the reason is
    written down.
    """
    prompt_library.verify(tuple(a.key for a in agent_mod.AGENTS))


def test_a_prompt_carries_its_brief_and_the_shared_contract():
    text = agent_mod._PROMPT_FOR("policy", text="SAMPLE")
    assert "POLICY AGENT" in text, "the agent's own brief is missing"
    assert "OUTPUT CONTRACT" in text, "the shared contract is missing"
    assert '"findings"' in text, "the JSON shape is missing"
    # The condition vocabulary is what stops the extractor inventing field
    # names the engine cannot evaluate.
    for field in ("role", "min_role", "self", "jurisdiction"):
        assert field in text, f"condition field {field!r} is not offered"


def test_a_document_containing_braces_does_not_blow_up_the_call():
    """`str.format` over untrusted text is how a document takes an agent down.

    An approval matrix with `{amount}` in it, a policy quoting a template — the
    passages are inserted, never formatted. A crash here would be reported as
    "that batch could not be read", so the document would silently go unread.
    """
    hostile = "Approval limit is {amount} for {role}, per {{policy}}."
    text = agent_mod._PROMPT_FOR("approval", text=hostile)
    assert hostile in text


def test_the_contract_reaches_the_model_unescaped():
    """The contract file doubles its braces so `.format` survives it.

    If the un-escaping ever stopped happening the model would be shown
    `{{"findings": ...}}` and would faithfully copy the doubled braces back,
    which `_parse` cannot read — an agent that returns nothing, every time.
    """
    text = agent_mod._PROMPT_FOR("guardrail", text="x")
    assert "{{" not in text


def test_every_reader_brief_says_what_is_NOT_its_job():
    """Nine agents with no boundaries return one finding nine times.

    The boundary section is most of the value in these prompts, so its absence
    is worth failing over rather than discovering in a registry full of
    duplicates.
    """
    for agent in agent_mod.AGENTS:
        brief = prompt_library.read(agent.key)
        assert "WHAT IS NOT YOURS" in brief or "NOT YOURS" in brief, agent.key


# --------------------------------------------------------------------------- #
#  The graph
# --------------------------------------------------------------------------- #
SOURCE = "An Associate may not view the compensation of another employee."


def _finding(quote: str = SOURCE) -> str:
    return (
        '{"findings":[{"title":"t","statement":"s","quote":"' + quote + '",'
        '"mentions":[{"name":"compensation information","role":"object"}],'
        '"condition":{"role":"Associate","self":false},'
        '"effect":{"action":"deny","detail":"d"},"scope":"role","confidence":0.9}]}'
    )


def test_the_fan_out_runs_every_reader_and_keeps_every_reading():
    """Nine readers write to one list at once.

    Without a reducer on the shared state the last node to finish wins and eight
    readings vanish — silently, and in an order that changes per run.
    """
    seen: list[str] = []

    def complete(prompt: str) -> str:
        seen.append(prompt)
        if "CONTEXT SYNTHESIS AGENT" in prompt:
            return '{"bindings":[]}'
        return _finding()

    out = orchestrator.run(
        complete, [{"text": SOURCE, "document": "P.pdf"}],
        bind=lambda arts: None, vocabulary=[], narrate=None,
    )
    assert len(out["reports"]) == len(agent_mod.AGENTS)
    assert len(out["artifacts"]) == len(agent_mod.AGENTS)


def test_a_reader_that_throws_is_reported_degraded_not_empty():
    """A document with no guardrails and a document nobody read for guardrails
    look identical in a flat list, and the difference is the whole question."""
    def complete(prompt: str) -> str:
        if "GUARDRAIL AGENT" in prompt:
            raise RuntimeError("model unavailable")
        if "CONTEXT SYNTHESIS AGENT" in prompt:
            return '{"bindings":[]}'
        return _finding()

    out = orchestrator.run(
        complete, [{"text": SOURCE, "document": "P.pdf"}],
        bind=lambda arts: None, vocabulary=[],
    )
    assert out["reports"]["guardrail"]["degraded"], "a failed reader reported as clean"
    assert out["reports"]["policy"]["degraded"] is None


def test_a_finding_whose_quote_is_not_in_the_source_is_dropped():
    """A policy the product cannot show you the sentence for is one nobody can
    defend when it refuses somebody."""
    def complete(prompt: str) -> str:
        if "CONTEXT SYNTHESIS AGENT" in prompt:
            return '{"bindings":[]}'
        return _finding("A sentence that appears nowhere in the document.")

    out = orchestrator.run(
        complete, [{"text": SOURCE, "document": "P.pdf"}],
        bind=lambda arts: None, vocabulary=[],
    )
    assert out["artifacts"] == []


def test_the_synthesis_agent_may_only_add_bindings():
    """The model returns NAMES; the ids come from the vocabulary rows.

    A name the model improved resolves to nothing rather than to whatever is
    closest — approximately right is the wrong target when the result decides
    which access policy is consulted.
    """
    real = uuid.uuid4()

    def complete(prompt: str) -> str:
        if "CONTEXT SYNTHESIS AGENT" in prompt:
            return (
                '{"bindings":[{"mention":"compensation information",'
                '"concepts":["Compensation","Not A Real Concept"],'
                '"why":"same thing","confidence":0.9}]}'
            )
        return _finding()

    out = orchestrator.run(
        complete, [{"text": SOURCE, "document": "P.pdf"}],
        bind=lambda arts: None, vocabulary=[("Compensation", real)],
    )
    ids = {str(b.concept_id) for a in out["artifacts"] for b in a.bindings if b.concept_id}
    assert ids == {str(real)}, "an invented concept name became a binding"


def test_a_low_confidence_binding_is_not_applied():
    """A reviewer can bind an unbound mention in one click; an over-confident
    wrong binding is one they have to notice first."""
    def complete(prompt: str) -> str:
        if "CONTEXT SYNTHESIS AGENT" in prompt:
            return (
                '{"bindings":[{"mention":"compensation information",'
                '"concepts":["Compensation"],"why":"maybe","confidence":0.2}]}'
            )
        return _finding()

    out = orchestrator.run(
        complete, [{"text": SOURCE, "document": "P.pdf"}],
        bind=lambda arts: None, vocabulary=[("Compensation", uuid.uuid4())],
    )
    assert not any(b.concept_id for a in out["artifacts"] for b in a.bindings)


def test_the_synthesis_pass_failing_leaves_the_lexical_bindings_alone():
    """A smaller registry rather than a wrong one."""
    def complete(prompt: str) -> str:
        if "CONTEXT SYNTHESIS AGENT" in prompt:
            raise RuntimeError("model unavailable")
        return _finding()

    known = uuid.uuid4()

    def bind(arts):
        # Stands in for the lexical matcher having resolved this already.
        for a in arts:
            for b in a.bindings:
                b.concept_id = known

    out = orchestrator.run(
        complete, [{"text": SOURCE, "document": "P.pdf"}],
        bind=bind, vocabulary=[("Compensation", uuid.uuid4())],
    )
    ids = {str(b.concept_id) for a in out["artifacts"] for b in a.bindings if b.concept_id}
    assert ids == {str(known)}, "a failed synthesis pass disturbed the lexical bindings"


# --------------------------------------------------------------------------- #
#  The sync mapping
# --------------------------------------------------------------------------- #
def test_every_artifact_kind_has_a_node_type_and_a_folder():
    """A kind added later with no mapping does not fail — it lands as a Policy
    in `context/policies`, which is the wrong shape in the wrong place and looks
    entirely normal in the Atlas."""
    for kind in KINDS:
        assert kind in sync.NODE_TYPE, f"{kind} has no node type"
        assert kind in sync.FOLDER, f"{kind} has no folder"
        assert sync.FOLDER[kind].startswith("context/"), kind


def test_the_verbs_offered_are_all_real_edge_types():
    """A verb outside the registry is an edge `write_edge` refuses, and the
    relationship the whole sync exists to draw never appears."""
    from app.graph.registry_seed import BUILTIN_EDGE_TYPES

    known = {e["key"] for e in BUILTIN_EDGE_TYPES}
    for verb in sync.VERBS:
        assert verb in known, f"{verb} is not a registered edge type"
    assert sync.FALLBACK_VERB in known


def test_the_fallback_verb_accepts_any_target():
    """It is the last resort when the model's choice is refused. One that could
    itself be refused would lose the edge entirely."""
    from app.graph.registry_seed import BUILTIN_EDGE_TYPES

    spec = next(e for e in BUILTIN_EDGE_TYPES if e["key"] == sync.FALLBACK_VERB)
    assert not spec.get("allowed_target_types"), (
        f"{sync.FALLBACK_VERB} restricts its targets, so it cannot be a fallback"
    )


def test_the_context_node_types_are_seeded_and_may_govern():
    """`Policy` reaching for `governs` was refused at the door before these were
    widened, so every relationship the sync creates would have been rejected and
    the artifacts would have landed as nodes hanging off nothing."""
    from app.graph.registry_seed import BUILTIN_EDGE_TYPES, BUILTIN_NODE_TYPES

    keys = {n["key"] for n in BUILTIN_NODE_TYPES}
    assert {"Policy", "Guardrail"} <= keys

    for verb in ("governs", "constrains"):
        spec = next(e for e in BUILTIN_EDGE_TYPES if e["key"] == verb)
        assert {"Policy", "Guardrail"} <= set(spec.get("allowed_source_types") or []), verb


def test_a_context_node_is_drawn_in_the_context_layer():
    from app.graph import layers

    assert layers.node_layer("Policy") == "context"
    assert layers.node_layer("Guardrail") == "context"
    # And an edge OUT of one goes with it, or turning the layer off leaves
    # arrows pointing at nothing.
    assert layers.edge_layer("governs", "governance", source_type="Policy") == "context"
    # The same verb from a Business Rule is still the semantic layer.
    assert layers.edge_layer("governs", "governance", source_type="Business Rule") == "semantic"


def test_the_fallback_body_says_the_condition_in_words():
    """Used whenever the model pass fails. A concept with no body is a node
    somebody clicks and learns nothing from."""
    body = sync._fallback_body(
        {
            "kind": "policy", "title": "t",
            "statement": "An Associate may not view another employee's pay.",
            "condition": {"role": "Associate", "self": False},
            "effect": {"action": "deny"},
            "quote": SOURCE, "source_document": "P.pdf",
        },
        [{"title": "Compensation", "path": "entities/compensation",
          "node_type": "Entity", "id": uuid.uuid4()}],
    )
    assert "Associate" in body
    assert "somebody else" in body, "the `self` condition is not spelled out"
    assert SOURCE in body, "the citation is missing from the body"


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_a_path_is_stable_and_unique_per_artifact(kind: str):
    """Two policies with the same title from different documents are different
    instructions. A colliding path would let the second supersede the first."""
    a = {"kind": kind, "title": "Compensation access", "id": uuid.uuid4()}
    b = {"kind": kind, "title": "Compensation access", "id": uuid.uuid4()}
    assert sync._path_for(a) != sync._path_for(b)
    assert sync._path_for(a) == sync._path_for(a)
    assert sync._path_for(a).startswith("context/")


# --------------------------------------------------------------------------- #
#  The prompts stay generic
# --------------------------------------------------------------------------- #
#: Vocabulary that would anchor a reader to one industry. The platform is not an
#: HR product; a prompt whose every example is an HR example teaches the model
#: to look for HR sentences in a procurement manual.
_DOMAINS: dict[str, tuple[str, ...]] = {
    "hr": ("employee", "payroll", "remuneration", "line manager", "headcount"),
    "procurement": ("supplier", "purchase order", "buyer", "category manager"),
    "support": ("customer", "ticket", "incident", "refund", "service desk"),
    "finance": ("counterparty", "trader", "position", "credit", "settlement"),
    "security": ("personal data", "payment card", "classification", "clearance"),
    "supply": ("replenishment", "safety stock", "landed cost", "freight"),
}


def _domain_hits(text: str) -> dict[str, int]:
    lowered = text.lower()
    return {
        name: sum(lowered.count(word) for word in words)
        for name, words in _DOMAINS.items()
    }


def test_no_single_industry_dominates_the_prompt_library():
    """The examples teach the SHAPE of a finding, not a vocabulary.

    A library whose examples are all from one function reads as a product for
    that function. The readers would then look for those sentences in a
    document from somewhere else and report that it contains no policies.
    """
    whole = "\n".join(
        prompt_library.read(name)
        for name in (*(a.key for a in agent_mod.AGENTS), "synthesis", "sync",
                     prompt_library.CONTRACT[:-4])
    )
    hits = _domain_hits(whole)
    total = sum(hits.values())
    assert total >= 40, f"too few concrete examples to be teaching anything: {hits}"

    represented = [name for name, n in hits.items() if n >= 3]
    assert len(represented) >= 4, (
        f"only {represented} are represented; the prompts read as a product for "
        f"those functions. Counts: {hits}"
    )

    worst, biggest = max(hits.items(), key=lambda kv: kv[1])
    assert biggest <= total * 0.55, (
        f"{worst!r} accounts for {biggest}/{total} of the domain vocabulary. "
        f"Spread the examples: {hits}"
    )


def test_the_contract_tells_the_reader_it_does_not_know_the_domain():
    """Stated once, in the shared half, so nine briefs cannot disagree."""
    contract = prompt_library.read(prompt_library.CONTRACT[:-4])
    assert "YOU DO NOT KNOW WHAT THIS DOCUMENT IS ABOUT" in contract


@pytest.mark.parametrize("key", [a.key for a in agent_mod.AGENTS])
def test_a_reader_brief_is_not_written_for_one_industry(key: str):
    hits = _domain_hits(prompt_library.read(key))
    total = sum(hits.values())
    if total < 4:
        return  # too few concrete nouns to skew anything
    worst, biggest = max(hits.items(), key=lambda kv: kv[1])
    assert biggest <= total * 0.7, (
        f"{key}.txt is {biggest}/{total} {worst!r} vocabulary: {hits}"
    )

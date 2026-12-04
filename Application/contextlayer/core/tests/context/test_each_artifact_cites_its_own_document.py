"""An artifact must name the file its quote is actually in.

`quote` and `source_document` exist together for one reason: somebody refused by
a policy can ask to see the sentence, and somebody reviewing a proposal has to
find it before approving. Both need the pair to agree.

They did not. The reader took the FIRST document name out of the passage list
and stamped it on every artifact from every document:

    document = next((str(p["document"]) for p in rows if p.get("document")), None)

With one document uploaded that is correct, which is why it survived. With three
uploaded together — the way anybody actually onboards a policy set — all 148
artifacts claimed to come from the first file, and nothing failed. The run
succeeded, the counts looked right, and two thirds of the citations named a
document that does not contain the sentence.

This test uploads two documents with disjoint vocabulary, so an artifact
attributed to the wrong one is unambiguous rather than a judgement call.
"""
from __future__ import annotations

import json

import pytest

from app.context import agents


@pytest.fixture(autouse=True)
def one_passage_per_batch(monkeypatch):
    """Pin the batch size so the multi-document path is actually exercised.

    With two passages and the default BATCH, both documents land in ONE batch —
    the reader never has to decide between two document names, and a test built
    on that passes whether or not the decision is right. Both of these tests
    were vacuous until this fixture existed.
    """
    monkeypatch.setattr(agents, "BATCH", 1)


ACCESS = (
    "An Associate may not view the compensation of another employee. "
    "Compensation means payslips and payslip_lines."
)
PAYROLL = (
    "A payslip must never be released without payslip_lines. "
    "A payslips row with no lines blocks the whole run."
)

PASSAGES = [
    {"document": "HR_Data_Access_Control_Standard_v4.txt", "text": ACCESS},
    {"document": "Absence_and_Payroll_Operations_SOP.txt", "text": PAYROLL},
]


def _completer():
    """Answer with a finding quoting whatever text the prompt was given.

    The stub reads the batch out of the prompt, so it can only ever quote the
    document it was actually shown — which is what makes the attribution
    checkable without a model.
    """
    def complete(prompt: str):
        quote = ACCESS if ACCESS in prompt else PAYROLL if PAYROLL in prompt else None
        if quote is None:
            return '{"findings": []}'
        return json.dumps({"findings": [{
            "title": quote[:40],
            "statement": quote,
            "quote": quote,
            "mentions": [{"name": "payslip_lines", "role": "object"}],
            "scope": "global",
            "effect": {"action": "deny", "detail": "see the sentence"},
        }]})
    return complete


def test_two_documents_are_not_attributed_to_the_first_one():
    result = agents.run(_completer(), PASSAGES, only=["policy"])
    found = result["artifacts"]
    assert len(found) == 2, f"expected one finding per document, got {len(found)}"

    for art in found:
        source = ACCESS if art.quote == ACCESS else PAYROLL
        expected = next(p["document"] for p in PASSAGES if p["text"] == source)
        assert art.source_document == expected, (
            f"quote from {expected} was attributed to {art.source_document}"
        )


def test_a_quote_is_only_a_citation_for_the_document_it_is_in():
    """The corpus is scoped per document, so cross-document quoting is dropped.

    A sentence that appears in a DIFFERENT file is not evidence for this one.
    Under a shared corpus the check passed on any document in the batch, which
    is how a payroll sentence could be filed under an access standard and still
    look verified.
    """
    def cross(prompt: str):
        # Always quotes the ACCESS sentence, whichever document it was shown.
        return json.dumps({"findings": [{
            "title": "cross-document citation",
            "statement": ACCESS,
            "quote": ACCESS,
            "mentions": [{"name": "payslips", "role": "object"}],
            "scope": "global",
            "effect": {"action": "deny", "detail": "x"},
        }]})

    result = agents.run(cross, PASSAGES, only=["policy"])
    found = result["artifacts"]

    # The COUNT is the discriminating assertion, not the name. Under a shared
    # corpus both batches survived the quote check and both were labelled with
    # the first document, so a names-only assertion passed on the broken code
    # too. Exactly one survives now: the batch that was actually shown ACCESS.
    assert len(found) == 1, (
        f"{len(found)} artifacts survived; the payroll batch quoted a sentence "
        f"from a different file and should have been dropped"
    )
    assert found[0].source_document == "HR_Data_Access_Control_Standard_v4.txt"


def test_the_orchestrated_path_attributes_the_same_way():
    """The graph is the path that actually runs, and it had its own copy.

    `agents.run` and `orchestrator.run` each built their own batches, so the
    same defect existed twice and fixing one left production untouched — the
    live run still reported `4 batches` over three documents, which is the
    count you get from batching 21 passages without grouping them.

    Both now call `agents.plan_batches`. This test reads through the graph, so
    it fails if only the other one is fixed.
    """
    from app.context import orchestrator

    result = orchestrator.run(
        _completer(), PASSAGES, only=['policy'], vocabulary=[],
        bind=lambda _found: None,
    )
    found = result["artifacts"]
    assert len(found) == 2, f"expected one finding per document, got {len(found)}"

    for art in found:
        source = ACCESS if art.quote == ACCESS else PAYROLL
        expected = next(p["document"] for p in PASSAGES if p["text"] == source)
        assert art.source_document == expected, (
            f"quote from {expected} was attributed to {art.source_document}"
        )

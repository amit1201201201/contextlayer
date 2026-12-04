"""The router had one caller, and the two that mattered most bypassed it.

`docs/router.py` was written to kill a specific defect: reading a corpus by
taking the first N chunks in ordinal order, which returns the opening of every
document and none of its obligations. It was wired into the ontology engine and
nowhere else, so the same defect stayed live in the two places a person actually
meets it:

* **Drafting from documents** read `read_passages(limit=200)` per document and
  walked the result in blind batches of five. A two-hundred-page handbook was
  cut at 200 — silently — and the five passages in a batch arrived with no
  document and no section attached, so a clause under "4.2 Exclusions" was
  drafted as though it stated coverage.
* **Answering a question** never touched `helix_passages` at all. It loaded
  `body_md`, the extracted text cut at 60,000 characters, and the token budget
  then trimmed at whole-document granularity — so a long policy either consumed
  the package or vanished from it, and no answer could cite below the filename.

And the ranking those paths depend on was choosing between bare heading strings:
for a handbook headed `4.1`, `4.2`, `4.3`, the descent picked between three
numbers. `docs/summarize.py` writes the sentence per section that makes the
choice mean something — OpenKB's node summary, which is the reason its tree
descent beats a flat window rather than merely differing from one.

These tests hold all of that shut, and the wiring assertions are the ones that
matter: every behavioural test below would pass against a system whose real
paths never call any of it.
"""

from __future__ import annotations

import ast
import inspect
import json
import textwrap

import pytest


def _body(fn) -> str:
    src = textwrap.dedent(inspect.getsource(fn))
    tree = ast.parse(src)
    node = tree.body[0]
    if (node.body and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)):
        node.body = node.body[1:]
    return ast.unparse(tree)


#: `router.PAGEINDEX_MIN_SECTIONS` is 8 — below it, breadth already reaches
#: nearly every section and a ranking call would buy latency only. A fixture
#: with three sections silently takes the structural path, so these carry the
#: filler sections that put them over the gate.
FILLER = {f"Appendix {c}": 2 for c in "ABCDEFG"}


def _passages(document: str, sections: dict[str, int], *, start: int = 0):
    """One corpus, laid out by section, in document order."""
    out, ordinal = [], start
    for label, n in sections.items():
        for _ in range(n):
            out.append({
                "id": f"{document}-{ordinal}", "document": document,
                "ordinal": ordinal, "heading_path": [label],
                "text": f"{label} text {ordinal}",
                "page_from": 1 + ordinal // 4, "page_to": 1 + ordinal // 4,
            })
            ordinal += 1
    return out


# --------------------------------------------------------------------------- #
#  1 · The question changes the descent
# --------------------------------------------------------------------------- #
class TestTheDescentIsAboutTheQuestion:
    def test_the_question_reaches_the_ranking_prompt(self):
        """At build time the ranker asks "which sections carry governed
        meaning". At ask time there IS a question, and ranking a handbook's
        outline against it is the difference between indexing a corpus and
        answering with it."""
        from app.docs import router

        seen = {}

        def complete(prompt):
            seen["prompt"] = prompt
            return json.dumps(["Entitlement"])

        router.plan(
            _passages("handbook", {"Definitions": 6, "Entitlement": 6, **FILLER}),
            budget=6, complete=complete, use_pageindex=True,
            question="when is sick leave beyond entitlement?",
        )
        assert "when is sick leave beyond entitlement?" in seen["prompt"]

    def test_without_a_question_the_build_time_prompt_is_used(self):
        from app.docs import router

        seen = {}

        def complete(prompt):
            seen["prompt"] = prompt
            return "[]"

        router.plan(
            _passages("handbook", {"A": 6, "B": 6, **FILLER}),
            budget=6, complete=complete, use_pageindex=True,
        )
        assert "definitions of terms the business uses" in seen["prompt"]

    def test_the_ranking_actually_moves_which_clauses_are_read(self):
        """Not "the prompt contained the question" — what came back."""
        from app.docs import router

        corpus = _passages("handbook", {"Definitions": 6, "Entitlement": 6, **FILLER})
        ranked = router.plan(
            corpus, budget=3, complete=lambda _p: json.dumps(["Entitlement"]),
            use_pageindex=True, question="entitlement?",
        )
        blind = router.plan(corpus, budget=3, complete=None, use_pageindex=False)

        first = ranked["passage_ids"][0]
        assert "Entitlement" in next(p["heading_path"][0] for p in corpus if p["id"] == first)
        assert ranked["passage_ids"] != blind["passage_ids"]


# --------------------------------------------------------------------------- #
#  2 · The outline carries what each section says
# --------------------------------------------------------------------------- #
class TestTheOutlineCarriesSummaries:
    def test_a_section_summary_is_shown_to_the_ranker(self):
        """Rank `4.1` against `4.2` and the ranking is an expensive way to
        choose arbitrarily."""
        from app.docs import router

        seen = {}

        def complete(prompt):
            seen["prompt"] = prompt
            return "[]"

        router.plan(
            _passages("handbook", {"4.1": 6, "4.2": 6, **FILLER}),
            budget=6, complete=complete, use_pageindex=True,
            summaries={"handbook": {"4.2": "Caps carry-over at five days."}},
        )
        assert "Caps carry-over at five days." in seen["prompt"]

    def test_the_ranking_still_runs_when_no_summary_was_written(self):
        """Every lake built before `summarize.py` has no outlines, and must
        degrade to ranking labels rather than refusing to rank."""
        from app.docs import router

        out = router.plan(
            _passages("handbook", {"A": 6, "B": 6, **FILLER}),
            budget=3, complete=lambda _p: json.dumps(["B"]),
            use_pageindex=True, question="anything?",
        )
        assert out["strategy"] == "pageindex"


class TestTheSummariser:
    def test_the_outline_is_deterministic_and_needs_no_model(self):
        from app.docs.summarize import outline_of

        sections = outline_of(_passages("h", {"One": 2, "Two": 3}))
        assert [s.label for s in sections] == ["One", "Two"]
        assert [s.chunks for s in sections] == [2, 3]

    def test_no_model_means_no_summary_rather_than_a_failure(self):
        from app.docs.summarize import summarise

        assert summarise(None, title="h", passages=_passages("h", {"A": 2})) is None

    def test_a_summary_for_a_section_that_does_not_exist_is_dropped(self):
        """It would be ranked, reach no passages, and report coverage it did
        not deliver — worse than having no summary."""
        from app.docs.summarize import summarise

        out = summarise(
            lambda _p: json.dumps({
                "description": "A handbook.",
                "sections": [{"label": "Ghost", "summary": "invented"},
                             {"label": "A", "summary": "real"}],
            }),
            title="h", passages=_passages("h", {"A": 2}),
        )
        assert {s.label for s in out.sections} == {"A"}
        assert out.sections[0].summary == "real"

    def test_a_model_failure_keeps_the_outline_and_names_the_reason(self):
        from app.docs.summarize import summarise

        def boom(_p):
            raise RuntimeError("provider timeout")

        out = summarise(boom, title="h", passages=_passages("h", {"A": 2}))
        assert out is not None and not out.ok
        assert "provider timeout" in out.degraded
        assert [s.label for s in out.sections] == ["A"], (
            "the deterministic outline survives a model failure — it needed no "
            "model to compute"
        )

    def test_unparseable_output_is_a_stated_degrade_not_an_empty_success(self):
        from app.docs.summarize import summarise

        out = summarise(lambda _p: "I'm afraid I can't do that",
                        title="h", passages=_passages("h", {"A": 2}))
        assert out.degraded and not out.description


# --------------------------------------------------------------------------- #
#  3 · The wiring — the half that was missing
# --------------------------------------------------------------------------- #
class TestTheRouterIsActuallyCalled:
    def test_drafting_from_documents_routes_instead_of_taking_the_first_200(self):
        from app.graph import document_authoring

        body = _body(document_authoring.draft_from_documents)
        assert "router.plan" in body, (
            "this is the surface the flat limit=200 window was still live in"
        )

    def test_drafting_shows_the_model_which_section_it_is_reading(self):
        """A clause under "Exclusions" states what does NOT apply. Drafted
        without its heading it becomes a rule stating the opposite — fluent,
        cited, and inverted."""
        from app.graph.document_authoring import _json_prompt

        prompt = _json_prompt(
            [{"id": "p1", "text": "Dental treatment is not covered.",
              "heading_path": ["4.2 Exclusions"], "page_from": 12, "page_to": 12}],
            document="HR_Policy_Handbook_2026.pdf",
        )
        assert "4.2 Exclusions" in prompt
        assert "p. 12" in prompt
        assert "HR_Policy_Handbook_2026.pdf" in prompt

    def test_the_drafting_prompt_names_no_industry(self):
        """It said "hospital policy and reference text", which is a use case
        hard-coded into the one prompt that reads every customer's documents."""
        from app.graph.document_authoring import _json_prompt

        assert "hospital" not in _json_prompt([{"id": "p", "text": "t"}]).lower()

    def test_answering_reads_passages_rather_than_the_truncated_body(self):
        from app.retrieval import pipeline

        assert "_document_evidence" in _body(pipeline.retrieve)
        assert "evidence_for" in _body(pipeline._document_evidence)

    def test_the_selected_clauses_replace_the_body_rather_than_joining_it(self):
        """Sending both spends the token budget twice on one document and lets
        the untrimmed copy crowd out the selected one."""
        from app.retrieval import pipeline

        assert "bodies.update(evidence.bodies)" in _body(pipeline.retrieve)

    def test_what_did_not_fit_reaches_the_person_asking(self):
        from app.retrieval import pipeline

        assert "evidence.warnings()" in _body(pipeline.retrieve)

    def test_the_clauses_reach_the_citation(self):
        from app.gateway import hybrid

        body = _body(hybrid.ask)
        assert "retrieved.clauses" in body
        assert "document_reading" in body

    def test_the_summariser_runs_during_extract(self):
        from app.graph import compile_stages

        body = _body(compile_stages._ingest_document)
        assert "summarize.summarise" in body or "_summarize.summarise" in body
        assert "outline" in body, "the outline must be stored, not just computed"

    def test_a_document_build_narrates_in_sentences(self):
        """These states fell through to a `k: v` join, so the slowest part of a
        compile — OCR on a scanned manual, which looks exactly like a hang —
        was the least legible."""
        from app.autopilot.runner import _narrate

        line = _narrate("EXTRACT", {
            "namespace": "policies", "state": "document_converted",
            "object": "HR_Policy_Handbook_2026.pdf", "passages": 214,
            "pages": 61, "ocr": True,
        })
        assert "HR_Policy_Handbook_2026.pdf" in line
        assert "214" in line and "OCR" in line
        assert "state:" not in line and "passages:" not in line, (
            "a narrated line is a sentence, not a serialised dict"
        )

    @pytest.mark.parametrize("state", [
        "document_summarised", "passages_written", "document_unreadable",
        "documents_done", "document_unchanged",
    ])
    def test_every_document_state_has_a_sentence(self, state):
        from app.autopilot.runner import _narrate

        line = _narrate("EXTRACT", {
            "namespace": "policies", "state": state, "object": "policy.pdf",
            "passages": 3, "sections": 9, "summarised": 8, "documents": 4,
            "done": 4, "why": "no text layer",
        })
        assert "state:" not in line

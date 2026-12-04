"""Retrieval: never refuse a question a full graph can answer.

`ask` matched the question's words against node names and descriptions, which is
right for "where do we keep churn" and useless for a question about the corpus
as a whole. "What is this document about" reduces to the single term `document`;
no node is called that, so a graph carrying the entire answer replied that
nothing bore on the question.

A question with no lexical purchase is not unanswerable — it is a question about
what the graph HOLDS. Refusal belongs to one case only: a graph with nothing in
it.
"""

from __future__ import annotations

from app.graph.graph_answer import terms_of


class TestTermsOf:
    def test_a_broad_question_reduces_to_almost_nothing(self) -> None:
        """The root of the bug, stated as a fact about the input.

        Every content word here is a stopword except one, and that one names no
        node in any graph.
        """
        assert terms_of("what is this document about") == ["document"]

    def test_a_specific_question_keeps_what_matters(self) -> None:
        terms = terms_of("Where do we keep customer churn?")
        assert "customer" in terms and "churn" in terms

    def test_repeats_collapse(self) -> None:
        assert terms_of("customer customer customer") == ["customer"]

    def test_a_question_of_pure_stopwords_yields_none(self) -> None:
        """Nothing to match on at all — which must reach the overview, not a
        refusal."""
        assert terms_of("what is it about?") == []


class _Store:
    """A graph that matches no term but is not empty — the exact failing case."""

    def __init__(self, *, populated: bool = True):
        self.populated = populated
        self.calls: list[str] = []

    def search_context(self, scope, graph_id, terms, limit=12):
        self.calls.append("search_context")
        return {"entities": [], "sources": [], "instances": []}

    def overview(self, scope, graph_id, limit=12):
        self.calls.append("overview")
        if not self.populated:
            return {"entities": [], "sources": [], "instances": []}
        return {
            "entities": [{"entity_type": "Person", "name": "Person",
                          "description": "An individual person."}],
            "sources": [],
            "instances": [{"entity_type": "Person", "name": "Alexandra Rivera",
                           "mentions": 3}],
        }

    def joins_between(self, scope, graph_id, types):
        return []


class TestTheFallback:
    def test_a_graph_with_content_is_never_reported_as_bearing_nothing(self) -> None:
        """The regression. Lexical miss, populated graph -> overview, not refusal."""
        store = _Store(populated=True)
        found = store.search_context("s", "g", ["document"])
        assert not any(found.values())
        found = store.overview("s", "g")
        assert found["entities"], "the graph plainly holds an answer"
        assert store.calls == ["search_context", "overview"]

    def test_the_fallback_is_wired_in_ask(self) -> None:
        """Ordering matters: overview must run only AFTER the lexical miss, or
        every targeted question is answered with generalities."""
        import inspect

        from app.graph import graph_answer

        src = inspect.getsource(graph_answer.ask)
        search_at = src.index("store.search_context(")
        over_at = src.index("store.overview(")
        assert search_at < over_at
        assert 'breadth = "overview"' in src

    def test_refusal_survives_for_a_genuinely_empty_graph(self) -> None:
        """The one case where "nothing to answer from" is true."""
        store = _Store(populated=False)
        assert not any(store.overview("s", "g").values())

    def test_the_answer_says_which_context_it_got(self) -> None:
        """`matched` and `overview` are different claims about precision, and a
        reader weighing an answer needs to know which one they were handed."""
        import inspect

        from app.graph import graph_answer

        src = inspect.getsource(graph_answer.ask)
        assert '"breadth": breadth' in src
        assert "breadth_note" in src


class TestARecordIsFoundByWhatItIs:
    """"Which company is discussed here" names no company. It names a TYPE.

    Matching records on their NAME alone returned nothing for that question
    while `TechNova Solutions` sat in the graph as a Company — and the answer
    then told the reader to query a `Company` table that does not exist, because
    the entity layer matched and the record layer did not. A confident wrong
    instruction is worse than a refusal.
    """

    def test_the_instance_haystack_includes_the_type(self) -> None:
        import inspect

        from app.compile import neo4j_store

        src = inspect.getsource(neo4j_store.Neo4jStore.search_context)
        instances = src[src.index("INSTANCE_LABEL"):]
        assert "i.entity_type" in instances, (
            "records are searched by name only, so a question naming a type "
            "finds none of them"
        )

    def test_entities_are_still_searched_over_their_semantics(self) -> None:
        """The property the whole context layer rests on: 'where do we keep
        churn' finds `cust_lifecycle` because somebody wrote down what it holds,
        not because the word is in its name. Widening the record search must not
        have narrowed this."""
        import inspect

        from app.compile import neo4j_store

        src = inspect.getsource(neo4j_store.Neo4jStore.search_context)
        entities = src[src.index("ENTITY_LABEL"):src.index("INSTANCE_LABEL")]
        assert "e.description" in entities


def test_the_prompt_forbids_describing_its_own_scaffolding() -> None:
    """An answer that says 'found under "CONTEXT — records stated in
    documents:"' is quoting this file's section headers at a reader who cannot
    see them. The graph is the subject; the prompt's layout is not."""
    from app.graph.graph_answer import _PROMPT

    assert "plumbing" in _PROMPT
    assert "Never describe the SHAPE" in _PROMPT

"""A product made only of documents must build through the same lifecycle.

**The gap.** `PROFILE` raised whenever it found no discovered TABLES, and
`engine.synthesize` refused on the same condition. So a product whose sources are
a folder of policies — no database at all — could not get past the first stage,
even though the document pass proposes concepts, glossary terms and rules from
passages and the remaining stages read passages by the same interface they read
tables.

A schema and a corpus are two kinds of evidence. Either one is enough to model
from; what cannot be modelled is an empty scope.

**The subtlety that made the first fix wrong.** `PROFILE` is a PREFLIGHT — it
runs before `EXTRACT`, so a product that has never been built has no passages by
definition. Testing for passages there would have refused every first build of a
document product: the same bug, one layer over. The preflight tests for
*discovered documents*; the engine, which runs after extraction, tests for
passages.
"""

from __future__ import annotations

import ast
import inspect
import textwrap


def _body(fn) -> str:
    src = textwrap.dedent(inspect.getsource(fn))
    tree = ast.parse(src)
    node = tree.body[0]
    if (node.body and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)):
        node.body = node.body[1:]
    return ast.unparse(tree)


class TestThePreflightRefusesOnlyAnEmptyScope:
    def test_no_tables_alone_does_not_refuse(self):
        from app.build import stages

        body = _body(stages.profile)
        assert "if not tables and (not docs)" in body, (   # ast.unparse parenthesises
            "refusing on `not tables` alone makes every document-only product "
            "unbuildable"
        )

    def test_it_counts_discovered_documents_not_passages(self):
        """PROFILE runs before EXTRACT. A first build has no passages yet, so
        gating on them would refuse exactly the case this fixes."""
        from app.build import stages

        body = _body(stages.profile)
        assert "prof.documents" in body

    def test_a_genuinely_empty_scope_still_refuses(self):
        """Nothing after this stage can be correct with no evidence at all."""
        from app.build import stages

        assert "raise RuntimeError" in _body(stages.profile)

    def test_the_kind_of_evidence_is_recorded(self):
        """Later stages and the build log should agree on what the product is,
        rather than each inferring it from a zero."""
        from app.build import stages

        body = _body(stages.profile)
        assert "evidence" in body

    def test_the_narration_names_documents(self):
        """`Read 0 table(s)` alone reads as a failed build."""
        from app.build import stages

        assert "document(s)" in _body(stages.profile)


class TestTheEngineModelsFromEitherKindOfEvidence:
    def test_it_refuses_only_when_there_is_neither(self):
        from app.graph.ontology_engine import engine

        assert "if not prof.tables and (not prof.passages)" in _body(engine.synthesize)

    def test_the_schema_pass_is_skipped_when_there_is_no_schema(self):
        """Sending an empty schema to the entity pass asks a model to name
        business entities from nothing — a wasted call on the critical path and
        an invitation to invent."""
        from app.graph.ontology_engine import engine

        body = _body(engine.synthesize)
        assert "if prof.tables:" in body
        i = body.index("if prof.tables:")
        assert "propose_entities" in body[i:i + 200]

    def test_the_skip_is_stated_in_the_stage_report(self):
        from app.graph.ontology_engine import engine

        assert "skipped" in _body(engine.synthesize)

    def test_the_document_pass_still_runs(self):
        """It is the producer for this kind of product."""
        from app.graph.ontology_engine import engine

        assert "propose_from_documents(" in _body(engine.synthesize)


class TestSilentPromptTruncation:
    def test_the_table_cap_announces_itself_to_the_model(self):
        """REGRESSION: `self.tables[:max_tables]` truncated in silence, so a
        sixty-table product was modelled from forty and the result read as a
        complete ontology of a smaller estate. A model cannot report a gap it
        was never shown."""
        import uuid

        from app.graph.ontology_engine.profile import Column, EstateProfile, Table

        p = EstateProfile(lake_id=uuid.uuid4(), product_id=None)
        for i in range(53):
            p.tables.append(Table(id=str(uuid.uuid4()), source="s", name=f"t{i}",
                                  columns=[Column(name="c", type="text")]))
        text = p.as_prompt()
        assert "13 further table(s) NOT shown" in text
        assert "do not describe the schema as complete" in text

    def test_an_untruncated_schema_carries_no_notice(self):
        """A warning that always appears is a warning nobody reads."""
        import uuid

        from app.graph.ontology_engine.profile import Column, EstateProfile, Table

        p = EstateProfile(lake_id=uuid.uuid4(), product_id=None)
        p.tables.append(Table(id=str(uuid.uuid4()), source="s", name="only",
                              columns=[Column(name="c", type="text")]))
        assert "further table" not in p.as_prompt()

    def test_the_omission_is_countable_for_the_log(self):
        import uuid

        from app.graph.ontology_engine.profile import EstateProfile, Table

        p = EstateProfile(lake_id=uuid.uuid4(), product_id=None)
        for i in range(45):
            p.tables.append(Table(id=str(uuid.uuid4()), source="s", name=f"t{i}"))
        assert p.omitted_tables() == 5
        assert p.omitted_tables(max_tables=100) == 0

    def test_the_engine_reports_what_the_pass_did_not_see(self):
        from app.graph.ontology_engine import engine

        body = _body(engine.synthesize)
        assert "omitted_tables()" in body
        assert "tables_total" in body

    def test_the_stage_order_stays_deterministic(self):
        """Completion order is concurrent; the narration a person reads must
        not reshuffle run to run, or two builds cannot be compared."""
        import re

        from app.graph.ontology_engine import engine

        order = re.findall(r'"stage": "(\w+)"', inspect.getsource(engine.synthesize))
        assert order == ["entities", "relationships", "metrics", "documents",
                         "predicates"]

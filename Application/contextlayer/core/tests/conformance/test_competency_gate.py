"""The one readiness check that runs a query.

Every other check in `_readiness` counts rows — description coverage,
ownership, non-emptiness. A product can pass all of them while retrieval
reaches none of the concepts its questions need, because none of them ever asks
a question.

The machinery for asking was already here: `helix_evaluation_questions` stores
the question and the concept paths a good answer must surface, and
`app/compile/evaluate.py` runs them through real retrieval and scores MRR,
precision@10 and coverage. Its only caller was a manual endpoint. So this is
wiring, not construction — and these tests hold the wiring to the distinctions
the gate module already insists on: `errored` is not `fail`, and an unlabelled
question is not a failing one.
"""
from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import text

from app.api import steward_routes
from app.api.steward_routes import _competency_check


class _Scoped:
    def __init__(self, session, org_id):
        self.session = session
        self.org_id = org_id


@pytest.fixture
def lake(owner_engine, org_a):
    """A product with one findable concept and a question set to point at it."""
    ids = {k: uuid.uuid4() for k in ("lake", "prod", "concept")}
    conn = owner_engine.connect()
    tx = conn.begin()
    conn.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org_a)})

    ws = conn.execute(text(
        "SELECT workspace_id FROM helix_lakes WHERE org_id = :o LIMIT 1"),
        {"o": org_a}).scalar()
    if ws is None:
        tx.rollback(); conn.close()
        pytest.skip("no workspace in this org")

    tag = ids["lake"].hex[:8]
    conn.execute(text(
        "INSERT INTO helix_lakes (id, org_id, workspace_id, key, name, scope_path) "
        "VALUES (:i, :o, :w, :k, 'competency fixture', :p)"),
        {"i": ids["lake"], "o": org_a, "w": ws, "k": f"cq-{tag}", "p": f"cq_{tag}"})
    conn.execute(text(
        "INSERT INTO helix_context_products (id, org_id, workspace_id, lake_id, key, name) "
        "VALUES (:i, :o, :w, :l, :k, 'Competency Product')"),
        {"i": ids["prod"], "o": org_a, "w": ws, "l": ids["lake"], "k": f"cqp-{tag}"})

    nt = conn.execute(text(
        "SELECT id FROM helix_node_type_registry WHERE key = 'Entity'")).scalar()
    conn.execute(text(
        "INSERT INTO helix_concepts (id, org_id, lake_id, product_id, path, title, "
        "  description, node_type_id, lifecycle) "
        "VALUES (:i, :o, :l, :p, 'entities/payslip', 'Payslip', "
        "        'One payslip for a staff person in a pay period.', :nt, 'active')"),
        {"i": ids["concept"], "o": org_a, "l": ids["lake"], "p": ids["prod"], "nt": nt})

    def ask(question, expected):
        conn.execute(text(
            "INSERT INTO helix_evaluation_questions "
            "  (org_id, lake_id, product_id, question, expected) "
            "VALUES (:o, :l, :p, :q, CAST(:e AS jsonb))"),
            {"o": org_a, "l": ids["lake"], "p": ids["prod"], "q": question,
             "e": json.dumps(expected)})

    yield ids, _Scoped(conn, org_a), ask
    tx.rollback()
    conn.close()


def test_no_questions_is_advisory_not_a_pass(lake):
    """A release nobody asked anything of has not demonstrated anything.

    Reporting `pass` would let a product with zero questions carry the same
    badge as one that answers twelve — which makes the gate an argument for
    deleting your questions.
    """
    ids, scoped, _ = lake
    check = _competency_check(scoped, lake_id=ids["lake"], product_id=ids["prod"])

    assert check["state"] == "advisory"
    assert check["state"] != "pass"
    assert "nobody asked anything of" in check["detail"]


def test_an_unlabelled_question_is_counted_not_failed(lake):
    """`expected` empty means nobody has said what a good answer contains.

    Scoring that as a miss punishes a team for not having finished labelling,
    and the module's own docstring already excludes unlabelled questions from
    every accuracy figure. The gate says how many it skipped rather than
    silently producing a confident pass over a handful.
    """
    ids, scoped, ask = lake
    ask("What is a payslip?", ["entities/payslip"])
    ask("Something nobody labelled", [])

    check = _competency_check(scoped, lake_id=ids["lake"], product_id=ids["prod"])
    assert check["threshold"] == 1, "only the labelled question is scored"
    assert "were not scored" in check["detail"]


def test_a_failing_question_names_what_retrieval_returned_instead(lake):
    """A red check with no diagnosis is a complaint.

    The failure has to be actionable from the gate's own output — otherwise the
    steward's next step is to re-run the evaluator by hand to find out what
    happened, and most will simply acknowledge it away.
    """
    ids, scoped, ask = lake
    ask("What is the pension reconciliation rule?", ["rules/does-not-exist"])

    check = _competency_check(scoped, lake_id=ids["lake"], product_id=ids["prod"])
    failing = check.get("failing") or []
    assert failing, "an unanswerable question was not reported"
    assert failing[0]["expected"] == ["rules/does-not-exist"]
    assert "top" in failing[0], "the gate must say what came back instead"


def test_it_reports_rather_than_blocks_until_the_flag_moves(lake):
    """Report-only, deliberately, and asserted so the flip is a decision.

    Flipping a check that has never executed in production straight to blocking
    converts an untested path into a release-stopper. Measuring for one release
    first is the only way to learn how many existing products it would have
    stopped.
    """
    ids, scoped, ask = lake
    ask("Unanswerable", ["rules/nope"])

    assert steward_routes.COMPETENCY_BLOCKS_RELEASE is False
    check = _competency_check(scoped, lake_id=ids["lake"], product_id=ids["prod"])
    assert check["blocking"] is False
    assert check["state"] == "advisory", "a failure must not read as pass either"


def test_a_broken_evaluator_reports_errored_not_failed(lake, monkeypatch):
    """The distinction this gate module exists to protect.

    An outage that reads as a failed quality gate teaches people to override
    gates — and once they learn that, the gate is decorative for the real
    failures too.
    """
    from app.compile import evaluate

    def boom(*a, **kw):
        raise RuntimeError("retrieval backend is down")

    monkeypatch.setattr(evaluate, "gate_report", boom)

    ids, scoped, ask = lake
    ask("What is a payslip?", ["entities/payslip"])
    check = _competency_check(scoped, lake_id=ids["lake"], product_id=ids["prod"])

    assert check["state"] == "errored"
    assert check["state"] != "fail"
    assert check["blocking"] is False
    assert "platform fault" in check["remediation"]


def test_the_gate_is_scoped_to_one_product(lake):
    """Questions belong to a layer.

    A product gated on a sibling's questions would be blocked by concepts it
    does not contain and cannot fix.
    """
    ids, scoped, ask = lake
    ask("What is a payslip?", ["entities/payslip"])

    other = _competency_check(scoped, lake_id=ids["lake"], product_id=uuid.uuid4())
    assert other["state"] == "advisory"
    assert other.get("measured", 0) == 0

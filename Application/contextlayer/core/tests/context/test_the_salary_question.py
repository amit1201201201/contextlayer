"""The question the Context Layer exists to answer.

    "Can I know Ritesh Jain's salary?"

Asked by an Associate, the answer must be no. Asked by the Chairperson, yes.
Same question, same data, same semantic model — only the actor differs, and
that difference lives nowhere in the Semantic Model. It is the whole reason a
Context Layer sits above it.

Two properties are asserted here that are easy to lose and expensive to lose
quietly:

* **The refusal is deterministic.** No model call is on this path. A language
  model is excellent at deciding what a question means and unfit as a
  load-bearing control, because its answer is a probability and a control has
  to be a fact.
* **The refusal is decided BEFORE the value is read.** These tests never fetch a
  salary. If authorisation ran after retrieval the value would already be in the
  model's working context and every later refusal would be a request that it
  please forget.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text as T

from app.context import resolve as resolver

pytestmark = pytest.mark.usefixtures("context_lake")


# --------------------------------------------------------------------------- #
#  Fixtures — a lake with two concepts and three policies
# --------------------------------------------------------------------------- #
@pytest.fixture()
def context_lake(scoped_session):
    """A throwaway lake carrying `Compensation`, plus the policies about it."""
    s = scoped_session.session
    lake_id = uuid.uuid4()
    s.execute(
        T("""INSERT INTO helix_lakes
               (id, org_id, workspace_id, key, name, description, scope_path,
                domain_tags, status)
             SELECT :i, helix_current_org(), l.workspace_id, :k, 'ctx test', '',
                    CAST('org' AS ltree), '[]'::jsonb, 'active'
               FROM helix_lakes l LIMIT 1"""),
        {"i": lake_id, "k": f"ctxt{lake_id.hex[:8]}"},
    )

    comp_id = uuid.uuid4()
    s.execute(
        T("""INSERT INTO helix_concepts
               (id, org_id, lake_id, product_id, path, title, description,
                node_type_id, frontmatter, lifecycle, recorded_from)
             SELECT :i, helix_current_org(), :l, NULL, 'entities/compensation',
                    'Compensation', 'What an employee is paid',
                    nt.id, '{}'::jsonb, 'draft', now()
               FROM helix_node_type_registry nt WHERE nt.key = 'Entity' LIMIT 1"""),
        {"i": comp_id, "l": lake_id},
    )

    def policy(kind, title, statement, condition, action, *, scope="global",
               priority=0, detail=""):
        aid = uuid.uuid4()
        s.execute(
            T("""INSERT INTO helix_context_artifacts
                   (id, org_id, lake_id, product_id, kind, title, statement,
                    condition, effect, scope, priority, state, decided_by,
                    decided_at, quote, source_document)
                 VALUES (:i, helix_current_org(), :l, NULL, :k, :t, :st,
                         CAST(:c AS jsonb), CAST(:e AS jsonb), :sc, :p,
                         'approved', :who, now(), :st, 'HR Policy.pdf')"""),
            {
                "i": aid, "l": lake_id, "k": kind, "t": title, "st": statement,
                "c": condition, "e": f'{{"action":"{action}","detail":"{detail}"}}',
                "sc": scope, "p": priority, "who": uuid.uuid4(),
            },
        )
        s.execute(
            T("""INSERT INTO helix_context_bindings
                   (org_id, artifact_id, concept_id, mention, role)
                 VALUES (helix_current_org(), :a, :c, 'Compensation', 'object')"""),
            {"a": aid, "c": comp_id},
        )
        return aid

    policy(
        "policy", "Associates may not read compensation",
        "An Associate may not read another employee's compensation.",
        '{"role": "associate"}', "deny",
    )
    policy(
        "authority", "The Chairperson may read compensation firm-wide",
        "The Chairperson is authorised to view compensation across the firm.",
        '{"role": "chairperson"}', "allow", scope="role", priority=10,
    )
    s.flush()
    yield {"lake_id": lake_id, "compensation": str(comp_id)}

    for tbl in ("helix_context_bindings",):
        s.execute(T(f"DELETE FROM {tbl} WHERE artifact_id IN "
                    "(SELECT id FROM helix_context_artifacts WHERE lake_id = :l)"),
                  {"l": lake_id})
    for tbl in ("helix_context_resolutions",):
        s.execute(T(f"DELETE FROM {tbl} WHERE product_id IS NULL"))
    for tbl in ("helix_context_artifacts", "helix_concepts", "helix_lakes"):
        col = "id" if tbl == "helix_lakes" else "lake_id"
        s.execute(T(f"DELETE FROM {tbl} WHERE {col} = :l"), {"l": lake_id})
    s.commit()


# --------------------------------------------------------------------------- #
def test_an_associate_is_refused(scoped_session, context_lake):
    out = resolver.resolve(
        scoped_session,
        product_id=None, lake_id=context_lake["lake_id"],
        actor={"role": "associate", "employee_id": "E-1055", "target_id": "E-1007",
               "target_role": "partner"},
        subject_concept_ids={context_lake["compensation"]},
        question="Can I know Ritesh Jain's salary?",
        record=False,
    )
    assert out.decision == "deny"
    assert not out.allowed
    assert "Associate" in out.reason or "associate" in out.reason


def test_the_chairperson_is_allowed(scoped_session, context_lake):
    out = resolver.resolve(
        scoped_session,
        product_id=None, lake_id=context_lake["lake_id"],
        actor={"role": "chairperson", "employee_id": "E-0001",
               "target_id": "E-1007", "target_role": "partner"},
        subject_concept_ids={context_lake["compensation"]},
        question="Can I know Ritesh Jain's salary?",
        record=False,
    )
    assert out.decision == "allow"
    assert out.allowed


def test_the_refusal_names_the_sentence_it_came_from(scoped_session, context_lake):
    """A refusal nobody can defend is one that gets overridden by whoever
    complains loudest. The quote and the document are the defence."""
    out = resolver.resolve(
        scoped_session, product_id=None, lake_id=context_lake["lake_id"],
        actor={"role": "associate"},
        subject_concept_ids={context_lake["compensation"]}, record=False,
    )
    applied = out.applied[0]
    assert applied["quote"]
    assert applied["source"] == "HR Policy.pdf"


def test_an_unrelated_question_is_untouched(scoped_session, context_lake):
    """A policy about Compensation must not refuse a headcount question. An
    over-broad control is disabled within a week."""
    out = resolver.resolve(
        scoped_session, product_id=None, lake_id=context_lake["lake_id"],
        actor={"role": "associate"},
        subject_concept_ids={str(uuid.uuid4())}, record=False,
    )
    assert out.decision == "allow"
    assert out.applied == []


def test_a_guardrail_cannot_be_beaten_by_priority(scoped_session, context_lake):
    """The only thing that makes an absolute prohibition absolute."""
    s = scoped_session.session
    aid = uuid.uuid4()
    s.execute(
        T("""INSERT INTO helix_context_artifacts
               (id, org_id, lake_id, product_id, kind, title, statement,
                condition, effect, scope, priority, state, decided_by, decided_at)
             VALUES (:i, helix_current_org(), :l, NULL, 'guardrail',
                     'Never disclose compensation externally',
                     'Compensation must never be disclosed outside the firm.',
                     '{}'::jsonb, '{"action":"deny"}'::jsonb, 'global', 0,
                     'approved', :who, now())"""),
        {"i": aid, "l": context_lake["lake_id"], "who": uuid.uuid4()},
    )
    s.execute(
        T("""INSERT INTO helix_context_bindings
               (org_id, artifact_id, concept_id, mention, role)
             VALUES (helix_current_org(), :a, :c, 'Compensation', 'object')"""),
        {"a": aid, "c": context_lake["compensation"]},
    )
    s.flush()

    out = resolver.resolve(
        scoped_session, product_id=None, lake_id=context_lake["lake_id"],
        actor={"role": "chairperson"},
        subject_concept_ids={context_lake["compensation"]}, record=False,
    )
    assert out.decision == "deny", (
        "a priority-10 authority beat an absolute guardrail — the guardrail is "
        "then only a suggestion"
    )


def test_an_unevaluable_condition_neither_allows_nor_denies(scoped_session, context_lake):
    """Denying refuses people for a rule nobody can check; allowing drops a
    control somebody approved. It must be REPORTED instead."""
    s = scoped_session.session
    aid = uuid.uuid4()
    s.execute(
        T("""INSERT INTO helix_context_artifacts
               (id, org_id, lake_id, product_id, kind, title, statement,
                condition, effect, scope, priority, state, decided_by, decided_at)
             VALUES (:i, helix_current_org(), :l, NULL, 'policy',
                     'Depends on something we cannot check',
                     'Applies when the moon is waxing.',
                     '{"lunar_phase": "waxing"}'::jsonb,
                     '{"action":"deny"}'::jsonb, 'global', 0,
                     'approved', :who, now())"""),
        {"i": aid, "l": context_lake["lake_id"], "who": uuid.uuid4()},
    )
    s.execute(
        T("""INSERT INTO helix_context_bindings
               (org_id, artifact_id, concept_id, mention, role)
             VALUES (helix_current_org(), :a, :c, 'Compensation', 'object')"""),
        {"a": aid, "c": context_lake["compensation"]},
    )
    s.flush()

    out = resolver.resolve(
        scoped_session, product_id=None, lake_id=context_lake["lake_id"],
        actor={"role": "chairperson"},
        subject_concept_ids={context_lake["compensation"]}, record=False,
    )
    assert any("lunar_phase" in str(i.get("why")) for i in out.inconclusive)
    assert not any(a["title"].startswith("Depends") for a in out.applied)

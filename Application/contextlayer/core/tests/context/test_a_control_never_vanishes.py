"""Three ways an approved control stopped working without saying so.

All three were found by asking one question of a running system — "What was Mei
Lin Chow rating this time?" — and none was visible from inside the suite,
because each produced a **successful** response. That is what makes this class
expensive: a broken control does not raise, it answers.

    1  A model mislabelled a mention and the policy silently stopped applying.
    2  Nothing recorded that it had stopped, so `considered` was empty and the
       allow looked identical to "no policy covers this".
    3  Approving a replacement crashed on a check constraint, so the
       replacement stayed unapproved and the steward saw a 500.

Each test below fails against the code as it was.
"""
from __future__ import annotations

import uuid
from datetime import date

import pytest
from sqlalchemy import text as T

from app.context import registry, resolve as resolver

ASSOCIATE = {"role": "associate", "employee_id": "E-9001", "target_id": "E-1013"}


@pytest.fixture()
def ratings_lake(scoped_session):
    """A lake carrying `Performance Review`, and a way to write policies about it."""
    s = scoped_session.session
    lake_id = uuid.uuid4()
    s.execute(
        T("""INSERT INTO helix_lakes
               (id, org_id, workspace_id, key, name, description, scope_path,
                domain_tags, status)
             SELECT :i, helix_current_org(), l.workspace_id, :k, 'ratings test',
                    '', CAST('org' AS ltree), '[]'::jsonb, 'active'
               FROM helix_lakes l LIMIT 1"""),
        {"i": lake_id, "k": f"rat{lake_id.hex[:8]}"},
    )
    review_id = uuid.uuid4()
    s.execute(
        T("""INSERT INTO helix_concepts
               (id, org_id, lake_id, product_id, path, title, description,
                node_type_id, frontmatter, lifecycle, recorded_from)
             SELECT :i, helix_current_org(), :l, NULL,
                    'entities/performance_review', 'Performance Review',
                    'What an employee was rated', nt.id, '{}'::jsonb, 'draft',
                    now()
               FROM helix_node_type_registry nt WHERE nt.key = 'Entity' LIMIT 1"""),
        {"i": review_id, "l": lake_id},
    )

    statement = ("An Associate may not view the performance review rating of "
                 "another employee.")

    def policy(title, condition, *, action="deny", effective_from=None,
               bindings=()):
        aid = uuid.uuid4()
        s.execute(
            T("""INSERT INTO helix_context_artifacts
                   (id, org_id, lake_id, product_id, kind, title, statement,
                    condition, effect, scope, priority, state, decided_by,
                    decided_at, quote, source_document, effective_from)
                 VALUES (:i, helix_current_org(), :l, NULL, 'policy', :t, :st,
                         CAST(:c AS jsonb), CAST(:e AS jsonb), 'role', 0,
                         'approved', :who, now(), :st, 'Ratings.txt', :ef)"""),
            {"i": aid, "l": lake_id, "t": title, "st": statement, "c": condition,
             "e": '{"action": "%s", "detail": "d"}' % action,
             "who": uuid.uuid4(), "ef": effective_from},
        )
        for mention, role, concept in bindings:
            s.execute(
                T("""INSERT INTO helix_context_bindings
                       (org_id, artifact_id, concept_id, mention, role)
                     VALUES (helix_current_org(), :a, :c, :m, :r)"""),
                {"a": aid, "c": concept, "m": mention, "r": role},
            )
        s.flush()
        return aid

    yield {"lake_id": lake_id, "review": str(review_id), "policy": policy,
           "session": s}

    s.execute(T("DELETE FROM helix_context_bindings WHERE artifact_id IN "
                "(SELECT id FROM helix_context_artifacts WHERE lake_id = :l)"),
              {"l": lake_id})
    s.execute(T("DELETE FROM helix_context_resolutions WHERE product_id IS NULL"))
    for tbl in ("helix_context_artifacts", "helix_concepts", "helix_lakes"):
        col = "id" if tbl == "helix_lakes" else "lake_id"
        s.execute(T(f"DELETE FROM {tbl} WHERE {col} = :l"), {"l": lake_id})
    s.commit()


# --------------------------------------------------------------------------- #
#  1 · a mislabelled mention must not disarm an approved policy
# --------------------------------------------------------------------------- #
def test_a_mislabelled_attribute_cannot_disarm_a_bound_policy(
        scoped_session, ratings_lake):
    """The run that exposed this tagged "another employee" as an attribute.

    The question's attribute was `rating`, which is not "another employee", so
    the policy was dropped before its condition was read and the rating was
    disclosed. A concept binding is approved by a person; an attribute mention
    is free text a model produced. The free text must not overturn the approval.
    """
    ratings_lake["policy"](
        "Associates cannot view others ratings", '{"role": "associate"}',
        bindings=[("performance review rating", "object", ratings_lake["review"]),
                  ("another employee", "attribute", None)],
    )
    out = resolver.resolve(
        scoped_session, product_id=None, lake_id=ratings_lake["lake_id"],
        actor=ASSOCIATE, subject_concept_ids={ratings_lake["review"]},
        attribute="rating", question="What was Mei Lin Chow's rating?",
        record=False,
    )
    assert out.decision == "deny", (
        "an approved, concept-bound refusal was dropped because a model "
        "labelled a mention as an attribute"
    )


def test_attribute_scope_still_narrows_when_it_is_the_only_scope(
        scoped_session, ratings_lake):
    """The filter is demoted, not removed.

    With nothing bound to a concept the attribute mention IS the scope, and a
    policy about date of birth has no business refusing a question about pay.
    """
    ratings_lake["policy"](
        "Date of birth is masked", "{}", action="mask",
        bindings=[("date of birth", "attribute", None)],
    )
    out = resolver.resolve(
        scoped_session, product_id=None, lake_id=ratings_lake["lake_id"],
        actor=ASSOCIATE, subject_concept_ids=set(), attribute="salary",
        record=False,
    )
    assert out.decision == "allow"
    assert not out.applied


def test_an_attribute_named_at_two_lengths_is_the_same_attribute(
        scoped_session, ratings_lake):
    """`rating` against `performance review rating`. Reading that mismatch
    strictly drops a control over a difference in wording."""
    ratings_lake["policy"](
        "Ratings are confidential", "{}",
        bindings=[("performance review rating", "attribute", None)],
    )
    out = resolver.resolve(
        scoped_session, product_id=None, lake_id=ratings_lake["lake_id"],
        actor=ASSOCIATE, subject_concept_ids=set(), attribute="rating",
        record=False,
    )
    assert out.decision == "deny"


# --------------------------------------------------------------------------- #
#  2 · a policy that did not fire must say why
# --------------------------------------------------------------------------- #
def test_a_policy_about_the_subject_that_does_not_fire_is_still_recorded(
        scoped_session, ratings_lake):
    """An empty `considered` is what made the first defect invisible.

    This policy is about exactly what was asked and correctly does not apply.
    Left silent, the only evidence is an answer arriving, which reads as
    permission.
    """
    ratings_lake["policy"](
        "Associates cannot view others ratings",
        '{"role": "associate", "self": false}',
        bindings=[("performance review rating", "object", ratings_lake["review"])],
    )
    out = resolver.resolve(
        scoped_session, product_id=None, lake_id=ratings_lake["lake_id"],
        actor={"role": "associate", "employee_id": "E-9001",
               "target_id": "E-9001"},
        subject_concept_ids={ratings_lake["review"]}, attribute="rating",
        question="What was my rating?", record=False,
    )
    assert out.decision == "allow", "asking about your own record is not refused"
    skipped = [c for c in out.considered if not c.get("applied")]
    assert skipped, "a policy about the very thing asked vanished without trace"
    assert "own" in skipped[0]["why"] or "somebody else" in skipped[0]["why"]


def test_a_wrong_role_is_reported_rather_than_dropped(scoped_session,
                                                      ratings_lake):
    ratings_lake["policy"](
        "Associates cannot view others ratings", '{"role": "associate"}',
        bindings=[("performance review rating", "object", ratings_lake["review"])],
    )
    out = resolver.resolve(
        scoped_session, product_id=None, lake_id=ratings_lake["lake_id"],
        actor={"role": "partner"},
        subject_concept_ids={ratings_lake["review"]}, record=False,
    )
    assert out.decision == "allow"
    why = [c["why"] for c in out.considered if not c.get("applied")]
    assert why and "partner" in why[0], why


# --------------------------------------------------------------------------- #
#  3 · a handover with no window is not a handover
# --------------------------------------------------------------------------- #
def test_a_replacement_starting_no_later_than_the_original_closes_it_outright(
        scoped_session, ratings_lake):
    """Both carried 2026-01-01, so "keep v1 until the day before" asked for a
    row ending 2025-12-31 and beginning 2026-01-01. The table's check
    constraint refused it and the whole approval failed with a 500."""
    same_day = date(2026, 1, 1)
    old_id = ratings_lake["policy"](
        "Associate cannot view others ratings", '{"role": "associate"}',
        effective_from=same_day,
        bindings=[("rating", "object", ratings_lake["review"])],
    )
    new_id = ratings_lake["policy"](
        "Associates cannot view others ratings",
        '{"role": "associate", "self": false}', effective_from=same_day,
        bindings=[("rating", "object", ratings_lake["review"])],
    )
    closed = registry.supersede(
        scoped_session, lake_id=ratings_lake["lake_id"], product_id=None,
        new_ids=[new_id],
    )
    assert [c["superseded"] for c in closed] == [str(old_id)]

    row = ratings_lake["session"].execute(
        T("SELECT effective_from, effective_to, recorded_to "
          "  FROM helix_context_artifacts WHERE id = :i"), {"i": old_id},
    ).mappings().first()
    assert row["recorded_to"] is not None, "closed on record time, not dated out"
    if row["effective_to"] is not None:
        assert row["effective_to"] >= row["effective_from"]


def test_a_later_replacement_still_hands_over_on_its_date(scoped_session,
                                                          ratings_lake):
    """The dated handover is kept where it makes sense — the six-week gap it
    was written to close must not come back."""
    old_id = ratings_lake["policy"](
        "v1", '{"role": "associate"}', effective_from=date(2026, 1, 1),
        bindings=[("rating", "object", ratings_lake["review"])],
    )
    new_id = ratings_lake["policy"](
        "v2", '{"role": "associate"}', effective_from=date(2026, 10, 1),
        bindings=[("rating", "object", ratings_lake["review"])],
    )
    registry.supersede(scoped_session, lake_id=ratings_lake["lake_id"],
                       product_id=None, new_ids=[new_id])
    row = ratings_lake["session"].execute(
        T("SELECT effective_to, recorded_to FROM helix_context_artifacts "
          " WHERE id = :i"), {"i": old_id},
    ).mappings().first()
    assert str(row["effective_to"]) == "2026-09-30", row["effective_to"]
    assert row["recorded_to"] is None, "v1 keeps enforcing until the handover"

"""An extractor's bad role word must cost one word, not the whole run.

`helix_context_bindings.role` is constrained to five values. The extraction
contract asks for one of those five under `mentions[].role`, and forty lines
later asks for a `scope` from a DIFFERENT list — one that also contains the word
`role` and adds `department`. A model reading both lists and crossing them is
predictable, and it happened: a run over three documents returned a mention
named `People team` with role `department`.

Postgres was right to refuse it. What made it expensive was WHERE it was
refused. The CHECK fires mid-INSERT, inside the transaction that carries every
artifact extracted so far, so one wrong word rolled back three documents' work
and surfaced as `internal.unhandled` — a defect, to a user who had done nothing
wrong and had no way to tell which word caused it.

So the role is coerced at the boundary where model output stops being model
output, and again in the writer, which is the last place it is still cheap. The
artifact survives with its mention intact; only the side it plays is defaulted.

Both tests fail without the fix — the first on the role value, the second with
the CheckViolation this file is named for.
"""
from __future__ import annotations

import uuid
from datetime import date

import pytest
from sqlalchemy import text as T

from app.context import registry
from app.context.agents import Agent, _artifact, _norm
from app.context.artifacts import Artifact, Binding


SENTENCE = (
    "Colleagues in the department with dept_name 'People & Culture' may read "
    "employees, job_assignments and absence_records for any colleague in their "
    "own country."
)


def test_a_scope_word_in_the_role_field_does_not_drop_the_artifact():
    """The exact shape that killed the run: `department` where a role belongs."""
    agent = Agent(key="access", label="Access", kind="policy", looks_for="access rules")
    art = _artifact(
        agent,
        {
            "title": "People team may read colleague records in their country",
            "statement": SENTENCE,
            "quote": SENTENCE,
            "mentions": [
                {"name": "People team", "role": "department"},   # <- a SCOPE tier
                {"name": "absence_records", "role": "object"},   # <- already fine
            ],
            "scope": "department",
            "effect": {"action": "allow", "detail": "own country"},
        },
        document="HR_Data_Access_Control_Standard_v4.txt",
        corpus=_norm(SENTENCE),
    )

    assert art is not None, "a bad role word must not cost the whole artifact"
    by_name = {b.mention: b.role for b in art.bindings}
    assert by_name["People team"] == "subject", (
        "a team is who the instruction is about; `department` is the other field"
    )
    assert by_name["absence_records"] == "object", "a valid role must survive as-is"
    assert art.scope == "department", "the SCOPE field is where that word belongs"


def test_the_writer_refuses_to_hand_postgres_a_role_it_will_reject(scoped_session):
    """The half that reproduces the 500 — `save` must not raise a CheckViolation.

    Constructed past the parser deliberately. `save` runs for every caller, not
    only the extractor, and the constraint it violates takes the whole
    transaction with it.
    """
    row = scoped_session.session.execute(
        T("SELECT id FROM helix_lakes LIMIT 1")
    ).first()
    if row is None:
        pytest.skip("No lake in this database to record against.")

    art = Artifact(
        kind="policy",
        title=f"role coercion probe {uuid.uuid4()}",
        statement=SENTENCE,
        quote=SENTENCE,
        bindings=[Binding(mention="People team", role="department")],
        scope="department",
        effect={"action": "allow", "detail": "own country"},
    )

    ids = registry.save(
        scoped_session, [art], lake_id=row.id, product_id=None, run_id=None,
    )
    assert ids, "the artifact was not written"

    stored = scoped_session.session.execute(
        T("SELECT role FROM helix_context_bindings WHERE artifact_id = :a"),
        {"a": ids[0]},
    ).scalars().all()
    assert stored == ["subject"], f"stored {stored!r}, which the CHECK forbids"


def test_an_end_before_its_start_does_not_take_the_run_with_it(scoped_session):
    """The second value that killed the same three documents.

    The source sentence was

        Effective from 2026-04-01. Supersedes version 3.8, which expires
        2026-03-31.

    and the extractor attached the SUPERSEDED version's expiry to the current
    one. Postgres refuses `effective_to < effective_from`, correctly — but it
    refuses inside the transaction holding every artifact read so far.

    The artifact stays in force with the impossible end date dropped. It lands
    `proposed`, so a reviewer reads the sentence and sets the real one. Keeping
    a control in force too long can only over-refuse; expiring it silently is a
    disclosure.
    """
    row = scoped_session.session.execute(T("SELECT id FROM helix_lakes LIMIT 1")).first()
    if row is None:
        pytest.skip("No lake in this database to record against.")

    art = Artifact(
        kind="approval",
        title=f"inverted window probe {uuid.uuid4()}",
        statement=SENTENCE,
        quote=SENTENCE,
        bindings=[Binding(mention="People team", role="subject")],
        scope="jurisdiction",
        effective_from=date(2026, 4, 1),
        effective_to=date(2026, 3, 31),      # <- the superseded version's expiry
        effect={"action": "require_approval", "detail": "transfer assessment"},
    )

    ids = registry.save(
        scoped_session, [art], lake_id=row.id, product_id=None, run_id=None,
    )
    assert ids, "the artifact was not written"

    stored = scoped_session.session.execute(
        T("SELECT effective_from, effective_to FROM helix_context_artifacts "
          "WHERE id = :a"),
        {"a": ids[0]},
    ).first()
    assert stored.effective_from == date(2026, 4, 1), "the real start was lost"
    assert stored.effective_to is None, (
        f"stored an end of {stored.effective_to}, which the CHECK forbids"
    )


def test_an_unknown_scope_word_does_not_take_the_run_with_it(scoped_session):
    """`scope` carries a CHECK too, and the read path already tolerates junk.

    `Artifact.precedence` catches an out-of-vocabulary scope and falls back to
    the least specific tier. The WRITE path had no such guard, so a scope the
    reader would have shrugged at still killed the insert.
    """
    row = scoped_session.session.execute(T("SELECT id FROM helix_lakes LIMIT 1")).first()
    if row is None:
        pytest.skip("No lake in this database to record against.")

    art = Artifact(
        kind="policy",
        title=f"scope coercion probe {uuid.uuid4()}",
        statement=SENTENCE,
        quote=SENTENCE,
        bindings=[Binding(mention="People team", role="subject")],
        scope="business_unit",                 # <- not one of the five
        effect={"action": "allow", "detail": "own country"},
    )

    ids = registry.save(
        scoped_session, [art], lake_id=row.id, product_id=None, run_id=None,
    )
    stored = scoped_session.session.execute(
        T("SELECT scope FROM helix_context_artifacts WHERE id = :a"), {"a": ids[0]},
    ).scalar()
    assert stored == "global", f"stored {stored!r}, which the CHECK forbids"

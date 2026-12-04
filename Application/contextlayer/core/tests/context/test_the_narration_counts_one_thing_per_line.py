"""The run's own account of itself must be true and in consistent units.

A real run over three documents narrated:

    Bound 1/127 to the model; 126 left over.
    Synthesis agent reading 168 unmatched mention(s).
    Synthesis bound 229 more.

Three lines, three different units, and the first one wrong. `1` counted
artifacts in which EVERY mention resolved — and almost every artifact carries a
mention no product models ("another employee", "line manager", "team
meetings"), so that measure is close to a constant. 114 of those 127 artifacts
could match at runtime. `list_artifacts` already counts `enforceable` for
exactly this reason, with a comment rejecting the measure the narration was
still using.

Then `126 left over` counted artifacts, `168 unmatched` counted mentions, and
`229` counted bindings — one mention can resolve to several concepts, so it
legitimately exceeds the mentions read, and after `168` it read as an error.

A run that misreports itself is worse than one that says nothing: somebody acts
on it.
"""
from __future__ import annotations

import json
import uuid

from app.context import orchestrator


SENTENCE = (
    "An Associate may not view the compensation of another employee. "
    "Compensation means payslips and payslip_lines."
)


def _events():
    """One artifact, one resolved mention, one that names nothing modelled."""
    seen: list[tuple[str, dict]] = []

    def complete(prompt: str):
        # The synthesis pass asks a different question and gets an empty
        # answer; only the READER's reply needs to be a finding.
        if "findings" not in prompt and "mention" in prompt.lower():
            return json.dumps({"bindings": []})
        return json.dumps({"findings": [{
            "title": "Associate compensation restriction",
            "statement": SENTENCE,
            "quote": SENTENCE,
            "mentions": [
                {"name": "payslips", "role": "object"},
                {"name": "another employee", "role": "object"},
            ],
            "scope": "role",
            "effect": {"action": "deny", "detail": "another's compensation"},
        }]})

    def bind(found):
        # Stands in for the lexical matcher: `payslips` is modelled, "another
        # employee" is not — the shape every real artifact has.
        for art in found:
            for b in art.bindings:
                if b.mention == "payslips":
                    b.concept_id = uuid.uuid4()

    orchestrator.run(
        complete,
        [{"document": "HR_Data_Access_Control_Standard_v4.txt", "text": SENTENCE}],
        only=["policy"], vocabulary=[("Payslip", uuid.uuid4())], bind=bind,
        narrate=lambda phase, payload: seen.append((phase, payload)),
    )
    return dict(seen)


def test_the_bind_step_reports_what_can_match_not_what_matched_perfectly():
    bound = _events()["bound"]
    assert bound["enforceable"] == 1, (
        "an artifact with one resolved mention can match and was not counted"
    )
    assert bound["fully_bound"] == 0, "the strict measure should still be available"
    assert bound["artifacts"] == 1


def test_left_over_counts_mentions_so_the_next_line_agrees():
    events = _events()
    bound, start = events["bound"], events["synthesis_start"]
    assert bound["unmatched"] == start["mentions"], (
        f"the bind step reported {bound['unmatched']} left over and synthesis "
        f"then read {start['mentions']} — the same quantity in two units"
    )


def test_the_run_restates_where_it_ended_up():
    """The last number was a delta against a total measured before synthesis."""
    after = _events()["bound_after_synthesis"]
    assert after["artifacts"] == 1
    assert "enforceable" in after and "unmatched" in after

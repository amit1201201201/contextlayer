"""Comments and messages that described a stricter system than the code is.

The review named this as a recurring pattern, and it is the one worth taking
most seriously — because each instance reads as *completion evidence* to the next
person. A note that overstates the system is worse than a missing note: it stops
anyone from looking.

Three settled here, and the resolution differs each time, which is the point:

* **Discovery's sensitivity note** claimed "nothing has been written to a
  concept". The BUILD seeds every concept's sensitivity from that suggestion. The
  behaviour is the safe one — ignoring the suggestion would let a column the
  rules flagged as `pii` arrive as `internal` — so the NOTE was corrected, not
  the code.
* **The upload route** told anyone hitting its 200-file cap that a mounted share
  "has no upload limit at all". True and misleading: nothing is uploaded, but the
  connector that READS the share stops at 2,000 objects. So the advice now names
  the alternative's own limits, imported rather than restated.
* **A 60-second model timeout** survived in `autopilot/extract.py` after
  `graph/induct.py` had measured that exact value failing on a reasoning model.
  Here the CODE was wrong and the note elsewhere was right.
"""

from __future__ import annotations

import ast
import inspect
import textwrap


def _body(fn) -> str:
    """Source with comments and the docstring stripped.

    Necessary here more than anywhere: every test in this module asserts that
    some piece of PROSE no longer appears, and each fix explains what it
    replaced by quoting the old wording. Matching raw source finds the
    explanation and fails — the exact trap this suite exists to catch, sprung by
    the test written to catch it.
    """
    src = textwrap.dedent(inspect.getsource(fn))
    tree = ast.parse(src)
    node = tree.body[0]
    if (node.body and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)):
        node.body = node.body[1:]
    return ast.unparse(tree)


class TestSensitivityNoteMatchesTheBuild:
    def test_the_note_no_longer_denies_that_the_build_uses_it(self):
        """REGRESSION: it said "Nothing has been written to a concept" while
        `compile_stages` seeds `sensitivity` from the suggestion at three
        separate writes. A reader who believed the note would think a steward
        had classified every concept they saw."""
        from app.api import build_routes

        assert "Nothing has been written to a concept." not in _body(
            build_routes.discover_connection)

    def test_the_note_says_what_the_build_actually_does(self):
        from app.api import build_routes

        assert "seeds each concept's sensitivity" in _body(
            build_routes.discover_connection)

    def test_the_behaviour_is_unchanged_and_still_fails_safe(self):
        """Deliberately NOT changed. Ignoring the suggestion would under-classify
        by default, which is the failure that actually costs something."""
        from app.graph import compile_stages

        src = inspect.getsource(compile_stages)
        assert src.count('obj.suggested_sensitivity or "internal"') >= 3

    def test_the_default_is_internal_never_public(self):
        from app.graph import compile_stages

        src = inspect.getsource(compile_stages)
        assert 'suggested_sensitivity or "public"' not in src


class TestUploadAdviceNamesTheAlternativesLimits:
    def test_it_no_longer_claims_the_share_has_no_limit(self):
        """Somebody escaping a 200-file ceiling would drop 3,000 files onto a
        share and silently get the first 2,000 — worse than the refusal they
        were escaping, and discovered much later."""
        from app.api import upload_routes

        assert "no upload limit at all" not in _body(upload_routes.upload_documents)

    def test_it_states_the_connector_caps(self):
        from app.api import upload_routes

        body = _body(upload_routes.upload_documents)
        assert "_files.MAX_FILES" in body
        assert "_files.MAX_BYTES" in body

    def test_the_numbers_are_imported_not_restated(self):
        """A second copy would drift from the caps it describes — which is the
        defect being fixed, reintroduced in the fix."""
        from app.api import upload_routes

        src = inspect.getsource(upload_routes)
        assert "from ..connect import files as _files" in src

    def test_the_advice_reflects_the_real_values(self):
        from app.connect import files

        assert files.MAX_FILES == 2_000
        assert files.MAX_BYTES == 64 * 1024 * 1024


class TestModelTimeoutsMatchWhatWasMeasured:
    def test_brief_extraction_no_longer_uses_the_disproved_60s(self):
        """`graph/induct.py` carries the measurement — gpt-5-mini exceeded 60s
        on a nine-table prompt — and this call site kept the value that
        measurement disproved."""
        from app.autopilot import extract

        # The whole module, comments stripped: `timeout=60` must not appear on
        # any model call in it.
        tree = ast.parse(inspect.getsource(extract))
        code = ast.unparse(tree)
        assert "timeout=60" not in code
        assert "timeout=300" in code

    def test_a_short_output_cap_does_not_imply_a_short_request(self):
        """The reasoning happens inside the call, so wall-clock is set by the
        thinking, not by `max_tokens`."""
        from app.autopilot import extract

        src = inspect.getsource(extract)
        assert "max_tokens=700" in src, "the output cap is still tight"

    def test_the_quiet_failure_is_documented_where_it_happens(self):
        """A timeout surfaces as `fallback_reason`, which this function turns
        into a RuntimeError that `extract_brief` deliberately swallows — so a
        working model that merely thought for 70 seconds silently degraded the
        brief to pattern matching."""
        from app.autopilot import extract

        src = inspect.getsource(extract)
        assert "swallow" in src.lower()

    def test_the_measured_value_is_used_by_the_induction_path_too(self):
        """One number, one reason. If these diverge again the next reviewer
        cannot tell which is deliberate."""
        from app.graph import induct

        assert "timeout=300" in _body(induct.completer)

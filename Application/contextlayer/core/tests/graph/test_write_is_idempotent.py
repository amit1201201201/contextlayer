"""A build that changed nothing must write nothing — and must not undo a human.

**The defect.** `content_hash` is documented as "a stable digest of what a
concept *says*", and it hashed the whole frontmatter — including
`generated.at`, which EXTRACT stamps with `datetime.now()` on every run. So the
digest of an unchanged concept differed on every build and the no-op guard could
never fire. Not rarely: **never**, for any concept, on any build. Measured on the
reference lake before the fix: three builds that changed nothing had produced
three versions of all 36 concepts.

Two harms, and the second is why this is filed as a governance defect rather
than a performance one:

* **Churn.** Every build superseded every concept, wrote a revision row and a
  ledger entry, and re-embedded. "What changed since the last build" was
  unanswerable because everything had.
* **A steward's decision was silently reverted.** `sensitivity_upgrade` raises a
  concept's sensitivity in place. The next build wrote a fresh row carrying the
  machine's suggestion, with no conflict and no notice — so the human override
  lasted exactly until the next compile, and the discovery note promising "a
  steward can change it in Atlas" was not true.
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


def _fm(at: str, by: str = "process:extract/postgres") -> dict:
    return {"resource": "src:public.t", "generated": {"by": by, "at": at}}


class TestTheWriteClockIsNotContent:
    def test_the_same_concept_written_twice_hashes_the_same(self):
        """REGRESSION. This is the whole finding: two builds an hour apart
        produced different digests for identical content."""
        from app.graph.repository import content_hash

        a = content_hash(_fm("2026-08-16T10:00:00Z"), "body")
        b = content_hash(_fm("2026-08-17T23:59:59Z"), "body")
        assert a == b

    def test_a_changed_body_still_hashes_differently(self):
        """The guard must not become a blanket 'never write'."""
        from app.graph.repository import content_hash

        assert content_hash(_fm("t"), "body") != content_hash(_fm("t"), "body two")

    def test_a_changed_extractor_version_still_hashes_differently(self):
        """`generated.by` names the extractor and connector version. A library
        upgrade that changes extraction MUST raise a diff over the affected
        documents rather than producing hundreds of unexplained identical
        rows — only the clock is noise."""
        from app.graph.repository import content_hash

        assert content_hash(_fm("t"), "b") != content_hash(
            _fm("t", by="process:extract/postgres@2"), "b")

    def test_other_frontmatter_still_counts(self):
        from app.graph.repository import content_hash

        a = _fm("t")
        b = dict(a, summary="new summary")
        assert content_hash(a, "x") != content_hash(b, "x")

    def test_only_the_write_clock_is_excluded(self):
        """Deliberately tiny. `verified.at` is when a HUMAN verified — a real
        change in trust — and `sources[].last_modified` is a fact about the
        source. A blanket 'drop every `at`' would erase both."""
        from app.graph.repository import _VOLATILE_PATHS

        assert _VOLATILE_PATHS == (("generated", "at"),)

    def test_a_human_verification_time_still_changes_the_digest(self):
        from app.graph.repository import content_hash

        a = {"verified": {"by": "human:x", "at": "2026-01-01"}}
        b = {"verified": {"by": "human:x", "at": "2026-06-01"}}
        assert content_hash(a, "") != content_hash(b, "")

    def test_stripping_does_not_mutate_the_callers_dict(self):
        """`write_concept` uses the frontmatter it hashed to build the row. A
        digest helper that removed a field in place would silently drop
        `generated.at` from every stored concept."""
        from app.graph.repository import content_hash

        fm = _fm("2026-08-16T10:00:00Z")
        content_hash(fm, "b")
        assert fm["generated"]["at"] == "2026-08-16T10:00:00Z"

    def test_a_missing_generated_block_is_not_an_error(self):
        from app.graph.repository import content_hash

        assert content_hash({"resource": "x"}, "b")
        assert content_hash({}, "b")
        assert content_hash({"generated": "not-a-dict"}, "b")


class TestAMachineRewriteNeverLowersSensitivity:
    def test_a_stewards_raise_survives_a_rewrite(self):
        """The steward operation is literally called "Raise sensitivity". A
        build that rewrote the body put the machine's suggestion back."""
        from app.graph.repository import _most_restrictive

        assert _most_restrictive("pii", "internal") == "pii"

    def test_new_evidence_may_still_raise_it(self):
        """One-directional, not frozen: a later extraction can reveal PII that
        was not visible before."""
        from app.graph.repository import _most_restrictive

        assert _most_restrictive("internal", "pii") == "pii"

    def test_an_unregistered_class_wins(self):
        """Failing open on a tag nobody registered is how a new label becomes a
        leak, and this decision becomes durable on the write path."""
        from app.graph.repository import _most_restrictive

        assert _most_restrictive("restricted_new", "public") == "restricted_new"
        assert _most_restrictive("public", "restricted_new") == "restricted_new"

    def test_it_uses_the_same_order_as_the_gateway(self):
        """Two orderings of one vocabulary is how a concept comes to be readable
        by a policy meant to exclude it."""
        from app.gateway.pep import MaskingPolicy
        from app.graph.repository import _SENSITIVITY_ORDER

        assert _SENSITIVITY_ORDER == MaskingPolicy._ORDER

    def test_the_write_path_uses_it(self):
        from app.graph import repository

        body = _body(repository.write_concept)
        assert "_most_restrictive(" in body
        assert "'sens': effective_sensitivity" in body

    def test_a_brand_new_concept_takes_the_spec_value(self):
        """There is nothing to preserve on a create."""
        from app.graph.repository import _most_restrictive

        assert _most_restrictive(None, "internal") == "internal"

    def test_the_preservation_happens_before_the_insert(self):
        from app.graph import repository

        body = _body(repository.write_concept)
        assert body.index("_most_restrictive(") < body.index("INSERT INTO helix_concepts")

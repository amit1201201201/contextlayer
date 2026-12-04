"""The two scope predicates are different on purpose, and must stay different.

This is the single easiest thing to get wrong in the product-scoping work, and
the failure is silent both ways round. Two gates ask what looks like the same
question and need opposite answers:

* **The MEDIATE gate** (`runner._finish_after_mediate`, and its re-read in
  `resume`) guards a WRITE. It must cover exactly the set UNIFY goes on to
  consume, and `compile_stages.unify` consumes
  `product_id IS NOT DISTINCT FROM :pid`. Written wider, a product's build
  blocks on questions its own UNIFY would never apply.

* **The render gate** (`compile_routes._open_questions`) guards an ARTIFACT,
  and a product's bundle *embeds both layers* — the renderer resolves
  `product_id = :p OR product_id IS NULL`. Written narrower, Helix ships a
  bundle whose inherited shared concepts sit under a merge nobody approved, and
  that bundle leaves the building.

  That predicate used to live in `method_okf._render`, which no longer exists as
  an assembly: the two renderers were collapsed onto
  `okf.exporter.bundle_for_lake`, which reuses `graph.api._layer_predicate`.
  The justification is unchanged and the citation now points somewhere real —
  a docstring naming deleted code is a confident lie about the thing it is
  meant to explain.

So "make them consistent" is exactly the wrong instinct, and a tidy-up that
unified them would reintroduce one of the two bugs while looking like a
cleanup. These tests assert the shapes against source, with the reasoning
attached, so that change fails here first.

Source-level and DB-free on purpose: this guards the SQL that is written, not
the rows a particular database happens to hold.
"""
from __future__ import annotations

import ast
import inspect
import re
import sys
import textwrap
from pathlib import Path

import pytest

CORE = Path(__file__).resolve().parents[2]
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from app.api import compile_routes, reconcile_routes  # noqa: E402
from app.autopilot import runner  # noqa: E402

pytestmark = pytest.mark.conformance

EXACT_LAYER = "product_id IS NOT DISTINCT FROM"
OVERLAY = re.compile(r"product_id IS NULL OR\s+product_id = ")


def _src(fn) -> str:
    """The function's CODE — docstring and comments removed.

    Two reasons, both of which made the first version of these tests report the
    opposite of the truth:

    * Each gate's docstring *quotes the predicate it must not use*, while
      explaining why. Matching raw source therefore found the explanation and
      concluded the wrong predicate was in force.
    * The SQL is written as adjacent string literals across several lines, so a
      regex spanning `SELECT ... FROM` hit the quote characters between them.
      Python folds implicit concatenation at parse time, so round-tripping
      through `ast` yields one literal and the regex works on the real string.
    """
    src = textwrap.dedent(inspect.getsource(fn))
    node = ast.parse(src).body[0]
    body = getattr(node, "body", [])
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        node.body = body[1:]
    return ast.unparse(node)


# --------------------------------------------------------------------------- #
#  The write gate — exact layer
# --------------------------------------------------------------------------- #
def test_the_mediate_gate_is_exact_layer():
    """It must match what UNIFY consumes, not what a bundle embeds."""
    src = _src(runner._finish_after_mediate)
    assert EXACT_LAYER in src, (
        "the MEDIATE gate lost its exact-layer predicate. Filtering on lake_id "
        "alone makes Product A's unanswered question pause Product B's build."
    )
    assert not OVERLAY.search(src), (
        "the MEDIATE gate has been widened to the overlay form. It would then "
        "block on shared-layer questions its own UNIFY never applies."
    )


def test_the_resume_gate_matches_the_mediate_gate():
    """Deliberately a second statement, deliberately the same predicate.

    It is a re-read on a later transaction — confirming the human left nothing
    open before UNIFY writes. Textual identity is the goal; a single shared
    call site is not, because these are two reads at two moments.
    """
    src = _src(runner.resume)
    assert EXACT_LAYER in src


def test_resume_selects_product_id_before_filtering_on_it():
    """Ordering bug with a loud failure, guarded so it stays loud.

    The gate reads `job.product_id`. If the SELECT above it is not widened
    first, that attribute does not exist on the row and the resume raises
    AttributeError — on the path a human reaches by clicking Resume.
    """
    src = _src(runner.resume)
    select = re.search(r"SELECT ([^\"']*?)FROM helix_jobs", src, re.S)
    assert select, "could not find the job SELECT in resume()"
    assert "product_id" in select.group(1), (
        "resume() filters on job.product_id but does not select it."
    )


# --------------------------------------------------------------------------- #
#  The artifact gate — overlay
# --------------------------------------------------------------------------- #
def test_the_render_gate_is_the_overlay():
    src = _src(compile_routes._open_questions)
    assert OVERLAY.search(src), (
        "the render gate lost its overlay predicate. A product bundle embeds "
        "the shared layer, so an unsettled shared merge must still block it."
    )
    assert EXACT_LAYER not in src, (
        "the render gate has been narrowed to exact-layer. Helix would ship a "
        "bundle containing inherited concepts under a merge nobody approved."
    )


def test_the_two_gates_do_not_share_a_predicate():
    """The assertion that stops a well-meaning refactor.

    If someone lifts one predicate into a helper and points both gates at it,
    one of the two bugs comes back — and which one depends on which predicate
    they kept.
    """
    write_gate = _src(runner._finish_after_mediate)
    artifact_gate = _src(compile_routes._open_questions)
    assert (EXACT_LAYER in write_gate) and (EXACT_LAYER not in artifact_gate)
    assert OVERLAY.search(artifact_gate) and not OVERLAY.search(write_gate)


def test_the_post_resume_render_door_is_guarded():
    """The hole the MEDIATE fix opens, and the guard that closes it.

    Narrowing resume to exact-layer lets a Product B resume pass while a
    lake-shared merge is unsettled — and the render that follows mints an
    artifact embedding it. Before the narrowing, resume's lake-wide count
    covered this by accident.
    """
    src = _src(compile_routes.resume_compile)
    assert "_open_questions(" in src, (
        "resume_compile renders without consulting the artifact gate."
    )
    assert "method.render" in src
    assert src.index("_open_questions(") < src.index("method.render"), (
        "the guard must run BEFORE the render, or it guards nothing."
    )


# --------------------------------------------------------------------------- #
#  The queue — exact layer, because a proposal is owned work
# --------------------------------------------------------------------------- #
def test_the_conflict_queue_filters_to_one_layer():
    """A proposal is a work item owned by one layer, not overlay content.

    The overlay form would show a product operator shared-layer rows that its
    own UNIFY neither blocks on nor applies — a queue that cannot be cleared by
    clearing it.
    """
    src = _src(reconcile_routes.list_proposals)
    assert EXACT_LAYER in src
    assert not OVERLAY.search(src)
    assert "product_id" in inspect.signature(reconcile_routes.list_proposals).parameters


def test_manual_unify_writes_the_layer_it_was_asked_for():
    """Dropped as harmless while no product route reached it — then mounted.

    Adding the Conflicts face to the product Atlas gives a product steward an
    Apply button. Without the scope, their decisions would be written into the
    lake-shared layer where every other product inherits them.
    """
    src = _src(reconcile_routes.unify_lake)
    assert "product_id=product_id" in src.replace(" ", ""), (
        "unify_lake builds a CompileScope without the product, so a product "
        "steward's decisions land on the shared layer."
    )
    assert "product_id" in inspect.signature(reconcile_routes.unify_lake).parameters


# --------------------------------------------------------------------------- #
#  Plan/scope agreement
# --------------------------------------------------------------------------- #
def test_a_plan_cannot_be_compiled_into_another_product():
    """Approval is given for a LAYER and does not travel.

    Every concept written would be individually well-formed, so nothing
    downstream flags it: the reviewer finds plausible content in the wrong
    product, months later.
    """
    src = _src(runner.start_run)
    assert "plan_scope_mismatch" in src
    assert "target_product_id" in src


# --------------------------------------------------------------------------- #
#  Threads — a spine, so exact layer; and the brief gate it feeds
# --------------------------------------------------------------------------- #
def test_the_thread_resolver_is_exact_layer():
    """A product must NOT inherit the lake's thread.

    The overlay form is the defect here rather than the fix. Two products
    resolving to one thread meant Product B's plan draft superseded Product A's
    *approved* plan — `plan.draft` supersedes by `WHERE thread_id = :t` — and
    A's next compile then refused a plan it had already signed off.
    """
    from app.autopilot import threads

    src = _src(threads._current_row)
    assert EXACT_LAYER in src
    assert not OVERLAY.search(src), (
        "the thread resolver was widened to the overlay form, which puts the "
        "lake's conversation and brief history into a product's cockpit."
    )


def test_opening_a_thread_stamps_its_layer():
    from app.autopilot import threads

    src = _src(threads.open_thread)
    assert "product_id" in src, "open_thread writes a thread with no layer"


def test_the_brief_gate_asks_the_source_ladder():
    """It must not hand-roll the question, and must not read the body.

    The original gate was an org-wide count with NO parameter dict at all —
    every active connection anywhere in the organisation — which then reported
    a `lake_id` the query never touched. `resolve_sources` is the one ladder
    that knows product → lake → nothing, and delegating is what preserves the
    inheritance step a re-inlined predicate reliably forgets.
    """
    from app.autopilot import threads

    src = _src(threads.post_brief)
    assert "resolve_sources" in src
    assert "helix_connections" not in src, (
        "post_brief is hand-rolling the source gate again instead of asking "
        "the ladder that owns the question."
    )
    assert "disappeared_at IS NULL" in src, (
        "the discovered-object check must exclude vanished objects, or a "
        "connection whose objects have all gone satisfies the gate forever."
    )


def test_the_brief_body_does_not_carry_a_product():
    """The rejected pattern, asserted so it cannot come back.

    A brief DERIVES its layer from the thread it is posted to. Accepting one in
    the body would be lake-scoped-route-with-identity-smuggled-in — the exact
    shape this correction exists to remove.
    """
    from app.api.routes import BriefPost

    assert "product_id" not in BriefPost.model_fields, (
        "BriefPost gained product_id. The thread already knows the layer; "
        "taking it from the body lets a caller assert a scope the path never "
        "authenticated."
    )


def test_the_scope_mismatch_error_is_its_own_code():
    """Not `invalid_action`, which is reconciliation's.

    Reusing it would remediate a compile-scope problem with "Choose map,
    keep_distinct or park" — another subsystem's instructions.
    """
    from app.errors import plan_scope_mismatch

    err = plan_scope_mismatch(details={})
    assert err.code == "autopilot.plan.scope_mismatch"
    assert err.status == 409
    assert "map" not in (err.remediation or "").lower()

"""The six stages of a product build, and nothing about how they are scheduled.

Every stage has the same shape — ``(scoped, job_id) -> dict`` — and reads what
it needs from its own job row. That is the seam: `executor.py` drives them with
FastAPI ``BackgroundTasks`` today, and P5 replaces that with a leased
``helix_worker`` by re-pointing one function, without touching anything here.

**Two of the eight named stages are absorbed rather than dropped.** `propose`
and `verify` are internal passes of `engine.synthesize` — `verify._canonical`
is coupled to the pass output, so invoking them separately would mean forking
the engine. They are *reported* through the engine's own `stages` list rather
than silently folded away. `render` is likewise the tail of
`method.compile`, so there is no separate render stage; giving it one would
mint a second bundle generation for a single settlement.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any, Callable

from sqlalchemy import text as sqltext

from . import narrate
from .pack import write_pack

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: How many 2000-row slices INDEX will run before stopping and saying so. A cap
#: rather than an unbounded loop: an estate large enough to exceed it should be
#: told, not silently half-embedded on every build.
MAX_INDEX_SLICES = 20


def job_row(scoped: "TenantSession", job_id: uuid.UUID):
    """The build's own row — the only input a stage is given."""
    row = scoped.session.execute(
        sqltext(
            "SELECT id, lake_id, product_id, payload, state, acting_user_id "
            "FROM helix_jobs WHERE id = :j"
        ),
        {"j": job_id},
    ).first()
    if row is None:
        raise RuntimeError(f"build job {job_id} vanished mid-run")
    return row


def _merge_payload(scoped: "TenantSession", job_id: uuid.UUID, patch: dict[str, Any]) -> None:
    """Merge keys into the job payload.

    Top-level rather than nested under a `build` key for `plan_id`,
    `thread_id` and `connection_ids`, because `runner.execute` rebuilds its
    `CompileScope` from exactly those top-level names.
    """
    import json  # noqa: PLC0415

    scoped.session.execute(
        sqltext(
            "UPDATE helix_jobs SET payload = COALESCE(payload,'{}'::jsonb) || CAST(:p AS jsonb) "
            " WHERE id = :j"
        ),
        {"j": job_id, "p": json.dumps(patch, default=str)},
    )


def _actor(row):
    from .. import ledger  # noqa: PLC0415

    return (
        ledger.Actor.user(row.acting_user_id)
        if row.acting_user_id
        else ledger.Actor.process("build")
    )


# --------------------------------------------------------------------------- #
#  1 · PROFILE
# --------------------------------------------------------------------------- #
def profile(scoped: "TenantSession", job_id: uuid.UUID) -> dict[str, Any]:
    """Read the estate, and refuse early if there is nothing to model.

    Ships FIRST, before the plan, because it reads `helix_discovered_objects` —
    which *discovery* populates, not the compile. It is the honest preflight for
    two refusals that would otherwise surface as mid-job exceptions three
    minutes in: an empty plan, and the ontology engine's "no discovered
    structure to model".
    """
    from ..graph.ontology_engine import profile as profile_mod  # noqa: PLC0415

    row = job_row(scoped, job_id)
    prof = profile_mod.build(
        scoped, lake_id=row.lake_id, product_id=row.product_id
    )

    tables = len(prof.tables or [])
    passages = len(prof.passages or [])
    docs = len(prof.documents or [])

    # THE REFUSAL IS "NOTHING TO MODEL", NOT "NO TABLES".
    #
    # This raised whenever `tables` was zero, which made a DOCUMENT-ONLY product
    # unbuildable through the standard lifecycle — a folder of policies with no
    # database could not get past the first stage, even though the ontology
    # engine proposes document-grounded concepts perfectly well and the
    # remaining stages read passages by the same interface they read tables.
    #
    # **Discovered documents, not passages.** This is a PREFLIGHT: it runs
    # before EXTRACT, so a product that has never been built has no passages
    # yet by definition, and testing for them would refuse every first build of
    # a document product — the same bug one layer over. `prof.documents` is what
    # discovery found and EXTRACT is about to read.
    if not tables and not docs:
        raise RuntimeError(
            "This product has neither a discovered table nor a discovered "
            "document in scope. Connect a source and run discovery before "
            "building — nothing after this stage can be correct with no "
            "evidence to read."
        )

    out = {
        "tables": tables,
        "passages": passages,
        "documents": docs,
        "existing_concepts": len(prof.existing or {}),
        "vocabulary_terms": len(prof.vocabulary or []),
        # Named so later stages and the build log agree on what this product
        # actually is, rather than each inferring it from a zero.
        "evidence": (
            "schema+documents" if tables and docs
            else "documents" if docs else "schema"
        ),
    }
    narrate.emit(
        scoped, job_id, phase="PROFILE", kind="phase_end",
        message=(
            f"Read {out['tables']} table(s), {out['documents']} document(s) "
            f"and {out['passages']} existing passage(s) in this product's scope."
        ),
        payload=out,
    )
    return out


# --------------------------------------------------------------------------- #
#  2 · NORMALIZE
# --------------------------------------------------------------------------- #
def normalize(scoped: "TenantSession", job_id: uuid.UUID) -> dict[str, Any]:
    """Declare what every column canonically is, before anything models it.

    Declared, not applied: the sources are read-only, so this writes the
    contract (`helix_column_normalizations`) that downstream SQL honours rather
    than rewriting a customer's data.

    **Not fatal, and that is deliberate.** A column whose currency nobody can
    name is a finding a steward must answer; it is not a reason to abandon a
    build that would otherwise produce a complete first draft. The ambiguity is
    a row and a review item, both of which outlive this job.
    """
    from ..graph.ontology_engine import mappings  # noqa: PLC0415
    from ..semantic import normalize as normalize_mod  # noqa: PLC0415

    row = job_row(scoped, job_id)
    out = normalize_mod.declare(
        scoped, lake_id=row.lake_id, product_id=row.product_id, job_id=job_id
    )

    # Index any concept that predates the mapping writer, so a lake built
    # before P3 gets column-level evidence without being rebuilt. Idempotent and
    # free once done — it only looks at concepts with NO active mapping.
    out["backfill"] = mappings.backfill(
        scoped, lake_id=row.lake_id, product_id=row.product_id,
        created_by=row.acting_user_id,
    )

    # Promote the aliases already in frontmatter into searchable terms. Both
    # producers wrote there and neither had a reader, so this is the first time
    # what a thing is commonly called becomes findable. Idempotent.
    from ..ontology import terms as term_index  # noqa: PLC0415

    out["terms"] = term_index.backfill_from_frontmatter(
        scoped, lake_id=row.lake_id, product_id=row.product_id
    )

    tail = (
        f" {out['ambiguous']} could not be settled without a human answer and "
        f"are waiting in Atlas."
        if out["ambiguous"] else " Nothing was ambiguous."
    )
    kept = (
        f" {out['confirmed_kept']} steward-confirmed declaration(s) were left "
        f"as they are."
        if out.get("confirmed_kept") else ""
    )
    bf = out["backfill"]
    indexed = (
        f" Indexed {bf['written']} pre-existing mapping(s) across "
        f"{bf['concepts']} concept(s)."
        if bf["written"] else ""
    )
    # Said out loud rather than logged: an unresolved mapping means that concept
    # keeps a WIDER blast radius, because nothing can prove which column it
    # reads. That is a governance fact, not a warning to swallow.
    orphaned = (
        f" {bf['unresolved']} older mapping(s) name a connection that no longer "
        f"exists and could not be resolved."
        if bf["unresolved"] else ""
    )
    narrate.emit(
        scoped, job_id, phase="NORMALIZE", kind="phase_end",
        message=(
            f"Declared the canonical form of {out['columns']} column(s)."
            f"{tail}{kept}{indexed}{orphaned}"
        ),
        payload=out,
    )
    return out


# --------------------------------------------------------------------------- #
#  3 · PLAN
# --------------------------------------------------------------------------- #
def plan(scoped: "TenantSession", job_id: uuid.UUID) -> dict[str, Any]:
    """Open the thread, draft the composition plan, approve it.

    **The re-run landmine lives here, not at COMPILE.** `plan.draft` supersedes
    every live plan on the thread — including an `approved` one — so a retry
    that re-drafts destroys the approval it was retrying past. So this stage
    first looks for a `plan_id` it already wrote onto its own job row, and
    re-confirms that plan instead of drafting a second one.
    """
    from ..autopilot import compose, plan as plan_service, threads  # noqa: PLC0415

    row = job_row(scoped, job_id)
    payload = row.payload or {}
    actor = _actor(row)

    existing_plan = payload.get("plan_id")
    if existing_plan:
        confirmed = plan_service.require_approved(
            scoped, plan_id=uuid.UUID(str(existing_plan))
        )
        narrate.emit(
            scoped, job_id, phase="PLAN", kind="phase_end",
            message="Re-using the plan this build already approved.",
            payload={"plan_id": str(existing_plan), "reused": True},
        )
        return {"plan_id": str(existing_plan), "reused": True,
                "items": len(confirmed.get("summary", {}) or {})}

    # A thread must have an owner: `helix_autopilot_threads.owner_user_id` is
    # NOT NULL, deliberately — it records who opened the conversation.
    #
    # Refused here, by name, rather than three stages in as a
    # NotNullViolation on a column the reader has never heard of. This is the
    # shape a Pulse-triggered rebuild will arrive in (P5), and it needs a real
    # answer then — a system principal, or a thread that may be machine-owned —
    # rather than a constraint violation.
    if row.acting_user_id is None:
        raise RuntimeError(
            "This build has no acting user, and the plan it must draft opens an "
            "Autopilot thread that records who opened it. Start the build from "
            "a signed-in session."
        )

    connection_ids = [uuid.UUID(str(c)) for c in (payload.get("connection_ids") or [])]

    workspace_id = scoped.session.execute(
        sqltext("SELECT workspace_id FROM helix_lakes WHERE id = :l"), {"l": row.lake_id}
    ).scalar_one()

    thread = threads.open_thread(
        scoped, lake_id=row.lake_id, workspace_id=workspace_id,
        owner_user_id=row.acting_user_id, actor=actor,
        if_absent=True, product_id=row.product_id,
    )

    drafted = compose.draft_plan_items(
        scoped, lake_id=row.lake_id, connection_ids=connection_ids,
        product_id=row.product_id,
    )

    p = plan_service.draft(
        scoped, thread_id=uuid.UUID(str(thread["id"])), lake_id=row.lake_id,
        items=drafted.get("items") or [], actor=actor,
        will_not_do=drafted.get("will_not_do") or [],
        open_questions=drafted.get("open_questions") or [],
        reconciliation_findings=drafted.get("reconciliation_findings") or [],
        compile_scope="product" if row.product_id else "lake",
        target_product_id=row.product_id,
        summary=drafted.get("summary"),
    )

    plan_service.approve(
        scoped, plan_id=uuid.UUID(str(p["id"])),
        approving_user_id=row.acting_user_id,
        expected_version=p["version"], actor=actor, lake_id=row.lake_id,
    )

    # TOP-LEVEL keys: `runner.execute` rebuilds its CompileScope from exactly
    # these names, so nesting them under a `build` key would silently produce a
    # scope with no plan.
    _merge_payload(scoped, job_id, {
        "plan_id": str(p["id"]),
        "thread_id": str(thread["id"]),
        "plan_version": p["version"],
    })

    out = {
        "plan_id": str(p["id"]), "thread_id": str(thread["id"]),
        "items": len(drafted.get("items") or []),
        "will_not_do": len(drafted.get("will_not_do") or []),
        "open_questions": len(drafted.get("open_questions") or []),
    }
    narrate.emit(
        scoped, job_id, phase="PLAN", kind="phase_end",
        message=(
            f"Plan approved: {out['items']} item(s), "
            f"{out['will_not_do']} deliberately excluded."
        ),
        payload=out,
    )
    return out


# --------------------------------------------------------------------------- #
#  4 · COMPILE
# --------------------------------------------------------------------------- #
def compile(scoped: "TenantSession", job_id: uuid.UUID) -> dict[str, Any]:  # noqa: A001
    """EXTRACT, RECONCILE, MEDIATE, UNIFY and the method's own render.

    Runs on **this** job row — no child job, one job_id, one stream — so the
    runner's own narration lands in the build's log. That is why
    `runner._finish_after_mediate` had to learn the owning job's `kind`: it used
    to mark the row `completed` after UNIFY, which is a terminal event name and
    would have disposed the client's stream with two stages still to go.

    Dispatched through `get_method`, never `runner.execute` directly — calling
    the runner would make this silently mean `pg_edges` whatever the product's
    method picker says.
    """
    from ..api.compile_routes import _method_for  # noqa: PLC0415
    from ..compile import get_method  # noqa: PLC0415

    row = job_row(scoped, job_id)
    payload = row.payload or {}
    connection_ids = [uuid.UUID(str(c)) for c in (payload.get("connection_ids") or [])]

    method = _method_for(scoped, row.product_id)
    outcome = method.compile(
        scoped, lake_id=row.lake_id, product_id=row.product_id,
        connection_ids=connection_ids, actor=_actor(row), job_id=job_id,
    )
    return outcome.as_dict() if hasattr(outcome, "as_dict") else dict(outcome or {})


# --------------------------------------------------------------------------- #
#  5 · SYNTHESIZE
# --------------------------------------------------------------------------- #
def synthesize(scoped: "TenantSession", job_id: uuid.UUID) -> dict[str, Any]:
    """Propose the ontology, and PERSIST it.

    The only stage that cannot survive the move to a server-side job unchanged:
    the engine writes nothing and returns its proposals in the response body,
    and there is no response here to catch them.

    A pack row is written even when the engine reports `ok: false` — "no
    discovered structure" and "no reachable model" are findings, and recording
    them is exactly what the browser's swallowing catch destroyed.
    """
    from ..graph.ontology_engine import engine  # noqa: PLC0415

    row = job_row(scoped, job_id)
    # LIVE PER-PASS NARRATION.
    #
    # The engine used to run all five passes inside one blocking call, so the
    # stream showed `phase_start` and then nothing for minutes — indistinguishable
    # from a wedged job. It now calls back at each pass boundary and those land
    # as job events, which `GET /jobs/{id}/stream` already serves.
    #
    # `narrate.emit` writes through the session, and the engine only calls this
    # from ITS OWN thread — never from the concurrent workers. See the note on
    # `engine.synthesize`.
    def _pass_event(message: str, **payload: Any) -> None:
        narrate.emit(
            scoped, job_id, phase="SYNTHESIZE", kind="progress",
            message=message, payload=payload,
        )

    result = engine.synthesize(
        scoped, lake_id=row.lake_id, product_id=row.product_id,
        # Names the build every model call belongs to. Without it the ledger
        # recorded the spend and lost the reason for it.
        job_id=job_id,
        emit=_pass_event,
    )

    # The engine's own per-pass report, surfaced rather than folded away: this
    # is where `propose` and `verify` become visible as the internal passes
    # they are.
    for st in result.get("stages") or []:
        if not isinstance(st, dict):
            continue

        # `verified` is reported by SOME passes and not others — the document
        # pass carries it, the entity/relationship/metric/predicate passes do
        # not, because verification for those is a filter applied before the
        # count rather than a second number.
        #
        # This read `st.get('verified', 0)` and printed "0 survived
        # verification" for every pass that simply does not report one. So a
        # perfectly good run narrated `9 proposed, 0 survived` on the way to
        # writing all nine into the pack — a build log stating the exact
        # opposite of what happened, on the line a reader would check first.
        proposed = st.get("proposed", 0)
        verified = st.get("verified")
        detail = (
            f"{verified} survived verification"
            if verified is not None
            else "all kept — this pass verifies as it proposes"
        )
        narrate.emit(
            scoped, job_id, phase="SYNTHESIZE", kind="progress",
            message=f"{st.get('stage', 'pass')}: {proposed} proposed, {detail}.",
            payload=st,
        )

    written = write_pack(
        scoped, lake_id=row.lake_id, product_id=row.product_id, job_id=job_id,
        result=result, created_by=row.acting_user_id,
    )

    narrate.emit(
        scoped, job_id, phase="SYNTHESIZE", kind="phase_end",
        message=(
            f"{written['total']} proposal(s) recorded as generation "
            f"{written['generation']}, waiting for review in Atlas."
            if written["total"]
            else (result.get("note") or "The engine proposed nothing.")
        ),
        payload=written,
    )
    return written


# --------------------------------------------------------------------------- #
#  6 · INDEX
# --------------------------------------------------------------------------- #
def index(scoped: "TenantSession", job_id: uuid.UUID) -> dict[str, Any]:
    """Embed in slices until there is nothing left with no vector.

    Sliced because this is the stage the browser could not do: the client gave
    it a 300-second timeout, and a real estate needs more wall-clock than that.
    A job has no such ceiling, so it loops — bounded, and it says when the bound
    is what stopped it rather than reporting a complete index.
    """
    from ..graph import embedding_job  # noqa: PLC0415

    row = job_row(scoped, job_id)
    total = 0
    slices = 0
    last_error: str | None = None

    while slices < MAX_INDEX_SLICES:
        result = embedding_job.run(
            scoped, lake_id=row.lake_id, product_id=row.product_id, limit=2000
        )
        slices += 1
        embedded = getattr(result, "embedded", 0) or 0
        total += embedded
        if getattr(result, "error", None):
            last_error = str(result.error)[:400]
            break
        if embedded == 0:
            break
        narrate.emit(
            scoped, job_id, phase="INDEX", kind="progress",
            message=f"Embedded {total} so far.",
            payload={"slice": slices, "embedded_total": total},
        )

    capped = slices >= MAX_INDEX_SLICES
    out = {"embedded": total, "slices": slices, "capped": capped, "error": last_error}
    narrate.emit(
        scoped, job_id, phase="INDEX", kind="phase_end",
        message=(
            f"Embedded {total}. Stopped at the {MAX_INDEX_SLICES}-slice cap — "
            f"run the build again to continue."
            if capped else
            f"Embedded {total}; nothing left unindexed in this scope."
        ),
        payload=out,
    )
    return out


StageFn = Callable[["TenantSession", uuid.UUID], dict[str, Any]]

#: (phase, fn, fatal). The order IS the pipeline, and `fatal` is the whole
#: failure policy: a stage is fatal when nothing after it can be correct
#: without it.
STAGES: tuple[tuple[str, StageFn, bool], ...] = (
    ("PROFILE", profile, True),
    ("NORMALIZE", normalize, False),
    ("PLAN", plan, True),
    ("COMPILE", compile, True),
    ("SYNTHESIZE", synthesize, False),
    ("INDEX", index, False),
)

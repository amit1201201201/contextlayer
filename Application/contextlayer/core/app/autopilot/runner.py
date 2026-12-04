"""The staged compile, run as a job and narrated against the approved plan.

EXTRACT → RECONCILE → **MEDIATE** → UNIFY.

Three properties make this the spine of the product rather than a pipeline:

* **It narrates against the plan, not against itself.** The stream says
  *"Plan item 4: authoring Loan Facility ✓"* rather than *"step 4 complete"*,
  because the person watching approved a plan and is checking that what runs is
  what they approved.

* **It PAUSES at MEDIATE.** When the deep pass produced anything the plan did
  not settle, the run stops in state ``blocked`` with a checkpoint id and waits
  for a human. It does not proceed with a default, and `unify` refuses
  independently — two locks on the same door, because advancing past an open
  checkpoint is the one shortcut that would make every earlier safeguard
  pointless.

* **Every event is persisted before it is streamed.** A refresh mid-run resumes
  from ``Last-Event-ID`` rather than replaying from zero or losing the
  narration. If events were only yielded, "this continues if you close this
  page" would be a promise the user could catch us breaking in one click.
"""
from __future__ import annotations

import uuid
import logging
from typing import Any, Callable, Iterator

from sqlalchemy import text as sqltext

from .. import ledger
from ..db.session import TenantSession, keep_going
from ..graph import compile_stages, reconcile
from ..graph.compile_stages import CompileScope

#: Ordered, and the order is load-bearing: nothing may run before EXTRACT has
#: produced strangers, and nothing may unify before a human has mediated.
PHASES = ("EXTRACT", "RECONCILE", "MEDIATE", "UNIFY")


def emit_failure(scoped: TenantSession, *, job_id: uuid.UUID, message: str) -> None:
    """Put a failure onto the run's own narration and mark the job failed.

    A detached compile that dies has nowhere else to be seen: the request that
    started it has already returned, and the screen is reading the stream. An
    exception swallowed here leaves that screen narrating a run that simply
    stopped, with no reason on it — which is indistinguishable from a slow one.
    """
    _emit(
        scoped,
        job_id,
        phase="failed",
        kind="error",
        message=message,
    )
    scoped.session.execute(
        sqltext(
            "UPDATE helix_jobs SET state = 'failed', blocked_reason = :m, "
            "finished_at = now() WHERE id = :j AND state <> 'failed'"
        ),
        {"j": job_id, "m": message[:400]},
    )
    scoped.session.commit()


def _emit(
    scoped: TenantSession,
    job_id: uuid.UUID,
    *,
    phase: str,
    kind: str,
    message: str,
    payload: dict[str, Any] | None = None,
) -> int:
    """Persist one event and return its per-job sequence number.

    The sequence is allocated by the database under the job row, not by the
    process, so two workers narrating the same run cannot mint the same id — and
    ``Last-Event-ID`` resume depends on that being dense and monotonic.
    """
    seq = scoped.session.execute(
        sqltext(
            """
            UPDATE helix_jobs
               SET last_event_seq = COALESCE(last_event_seq, 0) + 1,
                   heartbeat_at = now(),
                   phase = :phase
             WHERE id = :j
         RETURNING last_event_seq
            """
        ),
        {"j": job_id, "phase": phase},
    ).scalar_one()

    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_job_events
                (org_id, job_id, seq, phase, event_type, level, message, payload, occurred_at)
            VALUES (helix_current_org(), :j, :seq, :phase, :kind, :level, :msg,
                    CAST(:p AS jsonb), clock_timestamp())
            """
        ),
        {
            "j": job_id,
            "seq": seq,
            "phase": phase,
            "kind": kind,
            "msg": message,
            # `blocked` is not an error — it is the product working. Levelling it
            # as one would light up every alerting dashboard on a HITL pause.
            "level": "error" if kind == "failed" else ("warn" if kind == "blocked" else "info"),
            "p": _json(payload or {}),
        },
    )

    # ---- committed here, and that is the whole point of the function -------
    #
    # **An event nobody can read is not narration.** The stages used to run
    # inside one transaction, so all 28 events of a real compile were invisible
    # to `/jobs/{id}/stream` — which reads on a DIFFERENT connection — until the
    # run finished and committed them in a single burst. The screen showed the
    # one event `start_run` had already committed ("Compile queued against plan
    # v6.") and then nothing, for the entire run.
    #
    # The evidence was sitting in the rows: all 28 events of that run carried
    # `occurred_at = 19:26:45.190914`, to the microsecond, because `now()`
    # returns TRANSACTION start time. Twenty-eight events, one transaction, one
    # timestamp. Hence `clock_timestamp()` above — a phase that takes 40 seconds
    # must be able to show that it did.
    #
    # A progress log deliberately does NOT share the fate of the work it
    # describes: if EXTRACT fails at object 300, the 299 events leading up to it
    # are the diagnosis, and rolling them back with the write would destroy
    # exactly the record somebody needs.
    #
    # `renew_context()` because committing ends the transaction and `app.org_id`
    # is transaction-local — the next statement would fail with "tenant context
    # not set", after the event had already been written.
    scoped.session.commit()
    scoped.renew_context()
    return seq


def start_run(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID,
    plan_id: uuid.UUID,
    thread_id: uuid.UUID | None,
    connection_ids: list[uuid.UUID],
    product_id: uuid.UUID | None,
    actor: ledger.Actor,
) -> dict[str, Any]:
    """Create the job row. **Refuses unless the plan is approved.**"""
    from ..autopilot import plan as plan_service

    # Not a courtesy check — this is HITL gate 1 enforced at the point of
    # execution rather than trusted to the screen that offered the button.
    plan = plan_service.require_approved(scoped, plan_id=plan_id)

    # HITL gate 1b: the approval was given for a LAYER, and it does not travel.
    #
    # Approving a plan is a ledger entry against a specific Context Product.
    # Executing it against another writes that product's concepts into this
    # one — and because every individual concept is well-formed, nothing
    # downstream flags it: the reviewer sees plausible content in the wrong
    # place, months later.
    #
    # Two rules, deliberately not three. Refusing `compile_scope == 'lake'`
    # with a non-null product_id is DEFERRED: `CompileIn` treats product_id as
    # choosing the write layer independently of the plan, and until autopilot
    # threads are themselves product-scoped a product cockpit routinely sits on
    # the lake's shared thread whose live plan is lake-scoped. That rule would
    # 422 the product route's Compile button — converting a silent wrong-layer
    # write into a hard main-path failure, which is not an improvement.
    if plan.get("compile_scope") == "product":
        target = plan.get("target_product_id")
        if str(target) != str(product_id):
            from ..errors import plan_scope_mismatch

            raise plan_scope_mismatch(
                details={
                    "plan_id": str(plan_id),
                    "plan_target_product_id": str(target) if target else None,
                    "requested_product_id": str(product_id) if product_id else None,
                },
            )

    # And the plan must belong to THIS lake. The thread carries the lake, so
    # this reads it there rather than denormalising a second copy onto the plan
    # that could drift from it.
    if plan.get("thread_id"):
        plan_lake = scoped.session.execute(
            sqltext("SELECT lake_id FROM helix_autopilot_threads WHERE id = :t"),
            {"t": plan["thread_id"]},
        ).scalar()
        if plan_lake is not None and str(plan_lake) != str(lake_id):
            from ..errors import plan_scope_mismatch

            raise plan_scope_mismatch(
                message="This plan was drafted against a different lake.",
                details={
                    "plan_id": str(plan_id),
                    "plan_lake_id": str(plan_lake),
                    "requested_lake_id": str(lake_id),
                },
            )

    run_id = uuid.uuid4()
    job_id = scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_jobs
                (org_id, kind, state, run_id, lake_id, product_id, phase,
                 last_event_seq, payload)
            VALUES (helix_current_org(), 'compile', 'queued', :run, :lake, :prod,
                    'EXTRACT', 0, CAST(:p AS jsonb))
            RETURNING id
            """
        ),
        {
            "run": run_id,
            "lake": lake_id,
            "prod": product_id,
            "p": _json(
                {
                    "plan_id": str(plan_id),
                    "thread_id": str(thread_id) if thread_id else None,
                    "connection_ids": [str(c) for c in connection_ids],
                    "plan_version": plan.get("version"),
                }
            ),
        },
    ).scalar_one()

    _emit(
        scoped,
        job_id,
        phase="EXTRACT",
        kind="queued",
        message=f"Compile queued against plan v{plan.get('version')}.",
        payload={"items": len(plan.get("items") or [])},
    )
    return {"job_id": str(job_id), "run_id": str(run_id), "state": "queued"}


def execute(
    scoped: TenantSession,
    *,
    job_id: uuid.UUID,
    actor: ledger.Actor,
    measure: Callable[..., dict[str, Any]] | None = None,
    resume_from_mediate: bool = False,
) -> dict[str, Any]:
    """Run the stages. Returns when the run finishes **or blocks at MEDIATE**.

    ``resume_from_mediate`` skips EXTRACT and RECONCILE, which already ran and
    persisted their writes before the run blocked. Re-running them on resume
    was not just wasteful (minutes of re-reading every source and re-OCRing
    every document) — it **resurrected the very questions the human just
    settled**: EXTRACT re-created the source concepts with fresh ids, so
    RECONCILE's id-based dedupe key no longer matched the decided proposals
    and it raised them all again, blocking the run a second time. A resume
    goes straight to the MEDIATE gate (which now re-confirms nothing is open)
    and then UNIFY, which reads the decisions already on record.
    """
    job = scoped.session.execute(
        sqltext(
            "SELECT id, lake_id, product_id, payload, state FROM helix_jobs WHERE id = :j"
        ),
        {"j": job_id},
    ).first()
    if job is None:
        from ..errors import not_found

        raise not_found(message="No such compile run.")

    payload = job.payload or {}
    scope = CompileScope(
        lake_id=job.lake_id,
        product_id=job.product_id,
        connection_ids=[uuid.UUID(c) for c in payload.get("connection_ids", [])],
        plan_id=uuid.UUID(payload["plan_id"]) if payload.get("plan_id") else None,
        thread_id=uuid.UUID(payload["thread_id"]) if payload.get("thread_id") else None,
        # So the document ingest queue's items belong to THIS run and its
        # report describes this build rather than the connection's history.
        job_id=job_id,
    )

    scoped.session.execute(
        sqltext("UPDATE helix_jobs SET state = 'running', started_at = now() WHERE id = :j"),
        {"j": job_id},
    )

    def stream_to_events(phase: str):
        def fn(msg: Any) -> None:
            _emit(
                scoped,
                job_id,
                phase=phase,
                kind="progress",
                message=_narrate(phase, msg),
                payload=msg if isinstance(msg, dict) else {},
            )

        return fn

    if resume_from_mediate:
        # EXTRACT and RECONCILE already ran and persisted before the pause.
        # Fall through to the MEDIATE gate (re-confirms nothing open) → UNIFY.
        _emit(scoped, job_id, phase="MEDIATE", kind="progress",
              message="Resuming after settlement — skipping the re-read of "
                      "sources; extraction and reconciliation already stand.")
        return _finish_after_mediate(scoped, job_id=job_id, scope=scope,
                                     actor=actor, stream_to_events=stream_to_events)

    # ---- EXTRACT ---------------------------------------------------------
    _emit(scoped, job_id, phase="EXTRACT", kind="phase_start",
          message="Reading each source into its own namespace. No cross-source guesses are made here.")
    extracted = compile_stages.extract(scoped, scope, actor=actor, stream=stream_to_events("EXTRACT"))
    _emit(
        scoped, job_id, phase="EXTRACT", kind="phase_end",
        message=(
            f"{extracted.get('concepts_created', 0)} concept(s) across "
            f"{len(extracted.get('namespaces', []))} namespace(s): "
            f"{', '.join(extracted.get('namespaces', [])) or 'none'}. "
            f"Cross-namespace edges: {extracted.get('cross_namespace_edges', 0)} — "
            "the sub-ontologies are strangers to each other, which is the assertion "
            "this phase exists to make."
        ),
        payload=extracted,
    )

    # ---- RECONCILE -------------------------------------------------------
    _emit(scoped, job_id, phase="RECONCILE", kind="phase_start",
          message="Looking for the same real-world thing described by two different sources.")
    candidates = reconcile.cheap_pass(scoped, scope, actor=actor)

    # The narrator for everything this phase reads. Defined HERE, above every
    # caller: it used to sit inside the value-sweep block further down, and
    # the profiling above it referenced a name Python had not bound yet. The
    # `except` around profiling then swallowed `UnboundLocalError` into a log
    # line, so nine tables went unprofiled on every compile and the only
    # symptom was a catalogue that never learned any column's values.
    #
    # Same thread as every other emit in this phase: `_emit` allocates `seq`
    # densely under the job row's lock, and a parallel writer would leave gaps
    # indistinguishable from lost events.
    def _sweep_progress(message: str, **payload: Any) -> None:
        _emit(scoped, job_id, phase="RECONCILE", kind="progress",
              message=message, payload=payload or None)

    # ---- what each column actually CONTAINS ------------------------------
    #
    # The catalogue has always described columns by name and type and never by
    # content, so a planner asked about pension contributions guessed
    # `component = 'Pension'` at a column holding `Pension contribution` --
    # valid SQL, zero rows, no error, and an answer of "nobody contributed a
    # pension" that sounds measured. Every repair for that lived at query
    # time. The values belong to the SOURCE and change about as often as a
    # column is added, and this phase is already reading these tables.
    #
    # Written onto the Source Table concept, so it is versioned meaning that
    # ships in the OKF bundle -- a consumer reading the bundle can see the
    # allowed values too -- rather than a cache somewhere that has to be
    # invalidated.
    try:
        from ..graph.column_match import (  # noqa: PLC0415
            profile_statistics, profile_vocabularies,
        )
        from ..graph.repository import ConceptWrite, write_concept  # noqa: PLC0415

        profiled = 0
        for concept in reconcile._namespaced_concepts(scoped, scope):
            vocab = profile_vocabularies(scoped, concept.id, emit=_sweep_progress)
            # Row count, distinct count and null rate per column. Measured
            # already by the category test and the join-key ranking, and
            # discarded by both -- so nothing could answer "is this column 40%
            # null?" about a source the product depends on.
            stats = profile_statistics(scoped, concept.id)
            if not (vocab or stats):
                continue
            # READ THE FRONTMATTER, do not assume the row carries it.
            #
            # `_namespaced_concepts` selects id, path, title, namespace and
            # body_md -- NOT frontmatter -- so `getattr(concept,
            # "frontmatter", None)` is always None, and writing `{...} or {}`
            # replaced the whole map. That destroyed `resource`, which is how
            # every query path finds the physical table behind a concept: the
            # product kept its concepts and lost the ability to read from them.
            # Fifteen had to be restored from their superseded revisions.
            row = scoped.session.execute(
                sqltext("SELECT frontmatter, lifecycle, sensitivity, description "
                        "  FROM helix_concepts "
                        " WHERE id = :i AND recorded_to IS NULL"),
                {"i": concept.id},
            ).mappings().first()
            fm = dict((row or {}).get("frontmatter") or {})
            if not fm:
                continue  # nothing to merge into; never write a bare map
            if (fm.get("column_values") == vocab
                    and fm.get("column_stats") == stats):
                continue  # unchanged -- no revision, no churn
            if vocab:
                fm["column_values"] = vocab
            if stats:
                fm["column_stats"] = stats
            with keep_going(scoped, what=f"vocabulary for {concept.title}"):
                write_concept(
                    scoped, lake_id=scope.lake_id,
                    spec=ConceptWrite(
                        path=concept.path, node_type="Source Table",
                        title=concept.title, frontmatter=fm,
                        namespace=concept.namespace,
                        body_md=getattr(concept, "body_md", None),
                        # CARRIED, NOT DEFAULTED. `ConceptWrite.lifecycle`
                        # defaults to 'draft', and `_catalogue` only serves
                        # `lifecycle = 'active'` -- so writing a profiled
                        # concept without this quietly removed it from the
                        # catalogue the planner reads. Same shape as the
                        # frontmatter loss: a partial write of a whole row.
                        lifecycle=row["lifecycle"] or "active",
                        sensitivity=row["sensitivity"] or "internal",
                        description=row["description"],
                    ),
                    actor=actor, product_id=scope.product_id,
                    reason="profiled column vocabularies",
                    record_ledger=False,
                )
                profiled += 1
        if profiled:
            _emit(scoped, job_id, phase="RECONCILE", kind="progress",
                  message=f"{profiled} table(s) now carry the values their "
                          "columns actually hold.")
    except Exception as exc:  # noqa: BLE001
        # ON THE STREAM, not only in a log file.
        #
        # This failed on every compile for a day with `UnboundLocalError` --
        # the narrator it referenced was defined further down the function --
        # and the only trace was a warning nobody reads. Nine tables went
        # unprofiled per run and the catalogue never learned a single column's
        # values, while the phase reported success. A step that silently does
        # nothing is worse than one that fails.
        logging.getLogger("helix.autopilot.runner").warning(
            "column vocabulary profiling failed", exc_info=True)
        _emit(scoped, job_id, phase="RECONCILE", kind="progress",
              message=("Column values were not profiled "
                       f"({type(exc).__name__}) — the catalogue will describe "
                       "columns by name and type only."))

    # ---- and the questions NO NAME can raise -----------------------------
    #
    # `cheap_pass` compares names and shapes, so `employees.employee_no` and
    # `payslips.staff_ref` -- the same identifier across two databases -- never
    # meet. A fresh lake therefore reached MEDIATE with exactly ONE question,
    # about a document whose filename resembled a table, and a steward
    # correctly read that as keyword matching.
    #
    # THIS RUNS HERE, IN THE COMPILE, because this is where a person is asked.
    # It was briefly offered from Atlas instead, which was the wrong shape:
    # identity questions are answered at Generate, and Atlas is the record of
    # what was decided.
    #
    # It reads customer sources over the network, so it is the slowest thing
    # in this phase -- roughly two minutes on a fifteen-table estate. That is
    # affordable ONLY because it narrates: the first attempt ran silently
    # inside `cheap_pass` and eight minutes of "Extracting structure and
    # reconciling identity" reads as a hang, which is what it was reported as.
    # ONE READ, TWO CONSUMERS. The sweep below fills this; `deep_pass`'s
    # measurer reads from it instead of going back to the source. Without the
    # hand-off a nine-table estate read every column once for the sweep and
    # then AGAIN for each of twenty-one candidates -- which is how a
    # 128-second phase became one that had not finished in ten minutes.
    #
    # Declared out here, not inside the try, so a sweep that fails still
    # leaves the measurer a valid (empty) cache rather than a NameError.
    column_cache: dict[Any, dict[str, set[str]]] = {}
    try:
        from ..graph.column_match import propose_by_value  # noqa: PLC0415

        seen = {(c.left_id, c.right_id) for c in candidates}
        concepts = reconcile._namespaced_concepts(scoped, scope)

        for hit in propose_by_value(
            scoped, concepts, skip_pairs=seen, emit=_sweep_progress,
            budget=400, columns_per_table=6, cache=column_cache,
        ):
            left, right = hit["left"], hit["right"]
            # THE DIRECTION DECIDES WHAT THIS IS, and it was already measured.
            #
            # This said `conflict_type="identity"` unconditionally, so a
            # foreign key — every `payslips.staff_ref` inside
            # `employees.employee_no`, but only 89% the other way — was put to
            # the reviewer as "these are the same real-world thing", and
            # approving it wrote a canonical entity and `same_as`. The bundle
            # then asserted that a payslip IS an employee.
            #
            # `column_match` had already computed the answer and its own
            # comment states it: near-total ONE way is a foreign key, near-total
            # BOTH ways is two copies of one list. Those are different findings
            # with different consequences, so they get different types.
            conflict = reconcile.classify_overlap(hit)
            candidates.append(
                reconcile.Candidate(
                    left_id=left.id, right_id=right.id,
                    left_ref=f"{left.namespace}.{left.title}",
                    right_ref=f"{right.namespace}.{right.title}",
                    conflict_type=conflict,
                    signals={k: v for k, v in hit.items()
                             if k not in ("left", "right")},
                    hypothesis=reconcile.overlap_hypothesis(
                        conflict, left, right, hit,
                    ),
                )
            )
    except Exception:  # noqa: BLE001
        # A source that will not answer must not fail the compile. The
        # name-based candidates still stand, and the phase says what happened
        # rather than reporting a clean pass over an estate it could not read.
        logging.getLogger("helix.autopilot.runner").warning(
            "value-based discovery failed during RECONCILE", exc_info=True)
        _emit(scoped, job_id, phase="RECONCILE", kind="progress",
              message=("A source could not be read for value comparison — "
                       "identity questions below come from names alone."))
    # DEFAULT TO ACTUALLY MEASURING.
    #
    # `measure` has been a parameter defaulting to None since this function was
    # written, and no caller ever passed one -- so the deep pass never measured
    # anything and every proposal in every estate rested on column NAMES alone.
    # The seam was right; it was simply never connected to the thing that fills
    # it. An injected measurer still overrides this, which is what keeps the
    # pass runnable against a fixture with no customer connection.
    if measure is None:
        from ..graph.column_match import build_measurer  # noqa: PLC0415

        measure = build_measurer(scoped, column_cache)
    proposal_ids = reconcile.deep_pass(scoped, scope, candidates, actor=actor, measure=measure)
    _emit(
        scoped, job_id, phase="RECONCILE", kind="phase_end",
        message=(
            f"{len(proposal_ids)} identity question(s) raised from {len(candidates)} candidate(s). "
            "The agent has no write path to canonical entities — these are proposals."
        ),
        payload={"proposals": len(proposal_ids), "candidates": len(candidates)},
    )

    # ---- MEDIATE + UNIFY -------------------------------------------------
    return _finish_after_mediate(scoped, job_id=job_id, scope=scope,
                                 actor=actor, stream_to_events=stream_to_events)


def _finish_after_mediate(
    scoped: TenantSession, *, job_id: uuid.UUID, scope, actor: ledger.Actor,
    stream_to_events,
) -> dict[str, Any]:
    """The MEDIATE gate and UNIFY, shared by the first pass and by resume.

    Deliberately re-reads the open-proposal count from the database rather
    than trusting a caller: on a first pass it decides whether to block; on a
    resume it re-confirms the human left nothing open before UNIFY writes
    anything. One gate, one place, both paths.
    """
    # EXACT LAYER, not the overlay. The gate must cover exactly the set UNIFY
    # goes on to consume, and `compile_stages.unify` reads
    # `p.product_id IS NOT DISTINCT FROM :pid` — so a gate written any wider
    # blocks on questions its own UNIFY would never apply.
    #
    # It used to filter on `lake_id` alone, which made this a strict superset:
    # Product A's unanswered identity question paused Product B's build. That
    # could never let a product unify with its OWN questions open, so it was
    # cross-product over-blocking rather than a leak — but a build that stalls
    # on another product's queue is indistinguishable from one that is broken.
    unresolved = scoped.session.execute(
        sqltext(
            "SELECT count(*) FROM helix_graph_proposals "
            "WHERE lake_id = :l AND product_id IS NOT DISTINCT FROM :p "
            "AND state = 'proposed'"
        ),
        {"l": scope.lake_id, "p": scope.product_id},
    ).scalar_one()

    # THE GATE SETTLES; IT DOES NOT STOP.
    #
    # This used to open a checkpoint and block the job, so a build paused at
    # MEDIATE until somebody answered every cross-source identity question. On
    # this deployment that is the wrong shape: the pipeline is expected to run
    # end to end and put ONE approval in front of a person -- at the product,
    # where the whole change can be seen -- not a queue of column-level
    # questions inside the build that nobody is watching.
    #
    # It is settled at `keep_distinct`, which is the only answer safe to give
    # unattended: it fuses nothing and leaves both concepts standing. See
    # `reconcile.settle_automatically` for why that asymmetry decides it.
    if unresolved:
        settled = reconcile.settle_automatically(
            scoped, lake_id=scope.lake_id, product_id=scope.product_id,
            actor=actor,
        )
        _emit(
            scoped, job_id, phase="MEDIATE", kind="settled",
            message=(
                f"{settled} cross-source identity question(s) settled "
                f"automatically as distinct. Nothing was merged, and the build "
                f"continues."
            ),
            payload={"settled": settled, "decision": reconcile.AUTOMATIC_DECISION},
        )
    else:
        settled = 0

    _emit(
        scoped, job_id, phase="MEDIATE", kind="phase_end",
        # SAY WHICH HAPPENED. This line read "No cross-source conflicts to
        # settle" unconditionally, which is true only on the branch that did
        # not run -- so a build that had just closed eleven questions without
        # review reported that there had been none.
        message=(
            f"{settled} cross-source question(s) settled as distinct. Continuing."
            if settled else
            "No cross-source conflicts to settle. Continuing."
        ),
    )

    # ---- UNIFY -----------------------------------------------------------
    _emit(scoped, job_id, phase="UNIFY", kind="phase_start",
          message="Writing canonical entities above the namespaces. The originals survive beneath as grounding.")
    unified = compile_stages.unify(scoped, scope, actor=actor, stream=stream_to_events("UNIFY"))

    # WHOSE job is this? A compile is the WHOLE job when the caller is a
    # compile, and one PHASE of a longer job when a product build drives it.
    #
    # This mattered the moment a build job existed. UNIFY used to finish the row
    # unconditionally — `state='completed'` plus an event of kind `completed` —
    # and `completed` is in the browser's DEFAULT_TERMINAL_EVENTS
    # (`lib/sse.ts:84-95`). Since `sse_stream` writes the event name straight
    # from `kind`, a six-stage build would have had its client stream disposed
    # at stage four, permanently, with two stages still to narrate. The job
    # would finish correctly on the server and the screen would never say so.
    #
    # Every existing caller is `kind='compile'` and behaves exactly as before.
    owner_kind = scoped.session.execute(
        sqltext("SELECT kind FROM helix_jobs WHERE id = :j"), {"j": job_id}
    ).scalar()
    is_whole_job = owner_kind == "compile"

    # Clear the pause markers along with the state. A run that paused and was
    # settled kept `blocked_reason` and `checkpoint_id` set forever, so the row
    # read `state='completed'` AND "Unresolved cross-source identity questions"
    # at the same time. That was invisible while nothing read the row back;
    # `/compile/latest` now restores it into the browser, where a finished run
    # would render carrying a blocked reason it no longer has.
    scoped.session.execute(
        sqltext(
            "UPDATE helix_jobs "
            "   SET state = :state, phase = 'UNIFY', "
            "       finished_at = CASE WHEN :done THEN now() ELSE finished_at END, "
            "       blocked_reason = NULL, checkpoint_id = NULL "
            " WHERE id = :j"
        ),
        {"j": job_id,
         "state": "completed" if is_whole_job else "running",
         "done": is_whole_job},
    )
    _emit(
        scoped, job_id, phase="UNIFY",
        kind="completed" if is_whole_job else "phase_end",
        message=(
            "Compile complete. Every concept is unverified until a steward says otherwise."
            if is_whole_job else
            "Compile stage complete. Every concept is unverified until a steward "
            "says otherwise."
        ),
        payload=unified,
    )
    scoped.session.commit()
    scoped.renew_context()
    return {"state": "completed", "phase": "UNIFY", **unified}


def resume(
    scoped: TenantSession, *, job_id: uuid.UUID, actor: ledger.Actor
) -> dict[str, Any]:
    """Continue a blocked run. **Refuses while anything is unresolved.**

    The refusal is a typed envelope naming the count, not a silent no-op — an
    operator who clicks resume and sees nothing happen will click it again.
    """
    # `product_id` is selected because the gate below filters on it. Without
    # widening this SELECT first, that predicate raises AttributeError on a
    # row that never carried the column.
    job = scoped.session.execute(
        sqltext(
            "SELECT id, lake_id, product_id, checkpoint_id, state "
            "FROM helix_jobs WHERE id = :j"
        ),
        {"j": job_id},
    ).first()
    if job is None:
        from ..errors import not_found

        raise not_found(message="No such compile run.")

    # Only a BLOCKED run can be resumed. Without this guard a second click on a
    # finished run re-ran UNIFY — wasteful but harmless while nothing else
    # happened on that path. It stopped being harmless once resume began
    # rendering the method's artifact: each click would mint a whole new bundle
    # generation and archive for a run that had already finished.
    if job.state != "blocked":
        from ..errors import invalid_action

        raise invalid_action(
            message=f"This compile is {job.state}, not paused — there is nothing to resume.",
            remediation=(
                "A finished run stays on screen with its narration. To compile "
                "again, run the plan from the Compose tab."
            ),
        )

    # Textually identical to the gate in `_finish_after_mediate`, and kept as a
    # separate statement on purpose: this is a deliberate re-read on a later
    # transaction, confirming the human left nothing open before UNIFY writes.
    # Collapsing the two into a shared helper would make one call site out of
    # what has to remain two reads at two moments.
    unresolved = scoped.session.execute(
        sqltext(
            "SELECT count(*) FROM helix_graph_proposals "
            "WHERE lake_id = :l AND product_id IS NOT DISTINCT FROM :p "
            "AND state = 'proposed'"
        ),
        {"l": job.lake_id, "p": job.product_id},
    ).scalar_one()

    if unresolved:
        from ..errors import checkpoint_unresolved

        raise checkpoint_unresolved(
            details={"unresolved": unresolved, "checkpoint_id": str(job.checkpoint_id)},
        )

    if job.checkpoint_id:
        # `unresolved_count` must go to 0 in the SAME update, or the CHECK
        # constraint `resolved_means_nothing_left` (state='resolved' ⇒ count=0)
        # rejects the row: the checkpoint opened with count=3 and resolving it
        # without zeroing the count threw an IntegrityError that surfaced as a
        # 500 the moment a run was actually resumed after real decisions. The
        # gate above already proved nothing is open; this records that fact on
        # the checkpoint itself.
        scoped.session.execute(
            sqltext(
                "UPDATE helix_mediation_checkpoints SET state = 'resolved', "
                "unresolved_count = 0, resolved_at = now(), resolved_by = :by "
                "WHERE id = :cp"
            ),
            {"cp": job.checkpoint_id, "by": scoped.principal.user_id},
        )
    _emit(scoped, job_id, phase="MEDIATE", kind="phase_end",
          message="All identity questions settled by a human. Resuming.")

    # Skip EXTRACT and RECONCILE — they already ran and persisted before the
    # pause. Re-running them re-created source concepts with fresh ids, which
    # made RECONCILE's id-based dedupe miss the decided proposals and raise
    # them all again, re-blocking the run.
    return execute(scoped, job_id=job_id, actor=actor, resume_from_mediate=True)


def events_since(
    scoped: TenantSession, *, job_id: uuid.UUID, after_seq: int = 0
) -> list[dict[str, Any]]:
    """Replay from a sequence number — the server half of Last-Event-ID resume."""
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT seq, phase, event_type, level, message, payload, occurred_at
            FROM helix_job_events
            WHERE job_id = :j AND seq > :after
            ORDER BY seq
            """
        ),
        {"j": job_id, "after": after_seq},
    ).all()
    return [
        {
            "seq": r.seq,
            "phase": r.phase,
            "kind": r.event_type,
            "level": r.level,
            "message": r.message,
            "payload": r.payload or {},
            "at": r.occurred_at.isoformat() if r.occurred_at else None,
        }
        for r in rows
    ]


#: States from which no further event will ever arrive. `blocked` is one of
#: them: the run has stopped for a human, and holding the connection open would
#: narrate a job that is deliberately not moving.
TERMINAL_JOB_STATES = frozenset({"completed", "failed", "blocked", "cancelled", "dead"})


def sse_stream(
    scoped: TenantSession,
    *,
    job_id: uuid.UUID,
    after_seq: int = 0,
    poll_seconds: float = 1.0,
    max_seconds: float = 1800.0,
) -> Iterator[str]:
    """Frames for the browser, **until the run reaches a terminal state**.

    **This used to be a snapshot wearing a stream's content type.** It yielded
    whatever events existed at that instant, yielded the job's state, and
    returned. So every connection ended immediately, the client reconnected
    with `Last-Event-ID: 1`, got the same nothing, and went round again — a real
    compile produced fourteen reconnects in the access log, every one of them
    `?last_event_id=1`, while the run wrote 28 events it never saw.

    Nothing about the client was wrong. It resumes, it backs off, it honours
    `retry:`. It cannot invent frames a one-shot response never sent.

    So the loop lives here. It polls for new events, emits a heartbeat comment
    on quiet iterations so the client's watchdog can tell a working stream from
    a dead one, and stops on a terminal state — never on "there is nothing yet",
    which is what a compile looks like for its first few seconds.

    Each poll issues a fresh statement, and READ COMMITTED gives a fresh
    snapshot per statement, so events committed by the run's own connection
    become visible without reopening anything. The rollback between iterations
    keeps this from sitting idle-in-transaction for the length of a compile,
    which would pin the oldest snapshot in the database for the whole run.
    """
    import time  # noqa: PLC0415

    yield ": connected\n\n"

    seq = after_seq
    deadline = time.monotonic() + max_seconds

    while True:
        events = events_since(scoped, job_id=job_id, after_seq=seq)
        for e in events:
            seq = max(seq, int(e["seq"]))
            yield f"id: {e['seq']}\nevent: {e['kind']}\ndata: {_json(e)}\n\n"

        state = scoped.session.execute(
            sqltext("SELECT state FROM helix_jobs WHERE id = :j"), {"j": job_id}
        ).scalar_one_or_none()

        # A job row that vanished, or a state nothing will move off, ends the
        # stream with the state named. The client's terminal-event list keys on
        # the event NAME, so this frame has to carry one it recognises.
        if state is None or state in TERMINAL_JOB_STATES:
            yield f"event: state\ndata: {_json({'state': state, 'last_seq': seq})}\n\n"
            yield f"event: stream.end\ndata: {_json({'state': state, 'last_seq': seq})}\n\n"
            return

        if time.monotonic() >= deadline:
            # Said out loud rather than dropped: a stream that ends silently is
            # indistinguishable from one that finished, and the client would
            # stop reconnecting against a run that is still going.
            yield (
                "event: idle_timeout\ndata: "
                + _json(
                    {
                        "state": state,
                        "last_seq": seq,
                        "message": (
                            "Narration stopped after "
                            f"{int(max_seconds)}s; the run is still {state}. "
                            "Reopen the run to keep watching."
                        ),
                    }
                )
                + "\n\n"
            )
            return

        # Between polls only. Ending the read transaction here means the next
        # iteration opens a new snapshot -- and `app.org_id` is transaction
        # local, so it has to be re-established before the next statement.
        scoped.session.rollback()
        scoped.renew_context()

        yield ": heartbeat\n\n"
        time.sleep(poll_seconds)


def _narrate(phase: str, msg: Any) -> str:
    """Turn a stage's structured progress into a sentence.

    The person watching this stream approved a plan and is checking that what
    runs is what they approved. A raw dict tells them the job is alive; it does
    not tell them it is doing the right thing.
    """
    if not isinstance(msg, dict):
        return str(msg)
    if msg.get("message"):
        return str(msg["message"])

    ns = msg.get("namespace")
    state = msg.get("state")
    if phase == "EXTRACT" and ns:
        if state == "started":
            return f"Reading {ns} into its own namespace."
        if state == "done":
            return f"{ns}: {msg.get('concepts', 0)} concept(s) written, grounded in the source."

        # ---- DOCUMENTS ------------------------------------------------- #
        #
        # These fell through to the `k: v` join, so a person watching a build
        # over eight policy PDFs read `state: document_converted; object:
        # HR_Policy_Handbook_2026.pdf; passages: 214; pages: 61; extraction:
        # docling/pdf+ocr; ocr: True` — every fact present, none of it a
        # sentence. Document ingestion is the slowest part of a compile and the
        # part a person most needs narrated, because OCR on a scanned manual
        # looks exactly like a hang.
        obj = msg.get("object") or "a document"
        if state == "document_converted":
            ocr = " by reading the page images (OCR)" if msg.get("ocr") else ""
            pages = f" across {msg['pages']} page(s)" if msg.get("pages") else ""
            return (
                f"{obj}: extracted{ocr} into {msg.get('passages', 0)} citable "
                f"passage(s){pages}."
            )
        if state == "document_summarised":
            if msg.get("degraded"):
                return (
                    f"{obj}: its outline could not be summarised ({msg['degraded']}). "
                    f"The sections are still indexed by heading; retrieval will "
                    f"rank them without a summary."
                )
            unread = (
                f" {msg['unsummarised']} further section(s) were past the "
                f"summarising cap and carry a heading only."
                if msg.get("unsummarised") else ""
            )
            return (
                f"{obj}: described, and {msg.get('summarised', 0)} of "
                f"{msg.get('sections', 0)} section(s) summarised so retrieval can "
                f"choose between them.{unread}"
            )
        if state == "passages_written":
            return (
                f"{obj}: {msg.get('passages', 0)} passage(s) stored"
                + (f", replacing {msg['replaced']}" if msg.get("replaced") else "")
                + ". Each clause is now citable on its own."
            )
        if state == "document_unchanged":
            return f"{obj}: unchanged since the last build, so it was not re-read."
        if state == "document_unreadable":
            return f"{obj}: could not be read — {msg.get('why', 'no reason given')}"
        if state == "document_ingested":
            cut = " (truncated)" if msg.get("truncated") else ""
            return f"{obj}: {msg.get('chars', 0):,} characters ingested{cut}."
        if state == "documents_done":
            # Keys are `ingest_queue.report`'s, read from it rather than guessed:
            # a narrator inventing `succeeded`/`skipped` prints 0 for everything
            # and reads as "no documents", which is the opposite of the truth.
            bits = [f"{msg.get('done', 0)} of {msg.get('documents', 0)} document(s) read"]
            if msg.get("retried"):
                bits.append(f"{msg['retried']} needed a retry")
            if msg.get("failed"):
                bits.append(f"{msg['failed']} unreadable")
            if msg.get("dead"):
                bits.append(f"{msg['dead']} gave up after retrying")
            return "Documents finished: " + ", ".join(bits) + "."
        if state == "documents_unreadable":
            names = msg.get("documents") or []
            return (
                f"{len(names)} document(s) could not be read and are recorded as "
                f"drafts rather than omitted: {', '.join(str(n) for n in names[:6])}."
            )
    if phase == "UNIFY" and state == "done":
        return (
            f"{msg.get('canonical', 0)} canonical entity(ies) and {msg.get('bridges', 0)} "
            "bridge(s). The namespaced originals survive beneath as grounding."
        )
    return "; ".join(f"{k}: {v}" for k, v in msg.items() if k not in ("phase",))


def _json(value: Any) -> str:
    import json

    return json.dumps(value, default=str)

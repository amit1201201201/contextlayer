"""Context Authoring & Resolution — the API.

Three surfaces, and they are deliberately different shapes:

* **Authoring** is a long job that narrates. It streams, because a ninety-second
  run showing a spinner is one people reload halfway through, and a reloaded run
  leaves artifacts nobody knows were proposed.
* **The registry** is a review queue. Reads are cheap and a decision is one
  request, because approving thirty policies through a batch endpoint is how
  somebody approves the twenty-ninth without reading it.
* **Resolution** is a dry run. It answers "what WOULD happen if this person
  asked this" without fetching anything, which is the only safe way to test an
  access policy.

CAPABILITIES. Authoring writes concepts, so it needs `concept.write`. Deciding
an artifact is a governance act — it decides who may see what — so it needs
`grant.manage`, the same capability that mints a consumer grant. Reading the
registry needs `lake.read`, because a reviewer who cannot see the policies
cannot be asked to approve them.
"""
from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ..db.session import Principal, TenantSession
from ..errors import HelixError
from .deps import get_principal, get_scoped, requires

router = APIRouter(prefix="/helix/api/v1", tags=["context"])


def _product(scoped: TenantSession, product_id: uuid.UUID):
    from sqlalchemy import text as sqltext
    row = scoped.session.execute(
        sqltext("SELECT id, lake_id, name FROM helix_context_products WHERE id = :p"),
        {"p": product_id},
    ).mappings().first()
    if row is None:
        raise HelixError(
            status=404, code="product.not_found",
            message="No such context product.",
            reason_code="PRODUCT_NOT_FOUND",
            remediation="Open the product from the catalogue and retry.",
        )
    return row


def _actor(principal: Principal):
    from .. import ledger
    return ledger.Actor.user(principal.user_id) if principal.user_id else None


# --------------------------------------------------------------------------- #
#  Authoring
# --------------------------------------------------------------------------- #
class AuthorBody(BaseModel):
    #: The folder `POST /connections/uploads` returned. The caller never chose
    #: it and cannot name another organisation's — the same containment the
    #: source connector relies on, reused rather than re-invented.
    root_path: str
    #: Restrict to particular agents. Absent means all nine.
    agents: list[str] | None = None
    #: Read only these filenames from the folder. Absent means everything new.
    files: list[str] | None = None
    #: Start the run and return its id immediately, instead of holding the
    #: request open until it finishes.
    #:
    #: The Studio sets this: nine readers over a folder of policies is a minute
    #: or more, and a browser holding one request for a minute cannot show the
    #: orchestration while it happens — which is the entire point of that
    #: screen. It polls `context/runs/{id}/progress` instead.
    #:
    #: Left FALSE by default so every existing caller — tests, scripts, the
    #: Playground — keeps the simple synchronous contract it was written
    #: against.
    background: bool = False


@router.post(
    "/products/{product_id}/context:author",
    tags=["context"],
    dependencies=[Depends(requires("concept.write"))],
)
def author_context(
    product_id: uuid.UUID,
    body: AuthorBody,
    principal: Principal = Depends(get_principal),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Read uploaded documents and propose context artifacts.

    Synchronous and bounded: nine agents over a handful of policy documents is
    seconds, not minutes, and a job row for it would add a state machine with
    nothing to manage. The streaming shape lives in the narration this returns,
    not in a background worker.
    """
    from ..context import authoring
    from ..graph.ontology_engine.passes import completer_for

    product = _product(scoped, product_id)

    root = Path(body.root_path)
    if not root.is_dir():
        raise HelixError(
            status=400, code="context.upload_missing",
            message="That upload folder is not readable.",
            reason_code="UPLOAD_MISSING",
            remediation="Upload the documents again — the folder may have been cleared.",
        )

    wanted = set(body.files or [])
    paths = sorted(
        p for p in root.iterdir()
        if p.is_file() and (not wanted or p.name in wanted)
    )
    if not paths:
        raise HelixError(
            status=400, code="context.no_documents",
            message="No documents were found to read.",
            reason_code="NO_DOCUMENTS",
            remediation="Upload at least one policy, procedure or guideline.",
        )

    complete = completer_for(scoped, lake_id=product["lake_id"], product_id=product_id)
    if complete is None:
        raise HelixError(
            status=409, code="model.unbound",
            message="No model is bound to the 'graph.induct' slot.",
            reason_code="MODEL_UNBOUND",
            remediation=(
                "Bind a model in the Model Catalogue. Context agents read "
                "documents; without a model there is nothing to read them."
            ),
        )

    if not body.background:
        # THE RUN ROW IS CREATED HERE TOO, and narrated durably.
        #
        # Both doors have to leave the same trace. When only the background path
        # recorded its narration, a run started from a script or a test was
        # invisible in the Studio — the panel came back empty for a run that had
        # completed perfectly, which reads as the run having been lost.
        #
        # The narration is ALSO returned inline, because a synchronous caller
        # has the whole result in hand and should not have to poll for the half
        # of it that describes what happened.
        from ..context import progress  # noqa: PLC0415

        run_id = authoring.start_run(
            scoped, lake_id=product["lake_id"], product_id=product_id,
            documents=[p.name for p in paths], actor=principal.user_id,
        )
        # COMMIT DROPS `app.org_id`, so it has to be renewed before the very
        # next statement. The transaction ends with the commit and the tenant
        # GUC is transaction-local by design — the alternative, session-level
        # SET, survives a connection returning to the pool and is a cross-tenant
        # read every other control still reports as correct.
        #
        # Without this the authoring run failed on its first write with
        # "tenant context not set", AFTER the caller had been told the upload
        # succeeded. `compile_routes` does the same two lines for the same
        # reason.
        scoped.session.commit()
        scoped.renew_context()

        narration: list[dict[str, Any]] = []
        durable = progress.Progress(principal.org_id, run_id)

        def say(phase: str, payload: dict[str, Any]) -> None:
            narration.append({"phase": phase, **payload})
            durable(phase, payload)

        out = authoring.run(
            scoped, complete,
            lake_id=product["lake_id"], product_id=product_id, paths=paths,
            actor=_actor(principal), actor_id=principal.user_id,
            only=body.agents, narrate=say, run_id=run_id,
        )
        return {**out, "narration": narration}

    # ---- background --------------------------------------------------------
    #
    # The run gets its OWN session on its own thread. Handing it this request's
    # session would be a session used after the response closed it, and the
    # first symptom would be a run that silently wrote nothing.
    #
    # The row is created HERE, synchronously, so the caller is handed an id that
    # already exists. Creating it on the thread would mean returning an id the
    # very next poll could fail to find — a race the client would experience as
    # "the run vanished".
    run_id = authoring.start_run(
        scoped, lake_id=product["lake_id"], product_id=product_id,
        documents=[p.name for p in paths], actor=principal.user_id,
    )
    # Same reason as the synchronous path above: the commit ends the
    # transaction and takes the tenant GUC with it.
    scoped.session.commit()
    scoped.renew_context()

    _spawn_authoring(
        org_id=principal.org_id, user_id=principal.user_id, run_id=run_id,
        lake_id=product["lake_id"], product_id=product_id,
        paths=[str(p) for p in paths], only=body.agents,
    )
    return {"run_id": str(run_id), "state": "running",
            "documents": [p.name for p in paths]}


def _spawn_authoring(*, org_id: uuid.UUID, user_id: uuid.UUID | None,
                     run_id: uuid.UUID, lake_id: uuid.UUID,
                     product_id: uuid.UUID, paths: list[str],
                     only: list[str] | None) -> None:
    """Run one authoring pass on a worker thread with its own session.

    A daemon thread rather than a job row. This is one bounded pass over a
    folder somebody just uploaded, with a durable narration a poller can read
    and a terminal state written whatever happens — a job table would add a
    state machine, a dispatcher and a retry policy to manage a task that already
    records everything it does.

    **The thread never lets an exception escape.** An unhandled one would leave
    the run `running` for ever and the Studio spinning at whatever phase it had
    reached. The failure is written to the row instead, where the person
    watching can read it.
    """
    import threading

    def _work() -> None:
        from ..context import authoring, progress
        from ..db.session import request_session
        from ..graph.ontology_engine.passes import completer_for
        from .. import ledger

        say = progress.Progress(org_id, run_id)
        try:
            with request_session(Principal(user_id=user_id, org_id=org_id)) as scoped:
                complete = completer_for(scoped, lake_id=lake_id,
                                         product_id=product_id)
                authoring.run(
                    scoped, complete,
                    lake_id=lake_id, product_id=product_id,
                    paths=[Path(x) for x in paths],
                    actor=ledger.Actor.user(user_id) if user_id else None,
                    actor_id=user_id, only=only, narrate=say,
                    run_id=run_id,
                )
                scoped.session.commit()
        except Exception as exc:  # noqa: BLE001 — see the docstring
            import logging
            logging.getLogger(__name__).exception("context: authoring run failed")
            say("failed", {"why": f"{type(exc).__name__}: {exc}"[:400]})
            try:
                with request_session(Principal(user_id=None, org_id=org_id)) as s2:
                    from sqlalchemy import text as _sql
                    s2.session.execute(
                        _sql("UPDATE helix_context_authoring_runs "
                             "   SET state = 'failed', degraded = :d,"
                             "       finished_at = now() WHERE id = :i"),
                        {"d": f"{type(exc).__name__}: {exc}"[:400], "i": run_id},
                    )
                    s2.session.commit()
            except Exception:  # noqa: BLE001
                logging.getLogger(__name__).exception(
                    "context: could not record the failure either")

    threading.Thread(target=_work, name=f"context-author-{run_id}",
                     daemon=True).start()


@router.get(
    "/products/{product_id}/context/runs/latest",
    tags=["context"],
    dependencies=[Depends(requires("lake.read"))],
)
def latest_run(
    product_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    from ..context import authoring
    product = _product(scoped, product_id)
    return {"run": authoring.latest(scoped, lake_id=product["lake_id"],
                                    product_id=product_id)}


# --------------------------------------------------------------------------- #
#  The registry
# --------------------------------------------------------------------------- #
@router.get(
    "/products/{product_id}/context/runs/{run_id}/progress",
    tags=["context"],
    dependencies=[Depends(requires("lake.read"))],
)
def run_progress(
    product_id: uuid.UUID,
    run_id: uuid.UUID,
    after: int = 0,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """What has happened in this run since phase `after`.

    Polled roughly once a second while a run is going, and read once when the
    Studio is reopened — which is what makes the orchestration survive a tab
    switch. `after` keeps a poll to one row and a slice rather than the whole
    narration each time.
    """
    from ..context import progress

    _product(scoped, product_id)
    out = progress.read(scoped, run_id, after=after)
    if not out:
        raise HelixError(
            status=404, code="context.run_not_found",
            message="No such authoring run.",
            reason_code="RUN_NOT_FOUND",
            remediation="Start a new run from the Context Studio.",
        )
    return out


class SyncBody(BaseModel):
    #: Skip the model pass and write bodies from the artifact's own fields.
    #: Faster, plainer, and always available — useful when the slot is unbound
    #: or a steward simply wants the graph updated now.
    deterministic: bool = False
    #: Start it and return a run id, instead of holding the request open.
    #: Drafting is concurrent, but the recompile that follows is minutes on a
    #: real product. See `AuthorBody.background` for why the default is off.
    background: bool = False


@router.post(
    "/products/{product_id}/context:clear",
    tags=["context"],
    dependencies=[Depends(requires("concept.write"))],
)
def clear_context(
    product_id: uuid.UUID,
    principal: Principal = Depends(get_principal),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Close every live context artifact on this product, so authoring can start over.

    **Why this needs to exist.** `registry.supersede` retires an old artifact
    only when a new one makes the same claim. Author a DIFFERENT document and
    nothing matches, so nothing closes and the two sets accumulate — which is
    how one product ends up holding the findings of every document ever dropped
    on it, with no way to say "forget that one, read this instead".

    **It closes; it does not delete.** See `registry.retire_all`. The rows keep
    their history and stop being live.

    NOT a sync. The concepts and edges a previous run published stay where they
    are: this clears the REGISTRY, and re-authoring then republishes. Wiping the
    model here would delete curation a person may have done on top of it.
    """
    # Imported here, like every other `..context` use in this module — the
    # package pulls in the model client and the agent prompts, and a route file
    # that imports it at module scope pays that cost on every boot.
    from ..context import registry  # noqa: PLC0415

    product = _product(scoped, product_id)
    closed = registry.retire_all(
        scoped,
        lake_id=product["lake_id"],
        product_id=product_id,
        actor=principal.user_id,
    )
    scoped.session.commit()
    return {"cleared": closed}


@router.post(
    "/products/{product_id}/context:sync",
    tags=["context"],
    dependencies=[Depends(requires("concept.write"))],
)
def sync_context(
    product_id: uuid.UUID,
    body: SyncBody | None = None,
    principal: Principal = Depends(get_principal),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Write every approved artifact into the model, and recompile.

    **Why this is its own act, and not a side effect of approving.** Approval is
    a judgement about one instruction. This is a write across the whole model —
    concepts, edges and a recompile — and firing it from a checkbox would mean a
    steward triggers a graph rewrite they did not ask for and cannot preview.

    Idempotent: the path is derived from the artifact id, so a second run
    supersedes rather than duplicates, and an unchanged registry writes nothing.
    """
    from ..context import sync
    from ..graph.ontology_engine.passes import completer_for

    product = _product(scoped, product_id)
    options = body or SyncBody()

    # The registry has to hold the types the sync is about to write. An org
    # created before this release has neither `Policy` nor `Guardrail`, and the
    # first `write_concept` would fail with an unregistered node type rather
    # than with anything a steward could act on.
    from ..graph.registry_seed import ensure_registry
    ensure_registry(scoped)

    complete = None
    if not options.deterministic:
        complete = completer_for(scoped, lake_id=product["lake_id"],
                                 product_id=product_id)

    if options.background:
        # The run row is created here, on the request thread, so the caller is
        # handed an id that already exists — see `_spawn_authoring` for why.
        from ..context import authoring

        run_id = authoring.start_run(
            scoped, lake_id=product["lake_id"], product_id=product_id,
            documents=["(context sync)"], actor=principal.user_id,
        )
        scoped.session.commit()
        _spawn_sync(
            org_id=principal.org_id, user_id=principal.user_id, run_id=run_id,
            lake_id=product["lake_id"], product_id=product_id,
            deterministic=options.deterministic,
        )
        return {"run_id": str(run_id), "state": "running"}

    narration: list[dict[str, Any]] = []

    out = sync.run(
        scoped, complete,
        lake_id=product["lake_id"], product_id=product_id,
        actor=_actor(principal),
        narrate=lambda phase, payload: narration.append({"phase": phase, **payload}),
    )

    # ---- RECOMPILE, OR THE ATLAS STILL SHOWS YESTERDAY ---------------------
    #
    # The default projection reads the RENDERED BUNDLE, not the concept table —
    # that is the whole point of `method_okf`, and it means a concept written
    # here is invisible in the Graph tab until the bundle is rebuilt. Leaving
    # that to the steward would make the most common outcome of this button "it
    # says it worked and I cannot see anything".
    recompiled: dict[str, Any] = {"attempted": False}
    if out.get("concepts"):
        try:
            # The SAME resolver the Compile tab uses. A second way to decide
            # which representation a product compiles into is a second thing to
            # disagree with the Methods picker, and the one nobody is watching
            # would be this one.
            from .compile_routes import _method_for  # noqa: PLC0415
            from .product_routes import scope_connection_ids  # noqa: PLC0415

            scoped.session.flush()
            method = _method_for(scoped, product_id)
            outcome = method.compile(
                scoped, lake_id=product["lake_id"], product_id=product_id,
                connection_ids=scope_connection_ids(
                    scoped, lake_id=product["lake_id"], product_id=product_id),
                actor=_actor(principal),
            )
            recompiled = {"attempted": True, "method": method.key,
                          **(outcome.as_dict() if hasattr(outcome, "as_dict") else {})}
        except Exception as exc:  # noqa: BLE001
            # NAMED, NOT SWALLOWED. The concepts and edges are written and
            # correct; only the projection is behind, and the steward needs to
            # know which of those two things went wrong.
            recompiled = {"attempted": True, "failed": f"{type(exc).__name__}: {exc}"[:300]}

    return {**out, "narration": narration, "recompiled": recompiled}


def _spawn_sync(*, org_id: uuid.UUID, user_id: uuid.UUID | None,
                run_id: uuid.UUID, lake_id: uuid.UUID, product_id: uuid.UUID,
                deterministic: bool) -> None:
    """Write the approved registry into the model on a worker thread.

    Narrates into the same run row the authoring pass uses, so the Studio has
    one place to read "what happened to these documents" — read, proposed,
    approved, synced — rather than two shapes to reconcile.
    """
    import threading

    def _work() -> None:
        from sqlalchemy import text as _sql

        from .. import ledger
        from ..context import progress, sync as sync_mod
        from ..db.session import request_session
        from ..graph.ontology_engine.passes import completer_for
        from ..graph.registry_seed import ensure_registry

        say = progress.Progress(org_id, run_id)
        try:
            with request_session(Principal(user_id=user_id, org_id=org_id)) as scoped:
                ensure_registry(scoped)
                complete = None
                if not deterministic:
                    complete = completer_for(scoped, lake_id=lake_id,
                                             product_id=product_id)
                out = sync_mod.run(
                    scoped, complete, lake_id=lake_id, product_id=product_id,
                    actor=ledger.Actor.user(user_id) if user_id else None,
                    narrate=say,
                )
                if out.get("concepts"):
                    say("recompiling", {"concepts": out["concepts"]})
                    try:
                        from .compile_routes import _method_for
                        from .product_routes import scope_connection_ids

                        scoped.session.flush()
                        method = _method_for(scoped, product_id)
                        outcome = method.compile(
                            scoped, lake_id=lake_id, product_id=product_id,
                            # THE PRODUCT'S OWN SOURCES, resolved exactly the way
                            # the Compile tab resolves them. Passing an empty list
                            # would render a bundle with the technical layer
                            # missing, and the Atlas would show the context layer
                            # arriving as everything else vanished.
                            connection_ids=scope_connection_ids(
                                scoped, lake_id=lake_id, product_id=product_id),
                            actor=ledger.Actor.user(user_id) if user_id else None,
                        )
                        out["recompiled"] = {
                            "attempted": True, "method": method.key,
                            **(outcome.as_dict() if hasattr(outcome, "as_dict") else {}),
                        }
                    except Exception as exc:  # noqa: BLE001
                        # NAMED, NOT SWALLOWED. Concepts and edges are written
                        # and correct; only the projection is behind, and the
                        # steward needs to know which of the two went wrong.
                        out["recompiled"] = {
                            "attempted": True,
                            "failed": f"{type(exc).__name__}: {exc}"[:300],
                        }
                scoped.session.execute(
                    _sql("UPDATE helix_context_authoring_runs "
                         "   SET state = 'complete', sync_result = CAST(:r AS jsonb),"
                         "       finished_at = now() WHERE id = :i"),
                    {"r": _json_dump(out), "i": run_id},
                )
                scoped.session.commit()
                say("sync_complete", {"concepts": out.get("concepts"),
                                      "edges": out.get("edges"),
                                      "recompiled": out.get("recompiled")})
        except Exception as exc:  # noqa: BLE001
            import logging
            logging.getLogger(__name__).exception("context: sync failed")
            say("failed", {"why": f"{type(exc).__name__}: {exc}"[:400]})
            try:
                with request_session(Principal(user_id=None, org_id=org_id)) as s2:
                    s2.session.execute(
                        _sql("UPDATE helix_context_authoring_runs "
                             "   SET state = 'failed', degraded = :d,"
                             "       finished_at = now() WHERE id = :i"),
                        {"d": f"{type(exc).__name__}: {exc}"[:400], "i": run_id},
                    )
                    s2.session.commit()
            except Exception:  # noqa: BLE001
                logging.getLogger(__name__).exception(
                    "context: could not record the failure either")

    threading.Thread(target=_work, name=f"context-sync-{run_id}",
                     daemon=True).start()


def _json_dump(value: Any) -> str:
    import json
    return json.dumps(value, default=str)


@router.get(
    "/products/{product_id}/context/artifacts",
    tags=["context"],
    dependencies=[Depends(requires("lake.read"))],
)
def list_artifacts(
    product_id: uuid.UUID,
    state: str = "proposed,approved",
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """The registry as it stands, enforcing kinds first.

    `enforceable` and `unbound` are computed rather than stored: whether an
    artifact can match depends on concepts that move, so a stored flag would go
    stale the first time somebody renames an entity.
    """
    from ..context import artifacts as art_mod
    from ..context import registry

    product = _product(scoped, product_id)
    states = tuple(s.strip() for s in state.split(",") if s.strip())
    rows = registry.live(scoped, lake_id=product["lake_id"],
                         product_id=product_id, states=states)

    # WHAT HAS AND HAS NOT REACHED THE REPOSITORY. Approving makes an artifact
    # enforce; it does not publish it. Without this the registry says
    # "110 approved" while the Atlas says "Context · 0" and nothing on either
    # screen connects the two.
    published = registry.published_ids(
        scoped, lake_id=product["lake_id"], product_id=product_id,
    )
    approved_rows = [r for r in rows if r["state"] == "approved"]
    unpublished = [r for r in approved_rows if str(r["id"]) not in published]

    return {
        "artifacts": [_as_json(r) for r in rows],
        "kinds": art_mod.KINDS,
        "enforcing": sorted(art_mod.ENFORCING),
        "counts": {
            "total": len(rows),
            "approved": sum(1 for r in rows if r["state"] == "approved"),
            "proposed": sum(1 for r in rows if r["state"] == "proposed"),
            # COUNTS WHAT THE BADGE AND THE TOOLTIP BOTH SAY: artifacts that
            # cannot match at runtime. Per artifact, `unbound` is the LIST of
            # mentions with no concept, and almost every artifact has one —
            # "another employee" is not a thing a product models. Counting rows
            # with a non-empty list therefore reported 22 of 22 unbound while
            # four were approved and enforcing, which reads as a registry that
            # does nothing.
            "unbound": sum(1 for r in rows if not r["enforceable"]),
            #: Approved and IN the repository, versus approved and waiting for a
            #: sync. `unpublished` is what the registry offers to fix.
            "published": len(approved_rows) - len(unpublished),
            "unpublished": len(unpublished),
            "enforcing": sum(1 for r in rows if r["kind"] in art_mod.ENFORCING),
        },
    }


def _as_json(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    for key in ("id", "lake_id", "product_id", "run_id", "overrides_id",
                "superseded_by_id", "decided_by", "source_passage_id"):
        if out.get(key) is not None:
            out[key] = str(out[key])
    for key in ("effective_from", "effective_to", "recorded_from", "recorded_to",
                "decided_at"):
        if out.get(key) is not None:
            out[key] = out[key].isoformat()
    return out


class BindBody(BaseModel):
    mention: str
    #: `null` unbinds. A steward who bound the wrong concept must be able to
    #: undo it without deleting the artifact and losing its provenance.
    concept_id: uuid.UUID | None = None


@router.get(
    "/products/{product_id}/context/bindable",
    tags=["context"],
    dependencies=[Depends(requires("lake.read"))],
)
def bindable_concepts(
    product_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Concepts a steward may bind a mention to, business layer first."""
    from ..context import registry
    product = _product(scoped, product_id)
    return {"concepts": registry.bindable(scoped, lake_id=product["lake_id"],
                                          product_id=product_id)}


@router.post(
    "/context/artifacts/{artifact_id}:bind",
    tags=["context"],
    dependencies=[Depends(requires("grant.manage"))],
)
def bind_artifact(
    artifact_id: uuid.UUID,
    body: BindBody,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Point one mention at a concept.

    THE STEP THE EXTRACTOR CANNOT TAKE. A policy says "Compensation"; this
    product models `Pay Grade` and `Payslip`. Neither is a synonym in general,
    and only a person knows which the sentence meant.

    Not done by fuzzy match on ingest, deliberately: a policy bound to the WRONG
    concept is worse than one bound to none. The unbound artifact announces
    itself and refuses to be approved; the mis-bound one is approved, enforced,
    and refuses the wrong people quietly.

    Behind `grant.manage` rather than `concept.write` — choosing what a policy
    applies to is deciding who it will refuse.
    """
    from sqlalchemy import text as sqltext

    from ..context import registry

    registry.rebind(scoped, artifact_id, mention=body.mention,
                    concept_id=body.concept_id)

    # RE-CHECK SUPERSESSION, because binding is what makes it decidable.
    #
    # `supersede` runs at the end of an authoring pass, when a v2 artifact the
    # extractor could bind on its own already knows which concepts it is about.
    # One that needed a HUMAN to bind it was unbound at that moment, and an
    # unbound artifact supersedes nothing — correctly, since it could not be
    # enforced. So without this, v1 and v2 both stay live and the resolver holds
    # two instructions about the same thing, which is the exact ambiguity
    # supersession exists to remove.
    closed: list = []
    if body.concept_id is not None:
        row = scoped.session.execute(
            sqltext(
                "SELECT lake_id, product_id FROM helix_context_artifacts "
                "WHERE id = :a"
            ),
            {"a": artifact_id},
        ).mappings().first()
        if row is not None:
            closed = registry.supersede(
                scoped, lake_id=row["lake_id"], product_id=row["product_id"],
                new_ids=[artifact_id],
            )

    return {"artifact_id": str(artifact_id), "mention": body.mention,
            "concept_id": str(body.concept_id) if body.concept_id else None,
            "superseded": closed}


class DecideBody(BaseModel):
    state: str = Field(pattern="^(approved|rejected)$")
    reason: str | None = None


@router.post(
    "/context/artifacts/{artifact_id}:decide",
    tags=["context"],
    dependencies=[Depends(requires("grant.manage"))],
)
def decide_artifact(
    artifact_id: uuid.UUID,
    body: DecideBody,
    principal: Principal = Depends(get_principal),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Approve or reject one artifact.

    **One at a time, deliberately.** A bulk-approve control is how the
    twenty-ninth policy gets approved without being read, and these are the rows
    that decide who may see what.
    """
    from ..context import registry
    closed: list = []
    try:
        closed = registry.decide(scoped, artifact_id, state=body.state,
                                 actor=principal.user_id, reason=body.reason)
    except ValueError as exc:
        raise HelixError(
            status=409, code="context.unbound",
            message=str(exc),
            reason_code="ARTIFACT_UNBOUND",
            remediation=(
                "Bind it to a concept this product models, or reject it. An "
                "unbound policy cannot match at runtime, and a policy that "
                "never matches reads exactly like permission."
            ),
        ) from None
    return {"artifact_id": str(artifact_id), "state": body.state,
            "superseded": closed}


# --------------------------------------------------------------------------- #
#  Resolution, as a dry run
# --------------------------------------------------------------------------- #
class ResolveBody(BaseModel):
    #: Who is asking. Free-form because the caller's identity model is its own
    #: — Agent Fabric knows roles Helix does not.
    actor: dict[str, Any] = Field(default_factory=dict)
    question: str | None = None
    #: Concepts the request touches. The Entity Resolver's output; passed in so
    #: this endpoint can be exercised before that half exists.
    subjects: list[str] = Field(default_factory=list)
    attribute: str | None = None


@router.post(
    "/products/{product_id}/context:resolve",
    tags=["context"],
    dependencies=[Depends(requires("lake.read"))],
)
def resolve_context(
    product_id: uuid.UUID,
    body: ResolveBody,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """What WOULD happen if this actor asked this. Fetches nothing.

    The only safe way to test an access policy: a dry run that reaches no data
    cannot leak the value it is deciding about.
    """
    from ..context import resolve as resolver

    product = _product(scoped, product_id)
    out = resolver.resolve(
        scoped,
        product_id=product_id, lake_id=product["lake_id"],
        actor=body.actor, subject_concept_ids=set(body.subjects),
        attribute=body.attribute, question=body.question,
        record=True,
    )
    return {
        "decision": out.decision,
        "allowed": out.allowed,
        "reason": out.reason,
        "applied": out.applied,
        "considered": out.considered,
        "inconclusive": out.inconclusive,
        "mask": out.mask,
        # The artifact that SET the decision, not merely the first that fired.
        "decided_by": out.decided_by,
        "requires_approval": out.requires_approval,
        "informs": out.informs,
    }

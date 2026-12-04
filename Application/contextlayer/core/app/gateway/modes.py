"""The three consumption modes.

*"We shared the product — but how does the consumer's agent know how to use the
bundle, the index, the concepts?"* The reframe that answers it: **the bundle
never leaves home.** Consumers receive *operations over the bundle*, never the
files, so they never need to understand its structure.

| Mode | Who retrieves and synthesises | Must they understand the bundle? |
|---|---|---|
| **1 · `ask`** — room service | we do, our model | **never** |
| **2 · primitives** — the buffet | they do, their model | only the operations |
| **bundle export** | the coding agent, on files | yes — which is why it is gated |

The export is the one path where a consumer genuinely must understand OKF
structure, and that is exactly why it is approval-gated and discouraged: **the
zip carries the files but none of the machinery.** Retrieval, masking, governed
SQL, citations and revocation all die at the platform boundary. Live consumption
is where the intelligence they would otherwise have to build is already running
— that is what a Context Product *is*.

One certification nuance that must not be blurred: for Mode 1, certifying the
Gateway's answers certifies theirs. For **Mode 2 the platform certifies
retrieval quality, not synthesis** — the suite grades whether `search` and
`get_concept` return the right concepts with the right policy applied. Synthesis
correctness belongs to the consuming team.
"""
from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import text as sqltext

from .. import ledger
from ..db.session import TenantSession
from ..errors import not_found
from ..graph import api as graph_api
from ..graph.asof import TemporalCoordinate, coordinate_from_request
from ..okf import trust
from ..retrieval import pipeline
from .pep import Grant, MaskingPolicy, answer_envelope

log = logging.getLogger("helix.gateway.modes")


# --------------------------------------------------------------------------- #
#  Mode 1 · ask — the Gateway does all the thinking
# --------------------------------------------------------------------------- #
def ask(
    scoped: TenantSession,
    *,
    question: str,
    grant: Grant,
    actor: ledger.Actor,
    synthesize=None,
    request_id: str | None = None,
) -> dict[str, Any]:
    """One tool. The whole pipeline runs server-side.

    Their integration is about ten lines plus one sentence of prompting — and
    with MCP it is near zero, because the tool description *is* the prompting
    and we wrote it.
    """
    coord = _coord_for(scoped, grant)
    masking = MaskingPolicy(grant.masking_policy)

    # The grant names a product, and the pipeline has always accepted one --
    # they simply never met here. Without it the layer predicate resolves to
    # `product_id IS NULL`, so a product that compiles its OWN meaning layer
    # served nothing at all through the Gateway: every answer came back "I have
    # no governed context for this question", which reads as an empty product
    # rather than as a bug.
    result = pipeline.retrieve(
        scoped, question=question, lake_id=grant.lake_id, coord=coord,
        masking=masking, request_id=request_id, product_id=grant.product_id,
    )

    package = result.package
    answer: str | None = None
    confidence: float | None = None

    # THE MISSING BRANCH, and the defect it caused. `synthesize` was a parameter
    # nobody passed -- not the REST route, not the MCP tool -- so whenever
    # retrieval SUCCEEDED the code fell through both arms below and returned
    # `answer: None` while `outcome` still said "answer". A consumer received
    # citations and an empty answer, and the ledger recorded a served answer
    # that did not exist. Mode 1 -- "the Gateway does the thinking" -- had never
    # once run, on any transport.
    #
    # It is resolved HERE rather than at the two call sites, because two call
    # sites passing their own synthesiser is how the transports drift, which is
    # the same divergence already found in feedback and metrics.
    if synthesize is None:
        synthesize = _synthesiser(scoped, grant)

    outcome_override: str | None = None

    if synthesize is not None and package.items:
        # One model call over ~8 WHOLE concepts, not 50 text chunks. The
        # consumption playbook, if the product carries one, orders the Skills
        # server-side before this call.
        try:
            answer = synthesize(question, package.to_prompt_context())
            confidence = 0.85 if package.pinned_count else 0.6
        except Exception as exc:  # noqa: BLE001
            # A degraded model is not an absent answer and must not read as one.
            log.warning("answer synthesis degraded: %s", exc, exc_info=True)
            # The REASON travels with the refusal. "Degraded" on its own sends an
            # operator to the logs of a process they may not be able to read,
            # and a consumer cannot tell a model outage from an empty product.
            answer = (
                "The evidence for this question was retrieved and is attached, "
                "but the answer model did not respond, so nothing was written. "
                "The citations below are complete and were not fabricated. "
                f"Reason: {type(exc).__name__}: {str(exc)[:200]}"
            )
            confidence = None
            outcome_override = "degraded"
    elif package.items:
        # Evidence found, no answer model bound to `retrieval.answer`. Stated,
        # never silent: the consumer gets the citations and is told plainly that
        # no synthesis happened, rather than an empty string that reads as a
        # product with nothing to say.
        answer = (
            "This deployment has no answer model bound, so no answer was "
            "synthesised. The governing material for this question was found "
            "and is cited below; read it directly, or bind a model to the "
            "`retrieval.answer` slot."
        )
        confidence = None
        outcome_override = "evidence_only"
    elif not package.items:
        # An honest refusal beats a fabricated answer. `no_grounded_answer` is
        # itself a Learn signal, so a coverage gap that nobody reports still
        # gets counted.
        answer = (
            "I have no governed context for this question in this product. "
            "Nothing was fabricated."
        )
        confidence = 0.0

    citations = _citations(scoped, package)
    entry_id = ledger.write(
        scoped,
        event_type="gateway.answered",
        actor=actor,
        subject_kind="product",
        subject_id=grant.product_id,
        lake_id=grant.lake_id,
        product_version_id=grant.product_version_id,
        payload={
            "mode": "ask",
            "grant_id": str(grant.id),
            "cited": [c["path"] for c in citations],
            "pinned_count": package.pinned_count,
            "truncated": package.truncated,
            "confidence": confidence,
            "hop_ms": result.hop_ms,
        },
        correlation_id=request_id,
    )

    _record_utilization(scoped, grant.lake_id, package, citations)

    envelope = answer_envelope(
        answer=answer,
        citations=citations,
        confidence=confidence,
        product_version=str(grant.product_version_id) if grant.product_version_id else None,
        ledger_id=entry_id,
        resolved_at=package.resolved_at,
        policy_actions=_policy_actions(package, masking),
        warnings=result.warnings,
    )
    if outcome_override:
        envelope["outcome"] = outcome_override
    # The shape that must be impossible. `outcome: "answer"` with no answer is
    # what this endpoint returned on every successful retrieval, and it is worse
    # than an error: the ledger recorded a served answer, the consumer's agent
    # got an empty string, and nothing anywhere said so.
    if not (envelope.get("answer") or "").strip():
        envelope["outcome"] = envelope.get("outcome") or "no_answer"
        if envelope["outcome"] == "answer":
            envelope["outcome"] = "no_answer"
    return envelope


ANSWER_PROMPT = """You are answering from a governed context product.

THE GOVERNING MATERIAL
{context}

RULES
- Answer ONLY from the material above. It is the whole of what you may use.
- Material marked [GOVERNING - always included] constrains the answer even when
  it was not what the question asked about. If it changes the answer, say so.
- Material marked [REDACTED] exists and you may not read it. If it bears on the
  question, say that a governing item could not be read rather than answering
  around it.
- Cite by the NAME of the material you used, and nothing else, in bold:
  `**[Compensation and Payroll Standard]**`. Never a file extension, a section
  number, a heading path or a page. The full location is recorded on the
  evidence attached to the answer, where a reader who is auditing will look for
  it; inline it only breaks the sentence.
  KEPT IN STEP WITH `gateway/hybrid.py`'s ANSWER_PROMPT deliberately. That one
  serves the Playground and this one serves the gateway and MCP — the Playground
  exists to rehearse what a real consumer gets, so a citation style that differs
  between them makes the rehearsal lie.
- If the material does not answer the question, say exactly that. A wrong
  confident answer from a governed product is worse than no answer, because the
  reader has no way to tell.

QUESTION
{question}

Answer in plain prose. No preamble."""


def _synthesiser(scoped: TenantSession, grant):
    """The `retrieval.answer` model, or None when nothing is bound.

    Resolved through the task slot like every other model call, so an answer is
    governed by the same allowlist, ledger and swap-without-deploy machinery as
    the induction pass.

    **THE GRANT'S SCOPE IS PASSED, and omitting it disabled Mode 1 entirely.**

    `scope_row` falls back to a ContextVar that middleware sets by matching
    `/lakes/{uuid}` or `/products/{uuid}` in the request path. No consumption
    path has that shape: MCP arrives at `/v2/mcp/{id}/rpc` and the REST ask
    carries its product in the BODY. So `active_product` was always None here,
    resolution skipped the product and lake tiers, fell through to the ORG slot
    mapping -- which the Model Fabric never writes -- and reported "no answer
    model bound" over a product that had chosen one at Compose.

    The three `hybrid.py` call sites already pass `grant.lake_id` and
    `grant.product_id`; this one did not, which is why `ask_hybrid` synthesised
    and `ask_context` returned citations only. One call site out of four, and
    it was the headline one.

    Returns None rather than raising: a deployment with no answer model is a
    valid deployment that serves Mode 2 primitives, and the caller states that
    plainly instead of failing.
    """
    from ..graph.induct import completer  # noqa: PLC0415

    complete = completer(
        scoped, "retrieval.answer",
        fallback="", max_tokens=1500,
        lake_id=grant.lake_id, product_id=grant.product_id,
    )
    if complete is None:
        return None

    def _synthesise(question: str, context: str) -> str:
        # The retrieved bodies are the customer's own accepted meaning, but that
        # meaning was often extracted FROM documents, so the same boundary the
        # ontology engine uses applies here: the material is quoted data, the
        # instructions are outside it.
        from ..docs import untrusted  # noqa: PLC0415

        fenced = untrusted.fence([{"id": "context", "text": context}])
        return complete(
            untrusted.preamble(fenced.token)
            + "\n\n"
            + ANSWER_PROMPT.format(context=fenced.body, question=question)
        )

    return _synthesise


# --------------------------------------------------------------------------- #
#  Mode 2 · primitives — their model does the thinking
# --------------------------------------------------------------------------- #
def index(scoped: TenantSession, *, grant: Grant) -> dict[str, Any]:
    """The product's table of contents — where the bundle's index surfaces.

    This is OKF's own progressive-disclosure principle, served as an endpoint
    rather than a file: read the index, pick what you need, fetch only that.
    """
    coord = _coord_for(scoped, grant)
    tsql, tparams = _temporal(coord)
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT c.path, c.title, c.description, c.ai_summary,
                   nt.key AS node_type, c.sensitivity
            FROM helix_concepts c
            JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
            -- F13. `coord` is resolved above and used to be dropped here,
            -- so a pinned consumer got a version-correct ANSWER and a
            -- LIVE index. Worse than a wholly-live path: the answer
            -- looked right, so nobody checked the index.
            WHERE c.lake_id = :lake AND {temporal}
              AND c.lifecycle = 'active'
              AND (c.product_id = :pid OR c.product_id IS NULL)
            ORDER BY nt.key, c.path,
                     (c.product_id IS NOT NULL) DESC   -- product layer wins
            """.format(temporal=tsql)
        ),
        {"lake": grant.lake_id, "pid": grant.product_id, **tparams},
    ).all()

    masking = MaskingPolicy(grant.masking_policy)
    grouped: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        # Masked concepts are LISTED but not readable. Omitting them entirely
        # would hide that governed material exists, which is the same mistake as
        # dropping a masked rule from a context package.
        # `may_read`, not a second copy of the comparison. `_ORDER` is a TUPLE
        # and this called `.get` on it, so every index request raised
        # AttributeError. Worse, had it worked as written it would have failed
        # OPEN: an unregistered sensitivity class defaulted to readable, where
        # `may_read` treats an unknown class as the most sensitive — because
        # failing open on a tag nobody registered is how a new tag becomes a
        # leak.
        readable = masking.may_read(r)
        grouped.setdefault(r.node_type, []).append(
            {
                "path": r.path, "title": r.title,
                "description": (r.ai_summary or r.description) if readable else None,
                "readable": readable,
            }
        )

    return {
        "product_version": str(grant.product_version_id) if grant.product_version_id else None,
        "resolved_at": coord.echo(),
        "concepts_by_type": grouped,
        "total": len(rows),
        "authority": _read_only(),
    }


def search(
    scoped: TenantSession, *, query: str, grant: Grant, limit: int = 10
) -> dict[str, Any]:
    """Seeding, exposed. **The same policy door as `ask`.**"""
    from ..retrieval.seed import get_seeder

    coord = _coord_for(scoped, grant)
    seeder = get_seeder(scoped, lake_id=grant.lake_id)
    seeds = seeder.seed(
        scoped, query=query, lake_id=grant.lake_id, coord=coord, limit=limit,
        product_id=grant.product_id,
    )

    nodes = graph_api.fetch_nodes(
        scoped, lake_id=grant.lake_id, product_id=grant.product_id,
        concept_ids=[s.concept_id for s in seeds],
        coord=coord,
    )
    by_id = {n.id: n for n in nodes}
    masking = MaskingPolicy(grant.masking_policy)

    return {
        "results": [
            {
                "path": by_id[s.concept_id].path,
                "title": by_id[s.concept_id].title,
                "score": s.score,
                # `why` travels to the consumer too: a Mode-2 agent that can see
                # WHY a concept matched can decide whether to trust it.
                "why": s.why,
                "readable": masking.may_read(by_id[s.concept_id]),
            }
            for s in seeds
            if s.concept_id in by_id
        ],
        "resolved_at": coord.echo(),
        "authority": _read_only(),
    }


def get_concept(scoped: TenantSession, *, path: str, grant: Grant) -> dict[str, Any]:
    """One whole concept, with its trust surface."""
    coord = _coord_for(scoped, grant)
    temporal, tparams = __import__(
        "app.graph.asof", fromlist=["temporal_sql"]
    ).temporal_sql("c", coord)

    row = scoped.session.execute(
        sqltext(
            f"""
            SELECT c.id, c.path, c.title, c.description, c.ai_summary, c.body_md,
                   c.frontmatter, c.sensitivity, c.lifecycle,
                   c.not_definitions, nt.key AS node_type
            FROM helix_concepts c
            JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
            WHERE c.lake_id = :lake AND c.path = :path AND {temporal}
              AND (c.product_id = :pid OR c.product_id IS NULL)
            ORDER BY (c.product_id IS NOT NULL) DESC   -- product layer wins
            LIMIT 1
            """
        ),
        {"lake": grant.lake_id, "path": path, "pid": grant.product_id, **tparams},
    ).first()

    if row is None:
        raise not_found(message="No such concept in this product.")

    masking = MaskingPolicy(grant.masking_policy)
    # `may_read`, not `_ORDER.get(...)`. `_ORDER` is a TUPLE, so calling `.get`
    # on it raised AttributeError and this operation returned HTTP 500 on BOTH
    # transports for every consumer that actually held `concept:read` — the
    # scope gate refuses earlier for everyone else, which is why it stayed
    # hidden. The identical bug was fixed in `index()` and left here.
    #
    # `may_read` also fails CLOSED on an unregistered sensitivity class, where
    # the hand-rolled comparison defaulted to readable.
    if not masking.may_read(row):
        # A stub, not a 403: the consumer learns the concept exists and that
        # their grant does not cover it, which is actionable.
        return {
            "path": row.path, "title": row.title, "redacted": True,
            "sensitivity": row.sensitivity,
            "note": "This concept exists but your grant does not permit reading it.",
            "authority": _read_only(),
        }

    payload = {
        "path": row.path,
        "title": row.title,
        "type": row.node_type,
        "summary": row.ai_summary,
        "description": row.description,
        "body": row.body_md,
        # Anti-definitions travel with the concept, always.
        "not": row.not_definitions or [],
        "trust": trust.summarise(row.frontmatter or {}, row.body_md or ""),
        "lifecycle": row.lifecycle,
        "resolved_at": coord.echo(),
        "authority": _read_only(),
    }

    # ---- FIELD-LEVEL RULES, which had no caller anywhere ------------------ #
    #
    # A grant's `masking_policy` carries TWO kinds of rule and only one was ever
    # enforced. `may_read` handles `sensitivity` — whole-concept visibility —
    # and is applied above. The `fields` half is what `pep.apply_masking`
    # implements: redact, hash or partially show a named or pattern-matched
    # field wherever it appears in the payload.
    #
    # `apply_masking` had ZERO callers. So a product owner could write
    # `fields: {"~salary|ssn": "redact"}` into a grant, see it stored, see it
    # echoed back by the grants API — and every one of those fields was served
    # in full. A policy that is accepted and not applied is worse than one that
    # is refused, because the owner believes the restriction is in force.
    #
    # Applied HERE, after the read decision: masking a payload the consumer is
    # not entitled to see at all would be masking something that must not be
    # returned in the first place.
    from . import pep  # noqa: PLC0415

    actions: list[Any] = []
    payload = pep.apply_masking(payload, grant.masking_policy or {}, actions=actions)
    if actions:
        # NAMED, not silent. A consumer receiving a redacted body must be able
        # to tell it apart from a concept that genuinely says nothing there.
        payload["policy_actions"] = [a.as_dict() for a in actions]
    return payload


def traverse(
    scoped: TenantSession,
    *,
    grant: Grant,
    from_path: str,
    depth: int = 2,
    edge_types: list[str] | None = None,
) -> dict[str, Any]:
    """Let their agent walk the graph itself.

    Bounded exactly as ``neighborhood()`` is, because a consumer-facing
    unbounded traversal is a denial-of-service surface as well as a context-
    window problem.
    """
    coord = _coord_for(scoped, grant)

    # THE SEED MUST BE INSIDE THE GRANT'S LAYER.
    #
    # This matched on `lake_id` alone, so a consumer holding a grant for product
    # A could name a path belonging to product B in the same lake and have it
    # resolve. The message even says "in this product" while the predicate never
    # mentioned one — and `not_found` versus a returned root is itself the
    # answer to "does product B have a concept called X?".
    #
    # `_layer_predicate` is the canonical overlay form and is what every other
    # read in the graph API uses; a second hand-written predicate here is how
    # the two would come to disagree.
    layer_sql, layer_params = graph_api._layer_predicate(grant.product_id)
    root = scoped.session.execute(
        sqltext(
            "SELECT c.id FROM helix_concepts c "
            # F13: the traversal itself takes `coord`, and its ROOT lookup did
            # not — so a pinned traverse started from whatever Dev calls that
            # path today and then walked the frozen graph from it.
            " WHERE c.lake_id = :l AND c.path = :p AND " + _temporal(coord)[0] + " "
            f"   AND {layer_sql}"
        ),
        {"l": grant.lake_id, "p": from_path, **layer_params, **_temporal(coord)[1]},
    ).scalar_one_or_none()

    if root is None:
        raise not_found(message="No such concept in this product.")

    result = graph_api.neighborhood(
        scoped, lake_id=grant.lake_id, product_id=grant.product_id,
        seeds=[root], depth=depth,
        edge_types=edge_types, coord=coord,
    )

    # SENSITIVITY, applied exactly as `index` applies it.
    #
    # This returned every node's path, title and type with no
    # masking at all, while `index` and `get_concept` both honour the grant's
    # policy. So the cheapest way to read a `pii` concept's title was to
    # traverse to it instead of asking for it — the grant said "reads up to
    # internal" and one of three doors ignored it.
    #
    # LISTED BUT NOT READABLE, like `index`: omitting the node entirely would
    # silently change the SHAPE of the graph a consumer sees, making an edge
    # appear to terminate nowhere.
    masking = MaskingPolicy(grant.masking_policy)

    return {
        "nodes": [
            {"path": n.path,
             "title": n.title if masking.may_read(n) else None,
             "type": n.node_type,
             "readable": masking.may_read(n)}
            for n in result.nodes
        ],
        "edges": [
            {"from": str(e.from_id), "edge_type": e.edge_type, "to": str(e.to_id),
             "family": e.family}
            for e in result.edges
        ],
        "truncated": result.truncated,
        "truncation_reason": result.truncation_reason,
        "resolved_at": result.resolved_at,
        "authority": _read_only(),
    }


# --------------------------------------------------------------------------- #
#  The governed middle path — the agent-bundle export
# --------------------------------------------------------------------------- #
def export_agent_bundle(
    scoped: TenantSession, *, grant: Grant, product_version: str
) -> dict[str, str]:
    """`skill_index.md` + one `SKILL.md` per Skill + semantic models.

    The native packaging format of Claude Code, Cursor, Copilot and Cortex Code,
    so a coding agent consumes a Helix product with zero integration work.

    Three rules keep it honest, and they are the difference between a
    distribution and an escape: the bundle is a **version-stamped snapshot**,
    every skill **links back to its live concept URL**, and bundles
    **regenerate on release**. Without those it is a copy that silently ages
    while the lake moves on.
    """
    from ..okf.reader import OKFConcept
    from ..okf.writer import write_skill_md

    # F13. This mode never resolved a coordinate AT ALL — it was not that the
    # pin was computed and dropped, there was no pin. A consumer exporting the
    # agent bundle for a frozen version got Dev.
    coord = _coord_for(scoped, grant)
    tsql, tparams = _temporal(coord)

    rows = scoped.session.execute(
        sqltext(
            """
            SELECT c.path, c.title, c.description, c.body_md, c.frontmatter
            FROM helix_concepts c
            JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
            -- F13: was a hardcoded live read beside a resolved `coord`.
            WHERE c.lake_id = :lake AND {temporal}
              AND c.lifecycle = 'active' AND nt.key = 'Skill'
            ORDER BY c.path
            """.format(temporal=tsql)
        ),
        {"lake": grant.lake_id, **tparams},
    ).all()

    files: dict[str, str] = {}
    entries: list[str] = []

    for r in rows:
        concept = OKFConcept(
            path=f"{r.path}.md", frontmatter=r.frontmatter or {}, body=r.body_md or ""
        )
        name = r.path.rsplit("/", 1)[-1]
        files[f"skills/{name}/SKILL.md"] = write_skill_md(
            concept,
            product_version=product_version,
            concept_url=f"/helix/lakes/{grant.lake_id}/concepts/{r.path}",
        )
        entries.append(f"* [{r.title or name}](skills/{name}/SKILL.md) - {r.description or ''}")

    files["skill_index.md"] = "\n".join(
        [
            f"# Skills · product version {product_version}",
            "",
            "> Version-stamped snapshot. Every skill links back to its live concept.",
            "> Bundles regenerate on release — do not edit these files.",
            "",
            "> **This bundle carries the files but none of the machinery.** "
            "Retrieval, masking, governed SQL, citations and revocation all live "
            "at the platform boundary. Live consumption is where the intelligence "
            "you would otherwise build is already running.",
            "",
            *entries,
        ]
    )
    return files


# --------------------------------------------------------------------------- #
#  helpers
# --------------------------------------------------------------------------- #

# --------------------------------------------------------------------------- #
#  Operations every transport shares
#
#  These two lived twice — once inside the REST route, once inside the MCP tool
#  dispatcher — with the same intent and different behaviour. That is the exact
#  defect this codebase has produced four times now (two OKF renderers, two
#  derivation vocabularies, two scope gates), and it always presents the same
#  way: the copies agree on the happy path and disagree on the edge, so the
#  divergence is invisible until a consumer hits it.
#
#  What differed here: voting on a ledger id that was not yours returned a 404
#  with a remediation over REST, and `{"recorded": false}` with no explanation
#  over MCP — so an agent was told nothing and could only guess. And the metrics
#  registry existed on MCP alone, which makes "the same governed contract"
#  untrue depending on how you connect.
# --------------------------------------------------------------------------- #


def record_feedback(
    scoped: TenantSession,
    *,
    ledger_entry_id: uuid.UUID,
    vote: str | None,
    reason: str | None,
    org_id: uuid.UUID,
    service_account_id: uuid.UUID,
    principal: Any = None,
) -> dict[str, Any]:
    """Vote on an answer. A signal, never an edit.

    Keyed to the ledger id, which already pins version, citations, persona and
    maskings — so a vote is one field over existing state rather than new
    capture.

    **A down-vote changes nothing in the graph.** It clusters into eval-case
    candidates and feeds the learning loop, where a human decides whether
    anything should change. A platform where consumer votes silently edited
    meaning would be a platform where the loudest consumer writes the ontology.

    Raises `not_found` when no answer of this consumer's carries that id — the
    same refusal on every transport. A consumer may only vote on its own
    answers, and telling one that its vote was "not recorded" without saying why
    leaves it unable to tell a typo from a permission boundary.
    """
    # ---- THE GRANT IS CHECKED, not just the token scope ------------------- #
    #
    # This route ran on `consumer.require("feedback:write")` alone — a check
    # against the SCOPES IN THE TOKEN. Every other consume operation goes
    # through `pep.authorise`, which resolves the grant and is where revocation
    # and expiry actually live. So a consumer whose product grant had been
    # revoked kept writing feedback for as long as its token remained valid:
    # access removed, and one door still open.
    #
    # The product comes from the ANSWER, not from the caller. A consumer must
    # not be able to name a product to be authorised against — the answer being
    # rated already records which product it came from, and that is the only
    # honest subject for the check.
    if principal is not None:
        from . import pep  # noqa: PLC0415

        product_id = scoped.session.execute(
            sqltext(
                "SELECT product_id FROM helix_consumption_calls "
                " WHERE org_id = :org AND ledger_entry_id = :lid "
                "   AND service_account_id = :sa"
            ),
            {"org": org_id, "lid": ledger_entry_id, "sa": service_account_id},
        ).scalar_one_or_none()

        if product_id is None:
            # Same refusal as below, reached before any authorisation work: a
            # consumer asking about an answer that is not its own must not be
            # able to tell "no such answer" from "grant revoked".
            raise not_found(
                reason_code="CONSUMPTION_NO_SUCH_ANSWER",
                message="No answer of yours has that ledger id.",
                remediation="A consumer may only vote on its own answers. Use "
                            "the ledger_id returned by the call you are rating.",
            )

        decision = pep.authorise(
            scoped, principal, product_id=product_id, scope="feedback:write",
            stage="feedback",
        )
        if not decision.allowed:
            # 404, NOT 403 — `errors.py` states the rule and it applies here:
            # a consumer whose grant was withdrawn must not be able to confirm
            # that the answer still exists. Identical to the refusal above, on
            # purpose.
            raise not_found(
                reason_code="CONSUMPTION_NO_SUCH_ANSWER",
                message="No answer of yours has that ledger id.",
                remediation="A consumer may only vote on its own answers. Use "
                            "the ledger_id returned by the call you are rating.",
            )

    updated = scoped.session.execute(
        sqltext(
            """
            UPDATE helix_consumption_calls
               SET feedback_vote = :vote, feedback_reason = :reason,
                   feedback_at = now(), updated_at = now()
             WHERE org_id = :org AND ledger_entry_id = :lid
               AND service_account_id = :sa
            """
        ),
        {"vote": vote, "reason": reason, "org": org_id,
         "lid": ledger_entry_id, "sa": service_account_id},
    ).rowcount

    if not updated:
        raise not_found(
            reason_code="CONSUMPTION_NO_SUCH_ANSWER",
            message="No answer of yours has that ledger id.",
            remediation="A consumer may only vote on its own answers. Use the "
                        "ledger_id returned by the call you are rating.",
        )

    return {
        "recorded": True,
        "vote": vote,
        "ledger_id": str(ledger_entry_id),
        "effect": (
            "Recorded as a signal. Votes cluster into eval-case candidates and "
            "feed the learning loop; nothing in the graph changes until a "
            "human decides it should."
        ),
    }


def metrics(scoped: TenantSession, *, grant: Grant) -> dict[str, Any]:
    """The metrics registry — every approved number with its recipe.

    Formula, metric type, unit, grain and sanctioned dimensions, so a dashboard
    and an agent computing the same metric compute it the
    same way. That divergence is the failure the registry exists to prevent, and
    two transports disagreeing about the registry would reintroduce it one level
    up.

    Overlay scope with `DISTINCT ON (path) … ORDER BY product_id NULLS LAST`: a
    product's own definition of a metric wins over the lake-shared one of the
    same path, and exactly one row per path is returned.
    """
    # F13. Like `export_agent_bundle`, this never resolved a coordinate at all,
    # so a pinned consumer's metric registry was always Dev's — and a metric's
    # FORMULA is exactly the kind of thing a frozen version must not have move
    # underneath it.
    coord = _coord_for(scoped, grant)
    tsql, tparams = _temporal(coord)

    rows = scoped.session.execute(
        sqltext(
            """
            SELECT DISTINCT ON (c.path) c.path, c.title, c.description,
                   c.frontmatter->>'formula'     AS formula,
                   c.frontmatter->>'metric_type' AS metric_type,
                   c.frontmatter->>'unit'        AS unit,
                   c.frontmatter->>'grain'       AS grain,
                   c.frontmatter->'dimensions'   AS dimensions,
                   -- THE DEFINITION, not just the executable form of it.
                   --
                   -- This returned `formula` alone, so a metric defined in
                   -- prose -- a numerator and a denominator a person wrote,
                   -- grounded in named columns -- reached a consumer as "no
                   -- formula" and nothing else. An agent told only that
                   -- refuses, when the definition it needed was sitting on the
                   -- concept: `ask_hybrid` reads exactly this kind of prose as
                   -- governing evidence and plans validated SQL from it.
                   --
                   -- `computable` is the metric's own answer to "can this be
                   -- executed", and `grounded_in` is what it can be executed
                   -- against. Both are what turn "I cannot" into "I cannot,
                   -- because the denominator has no source" -- the first is a
                   -- dead end, the second is a work item.
                   c.frontmatter->>'numerator'   AS numerator,
                   c.frontmatter->>'denominator' AS denominator,
                   c.frontmatter->>'computable'  AS computable,
                   c.frontmatter->'grounded_in'  AS grounded_in,
                   -- WHICH COLUMN IS MISSING. The engine records this beside
                   -- `computable: false` precisely so a consumer "learns why"
                   -- without opening the authoring screen, and dropping it
                   -- turns a work item back into a dead end: "not computable"
                   -- sends somebody hunting, "absence_records has no
                   -- scheduled_working_days" is a morning's work.
                   c.frontmatter->'missing_attributes' AS missing_attributes
              FROM helix_concepts c
              JOIN helix_node_type_registry nt
                ON nt.id = c.node_type_id AND nt.org_id = c.org_id
             WHERE c.org_id = :org AND c.lake_id = :lake
               -- F13: was a hardcoded live read beside a resolved `coord`.
               AND {temporal}
               AND nt.key = 'Metric'
               AND (c.product_id IS NULL OR c.product_id = :pid)
             ORDER BY c.path, c.product_id NULLS LAST
            """.format(temporal=tsql)
        ),
        {"org": scoped.org_id, "lake": grant.lake_id, "pid": grant.product_id,
         **tparams},
    ).all()
    return {
        "metrics": [
            {"path": r.path, "title": r.title, "description": r.description,
             "formula": r.formula,
             "metric_type": r.metric_type, "unit": r.unit, "grain": r.grain,
             "dimensions": r.dimensions or [],
             "numerator": r.numerator, "denominator": r.denominator,
             # ABSENT MEANS COMPUTABLE, and reading it as false was a
             # regression. The engine writes this key ONLY when the answer is
             # no -- `if not m.get("computable", True)` -- so on this
             # deployment 52 of 74 metrics carry no key at all. Testing for
             # the string "true" reported every one of them as broken, which
             # is the opposite of what the writer meant and worse than not
             # reporting it: a consumer told a healthy metric cannot be
             # computed stops asking.
             #
             # A string in the frontmatter, a boolean to the caller: `"false"`
             # is truthy in every language that will read this.
             "computable": r.computable is None or str(r.computable).lower() == "true",
             "missing_attributes": r.missing_attributes or [],
             "grounded_in": r.grounded_in or []}
            for r in rows
        ]
    }


def _temporal(coord: TemporalCoordinate, kind: str = "concept"):
    """The temporal filter for a raw-SQL read on this surface.

    A one-line wrapper so every query in this module reaches the choke point
    the same way, and so `kind` is stated at the call site rather than defaulted
    by accident. Four reads here used to skip it entirely — they resolved
    `coord` and then hardcoded a live-row filter, which served a pinned
    consumer a version-correct answer beside a live index.
    """
    from ..graph.asof import temporal_sql  # noqa: PLC0415

    return temporal_sql("c" if kind == "concept" else "e", coord, kind=kind)


def _coord_for(scoped: TenantSession, grant: Grant) -> TemporalCoordinate:
    """A grant reads a RELEASED version: the one it is pinned to, else the version currently released at its stage.

    Never the live Dev lake (SDK expansion plan, Phase 0 / G7): unpinned grants used to read `TemporalCoordinate.live()`,
    so a PROD consumer saw unreleased work. The PEP refuses first when nothing is released at the stage.
    """
    version = grant.product_version_id or scoped.session.execute(
        sqltext("SELECT CASE WHEN :stage = 'prod' THEN current_prod_version_id "
                    "ELSE current_uat_version_id END FROM helix_context_products WHERE id = :p"),
        {"p": grant.product_id, "stage": grant.stage},
    ).scalar()
    if version is None:
        raise not_found(message=f"Nothing of this product is released to {grant.stage}.")
    return coordinate_from_request(scoped, product_version_id=version)


def _citations(scoped: TenantSession, package) -> list[dict[str, Any]]:
    """Citations carry the concept path AND its version coordinate.

    A citation without a version is a citation to a moving target.
    """
    return [
        {
            "path": item.node.path,
            "title": item.node.title,
            "type": item.node.node_type,
            "inclusion_reason": item.inclusion_reason,
            "redacted": item.redacted,
        }
        for item in package.items
    ]


def _policy_actions(package, masking: MaskingPolicy) -> list[str]:
    actions: list[str] = []
    redacted = [i for i in package.items if i.redacted]
    if redacted:
        actions.append(
            f"masked {len(redacted)} concept(s) under the grant's policy; their "
            "existence is disclosed, their content is not"
        )
    if package.truncated:
        actions.append(f"trimmed {len(package.trimmed_items)} item(s) to fit the budget")
    if package.pinned_count:
        actions.append(
            f"attached {package.pinned_count} governing concept(s) that ranking "
            "would not have surfaced"
        )
    return actions


def _record_utilization(scoped, lake_id, package, citations) -> None:
    """Retrieved versus cited — the loop that turns the ledger into a signal.

    Built entirely from data already stored. Concepts repeatedly retrieved but
    never cited are dead weight and become a steward queue item; concepts
    carrying many answers are load-bearing and get review priority.
    """
    cited_paths = {c["path"] for c in citations}
    for item in package.items:
        scoped.session.execute(
            sqltext(
                """
                INSERT INTO helix_concept_utilization
                  (id, org_id, lake_id, concept_id, retrieved_count, cited_count,
                   window_start, window_end, data_class)
                VALUES (:id, :org, :lake, :cid, 1, :cited,
                        date_trunc('day', now()), date_trunc('day', now()) + interval '1 day',
                        'operational_metadata')
                ON CONFLICT (org_id, lake_id, concept_id, window_start)
                DO UPDATE SET
                  retrieved_count = helix_concept_utilization.retrieved_count + 1,
                  cited_count = helix_concept_utilization.cited_count + :cited,
                  cited_ratio = (helix_concept_utilization.cited_count + :cited)::numeric
                                / NULLIF(helix_concept_utilization.retrieved_count + 1, 0)
                """
            ),
            {
                "id": uuid.uuid4(), "org": scoped.org_id, "lake": lake_id,
                "cid": item.node.id, "cited": 1 if item.node.path in cited_paths else 0,
            },
        )


def _read_only() -> dict[str, Any]:
    from .pep import READ_ONLY_ASSERTION

    return READ_ONLY_ASSERTION

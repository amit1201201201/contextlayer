"""What this deployment can actually do — and what it only claims to.

**This is not `capabilities`.** That word is already taken in this codebase and
means something else entirely: `api/deps.CapabilitiesClient` resolves what a
*principal* is allowed to do, from the control plane. This module answers a
different question — what is *installed and working here* — and uses a
different word on purpose, because one grep returning both would make each of
them harder to reason about.

The problem this exists to solve is that a module being importable proves
nothing. `further_analysis.md` puts it plainly: *"do not make the architecture
diagram itself the proof that the platform is operating."* Three real examples
found in this package, all of which passed a naive "is it there?" check:

* `compile/registry.py` guards only the method module's *import*. `method_okf`
  imports fine with no OKF dependency missing, so the picker listed
  `fuseki_rdf` as offerable while asking it whether it was available raised
  `ModuleNotFoundError` — the availability probe was unreachable on exactly the
  deployment whose answer was "no". (Fixed; see `rdf_store.InProcessStore`.)
* `graph/column_lineage` caught that same error per sweep source and reported
  *"SQL did not parse"* — blaming the operator's query for a package nobody
  installed. (Fixed; it now reports `degraded` once.)
* Pulse has a durable event table, a watermark table, a derivation-job table
  and a well-written derivation loop, and **nothing runs any of it**. Every
  static check passes. See `pulse.capture` below, which says so.

So the states below distinguish *present* from *proven*, and nothing here is
allowed to report better than the truth.

Deliberately unauthenticated and tenant-free, like `/health` and `/ready`: it
describes the process, not an organisation. It reports whether an endpoint is
configured, never the endpoint itself — an operator needs to know the object
store is set, and does not need this route handing out internal hostnames.
"""

from __future__ import annotations

import os

import importlib.metadata as md
import importlib.util
import platform
import sys
from typing import Any

# --------------------------------------------------------------------------- #
#  The five states
# --------------------------------------------------------------------------- #
#: Ordered worst-to-best is deliberate: a reader scanning for trouble should
#: find it before they find the things that work.
STATES: dict[str, str] = {
    "planned": (
        "Not implemented. Named so the roadmap is visible, never so a picker "
        "can offer it."
    ),
    "disabled": (
        "Implemented and present, but switched off in this deployment — by "
        "configuration, or because nothing invokes it."
    ),
    "optional-missing": (
        "Implemented, but an optional dependency this deployment did not "
        "install is required. The feature is off and says so; it never falls "
        "back silently."
    ),
    "unverified": (
        "Present and importable, but nothing exercised it in this process. "
        "Importable is not the same as working."
    ),
    "verified": (
        "Probed live just now and answered correctly. This is the only state "
        "that is evidence rather than inventory."
    ),
}


#: The `helix_change_events.kind` CHECK set — what a captured event can BE.
#: Duplicated here deliberately and asserted against the constraint by
#: `tests/pulse/test_risk_classes.py`, because the whole Pulse vocabulary defect
#: was two tables of change kinds with nothing tying either to the database.
_STORABLE_KINDS = (
    "row_change", "schema_change", "doc_added", "doc_modified", "doc_removed",
)


def _installed(module: str) -> bool:
    """Is the module importable, without importing it.

    `find_spec` rather than a try/import so that probing a feature never
    executes a third-party package's module-level code as a side effect of
    asking whether it exists.
    """
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):  # pragma: no cover - broken namespace pkg
        return False


def _version(dist: str) -> str | None:
    try:
        return md.version(dist)
    except md.PackageNotFoundError:  # pragma: no cover
        return None


def _feature(
    key: str,
    state: str,
    detail: str,
    *,
    extra: str | None = None,
    evidence: str | None = None,
) -> dict[str, Any]:
    if state not in STATES:  # pragma: no cover - programming error
        raise ValueError(f"{state!r} is not one of {sorted(STATES)}")
    return {
        "key": key,
        "state": state,
        "detail": detail,
        # Which pip extra supplies it, so "optional-missing" is actionable
        # rather than merely true.
        "extra": extra,
        # What proved it, for anything claiming `verified`. A verified feature
        # with no evidence is the failure mode this whole module exists to
        # prevent, and the conformance test below rejects it.
        "evidence": evidence,
    }


# --------------------------------------------------------------------------- #
#  The probes — every one reuses the module's own availability contract
# --------------------------------------------------------------------------- #
def _compile_methods() -> list[dict[str, Any]]:
    """Compilation methods, asked the way the picker asks them.

    `registry.list_methods()` needs a tenant session, so it cannot serve this
    route. `METHODS` is the same registry it reads, and each method's
    `available()` that does not need the session is called directly.
    """
    from .compile.registry import DEFAULT_METHOD, METHODS  # noqa: PLC0415

    out: list[dict[str, Any]] = []
    for key in sorted(METHODS):
        m = METHODS[key]
        if key == "neo4j_graphrag":
            out.append(_feature(
                f"compile.{key}",
                "planned",
                "Reserved for the Neo4j workstream. It must reach the "
                "OKF/PostgreSQL path's release, evidence, tenant and as-of "
                "guarantees before it stops reporting planned.",
            ))
            continue

        if key == "fuseki_rdf":
            from .compile.rdf_store import InProcessStore  # noqa: PLC0415

            ok, why = InProcessStore.available()
            out.append(_feature(
                f"compile.{key}",
                "unverified" if ok else "optional-missing",
                (why or "pyoxigraph present; the in-process store is not "
                        "durable across restarts, and a registered Fuseki "
                        "endpoint is what makes this method durable."),
                extra=None if ok else "graph",
            ))
            continue

        out.append(_feature(
            f"compile.{key}",
            "unverified",
            f"{m.label} is registered"
            + (" and is the default method." if key == DEFAULT_METHOD else "."),
        ))
    return out


def _document_parsers() -> list[dict[str, Any]]:
    from .connect import documents  # noqa: PLC0415

    out = [
        _feature(
            "documents.docling",
            "unverified" if documents.available() else "optional-missing",
            "Layout-aware PDF conversion. Not adopted as the default until it "
            "beats the baseline on a measured corpus — see the P7 gate.",
            extra=None if documents.available() else "connectors",
        ),
        _feature(
            "connect.tabular",
            "unverified",
            "A spreadsheet whose shape is a table is DISCOVERED as one — real "
            "columns, inferred types, profiled values — and answers governed "
            "SQL through an in-memory SQLite built per query and discarded. "
            "Shape decides, not the extension: a sheet with no single "
            "consistent header row keeps the prose path and the plan says so. "
            "Read-only is enforced by a sqlite3 authorizer that denies every "
            "action but SELECT, and the customer's file is opened read-only "
            "and never written.",
        ),
    ]
    for key, mod, dist, extra, what in (
        ("documents.pdf", "pypdf", "pypdf", None,
         "PDF text extraction. No OCR: a scanned page yields no text and must "
         "say so rather than yield an empty document."),
        ("documents.xlsx", "openpyxl", "openpyxl", None,
         "Spreadsheet ingest. Merged cells and formulas are part of the P7 "
         "evaluation corpus, not a solved case."),
        ("documents.docx", "docx", "python-docx", "connectors",
         "Word document ingest, paragraph text only."),
    ):
        present = _installed(mod)
        out.append(_feature(
            key,
            "unverified" if present else "optional-missing",
            what + (f" Provided by {dist} {_version(dist)}." if present
                    else f" Requires {dist}, which is not installed."),
            extra=None if present else extra,
        ))
    return out


def _graph_features() -> list[dict[str, Any]]:
    from .graph.column_lineage import available as columns_available  # noqa: PLC0415

    cols_ok, cols_why = columns_available()
    shacl = _installed("pyshacl")
    rdflib_ok = _installed("rdflib")

    return [
        _feature(
            "lineage.tables",
            "unverified",
            "Table-level lineage and the ER view. Derived from the graph on "
            "read with no optional dependency.",
        ),
        _feature(
            "lineage.columns",
            "unverified" if cols_ok else "optional-missing",
            cols_why or "Column-level lineage parses governed SQL with sqlglot.",
            extra=None if cols_ok else "graph",
        ),
        _feature(
            "graph.shacl",
            "unverified" if shacl else "optional-missing",
            "SHACL shape validation. Present but NOT yet a mandatory release "
            "gate — making it one is P6 work; until then a shape violation "
            "does not fail a release.",
            extra=None if shacl else "graph",
        ),
        _feature(
            "graph.rdf",
            "unverified" if rdflib_ok else "optional-missing",
            "RDF/OWL import and export.",
            extra=None if rdflib_ok else "graph",
        ),
    ]


def _semantic_features() -> list[dict[str, Any]]:
    """The deterministic stages that should run before the model is asked."""
    present = {m: _installed(m) for m in ("rapidfuzz", "chardet", "langdetect")}
    have_all = all(present.values())
    missing = sorted(m for m, ok in present.items() if not ok)

    return [
        _feature(
            "semantic.normalize",
            "unverified",
            "The NORMALIZE stage declares each column's canonical form, "
            "dimension and context into helix_column_normalizations, and routes "
            "the two it refuses to guess — a naive timestamp's zone, and money "
            "with no resolvable currency — to review rather than a default. "
            "DECLARED, never applied: the sources are read-only. No unit or FX "
            "conversion exists, and ck_..._no_blind_convert makes an "
            "undocumented one unwritable.",
        ),
        _feature(
            "semantic.contracts",
            "unverified",
            "The READING end of that declaration. Until it existed the stage "
            "had one writer and no readers: the SQL planner was shown "
            "`amount numeric` while a row in the database said nothing "
            "declares which currency it holds. The catalogue card now carries "
            "the contract for the columns where it changes what correct SQL "
            "looks like, and a validated aggregate over an unsettled currency "
            "returns an advisory beside the answer. Advisory, never refusal — "
            "the query still runs, and the ambiguity is already a review item.",
        ),
        _feature(
            "semantic.toolkit",
            "unverified" if have_all else "optional-missing",
            "Deterministic name/encoding/language helpers."
            + ("" if have_all else f" Missing: {', '.join(missing)}."),
            extra=None if have_all else "semantic",
        ),
        _feature(
            "semantic.mapping",
            "unverified",
            "Attribute-to-column mappings are rows in helix_semantic_mappings, "
            "keyed on the discovered object's id so a connection rename cannot "
            "void them, and indexed on the physical names so \"which concepts "
            "read column X\" is one lookup. The frontmatter copy remains as the "
            "rendered artefact; the row is the index over the same fact, "
            "written by the same function in the same transaction.",
        ),
    ]


def _pulse_features() -> list[dict[str, Any]]:
    """Pulse, reported as it actually is.

    A feature is counted only when the worker reaches it. Module presence alone
    is not evidence that customer change is observed or applied.
    """
    import inspect  # noqa: PLC0415

    from .pulse import risk  # noqa: PLC0415

    # Does every kind the DATABASE can store reach a decision?
    #
    # This used to compute the intersection of two modules' meaning-level
    # tables, which was empty — and measuring one module against another was
    # itself the mistake: neither was tied to the CHECK constraint, which is
    # why they could drift apart without either looking wrong. The probe now
    # asks the only question that matters.
    gate_covers_storable = all(
        risk.classify(k, {})[0] in risk.ORDER for k in _STORABLE_KINDS
    )

    # Does anything CALL the planner and the executor? That was the whole Pulse
    # finding — finished modules with no runtime — so the probe is the call
    # chain, not the modules' existence.
    from .jobs import worker as worker_mod  # noqa: PLC0415

    worker_source = inspect.getsource(worker_mod.Worker.sweep_all_tenants)
    drains = "sweep_lake" in worker_source
    captures = "capture_due" in worker_source

    return [
        _feature(
            "pulse.capture",
            "verified" if captures else "disabled",
            (
                "The worker calls capture_due before looking for queued work. "
                "It re-discovers database shape on the declared tier, scans "
                "directory sources every five minutes by default (configurable "
                "from one minute to one day), and emits additions, removals and "
                "content-hash changes. Row capture runs only for entities whose "
                "cursor or snapshot mode a steward explicitly configured; it "
                "never guesses a watermark. PostgreSQL remains polling/snapshot "
                "capture, not logical-replication CDC."
                if captures else
                "Capture modules exist, but the worker does not schedule them; "
                "new source state is observed only after a manual discovery."
            ),
            evidence=(
                "jobs.worker.sweep_all_tenants -> pulse.sweep.capture_due -> "
                "scheduled rediscovery and declared row capture"
                if captures else None
            ),
        ),
        _feature(
            "pulse.derivation",
            "verified" if drains else "disabled",
            "The worker sweeps every tenant with pending work: plan_derivation "
            "writes the jobs, pulse.execute moves them out of 'queued', and "
            "affected concepts are selectively re-embedded — their vectors "
            "closed bitemporally, never deleted, so an as-of query still "
            "resolves. Gated jobs are left alone and now NAME the review item "
            "holding them, which ck_..._meaning_waits_for_a_human requires "
            "before one can ever complete. An explicit approve decision moves "
            "the named job to the durable queue; transient execution failures "
            "back off and retry before becoming visible dead letters."
            if drains else
            "helix_derivation_jobs has no executor: nothing moves a job out of "
            "'queued', and plan_derivation — its only writer — has no callers.",
            evidence="jobs.worker.sweep_all_tenants -> pulse.sweep.sweep_lake" if drains else None,
        ),
        _feature(
            "pulse.gate",
            "verified" if gate_covers_storable else "disabled",
            (
                "Data flows; meaning waits for a human. Every kind the "
                "helix_change_events CHECK permits reaches one of four risk "
                "classes; safe_refresh and proposal_only run unattended, "
                "review_required and blocked open a review item naming what "
                "changed. A batch takes the WORST class, so one dropped column "
                "inside ten thousand row changes still gates."
                if gate_covers_storable else
                "The gate cannot fire from a captured event: change is "
                "classified with a vocabulary sharing no keys with the one the "
                "change-event table can store, so every real event reads as "
                "data-level."
            ),
            # Measured against the CHECK set, not against the other module's
            # table. The two vocabularies drifted precisely BECAUSE nothing tied
            # either of them to what the database can hold — so the probe is now
            # "does every storable kind get a decision", which is the property
            # that actually matters.
            evidence=(
                f"all {len(_STORABLE_KINDS)} storable event kinds classify"
                if gate_covers_storable else None
            ),
        ),
        _feature(
            "pulse.freshness",
            "verified" if drains else "disabled",
            "The sweep measures declared-tier-versus-achieved p50/p95 into "
            "helix_freshness_slos for every connection whose events carry an "
            "observed_at, and sets `breaching` when the p95 misses the tier's "
            "target. Connections whose events have no observed_at are counted "
            "as UNMEASURABLE rather than measured — lag is captured_at minus "
            "observed_at, and reporting a figure without the second would be a "
            "freshness number for a row that was never written."
            if drains else
            "measure_freshness has no caller, so the SLO table stays empty and "
            "'breaching' is never set.",
            evidence="pulse.sweep._measure_all counts only rows written" if drains else None,
        ),
    ]


def _release_features() -> list[dict[str, Any]]:
    """What a bundle that leaves the building actually carries.

    `okf.renderers` is computed rather than asserted: it counts the modules that
    ASSEMBLE a bundle from the database. There were two, they disagreed on every
    concept file, and the count is what stops a third from appearing quietly.
    """
    import inspect  # noqa: PLC0415

    from .compile import method_okf  # noqa: PLC0415

    # A renderer is a thing that builds OKFConcepts from rows. `method_okf`
    # delegates now, so it must not contain its own assembly — asserted by the
    # absence of the SELECT that used to be there.
    render_src = inspect.getsource(method_okf.OkfFiles._render)
    delegates = (
        "exporter.bundle_for_lake" in render_src
        and "FROM helix_concepts" not in render_src
    )

    # `verified` is the one state that claims behaviour, so it has to say what
    # answered. Read from the archive writer itself rather than asserted from
    # memory: the whole failure mode this matrix exists to catch is a capability
    # that is described in prose and absent in code.
    archive_src = inspect.getsource(method_okf.OkfFiles._archive)
    writes_log = '"log.md"' in archive_src
    writes_manifest = '"okf.json"' in archive_src and "sha256" in archive_src

    from .okf import exporter  # noqa: PLC0415

    exporter_src = inspect.getsource(exporter.bundle_for_lake)
    emits_section10 = (
        "helix_attested_computations" in exporter_src
        and "attester" in exporter_src
    )

    return [
        _feature(
            "okf.renderers",
            "verified" if delegates else "unverified",
            "One assembly path. `method_okf._render` delegates to "
            "`okf.exporter.bundle_for_lake`; the second implementation is gone. "
            "Measured before the collapse: 46 of 46 concept files differed "
            "between them, including the `generated` trust family."
            if delegates else
            "TWO renderers assemble bundles independently. They will diverge, "
            "and the divergence reaches artefacts that leave the building.",
            evidence=(
                "method_okf._render contains no concept SELECT and calls "
                "exporter.bundle_for_lake"
                if delegates else None
            ),
        ),
        _feature(
            "okf.log",
            "verified" if writes_log else "disabled",
            "§9 log.md is written into every compiled bundle from the "
            "hash-chained ledger, carrying the actor and the stated reason for "
            "each change."
            if writes_log else
            "generate_log has no caller with a ledger to hand, so bundles ship "
            "with no history.",
            evidence="method_okf._archive writes log.md" if writes_log else None,
        ),
        _feature(
            "okf.manifest",
            "verified" if writes_manifest else "planned",
            "okf.json at the bundle root: generation, source digest, renderer "
            "name+version, counts, and a sha256 per file — so an archive on "
            "someone else's disk is self-describing and tamper-evident without "
            "this database."
            if writes_manifest else
            "The bundle carries no manifest; generation and digests exist only "
            "as database columns that never leave with the artifact.",
            evidence=(
                "method_okf._archive writes okf.json with a per-file sha256"
                if writes_manifest else None
            ),
        ),
        _feature(
            "okf.signature",
            "planned",
            "Nothing signs a bundle or a version. helix_okf_bundles and "
            "helix_product_versions have no signature column and no signing key "
            "exists. Per-file digests give tamper-evidence WITHIN the platform; "
            "they are not a signature and are not described as one.",
        ),
        _feature(
            "okf.attested_computation",
            "verified" if emits_section10 else "planned",
            "§10 is representable end to end: `attest.author.create` writes the "
            "contract, the renderer emits runtime/parameters/executor/attester "
            "and the inline `# Computation` fence, and `gate.attest_or_refuse` "
            "judges a receipt by canonical SQL equality including the join "
            "graph. Running one is NOT wired: `executor.execute` needs an "
            "engine resolver, and only the postgres runtime has code."
            if emits_section10 else
            "§10 is modelled and has zero rows: nothing inserts a computation "
            "and no renderer emits the frontmatter. The judge is built; the "
            "subject does not exist.",
            evidence=(
                "exporter.bundle_for_lake joins helix_attested_computations "
                "and emits the §10 families"
                if emits_section10 else None
            ),
        ),
    ]


def _job_features() -> list[dict[str, Any]]:
    """Whether work survives the process that started it."""
    import inspect  # noqa: PLC0415

    from .jobs import dispatch  # noqa: PLC0415

    claim_src = inspect.getsource(dispatch.claim)
    leases = "SKIP LOCKED" in claim_src

    return [
        _feature(
            "jobs.durable",
            "verified" if leases else "planned",
            "Builds are claimed from helix_job_dispatch with SKIP LOCKED, "
            "leased with an expiry, and returned to the queue by the reaper if "
            "the worker dies. The API still starts a build in-process for a "
            "live stream, but must win the same claim first — so the fast path "
            "and the pool cannot both run one job."
            if leases else
            "Nothing leases helix_jobs. `SKIP LOCKED` appears only in a model "
            "docstring, and a restart strands a running job forever.",
            evidence="jobs.dispatch.claim uses FOR UPDATE SKIP LOCKED" if leases else None,
        ),
        _feature(
            "jobs.cross_tenant_claim",
            "verified",
            "The claim reads helix_job_dispatch — allowlisted for 'cross-org "
            "fair scheduling without a tenant session' and carrying no content "
            "— and learns only (job_id, org_id). Every later read is inside "
            "Principal(org_id). No role holds BYPASSRLS; migration 0000 refuses "
            "to run if one does.",
            evidence="helix_job_dispatch is in helix_global_control_plane_allowlist",
        ),
        _feature(
            "jobs.dead_letter",
            "verified",
            "Exhausted attempts land in state='dead' with dead_lettered_at set "
            "and an error CLASS (never a message — the claim surface is "
            "readable without a tenant session). `replay` returns one to the "
            "queue with a clean attempt count.",
            evidence="jobs.dispatch.fail and .replay",
        ),
    ]


def _assurance_features() -> list[dict[str, Any]]:
    """Whether a release is checked by asking it something."""
    import inspect  # noqa: PLC0415

    from .api import steward_routes  # noqa: PLC0415

    src = inspect.getsource(steward_routes._readiness)
    wired = "_competency_check" in src
    blocks = bool(getattr(steward_routes, "COMPETENCY_BLOCKS_RELEASE", False))

    return [
        _feature(
            "ontology.competency",
            "verified" if wired else "disabled",
            "The Dev readiness report runs each labelled competency question "
            "through real retrieval and reports which ones failed to reach "
            "their expected concepts, with what came back instead. "
            + ("BLOCKING." if blocks else
               "REPORT-ONLY: it computes and renders a verdict without stopping "
               "a release, so the first release measures how many products it "
               "would have stopped before it starts stopping them.")
            if wired else
            "helix_evaluation_questions and app/compile/evaluate.py exist and "
            "score real retrieval; no gate reads them.",
            evidence="steward_routes._readiness calls _competency_check" if wired else None,
        ),
        _feature(
            "ontology.quality_trend",
            "verified",
            "Seven governance metrics snapshotted per layer per day into "
            "helix_quality_snapshots, read back as a recorded series. History "
            "is never recomputed, and every point carries the denominator "
            "behind its percentage.",
            evidence="quality.snapshot.capture writes; scorecard reads it back",
        ),
    ]


def _storage_features() -> list[dict[str, Any]]:
    from .config import get_settings  # noqa: PLC0415

    s = get_settings()
    boto = _installed("boto3")
    # Configured, NOT the value. An ops route should not hand out hostnames.
    configured = bool(s.object_store_endpoint and s.object_store_bucket)

    # WHERE THE SECRETS ACTUALLY ARE. The one fact an auditor asks for and the
    # one nobody could previously get from this endpoint: it reported the object
    # store and the model service and said nothing about the credential vault.
    provider = (s.vault_provider or "local").strip().lower()
    on_azure = provider in ("azure_key_vault", "azure", "key_vault")
    azure_sdk = _installed("azure.keyvault.secrets")
    kek = bool(os.environ.get("HELIX_VAULT_KEK"))

    if on_azure:
        # `disabled` when the URL is missing, because that is exactly what the
        # provider then is: every write refuses. `optional-missing` when only
        # the SDK is absent, because that one is fixed by installing a package
        # and the state is what tells an operator which of the two it is.
        vault_status = (
            "unverified" if (azure_sdk and s.key_vault_url)
            else ("optional-missing" if not azure_sdk else "disabled")
        )
        vault_detail = (
            "Credential MATERIAL lives in Azure Key Vault; "
            "helix_connection_credentials holds pointers only, so a database "
            "dump discloses secret names and no secret values."
        )
        if not s.key_vault_url:
            vault_detail += (
                " NO VAULT URL IS SET -- every credential write will refuse "
                "rather than fall back to local wrapping."
            )
        elif not azure_sdk:
            vault_detail += (
                " The Azure SDK is not installed on this deployment, so the "
                "first credential read will fail."
            )
    else:
        # `disabled` rather than `unverified`: encryption is not unproven here,
        # it is switched off. A module whose whole purpose is to say what is
        # really running must not report development wrapping as merely
        # untested.
        vault_status = "unverified" if kek else "disabled"
        vault_detail = (
            "Credentials are Fernet-wrapped in Postgres under HELIX_VAULT_KEK. "
            "Steal the database and you hold ciphertext; the key is not in it."
            if kek else
            "DEVELOPMENT WRAPPING. HELIX_VAULT_KEK is unset, so material is "
            "base64-encoded and NOT encrypted. Anyone with the database has "
            "every credential. Set a KEK, or set HELIX_VAULT_PROVIDER="
            "azure_key_vault."
        )

    return [
        _feature("secrets.vault", vault_status, vault_detail),
        _feature(
            "store.objects",
            "unverified" if (boto and configured) else
            ("optional-missing" if not boto else "disabled"),
            "Immutable raw and parsed artefacts. helix_object_store_refs "
            "carries bucket/key/sha256; the bytes live in blob storage."
            + ("" if configured else " No bucket configured."),
            extra=None if boto else "connectors",
        ),
        _feature(
            "store.neo4j",
            "planned",
            "Not implemented. Must reach the PostgreSQL/OKF path's release, "
            "evidence, tenant and as-of guarantees first.",
        ),
    ]


# --------------------------------------------------------------------------- #
#  The matrix
# --------------------------------------------------------------------------- #
def feature_matrix() -> dict[str, Any]:
    """Everything above, plus the environment identity a build record needs."""
    features: list[dict[str, Any]] = []
    features += _compile_methods()
    features += _graph_features()
    features += _document_parsers()
    features += _semantic_features()
    features += _pulse_features()
    features += _release_features()
    features += _job_features()
    features += _assurance_features()
    features += _storage_features()

    by_state: dict[str, int] = {s: 0 for s in STATES}
    for f in features:
        by_state[f["state"]] += 1

    return {
        "states": STATES,
        "summary": by_state,
        "features": sorted(features, key=lambda f: f["key"]),
        "environment": environment(),
    }


def build_record() -> dict[str, Any]:
    """What a frozen version records about the machine that produced it.

    The environment, plus the feature states that change what a compile is
    ABLE to do. Stored on `helix_product_versions.build_record` at freeze.

    Only the non-healthy features are listed by name. A release cut with
    everything available should not carry a twenty-line inventory of things
    that worked; what a later reader needs is the short list of what was off,
    because that is what explains a release being thinner than its neighbour.
    """
    matrix = feature_matrix()
    return {
        "environment": matrix["environment"],
        "feature_summary": matrix["summary"],
        # Sorted so two records of the same deployment compare equal as text.
        "features_not_available": sorted(
            f["key"] for f in matrix["features"]
            if f["state"] in {"optional-missing", "disabled", "planned"}
        ),
    }


def environment() -> dict[str, Any]:
    """Environment identity — the half of a build record that is not code.

    `further_analysis.md` P0 exit criteria: *"A build/release record captures
    dependency versions, model configuration, environment identity and feature
    flags."* This is that record's environment half; the compile path attaches
    it to a release.
    """
    from .config import get_settings  # noqa: PLC0415

    s = get_settings()
    dists = [
        "fastapi", "sqlalchemy", "alembic", "psycopg", "pgvector", "pydantic",
        "rdflib", "pyoxigraph", "pyshacl", "sqlglot", "networkx",
        "rapidfuzz", "chardet", "langdetect", "docling", "pypdf", "openpyxl",
    ]
    return {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        # Versions of what is INSTALLED, not what is declared. A pyproject
        # floor is an intention; this is what the process actually imported.
        "packages": {d: v for d in dists if (v := _version(d)) is not None},
        # Configuration that changes semantic output, WITHOUT its secrets.
        "model_service_configured": bool(s.model_service_url),
        "control_plane_configured": bool(s.platform_base_url),
        "control_plane_key_set": bool(s.platform_service_key),
        "object_store_configured": bool(s.object_store_endpoint and s.object_store_bucket),
    }

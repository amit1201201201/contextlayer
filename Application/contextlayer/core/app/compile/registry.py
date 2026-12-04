"""The compilation-method SPI, and the registry of what this deployment offers.

**A method is registered even when it cannot run.** `neo4j_graphrag` has no
implementation yet and `fuseki_rdf` needs a triple store that may not be
deployed — both still appear, marked unavailable, with the reason stated. A
picker that silently omits an option teaches the operator the option does not
exist; one that greys it out with *"needs a Fuseki endpoint in the Catalogue"*
teaches them what to do next.

**`available()` never raises.** It is called to render a picker, and a picker
that 500s because a triple store is down is worse than one that says the triple
store is down.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession


class MethodUnavailable(RuntimeError):
    """Raised when a method is asked to run and cannot.

    Carries `remediation` because "Neo4j is not configured" without "add a Neo4j
    connection in the Catalogue" sends the operator nowhere.
    """

    def __init__(self, method: str, reason: str, remediation: str | None = None):
        super().__init__(reason)
        self.method = method
        self.reason = reason
        self.remediation = remediation


@dataclass
class CompileOutcome:
    """What a compile produced, in terms every method can report.

    Deliberately not a bag of method-specific counters. A comparison screen has
    to line three methods up beside each other, and it can only do that on
    fields all three genuinely have.
    """

    method: str
    concepts: int = 0
    relationships: int = 0
    #: Where the output lives, in that method's own terms — a bundle key, a
    #: named graph IRI, "postgres". Shown so an operator can go and look.
    location: str | None = None
    #: Per-method extras. Reported, never required.
    detail: dict[str, Any] = field(default_factory=dict)
    #: Things the method could not do and did not pretend to. Named, because a
    #: silent capability gap reads as a clean run.
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "method": self.method,
            "concepts": self.concepts,
            "relationships": self.relationships,
            "location": self.location,
            "detail": self.detail,
            "warnings": self.warnings,
        }


@dataclass
class GraphView:
    """Nodes and edges in the one shape the explorer renders.

    Every method projects into this. The explorer must not know which method
    produced what it is drawing, or there would be four graph components again.
    """

    nodes: list[dict[str, Any]] = field(default_factory=list)
    edges: list[dict[str, Any]] = field(default_factory=list)
    truncated: bool = False
    #: True when the concepts have moved since this method last projected them.
    #:
    #: A method that renders into its own store - a bundle archive, a named
    #: graph - is answering from a snapshot. Silently serving a stale snapshot
    #: is how two screens in one product disagree about the same number, so
    #: staleness is REPORTED and the answer is still given.
    stale: bool = False
    #: Which projection answered. Lets a reader tell "recompiled since" from
    #: "never compiled".
    generation: int | None = None
    #: False when this method has NO projection for the scope — nothing was ever
    #: rendered, as opposed to a projection that was rendered and holds nothing.
    #:
    #: Without this the two are indistinguishable, and the difference is the
    #: whole diagnosis: `stale` defaults to False because there is no snapshot
    #: to compare against, so a never-rendered bundle answered "here is the
    #: projection, it is current, it is empty" — three claims, of which only the
    #: last was true. A product whose compile paused at MEDIATE presented as a
    #: lake with no meaning in it, and nothing on the screen pointed at the
    #: bundle.
    rendered: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {
            "nodes": self.nodes,
            "edges": self.edges,
            "truncated": self.truncated,
            "stale": self.stale,
            "generation": self.generation,
            "rendered": self.rendered,
        }


@runtime_checkable
class CompilationMethod(Protocol):
    """How one representation turns sources into meaning, and reads it back."""

    #: Stable identifier. Stored on the product, so renaming one is a migration.
    key: str
    label: str
    description: str
    #: One line on what this representation is genuinely best at, shown in the
    #: picker. Not marketing — the reason somebody would choose it over another.
    best_at: str

    def available(self, scoped: "TenantSession") -> tuple[bool, str | None]:
        """`(usable, why not)`. Must not raise — this renders a picker."""
        ...

    def compile(
        self,
        scoped: "TenantSession",
        *,
        lake_id: uuid.UUID,
        product_id: uuid.UUID | None,
        connection_ids: list[uuid.UUID],
        actor: Any,
        job_id: uuid.UUID | None = None,
    ) -> CompileOutcome:
        """Read the chosen sources and write meaning in this representation.

        **Must respect the MEDIATE contract**: identity questions are raised for
        a human, never settled here.
        """
        ...

    def render(
        self,
        scoped: "TenantSession",
        *,
        lake_id: uuid.UUID,
        product_id: uuid.UUID | None,
        job_id: uuid.UUID | None = None,
    ) -> CompileOutcome:
        """Re-serialise this method's artifact from the concepts already stored.

        **Separated from `compile` because rendering and running the spine have
        different lifecycles.** The spine can pause at MEDIATE; when it does, a
        method with its own store must NOT render (a bundle built over open
        identity questions asserts merges nobody approved). But the resume path
        re-enters the runner, not the method — so the render never happened, and
        a product whose compile paused once was left permanently without a
        projection while its concepts sat complete in Postgres.

        Splitting it makes the render reachable from resume, and cheap to redo:
        it reads committed concepts and re-serialises, with no source reads.

        A method with no store of its own — `pg_edges`, which reads Postgres
        directly — implements this as a no-op.
        """
        ...

    def graph(
        self,
        scoped: "TenantSession",
        *,
        lake_id: uuid.UUID,
        product_id: uuid.UUID | None,
        limit: int = 400,
    ) -> GraphView:
        """Read the compiled meaning back for the explorer."""
        ...

    def retrieve(
        self,
        scoped: "TenantSession",
        *,
        lake_id: uuid.UUID,
        product_id: uuid.UUID | None,
        question: str,
        limit: int = 12,
    ) -> list[dict[str, Any]]:
        """Concepts this method considers relevant to a question.

        The evaluation harness compares these across methods, so the shape is
        fixed: each item carries at least `path`, `title` and `why`.
        """
        ...

    def teardown(
        self,
        scoped: "TenantSession",
        *,
        lake_id: uuid.UUID,
        product_id: uuid.UUID | None,
    ) -> dict[str, Any]:
        """Remove this method's own representation for this scope. Idempotent.

        **Why this is mandatory rather than nice to have.** Changing a product's
        method deliberately does not recompile - but without a teardown, a
        product switched from `fuseki_rdf` to `pg_edges` leaves a live named
        graph that nothing reads and nothing deletes. That is a second answer to
        every question, sitting in a store somebody will eventually query.

        **Must not touch `helix_concepts` or `helix_edges`.** Those are the
        shared system of record every method writes through, not this method's
        artifact. A teardown that deleted them would destroy the lake because
        somebody changed a rendering preference.
        """
        ...


def run_shared_spine(
    scoped: "TenantSession", *, job_id: uuid.UUID, actor: Any
) -> dict[str, Any]:
    """EXTRACT -> RECONCILE -> MEDIATE -> UNIFY. Every method runs this one.

    **The spine is not the representation.** How meaning is rendered is a
    method's business; how it is *derived* is not. The runner owns four things
    no method may reimplement:

    * the event sequence allocated by the database under the job row, which is
      what makes SSE resume by `Last-Event-ID` work at all;
    * the plan-approval gate;
    * the mediation checkpoint - identity questions stop for a human, and no
      representation makes an automatic merge acceptable;
    * the commit / `renew_context()` pairs, because `app.org_id` is
      transaction-local and a read after a commit without renewal fails.

    A method calls this, and **projects only if the run did not block**. A
    bundle rendered from a graph with open identity questions is a bundle that
    asserts merges nobody approved - and unlike the graph, it can be emailed.
    """
    from ..autopilot import runner  # noqa: PLC0415

    return runner.execute(scoped, job_id=job_id, actor=actor)


# --------------------------------------------------------------------------- #
#  Registry
# --------------------------------------------------------------------------- #
METHODS: dict[str, CompilationMethod] = {}


def register(method: CompilationMethod) -> CompilationMethod:
    if method.key in METHODS:
        raise ValueError(f"compilation method {method.key!r} is already registered")
    METHODS[method.key] = method
    return method


def get_method(key: str) -> CompilationMethod:
    m = METHODS.get(key)
    if m is None:
        raise MethodUnavailable(
            key,
            f"No compilation method named {key!r}.",
            f"Known methods: {', '.join(sorted(METHODS)) or 'none registered'}.",
        )
    return m


#: What a product compiles with when it has not chosen.
#:
#: **`pg_edges`, on measured latency — not on setup cost.** Every dependency
#: ships with the product, so "needs nothing installed" is not an argument for
#: anything.
#:
#: The read path is what decides it. `pg_edges.graph()` is two indexed queries.
#: `okf_files.graph()` fetches an archive, unzips it and parses every concept to
#: recover the links: 8.6 KB and 15 concepts is instant, 500 MB and 40k concepts
#: is not, and the graph is the screen a steward opens most.
#:
#: **Accuracy is deliberately NOT claimed here.** Which representation answers a
#: given corpus best is what :mod:`app.compile.evaluate` measures, and the
#: default is meant to move when that measurement says so — see
#: :func:`recommended_default`, which reads the evidence rather than this
#: constant.
#:
#: **The default is `okf_files`, and the read-cost argument above is the reason
#: it nearly was not.** That argument is about SPEED. The product decision is
#: about what a Context Product IS: a portable bundle of markdown and YAML that
#: explains itself to any reader and survives this platform. A product whose
#: meaning exists only as rows in our database is a product a customer cannot
#: take with them, and portability is the claim this platform is built on.
#: `pg_edges` remains one click away on the Methods tab for anyone who wants
#: the faster read, and `recommended_default` still overrides this on measured
#: evidence — a default set by opinion must yield to one set by measurement.
DEFAULT_METHOD = "okf_files"


def default_method() -> str:
    return DEFAULT_METHOD


def recommended_default(scoped: "TenantSession") -> dict[str, Any]:
    """The default an evaluation run supports, or the constant if none has run.

    The point of a pluggable layer is that the choice is empirical. A constant
    that never moves would make the whole comparison decorative — so this reads
    the most recent evaluation for this org and reports what it found, saying
    plainly when it found nothing.
    """
    from sqlalchemy import text as _sqltext  # noqa: PLC0415

    try:
        row = scoped.session.execute(
            _sqltext(
                "SELECT winner, metric, measured_at FROM helix_method_evaluations "
                " WHERE winner IS NOT NULL ORDER BY measured_at DESC LIMIT 1"
            )
        ).mappings().first()
    except Exception:  # noqa: BLE001 - table absent before the harness ships
        row = None

    if row is None:
        return {
            "method": DEFAULT_METHOD,
            "basis": "no evaluation has run",
            "note": (
                "Chosen on read latency. Run a method comparison to decide it on "
                "your own corpus instead."
            ),
        }
    return {
        "method": row["winner"],
        "basis": f"evaluation on {row['metric']}",
        "measured_at": row["measured_at"].isoformat() if row["measured_at"] else None,
    }


def resolve_method(stored: str | None) -> CompilationMethod:
    """The method a product should use, tolerating an unknown stored value.

    A key that no longer resolves — a method removed between releases — falls
    back to the default rather than bricking the product. The fallback is
    reported by the caller; it must never be silent.
    """
    if stored and stored in METHODS:
        return METHODS[stored]
    return METHODS[DEFAULT_METHOD]


def list_methods(scoped: "TenantSession") -> list[dict[str, Any]]:
    """Every method with its availability, for the picker."""
    out: list[dict[str, Any]] = []
    for key in sorted(METHODS):
        m = METHODS[key]
        try:
            ok, why = m.available(scoped)
        except Exception as exc:  # noqa: BLE001
            # A method whose availability check itself fails is unavailable —
            # reported as such rather than allowed to break the whole picker.
            ok, why = False, f"availability check failed: {exc}"
        out.append(
            {
                "key": m.key,
                "label": m.label,
                "description": m.description,
                "best_at": m.best_at,
                "available": ok,
                "unavailable_reason": why,
                "is_default": key == DEFAULT_METHOD,
            }
        )
    return out


# Registration happens at import of the method modules, which must come AFTER
# the SPI is fully defined — hence the bottom of the file rather than the top.
#
# Called at import rather than left as a function somebody has to remember to
# invoke: the first version of this defined `_install()` and never called it, so
# `METHODS` was empty, `list_methods()` returned nothing, and the picker would
# have rendered zero options while every import succeeded.
def _install() -> None:
    from . import method_neo4j, method_pg  # noqa: F401,PLC0415

    for optional in ("method_okf", "method_fuseki"):
        try:
            __import__(f"{__package__}.{optional}")
        except ImportError:  # pragma: no cover - optional dependency
            # A method whose dependency is absent stays unregistered rather than
            # registered-and-broken. The picker simply does not list it, which
            # is honest: it is not installable here.
            pass


_install()

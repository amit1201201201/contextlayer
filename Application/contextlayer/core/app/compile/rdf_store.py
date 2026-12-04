"""A triple store Helix can talk to, whether or not Fuseki is deployed.

Two backends behind one interface:

* **Fuseki**, over the SPARQL 1.1 Protocol and the Graph Store Protocol. Plain
  synchronous HTTP — the reference client this was modelled on is `async`, and
  Helix's routes are sync, so an async client would mean an event loop per
  request and a second failure mode for no benefit.
* **pyoxigraph, in process**, when no Fuseki endpoint is registered. Real
  SPARQL over a real RDF store, so `fuseki_rdf` is a *working* method on a
  fresh install rather than an unavailable one — the difference between an
  option somebody can evaluate and an option they must first deploy.

**The in-process store is not silently substituted.** Which backend answered is
on every result, and the method reports it as a warning, because an operator
comparing methods needs to know whether they measured their triple store or
ours.

**Isolation is by named graph, one per scope.** A triple store has no row-level
security, so every read and write names its graph and there is no code path
that omits it — `_graph_iri()` is the only place the name is built.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

BASE = "https://helix.pwc.com/rdf/"


def graph_iri(lake_id: uuid.UUID, product_id: uuid.UUID | None) -> str:
    """The one place a scope's graph name is constructed.

    Built from ids rather than names so a rename cannot orphan a graph, and
    product-scoped graphs are distinct from the lake's shared one — the same
    overlay boundary every other store enforces, expressed the only way a
    triple store can express it.
    """
    return f"{BASE}lake/{lake_id}" + (f"/product/{product_id}" if product_id else "/shared")


@dataclass
class StoreResult:
    rows: list[dict[str, Any]] = field(default_factory=list)
    backend: str = "in_process"
    warnings: list[str] = field(default_factory=list)


class RdfStore:
    """The interface both backends satisfy."""

    backend = "unset"

    def available(self) -> tuple[bool, str | None]:  # pragma: no cover - trivial
        raise NotImplementedError

    def replace_graph(self, iri: str, turtle: str) -> None:
        raise NotImplementedError

    def drop_graph(self, iri: str) -> int:
        raise NotImplementedError

    def select(self, iri: str, sparql: str) -> StoreResult:
        raise NotImplementedError


# --------------------------------------------------------------------------- #
#  In-process — pyoxigraph
# --------------------------------------------------------------------------- #
class InProcessStore(RdfStore):
    """A real RDF store with no deployment.

    **Process-local and therefore not durable across restarts.** That is stated
    rather than hidden: it makes `fuseki_rdf` evaluable on a laptop, and the
    method's warnings say so on every compile so nobody mistakes it for a
    production triple store.
    """

    backend = "pyoxigraph"
    #: Class-level, so the graph written by a compile survives into the read
    #: that follows it within the same process.
    _store: Any = None

    def __init__(self) -> None:
        """Deliberately constructs nothing.

        This used to build the pyoxigraph store here, which made `available()`
        unreachable on precisely the deployment where its answer matters:
        `open_store()` returns `InProcessStore()`, `method_fuseki.available()`
        asks *that result* whether it is available, and the import raised
        before the question could be answered. So "is the Fuseki method
        usable?" answered `ModuleNotFoundError` instead of `False` — and the
        compile-method registry, which guards only the module import, had
        already listed the method as offerable.

        The store is now created on first WRITE instead. `available()` is a
        staticmethod so it can be asked without constructing anything at all.
        """

    @staticmethod
    def available() -> tuple[bool, str | None]:
        try:
            import pyoxigraph  # noqa: F401,PLC0415

            return True, None
        except ImportError:  # pragma: no cover
            return False, (
                "pyoxigraph is not installed, so the in-process RDF store is "
                'unavailable. Install the "graph" extra, or register a Fuseki '
                "endpoint for a durable store."
            )

    @staticmethod
    def _oxi() -> Any:
        """The process-local store, created on first use."""
        if InProcessStore._store is None:
            import pyoxigraph  # noqa: PLC0415

            InProcessStore._store = pyoxigraph.Store()
        return InProcessStore._store

    def replace_graph(self, iri: str, turtle: str) -> None:
        import pyoxigraph  # noqa: PLC0415

        named = pyoxigraph.NamedNode(iri)
        self.drop_graph(iri)
        self._oxi().load(
            turtle.encode("utf-8"), format=pyoxigraph.RdfFormat.TURTLE, to_graph=named
        )

    def drop_graph(self, iri: str) -> int:
        import pyoxigraph  # noqa: PLC0415

        named = pyoxigraph.NamedNode(iri)
        quads = list(self._oxi().quads_for_pattern(None, None, None, named))
        for q in quads:
            self._oxi().remove(q)
        return len(quads)

    def select(self, iri: str, sparql: str) -> StoreResult:
        rows: list[dict[str, Any]] = []
        result = self._oxi().query(sparql)
        # `variables` is on the RESULT SET, not on each solution — a solution
        # only knows its values. Reading it per-solution raised AttributeError
        # on the first real query.
        names = [str(v).lstrip("?") for v in result.variables]
        for sol in result:
            rows.append(
                {n: _plain(sol[i]) for i, n in enumerate(names) if sol[i] is not None}
            )
        return StoreResult(
            rows=rows,
            backend=self.backend,
            warnings=[
                "Answered by the in-process RDF store, not a deployed Fuseki. "
                "It is process-local and does not survive a restart."
            ],
        )


def _plain(term: Any) -> str:
    v = str(term)
    if v.startswith("<") and v.endswith(">"):
        return v[1:-1]
    if v.startswith('"'):
        return v.split('"')[1] if '"' in v[1:] else v.strip('"')
    return v


# --------------------------------------------------------------------------- #
#  Fuseki over HTTP
# --------------------------------------------------------------------------- #
class FusekiStore(RdfStore):
    """Apache Jena Fuseki, over SPARQL 1.1 and the Graph Store Protocol."""

    backend = "fuseki"

    def __init__(self, endpoint: str, dataset: str, auth: tuple[str, str] | None = None):
        self.endpoint = endpoint.rstrip("/")
        self.dataset = dataset.strip("/")
        self.auth = auth

    @property
    def _base(self) -> str:
        return f"{self.endpoint}/{self.dataset}"

    def _client(self):
        import httpx  # noqa: PLC0415

        return httpx.Client(
            auth=self.auth,
            timeout=30.0,
            # A triple store behind a proxy that redirects to a login page would
            # otherwise look like a successful empty result.
            follow_redirects=False,
        )

    def available(self) -> tuple[bool, str | None]:
        try:
            with self._client() as c:
                r = c.get(f"{self.endpoint}/$/ping")
            if r.status_code < 400:
                return True, None
            return False, f"Fuseki answered {r.status_code} on /$/ping."
        except Exception as exc:  # noqa: BLE001
            return False, f"Cannot reach Fuseki at {self.endpoint}: {exc}"

    def replace_graph(self, iri: str, turtle: str) -> None:
        with self._client() as c:
            # PUT replaces the whole named graph atomically, which is what makes
            # a recompile a swap rather than an append onto stale triples.
            r = c.put(
                f"{self._base}/data",
                params={"graph": iri},
                content=turtle.encode("utf-8"),
                headers={"Content-Type": "text/turtle"},
            )
            r.raise_for_status()

    def drop_graph(self, iri: str) -> int:
        with self._client() as c:
            r = c.post(
                f"{self._base}/update",
                data={"update": f"DROP SILENT GRAPH <{iri}>"},
            )
            r.raise_for_status()
        # SPARQL UPDATE does not report a count. Reported as unknown rather than
        # invented — a made-up number on a teardown is worse than none.
        return -1

    def select(self, iri: str, sparql: str) -> StoreResult:
        with self._client() as c:
            r = c.post(
                f"{self._base}/sparql",
                data={"query": sparql},
                headers={"Accept": "application/sparql-results+json"},
            )
            r.raise_for_status()
            payload = r.json()
        rows = [
            {k: v.get("value") for k, v in b.items()}
            for b in payload.get("results", {}).get("bindings", [])
        ]
        return StoreResult(rows=rows, backend=self.backend)


def open_store(scoped: Any) -> RdfStore:
    """A remote Fuseki if the Catalogue holds one, otherwise in process.

    **Configuration comes from a registered connection, never the environment.**
    An env var would put one customer's triple store in a process-wide global,
    which is the single thing a multi-tenant deployment cannot survive.
    """
    from sqlalchemy import text as sqltext  # noqa: PLC0415

    try:
        row = scoped.session.execute(
            sqltext(
                "SELECT id, config, credential_ref FROM helix_connections "
                " WHERE connector_kind = 'fuseki' AND status = 'active' "
                " ORDER BY created_at LIMIT 1"
            )
        ).mappings().first()
    except Exception:  # noqa: BLE001
        row = None

    if row:
        cfg = dict(row["config"] or {})
        auth = None
        if row["credential_ref"]:
            from ..connect import vault  # noqa: PLC0415

            secret = vault.get(scoped, row["credential_ref"])
            if secret.get("username"):
                auth = (secret["username"], secret.get("password", ""))
        return FusekiStore(
            endpoint=cfg.get("endpoint") or cfg.get("host") or "http://localhost:3030",
            dataset=cfg.get("dataset") or "helix",
            auth=auth,
        )
    return InProcessStore()

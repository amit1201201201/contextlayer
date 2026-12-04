"""
Install every ontology pack into the catalogue.

Run:
    python scripts/install_packs.py

Three sources, one path. That is the point of this script existing rather than a
hand-written pack per vertical:

* **OGIT** (MIT, arago/Almato) — 75 enterprise domains, grouped into verticals a
  steward recognises. Entities carry ``ogit:allowed`` pairs, which are real
  edges rather than a term list.
* **Published W3C/industry ontologies** — PROV-O, ORG, FOAF, SKOS and anything
  else with a URL, through the generic RDF importer.
* **Hand-authored** — kept for exactly the case that justifies it. OGIT's Health
  namespace yields seven concepts; the Patient-360 story needs fourteen with
  bodies a steward can actually read, so that one stays written by hand.

Installing a pack creates **no concepts**. It puts a definition in the catalogue
so a steward can preview it against a lake and propose it.
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "helix" / "core"))

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

from sqlalchemy import text as T  # noqa: E402

import mine_ogit  # noqa: E402
from app.db.session import Principal, get_migration_engine, unit_of_work  # noqa: E402
from app.graph import pack_import  # noqa: E402

#: Published ontologies, fetched by URL. Each is scoped by namespace: importing
#: Schema.org whole would be ~800 concepts nobody reviews, and a preview reading
#: "800 new concepts" is accepted unread or rejected outright.
RDF_PACKS = [
    {
        "key": "w3c_prov", "title": "Provenance (W3C PROV-O)", "domain": "Governance",
        "description": "Who did what, to which thing, and when — the W3C standard for provenance.",
        "source": "https://www.w3.org/ns/prov-o.ttl",
        "namespace_prefix": "http://www.w3.org/ns/prov#",
    },
    {
        "key": "w3c_org", "title": "Organisation Structure (W3C ORG)", "domain": "HR & Workforce",
        "description": "Organisations, units, posts, roles and memberships.",
        "source": "https://www.w3.org/ns/org.ttl",
        "namespace_prefix": "http://www.w3.org/ns/org#",
    },
    {
        "key": "foaf_agents", "title": "People & Agents (FOAF)", "domain": "HR & Workforce",
        "description": "Persons, groups, organisations and online accounts.",
        "source": "http://xmlns.com/foaf/spec/index.rdf",
        "namespace_prefix": "http://xmlns.com/foaf/0.1/",
    },
    {
        "key": "skos_vocab", "title": "Controlled Vocabularies (SKOS)", "domain": "Data & Knowledge",
        "description": "Concept schemes, broader/narrower hierarchies and mappings — the model behind a thesaurus.",
        "source": "https://www.w3.org/2009/08/skos-reference/skos.rdf",
        "namespace_prefix": "http://www.w3.org/2004/02/skos/core#",
    },
    {
        "key": "dcat_catalogue", "title": "Data Catalogues (DCAT)", "domain": "Data & Knowledge",
        "description": "Datasets, distributions, catalogues and services — the W3C data-catalogue vocabulary.",
        "source": "https://www.w3.org/ns/dcat.ttl",
        "namespace_prefix": "http://www.w3.org/ns/dcat#",
    },
]


#: Schema.org, sliced by branch of the class hierarchy.
#:
#: Schema.org is 1,010 classes under ONE namespace, so a prefix filter takes all
#: of it or none. Slicing by subclass tree is what makes a review possible: a
#: steward can read 73 medical classes and decide; nobody reads 1,010.
SCHEMA_ORG = "https://schema.org/version/latest/schemaorg-current-https.ttl"
SCHEMA_BRANCHES = [
    ("schemaorg_medical", "Clinical Vocabulary (Schema.org Health)", "Healthcare",
     "MedicalEntity", "Conditions, procedures, tests, devices, anatomy and therapies."),
    ("schemaorg_org", "Organisations (Schema.org)", "Business Entities",
     "Organization", "Companies, agencies, providers, venues and their sub-types."),
    ("schemaorg_finance", "Financial Products (Schema.org)", "Financial Services",
     "FinancialProduct", "Accounts, loans, cards and investment products."),
    ("schemaorg_product", "Products & Offers (Schema.org)", "Sales & Marketing",
     "Product", "Products, models, groups and vehicle sub-types."),
    ("schemaorg_event", "Events (Schema.org)", "Sales & Marketing",
     "Event", "Business, education, delivery and social events."),
]


#: FIBO — the EDM Council's Financial Industry Business Ontology (MIT).
#:
#: 132,590 triples and 2,717 classes in one merged file, which is why the
#: branches below are chosen from FIBO's own subclass trees rather than guessed:
#: the tree sizes were measured, and the six roots are siblings, so no concept
#: appears in two packs.
#:
#: The OMG Commons roots are deliberately EXCLUDED even though they are the
#: largest trees in the file (`Situation` at 704, `Role` at 373). They are
#: modelling scaffolding, not business meaning — a steward opening a pack called
#: "Situation" learns nothing about finance, and 704 abstract classes is exactly
#: the unreviewable import the slicing exists to prevent.
FIBO = "https://spec.edmcouncil.org/fibo/ontology/master/latest/prod.fibo-quickstart.ttl"
FIBO_ROOT = "https://spec.edmcouncil.org/fibo/ontology"
FIBO_BRANCHES = [
    ("fibo_securities", "Securities (FIBO)", "Financial Services",
     "FBC/FinancialInstruments/FinancialInstruments/Security",
     "Listed and registered securities, share classes and their issuance terms."),
    ("fibo_derivatives", "Derivatives (FIBO)", "Financial Services",
     "FBC/FinancialInstruments/FinancialInstruments/DerivativeInstrument",
     "Options, futures, swaps, forwards and structured instruments."),
    ("fibo_debt", "Debt Instruments (FIBO)", "Financial Services",
     "FBC/FinancialInstruments/FinancialInstruments/DebtInstrument",
     "Bonds, notes, bills and other debt securities with their payment terms."),
    ("fibo_credit", "Credit & Lending (FIBO)", "Financial Services",
     "FBC/DebtAndEquities/Debt/CreditAgreement",
     "Loans, credit facilities, mortgages and the agreements that govern them."),
    ("fibo_providers", "Financial Service Providers (FIBO)", "Financial Services",
     "FBC/ProductsAndServices/FinancialProductsAndServices/FinancialServiceProvider",
     "Banks, brokers, exchanges, custodians, clearing houses and regulators."),
    ("fibo_entities", "Business Entities (FIBO)", "Business Entities",
     "BE/FunctionalEntities/FunctionalEntities/FunctionalBusinessEntity",
     "Corporations, partnerships, funds, trusts and other legal forms."),
]


def _install_fibo(pr) -> list:
    """All FIBO branches from ONE parse.

    8.3 MB of Turtle takes about a minute to parse; parsing it six times would
    be six minutes of identical work. Same shape as Schema.org below.
    """
    from app.graph import rdf_import

    out = []
    try:
        graph = rdf_import.load_graph(FIBO)
    except Exception as exc:  # noqa: BLE001
        print(f"  FIBO unavailable - {str(exc)[:70]}")
        return out
    print(f"  parsed once: {len(graph):,} triples, reused for {len(FIBO_BRANCHES)} packs")
    for key, title, domain, root, desc in FIBO_BRANCHES:
        try:
            with unit_of_work(pr) as s:
                _, res = pack_import.install_from_rdf(
                    s, key=key, title=title, domain=domain, description=desc,
                    source=FIBO, root_class=f"{FIBO_ROOT}/{root}",
                    path_prefix=key, graph=graph, max_classes=300,
                )
            out.append((title, res["concepts"], res["edges"], "FIBO"))
            print(f"  {title[:38]:40} {res['concepts']:>4} concepts {res['edges']:>4} edges")
        except Exception as exc:  # noqa: BLE001
            print(f"  {title[:38]:40} REFUSED - {str(exc)[:70]}")
    return out


def _install_schema_org(pr) -> list:
    """All Schema.org branches from ONE parse of the source."""
    from app.graph import rdf_import

    out = []
    try:
        graph = rdf_import.load_graph(SCHEMA_ORG)
    except Exception as exc:  # noqa: BLE001
        print(f"  Schema.org unavailable - {str(exc)[:60]}")
        return out
    print(f"  parsed once: {len(graph):,} triples, reused for {len(SCHEMA_BRANCHES)} packs")
    for key, title, domain, root, desc in SCHEMA_BRANCHES:
        try:
            with unit_of_work(pr) as s:
                _, res = pack_import.install_from_rdf(
                    s, key=key, title=title, domain=domain, description=desc,
                    source=SCHEMA_ORG, root_class=f"https://schema.org/{root}",
                    path_prefix=key, graph=graph, max_classes=300,
                )
            out.append((title, res["concepts"], res["edges"], "schema.org"))
            print(f"  {title[:38]:40} {res['concepts']:>4} concepts {res['edges']:>4} edges")
        except Exception as exc:  # noqa: BLE001
            print(f"  {title[:38]:40} REFUSED - {str(exc)[:70]}")
    return out


def main() -> int:
    with get_migration_engine().connect() as c:
        org = c.execute(T("SELECT org_id FROM helix_lakes LIMIT 1")).scalar()
    pr = Principal(user_id=uuid.UUID("bbbbbbbb-0000-4000-8000-000000000001"),
                   org_id=org, scope_paths=("root",), actor_kind="system")

    installed: list[tuple[str, int, int, str]] = []

    print("OGIT verticals (MIT — arago / Almato AI GmbH)")
    for key, spec in mine_ogit.VERTICALS.items():
        # Every vertical this source offers, with no exceptions by name. One
        # was skipped here because a hand-authored module in the product
        # covered that industry better — which was the shipped-use-case problem
        # reaching into the install order and deciding which industries the
        # catalogue offers.
        concepts, edges, stats = mine_ogit.build(key)
        if len(concepts) < 5:
            print(f"  {spec['title'][:38]:40} SKIPPED — only {len(concepts)} concepts")
            continue
        with unit_of_work(pr) as s:
            pack_import.install_from_items(
                s, key=f"ogit_{key}", title=spec["title"], domain=spec["title"],
                description=(
                    f"{len(concepts)} concepts and {len(edges)} typed relationships from the "
                    f"OGIT {', '.join(spec['namespaces'])} namespace(s). "
                    f"{stats['dropped_edges']} relationships were dropped because their verb "
                    f"has no registered edge type — forcing one would make the graph assert "
                    f"something nobody said."
                ),
                concepts=concepts, edges=edges,
                provenance="builtin", source_urls=["https://github.com/arago/OGIT"],
            )
        installed.append((spec["title"], len(concepts), len(edges), "OGIT"))
        print(f"  {spec['title'][:38]:40} {len(concepts):>4} concepts {len(edges):>4} edges "
              f"({stats['dropped_edges']} dropped)")

    print("\nPublished ontologies (W3C / open standards)")
    for spec in RDF_PACKS:
        try:
            with unit_of_work(pr) as s:
                _, res = pack_import.install_from_rdf(
                    s, key=spec["key"], title=spec["title"], domain=spec["domain"],
                    description=spec["description"], source=spec["source"],
                    namespace_prefix=spec["namespace_prefix"], path_prefix=spec["key"],
                )
            installed.append((spec["title"], res["concepts"], res["edges"], "RDF"))
            print(f"  {spec['title'][:38]:40} {res['concepts']:>4} concepts {res['edges']:>4} edges")
        except Exception as exc:  # noqa: BLE001
            # A published ontology that has moved or gone offline is a fact
            # about the internet, not a reason to abort the whole install.
            print(f"  {spec['title'][:38]:40} FAILED — {str(exc)[:60]}")

    print("\nFIBO — Financial Industry Business Ontology (MIT, EDM Council)")
    installed.extend(_install_fibo(pr))

    print("\nSchema.org (CC BY-SA 3.0), sliced by branch")
    installed.extend(_install_schema_org(pr))

    # NO HAND-AUTHORED PACK SHIPS WITH THE PLATFORM.
    #
    # This installed one industry's ontology into every catalogue, from a module
    # in `app/graph/packs`. A pack is CONTENT, and content belongs to a
    # customer — the platform ships the importer. Everything above this line is
    # a PUBLISHED standard fetched by URL, which is generic by construction: the
    # platform holds the address, never the vocabulary.
    #
    # To install your own, point this at JSON definitions:
    #     HELIX_PACK_FILES=/path/a.json;/path/b.json
    # each being {"meta": {...}, "items": [...]}.
    local = [
        p.strip() for p in os.environ.get("HELIX_PACK_FILES", "").split(os.pathsep)
        if p.strip()
    ]
    if local:
        print("\nLocal pack definitions (HELIX_PACK_FILES)")
        for path in local:
            try:
                with unit_of_work(pr) as s:
                    pack_import.install_pack(s, path)
                d = pack_import.load_definition(path)
                _c = sum(1 for i in d["items"] if i["item_kind"] == "concept")
                _e = sum(1 for i in d["items"] if i["item_kind"] == "edge")
                installed.append(
                    (d["meta"].get("title") or d["meta"]["key"], _c, _e, "local"))
                print(f"  {str(d['meta'].get('title'))[:38]:40} "
                      f"{_c:>4} concepts {_e:>4} edges")
            except Exception as exc:  # noqa: BLE001
                print(f"  {path[:38]:40} FAILED — {str(exc)[:56]}")

    with unit_of_work(pr) as s:
        packs = pack_import.list_packs(s)
    print("\n" + "=" * 74)
    print(f"CATALOGUE: {len(packs)} packs, "
          f"{sum(p['concept_count'] for p in packs)} concepts, "
          f"{sum(p['edge_count'] for p in packs)} typed relationships")
    print("=" * 74)
    for p in sorted(packs, key=lambda x: -x["concept_count"]):
        print(f"  {p['title'][:40]:42} {p['concept_count']:>4}c {p['edge_count']:>4}e  "
              f"{p['provenance']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""The product ships mechanisms, never a use case.

A generic platform that carries one industry's ontology as source code is a
collection of use cases wearing a platform's name: shipping it makes every
customer carry it, and the next customer in a different industry gets nothing
from it. This was true here — an industry pack lived as a Python module in
`app/graph/packs/`, the install script installed it into every catalogue, and
the OGIT loop skipped a whole vertical because that module "covered it better".

The rule, and its one deliberate exception:

* **A module whose SUBJECT is a domain must not exist in `app/`.** Content is
  data — a JSON definition a customer supplies, a published standard fetched by
  URL, or rows an agent produced.
* **Few-shot examples inside a prompt are fine.** They teach the model the SHAPE
  of an answer, they are illustrative rather than load-bearing, and a prompt
  with no example produces worse structure in every domain. That is a different
  thing from shipping somebody's ontology.

This test is the guard. It is checked in CI rather than remembered.
"""
from __future__ import annotations

import ast
import pathlib

import pytest

APP = pathlib.Path(__file__).resolve().parents[2] / "app"

#: Industry vocabulary that has no place as the SUBJECT of a product module.
#: Deliberately broad, and deliberately not exhaustive — a guard that only knows
#: the industries somebody already shipped catches the last mistake, not the
#: next one. The structural checks below are what generalise.
_DOMAIN_WORDS = (
    "payroll", "payslip", "gratuity", "patient", "clinical", "diagnosis",
    "prescription", "medical", "healthcare", "insurance", "mortgage",
    "logistics", "procurement",
)

#: Modules whose domain-shaped words are legitimate because the module
#: implements a NAMED EXTERNAL STANDARD or a regulatory concern, not a use case.
#: A FHIR connector is healthcare-shaped for the same reason a Postgres
#: connector is SQL-shaped: it speaks a protocol. Each entry is a decision.
_STANDARDS = {
    "connect/fhir.py": "implements the HL7 FHIR R4 API, a named external standard",
    "connect/spi.py": "PII and sensitivity patterns — a regulatory concern that "
                      "applies to every industry",
}


def _modules() -> list[pathlib.Path]:
    return sorted(p for p in APP.rglob("*.py") if "__pycache__" not in p.parts)


def test_no_module_in_app_is_named_after_a_use_case():
    """The filename test — the cheapest and the one that was violated.

    `healthcare_patient360.py` and a payroll equivalent both announced
    themselves in their own names.
    """
    offenders = [
        p.relative_to(APP).as_posix() for p in _modules()
        if any(w in p.stem.lower() for w in _DOMAIN_WORDS)
    ]
    assert not offenders, (
        f"These modules are named after a use case: {offenders}. Content is "
        f"data — a JSON pack definition, a published standard by URL, or rows "
        f"an agent produced."
    )


def test_no_package_in_app_is_named_after_a_use_case():
    dirs = {p.parent.relative_to(APP).as_posix() for p in _modules()}
    offenders = [d for d in dirs if any(w in d.lower() for w in _DOMAIN_WORDS)]
    assert not offenders, f"packages named after a use case: {offenders}"


def _string_constants(tree: ast.AST) -> list[str]:
    """Every string LITERAL, docstrings removed.

    Docstrings are prose. A comment mentioning an industry to explain a
    mechanism is not the same as a table of that industry's terms, and a guard
    that cannot tell them apart forces the codebase to stop explaining itself.
    """
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef, ast.Module)):
            body = getattr(node, "body", None)
            if body and isinstance(body[0], ast.Expr) and isinstance(
                    body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
                node.body = body[1:]
    return [
        n.value for n in ast.walk(tree)
        if isinstance(n, ast.Constant) and isinstance(n.value, str)
    ]


def _is_prompt_module(path: pathlib.Path, src: str) -> bool:
    """Prompts may carry few-shot examples — that is explicitly allowed.

    Identified by the module actually building prompts, not by its name, so
    renaming a file cannot smuggle a vocabulary table past this.
    """
    lowered = src.lower()
    return ("_prompt" in lowered or "you are " in lowered) and (
        "complete(" in lowered or "messages" in lowered or "prompt" in path.stem
    )


@pytest.mark.parametrize("path", _modules(), ids=lambda p: p.name)
def test_no_module_carries_a_domain_vocabulary_as_data(path: pathlib.Path):
    """The structural test: industry terms as CONSTANTS, outside a prompt.

    A list of one industry's terms is a use case wearing a heuristic's clothes —
    it decides behaviour, it cannot be overridden by a customer, and the next
    industry needs it rewritten. Such knowledge belongs in
    `helix_ontology_profiles`, where a steward declares it.
    """
    rel = path.relative_to(APP).as_posix()
    if rel in _STANDARDS:
        pytest.skip(f"{rel}: {_STANDARDS[rel]}")

    src = path.read_text(encoding="utf-8", errors="replace")
    try:
        tree = ast.parse(src)
    except SyntaxError:  # pragma: no cover
        pytest.skip("unparseable")

    if _is_prompt_module(path, src):
        pytest.skip(f"{rel}: builds prompts — few-shot examples are permitted")

    hits = sorted({
        w for lit in _string_constants(tree) for w in _DOMAIN_WORDS
        if w in lit.lower()
    })
    assert not hits, (
        f"{rel} carries domain vocabulary as data: {hits}. If a customer should "
        f"be able to change it, it belongs in their ontology profile; if it is "
        f"illustrative, it belongs in a docstring or a prompt."
    )


def test_the_pack_importer_takes_data_not_a_registry_of_modules():
    """A pack reaches the catalogue three ways, none of which ships content.

    `install_pack` used to take a KEY into a registry of Python modules this
    repository shipped. It now takes a definition — JSON a customer authors or
    exports — so the platform holds the importer and never the vocabulary.
    """
    import inspect

    from app.graph import pack_import

    src = inspect.getsource(pack_import)
    assert "from .packs import" not in src, (
        "the importer imports a registry of shipped pack modules"
    )
    assert hasattr(pack_import, "load_definition")
    assert hasattr(pack_import, "install_from_rdf"), (
        "a published standard fetched by URL is the generic way to get a "
        "vocabulary without shipping one"
    )

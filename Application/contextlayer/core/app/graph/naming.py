"""One spelling for a concept path. There were two, and both were live.

A concept's path is its identity: `write_concept` finds the existing row by
path, so two writers that spell one title differently do not update one concept,
they create two. Nothing errors, nothing warns, and the graph quietly holds the
same subject twice with the edges divided between the copies.

WHAT WAS ACTUALLY IN THE DATABASE
---------------------------------
`ontology_engine/engine.py` slugged with a HYPHEN and `build/accept.py` with an
UNDERSCORE, so the same entity was written under both::

    entities/payslip-line   part_of   entities/payslip
    entities/payslip_line   part_of   entities/payslip

which is what put `Payslip Line → part_of → Payslip` on the screen twice. It was
not a rendering fault and not a duplicate edge -- the read layer de-duplicates
by concept id, and these are two different concept ids. The same split hit
`Absence Record`, `Human Capital Policy Handbook`, `assessment cycle` and
dozens of rules.

The irony is on the record: `engine._slug` carried the docstring "One
definition, two callers", having been consolidated WITHIN its module while
diverging from the module next to it.

WHY UNDERSCORE
--------------
`accept.py` and `compile_stages.py` already agreed on it, and `accept`'s
docstring states the contract out loud -- "the same spelling `compile_stages`
uses, so paths line up across stages". Two of the three writers were right; the
third was the outlier.

SCOPE
-----
This is for CONCEPT paths. Other `_slug` helpers in this codebase serve other
namespaces -- an approval record's key, a Fuseki IRI segment, a document
filename -- and folding them in here would couple things that only look alike.
What matters is that everything writing into `helix_concepts.path` shares one
function, so the identity of a concept cannot depend on which stage got there
first.

Domain-neutral: it is a string rule. A finance estate's "Journal Entry" and a
clinical estate's "Adverse Event" are slugged by the same function for the same
reason.
"""

from __future__ import annotations

import re

#: Anything that is not a lowercase letter or a digit becomes one separator.
_NOT_ALNUM = re.compile(r"[^a-z0-9]+")

#: The separator. Changing it re-identifies every concept written afterwards and
#: splits each one from its own history, so it is a migration, not an edit.
SEPARATOR = "_"

#: Paths are compared and indexed; an unbounded title would make the key as long
#: as whatever somebody typed. 80 was already the engine's limit.
MAX_LEN = 80


def concept_slug(title: str, *, fallback: str = "untitled") -> str:
    """The path segment a concept title becomes.

    The ONLY definition. Import it; do not re-implement it beside a caller,
    which is how the two spellings came to exist.
    """
    slug = _NOT_ALNUM.sub(SEPARATOR, str(title or "").lower()).strip(SEPARATOR)
    return slug[:MAX_LEN].strip(SEPARATOR) or fallback


def variants(title: str) -> set[str]:
    """Every spelling this codebase has ever written for one title.

    For the reconciliation that merges concepts already split across the two
    spellings, and for any read path that must still find a row written before
    the split was closed. Deliberately explicit rather than "replace - with _":
    a title containing a real hyphen must produce the same key either way.
    """
    lowered = str(title or "").lower()
    return {
        _NOT_ALNUM.sub(sep, lowered).strip(sep)[:MAX_LEN].strip(sep)
        for sep in ("_", "-")
    } - {""}

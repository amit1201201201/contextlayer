"""How much of an ontology pack is actually **evidenced** by this estate's data.

A Hub pack is a vocabulary the world agrees on. It is not a description of the
customer's business. Schema.org Health carries 72 clinical classes; an EHR that
stores patients, encounters, medications and allergies is evidenced by perhaps a
dozen of them, and adopting all 72 puts sixty concepts into the graph that
nothing grounds, nobody owns, and every retrieval has to rank past.

That is the defect this closes. Adoption read the pack, filtered it by **RDF
namespace** — which is what "938 terms outside the requested scope" counts — and
wrote whatever survived. It never once looked at `helix_discovered_objects`. The
template was being copied rather than consulted.

**The scoring is deterministic and cites its evidence.** No model is called
here, for the same reason value overlap in reconciliation is counted by SQL
rather than estimated: a steward deciding what enters their graph is owed a
reason they can check, and *"the model thought it was relevant"* is not one.
What the model does with the result is a separate question — a fitted pack is a
far better **prior for authoring** than an unfitted one, which is the actual use
the pack was always meant to have.

**Nothing is filtered out.** Every pack concept comes back, tiered, with its
evidence attached. Unevidenced concepts are still adoptable — a steward
modelling ahead of the data is doing something legitimate — they are simply not
selected by default, and the screen says why.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession


#: Tokens that carry no discriminating power in a data dictionary. Matching on
#: these produces confident nonsense: every pack has a "Medical Entity" and
#: every schema has a column with "id" in it.
_STOPWORDS = frozenset(
    """
    a an and the of for to in on at by with from as is are be
    id key code type kind name value data record item entity object thing
    number num amount date time timestamp created updated modified deleted
    status state flag active enabled valid version desc description text
    info detail details general other misc main primary secondary
    """.split()
)

#: A token appearing in more than this share of a pack's own concepts is
#: structural to the pack's naming convention rather than meaningful. In
#: Schema.org Health almost every path contains "medical"; matching on it would
#: make every concept look grounded the moment one table mentioned medicine.
_UBIQUITY_CUTOFF = 0.30

#: Tiers, strongest first. The order is the display order and the default
#: selection boundary sits between `related` and `unevidenced`.
GROUNDED = "grounded"
RELATED = "related"
UNEVIDENCED = "unevidenced"


def _tokens(text: str | None) -> set[str]:
    """Meaningful words, singularised.

    Singularisation is the crude trailing-``s`` rule rather than a stemmer, and
    only above four characters: `patients` → `patient` is the case that matters,
    while `status` → `statu` is the case that must not happen.
    """
    if not text:
        return set()
    out: set[str] = set()
    # Split camelCase and PascalCase before the separator pass, or
    # `AnatomicalStructure` arrives as one unmatched token.
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(text))
    for raw in re.split(r"[^A-Za-z0-9]+", spaced.lower()):
        if len(raw) < 3 or raw in _STOPWORDS or raw.isdigit():
            continue
        out.add(raw[:-1] if len(raw) > 4 and raw.endswith("s") else raw)
    return out


@dataclass
class Evidence:
    """Why one pack concept was tiered the way it was."""

    #: `object` | `column`
    where: str
    #: The table, view or document the match was found in.
    object_name: str
    #: The column, when the match was on one.
    column: str | None = None
    #: The token that actually matched, so the steward can disagree precisely.
    token: str = ""
    source: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "where": self.where,
            "object": self.object_name,
            "column": self.column,
            "token": self.token,
            "source": self.source,
        }


@dataclass
class Fit:
    """One pack concept, scored against what discovery actually found."""

    path: str
    title: str
    tier: str
    evidence: list[Evidence] = field(default_factory=list)

    @property
    def why(self) -> str:
        if not self.evidence:
            return "Nothing in the connected sources uses this vocabulary."
        first = self.evidence[0]
        where = (
            f"the table {first.object_name}"
            if first.where == "object"
            else f"{first.object_name}.{first.column}"
        )
        more = len(self.evidence) - 1
        tail = f" and {more} other place{'' if more == 1 else 's'}" if more else ""
        return f"'{first.token}' appears in {where}{tail}."

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "title": self.title,
            "tier": self.tier,
            "why": self.why,
            "evidence": [e.as_dict() for e in self.evidence[:6]],
            "evidence_count": len(self.evidence),
            # What the checkbox should start as. A recommendation, never an act:
            # the steward can select anything, and adopting is still their click.
            "recommended": self.tier in (GROUNDED, RELATED),
        }


@dataclass
class FitReport:
    fits: list[Fit] = field(default_factory=list)
    #: How many discovered objects the vocabulary was built from. Zero is the
    #: honest reason a whole pack reads as unevidenced, and saying so beats
    #: letting a steward conclude the pack is a poor match for their business.
    objects_considered: int = 0
    sources_considered: int = 0

    def counts(self) -> dict[str, int]:
        c = Counter(f.tier for f in self.fits)
        return {
            GROUNDED: c.get(GROUNDED, 0),
            RELATED: c.get(RELATED, 0),
            UNEVIDENCED: c.get(UNEVIDENCED, 0),
        }

    @property
    def headline(self) -> str:
        n = self.counts()
        if not self.objects_considered:
            return (
                "No discovered objects to compare against, so nothing here is "
                "evidenced yet. Connect and discover a source first — otherwise "
                "adopting is a guess."
            )
        fitted = n[GROUNDED] + n[RELATED]
        return (
            f"{fitted} of {len(self.fits)} concepts are evidenced by your "
            f"{self.objects_considered} discovered object(s). "
            f"{n[UNEVIDENCED]} have no counterpart in the connected sources."
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "headline": self.headline,
            "counts": self.counts(),
            "objects_considered": self.objects_considered,
            "sources_considered": self.sources_considered,
            "concepts": [f.as_dict() for f in self.fits],
            "recommended_paths": [f.path for f in self.fits if f.tier != UNEVIDENCED],
            "note": (
                "Evidence is name overlap between the pack's vocabulary and your "
                "discovered schema, counted here rather than estimated by a model. "
                "It is a starting selection, not a ruling — an unevidenced concept "
                "you intend to model ahead of the data is a legitimate thing to adopt."
            ),
        }


def _vocabulary(
    scoped: "TenantSession", connection_ids: list | None = None
) -> tuple[dict[str, list[Evidence]], int, int]:
    """Every token the customer's own schema uses, and where each came from.

    Built from object names and column names only — **never sampled values**.
    Reading values is the `profile()` side of the discover/profile boundary and
    requires the same elevation as reading a concept; a pack preview must not
    quietly cross it.
    """
    clause, params = "", {}
    if connection_ids:
        clause = "AND o.connection_id = ANY(:conns)"
        params["conns"] = list(connection_ids)

    rows = scoped.session.execute(
        sqltext(
            f"""
            SELECT o.object_name, o.columns, c.name AS source_name, o.connection_id
              FROM helix_discovered_objects o
              JOIN helix_connections c ON c.org_id = o.org_id AND c.id = o.connection_id
             WHERE o.org_id = helix_current_org()
               AND o.disappeared_at IS NULL
               {clause}
            """
        ),
        params,
    ).all()

    vocab: dict[str, list[Evidence]] = {}

    def add(token: str, ev: Evidence) -> None:
        vocab.setdefault(token, []).append(ev)

    for r in rows:
        for tok in _tokens(r.object_name):
            add(tok, Evidence(where="object", object_name=r.object_name,
                              token=tok, source=r.source_name))
        for col in r.columns or []:
            cname = col.get("name") if isinstance(col, dict) else str(col)
            for tok in _tokens(cname):
                add(tok, Evidence(where="column", object_name=r.object_name,
                                  column=cname, token=tok, source=r.source_name))

    return vocab, len(rows), len({r.connection_id for r in rows})


def fit_pack(
    scoped: "TenantSession",
    *,
    concepts: list[dict[str, Any]],
    connection_ids: list | None = None,
) -> FitReport:
    """Tier each pack concept by whether this estate's schema evidences it.

    **`grounded`** — a token from the concept's title matches a discovered
    *object* name. `Patient` against a `patients` table: the customer has this
    thing, named this way.

    **`related`** — the match is on a *column* rather than a table. `Allergy`
    against `encounters.allergy_flag` is real evidence of the concept mattering,
    but it is an attribute here rather than an entity, and the distinction is
    exactly what a steward should see before promoting it to one.

    **`unevidenced`** — nothing. Not rejected: reported.
    """
    vocab, n_objects, n_sources = _vocabulary(scoped, connection_ids)

    # Tokens this PACK uses everywhere are naming convention, not meaning.
    # Computed per pack rather than hardcoded, so a finance pack's ubiquitous
    # words are dropped as readily as a clinical one's.
    per_concept = [_tokens(c.get("title")) | _tokens(_leaf(c.get("path"))) for c in concepts]
    freq = Counter(t for toks in per_concept for t in toks)
    ceiling = max(2, int(len(concepts) * _UBIQUITY_CUTOFF))
    ubiquitous = {t for t, n in freq.items() if n > ceiling}

    report = FitReport(objects_considered=n_objects, sources_considered=n_sources)

    for concept, toks in zip(concepts, per_concept, strict=False):
        meaningful = toks - ubiquitous
        # No fallback to the raw set when `meaningful` is empty. Falling back
        # re-admits precisely the tokens the ubiquity filter just removed, and
        # it does so on the concepts the filter exists to protect: in a pack
        # where every path says "medical", one table mentioning medicine would
        # ground all 72 at once. A concept with no discriminating vocabulary of
        # its own is honestly unevidenced — reported, still adoptable, just not
        # recommended on evidence we do not have.
        hits = [e for t in meaningful for e in vocab.get(t, [])]

        if any(e.where == "object" for e in hits):
            tier = GROUNDED
        elif hits:
            tier = RELATED
        else:
            tier = UNEVIDENCED

        # Object evidence first, so `why` quotes the strongest reason.
        hits.sort(key=lambda e: (e.where != "object", e.object_name))
        report.fits.append(
            Fit(
                path=concept.get("path", ""),
                title=concept.get("title") or _leaf(concept.get("path")) or "",
                tier=tier,
                evidence=hits,
            )
        )

    return report


def _leaf(path: str | None) -> str:
    """The last segment of a concept path, which carries its name."""
    return (path or "").rsplit("/", 1)[-1]

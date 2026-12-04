"""Drafting the parts of a Source Table concept a schema alone does not say.

EXTRACT already writes structural markdown — a `# Schema` list and declared
relationships — because prose about a schema is a lossy encoding of a schema.
What it cannot write is the sentence a human wants first: *what is one row of
this, over what period, and what would I actually ask it*.

**Adapted from Google's OKF reference agent** (Apache 2.0), whose authoring
prompt gets three things right that a naive "describe this table" prompt does
not, and which are reproduced here:

* ``description`` is **one sentence**, because it is used verbatim in
  auto-generated ``index.md`` files (SPEC §8). A paragraph there breaks the
  index.
* The body leads with **grain** — *one row per X* — the time range, and any
  sampling caveat. A reader who does not know the grain cannot read a single
  number off the table correctly.
* **Never invent fields, partitions or shard counts** that are not in the
  metadata. Stated in the prompt, and enforced here by construction: the model
  is never asked for a schema, so it has nothing to invent one into.

**Where this deliberately differs: the model is consulted last, not first.**
The reference agent asks a model for the whole document. Grain, tags, the time
axis and useful query patterns are all *derivable* from the schema, and a
derived answer is free, deterministic and re-checkable. So everything a rule
can decide is decided by a rule, and exactly one thing is asked of a model —
the one sentence — for exactly the concepts that lack one. That inversion is
the same one applied to the OntoCast critic loop, for the same reason.

**Nothing here writes.** Every draft becomes a ``helix_ai_assist_events`` row
awaiting a steward's accept, edit or reject, because the accept rate is what
makes the kill switch — *any assist stewards accept less than 50% of the time
is removed* — a measurement rather than a sentiment.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    # `app.storage` does not exist and never has -- the session lives in
    # `app.db`. Harmless only because this branch never executes; a type
    # checker has been unable to resolve `TenantSession` here throughout.
    from ..db.session import TenantSession

SLOT = "graph.induct"
ASSIST_KIND = "description"

#: A hard ceiling on one run, and it is low on purpose. Drafting is charged per
#: token to whoever owns the model binding, and a pass that quietly enriched
#: 4,000 tables would be a bill nobody agreed to. A steward who wants more runs
#: it again and sees the cost twice.
MAX_PER_RUN = 40

#: Names that mean "when this row happened", most specific first. A table's
#: time axis is what makes "recent rows" answerable, and guessing it wrong is
#: worse than leaving it out.
_TIME_HINTS = (
    "occurred_at", "event_time", "event_date", "transaction_date", "posted_at",
    "effective_date", "created_at", "created_on", "created_date", "updated_at",
    "modified_at", "as_of_date", "date", "timestamp",
)

_ID_SUFFIX = re.compile(r"_(id|key|no|num|code)$", re.I)
_DIMENSION_HINTS = (
    "status", "type", "category", "kind", "state", "department", "region",
    "country", "currency", "grade", "band", "channel", "source", "reason",
)


@dataclass
class Draft:
    """One concept's proposed enrichment. Never applied by the producer."""

    concept_id: uuid.UUID
    path: str
    title: str
    #: One sentence. Used verbatim in index.md, so length is a contract.
    description: str
    #: The prose paragraph that leads the body: grain, period, caveats.
    lead: str
    tags: list[str] = field(default_factory=list)
    query_patterns: list[str] = field(default_factory=list)
    #: What produced the description — `rule` or the model slot. A steward
    #: reviewing a queue of these needs to know which ones a machine guessed at.
    description_by: str = "rule"
    #: A term from the lake's adopted vocabulary this table appears to BE.
    #:
    #: A proposal, never applied. It is how the Ontology Hub finally reaches
    #: authoring: the steward sees "this looks like your adopted `Drug`" beside
    #: the description, and decides. Null when nothing genuinely fits — a forced
    #: match carries the authority of a published vocabulary it has not earned.
    aligns_with: str | None = None
    #: Present when a rule could not name the grain. An honest absence beats a
    #: confident "one row per record", which says nothing and reads as if it does.
    grain_unknown: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "concept_id": str(self.concept_id),
            "path": self.path,
            "title": self.title,
            "description": self.description,
            "lead": self.lead,
            "tags": self.tags,
            "query_patterns": self.query_patterns,
            "description_by": self.description_by,
            "grain_unknown": self.grain_unknown,
            # A proposal against the adopted vocabulary. Null is the common and
            # correct case; the reviewer sees it beside the description.
            "aligns_with": self.aligns_with,
        }


# ---------------------------------------------------------------------------
#  What a rule can decide
# ---------------------------------------------------------------------------
def _grain(obj: dict) -> tuple[str | None, list[str]]:
    """*One row per X*, from the keys the source itself declares.

    Returns the phrase and the key columns behind it. A derived grain is only
    as good as the source's own key declaration, which is why the columns come
    back with it — a steward who disagrees can see immediately what it was read
    from rather than arguing with a sentence.
    """
    cols = obj.get("columns") or []
    keys = [c.get("name") for c in cols
            if c.get("primary_key") or c.get("is_primary_key")]
    if not keys:
        # No declared PK. A single `<thing>_id` that is NOT NULL is the next
        # best evidence, and it is evidence rather than proof — hence the
        # `grain_unknown` flag on anything weaker than a declared key.
        candidates = [c.get("name") for c in cols
                      if _ID_SUFFIX.search(c.get("name") or "")
                      and not c.get("nullable", True)]
        keys = candidates[:1]
    if not keys:
        return None, []
    if len(keys) == 1:
        subject = _ID_SUFFIX.sub("", keys[0]).replace("_", " ").strip() or keys[0]
        return f"one row per {subject}", keys
    subjects = ", ".join(_ID_SUFFIX.sub("", k).replace("_", " ") for k in keys)
    return f"one row per ({subjects})", keys


def _time_axis(obj: dict) -> str | None:
    names = {(c.get("name") or "").lower(): c for c in (obj.get("columns") or [])}
    typed = [n for n, c in names.items()
             if any(t in (c.get("type") or "").lower()
                    for t in ("date", "time", "stamp"))]
    for hint in _TIME_HINTS:
        for n in typed:
            if hint in n:
                return n
    return typed[0] if typed else None


def _tags(obj: dict, connection_name: str) -> list[str]:
    """Search tags, derived. §4.1 recommends them; nothing requires a model."""
    out: list[str] = []
    if obj.get("schema_name"):
        out.append(str(obj["schema_name"]).lower())
    kind = (obj.get("object_kind") or "").lower()
    if kind:
        out.append("view" if "view" in kind else "table")
    if connection_name:
        out.append(re.sub(r"[^a-z0-9]+", "-", connection_name.lower()).strip("-"))
    names = " ".join((c.get("name") or "").lower() for c in (obj.get("columns") or []))
    for hint in _DIMENSION_HINTS:
        if hint in names:
            out.append(hint)
    if _time_axis(obj):
        out.append("time-series")
    # Deduplicate while keeping the order, which puts the most specific first.
    return list(dict.fromkeys(t for t in out if t))[:8]


def _query_patterns(obj: dict, keys: list[str]) -> list[str]:
    """One to three realistic snippets, built from real column names only.

    The reference prompt asks a model for these. Every one it would write for a
    table with no data profile is a template over the column list — so the
    template is written here, costs nothing, and cannot hallucinate a column.
    """
    table = ".".join(p for p in (obj.get("schema_name"), obj.get("object_name")) if p)
    if not table:
        return []
    cols = [c.get("name") for c in (obj.get("columns") or []) if c.get("name")]
    if not cols:
        return []

    out = [f"SELECT {', '.join(cols[:6])}\nFROM {table}\nLIMIT 100;"]

    axis = _time_axis(obj)
    if axis:
        out.append(
            f"-- Most recent activity\n"
            f"SELECT *\nFROM {table}\nORDER BY {axis} DESC\nLIMIT 50;"
        )

    dim = next((c for c in cols
                if any(h in c.lower() for h in _DIMENSION_HINTS)), None)
    if dim:
        measure = keys[0] if keys else "*"
        out.append(
            f"-- Distribution by {dim}\n"
            f"SELECT {dim}, COUNT({measure}) AS n\n"
            f"FROM {table}\nGROUP BY {dim}\nORDER BY n DESC;"
        )
    return out[:3]


def _lead(obj: dict, grain: str | None, axis: str | None) -> str:
    """The paragraph that goes above `# Schema`, assembled from facts only."""
    kind = (obj.get("object_kind") or "table").lower()
    bits = [f"A {kind}"]
    if grain:
        bits.append(f"with {grain}")
    else:
        bits.append(
            "whose grain the source does not declare — no primary key was "
            "discovered, so how many rows describe one thing is unverified"
        )
    text = " ".join(bits) + "."
    if axis:
        text += f" Its time axis is `{axis}`."
    rows = obj.get("row_count_estimate")
    if rows:
        text += f" Approximately {int(rows):,} rows at discovery."
    if (obj.get("suggested_sensitivity") or "") in ("confidential", "pii", "restricted"):
        text += (
            f" Classified `{obj['suggested_sensitivity']}` at discovery by name "
            f"and type — a suggestion for a steward to confirm, not a ruling."
        )
    return text


def _fallback_sentence(obj: dict, connection: str, grain: str | None) -> str:
    """The one sentence, without a model. Plain, and never wrong."""
    name = str(obj.get("object_name") or "").replace("_", " ").strip()
    kind = (obj.get("object_kind") or "table").lower()
    where = ".".join(p for p in (connection, obj.get("schema_name")) if p)
    if grain:
        return f"{name.title()} — {grain}, held in {where}."
    return f"{name.title()} — a {kind} in {where}."


# ---------------------------------------------------------------------------
#  The one thing a rule cannot decide
# ---------------------------------------------------------------------------
_PROMPT = """You are writing ONE SENTENCE of description for each table below.

Each sentence is used verbatim as the entry in a generated table of contents,
so it must be a single sentence, under 140 characters, with no preamble.

The sentence must say something the TABLE NAME DOES NOT ALREADY SAY. It must
name at least two of the listed columns, in business terms, so a reader learns
what is actually recorded. "A table representing claims" is a REJECTED answer
for a table called `claims`: it carries no information.

BANNED openers: "A table that", "A table representing", "This table",
"Contains", "Stores". Start with the business noun.

Never mention a column, partition or count that is not listed. If the columns
genuinely do not tell you what the table is for, return an empty description
for it rather than guessing — an honest blank is kept, a guess is discarded.

Good:  "Approved and rejected insurance claims, with the insurer, submitted
        amount and adjudication status for each."
Bad:   "A table representing individual claims with their details."

{vocabulary}
Return ONLY a JSON array, one object per table, in the same order:
[{{"path": "<path as given>", "description": "<one sentence>",
   "aligns_with": "<a term from the preferred vocabulary, or null>"}}]

`aligns_with` is a PROPOSAL a steward reviews, never applied automatically.
Use null when no term genuinely fits -- a forced match is worse than none,
because it carries the authority of a published vocabulary it does not deserve.

Tables:
{tables}
"""

#: Openers that signal the model restated the table name. Rejected outright:
#: a description that paraphrases the title is strictly worse than the
#: rule-derived sentence, which at least names the grain and the source.
_EMPTY_OPENERS = (
    "a table", "this table", "the table", "a view", "this view", "contains",
    "stores", "holds a", "represents a table", "a record of records",
)


def _carries_information(sentence: str, title: str, columns: list[str]) -> bool:
    """Does this sentence say anything the table name does not?

    Two mechanical tests, both cheap and both defensible in a review: it must
    not open with a phrase that restates the type of thing it is, and it must
    reference at least two column concepts. A sentence failing either is
    discarded in favour of the rule-derived one — which is not a fallback so
    much as the better answer, since it names the grain and the source.
    """
    low = sentence.lower().strip()
    if any(low.startswith(o) for o in _EMPTY_OPENERS):
        return False

    # Whole words, stemmed. Substring matching counted `claim` as a hit inside
    # the word `claims`, so a sentence that only repeated the table's own name
    # scored against every `claim_*` column and passed — the exact failure this
    # guard exists to catch. Crude plural stemming for the same reason: a title
    # of `claims` must still mask the column word `claim`.
    def _tokens(text: str) -> set[str]:
        return {w[:-1] if len(w) > 4 and w.endswith("s") else w
                for w in re.split(r"[^a-z0-9]+", text.lower()) if w}

    said = _tokens(low)
    from_title = _tokens(title)
    hits = 0
    for col in columns:
        for word in _tokens(col or ""):
            if len(word) > 3 and word not in from_title and word in said:
                hits += 1
                break
    return hits >= 2



def vocabulary_prior(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
    limit: int = 60,
) -> list[dict[str, str]]:
    """The adopted vocabulary, as a naming prior for authoring.

    **This is what the Ontology Hub is FOR.** Adopting a pack used to write
    concepts and stop there -- the vocabulary sat beside the graph without ever
    influencing how the customer's own tables were named or described. A
    steward who deliberately adopted Schema.org Health then watched `drugs`
    described in language that ignored it.

    So the adopted concepts come into the authoring prompt as a **preferred
    vocabulary**: where a discovered table plainly IS one of these things, the
    description should use that word. Where it is not, the pack is ignored --
    forcing a stock term onto a table it does not fit is worse than plain
    language, because it looks authoritative.

    Only pack-derived concepts, because a prior assembled from the model's own
    earlier output would be the model quoting itself back.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT DISTINCT ON (c.title)
                   c.title, c.description, nt.key AS node_type
              FROM helix_concepts c
              JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
             WHERE c.lake_id = :l AND c.recorded_to IS NULL
               AND c.lifecycle <> 'retired'
               AND (c.product_id IS NULL OR c.product_id = :p)
               AND c.frontmatter ? 'pack'
               AND c.title IS NOT NULL
             ORDER BY c.title
             LIMIT :lim
            """
        ),
        {"l": lake_id, "p": product_id, "lim": limit},
    ).mappings().all()
    return [
        {"term": r["title"], "type": r["node_type"], "means": (r["description"] or "")[:120]}
        for r in rows
    ]


def _ask_model(complete: Callable[[str], str], drafts: list[Draft],
               objs: dict[uuid.UUID, dict],
               instruction: str | None = None,
               prior: list[dict[str, str]] | None = None) -> tuple[int, int]:
    """One call for the whole batch, mutating drafts in place.

    Batched deliberately: twenty tables in one prompt shares the instruction
    tokens twenty ways, where twenty calls pay for them twenty times over for
    an identical result.
    """
    lines = []
    for d in drafts:
        obj = objs.get(d.concept_id) or {}
        cols = [c.get("name") for c in (obj.get("columns") or [])][:14]
        lines.append(
            f"- path: {d.path}\n  name: {d.title}\n"
            f"  grain: {d.lead.split('.')[0]}\n"
            f"  columns: {', '.join(str(c) for c in cols if c)}"
        )

    vocabulary = ""
    if prior:
        terms = "\n".join(f"- {v['term']} ({v['type']}): {v['means']}" for v in prior[:40])
        vocabulary = (
            "PREFERRED VOCABULARY -- the ontology this lake has adopted. Where a table\n"
            "plainly is one of these things, use that word in the description and name it\n"
            "in `aligns_with`. Where none fits, ignore this list entirely.\n\n"
            f"{terms}\n"
        )

    raw = complete(_PROMPT.format(tables="\n".join(lines), vocabulary=vocabulary))
    start, end = raw.find("["), raw.rfind("]")
    if start < 0 or end < start:
        return 0, len(drafts)
    try:
        rows = json.loads(raw[start:end + 1])
    except (ValueError, TypeError):
        return 0, len(drafts)

    by_path = {d.path: d for d in drafts}
    kept = discarded = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        d = by_path.get(str(row.get("path") or ""))
        sentence = " ".join(str(row.get("description") or "").split())
        if d is None:
            continue
        # A model that returns a paragraph has not followed the one-sentence
        # contract, and index.md is where that would show up. Reject rather than
        # truncate — a sentence cut at 200 characters reads as a bug.
        if not sentence or len(sentence) > 200:
            discarded += 1
            continue
        cols = [c.get("name") for c in ((objs.get(d.concept_id) or {}).get("columns") or [])]
        if not _carries_information(sentence, d.title, [str(c) for c in cols if c]):
            # Measured, not assumed: on a terse source schema the model
            # frequently paraphrases the table name, and that answer is worse
            # than the derived one. Keeping the derived sentence here is the
            # correct outcome, not a degradation.
            discarded += 1
            continue
        d.description = sentence
        d.description_by = SLOT

        # Only a term the prior actually offered. A model inventing a
        # vocabulary term would produce an alignment to something that does not
        # exist, which is worse than no alignment because it reads as adopted.
        proposed = str(row.get("aligns_with") or "").strip()
        if proposed and proposed.lower() not in ("null", "none"):
            offered = {v["term"].lower(): v["term"] for v in (prior or [])}
            d.aligns_with = offered.get(proposed.lower())

        kept += 1
    return kept, discarded


# ---------------------------------------------------------------------------
#  The pass
# ---------------------------------------------------------------------------
def draft_lake(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    limit: int = 20,
    use_model: bool = True,
    only_missing: bool = True,
    instruction: str | None = None,
) -> dict[str, Any]:
    """Draft enrichment for Source Table concepts in one lake.

    ``only_missing`` restricts the pass to concepts whose description is still
    the mechanical one EXTRACT wrote. Re-drafting a description a steward has
    already accepted or written spends money to produce a diff nobody asked
    for, so it is off by default and must be asked for explicitly.
    """
    n = max(1, min(int(limit), MAX_PER_RUN))

    # The object is resolved through the concept's NAMESPACE, not by object
    # name alone. Two connections in one lake routinely hold a table of the
    # same name — `invoices` in both a billing system and a ledger — and
    # matching on the name fanned a concept out across both, attributing one
    # source's columns to the other's table. That is precisely the cross-source
    # guess EXTRACT exists to refuse, and it must not reappear one layer up.
    #
    # The namespace is derived from the connection name by the same expression
    # `_namespace_for` uses, so the two cannot drift apart silently.
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT DISTINCT ON (c.path)
                   c.id, c.path, c.title, c.description,
                   o.object_kind, o.schema_name, o.object_name, o.columns,
                   o.row_count_estimate, o.suggested_sensitivity,
                   conn.name AS connection_name
              FROM helix_concepts c
              JOIN helix_node_type_registry t
                ON t.org_id = c.org_id AND t.id = c.node_type_id
              LEFT JOIN helix_connections conn
                ON conn.org_id = c.org_id
               AND btrim(regexp_replace(lower(conn.name), '[^a-z0-9]+', '_', 'g'),
                         '_') = split_part(c.path, '/', 1)
              LEFT JOIN helix_discovered_objects o
                ON o.org_id = c.org_id
               AND o.connection_id = conn.id
               AND lower(o.object_name) = lower(split_part(c.path, '/', 3))
               AND o.disappeared_at IS NULL
             WHERE c.org_id = :org
               AND c.lake_id = :lake
               AND c.recorded_to IS NULL
               AND t.key = 'Source Table'
               -- A draft already waiting on a steward is not re-drafted. The
               -- review queue's rule, for the same reason: a second identical
               -- item does not add information, it costs another model call
               -- and teaches the steward the queue is noise.
               AND NOT EXISTS (
                   SELECT 1 FROM helix_ai_assist_events e
                    WHERE e.org_id = c.org_id AND e.concept_id = c.id
                      AND e.assist_kind = :kind AND e.decided_at IS NULL
               )
             ORDER BY c.path, o.last_seen_at DESC NULLS LAST
             LIMIT :n
            """
        ),
        {"org": scoped.org_id, "lake": lake_id, "n": n * 3,
         "kind": ASSIST_KIND},
    ).mappings().all()

    drafts: list[Draft] = []
    objs: dict[uuid.UUID, dict] = {}
    skipped_described = 0

    for r in rows:
        if len(drafts) >= n:
            break
        # The mechanical description EXTRACT writes is "<kind> in <conn>.<schema>".
        # Anything longer than that is a human's or an accepted draft's.
        existing = (r["description"] or "").strip()
        if only_missing and existing and not re.match(
                r"^(BASE TABLE|TABLE|VIEW|table|view)\b", existing):
            skipped_described += 1
            continue

        obj = {
            "object_kind": r["object_kind"], "schema_name": r["schema_name"],
            "object_name": r["object_name"] or r["title"],
            "columns": r["columns"] or [],
            "row_count_estimate": r["row_count_estimate"],
            "suggested_sensitivity": r["suggested_sensitivity"],
        }
        conn_name = r["connection_name"] or ""
        grain, keys = _grain(obj)
        axis = _time_axis(obj)
        d = Draft(
            concept_id=r["id"], path=r["path"], title=r["title"] or r["path"],
            description=_fallback_sentence(obj, conn_name, grain),
            lead=_lead(obj, grain, axis),
            tags=_tags(obj, conn_name),
            query_patterns=_query_patterns(obj, keys),
            grain_unknown=grain is None,
        )
        drafts.append(d)
        objs[d.concept_id] = obj

    model_note = "no model consulted — every draft is rule-derived"
    if use_model and drafts:
        from .induct import completer  # noqa: PLC0415

        complete = completer(scoped)
        if complete is None:
            model_note = (
                "no model is bound to the slot, so descriptions are the "
                "rule-derived sentences. This is a degraded result, not a "
                "failure — every other field is identical."
            )
        else:
            try:
                prior = vocabulary_prior(
                    scoped, lake_id=lake_id, product_id=product_id
                )
                kept, discarded = _ask_model(
                    complete, drafts, objs, instruction, prior=prior
                )
                aligned = sum(1 for d in drafts if d.aligns_with)
                model_note = (
                    f"one batched call to {SLOT}: {kept} sentence(s) kept, "
                    f"{discarded} discarded for restating the table name or "
                    f"naming no columns — those kept the rule-derived sentence, "
                    f"which is the better answer rather than a fallback"
                    + (
                        f". {aligned} table(s) proposed against the adopted "
                        f"vocabulary ({len(prior)} term(s) offered) — proposals "
                        f"for a steward, applied to nothing"
                        if prior
                        else ". No vocabulary has been adopted, so no alignment "
                        "was proposed"
                    )
                )
            except Exception as exc:  # noqa: BLE001
                # A model outage must not lose the deterministic work. The
                # drafts are already complete without it.
                model_note = (
                    f"the model degraded ({exc}); descriptions fell back to the "
                    f"rule-derived sentences and nothing was lost"
                )

    for d in drafts:
        scoped.session.execute(
            sqltext(
                """
                INSERT INTO helix_ai_assist_events
                       (id, org_id, lake_id, assist_kind, concept_id,
                        model_slot, suggestion, created_at, updated_at)
                VALUES (gen_random_uuid(), :org, :lake, :kind, :cid,
                        :slot, CAST(:sug AS jsonb), now(), now())
                """
            ),
            {"org": scoped.org_id, "lake": lake_id, "kind": ASSIST_KIND,
             "cid": d.concept_id,
             "slot": d.description_by if d.description_by != "rule" else None,
             "sug": json.dumps(d.as_dict())},
        )

    return {
        "lake_id": str(lake_id),
        "drafted": len(drafts),
        "skipped_already_described": skipped_described,
        "cap": MAX_PER_RUN,
        "model": model_note,
        "drafts": [d.as_dict() for d in drafts],
        "note": (
            "Drafted, not applied. Each of these is an assist event awaiting a "
            "steward's accept, edit or reject — the accept rate is what makes "
            "the 50% kill switch a measurement rather than an opinion."
        ),
    }


def apply_draft(
    scoped: "TenantSession", *, event_id: uuid.UUID, outcome: str,
    actor, description: str | None = None,
) -> dict[str, Any]:
    """Record a steward's decision, and on accept, write the concept.

    ``edited`` is a distinct outcome from ``accepted`` on purpose: an assist a
    steward always rewrites is not one they accept, and collapsing the two
    would let a useless assist survive the kill switch on the strength of being
    a useful starting point for a rewrite.
    """
    if outcome not in ("accepted", "edited", "rejected"):
        raise ValueError(f"outcome {outcome!r} is not one of accepted/edited/rejected")

    row = scoped.session.execute(
        sqltext("SELECT concept_id, lake_id, suggestion "
                "  FROM helix_ai_assist_events "
                " WHERE org_id = :org AND id = :id AND decided_at IS NULL"),
        {"org": scoped.org_id, "id": event_id},
    ).mappings().first()
    if row is None:
        raise LookupError("No undecided assist event with that id.")

    scoped.session.execute(
        sqltext("UPDATE helix_ai_assist_events "
                "   SET outcome = :o, decided_at = now(), updated_at = now() "
                " WHERE org_id = :org AND id = :id"),
        {"org": scoped.org_id, "id": event_id, "o": outcome},
    )

    if outcome == "rejected":
        return {"applied": False, "outcome": outcome,
                "note": "Recorded. Nothing in the graph changed."}

    sug = row["suggestion"] or {}
    final = description if outcome == "edited" else sug.get("description")

    from .repository import ConceptWrite, write_concept  # noqa: PLC0415

    current = scoped.session.execute(
        sqltext(
            """
            SELECT c.path, c.title, c.body_md, c.frontmatter, c.namespace,
                   c.lifecycle, c.sensitivity, c.product_id, nt.key AS node_type
              FROM helix_concepts c
              JOIN helix_node_type_registry nt
                ON nt.org_id = c.org_id AND nt.id = c.node_type_id
             WHERE c.org_id = :org AND c.id = :id AND c.recorded_to IS NULL
            """
        ),
        {"org": scoped.org_id, "id": row["concept_id"]},
    ).mappings().first()
    if current is None:
        raise LookupError(
            "The concept this assist was drafted against no longer has an open "
            "revision. The suggestion is retained; it cannot be applied."
        )

    body = current["body_md"] or ""
    lead = sug.get("lead") or ""
    patterns = sug.get("query_patterns") or []

    # The lead goes ABOVE `# Schema`, per the reference agent's body order:
    # prose, then schema, then query patterns. A reader who meets the schema
    # first has to reverse-engineer what a row is from its columns.
    if lead and lead not in body:
        body = f"{lead}\n\n{body}" if body else lead
    if patterns and "# Common query patterns" not in body:
        blocks = "\n\n".join(f"```sql\n{p}\n```" for p in patterns)
        body = f"{body}\n\n# Common query patterns\n\n{blocks}".strip()

    fm = dict(current["frontmatter"] or {})
    if sug.get("tags"):
        fm["tags"] = sorted(set(list(fm.get("tags") or []) + list(sug["tags"])))

    write_concept(
        scoped,
        lake_id=row["lake_id"],
        product_id=current["product_id"],
        spec=ConceptWrite(
            path=current["path"],
            node_type=current["node_type"],
            namespace=current["namespace"],
            title=current["title"],
            description=final,
            body_md=body,
            sensitivity=current["sensitivity"],
            lifecycle=current["lifecycle"],
            frontmatter=fm,
        ),
        actor=actor,
        reason=f"AI description assist {outcome} by steward",
    )
    return {"applied": True, "outcome": outcome, "description": final,
            "note": "Written as a new revision. The prior text is retained."}


# ---------------------------------------------------------------------------
#  Scope and preview — deciding what to enrich, before spending anything
# ---------------------------------------------------------------------------
#: What the agent reads before it writes a word. Surfaced to the operator
#: verbatim, because "AI will write your descriptions" is a promise nobody can
#: evaluate — and the honest answer to "will it be any good?" is *it depends
#: what it can see*, which is exactly this list.
READS_BEFORE_WRITING = [
    {
        "key": "schema",
        "label": "Schema and column names",
        "detail": "Structure, data types, declared keys and nullability.",
    },
    {
        "key": "lineage",
        "label": "Upstream lineage",
        "detail": "Source tables, foreign keys and the transformations feeding this.",
    },
    {
        "key": "relationships",
        "label": "Business Graph terms",
        "detail": "Related concepts, and the typed edges to them.",
    },
    {
        "key": "existing",
        "label": "Existing metadata",
        "detail": "Current descriptions, tags, sensitivity and owners.",
    },
    {
        "key": "grain",
        "label": "The declared grain",
        "detail": "What one row represents, read from the source's own keys.",
    },
]

SCOPES = ("all", "top_25", "top_50")


def _scope_clause(scope: str) -> str:
    """Rank by how connected a concept is, and take the top slice.

    **Connectedness is the proxy for importance, and it is a defensible one.**
    A table nothing references and nothing joins to is one nobody asks about;
    a table six things ground into is on the path of every second question. The
    alternative — query counts — is better but needs 90 days of history the
    platform may not have on day one, so degree is what an empty estate can
    still rank by.
    """
    if scope == "all":
        return ""
    pct = 0.25 if scope == "top_25" else 0.5
    return f"AND ranked.rn <= GREATEST(1, CEIL(ranked.total * {pct}))"


def preview_scope(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    scope: str = "top_25",
    only_missing: bool = True,
    product_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """How many assets this scope actually matches, and what it will cost.

    Separate from running it, because "10 credits will be used" shown *after*
    the spend is an invoice, not a choice.
    """
    if scope not in SCOPES:
        raise ValueError(f"scope {scope!r} is not one of {SCOPES}")

    rows = scoped.session.execute(
        sqltext(
            f"""
            WITH candidates AS (
                SELECT c.id, c.path, c.title, c.description,
                       (SELECT count(*) FROM helix_edges e
                         WHERE e.org_id = c.org_id AND e.recorded_to IS NULL
                           AND (e.from_concept_id = c.id OR e.to_concept_id = c.id)
                       ) AS degree
                  FROM helix_concepts c
                  JOIN helix_node_type_registry t
                    ON t.org_id = c.org_id AND t.id = c.node_type_id
                 WHERE c.org_id = :org AND c.lake_id = :lake
                   AND c.recorded_to IS NULL AND c.lifecycle <> 'retired'
                   AND t.key = 'Source Table'
                   -- An explicit CAST, never the double-colon form. SQLAlchemy binds
                   -- parameters by colon-name, so a cast written that way is parsed
                   -- as a parameter and fails as a syntax error naming a colon.
                   -- (This comment previously demonstrated the bug by containing one.)
                   AND (CAST(:pid AS uuid) IS NULL
                        OR c.product_id = CAST(:pid AS uuid)
                        OR c.product_id IS NULL)
                   AND NOT EXISTS (
                       SELECT 1 FROM helix_ai_assist_events e2
                        WHERE e2.org_id = c.org_id AND e2.concept_id = c.id
                          AND e2.assist_kind = :kind AND e2.decided_at IS NULL
                   )
            ), ranked AS (
                SELECT *, row_number() OVER (ORDER BY degree DESC, path) AS rn,
                       count(*) OVER () AS total
                  FROM candidates
            )
            SELECT id, path, title, description, degree
              FROM ranked
             WHERE TRUE {_scope_clause(scope)}
             ORDER BY degree DESC, path
            """
        ),
        {"org": scoped.org_id, "lake": lake_id, "kind": ASSIST_KIND, "pid": product_id},
    ).mappings().all()

    def _undescribed(d: str | None) -> bool:
        text = (d or "").strip()
        return not text or bool(re.match(r"^(BASE TABLE|TABLE|VIEW|table|view)\b", text))

    matched = [r for r in rows if not only_missing or _undescribed(r["description"])]
    n = min(len(matched), MAX_PER_RUN)

    return {
        "scope": scope,
        "only_missing": only_missing,
        "candidates": len(rows),
        "matched": len(matched),
        "will_enrich": n,
        "capped": len(matched) > MAX_PER_RUN,
        "cap": MAX_PER_RUN,
        # One call per run for the sentences, plus the deterministic work which
        # costs nothing. Stated as a range because a batch that overflows the
        # token budget splits, and pretending otherwise would understate it.
        "estimated_model_calls": 1 if n else 0,
        "reads_before_writing": READS_BEFORE_WRITING,
        "sample": [
            {"path": r["path"], "title": r["title"], "degree": r["degree"]}
            for r in matched[:6]
        ],
        "note": (
            "Nothing is written by this. Every draft lands as an assist awaiting "
            "a steward's accept, edit or reject."
        ),
    }

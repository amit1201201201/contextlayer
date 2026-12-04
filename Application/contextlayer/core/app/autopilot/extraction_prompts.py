"""Typed extraction prompts — GraphRAG's discipline, Helix's covenant.

Microsoft GraphRAG's extraction prompts earn their reputation through four
mechanical choices, all adopted here:

* **Typed tuples, not prose.** The model emits delimited records with a
  declared type from a CLOSED list, so parsing is a split, never an
  interpretation.
* **The type list is a parameter.** GraphRAG passes `entity_types`; Helix
  passes the Type Registry's node types and the sanctioned edge verbs, so the
  model cannot invent a kind of thing the platform has no home for.
* **Continuation is explicit.** A model that ran out of room says MORE; the
  caller loops. Truncation is detectable instead of silent.
* **Nothing without evidence.** GraphRAG asks for source grounding; Helix
  hardens it to the OKF §5.1 shape — every record carries the passage id it
  came from and the EXACT sentence, quoted, so the claim is checkable against
  the document a steward can open.

What is deliberately NOT adopted: GraphRAG's pipeline writes its graph and
summarises communities autonomously. In Helix every record this prompt
produces is a PROPOSAL — parsed by `parse_typed_records`, landed in the
review queue as uncertified, applied by nobody but a person. The prompt says
so to the model because models follow framing.

This module is pure (no LLM call, no DB): the compile's document stage and
the authoring assists both consume it, and the parser is tested without a
model in the loop.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

#: GraphRAG-style delimiters. Chosen to survive markdown, prose commas and
#: quoted sentences — the three things extraction output is full of.
RECORD_DELIM = "##"
FIELD_DELIM = "<|>"
DONE_MARK = "<|DONE|>"
MORE_MARK = "<|MORE|>"

#: The record kinds a draft may declare. Closed, and mapped onto the node
#: types the review queue can actually hold.
RECORD_KINDS = ("entity", "glossary_term", "business_rule", "metric", "relationship")


def typed_extraction_prompt(
    *,
    node_types: list[str],
    edge_verbs: list[str],
    passages: list[dict[str, Any]],
) -> str:
    """Build the extraction prompt over passage dicts of {id, text}.

    The passage id in the output is the join key back to `helix_passages` —
    keyed, not positional, for the same reason OKF footnotes are: an agent
    rewriting a list misattributes silently the moment order changes.
    """
    types = ", ".join(RECORD_KINDS[:-1])
    verbs = ", ".join(sorted(edge_verbs))
    body = "\n\n".join(
        f"[passage {p['id']}]\n{str(p.get('text', '')).strip()}" for p in passages
    )

    return f"""You are extracting the governed meaning stated in hospital policy text.

Extract ONLY what the text states. No world knowledge, no inference beyond the
sentence, no completion of half-stated rules. A sentence the text does not
contain cannot be cited, and every record you emit MUST be citable.

Emit one record per line, fields separated by {FIELD_DELIM}, records separated
by {RECORD_DELIM} on its own line. Record shapes:

entity{FIELD_DELIM}<name>{FIELD_DELIM}<one-sentence definition from the text>{FIELD_DELIM}<passage id>{FIELD_DELIM}"<the exact sentence, quoted verbatim>"
glossary_term{FIELD_DELIM}<term>{FIELD_DELIM}<definition from the text>{FIELD_DELIM}<passage id>{FIELD_DELIM}"<exact sentence>"
business_rule{FIELD_DELIM}<short title>{FIELD_DELIM}<the obligation, in plain words>{FIELD_DELIM}<who it binds / authority if stated, else ->{FIELD_DELIM}<passage id>{FIELD_DELIM}"<exact sentence>"
metric{FIELD_DELIM}<name>{FIELD_DELIM}<what it measures, per the text>{FIELD_DELIM}<unit if stated, else ->{FIELD_DELIM}<passage id>{FIELD_DELIM}"<exact sentence>"
relationship{FIELD_DELIM}<from name>{FIELD_DELIM}<verb>{FIELD_DELIM}<to name>{FIELD_DELIM}<passage id>{FIELD_DELIM}"<exact sentence>"

Rules:
- Record kinds are EXACTLY: {types}, relationship. Anything else is discarded.
- A relationship's verb MUST be one of: {verbs}. If the text's verb fits none
  of them, do not emit the record — a verb the registry has not sanctioned has
  no home in the graph.
- The quoted sentence must appear VERBATIM in the named passage. Paraphrase in
  the definition field, never in the quote.
- If a passage states nothing extractable, emit nothing for it. An honest
  empty is kept; a guess is discarded at review and poisons trust in the rest.
- Everything you emit is a PROPOSAL a steward will accept or reject one by
  one. Nothing is applied automatically, so do not pad — fewer, well-cited
  records review faster than many speculative ones.

End with {DONE_MARK} if you extracted everything, or {MORE_MARK} if you ran
out of room and have more records.

Platform node types for context (do not invent others): {", ".join(sorted(node_types))}

Text:
{body}
"""


@dataclass
class TypedRecord:
    kind: str
    fields: list[str]
    passage_id: str
    quote: str

    def as_draft(self) -> dict[str, Any]:
        """The proposal shape the review queue consumes."""
        d: dict[str, Any] = {"kind": self.kind, "passage_id": self.passage_id,
                             "quote": self.quote}
        if self.kind == "relationship":
            d |= {"from": self.fields[0], "verb": self.fields[1],
                  "to": self.fields[2]}
        elif self.kind == "business_rule":
            d |= {"title": self.fields[0], "obligation": self.fields[1],
                  "authority": self.fields[2] if self.fields[2] != "-" else None}
        elif self.kind == "metric":
            d |= {"title": self.fields[0], "definition": self.fields[1],
                  "unit": self.fields[2] if self.fields[2] != "-" else None}
        else:
            d |= {"title": self.fields[0], "definition": self.fields[1]}
        return d


@dataclass
class ParseResult:
    records: list[TypedRecord] = field(default_factory=list)
    discarded: int = 0
    #: The model said it has more. The CALLER decides whether to loop; the
    #: parser only reports.
    truncated: bool = False


#: Arity per kind, excluding the trailing (passage id, quote) both carry.
_ARITY = {"entity": 2, "glossary_term": 2, "business_rule": 3, "metric": 3,
          "relationship": 3}


def parse_typed_records(raw: str, *, allowed_verbs: set[str] | None = None) -> ParseResult:
    """Deterministic parse. Malformed records are counted, never repaired.

    Repairing ("it probably meant…") is how a hallucinated rule gets a
    citation it never had. The discard count is surfaced so a model that
    cannot follow the format is *visible*, which is the review queue's first
    quality signal about it.
    """
    out = ParseResult()
    text = raw.strip()
    if MORE_MARK in text:
        out.truncated = True
    text = text.replace(DONE_MARK, "").replace(MORE_MARK, "")

    for chunk in text.split(RECORD_DELIM):
        line = chunk.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split(FIELD_DELIM)]
        kind = parts[0].lower() if parts else ""
        arity = _ARITY.get(kind)
        if arity is None or len(parts) != arity + 3:
            out.discarded += 1
            continue
        *fields, passage_id, quote = parts[1:]
        quote = quote.strip().strip('"').strip()
        if not quote or not passage_id:
            # A record without evidence is not a proposal, it is an assertion.
            out.discarded += 1
            continue
        if (kind == "relationship" and allowed_verbs is not None
                and fields[1] not in allowed_verbs):
            out.discarded += 1
            continue
        out.records.append(TypedRecord(
            kind=kind, fields=fields, passage_id=passage_id, quote=quote,
        ))
    return out

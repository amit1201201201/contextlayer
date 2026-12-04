"""What a column canonically IS — declared, never applied to the source.

The sources are read-only, so this stage cannot rewrite a customer's data and
does not try. It writes a *contract*: the canonical form of each column, the
deterministic transform and version that produces it, the context that transform
needs, and aligned exemplars that prove the transform on values actually seen.
Downstream SQL applies it; nothing here mutates anything upstream.

**The two things this refuses to guess.** Both come straight from the
`further_analysis.md` rule that ambiguity goes to review and never to a default:

* A **naive timestamp** — `timestamp without time zone` — has no zone, so
  canonicalising it to UTC requires knowing what zone the source wrote it in.
  Assuming UTC silently moves every value near a period boundary into the
  neighbouring period for anyone east of Greenwich — a defect that produces
  consistently wrong numbers rather than an error. It is declared `ambiguous`
  and opens a review item.
* A **money column whose currency cannot be resolved.** If a sibling column
  carries the currency the contract names it; if the name alone says `amount`
  and nothing says which currency, the column is `ambiguous`. Summing it would
  add two currencies together and return a number.

**What it deliberately does NOT refuse.** A numeric column with no money signal
gets `dimension = 'unknown'`, not a review item. Its canonical form (`decimal`)
is fully settled by the declared type; only the dimension is unknown, and
flooding the queue with every integer in the estate would train stewards to
clear the queue without reading it. Review is reserved for the cases where a
human answer is genuinely required before any correct canonicalisation exists.

**Why the parser is strict.** `canonical_form` is derived from the *declared
type*, so the exemplar parser only ever sees values of a type the source itself
guarantees — a `date` column hands back ISO dates. A fuzzy parser here would be
the very "silent semantic repair" standing rule 1 forbids; strictness means an
unparsed value is a real finding, recorded in `unparsed_rows`, not smoothed
over. Text columns are never given a date form, so `13/04/2026` is never
guessed at.
"""

from __future__ import annotations

import datetime as dt
import json
import unicodedata
import uuid
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

from ..connect.profiling import family_of

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: Bumping this invalidates every declaration it produced — that is the point of
#: recording it on the row. `transform_id` names the algorithm; the version names
#: this implementation of it.
TRANSFORM_ID = "helix.column_declaration"
TRANSFORM_VERSION = "1"

#: Nouns that name money on their own. A signal, never a verdict: it lands on
#: the row as `currency_evidence='column_name'`, which is exactly how strong the
#: evidence is, and the column still needs a currency from somewhere before it
#: is usable.
#:
#: **A DEFAULT LEXICON, not a domain model.** These are English money words, and
#: they decide a DATA TYPE — is this numeric column an amount — rather than
#: anything about an industry. A customer whose columns are named in another
#: language, or whose business calls money something else, overrides the whole
#: set through `helix_ontology_profiles.naming_conventions["money_tokens"]`; see
#: `_lexicon`. Nothing here is a use case, and nothing here is unchangeable.
_DEFAULT_MONEY_TOKENS = frozenset({
    "amount", "amt", "salary", "wage", "wages", "price", "cost", "fee",
    "charge", "deduction", "deductions", "tax", "bonus", "allowance",
    "contribution", "earning", "earnings", "premium",
})

#: Words that QUALIFY money without naming it. A qualifier only counts when it
#: stands alone as the whole column name, or accompanies a noun above — without
#: that distinction, any column merely modified by one of these opens a review
#: item asking which currency a count is denominated in.
#:
#: Overridable through the profile, for the same reason as the nouns.
_DEFAULT_MONEY_QUALIFIERS = frozenset({"gross", "net", "pay"})


def _lexicon(profile=None) -> tuple[frozenset, frozenset]:
    """The money vocabulary for this scope: the customer's, or the defaults.

    Declared as
    `naming_conventions = {"money_tokens": [...], "money_qualifiers": [...]}`.
    A profile that declares tokens REPLACES the defaults rather than adding to
    them — a customer who has stated their vocabulary should not silently
    inherit somebody else's.
    """
    conv = ((profile.naming_conventions if profile else None) or {})
    nouns = {str(t).lower() for t in (conv.get("money_tokens") or []) if str(t).strip()}
    quals = {str(t).lower() for t in (conv.get("money_qualifiers") or []) if str(t).strip()}
    return (
        frozenset(nouns) if nouns else _DEFAULT_MONEY_TOKENS,
        frozenset(quals) if quals else _DEFAULT_MONEY_QUALIFIERS,
    )


#: Back-compat aliases for callers and tests that read the defaults directly.
MONEY_TOKENS = _DEFAULT_MONEY_TOKENS
MONEY_QUALIFIERS = _DEFAULT_MONEY_QUALIFIERS

#: Tokens naming the currency itself. A sibling column with one of these is real
#: evidence: it says the currency varies per row and names where to read it.
CURRENCY_TOKENS = frozenset({"currency", "ccy", "curr"})

#: An identifier is never money, whatever it is called. `payslip_id` contains
#: `pay`; without this it would be declared a monetary column and opened as a
#: review item, and a queue full of obvious nonsense is a queue nobody reads.
IDENTIFIER_SUFFIXES = ("_id", "_no", "_num", "_code", "_ref", "_key", "_uuid")


def _tokens(name: str) -> set[str]:
    """Split a column name into comparable words.

    Token equality rather than substring containment, because substring is how
    `net_days` becomes money and `payment_date` becomes an amount.
    """
    out: list[str] = []
    word = ""
    for ch in (name or ""):
        if ch in "_- .":
            if word:
                out.append(word)
            word = ""
        elif ch.isupper() and word and not word[-1].isupper():
            out.append(word)
            word = ch
        else:
            word += ch
    if word:
        out.append(word)
    return {w.lower() for w in out if w}


def _is_identifier(name: str) -> bool:
    n = (name or "").lower()
    return n.endswith(IDENTIFIER_SUFFIXES) or n in {"id", "uuid", "key"}


@dataclass
class Declaration:
    """One column's contract. A pure function of the column and its siblings."""

    column_name: str
    family: str
    dimension: str
    canonical_form: str
    source_timezone: str | None = None
    canonical_timezone: str = "UTC"
    source_currency: str | None = None
    canonical_currency: str | None = None
    currency_evidence: str | None = None
    state: str = "declared"
    warnings: list[dict[str, Any]] = field(default_factory=list)
    #: Set only when `state == 'ambiguous'`: what a reviewer is being asked.
    question: str | None = None

    @property
    def needs_review(self) -> bool:
        return self.state == "ambiguous"


def classify(
    column_name: str,
    sql_type: str | None,
    *,
    sibling_names: list[str] | None = None,
    profile: Any = None,
) -> Declaration:
    """Declare one column, from its declared type and its table's other columns.

    No database, no model, no I/O — so the whole decision surface is testable
    directly, and `test_normalize_declarations.py` asserts against this rather
    than against a build.
    """
    family = family_of(sql_type)
    t = (sql_type or "").lower()
    siblings = [s for s in (sibling_names or []) if s and s != column_name]

    # ---- temporal ---------------------------------------------------------- #
    if family == "temporal":
        if "interval" in t:
            return Declaration(column_name, family, "duration", "identity")
        if "date" in t and "timestamp" not in t:
            # A calendar date carries no zone by design, so there is nothing to
            # convert and nothing to be ambiguous about. `canonical_timezone`
            # stays 'UTC' because the column is NOT NULL; the form says the
            # value is a date, and a date has no instant.
            return Declaration(column_name, family, "time_point", "iso8601_date")
        if "with time zone" in t or t.strip() in {"timestamptz", "timetz"}:
            return Declaration(
                column_name, family, "time_point", "iso8601_utc",
                source_timezone="offset-carried",
            )
        # Naive. This is the refusal.
        return Declaration(
            column_name, family, "time_point", "iso8601_utc",
            source_timezone=None, state="ambiguous",
            warnings=[{
                "code": "naive_timestamp",
                "message": (
                    "Declared without a time zone, so canonicalising to UTC "
                    "would assume one. No assumption was made."
                ),
                "evidence": {"declared_type": sql_type},
            }],
            question=(
                f"`{column_name}` is a timestamp with no time zone. Which zone "
                f"does this source write it in? Until that is answered its "
                f"instants cannot be compared with any other source's."
            ),
        )

    # ---- numeric ----------------------------------------------------------- #
    if family == "numeric":
        if _is_identifier(column_name):
            # A numeric key is a label that happens to be spelled with digits.
            # Averaging it is meaningless, so it is not given a dimension.
            return Declaration(column_name, family, "dimensionless", "decimal")

        money_nouns, money_qualifiers = _lexicon(profile)
        tokens = _tokens(column_name)
        money = (
            bool(tokens & money_nouns)
            or (bool(tokens) and tokens <= money_qualifiers)
            or "money" in t
        )
        if not money:
            # Settled form, unclaimed dimension. NOT a review item.
            return Declaration(column_name, family, "unknown", "decimal")

        sibling = next(
            (s for s in siblings if _tokens(s) & CURRENCY_TOKENS), None
        )
        if sibling is not None:
            return Declaration(
                column_name, family, "money", "decimal",
                currency_evidence="sibling_column",
                warnings=[{
                    "code": "currency_from_sibling",
                    "message": (
                        f"Currency is not fixed for this column; it is carried "
                        f"per row in `{sibling}`. Summing across rows without "
                        f"grouping by it adds different currencies together."
                    ),
                    "evidence": {"column": sibling},
                }],
            )

        return Declaration(
            column_name, family, "money", "decimal",
            currency_evidence="column_name", state="ambiguous",
            warnings=[{
                "code": "unresolved_currency",
                "message": (
                    "Reads as a monetary column by name, and nothing in the "
                    "table says which currency."
                ),
                "evidence": {"signal": "column_name"},
            }],
            question=(
                f"`{column_name}` looks monetary but no currency is declared "
                f"and no sibling column carries one. Which currency is it in — "
                f"or is it not money at all?"
            ),
        )

    # ---- the settled remainder --------------------------------------------- #
    if family == "boolean":
        return Declaration(column_name, family, "dimensionless", "boolean")
    if family == "text":
        return Declaration(column_name, family, "dimensionless", "nfc_text")
    # opaque / other: recorded so the column is accounted for, transformed by
    # nothing. `identity` is an honest canonical form, not a fallback.
    return Declaration(column_name, family, "dimensionless", "identity")


# --------------------------------------------------------------------------- #
#  Applying the declared form to exemplars
# --------------------------------------------------------------------------- #

_TRUE = {"true", "t", "yes", "y", "1", "on"}
_FALSE = {"false", "f", "no", "n", "0", "off"}


def apply_form(form: str, value: Any) -> str | None:
    """Canonicalise one value, or return None meaning *this did not parse*.

    None is a finding — it becomes `unparsed_rows` — never a silent pass-through.
    """
    if value is None:
        return None
    s = value if isinstance(value, str) else str(value)

    if form == "identity":
        return s
    if form == "nfc_text":
        return unicodedata.normalize("NFC", s)
    if form == "boolean":
        low = s.strip().lower()
        if low in _TRUE:
            return "true"
        if low in _FALSE:
            return "false"
        return None
    if form == "decimal":
        try:
            return str(Decimal(s.strip()))
        except (InvalidOperation, ValueError):
            return None
    if form == "iso8601_date":
        try:
            return dt.date.fromisoformat(s.strip()[:10]).isoformat()
        except ValueError:
            return None
    if form == "iso8601_utc":
        try:
            parsed = dt.datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            # The naive case reaches here only for a column already declared
            # ambiguous. Refusing rather than stamping UTC keeps the exemplar
            # honest with the declaration.
            return None
        return parsed.astimezone(dt.timezone.utc).isoformat()
    return None


def _scale(values: list[str]) -> int | None:
    """Decimal places actually observed. An observation, not a rounding policy."""
    seen = [len(v.split(".", 1)[1]) for v in values if "." in v]
    return max(seen) if seen else (0 if values else None)


# --------------------------------------------------------------------------- #
#  The stage
# --------------------------------------------------------------------------- #
def declare(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None,
    job_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Declare every column of every table in this product's source scope.

    Scope comes from `profile.build`, not from a second query: the normalizer
    must see exactly the estate the ontology engine proposes over, or it would
    declare contracts for columns nothing models and miss the ones it does.
    """
    from ..graph.ontology_engine import profile as profile_mod  # noqa: PLC0415

    prof = profile_mod.build(scoped, lake_id=lake_id, product_id=product_id)

    # THE CUSTOMER'S OWN MONEY VOCABULARY.
    #
    # `_lexicon` has always read `naming_conventions["money_tokens"]` and
    # `["money_qualifiers"]` off an ontology profile, and `classify` has always
    # accepted a `profile=` argument — and the one production call site below
    # never passed one. So `profile` was `None` on every real classification and
    # the shipped ENGLISH defaults were the only vocabulary that ever applied.
    #
    # That is the difference between a platform that adapts to a customer's
    # terms and one that documents adapting to them. A tenant whose ledger says
    # `bedrag` or `montant` had every money column classified as an ordinary
    # number, silently, with a module comment promising otherwise.
    #
    # NOTE the two different `profile` objects in this function. `profile_mod`
    # above is the ESTATE profile — tables, columns, passages. This is the
    # ONTOLOGY profile, a steward-authored row. They share a word and nothing
    # else, which is exactly how the wiring came to be missed.
    from ..ontology import active_profile  # noqa: PLC0415

    onto_profile = active_profile(scoped, lake_id=lake_id, product_id=product_id)

    # Columns a steward has already answered for, read ONCE up front.
    #
    # The `WHERE state <> 'confirmed'` on the upsert protects the row, but it
    # cannot protect the QUESTION: `_open_review` runs first, so without this a
    # rebuild re-opens the review item for a column whose currency a human has
    # already named — the answered question coming back is exactly how a review
    # queue teaches people to ignore it.
    confirmed = {
        (r.object_id, r.column_name)
        for r in scoped.session.execute(
            sqltext(
                "SELECT object_id, column_name FROM helix_column_normalizations "
                " WHERE org_id = :org AND lake_id = :lake "
                "   AND product_id IS NOT DISTINCT FROM :pid "
                "   AND state = 'confirmed'"
            ),
            {"org": scoped.org_id, "lake": lake_id, "pid": product_id},
        ).all()
    }

    counts = {
        "columns": 0, "declared": 0, "ambiguous": 0, "confirmed_kept": 0,
        "with_samples": 0, "money": 0, "unparsed": 0,
    }
    review_opened: list[str] = []

    for table in prof.tables:
        if table.id is None:
            continue
        conn_id = scoped.session.execute(
            sqltext(
                "SELECT connection_id FROM helix_discovered_objects "
                " WHERE org_id = :org AND id = :oid"
            ),
            {"org": scoped.org_id, "oid": table.id},
        ).scalar()
        if conn_id is None:
            continue

        sibling_names = [c.name for c in table.columns]
        samples = _samples_for(scoped, object_id=table.id)

        for col in table.columns:
            counts["columns"] += 1
            if (table.id, col.name) in confirmed:
                counts["confirmed_kept"] += 1
                continue

            d = classify(col.name, col.type, sibling_names=sibling_names,
                         profile=onto_profile)
            if d.dimension == "money":
                counts["money"] += 1

            raw = samples.get(col.name) or []
            canon = [apply_form(d.canonical_form, v) for v in raw]
            parsed = [c for c in canon if c is not None]
            counts["unparsed"] += len(raw) - len(parsed)
            if raw:
                counts["with_samples"] += 1
            if raw and len(parsed) < len(raw):
                d.warnings = [*d.warnings, {
                    "code": "unparsed_values",
                    "message": (
                        f"{len(raw) - len(parsed)} of {len(raw)} sampled "
                        f"value(s) did not parse as {d.canonical_form}."
                    ),
                    "evidence": {"form": d.canonical_form},
                }]

            review_id = None
            if d.needs_review:
                review_id = _open_review(
                    scoped, lake_id=lake_id, product_id=product_id,
                    object_name=table.name, declaration=d,
                )
                counts["ambiguous"] += 1
                review_opened.append(f"{table.name}.{col.name}")
            else:
                counts["declared"] += 1

            # The pre-check above skips confirmed columns, so a False here means
            # one was confirmed BETWEEN that read and this write. Counted the
            # same way: the human still wins.
            if not _upsert(
                scoped, lake_id=lake_id, product_id=product_id,
                connection_id=conn_id, object_id=table.id, declaration=d,
                review_item_id=review_id, job_id=job_id,
                raw_sample=raw, canonical_sample=canon,
                observed_scale=_scale(parsed) if d.canonical_form == "decimal" else None,
            ):
                counts["confirmed_kept"] += 1

    counts["implemented"] = True
    counts["transform"] = f"{TRANSFORM_ID}@{TRANSFORM_VERSION}"
    counts["review_opened"] = review_opened[:12]
    return counts


def _samples_for(scoped: "TenantSession", *, object_id: uuid.UUID) -> dict[str, list[Any]]:
    """Sampled values per column, when profiling has run. Often it has not.

    An empty result is not a failure: it means the declaration rests on the
    declared type alone, and `sample_rows = 0` on the row says exactly that
    rather than implying evidence that does not exist.
    """
    rows = scoped.session.execute(
        sqltext(
            "SELECT column_name, sample_values FROM helix_profile_samples "
            " WHERE org_id = :org AND object_id = :oid"
        ),
        {"org": scoped.org_id, "oid": object_id},
    ).all()
    out: dict[str, list[Any]] = {}
    for r in rows:
        vals = r.sample_values
        if isinstance(vals, str):
            try:
                vals = json.loads(vals)
            except ValueError:
                vals = None
        if isinstance(vals, list):
            out[r.column_name] = vals[:20]
    return out


def _open_review(
    scoped: "TenantSession", *, lake_id, product_id, object_name, declaration: Declaration
) -> uuid.UUID:
    """One open item per ambiguous column, found before it is created.

    SELECT-then-INSERT rather than `ON CONFLICT`: the dedupe index is PARTIAL
    (`WHERE state IN (...)`), and the id of the *existing* row is needed anyway
    to satisfy `ck_helix_column_normalizations_ambiguous`, which will not accept
    an ambiguous declaration that names no owner.
    """
    dedupe = f"normalization:{object_name}.{declaration.column_name}"
    existing = scoped.session.execute(
        sqltext(
            """
            SELECT id FROM helix_review_queue_items
             WHERE org_id = :org AND lake_id = :lake
               AND product_id IS NOT DISTINCT FROM :pid
               AND dedupe_key = :dk
               AND state IN ('open','claimed','parked')
             LIMIT 1
            """
        ),
        {"org": scoped.org_id, "lake": lake_id, "pid": product_id, "dk": dedupe},
    ).scalar()
    if existing:
        return existing

    new_id = uuid.uuid4()
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_review_queue_items
              (id, org_id, lake_id, product_id, kind, dedupe_key, subject_kind,
               title, summary, origin_signal, channel, evidence_refs,
               confidence, state, data_class)
            VALUES (:id, :org, :lake, :pid, 'normalization', :dk, 'column',
                    :title, :summary, 'normalization', 'context_edit',
                    CAST(:ev AS jsonb), NULL, 'open', 'operational_metadata')
            """
        ),
        {
            "id": new_id, "org": scoped.org_id, "lake": lake_id, "pid": product_id,
            "dk": dedupe,
            "title": f"{object_name}.{declaration.column_name}: {declaration.warnings[0]['code']}",
            "summary": declaration.question,
            "ev": json.dumps({
                "object": object_name,
                "column": declaration.column_name,
                "warnings": declaration.warnings,
            }),
        },
    )
    return new_id


def _upsert(
    scoped: "TenantSession", *, lake_id, product_id, connection_id, object_id,
    declaration: Declaration, review_item_id, job_id,
    raw_sample: list[Any], canonical_sample: list[Any], observed_scale: int | None,
) -> bool:
    """Write the declaration. Returns False when a confirmed row was left alone.

    **A steward's answer outranks a rebuild.** `WHERE state <> 'confirmed'` on
    the DO UPDATE is the whole of standing rule 2 for this table: once a human
    has said which zone or which currency, the next build must not quietly
    revert it to `ambiguous` and re-ask.
    """
    params = {
        "org": scoped.org_id, "lake": lake_id, "pid": product_id,
        "conn": connection_id, "oid": object_id, "col": declaration.column_name,
        "family": declaration.family, "dim": declaration.dimension,
        "form": declaration.canonical_form,
        "stz": declaration.source_timezone, "ctz": declaration.canonical_timezone,
        "scur": declaration.source_currency, "ccur": declaration.canonical_currency,
        "cev": declaration.currency_evidence,
        "scale": observed_scale,
        "raw": json.dumps(raw_sample, default=str) if raw_sample else None,
        "canon": json.dumps(canonical_sample, default=str) if raw_sample else None,
        "n": len(raw_sample),
        "parsed": len([c for c in canonical_sample if c is not None]),
        "unparsed": len([c for c in canonical_sample if c is None]),
        "tid": TRANSFORM_ID, "tver": TRANSFORM_VERSION,
        "warn": json.dumps(declaration.warnings),
        "state": declaration.state, "rev": review_item_id, "job": job_id,
        # `content` only when real values are stored. A declaration with no
        # sample holds names and types, and classifying it as content would
        # bar it from surfaces that are right to refuse customer values.
        "dc": "content" if raw_sample else "operational_metadata",
    }
    written = scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_column_normalizations
              (org_id, lake_id, product_id, connection_id, object_id, column_name,
               family, dimension, canonical_form, source_timezone,
               canonical_timezone, source_currency, canonical_currency,
               currency_evidence, observed_scale, raw_sample, canonical_sample,
               sample_rows, parsed_rows, unparsed_rows, transform_id,
               transform_version, warnings, state, review_item_id, job_id,
               data_class)
            VALUES
              (:org, :lake, :pid, :conn, :oid, :col, :family, :dim, :form, :stz,
               :ctz, :scur, :ccur, :cev, :scale, CAST(:raw AS jsonb),
               CAST(:canon AS jsonb), :n, :parsed, :unparsed, :tid, :tver,
               CAST(:warn AS jsonb), :state, :rev, :job, :dc)
            ON CONFLICT (org_id, connection_id, object_id, column_name, product_id)
            DO UPDATE SET
               family = EXCLUDED.family, dimension = EXCLUDED.dimension,
               canonical_form = EXCLUDED.canonical_form,
               source_timezone = EXCLUDED.source_timezone,
               canonical_timezone = EXCLUDED.canonical_timezone,
               source_currency = EXCLUDED.source_currency,
               canonical_currency = EXCLUDED.canonical_currency,
               currency_evidence = EXCLUDED.currency_evidence,
               observed_scale = EXCLUDED.observed_scale,
               raw_sample = EXCLUDED.raw_sample,
               canonical_sample = EXCLUDED.canonical_sample,
               sample_rows = EXCLUDED.sample_rows,
               parsed_rows = EXCLUDED.parsed_rows,
               unparsed_rows = EXCLUDED.unparsed_rows,
               transform_id = EXCLUDED.transform_id,
               transform_version = EXCLUDED.transform_version,
               warnings = EXCLUDED.warnings, state = EXCLUDED.state,
               review_item_id = EXCLUDED.review_item_id,
               job_id = EXCLUDED.job_id, data_class = EXCLUDED.data_class,
               updated_at = now()
             WHERE helix_column_normalizations.state <> 'confirmed'
            RETURNING id
            """
        ),
        params,
    ).first()
    return written is not None

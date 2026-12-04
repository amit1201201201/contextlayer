"""OKF v0.2 trust families — the four questions, made first-class.

    1. What was this created from, and how was it verified?  (provenance)
    2. How much should I trust it?                           (trust)
    3. Is it still true?                                     (freshness)
    4. Is it the current version?                            (lifecycle)

A consumer decides how much to rely on an answer from exactly these fields, so
three design choices here are load-bearing:

**Signals are recorded; a score is not.** The spec is explicit that a stored
credibility score is *"subjective, unportable across consumers, and goes
stale"*. So ``usage_count``, ``author`` and ``last_modified`` are kept raw and
credibility is inferred at read time by whoever is reading. In particular
``usage_count`` reads as **liveness and trend, never as a ranking key** — a
scheduled query's executions and a human's deliberate dashboard views do not
carry equal weight, and sorting by the number silently prefers automation over
judgement.

**The trust tier is DERIVED, never stored.** A stored tier is a second copy of
the evidence that can drift from it; a derived one cannot. This is the one place
the spec's design beats what Helix had, and it is adopted wholesale.

**Attribution is keyed, not positional.** ``[^ga4-schema]`` resolves through the
matching ``sources[].id``, never by counting footnotes — because *"agents
constantly rewrite these documents: a positional index misattributes silently
the moment the list is reordered."*
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Iterable

# --------------------------------------------------------------------------- #
#  §7 · The actor convention
# --------------------------------------------------------------------------- #
#: The `human:` prefix is LOAD-BEARING: trust classification keys off it, so a
#: producer MUST use it for hand-authored or human-confirmed content. An agent
#: that writes a bare name instead silently demotes its own content.
HUMAN_PREFIX = "human:"
PROCESS_PREFIX = "process:"


@dataclass(frozen=True)
class Actor:
    """``<producer>/<version>`` · ``human:<id>`` · ``process:<id>``."""

    raw: str

    @property
    def is_human(self) -> bool:
        return self.raw.startswith(HUMAN_PREFIX)

    @property
    def is_process(self) -> bool:
        return self.raw.startswith(PROCESS_PREFIX)

    @property
    def is_agent(self) -> bool:
        return not self.is_human and not self.is_process and "/" in self.raw

    @property
    def identity(self) -> str:
        for p in (HUMAN_PREFIX, PROCESS_PREFIX):
            if self.raw.startswith(p):
                return self.raw[len(p):]
        return self.raw

    def __str__(self) -> str:  # pragma: no cover - trivial
        return self.raw


def helix_autopilot_actor(model_snapshot: str) -> str:
    """The Autopilot's own actor string: ``helix_autopilot/<model>``."""
    return f"helix_autopilot/{model_snapshot}"


def human_actor(user_ref: str) -> str:
    return f"{HUMAN_PREFIX}{user_ref}"


def process_actor(name: str) -> str:
    return f"{PROCESS_PREFIX}{name}"


# --------------------------------------------------------------------------- #
#  §5.2 · verified, and §5.3 · derived tiers
# --------------------------------------------------------------------------- #
TIER_UNVERIFIED = "unverified"
TIER_MACHINE = "machine-confirmed"
TIER_HUMAN = "human-reviewed"


def normalise_verified(value: Any) -> list[dict[str, Any]]:
    """``verified`` is a **list** — and a bare mapping MUST read as one element.

    That is a normative consumer requirement, not a convenience: a producer
    writing ``verified: {by: ..., at: ...}`` is conformant, and a reader that
    treats it as "not a list, therefore absent" silently downgrades verified
    content to unverified.
    """
    if value is None:
        return []
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return [v for v in value if isinstance(v, dict)]
    return []


def trust_tier(frontmatter: dict[str, Any]) -> str:
    """Derive the tier. **Never store the result.**

    * no ``verified`` ⇒ unverified
    * ``verified`` by non-``human:`` actors only ⇒ machine-confirmed
    * ``verified`` by any ``human:`` actor ⇒ human-reviewed

    Adding a human verifier promotes a concept with no other change — which is
    the property that makes the ladder cheap to climb.
    """
    entries = normalise_verified(frontmatter.get("verified"))
    if not entries:
        return TIER_UNVERIFIED
    for e in entries:
        by = str(e.get("by") or "")
        if by.startswith(HUMAN_PREFIX):
            return TIER_HUMAN
    return TIER_MACHINE


def last_verified_at(frontmatter: dict[str, Any]) -> datetime | None:
    """*"How recently verified"* is the **latest** ``at``, across all entries.

    Independent of ``generated.at``: content can change without
    re-confirmation, and facts can be re-confirmed without regeneration.
    """
    stamps: list[datetime] = []
    for e in normalise_verified(frontmatter.get("verified")):
        parsed = _parse_dt(e.get("at"))
        if parsed:
            stamps.append(parsed)
    return max(stamps) if stamps else None


def is_consumable(frontmatter: dict[str, Any]) -> bool:
    """**Tiers are advisory signals, not access control.**

    A concept with no trust frontmatter at all is still consumable and MUST NOT
    be rejected. It is returned *tagged*, not withheld — withholding it would
    make the trust layer a silent availability regression.
    """
    return True


# --------------------------------------------------------------------------- #
#  §5.4 · status  ·  §5.5 · stale_after
# --------------------------------------------------------------------------- #
STATUS_DRAFT = "draft"
STATUS_STABLE = "stable"
STATUS_DEPRECATED = "deprecated"

#: Helix's own vocabulary maps onto OKF's, and OKF's WINS. Divergence costs
#: interoperability for nothing.
LIFECYCLE_TO_OKF = {"draft": STATUS_DRAFT, "active": STATUS_STABLE, "retired": STATUS_DEPRECATED}
OKF_TO_LIFECYCLE = {v: k for k, v in LIFECYCLE_TO_OKF.items()}


def okf_status(frontmatter: dict[str, Any]) -> str:
    """**Absent means stable.** Not "unknown", not "draft"."""
    value = frontmatter.get("status")
    if value in (STATUS_DRAFT, STATUS_STABLE, STATUS_DEPRECATED):
        return str(value)
    return STATUS_STABLE


def stale_after(frontmatter: dict[str, Any]) -> date | None:
    """An **absolute date, not a TTL**.

    *"So the staleness decision is a plain date comparison with no reference to
    when the concept was read."* A TTL requires knowing the read time and the
    write time; a date requires neither.
    """
    parsed = _parse_dt(frontmatter.get("stale_after"))
    return parsed.date() if parsed else None


def is_stale(frontmatter: dict[str, Any], *, on: date | None = None) -> bool:
    limit = stale_after(frontmatter)
    if limit is None:
        return False
    return (on or date.today()) >= limit


def goes_stale_within(frontmatter: dict[str, Any], days: int, *, on: date | None = None) -> bool:
    """The sweep raises a queue item **ahead of** the date, not after it.

    Flagging on the day something goes stale means every flagged concept is
    already serving stale answers. Flagging early is the only version of this
    feature that prevents anything.
    """
    limit = stale_after(frontmatter)
    if limit is None:
        return False
    today = on or date.today()
    return today < limit <= date.fromordinal(today.toordinal() + days)


# --------------------------------------------------------------------------- #
#  §5.1 · sources, and per-claim attribution
# --------------------------------------------------------------------------- #
#: `[^label]` where label IS a sources[].id. The label is the JOIN KEY.
FOOTNOTE_RE = re.compile(r"\[\^([A-Za-z0-9_.\-]+)\]")


@dataclass
class Source:
    """One ``sources[]`` entry."""

    resource: str
    id: str | None = None
    title: str | None = None
    author: str | None = None
    usage_count: int | None = None
    last_modified: datetime | None = None
    usage_window: dict[str, Any] | None = None

    @property
    def is_scope_descriptor(self) -> bool:
        """``resource`` may be a followable artifact **or a scope descriptor**.

        *"All queries in BigQuery project X"* is a legitimate source that cannot
        be fetched. A reader that assumes every resource is a URL chokes on it,
        which is why this is a property rather than an assumption.
        """
        return not re.match(r"^([a-z][a-z0-9+.\-]*://|/)", self.resource)

    def liveness(self) -> dict[str, Any]:
        """Read ``usage_count`` as liveness and trend — **never as a score**."""
        return {
            "usage_count": self.usage_count,
            "window": self.usage_window,
            "last_modified": self.last_modified.isoformat() if self.last_modified else None,
            "note": (
                "Signals only. Credibility is inferred by the consumer at read "
                "time; a stored score would be unportable and go stale."
            ),
        }


def parse_sources(frontmatter: dict[str, Any]) -> list[Source]:
    out: list[Source] = []
    entries = frontmatter.get("sources") or []
    if isinstance(entries, dict):
        entries = [entries]
    default_window = frontmatter.get("usage_window")

    for e in entries:
        if not isinstance(e, dict):
            continue
        resource = e.get("resource")
        if not resource:
            # `resource` is REQUIRED. An entry without one cannot be resolved
            # or followed, so it is dropped rather than kept as a phantom
            # citation that renders as a broken link.
            continue
        out.append(
            Source(
                resource=str(resource),
                id=e.get("id"),
                title=e.get("title"),
                author=e.get("author"),
                usage_count=e.get("usage_count"),
                last_modified=_parse_dt(e.get("last_modified")),
                # An entry may override the concept-level window.
                usage_window=e.get("usage_window") or default_window,
            )
        )
    return out


def attribute_claims(body_md: str, sources: Iterable[Source]) -> list[dict[str, Any]]:
    """Resolve per-claim footnotes to their sources, **by id**.

    Returns one record per footnoted claim, so a Gateway citation can point at
    *the sentence* it supports rather than at the whole document.

    The test that matters is ``test_survives_reorder``: shuffling the
    ``sources`` list must not change any attribution. A positional
    implementation passes every other test and fails that one — silently, in
    production, the first time an agent rewrites the frontmatter.
    """
    by_id = {s.id: s for s in sources if s.id}
    claims: list[dict[str, Any]] = []

    for raw_sentence in re.split(r"(?<=[.!?])\s+", body_md or ""):
        labels = FOOTNOTE_RE.findall(raw_sentence)
        if not labels:
            continue
        sentence = FOOTNOTE_RE.sub("", raw_sentence).strip()
        for label in labels:
            src = by_id.get(label)
            claims.append(
                {
                    "claim": sentence,
                    "source_key": label,
                    "resolved": src is not None,
                    "resource": src.resource if src else None,
                    "title": src.title if src else None,
                    # An unresolved label is reported, not dropped: a citation
                    # pointing at nothing is a defect worth surfacing, and
                    # silently discarding it makes the answer look better
                    # attributed than it is.
                    "note": None if src else "no sources[] entry with this id",
                }
            )
    return claims


# --------------------------------------------------------------------------- #
#  §5.2 · generated
# --------------------------------------------------------------------------- #
def generated(frontmatter: dict[str, Any]) -> dict[str, Any]:
    """``generated: {by, at}`` — who wrote the *current content*.

    ``at`` marks the last **meaningful** change, which is what distinguishes a
    recent typo fix from a fact that was re-derived.

    Falls back to v0.1's bare ``timestamp`` so prototype-era content keeps
    working — permissive conformance applies to versions as well as fields.
    """
    g = frontmatter.get("generated")
    if isinstance(g, dict) and g.get("by"):
        return {"by": str(g["by"]), "at": _parse_dt(g.get("at"))}
    legacy = frontmatter.get("timestamp")
    if legacy:
        return {"by": None, "at": _parse_dt(legacy), "legacy": True}
    return {"by": None, "at": None}


def summarise(frontmatter: dict[str, Any], body_md: str = "") -> dict[str, Any]:
    """Everything a consumer needs to decide how far to rely on this.

    Returned on every retrieval, so the decision is the reader's rather than
    ours.
    """
    sources = parse_sources(frontmatter)
    return {
        "tier": trust_tier(frontmatter),
        "verified": normalise_verified(frontmatter.get("verified")),
        "last_verified_at": (lv.isoformat() if (lv := last_verified_at(frontmatter)) else None),
        "generated": {
            k: (v.isoformat() if isinstance(v, datetime) else v)
            for k, v in generated(frontmatter).items()
        },
        "status": okf_status(frontmatter),
        "stale_after": (sa.isoformat() if (sa := stale_after(frontmatter)) else None),
        "is_stale": is_stale(frontmatter),
        "sources": [
            {
                "id": s.id, "resource": s.resource, "title": s.title,
                "author": s.author, "scope_descriptor": s.is_scope_descriptor,
                **s.liveness(),
            }
            for s in sources
        ],
        "claims": attribute_claims(body_md, sources),
        # Advisory only. An unverified concept is served, tagged.
        "consumable": is_consumable(frontmatter),
    }


def _parse_dt(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    s = str(value).strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            parsed = datetime.strptime(s.replace("Z", "+0000"), fmt)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    try:
        parsed = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        return None

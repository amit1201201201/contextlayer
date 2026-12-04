"""
Bundle conformance and health — is this bundle legal, and is it any good?

Two questions that must never be confused, and the reason this module exists as
one file with two functions rather than one combined score.

**Conformance** is the three rules of SPEC §11 and nothing else: every
non-reserved `.md` parses as frontmatter, every block carries a non-empty
`type`, and reserved files follow their structure. A bundle either satisfies
them or it does not.

**Health** is everything the spec explicitly says a consumer MUST NOT reject a
bundle for — broken links, missing descriptions, unknown types, stale content,
orphans. These are real problems worth surfacing to a steward. They are not
conformance failures, and reporting them as such would make us the consumer the
spec warns about.

Getting that split wrong is the standard mistake. A validator that refuses a
bundle over a broken link has decided that not-yet-written knowledge is
malformed knowledge, and §6.1 says the opposite in as many words: *"a link whose
target does not exist in the bundle is not malformed; it may simply represent
not-yet-written knowledge."*

The health signal set is adapted from the **okf-mcp-server** project's
`okf_health_report` (MIT), whose choice of signals is better than the one I
would have picked: it separates *stale* (past its own `stale_after`) from
*aging* (untouched for a year) from *undated* (no `generated.at` at all), and
those are three different conversations with three different owners.

The integrity checks — broken links, orphans, backlink derivation — follow
**okf-schema** (MIT), which treats a bundle as a graph rather than a folder.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

from . import trust
from .reader import Bundle, OKFConcept, is_reserved

#: The version these rules are written against. Reported on every result, so a
#: bundle declaring a newer `okf_version` is checked with an explicit statement
#: of what it was checked against rather than silently.
CHECKED_VERSION = "0.2"

#: Untouched for this long and it is worth a look. Distinct from `stale_after`,
#: which is the author's own declared expiry — aging is OUR heuristic about a
#: document nobody has revisited, and conflating them would override an author
#: who deliberately said "this does not expire".
AGING_DAYS = 365

#: Markdown links, excluding images. Group 1 is the target.
_LINK = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)")

#: A fenced code block. Links inside one are examples, not assertions, and
#: counting them as broken produces a health report full of things that were
#: never meant to resolve.
_FENCE = re.compile(r"```.*?```", re.S)


@dataclass
class Finding:
    """One thing worth saying about a bundle."""

    code: str
    concept: str
    message: str
    detail: str = ""

    def as_dict(self) -> dict[str, str]:
        return {"code": self.code, "concept": self.concept,
                "message": self.message, "detail": self.detail}


@dataclass
class ConformanceReport:
    """The §11 verdict, and everything the spec forbids rejecting for."""

    checked_version: str = CHECKED_VERSION
    declared_version: str | None = None
    concepts: int = 0
    #: A bundle with errors is NOT conformant. There are only three ways in.
    errors: list[Finding] = field(default_factory=list)
    #: Soft guidance. A bundle with warnings is still conformant, and §11
    #: explicitly forbids rejecting it for any of them.
    warnings: list[Finding] = field(default_factory=list)

    @property
    def conformant(self) -> bool:
        return not self.errors

    def as_dict(self) -> dict[str, Any]:
        return {
            "conformant": self.conformant,
            "checked_version": self.checked_version,
            "declared_version": self.declared_version,
            "concepts": self.concepts,
            "errors": [e.as_dict() for e in self.errors],
            "warnings": [w.as_dict() for w in self.warnings],
            "note": (
                "Errors are the three conformance rules of SPEC §11. Warnings "
                "are soft guidance the spec says consumers MUST tolerate — a "
                "bundle with warnings is still conformant."
            ),
        }


@dataclass
class HealthReport:
    """What a steward should look at, none of which is a conformance failure."""

    as_of: date
    concepts: int = 0
    stale: list[Finding] = field(default_factory=list)
    aging: list[Finding] = field(default_factory=list)
    undated: list[Finding] = field(default_factory=list)
    unverified: list[Finding] = field(default_factory=list)
    deprecated: list[Finding] = field(default_factory=list)
    broken_links: list[Finding] = field(default_factory=list)
    orphans: list[Finding] = field(default_factory=list)
    missing_descriptions: list[Finding] = field(default_factory=list)
    untyped: list[Finding] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        buckets = {
            "stale": self.stale, "aging": self.aging, "undated": self.undated,
            "unverified": self.unverified, "deprecated": self.deprecated,
            "broken_links": self.broken_links, "orphans": self.orphans,
            "missing_descriptions": self.missing_descriptions,
            "untyped": self.untyped,
        }
        return {
            "as_of": self.as_of.isoformat(),
            "concepts": self.concepts,
            "counts": {k: len(v) for k, v in buckets.items()},
            **{k: [f.as_dict() for f in v] for k, v in buckets.items()},
            "note": (
                "None of these is a conformance failure. The spec requires a "
                "consumer to tolerate every one of them; a steward may still "
                "want to fix them."
            ),
        }


# ---------------------------------------------------------------------------
#  Conformance — SPEC §11, and only §11
# ---------------------------------------------------------------------------
def check_conformance(bundle: Bundle) -> ConformanceReport:
    """The three rules. Anything else is a warning, by the spec's own wording."""
    report = ConformanceReport(
        declared_version=bundle.okf_version,
        concepts=len(bundle.concepts),
    )

    for concept in bundle.concepts:
        fm = concept.frontmatter or {}

        # §11.1 — a parseable frontmatter block. Our reader records a warning
        # rather than raising, so an unparseable block arrives here as a
        # concept with no frontmatter and a warning attached.
        if not isinstance(fm, dict) or (not fm and concept.warnings):
            report.errors.append(Finding(
                "frontmatter_unparseable", concept.path,
                "The YAML frontmatter block could not be parsed.",
                "; ".join(concept.warnings or [])))
            continue

        # §11.2 — a non-empty `type`.
        declared = fm.get("type")
        if not declared or not str(declared).strip():
            report.errors.append(Finding(
                "type_missing", concept.path,
                "Frontmatter has no non-empty `type`.",
                "`type` is the only always-required key. A concept carrying "
                "just `type` is fully conformant."))

    # §11.3 — reserved files. An index.md carrying frontmatter is a structural
    # violation EXCEPT at the bundle root, where §12 permits `okf_version`.
    #
    # `bundle.indexes` maps a directory to the index's RAW TEXT, not to parsed
    # frontmatter. Treating a non-empty value as "has frontmatter" reports every
    # index file in every bundle — which is how this check first flagged all
    # four of Google's own reference bundles as non-conformant against Google's
    # own spec. A validator whose first act is to fail the reference
    # implementation is wrong about the spec, not the other way round.
    for directory, text in (bundle.indexes or {}).items():
        keys = _index_frontmatter_keys(text)
        if keys is None:
            continue  # no frontmatter block at all, which is the normal case
        if directory in ("", ".") and keys <= {"okf_version"}:
            continue  # §12's single exception, at the bundle root only
        where = f"{directory}/index.md" if directory else "index.md"
        report.errors.append(Finding(
            "index_frontmatter", where,
            f"index.md carries frontmatter ({', '.join(sorted(keys)) or 'empty'}).",
            "Index files contain no frontmatter, with one exception: a "
            "bundle-root index.md MAY carry `okf_version` (§8, §12)."))

    if bundle.okf_version and bundle.okf_version != CHECKED_VERSION:
        # Not an error. §12 says a consumer that does not understand the
        # declared version SHOULD attempt best-effort consumption rather than
        # refusing — so this is stated and then ignored.
        report.warnings.append(Finding(
            "version_mismatch", "index.md",
            f"Bundle declares OKF {bundle.okf_version}; checked against "
            f"{CHECKED_VERSION}.",
            "Checked best-effort. §12 requires attempting consumption rather "
            "than refusing an unfamiliar version."))

    return report


# ---------------------------------------------------------------------------
#  Health — everything §11 forbids rejecting for
# ---------------------------------------------------------------------------
def health(bundle: Bundle, *, as_of: date | None = None) -> HealthReport:
    """What a steward should look at.

    ``as_of`` lets a caller ask "what will be stale on the first of next
    month?" — which is the question that makes a staleness report actionable
    rather than merely descriptive.
    """
    today = as_of or datetime.now(UTC).date()
    report = HealthReport(as_of=today, concepts=len(bundle.concepts))

    known_paths = {_norm(c.path) for c in bundle.concepts}
    linked_to: set[str] = set()

    for concept in bundle.concepts:
        fm = concept.frontmatter or {}
        path = concept.path

        if not fm.get("type"):
            report.untyped.append(Finding(
                "untyped", path, "No `type`.",
                "Also a conformance error — listed here so one report shows "
                "everything a steward must fix."))

        if not str(fm.get("description") or "").strip():
            report.missing_descriptions.append(Finding(
                "missing_description", path, "No `description`.",
                "Index generators, search snippets and previews all read it, "
                "so a concept without one is harder to find than to read."))

        if trust.okf_status(fm) == "deprecated":
            report.deprecated.append(Finding(
                "deprecated", path, "Marked deprecated.",
                "Kept for links and history; no longer current."))

        expiry = trust.stale_after(fm)
        if expiry and today >= expiry:
            report.stale.append(Finding(
                "stale", path, f"Past its stale_after ({expiry.isoformat()}).",
                "The author declared this expiry; it is not our heuristic."))

        gen_at = _generated_at(fm)
        if gen_at is None:
            report.undated.append(Finding(
                "undated", path, "No `generated.at`.",
                "Nothing can be said about whether this is current."))
        elif (today - gen_at.date()).days > AGING_DAYS and not expiry:
            # Only when the author declared NO expiry. Someone who wrote
            # `stale_after` has already told us when this goes off, and
            # second-guessing that with our own heuristic overrides them.
            report.aging.append(Finding(
                "aging", path,
                f"Not updated since {gen_at.date().isoformat()}.",
                f"Over {AGING_DAYS} days, and no stale_after was declared."))

        if trust.trust_tier(fm) == "unverified":
            report.unverified.append(Finding(
                "unverified", path, "Nobody has confirmed this.",
                "Advisory only — an unverified concept is returned tagged, "
                "never withheld."))

        for target in _links(concept):
            resolved = _norm(_resolve(path, target))
            if _external(target):
                continue
            linked_to.add(resolved)
            if resolved not in known_paths:
                report.broken_links.append(Finding(
                    "broken_link", path, f"Links to {target!r}, which is absent.",
                    "Not malformed — it may be knowledge nobody has written "
                    "yet. Worth a look, never a rejection."))

    for concept in bundle.concepts:
        if _norm(concept.path) not in linked_to and len(bundle.concepts) > 1:
            report.orphans.append(Finding(
                "orphan", concept.path, "Nothing links to this concept.",
                "Reachable by search and by its index entry, but not part of "
                "the graph — so a reader walking relationships never finds it."))

    return report


# ---------------------------------------------------------------------------
#  The link graph — backlinks, derived rather than stored
# ---------------------------------------------------------------------------
def link_graph(bundle: Bundle) -> dict[str, dict[str, list[str]]]:
    """`path -> {links, backlinks}`, derived from the bodies.

    Derived on read rather than stored in frontmatter. A stored `backlinks`
    field is a denormalisation that goes wrong the moment one document is
    edited without re-running the tool that maintains it — and the body is
    always the truth, because that is where a human wrote the link.
    """
    out: dict[str, dict[str, list[str]]] = {
        _norm(c.path): {"links": [], "backlinks": []} for c in bundle.concepts
    }
    for concept in bundle.concepts:
        src = _norm(concept.path)
        for target in _links(concept):
            if _external(target):
                continue
            dst = _norm(_resolve(concept.path, target))
            if dst not in out[src]["links"]:
                out[src]["links"].append(dst)
            if dst in out and src not in out[dst]["backlinks"]:
                out[dst]["backlinks"].append(src)
    return out


# ---------------------------------------------------------------------------
def _links(concept: OKFConcept) -> list[str]:
    """Every markdown link in the body, excluding fenced code.

    Links inside a fence are examples — a `# Examples` section showing how to
    write a link is not asserting that link exists, and counting it produces a
    health report nobody trusts.
    """
    body = _FENCE.sub("", concept.body or "")
    return [m.group(1) for m in _LINK.finditer(body)]


def _external(target: str) -> bool:
    return bool(re.match(r"^[a-z][a-z0-9+.-]*:", target, re.I)) or target.startswith("#")


def _resolve(from_path: str, target: str) -> str:
    """A link target, as a bundle-relative path (§6.1)."""
    target = target.split("#", 1)[0]
    if target.startswith("/"):
        return target.lstrip("/")
    base = from_path.rsplit("/", 1)[0] if "/" in from_path else ""
    parts = [p for p in (base.split("/") if base else []) if p]
    for segment in target.split("/"):
        if segment in ("", "."):
            continue
        if segment == "..":
            if parts:
                parts.pop()
        else:
            parts.append(segment)
    return "/".join(parts)


def _norm(path: str) -> str:
    """Compare paths without being defeated by a leading `./` or a trailing `/`."""
    p = str(path).replace("\\", "/").lstrip("./").rstrip("/")
    # A link to a directory means its index, which is how §8 progressive
    # disclosure is written — `[Subdirectory](subdir/)`.
    return p if p.endswith(".md") else (f"{p}/index.md" if p else p)


def _index_frontmatter_keys(text: str) -> set[str] | None:
    """The keys in an index.md's frontmatter, or None when it has none.

    None and `set()` mean different things: no block at all is the normal,
    conformant case, while an empty block is a (harmless but real) structural
    oddity worth reporting. Collapsing them would hide the second.
    """
    import yaml  # noqa: PLC0415

    if not text or not text.lstrip().startswith("---"):
        return None
    body = text.lstrip()
    end = body.find("\n---", 3)
    if end == -1:
        return None  # an opening fence with no close is not a frontmatter block
    try:
        parsed = yaml.safe_load(body[3:end]) or {}
    except yaml.YAMLError:
        return set()
    return set(parsed) if isinstance(parsed, dict) else set()


def _generated_at(fm: dict[str, Any]) -> datetime | None:
    gen = fm.get("generated")
    if not isinstance(gen, dict):
        return None
    return trust._parse_dt(gen.get("at"))

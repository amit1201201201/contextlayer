"""OKF v0.2 reader — **permissive by specification**.

§11 is a normative requirement and it is unusually strict about being lenient. A
conformant reader **MUST NOT** reject a bundle for:

* missing optional fields — *a concept carrying only ``type`` is fully
  conformant*;
* an unknown ``type`` — the type registry is the producer's, not ours;
* unknown extra keys — those are producer extensions and must **survive
  round-trip unchanged**;
* broken cross-links — a link to a concept that does not exist yet is a
  todo, not corruption;
* a missing ``index.md``.

That leniency is the point of an interchange format. A reader that "helpfully"
drops what it does not recognise turns every round-trip into silent data loss,
and the producer discovers it only when something downstream is missing.

Ported from the prototype engine and adapted from v0.1 to v0.2 — the client's
ruling was **hybrid**: port the working engine, rebuild the spine.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

#: Two filenames are reserved and are never concepts.
RESERVED = {"index.md", "log.md"}

_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?(.*)\Z", re.DOTALL)

#: §6.1 — markdown links between concepts. Untyped by specification: the kind of
#: relationship is conveyed by surrounding prose, which is exactly the layer
#: Helix's seven edge families add and exactly what an OKF export cannot carry.
_LINK_RE = re.compile(r"\[([^\]]*)\]\(([^)]+)\)")

#: v0.1 legacy: a body section of citations, before `sources` existed.
_CITATIONS_RE = re.compile(r"^#+\s*Citations\s*$(.*?)(?=^#|\Z)", re.MULTILINE | re.DOTALL)


def is_reserved(path: str) -> bool:
    return path.rsplit("/", 1)[-1] in RESERVED


@dataclass
class OKFConcept:
    """One ``.md`` file. ``path`` minus ``.md`` is its Concept ID (§2)."""

    path: str
    frontmatter: dict[str, Any] = field(default_factory=dict)
    body: str = ""
    #: Warnings, never errors. Conformance is permissive; a reader that raises
    #: on a smell cannot read the reference bundles.
    warnings: list[str] = field(default_factory=list)

    @property
    def concept_id(self) -> str:
        return self.path[:-3] if self.path.endswith(".md") else self.path

    @property
    def type(self) -> str | None:
        t = self.frontmatter.get("type")
        return str(t) if t not in (None, "") else None

    @property
    def title(self) -> str | None:
        return self.frontmatter.get("title")

    @property
    def description(self) -> str | None:
        return self.frontmatter.get("description")

    def display_title(self) -> str:
        return self.title or self.concept_id.rsplit("/", 1)[-1]

    def links(self) -> list[tuple[str, str]]:
        """``(text, target)`` for every in-body markdown link."""
        return [(m.group(1), m.group(2)) for m in _LINK_RE.finditer(self.body)]


def parse(text: str, path: str) -> OKFConcept:
    """Split frontmatter from body. Everything unknown is preserved.

    Malformed YAML is a **warning**, not a failure: the body is still readable
    and the concept still carries meaning, so refusing the whole file would lose
    more than it protects.
    """
    warnings: list[str] = []
    match = _FRONTMATTER_RE.match(text)

    if not match:
        # No frontmatter at all. Still a concept -- `type` is required by the
        # spec but a reader must not reject for its absence.
        warnings.append("no frontmatter block")
        return OKFConcept(path=path, frontmatter={}, body=text.strip(), warnings=warnings)

    raw_fm, body = match.group(1), match.group(2)
    try:
        loaded = yaml.safe_load(raw_fm)
        frontmatter = loaded if isinstance(loaded, dict) else {}
        if loaded is not None and not isinstance(loaded, dict):
            warnings.append("frontmatter is not a mapping; ignored")
    except yaml.YAMLError as exc:
        warnings.append(f"frontmatter did not parse as YAML: {exc}")
        frontmatter = {}

    if not frontmatter.get("type"):
        warnings.append("missing required field `type`")

    return OKFConcept(path=path, frontmatter=frontmatter, body=body.strip(), warnings=warnings)


def resolve_link(target: str, *, from_path: str) -> str | None:
    """§6.2 — all three path forms.

    * an **absolute URL** — external, not a concept in this bundle
    * **bundle-relative** beginning ``/`` — the recommended form
    * **relative** to the linking concept's directory

    Returns the bundle-relative path, or ``None`` for an external link.
    """
    target = target.split("#", 1)[0].strip()
    if not target:
        return None
    if re.match(r"^[a-z][a-z0-9+.\-]*://", target, re.IGNORECASE):
        return None
    if target.startswith("/"):
        return target.lstrip("/")

    base = from_path.rsplit("/", 1)[0] if "/" in from_path else ""
    joined = f"{base}/{target}" if base else target

    parts: list[str] = []
    for seg in joined.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            if parts:
                parts.pop()
            continue
        parts.append(seg)
    return "/".join(parts)


def migrate_v01(concept: OKFConcept) -> OKFConcept:
    """§13.1 — v0.1 fallbacks, applied without discarding the originals.

    ``timestamp`` becomes ``generated.at``; a body ``# Citations`` list becomes
    ``sources`` entries. The legacy keys are **kept**, because dropping them
    would make the migration lossy in exactly the way §4.1 forbids.
    """
    fm = dict(concept.frontmatter)
    changed = False

    if "generated" not in fm and fm.get("timestamp"):
        fm["generated"] = {"at": fm["timestamp"]}
        changed = True

    if "sources" not in fm:
        m = _CITATIONS_RE.search(concept.body)
        if m:
            entries: list[dict[str, Any]] = []
            for line in m.group(1).splitlines():
                line = line.strip().lstrip("-*").strip()
                if not line:
                    continue
                link = _LINK_RE.search(line)
                if link:
                    entries.append({"resource": link.group(2), "title": link.group(1)})
                else:
                    entries.append({"resource": line})
            if entries:
                fm["sources"] = entries
                changed = True

    if not changed:
        return concept
    return OKFConcept(
        path=concept.path, frontmatter=fm, body=concept.body,
        warnings=[*concept.warnings, "migrated from OKF v0.1 conventions"],
    )


@dataclass
class Bundle:
    """A parsed bundle. Broken links are reported, never fatal."""

    concepts: list[OKFConcept]
    okf_version: str | None = None
    indexes: dict[str, str] = field(default_factory=dict)
    log: str | None = None
    warnings: list[str] = field(default_factory=list)
    #: Set only when a bundle is ASSEMBLED from the database, never when one is
    #: parsed from disk — a bundle read back has no access to the content hashes
    #: it was built from, and inventing one would make `_is_stale` answer a
    #: question it cannot actually see. sha256 over `path:content_hash`.
    source_digest: str | None = None
    #: Accepted, fully-contained edges the assembly resolved. Reported so a
    #: compile record can say how many relationships it shipped.
    edge_count: int = 0

    def by_id(self) -> dict[str, OKFConcept]:
        return {c.concept_id: c for c in self.concepts}

    def unresolved_links(self) -> list[dict[str, str]]:
        known = {c.path for c in self.concepts}
        out: list[dict[str, str]] = []
        for c in self.concepts:
            for label_text, target in c.links():
                resolved = resolve_link(target, from_path=c.path)
                if resolved is None:
                    continue
                candidate = resolved if resolved.endswith(".md") else f"{resolved}.md"
                if candidate not in known:
                    out.append({"from": c.path, "target": target, "resolved": candidate,
                                "text": label_text})
        return out


def read_bundle(root: str | Path, *, migrate: bool = True) -> Bundle:
    """Read a directory tree into a Bundle.

    ``okf_version`` is declared in the **bundle-root ``index.md``** — the only
    place frontmatter is permitted in an index (§12). Its absence is a warning,
    because a v0.1 bundle is still readable.
    """
    root = Path(root)
    concepts: list[OKFConcept] = []
    indexes: dict[str, str] = {}
    log_text: str | None = None
    okf_version: str | None = None
    warnings: list[str] = []

    for file in sorted(root.rglob("*.md")):
        rel = file.relative_to(root).as_posix()
        text = file.read_text(encoding="utf-8")

        if is_reserved(rel):
            if rel.rsplit("/", 1)[-1] == "log.md":
                log_text = text
            else:
                indexes[rel.rsplit("/", 1)[0] if "/" in rel else ""] = text
                if rel == "index.md":
                    m = _FRONTMATTER_RE.match(text)
                    if m:
                        try:
                            meta = yaml.safe_load(m.group(1)) or {}
                            okf_version = meta.get("okf_version")
                        except yaml.YAMLError:
                            warnings.append("root index.md frontmatter did not parse")
            continue

        concept = parse(text, rel)
        if migrate:
            concept = migrate_v01(concept)
        concepts.append(concept)

    if okf_version is None:
        warnings.append(
            "bundle-root index.md does not declare okf_version; assuming 0.1 conventions"
        )

    return Bundle(
        concepts=concepts, okf_version=okf_version, indexes=indexes,
        log=log_text, warnings=warnings,
    )

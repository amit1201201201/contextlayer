"""OKF v0.2 writer — bundles out, losslessly for meaning.

Ported from the prototype's index generators and extended for v0.2. Three rules
shape the output:

**Unknown keys survive.** A producer extension we do not understand is written
back exactly as it came in. This is what makes the format an interchange format
rather than a lossy import.

**Favour structural markdown** (§4.2) — headings, lists, tables, fences — over
freeform prose, and use the conventional headings ``# Schema``, ``# Examples``,
``# Computation``. A consumer walking a bundle by hand needs the structure; a
model reading it needs the structure more.

**The export is one-way for edge semantics, and the UI says so.** OKF defines no
edge-type vocabulary, so the seven families — the layer that gives lineage, join
planning, blast radius, version selection and contradiction detection — flatten
to "related" on the way out. ``supersedes``, ``governs`` and
``authoritative_for`` all become the same thing.

> An OKF export is a faithful snapshot of **meaning** and a lossy export of
> **reasoning**. A re-import cannot rebuild the walk.

That is not an argument against the standard. It is the reason the Helix edge
table stays the system of record and OKF stays the interchange format.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import yaml

from .reader import OKFConcept, is_reserved

OKF_VERSION = "0.2"

#: Frontmatter key order for readability. Keys not listed keep their relative
#: order and are written after -- which is how producer extensions survive.
KEY_ORDER = [
    "type", "title", "description", "resource", "status", "stale_after",
    "generated", "verified", "sources", "usage_window", "runtime", "parameters",
    "computation", "executor", "attester", "not", "tags",
]


def _ordered(frontmatter: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in KEY_ORDER:
        if key in frontmatter:
            out[key] = frontmatter[key]
    for key, value in frontmatter.items():
        if key not in out:
            out[key] = value  # producer extensions, preserved
    return out


def to_markdown(concept: OKFConcept) -> str:
    """One file: frontmatter, then body."""
    fm = _ordered(concept.frontmatter)
    if not fm:
        return concept.body.rstrip() + "\n"
    dumped = yaml.safe_dump(fm, sort_keys=False, allow_unicode=True, default_flow_style=False)
    return f"---\n{dumped}---\n\n{concept.body.rstrip()}\n"


def generate_indexes(concepts: Iterable[OKFConcept], bundle_name: str) -> dict[str, str]:
    """§8 — one ``index.md`` per directory, for progressive disclosure.

    Entries are ``* [Title](url) - description``, with the description **lifted
    from the linked concept** rather than re-authored, so an index cannot drift
    from what it indexes.

    Only the bundle root declares ``okf_version``; §12 makes it the sole place
    frontmatter is permitted in an index.
    """
    reals = [c for c in concepts if not is_reserved(c.path)]
    by_dir: dict[str, list[OKFConcept]] = defaultdict(list)
    all_dirs: set[str] = {""}

    # `by_dir` is DIRECT children; `subtree` credits every ancestor.
    #
    # Both are needed and they answer different questions. The file list under a
    # heading is the directory's own files, so it reads `by_dir`. The count next
    # to a subdirectory link is a promise about what the reader will find if
    # they follow it, which includes everything nested below -- so it reads
    # `subtree`. Reading `by_dir` for that second question reported "0 concepts"
    # for every source directory in this bundle, because a source files its
    # concepts one level further down (`org_hr_kb/documents/…`, `…/tables/…`)
    # and holds nothing directly. The synthesised directories -- entities/,
    # glossary/, metrics/, rules/ -- sit at depth 2 and so counted correctly,
    # which is why the root index summed to 58 of the 73 concepts it shipped.
    subtree: dict[str, int] = defaultdict(int)

    for c in reals:
        d = c.path.rsplit("/", 1)[0] if "/" in c.path else ""
        by_dir[d].append(c)
        cur = ""
        for part in (d.split("/") if d else []):
            cur = f"{cur}/{part}" if cur else part
            all_dirs.add(cur)
            subtree[cur] += 1

    subdirs: dict[str, set[str]] = defaultdict(set)
    for d in all_dirs:
        if d:
            parent = d.rsplit("/", 1)[0] if "/" in d else ""
            subdirs[parent].add(d)

    out: dict[str, str] = {}
    for d in sorted(all_dirs):
        lines: list[str] = []

        if d == "":
            lines += [
                "---",
                f'okf_version: "{OKF_VERSION}"',
                "---",
                "",
                f"# {bundle_name}",
                "",
                "> Progressive disclosure. Read this first; open only the concepts a "
                "task needs. Governance — owner, sensitivity, status, trust — lives in "
                "each concept's frontmatter.",
                "",
                "> **Edge semantics do not survive this export.** OKF defines no "
                "edge-type vocabulary, so typed relationships (`supersedes`, `governs`, "
                "`authoritative_for`, …) appear here as untyped links. This bundle is a "
                "faithful snapshot of meaning and a lossy export of reasoning.",
                "",
            ]

        groups: dict[str, list[OKFConcept]] = defaultdict(list)
        for c in by_dir.get(d, []):
            groups[c.type or "Concept"].append(c)

        for typ in sorted(groups):
            lines.append(f"# {typ}")
            for c in sorted(groups[typ], key=lambda x: x.path):
                rel = c.path[len(d) + 1:] if d else c.path
                desc = (c.description or "").replace("\n", " ").strip()
                lines.append(f"* [{c.display_title()}]({rel})" + (f" - {desc}" if desc else ""))
            lines.append("")

        subs = sorted(subdirs.get(d, []))
        if subs:
            lines.append("# Subdirectories")
            for sd in subs:
                name = sd.rsplit("/", 1)[-1]
                count = subtree.get(sd, 0)
                # Say where they are. A directory that holds 6 concepts and a
                # directory that holds 6 concepts two levels down are different
                # things to open, and the count alone cannot tell them apart.
                direct = len(by_dir.get(sd, []))
                where = " concepts" if direct == count else " concepts, in subdirectories"
                lines.append(f"* [{name}]({name}/index.md) - {count}{where}")
            lines.append("")

        out[d] = "\n".join(lines).rstrip() + "\n"

    return out


#: §9 verbs. `verified` is the fourth because the reference bundle's own log
#: uses it (`**Verified** the full bundle …`) and Helix records the event —
#: without it every certification rendered as a generic "Update".
_LOG_VERBS = {
    "created": "Creation",
    "updated": "Update",
    "deprecated": "Deprecation",
    "verified": "Verification",
}


def generate_log(events: list[dict[str, Any]], bundle_name: str) -> str:
    """§9 — ``log.md``: ISO date headings, newest first.

    ``**Creation**`` / ``**Update**`` / ``**Deprecation**`` / ``**Verification**``
    prefixes so a consuming agent can parse the history rather than read it.
    §9 does not prescribe the bullet form, and the reference bundle writes free
    prose; the parseable form is kept deliberately, because an agent consuming a
    release is the reader this exists for.

    Frontmatter is emitted to match the reference (`type: Log`), and it is safe:
    `reader.py` routes `log.md` to `log_text` and never parses it as a concept.
    """
    lines = [
        "---",
        "type: Log",
        f"title: {bundle_name} bundle history",
        "---",
        "",
        "# Bundle history",
        "",
    ]
    by_day: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for e in events:
        at = e.get("at") or e.get("created_at")
        day = (
            at.date().isoformat()
            if isinstance(at, datetime)
            else str(at or "")[:10] or "unknown"
        )
        by_day[day].append(e)

    for day in sorted(by_day, reverse=True):
        lines.append(f"## {day}")
        lines.append("")
        for e in by_day[day]:
            kind = _LOG_VERBS.get(str(e.get("kind", "updated")), "Update")
            subject = str(e.get("subject") or e.get("concept_id") or "")
            actor = e.get("actor") or "system"
            note = e.get("note") or ""

            if subject:
                # `.md` was appended unconditionally, so a subject already
                # carrying the extension produced `revenue.md.md` — a link to
                # nothing, in the one file whose job is pointing at the others.
                target = subject if subject.endswith(".md") else f"{subject}.md"
                head = f"- **{kind}** [{subject}](/{target}) — {actor}"
            else:
                # A bundle-level event names no concept, and rendering it as
                # `[](/.md)` would be a broken link asserting a file that
                # cannot exist. The reference log's own verification entry is
                # bundle-level too.
                head = f"- **{kind}** — {actor}"

            lines.append(head + (f" — {note}" if note else ""))
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def write_bundle(
    root: str | Path,
    concepts: Iterable[OKFConcept],
    *,
    bundle_name: str,
    log_events: list[dict[str, Any]] | None = None,
) -> dict[str, int]:
    """Materialise a bundle on disk."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    concepts = list(concepts)

    written = 0
    for c in concepts:
        target = root / c.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(to_markdown(c), encoding="utf-8")
        written += 1

    indexes = generate_indexes(concepts, bundle_name)
    for d, text in indexes.items():
        target = root / d / "index.md" if d else root / "index.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    if log_events:
        (root / "log.md").write_text(generate_log(log_events, bundle_name), encoding="utf-8")

    return {"concepts": written, "indexes": len(indexes), "log": 1 if log_events else 0}


def write_skill_md(concept: OKFConcept, *, product_version: str, concept_url: str) -> str:
    """``SKILL.md`` — **the export serialization of a Skill concept.**

    The naming is an alignment, not a coincidence: Mode-1 synthesis loads an
    attached Skill's reasoning playbook server-side, and the bundle exports the
    same Skill for a Mode-2 agent to run itself. One concept, two consumption
    paths.

    Three rules keep the export honest: the bundle is a **version-stamped
    snapshot**, every skill **links back to its live concept URL**, and bundles
    **regenerate on release**. Without those it is a copy that silently ages.
    """
    fm = concept.frontmatter
    lines = [
        f"# {concept.display_title()}",
        "",
        f"> **Capability.** {fm.get('capability_statement') or concept.description or ''}",
        "",
        f"- Source concept: [{concept.concept_id}]({concept_url})",
        f"- Product version: `{product_version}`",
        f"- Exported: {datetime.now(timezone.utc).date().isoformat()}",
        "",
    ]

    serves = fm.get("serves") or []
    if serves:
        lines += ["## Serves", "", *[f"- {s}" for s in serves], ""]

    invokes = fm.get("invokes") or []
    if invokes:
        lines += [
            "## Invokes",
            "",
            "> The deterministic artifacts this Skill runs. The playbook says "
            "*when and why*; these carry the *how*.",
            "",
            *[f"- `{i}`" for i in invokes],
            "",
        ]

    lines += ["## Playbook", "", concept.body.strip(), ""]
    return "\n".join(lines).rstrip() + "\n"

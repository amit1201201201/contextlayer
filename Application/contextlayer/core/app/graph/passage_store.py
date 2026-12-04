"""
Writing passages — the evidence layer's only write path.

One function does the work, and it **replaces** rather than supersedes. That is
the single decision this module exists to enforce, and it is the opposite of how
concepts are written:

* A concept's history is governance evidence. Editing one supersedes the old row
  and keeps it forever, because "what did this mean in March, as we understood it
  in April" is a question an auditor asks.
* A passage is a derived artifact of a conversion run. Re-converting a document
  with a newer extractor produces *better text for the same source*, not a new
  version of a claim. Keeping both would imply the old text was once true and is
  now superseded, which misrepresents what happened — the old text was always
  wrong, we just could not read the page.

So a re-conversion deletes and rewrites. The `Document` concept above it still
supersedes normally, so the governance trail is unbroken where it belongs.

**The content-hash short circuit.** Re-converting an unchanged document must cost
nothing. :func:`replace_passages` compares the incoming hashes against what is
stored and returns early when they match, which is what makes Pulse able to
re-run a folder scan without re-embedding six hundred thousand passages.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..connect.passages import Passage
    from ..db.session import TenantSession


@dataclass(frozen=True)
class PassageWrite:
    """What changed, so a caller can report it and Pulse can act on it."""

    written: int
    deleted: int
    unchanged: bool
    """True when the incoming text was byte-identical to what was stored, and
    nothing was touched. The caller should NOT re-embed."""

    @property
    def summary(self) -> str:
        if self.unchanged:
            return f"{self.written} passages unchanged"
        return f"{self.written} passages written, {self.deleted} replaced"


def replace_passages(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None,
    document_concept_id: uuid.UUID,
    connection_id: uuid.UUID | None,
    passages: list["Passage"],
    data_class: str = "content",
) -> PassageWrite:
    """Store this document's passages, replacing whatever was there.

    Three statements at most, regardless of passage count: one to read the
    existing hashes, one delete, one multi-row insert. A per-passage round trip
    would put a 400-page policy at 800 network hops against a remote database.
    """
    existing = scoped.session.execute(
        sqltext(
            """
            SELECT ordinal, content_hash
              FROM helix_passages
             WHERE org_id = :org AND document_concept_id = :doc
             ORDER BY ordinal
            """
        ),
        {"org": scoped.org_id, "doc": document_concept_id},
    ).all()

    incoming = [(p.ordinal, p.content_hash) for p in passages]
    if existing and [(r.ordinal, r.content_hash) for r in existing] == incoming:
        # Byte-identical, in the same order. Nothing to do, and — importantly —
        # nothing to re-embed.
        return PassageWrite(written=len(passages), deleted=0, unchanged=True)

    deleted = scoped.session.execute(
        sqltext(
            "DELETE FROM helix_passages "
            "WHERE org_id = :org AND document_concept_id = :doc"
        ),
        {"org": scoped.org_id, "doc": document_concept_id},
    ).rowcount

    if not passages:
        return PassageWrite(written=0, deleted=deleted or 0, unchanged=False)

    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_passages
              (id, org_id, lake_id, product_id, document_concept_id, connection_id,
               ordinal, text, kind, page_from, page_to, section, heading_path,
               token_count, char_count, content_hash, extraction, data_class)
            VALUES
              (:id, :org, :lake, :pid, :doc, :conn,
               :ordinal, :text, :kind, :page_from, :page_to, :section, :heading_path,
               :token_count, :char_count, :content_hash, :extraction, :data_class)
            """
        ),
        [
            {
                "id": uuid.uuid4(),
                "org": scoped.org_id,
                "lake": lake_id,
                "pid": product_id,
                "doc": document_concept_id,
                "conn": connection_id,
                "ordinal": p.ordinal,
                "text": p.text,
                "kind": p.kind,
                "page_from": p.page_from,
                "page_to": p.page_to,
                "section": p.section,
                # psycopg adapts a Python list to a Postgres array natively.
                # `heading_path` is text[] rather than jsonb precisely so this
                # stays a first-class array a query can unnest.
                "heading_path": list(p.heading_path),
                "token_count": p.token_count,
                "char_count": p.char_count,
                "content_hash": p.content_hash,
                "extraction": p.extraction,
                "data_class": data_class,
            }
            for p in passages
        ],
    )
    return PassageWrite(written=len(passages), deleted=deleted or 0, unchanged=False)


def passage_count(scoped: "TenantSession", document_concept_id: uuid.UUID) -> int:
    return scoped.session.execute(
        sqltext(
            "SELECT count(*) FROM helix_passages "
            "WHERE org_id = :org AND document_concept_id = :doc"
        ),
        {"org": scoped.org_id, "doc": document_concept_id},
    ).scalar_one()


def read_passages(
    scoped: "TenantSession", document_concept_id: uuid.UUID, *, limit: int = 500
) -> list[dict]:
    """A document's passages in reading order — what the viewer renders."""
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT id, ordinal, text, kind, page_from, page_to, section,
                   heading_path, token_count, char_count, extraction,
                   (embedding IS NOT NULL OR embedding_2048 IS NOT NULL) AS embedded
              FROM helix_passages
             WHERE org_id = :org AND document_concept_id = :doc
             ORDER BY ordinal
             LIMIT :lim
            """
        ),
        {"org": scoped.org_id, "doc": document_concept_id, "lim": limit},
    ).all()
    return [dict(r._mapping) for r in rows]

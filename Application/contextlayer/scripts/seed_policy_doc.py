"""Seed one real policy Document (with passages) into a lake, for proving the
'Draft from documents' path end to end against the live API.

This is test-fixture setup only — it writes a Document concept and a handful of
passages the way the Files connector would, so the from-documents endpoint has
something real to read. It prints the lake id, document id and passage count.

    python scripts/seed_policy_doc.py <lake_id>
"""

from __future__ import annotations

import hashlib
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "helix" / "core"))
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

from app import ledger  # noqa: E402
from app.connect.passages import Passage  # noqa: E402
from app.db.session import Principal, unit_of_work  # noqa: E402
from app.graph import passage_store  # noqa: E402
from app.graph.repository import ConceptWrite, write_concept  # noqa: E402
from sqlalchemy import text as T  # noqa: E402

ORG = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000001")
USER = uuid.UUID("cccccccc-0000-4000-8000-000000000003")

# Real policy-style prose — the kind of file a hospital business user uploads,
# holding definitions, obligations and a metric a schema can never produce.
PARAS = [
    ("Records Retention",
     "Clinical records must be retained for a minimum of eight years from the "
     "date of the patient's last encounter. Records for a minor must be kept "
     "until the patient's twenty-fifth birthday, whichever is later."),
    ("Definitions",
     "An 'encounter' is a single continuous episode of care during which a "
     "patient is under the responsibility of the facility, from admission to "
     "discharge. A 'high-alert medication' is a drug that bears a heightened "
     "risk of causing significant patient harm when used in error."),
    ("Medication Administration",
     "A high-alert medication may not be administered without an independent "
     "double-check by a second licensed nurse. The verifying nurse must confirm "
     "the drug, dose, route and patient identity before administration."),
    ("Quality Measures",
     "The medication error rate is computed as the number of reported "
     "medication errors divided by the total number of medication doses "
     "dispensed in the same period, expressed per one thousand doses."),
    ("Consent",
     "Informed consent must be obtained and documented before any non-emergency "
     "procedure. Consent is not valid unless the patient has been told the "
     "material risks, the alternatives, and the consequences of refusal."),
]


def _passage(ordinal: int, section: str, text: str) -> Passage:
    return Passage(
        ordinal=ordinal, text=text, kind="prose",
        page_from=1, page_to=1, section=section, heading_path=[section],
        token_count=max(1, len(text) // 4), char_count=len(text),
        content_hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        extraction="seed",
    )


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: python scripts/seed_policy_doc.py <lake_id>")
        return 2
    lake_id = uuid.UUID(sys.argv[1])

    principal = Principal(user_id=USER, org_id=ORG, scope_paths=("root", "org_a"))
    with unit_of_work(principal) as scoped:
        # The lake's scope, needed so the concept lands somewhere the principal
        # can see. Read it straight off the lake row.
        scope = scoped.session.execute(
            T("SELECT scope_path::text FROM helix_lakes WHERE id = :l"),
            {"l": lake_id},
        ).scalar_one()
        principal2 = Principal(user_id=USER, org_id=ORG, scope_paths=(scope,))

    with unit_of_work(principal2) as scoped:
        actor = ledger.Actor.user(USER)
        title = "Clinical Records & Medication Policy"
        path = "documents/clinical-records-medication-policy"
        res = write_concept(
            scoped, lake_id=lake_id,
            spec=ConceptWrite(
                path=path, node_type="Document", title=title,
                description="Seed policy document for the draft-from-documents proof.",
                frontmatter={"source": "seed"}, lifecycle="active",
            ),
            actor=actor, product_id=None, record_ledger=True,
            reason="Seeded policy document for proving document authoring.",
        )
        # write_concept returns the concept id directly.
        doc_id = res if isinstance(res, uuid.UUID) else uuid.UUID(str(res))
        passages = [_passage(i, s, t) for i, (s, t) in enumerate(PARAS)]
        pw = passage_store.replace_passages(
            scoped, lake_id=lake_id, product_id=None,
            document_concept_id=doc_id, connection_id=None,
            passages=passages, data_class="content",
        )
        print(f"lake={lake_id}")
        print(f"document={doc_id}  path={path}")
        print(f"passages: {pw.summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

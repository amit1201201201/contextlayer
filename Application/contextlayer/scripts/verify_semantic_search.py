"""
Phase 2's proof: retrieval by MEANING, with lexical search as the negative
control.

The claim under test is not "embeddings exist". It is that a question sharing no
vocabulary with the passage that answers it still finds that passage — and that
the same question against keyword search does not. Without the second half the
test proves nothing: a vector search that returns the right answer for a query
containing the answer's own words has demonstrated string matching.

Two model calls, one per query, about five tokens each.
"""

from __future__ import annotations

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

from sqlalchemy import text as T  # noqa: E402

from app.db.session import Principal, get_migration_engine, unit_of_work  # noqa: E402
from app.graph import embedding_job  # noqa: E402

#: Deliberately worded to share as little vocabulary as possible with whatever
#: the corpus actually says. "What is not covered" is how a person asks; policy
#: documents write "Exclusions" and enumerate conditions.
QUERIES = [
    "what will the insurer refuse to pay for",
    "how long must someone wait before a claim is valid",
]


def main() -> int:
    with get_migration_engine().connect() as c:
        org = c.execute(T("SELECT org_id FROM helix_lakes LIMIT 1")).scalar()
        lake = c.execute(T("SELECT lake_id FROM helix_passages LIMIT 1")).scalar()
    pr = Principal(user_id=uuid.UUID("bbbbbbbb-0000-4000-8000-000000000001"),
                   org_id=org, scope_paths=("root",), actor_kind="user")

    with unit_of_work(pr) as s:
        embed = embedding_job.query_embedder(s)
        if embed is None:
            print("Nothing bound to index.embed. Run scripts/bind_embed_model.py first.")
            return 1

        for q in QUERIES:
            print(f"\n{'=' * 74}\nQUERY  {q!r}")
            vec = embed(q)
            if vec is None:
                print("  the embedding call failed")
                return 1
            literal = "[" + ",".join(f"{v:.6f}" for v in vec) + "]"

            print("\n  BY MEANING (halfvec cosine over HNSW):")
            rows = s.session.execute(
                T("""
                SELECT p.page_from, p.page_to, p.section, p.heading_path, p.kind,
                       left(p.text, 120) AS snippet,
                       1 - (p.embedding <=> CAST(:v AS halfvec)) AS similarity
                  FROM helix_passages p
                 WHERE p.org_id = :org AND p.lake_id = :lake
                   AND p.embedding IS NOT NULL
                 ORDER BY p.embedding <=> CAST(:v AS halfvec)
                 LIMIT 3
                """),
                {"v": literal, "org": org, "lake": lake},
            ).all()
            for i, r in enumerate(rows, 1):
                head = r.heading_path or r.section or "(no heading)"
                pages = (f"p.{r.page_from}" if r.page_from == r.page_to
                         else f"pp.{r.page_from}-{r.page_to}")
                print(f"    {i}. sim {r.similarity:.3f}  {pages:<9} {r.kind:<7} {head[:38]}")
                print(f"       {' '.join(r.snippet.split())[:96]}…")

            # ---- the negative control ------------------------------------
            #
            # Full-text search on the same words. If this ALSO finds the right
            # passage, the query was not actually testing semantic retrieval and
            # the result above proves nothing.
            print("\n  BY KEYWORD (websearch_to_tsquery, same words):")
            lex = s.session.execute(
                T("""
                SELECT p.page_from, left(p.text, 90) AS snippet,
                       ts_rank(to_tsvector('english', p.text),
                               websearch_to_tsquery('english', :q)) AS rank
                  FROM helix_passages p
                 WHERE p.org_id = :org AND p.lake_id = :lake
                   AND to_tsvector('english', p.text)
                       @@ websearch_to_tsquery('english', :q)
                 ORDER BY rank DESC
                 LIMIT 3
                """),
                {"q": q, "org": org, "lake": lake},
            ).all()
            if not lex:
                print("    no rows — keyword search finds NOTHING for this question.")
                print("    The semantic hits above are therefore not string matching.")
            else:
                for i, r in enumerate(lex, 1):
                    print(f"    {i}. rank {r.rank:.4f}  p.{r.page_from}  "
                          f"{' '.join(r.snippet.split())[:70]}…")

    print(f"\n{'=' * 74}")
    print("Every passage above carries its page and heading path, so an answer "
          "built on it\ncan cite where it came from rather than asserting it.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

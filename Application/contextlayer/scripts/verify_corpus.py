"""
Assert that the Fortis corpus still has the properties the pipeline is tested against.

Run:
    python scripts/verify_corpus.py            # exits non-zero on any failure

**Why this exists.** The corpus is a fixture, and a fixture that quietly loses its
teeth is worse than no fixture: the pipeline tests keep passing while no longer
testing anything. Each check below corresponds to a specific way the document
pipeline can be wrong, so if a check fails the right response is to fix the
generator, never to relax the check.

The load-bearing one is CUT: it measures, rather than assumes, that a fixed-size
window splits the exclusions list away from its heading. If a future edit makes
the policy shorter, that boundary moves and the inversion fixture silently stops
reproducing the bug it exists to catch.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from pypdf import PdfReader

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

ROOT = Path(__file__).resolve().parents[1] / "deploy" / "sources" / "fortis-documents"

#: Characters per token. Deliberately conservative for English prose — the point
#: is to locate a boundary approximately, not to reimplement a tokenizer.
CHARS_PER_TOKEN = 4
WINDOW = 512

failures: list[str] = []
checks = 0


def check(label: str, ok: bool, detail: str = "") -> None:
    global checks
    checks += 1
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{'  — ' + detail if detail else ''}")
    if not ok:
        failures.append(label)


def text_of(pdf: Path) -> tuple[list[str], str]:
    reader = PdfReader(str(pdf))
    pages = [(p.extract_text() or "") for p in reader.pages]
    return pages, "\n".join(pages)


def flat(s: str) -> str:
    """Line-unwrapped text.

    PDF extraction inserts a newline at every rendered line break, so a phrase
    that wraps — ``not\\ncovered`` — fails a literal search. Any stage that
    matches or embeds passage text must normalise first, and this helper is a
    reminder that it is not optional.
    """
    return re.sub(r"\s+", " ", s)


def main() -> int:
    if not ROOT.exists():
        print(f"corpus missing at {ROOT}\n  run: python scripts/seed_fortis_files.py")
        return 2

    print(f"Verifying corpus at {ROOT}\n")

    # -- 1 · scanned PDFs carry no text layer -------------------------------
    print("SCAN · image-only PDFs must yield no text, so OCR is genuinely exercised")
    scanned = sorted((ROOT / "policies" / "scanned").glob("*.pdf"))
    check("at least two scanned PDFs exist", len(scanned) >= 2, f"{len(scanned)} found")
    for pdf in scanned:
        _, full = text_of(pdf)
        check(f"{pdf.name} has no text layer", not full.strip(),
              f"{len(full.strip())} chars extracted" if full.strip() else "0 chars")

    # -- 2 · the exclusions fixture ------------------------------------------
    print("\nEXCL · the exclusions list, and the phrases that make the inversion visible")
    policy = ROOT / "policies" / "Fortis_Insurance_Policy_ICICI_Lombard_2026.pdf"
    check("the ICICI Lombard policy exists", policy.exists())
    if not policy.exists():
        return _report()

    pages, full = text_of(policy)
    normalised = flat(full)
    check("heading '4.2 Exclusions' present", "4.2 Exclusions" in full)
    check("lead-in 'The following are not covered' present (after unwrapping)",
          "The following are not covered" in normalised)
    check("item (b) dental-treatment clause present",
          "Dental treatment or surgery of any kind, unless requiring hospitalisation" in normalised)
    check("list runs to item (j)", "(j)" in full)

    # -- 3 · a fixed window really does cut the list from its heading --------
    print("\nCUT · a 512-token window must split the list away from its heading")
    i_head = full.find("4.2 Exclusions")
    i_item_b = full.find("Dental treatment")
    i_end = full.find("(j)")
    ok_positions = -1 < i_head < i_item_b < i_end
    check("heading, item (b) and list end are in order", ok_positions,
          f"chars {i_head:,} / {i_item_b:,} / {i_end:,}")
    if ok_positions:
        t_head, t_b, t_end = (i // CHARS_PER_TOKEN for i in (i_head, i_item_b, i_end))
        cuts_in_list = [b for b in range(WINDOW, t_end + WINDOW, WINDOW) if t_head < b < t_end]
        check(f"a {WINDOW}-token boundary lands inside the exclusions list",
              bool(cuts_in_list), f"boundaries at {cuts_in_list}")
        orphaning = [b for b in cuts_in_list if t_head < b < t_b]
        check("that boundary separates item (b) from its heading",
              bool(orphaning),
              f"cut at token {orphaning[0]} sits between heading {t_head} and item (b) {t_b}"
              if orphaning else f"heading {t_head}, item (b) {t_b}")

    # -- 4 · a table exists, and extracts as an unusable flat stream ---------
    print("\nTABLE · the tariff table must exist AND demonstrate why structure matters")
    check("tariff table header present", "Cap per day (INR)" in full)
    check("all four room categories present",
          all(c in full for c in ("General ward", "Twin sharing", "Single private", "Deluxe / suite")))
    # This is the point: extracted without structure, the table is a flat token
    # run in which no cap can be attributed to a category. Docling's table
    # extraction is what has to fix this, and this check pins the failure mode.
    flat_run = "A\nGeneral ward\n3,500\n12,000"
    check("naive extraction flattens the table (the failure docling must fix)",
          flat_run in full, "cells arrive column-major with no row binding")

    # -- 5 · repeating furniture ---------------------------------------------
    print("\nFURN · page furniture must repeat, or there is nothing to strip")
    occurrences = full.count("Strictly Private & Confidential")
    check("footer repeats once per page", occurrences == len(pages),
          f"{occurrences} occurrences across {len(pages)} pages")

    # -- 6 · the rest of the corpus ------------------------------------------
    print("\nCORPUS · the other formats, and the file that must be refused")
    for rel, why in [
        ("policies/Fortis_Insurance_Policy_Star_Health_2026.pdf", "second insurer, different caps"),
        ("policies/Fortis_Patient_Data_Privacy_Policy_v3.1.pdf", "PHI policy"),
        ("clinical/Discharge_Summary_PAT-000145.docx", "docx"),
        ("clinical/Clinical_Protocol_Diabetes_Risk_Stratification_v2.4.docx", "the rule, in prose"),
        ("finance/Tariff_Master_2026.xlsx", "multi-sheet xlsx"),
        ("finance/Claims_Register_Q1_2026.xlsx", "xlsx"),
        ("board/Fortis_Quality_Review_Q1_2026.pptx", "pptx"),
        ("unreadable/Scanned_Referral_corrupt.pdf", "must be refused with a reason"),
    ]:
        check(f"{rel}", (ROOT / rel).exists(), why)

    # -- 7 · the two insurers really do disagree -----------------------------
    print("\nCONFLICT · room-rent caps must differ between insurers")
    star = ROOT / "policies" / "Fortis_Insurance_Policy_Star_Health_2026.pdf"
    if star.exists():
        _, star_text = text_of(star)
        icici_1pct = "capped at 1% of the sum insured" in flat(full)
        star_2pct = "capped at 2% of the sum insured" in flat(star_text)
        check("ICICI states a 1% cap", icici_1pct)
        check("Star Health states a 2% cap", star_2pct)
        check("the two policies genuinely disagree", icici_1pct and star_2pct,
              "so 'room rent cap' cannot be one number in the meaning layer")

    return _report()


def _report() -> int:
    print()
    if failures:
        print(f"{len(failures)} of {checks} checks FAILED:")
        for f in failures:
            print(f"  · {f}")
        print("\nFix the generator — do not relax the check.")
        return 1
    print(f"all {checks} checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

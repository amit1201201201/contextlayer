"""SQL canonicalisation for provenance comparison.

The attester asks one question: **is the query that actually ran the sanctioned
one?** Comparing raw strings would fail on whitespace; comparing parse trees
would need a full dialect-aware parser and would start "helpfully" normalising
things that change meaning. So this normalises a deliberately narrow set of
differences and **fails closed on everything else**.

What it removes: block and line comments, redundant whitespace, a trailing
semicolon, and case differences **on known keywords only**. Identifiers are left
exactly alone, because ``"Employee"`` and ``employee`` are different objects on
a case-sensitive schema and folding them would let a swapped table pass.

**Equality includes the join graph.** A dropped ``LEFT JOIN`` changes the
canonical form and fails — which is the exact protection the reference
gross-margin example relies on: *"a receipt whose executed SQL drops any of the
four LEFT JOINs on cogs_full will fail attestation."*

What it deliberately does **not** normalise, each of which fails closed:

* alias renaming — ``FROM orders o`` vs ``FROM orders x``
* predicate reordering — ``a AND b`` vs ``b AND a``
* semantically equivalent rewrites — a subquery vs a join

Those produce **false negatives**, and that asymmetry is the whole design:

> A false negative is a refused answer. A false positive is a fabricated one.

A refusal is recoverable — a human looks, sees the queries match in meaning, and
re-sanctions. A fabrication is not, because nobody knows to look. So the
refusal message must be precise and **non-accusatory**: users who feel accused
of fraud by a whitespace difference learn to ignore the badge, and then it
protects nothing.
"""
from __future__ import annotations

import re

#: Uppercased on canonicalisation. Identifiers are NOT in this list and are
#: never case-folded -- folding them would let a swapped table or column pass.
SQL_KEYWORDS = frozenset(
    """
    SELECT FROM WHERE GROUP BY HAVING ORDER LIMIT OFFSET AS ON AND OR NOT IN
    IS NULL LIKE ILIKE BETWEEN JOIN INNER LEFT RIGHT FULL OUTER CROSS LATERAL
    UNION ALL INTERSECT EXCEPT WITH RECURSIVE CASE WHEN THEN ELSE END DISTINCT
    COUNT SUM AVG MIN MAX COALESCE CAST OVER PARTITION ROWS RANGE ASC DESC
    NULLS FIRST LAST EXISTS ANY SOME USING NATURAL FILTER WITHIN
    """.split()
)

_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
_LINE_COMMENT = re.compile(r"--[^\n]*")
#: Split into: single-quoted string | double-quoted identifier | @named or
#: :named bind | word | punctuation. Strings and quoted identifiers are held
#: intact so their contents are never keyword-folded.
_TOKEN = re.compile(
    r"""('(?:[^']|'')*')      # string literal
      | ("(?:[^"]|"")*")      # quoted identifier
      | ([@:][A-Za-z_][A-Za-z0-9_]*)   # named bind variable
      | (\$\d+)               # positional bind
      | ([A-Za-z_][A-Za-z0-9_$]*)      # word
      | (\d+(?:\.\d+)?)       # number
      | (\S)                  # punctuation
    """,
    re.VERBOSE,
)


def canonicalize(sql: str) -> str:
    """Normalise for comparison. Narrow by design."""
    if not sql:
        return ""

    text = _BLOCK_COMMENT.sub(" ", sql)
    text = _LINE_COMMENT.sub(" ", text)

    out: list[str] = []
    for m in _TOKEN.finditer(text):
        string, quoted_ident, named_bind, pos_bind, word, number, punct = m.groups()
        if string is not None:
            out.append(string)
        elif quoted_ident is not None:
            out.append(quoted_ident)
        elif named_bind is not None:
            # Bind variables compare SYMBOLICALLY: :period and @period are the
            # same hole, and the receipt shows whichever form the engine echoes.
            out.append("@" + named_bind[1:])
        elif pos_bind is not None:
            out.append(pos_bind)
        elif word is not None:
            out.append(word.upper() if word.upper() in SQL_KEYWORDS else word)
        elif number is not None:
            out.append(number)
        elif punct is not None:
            out.append(punct)

    joined = " ".join(out)
    joined = re.sub(r"\s*([(),;])\s*", r"\1 ", joined)
    joined = re.sub(r"\s+", " ", joined).strip()
    return joined.rstrip("; ").strip()


def bind_parameters(sql: str, parameters: list[dict]) -> str:
    """Render the sanctioned computation with **named** placeholders.

    Never string interpolation. *"The attester will reject a receipt whose
    executed_sql shows literal substitution"* — and it must, because a literal
    is how an injected value becomes indistinguishable from a sanctioned one.
    """
    rendered = sql
    for p in parameters:
        name = p.get("name")
        if not name:
            continue
        rendered = re.sub(rf"(?<![A-Za-z0-9_])[:@]{re.escape(name)}\b", f"@{name}", rendered)
    return rendered


#: `[LEFT|RIGHT|FULL|INNER|CROSS] JOIN <target>` — enough to compare the join
#: graph without parsing the whole statement.
_JOIN_RE = re.compile(
    r"\b((?:LEFT|RIGHT|FULL|INNER|CROSS)?\s*(?:OUTER\s+)?JOIN)\s+([A-Za-z_\"][\w.\"]*)",
    re.IGNORECASE,
)


def join_graph(sql: str) -> list[tuple[str, str]]:
    """The joins, as ``(kind, target)`` pairs, in order.

    Extracted separately because **canonical equality includes the join graph**
    and a dropped join is the reference failure case — *"a receipt whose
    executed SQL drops any of the four LEFT JOINs on cogs_full will fail
    attestation"*. Comparing token streams alone detects the difference but
    cannot name it, and a refusal that cannot say "a join is missing" sends a
    steward hunting through two queries by eye.
    """
    canon = canonicalize(sql)
    return [
        (re.sub(r"\s+", " ", m.group(1)).upper(), m.group(2))
        for m in _JOIN_RE.finditer(canon)
    ]


def differences(sanctioned: str, executed: str) -> dict:
    """Explain a mismatch precisely, and without implying fraud.

    The join graph is compared **first**, because a missing join is both the
    most consequential difference and the one a token-position diff describes
    worst: the queries diverge at whatever token happens to follow the removed
    clause, which is rarely the join itself.
    """
    # --- the join graph, before anything else ---------------------------
    js, je = join_graph(sanctioned), join_graph(executed)
    if js != je:
        missing = [j for j in js if j not in je]
        added = [j for j in je if j not in js]
        if missing or added:
            parts = []
            if missing:
                parts.append(
                    "missing " + ", ".join(f"{k} {t}" for k, t in missing)
                )
            if added:
                parts.append("unexpected " + ", ".join(f"{k} {t}" for k, t in added))
            return {
                "kind": "join_graph_mismatch",
                "missing": [f"{k} {t}" for k, t in missing],
                "added": [f"{k} {t}" for k, t in added],
                "sanctioned_joins": [f"{k} {t}" for k, t in js],
                "executed_joins": [f"{k} {t}" for k, t in je],
                "hint": (
                    f"The join graph differs ({'; '.join(parts)}). Canonical "
                    "equality includes joins, because dropping one changes "
                    "which rows contribute to the number — the query still "
                    "runs and still returns a plausible value."
                ),
            }

    a, b = canonicalize(sanctioned).split(" "), canonicalize(executed).split(" ")

    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            return {
                "kind": "token_mismatch",
                "position": i,
                "sanctioned": " ".join(a[max(0, i - 4): i + 5]),
                "executed": " ".join(b[max(0, i - 4): i + 5]),
                "hint": _hint(x, y),
            }

    if len(a) != len(b):
        longer, shorter = ("sanctioned", "executed") if len(a) > len(b) else ("executed", "sanctioned")
        tail = (a if len(a) > len(b) else b)[min(len(a), len(b)):]
        return {
            "kind": "length_mismatch",
            "longer": longer,
            "shorter": shorter,
            "extra": " ".join(tail[:20]),
            "hint": (
                "The two queries diverge in structure. If a JOIN is missing from "
                "the executed query, the result set is not the sanctioned one "
                "even where the numbers look plausible."
            ),
        }

    return {"kind": "identical"}


def _hint(sanctioned_token: str, executed_token: str) -> str:
    if sanctioned_token.startswith("@") and not executed_token.startswith("@"):
        return (
            "The sanctioned computation binds a parameter here, but the executed "
            "query carries a literal. Values must be bound, not interpolated."
        )
    if sanctioned_token in {"LEFT", "INNER", "JOIN", "RIGHT", "FULL"} or executed_token in {
        "LEFT", "INNER", "JOIN", "RIGHT", "FULL"
    }:
        return (
            "The join graph differs. Canonical equality includes joins, because "
            "dropping one changes which rows contribute to the number."
        )
    if sanctioned_token.lower() == executed_token.lower():
        return (
            "These differ only in case, on an identifier rather than a keyword. "
            "Identifiers are not case-folded, because they may name different "
            "objects."
        )
    return (
        "These queries are not textually equivalent. If they are equivalent in "
        "meaning, the computation can be re-sanctioned — canonicalisation "
        "deliberately does not normalise aliases, predicate order or rewrites, "
        "because a refused answer is recoverable and a fabricated one is not."
    )

"""Pressing Test must never undo an approval.

`POST /catalogue/models/{id}:test` is guarded by `model.manage`, which a
CREATOR holds. It used to write `status = CASE WHEN :ok THEN 'active' ELSE
'proposed' END`, so a failing probe demoted the row — which meant the maker
could un-approve the checker's decision by pressing a button that failed, and
a transient network blip could do it unattended. That is a hole through gate 5,
not a display bug.

The rule this pins:

    a test may promote `proposed` -> `active`, and ONLY for a row that is
    already `approved`; it may never move the row in any other way.

Sections 1-2 need no database. Section 3 evaluates the ACTUAL `CASE`
expressions from the route against PostgreSQL over every state combination,
because SQL three-valued logic is the kind of thing that reads correct and
behaves otherwise; it skips without HELIX_DATABASE_URL. Nothing is written --
the expressions are evaluated over a VALUES list.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

ROUTES = Path(__file__).resolve().parents[1] / "app" / "api" / "model_routes.py"
CLIENT = Path(__file__).resolve().parents[1] / "app" / "model" / "client.py"


def _test_handler() -> str:
    """The body of `test_model`, so assertions cannot match a sibling route."""
    src = ROUTES.read_text(encoding="utf-8")
    start = src.index("def test_model(")
    return src[start : src.index("\nclass SlotIn", start)]


# --------------------------------------------------------------------------- #
#  1. the demoting write is gone
# --------------------------------------------------------------------------- #

def test_the_unconditional_demotion_is_gone():
    body = _test_handler()
    # The exact shape that caused it. Substring, deliberately: any revival of
    # an unconditional CASE on :ok alone should fail here.
    assert "CASE WHEN :ok THEN 'active' ELSE 'proposed' END" not in body
    assert "is_active = :ok" not in body


def test_promotion_is_conditioned_on_approval_and_on_proposed():
    body = _test_handler()
    for guard in ("status = 'proposed'", "approval_status = 'approved'"):
        assert guard in body, guard
    # Both columns must carry the same condition, or they drift apart again.
    assert body.count("approval_status = 'approved'") >= 2


# --------------------------------------------------------------------------- #
#  2. a missing endpoint is an answer, not an AttributeError
# --------------------------------------------------------------------------- #

def test_probe_guards_a_missing_base_url():
    """`_post` does `base_url.rstrip("/")` on its first line."""
    src = CLIENT.read_text(encoding="utf-8")
    probe = src[src.index("def probe("): src.index("def _probe_", src.index("def probe("))]
    assert "if not base_url:" in probe
    assert '"ok": False' in probe


def test_probe_returns_rather_than_raises_without_an_endpoint():
    import sys

    sys.path.insert(0, str(ROUTES.parents[2]))
    from app.model.client import probe  # noqa: PLC0415

    out = probe(base_url=None, api_key="k", model_name="openai/gpt-oss-120b")
    assert out["ok"] is False
    assert "endpoint" in out["detail"].lower()
    # The old behaviour stored the traceback text as the reason.
    assert "AttributeError" not in out["detail"]


def test_the_route_falls_back_to_the_provider_endpoint():
    body = _test_handler()
    assert "PROVIDERS.get(row.provider)" in body


# --------------------------------------------------------------------------- #
#  3. the real SQL, over every state combination
# --------------------------------------------------------------------------- #

def _case_exprs() -> tuple[str, str]:
    """Lift both CASE expressions out of the route verbatim."""
    body = _test_handler()
    found = re.findall(
        r"(status|is_active) = (CASE\s+WHEN :ok.*?ELSE \w+ END)", body, re.S
    )
    exprs = {name: expr for name, expr in found}
    assert set(exprs) == {"status", "is_active"}, exprs
    # Strip the SQL comments the route interleaves; they carry no logic.
    clean = lambda e: re.sub(r"--[^\n]*", "", e)  # noqa: E731
    return clean(exprs["status"]), clean(exprs["is_active"])


@pytest.mark.skipif(
    not (os.environ.get("HELIX_DATABASE_URL") or os.environ.get("HELIX_MIGRATION_DATABASE_URL")),
    reason="HELIX_DATABASE_URL is not set; this section needs PostgreSQL.",
)
def test_every_state_transition_against_postgres():
    import sqlalchemy as sa  # noqa: PLC0415

    url = os.environ.get("HELIX_DATABASE_URL") or os.environ["HELIX_MIGRATION_DATABASE_URL"]
    status_expr, active_expr = _case_exprs()

    # (status, approval_status, is_active, ok) -> (expected status, expected is_active)
    cases = {
        # the repair path -- the ONLY move a test may make
        ("proposed", "approved", False, True): ("active", True),
        # a pending model may not skip the queue
        ("proposed", "pending", False, True): ("proposed", False),
        ("proposed", "rejected", False, True): ("proposed", False),
        # THE BUG: a failing probe on an approved, active model
        ("active", "approved", True, False): ("active", True),
        ("active", "approved", True, True): ("active", True),
        # a failed probe never moves anything
        ("proposed", "approved", False, False): ("proposed", False),
        ("proposed", "pending", False, False): ("proposed", False),
        # retirement states are untouched in both directions
        ("decommissioned", "approved", False, True): ("decommissioned", False),
        ("deprecated", "approved", True, False): ("deprecated", True),
    }

    eng = sa.create_engine(url, future=True)
    with eng.connect() as con:
        for (status, appr, is_active, ok), expected in cases.items():
            row = con.execute(
                sa.text(
                    # CAST(), not `::` -- SQLAlchemy's `text()` does not bind a
                    # parameter that is followed by `::`, and leaves the literal
                    # `:status` in the SQL for PostgreSQL to choke on.
                    f"SELECT {status_expr} AS s, {active_expr} AS a "
                    "  FROM (SELECT CAST(:status AS text) AS status, "
                    "               CAST(:appr AS text) AS approval_status, "
                    "               CAST(:is_active AS boolean) AS is_active) t"
                ),
                {"status": status, "appr": appr, "is_active": is_active, "ok": ok},
            ).one()
            assert (row.s, row.a) == expected, (
                f"status={status} approval={appr} is_active={is_active} ok={ok}: "
                f"got {(row.s, row.a)}, expected {expected}"
            )

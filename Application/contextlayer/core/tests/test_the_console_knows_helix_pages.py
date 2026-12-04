"""The console's page map and Helix's own must not drift.

`_AREA_ACTIONS` in `platform_routes.py` is the AUTHORITY: `/me/areas` resolves
against it and the rail hides an area from it. `HELIX_PAGES` in
`shell/lib/rbac.ts` is a projection of the same thing, because the console
talks to the control plane and cannot ask Helix.

Two copies of one fact is the shape this repository has been bitten by
repeatedly, so this is the same bargain `DUAL_CONTROL_ACTIONS` already makes
with the catalogue: the copy is allowed, and a test reads both and fails when
they disagree.

WHAT IS DELIBERATELY NOT ASSERTED. `HELIX_PAGES` also carries eleven
capabilities that gate no area — you do not lose the Lakes page for lacking
`concept.write`, you lose the Author button — so it is a SUPERSET on purpose.
What must hold is that every area exists in both and that nothing the console
claims gates a page actually does not.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]
RBAC = CORE.parents[1] / "frontend" / "src" / "shell" / "lib" / "rbac.ts"


def _console_pages() -> dict[str, list[str]]:
    """Parse `HELIX_PAGES` out of the TypeScript. Structural, not a JS engine."""
    src = RBAC.read_text(encoding="utf-8")
    block = src[src.index("const HELIX_PAGES"):]
    block = block[: block.index("\n]")]
    out: dict[str, list[str]] = {}
    for entry in re.finditer(r"area:\s*'([^']+)'.*?actions:\s*\[(.*?)\]", block, re.S):
        area, actions = entry.group(1), entry.group(2)
        out[area] = re.findall(r"'([^']+)'", actions)
    return out


def test_the_console_names_every_area_helix_has():
    from app.api.platform_routes import _AREA_ACTIONS

    console = _console_pages()
    assert console, "HELIX_PAGES could not be parsed out of rbac.ts"

    missing = set(_AREA_ACTIONS) - set(console)
    assert not missing, (
        f"Helix has areas the console cannot show: {sorted(missing)}. Their "
        f"page permission would be ungrantable through Access Control."
    )
    invented = set(console) - set(_AREA_ACTIONS)
    assert not invented, (
        f"the console lists pages Helix does not have: {sorted(invented)} — "
        f"ticking their page permission would grant access to nothing"
    )


def test_every_gating_action_is_shown_under_its_own_page():
    """An action an area is GATED on must appear under that page.

    Otherwise an operator revokes it from a page it is not listed under, and
    the page disappears with no visible cause.
    """
    from app.api.platform_routes import _AREA_ACTIONS

    console = _console_pages()
    for area, needed in _AREA_ACTIONS.items():
        shown = set(console.get(area, []))
        missing = set(needed) - shown
        assert not missing, (
            f"{area} is gated on {sorted(missing)}, which Access Control does "
            f"not list under that page"
        )


def test_the_page_permission_decides_where_one_exists():
    """`view_<area>_page` is the lever Access Control ticks. Where a binding
    carries page grants they are the answer — that is what makes "may not open
    Operations" expressible without revoking `pulse.operate`."""
    from app.api.platform_routes import _areas_for

    only_page = _areas_for(["helix.view_operations_page"])
    assert only_page["operations"] != "none", "a page grant alone opens nothing"
    assert only_page["lakes"] == "none", (
        "a binding with page grants reached an area it was not granted; the "
        "fallback is overriding the explicit refusal, which makes the "
        "checkbox decorative"
    )


def test_a_role_with_no_page_grants_still_works():
    """THE FALLBACK, and why it has to exist. A role seeded before migration
    0032, or one created by New Role and never given a page, would otherwise
    resolve to an empty rail — signed in, holding real capabilities, shown
    nothing."""
    from app.api.platform_routes import _areas_for

    areas = _areas_for(["helix.lake.read", "helix.queue.work"])
    assert areas["lakes"] != "none" and areas["work"] != "none", (
        "a role with capabilities but no page grants sees an empty rail"
    )

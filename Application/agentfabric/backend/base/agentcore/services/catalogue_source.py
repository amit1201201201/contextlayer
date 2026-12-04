"""Where does the model catalogue come from? DECO-09 / Gate DECO-G5.

    CATALOGUE_SOURCE=legacy   AgentCore's own model tables (today, default)
    CATALOGUE_SOURCE=dual     read BOTH, serve LEGACY, log every difference
    CATALOGUE_SOURCE=cp       serve the control plane's unified catalogue

Step 7, and the same seven-step pattern as everything else: in `dual` the user
sees exactly the list they see today, and we only learn.

WHY THE CATALOGUE NEEDS UNIFYING AT ALL. `platform_model_registry` is declared
THREE times -- backend (34 columns), model-service (28), guardrails-service
(27) -- with six columns present in only one copy. Until DECO-08 the three also
defaulted `environment` differently, and the DATABASE default was 'test', a
value the monolith's own enum {uat, prod} is not defined over. No microservice
runs migrations, so a Python default was the entire contract, and the copies
disagreed. Helix would have made it four.

THE SWITCH GOES IN fetch_registry_models_async, WHICH IS THE ONLY CHOKEPOINT.
Six call sites across api/model_registry.py and api/orchestrator.py all route
through that one function, so switching there covers the model-catalogue page,
the orchestrator's model picker and the three fallback paths at once. Switching
at the endpoint would leave the orchestrator's five reads on the old source --
the same mistake the DECO spec makes about the permission resolvers.

WHICH TABLE THE CONTROL PLANE SERVES: `platform_model_registry`, per decision
009 R1. `platform_model_groups` is from the superseded plan and was never
built; see platform/backend/app/api/catalogue.py for the full reasoning.

WHAT HAPPENS WHEN THE CONTROL PLANE IS DOWN: `legacy` is served and a separate
counter increments. Never an error, never an empty dropdown. An empty model
list is worse than a stale one -- it makes every agent unrunnable.

THE PROOF THAT OPENS GATE G5 is `agentcore_catalogue_dual_mismatch` reading
zero for a full release AND the catalogue page having actually been opened in
that window. `agentcore_catalogue_dual_agreed` is what says it was.
"""

from __future__ import annotations

import os
from collections import Counter
from typing import Awaitable, Callable

from loguru import logger

_counters: Counter[str] = Counter()

MISMATCH = "agentcore_catalogue_dual_mismatch"
UNAVAILABLE = "agentcore_catalogue_dual_unavailable"
AGREED = "agentcore_catalogue_dual_agreed"

# The fields compared in `dual`. NOT every field: the two systems legitimately
# carry different columns (that is the divergence being fixed), and diffing all
# of them would report a mismatch on every row forever. These are the ones the
# dropdown actually renders and the orchestrator actually selects on, so a
# difference here is a difference a USER would see.
COMPARED = ("id", "display_name", "provider", "environment", "is_active")


def catalogue_counters() -> dict[str, int]:
    """A snapshot. The Gate G5 proof is MISMATCH == 0 with AGREED > 0."""
    return dict(_counters)


def reset_catalogue_counters() -> None:
    _counters.clear()


def catalogue_source() -> str:
    """`legacy` unless deliberately changed. Read per call, so the flag takes
    effect without a restart."""
    value = os.getenv("CATALOGUE_SOURCE", "legacy").strip().lower()
    if value not in {"legacy", "dual", "cp"}:
        logger.warning(
            "CATALOGUE_SOURCE={!r} is not one of legacy|dual|cp; falling back "
            "to legacy", value)
        return "legacy"
    return value


def comparable(rows: list[dict]) -> set[tuple]:
    """Reduce both catalogues to the same comparable shape.

    Sorted tuples of COMPARED fields, as a SET: the two systems order
    differently (model-service by insertion, the control plane by
    display_name) and an ordering difference is not a catalogue difference.

    `str()` on every value because ids arrive as UUID objects from one side and
    strings from the other -- without it every row would differ and the gate
    could never open.
    """
    return {tuple(str(r.get(f)) for f in COMPARED) for r in (rows or [])}


def _describe(only_legacy: set[tuple], only_cp: set[tuple], limit: int = 3) -> str:
    def fmt(rows):
        return "; ".join(", ".join(r) for r in sorted(rows)[:limit]) or "(none)"
    return (f"only in AgentCore: {fmt(only_legacy)}"
            f"{' ...' if len(only_legacy) > limit else ''} | "
            f"only in control plane: {fmt(only_cp)}"
            f"{' ...' if len(only_cp) > limit else ''}")


async def resolve(
    legacy: Callable[[], Awaitable[list[dict]]],
    control_plane: Callable[[], Awaitable[list[dict]]] | None = None,
) -> list[dict]:
    """Resolve the model list under the current CATALOGUE_SOURCE.

    Both arguments are thunks so that in `legacy` -- the default, and every
    deployment today -- the control-plane call is never constructed, let alone
    made. The default costs one environment variable read.
    """
    mode = catalogue_source()
    if mode == "legacy" or control_plane is None:
        return await legacy()

    if mode == "cp":
        try:
            return await control_plane()
        except Exception as exc:  # noqa: BLE001 -- ANY failure falls back
            _counters[UNAVAILABLE] += 1
            logger.warning(
                "Control plane unavailable reading the catalogue: {}: {}. "
                "Serving AgentCore's list.",
                type(exc).__name__, str(exc)[:160])
            return await legacy()

    # dual: BOTH, serve legacy, count.
    legacy_rows = await legacy()
    try:
        cp_rows = await control_plane()
    except Exception as exc:  # noqa: BLE001
        _counters[UNAVAILABLE] += 1
        logger.warning(
            "Control plane unavailable comparing the catalogue: {}: {}. "
            "Serving AgentCore's list.",
            type(exc).__name__, str(exc)[:160])
        return legacy_rows

    a, b = comparable(legacy_rows), comparable(cp_rows)
    if a == b:
        _counters[AGREED] += 1
    else:
        _counters[MISMATCH] += 1
        # WARNING, not ERROR: in dual a difference is information, and one
        # ERROR per page load would drown the log it exists to inform.
        logger.warning(
            "Catalogue mismatch ({} legacy vs {} control plane): {}",
            len(a), len(b), _describe(a - b, b - a))
    return legacy_rows

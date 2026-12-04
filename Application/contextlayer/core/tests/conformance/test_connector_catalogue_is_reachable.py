"""Every registered connector has a tile, and every tile names a real connector.

**The two halves fail differently, and both fail quietly.**

A connector registered in `app/connect/_REGISTRY` with no tile in
`connectorCatalog.ts` is *unreachable*: the backend can drive it, the API will
answer for it, and nobody can pick it, because the wizard only offers what the
catalogue lists. Nothing errors. The connector simply stops existing as far as
a user is concerned.

That is not hypothetical. `5fa1ade5` repointed the `CSV/Excel Upload` tile from
`kind: 'files'` to `kind: 'tabular_files'` -- reasonable for a tile with that
name, since the two connectors genuinely differ: `tabular_files` parses ONE
delimited or Excel file into rows, while `files` walks a DIRECTORY of documents
and detects deletions between sweeps. But it left `files` ("Local Files &
Folders") registered with no way to reach it, and it was noticed only because
somebody remembered the tile had been there.

The reverse -- a tile whose `kind` names nothing -- fails later and louder: the
wizard runs to the test step and `get_connector()` raises `KeyError`, which the
route turns into `connector.unknown`. The tile looks live right up until it
does not.

Reading the catalogue as text is deliberate: it keeps the check on the Python
side, where the registry is, and needs no Node toolchain to run in CI.
"""
from __future__ import annotations

import pathlib
import re

from app.connect import _REGISTRY

CATALOGUE = (
    pathlib.Path(__file__).resolve().parents[4]
    / "frontend" / "src" / "contextlayer" / "lib" / "connectorCatalog.ts"
)


def _tile_kinds() -> set[str]:
    """The `kind` of every tile that has one.

    A tile with no `kind` is a roadmap placeholder -- greyed out, clicking it
    does nothing -- and is intentionally absent from the registry.
    """
    return set(re.findall(r"kind: *'([a-z_0-9]+)'", CATALOGUE.read_text(encoding="utf-8")))


def test_the_catalogue_file_is_where_we_think() -> None:
    # A moved file would make both assertions below vacuously pass.
    assert CATALOGUE.is_file(), f"connector catalogue not found at {CATALOGUE}"


def test_every_registered_connector_can_be_chosen() -> None:
    unreachable = sorted(set(_REGISTRY) - _tile_kinds())
    assert not unreachable, (
        "registered in app/connect but no tile in connectorCatalog.ts, so no "
        f"user can select them: {unreachable}"
    )


def test_every_tile_names_a_real_connector() -> None:
    dangling = sorted(_tile_kinds() - set(_REGISTRY))
    assert not dangling, (
        "connectorCatalog.ts offers tiles whose kind is not registered; the "
        f"wizard will fail at the test step with connector.unknown: {dangling}"
    )

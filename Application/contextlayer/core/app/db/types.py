"""Column types shared across the lineage.

Two things are worth stating up front, because both are easy to get subtly
wrong and neither fails loudly:

**The domains are real PostgreSQL domains, referenced by name.** They are
created by migration ``0000_helix_conventions`` as ``text`` +
``CHECK`` rather than native ``ENUM``, deliberately: adding a value to a PG enum
is cheap, but *removing or reordering* one is a table rewrite, and these
vocabularies — node types, event kinds, job states — evolve. Referencing the
domain (rather than redeclaring a CHECK per column) means the vocabulary is
defined once and every column that uses it moves together.

**Bitemporality is two clocks with two different granularities**, and that is
not an accident:

* *valid time* (``effective_from`` / ``effective_to``) is a **date** — when a
  fact was true in the business. Policies take effect on the 1st of April, not
  at 09:14:22.
* *record time* (``recorded_from`` / ``recorded_to``) is a **timestamptz** —
  when the Lake came to believe it. Supersession happens at an instant, and a
  frozen product version pins to one.

Storing valid time as a timestamp invites callers to compare it against
``now()`` and get answers that drift by a timezone.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import Dialect, String, types
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID

# --------------------------------------------------------------------------- #
#  UUID — native, always. `as_uuid=True` so the application deals in uuid.UUID
#  and never in strings that can silently compare unequal across formats.
# --------------------------------------------------------------------------- #
UUIDType = PG_UUID(as_uuid=True)

# jsonb, never json: jsonb stores keys sorted and deduped, which is what makes
# helix_digest_json() reproducible for manifests, dossiers and the ledger chain.
JSONBType = JSONB


class Ltree(types.UserDefinedType):
    """``ltree`` — the scope path.

    Workspace, lake and product scoping is an ltree **prefix predicate**
    evaluated in the repository layer, not in RLS. RLS answers "which org?";
    this answers "which part of that org?", and conflating them is how a Finance
    creator ends up able to read an HR lake inside the same tenant.
    """

    cache_ok = True

    def get_col_spec(self, **kw: Any) -> str:  # noqa: D102
        return "ltree"

    def bind_processor(self, dialect: Dialect):
        def process(value):
            return str(value) if value is not None else None

        return process

    def result_processor(self, dialect: Dialect, coltype):
        def process(value):
            return str(value) if value is not None else None

        return process


class _Domain(types.TypeDecorator):
    """A column backed by a named PostgreSQL domain.

    The domain carries the CHECK, so the vocabulary lives in exactly one place
    and a new value is a single migration rather than a sweep across every
    column that happens to use it.
    """

    impl = String
    cache_ok = True
    domain_name: str = ""

    def load_dialect_impl(self, dialect: Dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(_NamedDomain(self.domain_name))
        return dialect.type_descriptor(String())


class _NamedDomain(types.UserDefinedType):
    cache_ok = True

    def __init__(self, name: str) -> None:
        self.name = name

    def get_col_spec(self, **kw: Any) -> str:  # noqa: D102
        return self.name


class StageT(_Domain):
    """``dev`` | ``uat`` | ``prod`` — **on a product version, never on a lake.**

    THREE ENVIRONMENTS, and there were never more. ``test`` was admitted here
    too, but it was not a fourth environment: it was UAT-before-approval, a
    release state wearing an environment's clothes. That state is now
    ``ProductVersion.approved_at``, and the domain no longer accepts the word.

    A Context Lake has no environments; it is the project-level container,
    curated continuously in place. ``dev`` is the Lake's own working compile —
    unversioned and continuously rebuilt — not a separate copy of anything. A
    frozen version occupies only ``uat`` or ``prod``; ``dev`` remains legal on
    the domain because a consumption grant may name it.

    The shipped pack indexes ``concepts (…, stage, …)``, which is defect #2 of
    the five: ``concepts`` has no such column, and correctly so.
    """

    domain_name = "helix_stage_t"


class SensitivityT(_Domain):
    domain_name = "helix_sensitivity_t"


class DataClassT(_Domain):
    """``content`` | ``operational_metadata``.

    The split decides what may cross a region boundary and what may reach the
    trace store. A column mislabelled ``operational_metadata`` that actually
    carries content reclassifies its whole table, which is why the CI view
    asserts no content column appears on a control-plane relation.
    """

    domain_name = "helix_data_class_t"


class ScopeTypeT(_Domain):
    domain_name = "helix_scope_type_t"


class LifecycleT(_Domain):
    """``draft`` | ``active`` | ``retired`` — per concept.

    ``in_review`` is gone: it is the proposal's state, not the concept's.
    ``published`` is gone too, because publication is a **product-level** act.
    A product version includes only ``active`` concepts; drafts are excluded
    from the candidate and do not fail coverage.
    """

    domain_name = "helix_lifecycle_t"


class CertificationT(_Domain):
    """``uncertified`` | ``steward_verified`` | ``certified``.

    An **orthogonal quality axis**, not a lifecycle state — a retired concept
    can still be certified, and an active one need not be.
    """

    domain_name = "helix_certification_t"


class SemverT(_Domain):
    domain_name = "helix_semver_t"


class PctT(_Domain):
    impl = types.Numeric
    domain_name = "helix_pct_t"


class EmbeddingDimT(_Domain):
    impl = types.Integer
    domain_name = "helix_embedding_dim_t"


#: The platform embedding contract. pgvector needs a fixed dimension to build an
#: index, and registered models differ (1536 / 1024 / 3072). Every registry entry
#: with ``kind='embedding'`` declares 1536 — native Matryoshka truncation where
#: the provider supports it, a projection matrix where it does not. 3072 exists
#: as a documented escape hatch for one high-fidelity model behind the Graph API.
EMBEDDING_DIM = 1536
EMBEDDING_DIM_ESCAPE_HATCH = 3072

#: WIDTH -> COLUMN. The one place that knows where a vector of a given width
#: lives, because every read must resolve it the same way every write did.
#:
#: `halfvec` is fixed-width and an HNSW index needs a fixed width, so a single
#: column cannot hold two. A model that returns 2048 -- and refuses to truncate,
#: as `nvidia/nemotron-3-embed-1b` does with "dimensions must be one of 2048" --
#: therefore could not be indexed at all, and Compose degraded to lexical
#: retrieval. Migration 0077 gave that width its own column.
#:
#: VECTORS OF DIFFERENT WIDTHS NEVER MEET, and that is the point rather than a
#: limitation: a 1536 vector and a 2048 vector are not comparable, and a query
#: that mixed them would rank confidently on nothing. Partitioning by column
#: makes the mistake unrepresentable instead of merely discouraged.
EMBEDDING_COLUMNS: dict[int, str] = {
    1536: "embedding",
    2048: "embedding_2048",
}


def embedding_column(dim: int | None) -> str:
    """The column a vector of this width belongs in.

    Raises rather than defaulting. A wrong column silently writes vectors that
    can never be retrieved -- the row is there, the index is there, and nothing
    ever matches it -- which is far worse to diagnose than a refusal at the
    point of the mistake.
    """
    try:
        return EMBEDDING_COLUMNS[int(dim or 0)]
    except (KeyError, TypeError, ValueError):
        supported = ", ".join(str(d) for d in sorted(EMBEDDING_COLUMNS))
        msg = (f"No column stores {dim}-dimensional embeddings. "
               f"This deployment stores: {supported}.")
        raise ValueError(msg) from None

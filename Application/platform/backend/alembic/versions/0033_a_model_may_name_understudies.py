"""A registration may name the models to try when its own is unavailable.

OpenRouter's `/chat/completions` accepts a `models` ARRAY as well as a `model`
string. Given an array it tries them in order and serves the first that
answers, so a model whose provider is down, rate-limited or refusing on
moderation grounds is routed around INSIDE A SINGLE REQUEST -- no client-side
retry loop, no second round trip:

    {"models": ["nvidia/nemotron-3-ultra-550b-a55b:free",
                "minimax/minimax-m3:free"]}

WHY THIS IS WORTH A COLUMN
--------------------------
Two failures already seen on this deployment would have been absorbed by it:

  * `nvidia/nemotron-3-ultra-550b-a55b:free` is served from a SINGLE endpoint
    that intermittently drops out, returning a 404 that no generic retry policy
    treats as transient, because for every other API a 404 is permanent. It
    failed three times, then answered six times running, with nothing changed.

  * A per-minute rate limit on ONE model, while a dozen other free models sat
    idle.

WHAT IT DOES NOT FIX, AND THE DISTINCTION MATTERS
-------------------------------------------------
OpenRouter's free-tier DAILY cap -- `free-models-per-day`, 50 requests -- is
counted against the ACCOUNT, across every `:free` model at once. Falling back
from one free model to another does not find a fresh allowance, because there
is only one allowance. This routes around a busy or broken MODEL; it does not
route around a spent KEY, which `model/client._quota_is_spent` already refuses
to retry.

WHY HERE AND NOT IN THE HELIX LINEAGE
-------------------------------------
`helix_models` is a VIEW over this table -- one registry serves both products
(see the `products` column). The column therefore belongs to the registry, and
the Helix migration that follows only republishes the view over it.

ORDERED, AND NOT A SET. `text[]` preserves the order the operator chose, which
is the entire content of a preference list.

Revision ID: 0033_understudies
Revises: 0032_openrouter_provider
"""

from __future__ import annotations

from alembic import op

revision = "0033_understudies"
down_revision = "0032_openrouter_provider"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE platform_model_registry "
        "  ADD COLUMN IF NOT EXISTS fallback_models text[]"
    )

    # EMPTY AND NULL MEAN THE SAME THING -- "no understudies" -- and two ways
    # to say it is one way too many for a column every call site must check.
    # NULL is the one that survives: it is what every existing row holds and
    # what an INSERT that ignores this column writes.
    op.execute("ALTER TABLE platform_model_registry "
               "  DROP CONSTRAINT IF EXISTS ck_platform_model_fallbacks_not_empty")
    op.execute(
        "ALTER TABLE platform_model_registry "
        "  ADD CONSTRAINT ck_platform_model_fallbacks_not_empty "
        "  CHECK (fallback_models IS NULL OR cardinality(fallback_models) > 0)"
    )

    # A MODEL IS NOT ITS OWN UNDERSTUDY. The primary is prepended to the array
    # at call time, so naming it here would send it twice and spend a fallback
    # slot re-asking the model that just failed.
    op.execute("ALTER TABLE platform_model_registry "
               "  DROP CONSTRAINT IF EXISTS ck_platform_model_fallbacks_exclude_self")
    op.execute(
        "ALTER TABLE platform_model_registry "
        "  ADD CONSTRAINT ck_platform_model_fallbacks_exclude_self "
        "  CHECK (fallback_models IS NULL "
        "      OR NOT (model_name = ANY(fallback_models)))"
    )


def downgrade() -> None:
    for name in ("ck_platform_model_fallbacks_not_empty",
                 "ck_platform_model_fallbacks_exclude_self"):
        op.execute(f"ALTER TABLE platform_model_registry DROP CONSTRAINT IF EXISTS {name}")
    op.execute("ALTER TABLE platform_model_registry "
               "  DROP COLUMN IF EXISTS fallback_models")

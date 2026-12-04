"""OpenRouter joins the sanctioned providers.

`platform_model_registry.provider` carries a CHECK listing every provider the
shared registry accepts, and both products read that one table. A provider key
absent from it passes every screen, reaches the vault with the customer's API
key, and then fails at INSERT -- which is the exact failure `model_routes`
documents for `openai_compatible`:

    `custom`, NOT `openai_compatible`. The shared table's provider CHECK
    sanctions `custom` and never sanctioned `openai_compatible` -- the old key
    passed every screen and failed at INSERT, after the API key had already
    reached the vault.

So the constraint is widened FIRST, before anything can offer the option.

Why OpenRouter is its own key rather than `custom`. It is a single, named
service with one base URL, its own key format and its own catalogue -- so it
can carry a default endpoint, suggested models and a key hint, none of which
`custom` can, because `custom` is deliberately "whatever the customer is
running". Registering OpenRouter as `custom` would work and would make the
registry unable to say which of a tenant's endpoints is OpenRouter.

Revision ID: 0032_openrouter_provider

KEPT UNDER 32 CHARACTERS -- `alembic_version_platform.version_num` is
varchar(32), and a longer id applies every statement and then fails on the
bookkeeping UPDATE, naming the version table rather than the length.
Revises: 0031_admin_promotes_own
"""

from __future__ import annotations

from alembic import op

revision = "0032_openrouter_provider"
down_revision = "0031_admin_promotes_own"
branch_labels = None
depends_on = None

CONSTRAINT = "ck_platform_model_registry_provider"

#: The full list, restated. A CHECK cannot be extended in place -- it is
#: dropped and re-added -- so the complete set is written here rather than
#: assembled from the old definition, which would make this migration depend on
#: parsing whatever the database happens to hold.
PROVIDERS = (
    "openai", "azure_openai", "anthropic", "vertex", "bedrock", "mistral",
    "self_hosted", "groq", "google", "cohere", "together", "fireworks",
    "deepseek", "xai", "ollama", "huggingface", "custom",
    "openrouter",
)


def _apply(providers: tuple[str, ...]) -> None:
    allowed = ", ".join(f"'{p}'" for p in providers)
    op.execute(f"ALTER TABLE platform_model_registry "
               f"DROP CONSTRAINT IF EXISTS {CONSTRAINT}")
    op.execute(
        f"ALTER TABLE platform_model_registry "
        f"  ADD CONSTRAINT {CONSTRAINT} CHECK (provider IN ({allowed}))"
    )


def upgrade() -> None:
    _apply(PROVIDERS)


def downgrade() -> None:
    # Any row already registered under the new key would violate the narrower
    # CHECK, so it is retired to `custom` -- the schema's own name for "an
    # OpenAI-compatible endpoint we have no first-class key for". The
    # registration keeps working; only the label it carries is coarser.
    op.execute("UPDATE platform_model_registry SET provider = 'custom' "
               " WHERE provider = 'openrouter'")
    _apply(tuple(p for p in PROVIDERS if p != "openrouter"))

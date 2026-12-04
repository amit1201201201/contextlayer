"""The governed ontology profile — per product, and empty of domain content.

**This table ships no domain.** `domain`, `purpose`, `intended_decisions` and
the rest are FIELDS A STEWARD FILLS, never values the platform supplies. That is
the whole distinction: a generic product carries the *shape* of an ontology
requirements specification and knows nothing about payroll, healthcare or
anything else. A vertical is a customer's row in this table, not a module in
this repository.

The shape follows the classical ontology-engineering requirements spec (name,
purpose, scope, competency questions, stakeholders, use cases, domain), which is
also what Semantica's `RequirementsSpec` models — a dataclass whose `domain` is a
string the caller sets.

**Every column here already has a hardcoded default somewhere in the engine.**
That is what makes this worth a table rather than a form: it does not ask a
steward for new information, it lets them *override* decisions the platform is
currently making silently and identically for every customer —

* `allowed_predicates` narrows `engine._allowed_verbs`, which today offers every
  registry verb legal between two Entities;
* `default_language` / `locales` decide what a label with no language tag means;
* `naming_conventions` govern the title the engine proposes for `rx_hdr`;
* `identity_rules` decide when two records are one thing, which
  `overlap.IDENTIFIER_RANK` currently answers by a fixed ranking.

So an empty profile changes nothing, and that is deliberate: the frontend grows
no inputs, the build asks nothing, and a product that never opens this screen
behaves exactly as it does today.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0033_ontology_profile"
down_revision = "0032_snapshot_product_scope"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()

    conn.exec_driver_sql(
        """
        CREATE TABLE IF NOT EXISTS helix_ontology_profiles (
            id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            org_id             uuid        NOT NULL,
            lake_id            uuid        NOT NULL,
            -- NULL is the lake's shared profile; set is a product's own. Same
            -- overlay as every other scoped table: a product inherits the
            -- lake's answers until it states its own.
            product_id         uuid            NULL,

            -- ---- what this ontology is FOR -------------------------------- #
            -- Free text, and deliberately so. A closed vocabulary of domains
            -- would be this platform deciding which industries exist.
            domain             text            NULL,
            subdomain          text            NULL,
            purpose            text            NULL,
            scope              text            NULL,
            -- [{decision, why}] — the questions this product exists to answer.
            -- Distinct from competency questions, which TEST that it can.
            intended_decisions jsonb       NOT NULL DEFAULT '[]'::jsonb,
            stakeholders       jsonb       NOT NULL DEFAULT '[]'::jsonb,
            -- [{name, url, note}] — ISO, FIBO, SNOMED, an internal standard.
            -- Named by the customer; none is shipped.
            reference_standards jsonb      NOT NULL DEFAULT '[]'::jsonb,

            -- ---- how it should be MODELLED -------------------------------- #
            -- Registry keys the engine may propose. Empty = every verb the
            -- registry permits, which is today's behaviour.
            allowed_predicates jsonb       NOT NULL DEFAULT '[]'::jsonb,
            -- {singular_titles: bool, expand_acronyms: bool, case: "...", ...}
            naming_conventions jsonb       NOT NULL DEFAULT '{}'::jsonb,
            -- [{entity, keys: [...], normalisation: "...", within: "..."}]
            -- WHEN TWO RECORDS ARE ONE THING. Proposed, never applied silently:
            -- identity is the decision with the largest blast radius in the
            -- platform, and a wrong merge is far harder to undo than a missed
            -- one.
            identity_rules     jsonb       NOT NULL DEFAULT '[]'::jsonb,
            -- Associative classes: relationships that carry their own
            -- attributes and therefore deserve to be entities. `auto` lets the
            -- engine PROPOSE them from schema shape; nothing is ever applied.
            associative_policy text        NOT NULL DEFAULT 'auto',

            -- ---- language and privacy ------------------------------------- #
            default_language   text        NOT NULL DEFAULT 'en',
            locales            jsonb       NOT NULL DEFAULT '[]'::jsonb,
            privacy_policy     jsonb       NOT NULL DEFAULT '{}'::jsonb,

            -- ---- governance ----------------------------------------------- #
            -- A profile is authored and reviewed like anything else. `draft`
            -- does not constrain the engine; `active` does. So writing a
            -- profile cannot change what a build produces until somebody
            -- approves it.
            state              text        NOT NULL DEFAULT 'draft',
            approved_by        uuid            NULL,
            approved_at        timestamptz     NULL,
            created_by         uuid            NULL,

            data_class         text        NOT NULL DEFAULT 'operational_metadata',
            created_at         timestamptz NOT NULL DEFAULT now(),
            updated_at         timestamptz     NULL,

            CONSTRAINT uq_helix_ontology_profiles_org_id UNIQUE (org_id, id),
            CONSTRAINT ck_helix_ontology_profiles_state CHECK (
                state IN ('draft','active','superseded')),
            CONSTRAINT ck_helix_ontology_profiles_associative CHECK (
                associative_policy IN ('auto','manual','off')),
            CONSTRAINT ck_helix_ontology_profiles_approved CHECK (
                (approved_at IS NULL) = (approved_by IS NULL)),
            -- An active profile has been approved by somebody. Otherwise
            -- "active" would mean "written", and the review would be optional
            -- in the one place it constrains what the engine proposes.
            CONSTRAINT ck_helix_ontology_profiles_active_is_approved CHECK (
                state <> 'active' OR approved_at IS NOT NULL)
        );

        -- ONE active profile per layer. product_id is in the key, so NULLS NOT
        -- DISTINCT: without it two lake-shared profiles stop colliding and the
        -- engine silently picks one.
        CREATE UNIQUE INDEX IF NOT EXISTS uq_helix_ontology_profiles_active
            ON helix_ontology_profiles (org_id, lake_id, product_id)
            NULLS NOT DISTINCT
            WHERE state = 'active';

        ALTER TABLE helix_ontology_profiles
            DROP CONSTRAINT IF EXISTS fk_ontology_profiles_lake_id;
        ALTER TABLE helix_ontology_profiles
            ADD CONSTRAINT fk_ontology_profiles_lake_id
            FOREIGN KEY (org_id, lake_id) REFERENCES helix_lakes (org_id, id)
            ON DELETE CASCADE;

        ALTER TABLE helix_ontology_profiles
            DROP CONSTRAINT IF EXISTS fk_ontology_profiles_product_id;
        ALTER TABLE helix_ontology_profiles
            ADD CONSTRAINT fk_ontology_profiles_product_id
            FOREIGN KEY (org_id, product_id)
            REFERENCES helix_context_products (org_id, id) ON DELETE CASCADE;
        """
    )

    op.execute("SELECT helix_apply_tenancy('helix_ontology_profiles'::regclass)")

    op.execute(
        """
        COMMENT ON TABLE helix_ontology_profiles IS
        'The governed ontology requirements specification, per layer. Ships NO '
        'domain content: every field is authored by a steward. Each column '
        'overrides a decision the engine currently makes by a hardcoded '
        'default, so an absent profile changes nothing and the build asks '
        'nothing.'
        """
    )

    granted = conn.execute(sa.text("SELECT helix_reconcile_grants()")).scalar_one()
    if not granted:
        raise RuntimeError(
            "helix_reconcile_grants() touched no relations after 0033; the "
            "tenancy conventions pack is not installed on this database."
        )


def downgrade() -> None:
    op.get_bind().exec_driver_sql("DROP TABLE IF EXISTS helix_ontology_profiles;")

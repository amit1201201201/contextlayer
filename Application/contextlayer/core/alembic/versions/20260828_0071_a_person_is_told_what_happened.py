"""A person is told what happened, and can put it away.

**The bell had nothing behind it.** It carried a hardcoded dot and no handler,
because Helix has no notifications table — so the one signal the top bar shows
was decoration. AgentCore has had `agentcore_approval_notification` since its
approval flow shipped, and this is the same idea in Helix's vocabulary.

WHY NOT DERIVE IT FROM THE LEDGER. The ledger already records most of these
events, and reading it would need no new writes. Two things stop it. It is
ORG-WIDE and append-only, so "which of these is mine" and "I have dealt with
this one" have nowhere to live — dismissal is per person and the ledger may
never be written to. And the ledger records what the SYSTEM did, in the
system's words; a notification is addressed to somebody, in theirs. Deriving
one from the other would mean a translation table from event type to sentence,
maintained beside the ledger and drifting from it.

THE UNIQUE CONSTRAINT IS THE DESIGN, and it is AgentCore's. One row per
(recipient, kind, subject): re-notifying the same person about the same thing
UPDATES rather than appends, so a product submitted, withdrawn and submitted
again is one line in the bell instead of three. Without it the panel fills with
the same sentence and people stop reading it, which is the failure mode a
notification system has.

READ, NOT DELETED, when somebody dismisses one. `read_at` is set and the row
stays: "what was this person told, and when did they see it" is a question an
access review asks, and a DELETE answers it with silence. The trash button
clears the panel by marking every row read, not by removing them.

Revision ID: 0071_a_person_is_told
Revises: 0070_verbs_await_approval
"""
import sqlalchemy as sa
from alembic import op

revision = "0071_a_person_is_told"
down_revision = "0070_verbs_await_approval"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS helix_notifications (
            id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            org_id         uuid NOT NULL DEFAULT helix_current_org(),

            -- WHO IS BEING TOLD. A principal id, matching every other
            -- actor column in this schema. No foreign key: principals live in
            -- `platform_principals`, which is the control plane's table and
            -- carries its own lifecycle -- a cross-product FK would make
            -- deprovisioning somebody in one product fail on rows in another.
            recipient_user_id uuid NOT NULL,

            -- WHAT HAPPENED, as an event key rather than a rendered sentence.
            -- `lake.created`, `product.submitted`, `release.approved`. The
            -- title below is what a person reads; this is what a filter or a
            -- future preference ("mute model changes") would match on, and
            -- deriving it back out of the sentence is not possible.
            kind           text NOT NULL,

            -- WHAT IT IS ABOUT. Free text rather than a CHECK: this table
            -- names things across four subsystems and a constraint here would
            -- have to be edited by every one of them.
            subject_type   text NOT NULL,
            subject_id     text NOT NULL,

            title          text NOT NULL,
            -- Where to go. NULL is legitimate -- something happened and there
            -- is nowhere useful to send them.
            link           text,

            created_at     timestamptz NOT NULL DEFAULT now(),
            -- NULL means unread. A boolean plus a timestamp is two columns
            -- that can disagree, and the pair has already been wrong once in
            -- this schema.
            read_at        timestamptz,

            CONSTRAINT uq_helix_notifications_recipient_subject
                UNIQUE (org_id, recipient_user_id, kind, subject_type, subject_id)
        );

        -- THE ONE READ THIS TABLE SERVES: the newest unread for one person.
        -- Partial on unread, because a bell asks only that question and the
        -- read rows are kept for the record rather than for this index.
        CREATE INDEX IF NOT EXISTS ix_helix_notifications_unread
            ON helix_notifications (org_id, recipient_user_id, created_at DESC)
         WHERE read_at IS NULL;

        CREATE INDEX IF NOT EXISTS ix_helix_notifications_recipient
            ON helix_notifications (org_id, recipient_user_id, created_at DESC);
        """
    )

    op.execute("SELECT helix_apply_tenancy('helix_notifications'::regclass)")

    op.execute(
        """
        COMMENT ON TABLE helix_notifications IS
        'What a person has been told, and whether they have seen it. One row '
        'per (recipient, kind, subject) so a repeated event updates rather '
        'than appends. Dismissal sets read_at; rows are never deleted, because '
        '"what was this person told" is a question an access review asks.'
        """
    )

    granted = conn.execute(sa.text("SELECT helix_reconcile_grants()")).scalar_one()
    if not granted:
        raise RuntimeError(
            "helix_reconcile_grants() touched no relations after 0071; the "
            "tenancy conventions pack is not installed on this database."
        )


def downgrade() -> None:
    op.get_bind().exec_driver_sql("DROP TABLE IF EXISTS helix_notifications;")

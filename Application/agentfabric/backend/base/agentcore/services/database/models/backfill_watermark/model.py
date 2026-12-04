from datetime import datetime, timezone

from sqlmodel import Field, SQLModel


class BackfillWatermark(SQLModel, table=True):
    """How far each one-shot backfill got. DECO-01.6.

    Standing rule 2: NO MIGRATION IN THIS PROGRAMME CARRIES A DATA BACKFILL.
    `_create_db_and_tables` fires on the first boot of every release that adds
    a table; the migration then hits DuplicateTable, and both recovery paths
    respond by stamping every intervening revision applied WITHOUT RUNNING IT.
    A backfill living inside a migration is therefore a backfill that can be
    silently skipped.

    So backfills are separate, idempotent, one-shot Jobs, and this is what they
    resume from. Four of them arrive with Gate G2: user.org_id,
    user.platform_person_id, organization.platform_org_id and
    department.platform_scope_id.

    `last_id` rather than a timestamp on purpose: a repository-wide grep for
    `onupdate` across services/database/models/ returns ZERO, so no column in
    this product maintains its own updated_at. A "changed since" watermark
    would silently miss rows.
    """

    __tablename__ = "agentcore_backfill_watermark"

    job_name: str = Field(primary_key=True, max_length=128)
    last_id: str | None = Field(default=None, nullable=True, max_length=64)
    last_run_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc), nullable=False)
    rows_done: int = Field(default=0, nullable=False)
    completed: bool = Field(default=False, nullable=False)

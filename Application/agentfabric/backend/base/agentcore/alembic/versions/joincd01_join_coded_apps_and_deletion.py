"""Join the coded-apps chain and the deletion chain, which forked at mcpprod0002.

    mcpprod0002 ─┬─ codedapp0001 ... codedapp0006                                    (dev_helix_agentcore)
                 └─ agentdel0001 ── agentdel0002 ── usr0001 ── usr0002 ── orgsusp01 ── usr0003   (backup)

A join, not a change: re-parenting either side would break every database that applied it as a child of
mcpprod0002. They touch different schema -- the agentcore_coded_app* tables (and a coded_app column on
agentcore_trigger_config) on one side; the deletion-request, audit and org-suspension tables, the membership views
and the person functions on the other.

Revision ID: joincd01
Revises: codedapp0006, usr0003
"""
from __future__ import annotations

revision = "joincd01"
down_revision = ("codedapp0006", "usr0003")
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Join only -- no schema change."""


def downgrade() -> None:
    """Join only -- no schema change."""

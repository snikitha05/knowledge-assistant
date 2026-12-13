"""My documents (private per-user uploads) and demo accounts from Sign up (Step 9b)

- documents.owner_id / ingestion_jobs.owner_id: NULL = company document, else the owner.
- The file name is unique among company documents, and per owner among private ones.
- users.is_demo / users.expires_at for accounts made with Sign up.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-13

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _owner_column() -> sa.Column:
    return sa.Column(
        "owner_id",
        postgresql.UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
    )


def upgrade() -> None:
    op.add_column("documents", _owner_column())
    op.create_index("ix_documents_owner_id", "documents", ["owner_id"])
    op.add_column("ingestion_jobs", _owner_column())
    op.create_index("ix_ingestion_jobs_owner_id", "ingestion_jobs", ["owner_id"])

    op.drop_index("ix_documents_filename", table_name="documents")
    op.create_index("ix_documents_filename", "documents", ["filename"])
    op.create_index("uq_documents_company_filename", "documents", ["filename"], unique=True,
                    postgresql_where=sa.text("owner_id IS NULL"))  # fmt: skip
    op.create_index("uq_documents_owner_filename", "documents", ["owner_id", "filename"],
                    unique=True, postgresql_where=sa.text("owner_id IS NOT NULL"))  # fmt: skip

    op.add_column("users", sa.Column("is_demo", sa.Boolean(), nullable=False,
                                     server_default=sa.text("false")))  # fmt: skip
    op.add_column("users", sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "expires_at")
    op.drop_column("users", "is_demo")
    # Private documents cannot keep a globally unique file name: remove them first.
    op.execute("DELETE FROM documents WHERE owner_id IS NOT NULL")
    op.drop_index("uq_documents_owner_filename", table_name="documents")
    op.drop_index("uq_documents_company_filename", table_name="documents")
    op.drop_index("ix_documents_filename", table_name="documents")
    op.create_index("ix_documents_filename", "documents", ["filename"], unique=True)
    op.drop_index("ix_ingestion_jobs_owner_id", table_name="ingestion_jobs")
    op.drop_column("ingestion_jobs", "owner_id")
    op.drop_index("ix_documents_owner_id", table_name="documents")
    op.drop_column("documents", "owner_id")

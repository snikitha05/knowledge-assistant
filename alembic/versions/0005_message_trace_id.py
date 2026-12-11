"""trace ID on answers (Langfuse / OpenTelemetry), so feedback can be attached to the trace

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-11

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("messages", sa.Column("trace_id", sa.String(64), nullable=True))
    op.create_index("ix_messages_trace_id", "messages", ["trace_id"])


def downgrade() -> None:
    op.drop_index("ix_messages_trace_id", table_name="messages")
    op.drop_column("messages", "trace_id")

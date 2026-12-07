"""추천 요청·추천 책 테이블

Revision ID: 0001
Revises:
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "recommendation_request",
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("age_group", sa.Text(), nullable=False),
        sa.Column("kdc", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("page_range", sa.Text(), nullable=False),
        sa.Column("concern", sa.Text(), nullable=True),
        sa.Column("selection", sa.Text(), nullable=True),
        sa.Column("embedding_model", sa.Text(), nullable=True),
        sa.Column("llm_model", sa.Text(), nullable=True),
        sa.Column("result_count", sa.Integer(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("degraded", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.CheckConstraint(
            "selection in ('embedding', 'loan_order')",
            name=op.f("ck_recommendation_request_selection"),
        ),
        sa.PrimaryKeyConstraint("request_id", name=op.f("pk_recommendation_request")),
    )
    op.create_table(
        "recommendation_item",
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("rank", sa.Integer(), nullable=False),
        sa.Column("isbn", sa.Text(), nullable=False),
        sa.Column("score", sa.Float(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("reason_type", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "reason_type in ('llm', 'template')",
            name=op.f("ck_recommendation_item_reason_type"),
        ),
        sa.ForeignKeyConstraint(
            ["request_id"],
            ["recommendation_request.request_id"],
            name=op.f("fk_recommendation_item_request_id_recommendation_request"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("request_id", "rank", name=op.f("pk_recommendation_item")),
        sa.UniqueConstraint(
            "request_id", "isbn", name=op.f("uq_recommendation_item_request_id_isbn")
        ),
    )


def downgrade() -> None:
    op.drop_table("recommendation_item")
    op.drop_table("recommendation_request")

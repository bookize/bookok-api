"""피드백·링크 클릭 테이블

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-06
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "recommendation_feedback",
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("isbn", sa.Text(), nullable=False),
        sa.Column("vote", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "vote in ('like', 'already_read', 'dislike')",
            name=op.f("ck_recommendation_feedback_vote"),
        ),
        sa.ForeignKeyConstraint(
            ["request_id", "isbn"],
            ["recommendation_item.request_id", "recommendation_item.isbn"],
            name=op.f("fk_recommendation_feedback_request_id_isbn_recommendation_item"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("request_id", "isbn", name=op.f("pk_recommendation_feedback")),
    )
    op.create_table(
        "recommendation_click",
        sa.Column("click_id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("isbn", sa.Text(), nullable=False),
        sa.Column("target", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("target in ('buy')", name=op.f("ck_recommendation_click_target")),
        sa.ForeignKeyConstraint(
            ["request_id", "isbn"],
            ["recommendation_item.request_id", "recommendation_item.isbn"],
            name=op.f("fk_recommendation_click_request_id_isbn_recommendation_item"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("click_id", name=op.f("pk_recommendation_click")),
    )


def downgrade() -> None:
    op.drop_table("recommendation_click")
    op.drop_table("recommendation_feedback")

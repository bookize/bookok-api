"""고민만 받는 추천: 요청 조건 컬럼 null 허용, search_order 허용, 프로필 테이블

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_SELECTION = op.f("ck_recommendation_request_selection")


def upgrade() -> None:
    # 예전 행의 연령·분야·분량은 그대로 두고, 새 행은 null로 쓴다.
    for name in ("age_group", "kdc", "page_range"):
        op.alter_column("recommendation_request", name, nullable=True)
    op.drop_constraint(_SELECTION, "recommendation_request", type_="check")
    op.create_check_constraint(
        _SELECTION,
        "recommendation_request",
        "selection in ('embedding', 'llm_rerank', 'loan_order', 'search_order')",
    )
    op.create_table(
        "recommendation_profile",
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("gender", sa.Text(), nullable=False),
        sa.Column("age_group", sa.Text(), nullable=False),
        sa.Column("email", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "gender in ('female', 'male', 'none')",
            name=op.f("ck_recommendation_profile_gender"),
        ),
        sa.CheckConstraint(
            "age_group in ('8', '14', '20', '30', '40', '50', '60')",
            name=op.f("ck_recommendation_profile_age_group"),
        ),
        sa.ForeignKeyConstraint(
            ["request_id"],
            ["recommendation_request.request_id"],
            name=op.f("fk_recommendation_profile_request_id_recommendation_request"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("request_id", name=op.f("pk_recommendation_profile")),
    )


def downgrade() -> None:
    # 고민만 받은 뒤 쓴 행(조건 null·search_order)은 예전 스키마에 맞지 않아 지운다.
    # 책·피드백·클릭·프로필 행은 FK CASCADE로 함께 지워진다.
    op.drop_table("recommendation_profile")
    op.execute(
        "DELETE FROM recommendation_request"
        " WHERE age_group IS NULL OR kdc IS NULL OR page_range IS NULL"
        " OR selection = 'search_order'"
    )
    op.drop_constraint(_SELECTION, "recommendation_request", type_="check")
    op.create_check_constraint(
        _SELECTION,
        "recommendation_request",
        "selection in ('embedding', 'llm_rerank', 'loan_order')",
    )
    for name in ("age_group", "kdc", "page_range"):
        op.alter_column("recommendation_request", name, nullable=False)

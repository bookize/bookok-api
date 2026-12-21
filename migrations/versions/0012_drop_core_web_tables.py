"""코어 DB에 남은 웹 추천 테이블 4개를 지운다 (웹 DB 분리 후속, #94)

웹(`bookok-web`)의 추천·피드백·클릭은 #94부터 별도 웹 DB(Neon, `WEB_DATABASE_URL`,
`migrations_web`)에 저장한다. 웹 DB는 서버를 나누지 않고 따로 관리하기로 했다(2026-12-21).
코어 Cloud SQL의 같은 이름 테이블은 0001·0002가 만들었고 지금 코드는 읽거나 쓰지 않는다.
전환 전 기록(2026-12-08~15, 추천 5건)은 기능 확인용이라 옮기지 않는다(2026-12-21 결정).

지우면 90일 삭제(`jobs/purge.py`)는 코어 DB에 이 테이블이 없어 자동으로 건너뛴다.
되돌리면 0003·0005 뒤 모양(빈 테이블, `api_core` 권한)으로 다시 만든다. 지운 행은 돌아오지 않는다.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 외래 키 순서(자식 먼저)
WEB_TABLES = (
    "recommendation_click",
    "recommendation_feedback",
    "recommendation_item",
    "recommendation_request",
)

# 0005의 api_core 권한(api_kids·api_purge에는 권한이 없었다)
CORE_GRANTS = (
    ("recommendation_request", "SELECT, INSERT, UPDATE"),
    ("recommendation_item", "SELECT, INSERT, UPDATE"),
    ("recommendation_feedback", "SELECT, INSERT"),
    ("recommendation_click", "SELECT, INSERT"),
)


def upgrade() -> None:
    for table in WEB_TABLES:
        op.drop_table(table)  # serial 시퀀스(recommendation_click_click_id_seq)도 함께 지워진다


def downgrade() -> None:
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
            "selection in ('embedding', 'llm_rerank', 'loan_order')",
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
    for table, privileges in CORE_GRANTS:
        op.execute(f"GRANT {privileges} ON public.{table} TO api_core")
    op.execute("GRANT USAGE ON SEQUENCE public.recommendation_click_click_id_seq TO api_core")

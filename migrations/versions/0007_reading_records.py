"""성인 독서 기록·연간 목표, 권한, 본인 데이터 RLS (#56, docs/08-shared-db.md)

`reading_records`와 `reading_goals`만 더한다. 기존 테이블은 바꾸지 않는다.
- 성인 앱의 `0001_init.sql`을 참고하되 그대로 옮기지 않는다. `books.id` 외래 키는 탈퇴 삭제 한 번에
  기록과 직접 입력 도서가 함께 지워져도 오류가 없도록 `NO ACTION`이다(08 문서 2장 "탈퇴와 삭제").
- 권한은 `api_core`만 갖는다. 키즈 라우터(`api_kids`)는 성인 기록을 읽지 못한다.
- RLS는 0005와 같은 방식이다. 테이블 주인(마이그레이션 사용자)에게는 적용되지 않는다.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-12
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 0005와 같은 식. 마이그레이션은 서로 import하지 않고 그 시점의 식을 고정한다.
APP_USER = "(SELECT nullif(current_setting('app.user_id', true), '')::uuid)"
OWN_BOOK = (
    "(book_id IS NULL OR EXISTS (SELECT 1 FROM public.books b"
    " WHERE b.id = book_id AND (b.created_by IS NULL OR b.created_by = user_id)))"
)

TABLES = ("reading_records", "reading_goals")


def upgrade() -> None:
    op.create_table(
        "reading_records",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("book_id", sa.Uuid(), nullable=False),
        sa.Column("read_date", sa.Date(), nullable=False),
        sa.Column("rating", sa.Numeric(2, 1), nullable=False),
        sa.Column("review", sa.Text(), nullable=True),
        sa.Column("category_override", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "rating BETWEEN 0.5 AND 5.0 AND rating * 2 = floor(rating * 2)",
            name=op.f("ck_reading_records_rating"),
        ),
        sa.CheckConstraint("length(review) <= 2000", name=op.f("ck_reading_records_review")),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_reading_records_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["book_id"], ["books.id"], name=op.f("fk_reading_records_book_id_books")
        ),
        sa.ForeignKeyConstraint(
            ["category_override"],
            ["categories.code"],
            name=op.f("fk_reading_records_category_override_categories"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_reading_records")),
        sa.UniqueConstraint(
            "user_id",
            "book_id",
            "read_date",
            name=op.f("uq_reading_records_user_id_book_id_read_date"),
        ),
    )
    # 목록의 주 접근 경로: 내 기록을 (read_date DESC, id DESC) 키셋 페이지네이션으로
    op.create_index(
        "ix_reading_records_user_date",
        "reading_records",
        ["user_id", sa.text("read_date DESC"), sa.text("id DESC")],
    )
    # 도서 삭제 때 참조 검사(NO ACTION)가 전체를 훑지 않게 한다
    op.create_index(op.f("ix_reading_records_book_id"), "reading_records", ["book_id"])

    op.create_table(
        "reading_goals",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("year", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("target_count", sa.Integer(), nullable=False),
        sa.CheckConstraint("year BETWEEN 1900 AND 2100", name=op.f("ck_reading_goals_year")),
        sa.CheckConstraint(
            "target_count BETWEEN 1 AND 1000", name=op.f("ck_reading_goals_target_count")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_reading_goals_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", "year", name=op.f("pk_reading_goals")),
    )

    # 성인 기록은 성인·공통 라우터(api_core)만 쓴다. api_kids에는 주지 않는다
    for table in TABLES:
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON public.{table} TO api_core")

    op.execute("ALTER TABLE public.reading_records ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY own_rows ON public.reading_records"
        f" USING (user_id = {APP_USER}) WITH CHECK (user_id = {APP_USER} AND {OWN_BOOK})"
    )
    op.execute("ALTER TABLE public.reading_goals ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY own_rows ON public.reading_goals"
        f" USING (user_id = {APP_USER}) WITH CHECK (user_id = {APP_USER})"
    )


def downgrade() -> None:
    # 테이블을 지우면 권한과 정책도 함께 사라진다
    op.drop_table("reading_goals")
    op.drop_index(op.f("ix_reading_records_book_id"), table_name="reading_records")
    op.drop_index("ix_reading_records_user_date", table_name="reading_records")
    op.drop_table("reading_records")

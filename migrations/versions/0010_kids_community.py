"""키즈 커뮤니티 테이블 구조(게시글·댓글·신고·리뷰) (#52, docs/08-shared-db.md)

기존 데이터는 모두 테스트 데이터라 옮기지 않고 구조만 만든다(#52). 더하기만 한다.
- 컬럼·NOT NULL·기본값·CHECK는 키즈 Supabase 원본(2026-12-10 백업 스키마)을 따른다. 회원 참조는
  `public.users`(원본에서 NULL 허용이던 작성자도 NOT NULL, 탈퇴 때 연쇄 삭제), `reviews.book_id`는
  `public.books(uuid)`이고 원본의 CASCADE 대신 NO ACTION이다(08 문서 2장 "탈퇴와 삭제").
- 권한과 RLS는 주지 않는다. 공개 읽기·본인 쓰기·관리자 처리 규칙은 커뮤니티 API를 옮길 때(#50)
  정하고, 그때 `reviews`에는 직접 입력 도서 소유 검사(`OWN_BOOK`)도 건다. 그 전까지
  `api_kids`·`api_core` 모두 접근하지 못한다(닫힌 쪽).

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _created_at() -> sa.Column:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def _user_fk(table: str, column: str = "user_id") -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column], ["public.users.id"], name=f"fk_{table}_{column}_users", ondelete="CASCADE"
    )


def _index(table: str, column: str) -> None:
    op.create_index(f"ix_kids_{table}_{column}", table, [column], schema="kids")


def upgrade() -> None:
    op.create_table(
        "posts",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        _created_at(),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("category", sa.Text(), nullable=False),
        sa.Column("author_nickname", sa.Text(), nullable=False),
        sa.Column("views", sa.Integer(), server_default=sa.text("0"), nullable=True),
        sa.Column("image_url", sa.Text(), nullable=True),
        sa.Column("is_notice", sa.Boolean(), server_default=sa.text("false"), nullable=True),
        sa.Column("is_deleted", sa.Boolean(), server_default=sa.text("false"), nullable=True),
        sa.Column("likes", sa.Integer(), server_default=sa.text("0"), nullable=True),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        _user_fk("posts"),
        sa.PrimaryKeyConstraint("id", name="pk_posts"),
        schema="kids",
    )
    _index("posts", "user_id")

    op.create_table(
        "comments",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("post_id", sa.BigInteger(), nullable=False),
        sa.Column("author_id", sa.Uuid(), nullable=False),
        sa.Column("author_nickname", sa.Text(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("parent_id", sa.BigInteger(), nullable=True),  # 대댓글
        sa.Column("is_secret", sa.Boolean(), server_default=sa.text("false"), nullable=True),
        _created_at(),
        sa.Column("is_deleted", sa.Boolean(), server_default=sa.text("false"), nullable=True),
        sa.ForeignKeyConstraint(
            ["post_id"], ["kids.posts.id"], name="fk_comments_post_id_posts", ondelete="CASCADE"
        ),
        _user_fk("comments", "author_id"),
        sa.ForeignKeyConstraint(
            ["parent_id"],
            ["kids.comments.id"],
            name="fk_comments_parent_id_comments",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_comments"),
        schema="kids",
    )
    for column in ("post_id", "author_id", "parent_id"):
        _index("comments", column)

    op.create_table(
        "reports",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("target_type", sa.Text(), nullable=True),
        sa.Column("target_id", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), server_default=sa.text("'pending'"), nullable=False),
        sa.Column("reply_content", sa.Text(), nullable=True),
        _created_at(),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("type IN ('report', 'inquiry')", name=op.f("ck_reports_type")),
        sa.CheckConstraint(
            "target_type IN ('post', 'comment', 'book', 'other')",
            name=op.f("ck_reports_target_type"),
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'resolved', 'rejected')", name=op.f("ck_reports_status")
        ),
        _user_fk("reports"),
        sa.PrimaryKeyConstraint("id", name="pk_reports"),
        schema="kids",
    )
    _index("reports", "user_id")

    op.create_table(
        "reviews",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("book_id", sa.Uuid(), nullable=True),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("rating", sa.Integer(), nullable=True),
        sa.Column("review_text", sa.Text(), nullable=True),
        _created_at(),
        sa.CheckConstraint("rating BETWEEN 1 AND 5", name=op.f("ck_reviews_rating")),
        # NO ACTION: 탈퇴 삭제로 리뷰와 직접 입력 도서가 함께 지워져도 오류가 없다(08 문서 2장)
        sa.ForeignKeyConstraint(["book_id"], ["public.books.id"], name="fk_reviews_book_id_books"),
        _user_fk("reviews"),
        sa.PrimaryKeyConstraint("id", name="pk_reviews"),
        schema="kids",
    )
    for column in ("book_id", "user_id"):
        _index("reviews", column)


def downgrade() -> None:
    for table in ("reviews", "reports", "comments", "posts"):
        op.drop_table(table, schema="kids")

"""공통 테이블: 카테고리, 회원, 약관 동의, 도서, 찜 (#48, docs/08-shared-db.md)

DB 역할(api_core·api_kids)과 RLS는 0005에서 `kids` 스키마와 함께 만든다.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-12
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# app/core/categories.py CATEGORIES와 같은 값(성인 앱 0001_init.sql). 마이그레이션은 앱 코드를
# import하지 않고 그 시점의 값을 고정한다(테스트가 두 값이 같은지 확인한다).
CATEGORIES = (
    ("NOVEL", "소설"),
    ("POEM_ESSAY", "시·에세이"),
    ("HUMANITIES", "인문"),
    ("SOCIETY", "사회·정치"),
    ("ECON_BIZ", "경제·경영"),
    ("SELF_DEV", "자기계발"),
    ("SCIENCE", "과학"),
    ("HISTORY", "역사"),
    ("ART", "예술·대중문화"),
    ("IT", "IT·컴퓨터"),
    ("TRAVEL_HOBBY", "여행·취미·건강"),
    ("RELIGION", "종교"),
    ("COMICS", "만화"),
    ("CHILD_YA", "어린이·청소년"),
    ("ETC", "기타"),
)


def _created_at() -> sa.Column:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def upgrade() -> None:
    categories = op.create_table(
        "categories",
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("code", name=op.f("pk_categories")),
    )
    op.bulk_insert(
        categories,
        [
            {"code": code, "name": name, "sort_order": i}
            for i, (code, name) in enumerate(CATEGORIES, start=1)
        ],
    )

    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("firebase_uid", sa.Text(), nullable=True),
        sa.Column("nickname", sa.Text(), nullable=True),
        sa.Column("auth_provider", sa.Text(), nullable=False),
        sa.Column("is_admin", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("favorite_libraries", postgresql.JSONB(), nullable=True),
        _created_at(),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("length(nickname) BETWEEN 1 AND 20", name=op.f("ck_users_nickname")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
        sa.UniqueConstraint("firebase_uid", name=op.f("uq_users_firebase_uid")),
    )

    op.create_table(
        "user_consents",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("consent_type", sa.Text(), nullable=False),
        sa.Column("version", sa.Text(), nullable=False),
        sa.Column("app", sa.Text(), nullable=False),
        sa.Column(
            "agreed_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("withdrawn_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "consent_type in ('terms', 'privacy', 'age14', 'marketing', 'concern_ai',"
            " 'kids_terms')",
            name=op.f("ck_user_consents_consent_type"),
        ),
        sa.CheckConstraint("app in ('kids', 'adult', 'web')", name=op.f("ck_user_consents_app")),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_user_consents_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_consents")),
    )
    op.create_index(op.f("ix_user_consents_user_id"), "user_consents", ["user_id", "consent_type"])

    op.create_table(
        "books",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("isbn13", sa.Text(), nullable=True),
        sa.Column("category_code", sa.Text(), server_default="ETC", nullable=False),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("authors", postgresql.ARRAY(sa.Text()), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        _created_at(),
        sa.CheckConstraint(
            "(isbn13 IS NULL) = (created_by IS NOT NULL)", name=op.f("ck_books_owner")
        ),
        sa.CheckConstraint(
            "(isbn13 IS NULL AND title IS NOT NULL)"
            " OR (isbn13 IS NOT NULL AND title IS NULL AND authors IS NULL)",
            name=op.f("ck_books_manual_fields"),
        ),
        sa.CheckConstraint("length(title) BETWEEN 1 AND 300", name=op.f("ck_books_title")),
        sa.CheckConstraint(r"isbn13 ~ '^\d{13}$'", name=op.f("ck_books_isbn13")),
        sa.ForeignKeyConstraint(
            ["category_code"], ["categories.code"], name=op.f("fk_books_category_code_categories")
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_books_created_by_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_books")),
        sa.UniqueConstraint("isbn13", name=op.f("uq_books_isbn13")),
    )
    op.create_index(op.f("ix_books_created_by"), "books", ["created_by"])

    op.create_table(
        "book_scraps",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("book_id", sa.Uuid(), nullable=False),
        _created_at(),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_book_scraps_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["book_id"], ["books.id"], name=op.f("fk_book_scraps_book_id_books")
        ),
        sa.PrimaryKeyConstraint("user_id", "book_id", name=op.f("pk_book_scraps")),
    )


def downgrade() -> None:
    op.drop_table("book_scraps")
    op.drop_index(op.f("ix_books_created_by"), table_name="books")
    op.drop_table("books")
    op.drop_index(op.f("ix_user_consents_user_id"), table_name="user_consents")
    op.drop_table("user_consents")
    op.drop_table("users")
    op.drop_table("categories")

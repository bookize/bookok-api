"""kids 스키마, DB 역할(api_core·api_kids), 권한, 본인 데이터 RLS (#48, docs/08-shared-db.md 3장)

이 마이그레이션은 더하기만 한다. 기존 추천 테이블의 구조와 데이터는 바꾸지 않는다.
- 역할은 NOLOGIN이라 만들어도 접속에 쓰이지 않는다. 앱이 역할을 거는 것은 `DB_ROLE_SWITCH`를
  켠 뒤다(app/core/db.py).
- RLS는 테이블 주인에게 적용되지 않는다(FORCE 하지 않음). 지금 앱의 로그인 사용자는 테이블 주인이라
  이 마이그레이션 뒤에도 동작이 같다.
- 앱 로그인 사용자를 두 역할의 멤버로 넣는 것은 환경마다 이름이 달라 운영 절차로 한다
  (docs/09-shared-backend.md 8장).

나머지 키즈 테이블(독서 기록, 문해력, 커뮤니티)은 #52 이관 준비와 함께 다음 마이그레이션에서 만든다.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-12
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLES = ("api_core", "api_kids")

# 로그인 회원 id. 설정되지 않았거나 빈 값이면 NULL이라 회원 데이터 행이 보이지 않는다.
# SELECT로 감싸 행마다가 아니라 쿼리마다 한 번만 계산한다(성인 0001_init.sql 방식).
APP_USER = "(SELECT nullif(current_setting('app.user_id', true), '')::uuid)"

# 직접 입력 도서는 만든 회원만 참조할 수 있다. FK 검사는 RLS를 거치지 않으므로 쓰기 정책으로 막는다
# (08 문서 2장 "탈퇴와 삭제"). book_id가 없는 기록은 통과한다.
OWN_BOOK = (
    "(book_id IS NULL OR EXISTS (SELECT 1 FROM public.books b"
    " WHERE b.id = book_id AND (b.created_by IS NULL OR b.created_by = user_id)))"
)

# 3장 권한 표. (테이블, api_core 권한, api_kids 권한)
PUBLIC_GRANTS = (
    ("users", "SELECT, INSERT, UPDATE, DELETE", "SELECT"),
    ("categories", "SELECT", "SELECT"),
    ("books", "SELECT, INSERT", "SELECT, INSERT"),
    ("book_scraps", "SELECT, INSERT, DELETE", "SELECT, INSERT, DELETE"),
    ("user_consents", "SELECT, INSERT, UPDATE", None),
    # 추천·피드백·클릭(비로그인, 회원 식별자 없음). 90일 삭제가 concern·reason을 비운다
    ("recommendation_request", "SELECT, INSERT, UPDATE", None),
    ("recommendation_item", "SELECT, INSERT, UPDATE", None),
    ("recommendation_feedback", "SELECT, INSERT", None),
    ("recommendation_click", "SELECT, INSERT", None),
)


def upgrade() -> None:
    for role in ROLES:
        # 역할은 클러스터 단위라 다른 DB에 이미 있을 수 있다
        op.execute(
            f"DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{role}') THEN"
            f" CREATE ROLE {role} NOLOGIN; END IF; END $$"
        )

    op.execute("CREATE SCHEMA kids")
    op.create_table(
        "children",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("parent_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.Text(), nullable=True),
        sa.Column("nickname", sa.Text(), nullable=True),
        sa.Column("birthdate", sa.Date(), nullable=True),
        sa.Column("gender", sa.Text(), nullable=True),
        sa.Column("preferred_topics", postgresql.ARRAY(sa.Text()), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["parent_id"],
            ["public.users.id"],
            name=op.f("fk_children_parent_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_children")),
        schema="kids",
    )
    op.create_index(op.f("ix_kids_children_parent_id"), "children", ["parent_id"], schema="kids")

    # 스키마 권한: public은 두 역할, kids는 api_kids만
    op.execute("GRANT USAGE ON SCHEMA public TO api_core, api_kids")
    op.execute("GRANT USAGE ON SCHEMA kids TO api_kids")
    for table, core, kids in PUBLIC_GRANTS:
        op.execute(f"GRANT {core} ON public.{table} TO api_core")
        if kids:
            op.execute(f"GRANT {kids} ON public.{table} TO api_kids")
    # recommendation_click.click_id는 serial이라 시퀀스 권한이 따로 필요하다(identity는 필요 없음)
    op.execute("GRANT USAGE ON SEQUENCE public.recommendation_click_click_id_seq TO api_core")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON kids.children TO api_kids")

    # 본인 데이터 RLS. 테이블 주인(마이그레이션 사용자)은 적용되지 않는다
    op.execute("ALTER TABLE public.user_consents ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY own_rows ON public.user_consents"
        f" USING (user_id = {APP_USER}) WITH CHECK (user_id = {APP_USER})"
    )

    op.execute("ALTER TABLE public.book_scraps ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY own_rows ON public.book_scraps"
        f" USING (user_id = {APP_USER}) WITH CHECK (user_id = {APP_USER} AND {OWN_BOOK})"
    )

    # ISBN 도서는 모두에게 보이고, 직접 입력 도서는 만든 회원에게만 보인다
    op.execute("ALTER TABLE public.books ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY visible_books ON public.books FOR SELECT"
        f" USING (created_by IS NULL OR created_by = {APP_USER})"
    )
    op.execute(
        "CREATE POLICY insert_books ON public.books FOR INSERT"
        f" WITH CHECK (created_by IS NULL OR created_by = {APP_USER})"
    )

    op.execute("ALTER TABLE kids.children ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY own_children ON kids.children"
        f" USING (parent_id = {APP_USER}) WITH CHECK (parent_id = {APP_USER})"
    )


def downgrade() -> None:
    op.execute("DROP POLICY own_children ON kids.children")
    op.execute("DROP POLICY insert_books ON public.books")
    op.execute("DROP POLICY visible_books ON public.books")
    op.execute("ALTER TABLE public.books DISABLE ROW LEVEL SECURITY")
    op.execute("DROP POLICY own_rows ON public.book_scraps")
    op.execute("ALTER TABLE public.book_scraps DISABLE ROW LEVEL SECURITY")
    op.execute("DROP POLICY own_rows ON public.user_consents")
    op.execute("ALTER TABLE public.user_consents DISABLE ROW LEVEL SECURITY")

    op.execute("REVOKE ALL ON SEQUENCE public.recommendation_click_click_id_seq FROM api_core")
    for table, _core, _kids in PUBLIC_GRANTS:
        op.execute(f"REVOKE ALL ON public.{table} FROM api_core, api_kids")
    op.execute("REVOKE USAGE ON SCHEMA public FROM api_core, api_kids")

    op.drop_index(op.f("ix_kids_children_parent_id"), table_name="children", schema="kids")
    op.drop_table("children", schema="kids")
    op.execute("DROP SCHEMA kids")
    # 역할은 클러스터 단위라 다른 DB가 쓰고 있을 수 있어 지우지 않는다(권한만 회수했다)

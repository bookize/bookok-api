"""키즈 커뮤니티 API(#50 7번): 권한·RLS, 좋아요·조회·차단 테이블, 메인 팝업, 커뮤니티 이용 규약 동의

이 마이그레이션은 더하기만 한다(CHECK 제약 하나는 값을 더해 다시 만든다).
지금 서버는 테이블 주인으로 접속하고 키즈 API는 기본 꺼짐(`KIDS_CLOUDSQL_ENABLED`)이라
운영 동작이 바뀌지 않는다.
- `kids.posts`·`kids.comments`(0010, 구조만): 모든 회원이 읽고, 쓰기는 본인 이름으로만.
  수정은 지우기 표시(`is_deleted`)만 열고, 공지(`is_notice`)·조회수·좋아요 컬럼은 `api_kids`가
  쓰지 못한다(관리자 API가 따로 다룬다)
- `kids.reports`(0010): 본인 신고·문의만 쓰고 읽는다. 처리 상태·답변은 관리자 API가 쓴다
- `kids.post_likes`·`kids.post_views`: 회원당 한 번. 좋아요·조회수는 이 표의 건수다(옛 앱처럼
  숫자 컬럼을 누구나 올리게 두지 않는다). 옛 `posts.likes`·`posts.views` 컬럼은 쓰지 않고 남긴다
- `kids.user_blocks`: 내가 차단한 회원. 목록에서 그 회원의 글·댓글을 뺀다(옛 앱은 기기 저장소)
- `kids.popups`: 앱 첫 화면 팝업. #52에서 폐기했던 Supabase `popups`를 다시 만든다(데이터는
  옮기지 않음). `api_kids`는 읽기만, 관리는 관리자 API
- `public.user_consents`: `consent_type`에 `kids_community`(커뮤니티 이용 규약, 옛
  `profiles.eula_agreed_at`)를 더하고, 키즈 API가 동의 여부를 확인하도록 `api_kids`에
  SELECT(RLS 본인 행만, 0005)를 준다

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 0005·0009·0011과 같은 식. 마이그레이션은 서로 import하지 않고 그 시점의 식을 고정한다.
APP_USER = "(SELECT nullif(current_setting('app.user_id', true), '')::uuid)"
OLD_CONSENT_TYPES = "('terms', 'privacy', 'age14', 'marketing', 'concern_ai', 'kids_terms')"
NEW_CONSENT_TYPES = (
    "('terms', 'privacy', 'age14', 'marketing', 'concern_ai', 'kids_terms', 'kids_community')"
)


def _created_at() -> sa.Column:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def _user_fk(table: str, column: str = "user_id") -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column], ["public.users.id"], name=f"fk_{table}_{column}_users", ondelete="CASCADE"
    )


def _post_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["post_id"], ["kids.posts.id"], name=f"fk_{table}_post_id_posts", ondelete="CASCADE"
    )


def _per_member_table(table: str) -> None:
    """게시글마다 회원당 한 행(좋아요·조회). 본인 행만 쓰고, 건수는 모두가 센다."""
    op.create_table(
        table,
        sa.Column("post_id", sa.BigInteger(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        _created_at(),
        _post_fk(table),
        _user_fk(table),
        sa.PrimaryKeyConstraint("post_id", "user_id", name=f"pk_{table}"),
        schema="kids",
    )
    op.create_index(f"ix_kids_{table}_user_id", table, ["user_id"], schema="kids")


def upgrade() -> None:
    # 게시글: 모두 읽기, 본인 이름으로 쓰기, 본인 글 지우기 표시만
    op.execute(
        "GRANT SELECT, INSERT (title, content, category, author_nickname, image_url, user_id),"
        " UPDATE (is_deleted) ON kids.posts TO api_kids"
    )
    op.execute("ALTER TABLE kids.posts ENABLE ROW LEVEL SECURITY")
    op.execute("CREATE POLICY public_read ON kids.posts FOR SELECT USING (true)")
    op.execute(
        f"CREATE POLICY insert_own ON kids.posts FOR INSERT WITH CHECK (user_id = {APP_USER})"
    )
    op.execute(
        "CREATE POLICY update_own ON kids.posts FOR UPDATE"
        f" USING (user_id = {APP_USER}) WITH CHECK (user_id = {APP_USER})"
    )

    op.execute(
        "GRANT SELECT, INSERT (post_id, author_id, author_nickname, content, parent_id),"
        " UPDATE (is_deleted) ON kids.comments TO api_kids"
    )
    op.execute("ALTER TABLE kids.comments ENABLE ROW LEVEL SECURITY")
    op.execute("CREATE POLICY public_read ON kids.comments FOR SELECT USING (true)")
    op.execute(
        f"CREATE POLICY insert_own ON kids.comments FOR INSERT WITH CHECK (author_id = {APP_USER})"
    )
    op.execute(
        "CREATE POLICY update_own ON kids.comments FOR UPDATE"
        f" USING (author_id = {APP_USER}) WITH CHECK (author_id = {APP_USER})"
    )

    # 신고·문의: 본인 것만 쓰고 읽는다. 상태·답변 컬럼은 넣지 못한다(기본값 pending)
    op.execute(
        "GRANT SELECT, INSERT (id, user_id, type, title, content, target_type, target_id,"
        " created_at)"
        " ON kids.reports TO api_kids"
    )
    op.execute("ALTER TABLE kids.reports ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY own_rows ON kids.reports"
        f" USING (user_id = {APP_USER}) WITH CHECK (user_id = {APP_USER})"
    )
    op.create_index(
        "ix_kids_reports_target", "reports", ["target_type", "target_id"], schema="kids"
    )

    # 좋아요·조회: 건수는 모두가 세고, 본인 행만 넣는다. 테이블마다 따로 적는다(projections의
    # RLS 규칙이 반복문 안 f-string을 읽지 못한다)
    _per_member_table("post_likes")
    op.execute("GRANT SELECT, INSERT ON kids.post_likes TO api_kids")
    op.execute("ALTER TABLE kids.post_likes ENABLE ROW LEVEL SECURITY")
    op.execute("CREATE POLICY public_read ON kids.post_likes FOR SELECT USING (true)")
    op.execute(
        f"CREATE POLICY insert_own ON kids.post_likes FOR INSERT WITH CHECK (user_id = {APP_USER})"
    )
    _per_member_table("post_views")
    op.execute("GRANT SELECT, INSERT ON kids.post_views TO api_kids")
    op.execute("ALTER TABLE kids.post_views ENABLE ROW LEVEL SECURITY")
    op.execute("CREATE POLICY public_read ON kids.post_views FOR SELECT USING (true)")
    op.execute(
        f"CREATE POLICY insert_own ON kids.post_views FOR INSERT WITH CHECK (user_id = {APP_USER})"
    )
    # 좋아요 취소. 조회 기록은 지우지 않는다
    op.execute("GRANT DELETE ON kids.post_likes TO api_kids")
    op.execute(
        f"CREATE POLICY delete_own ON kids.post_likes FOR DELETE USING (user_id = {APP_USER})"
    )

    op.create_table(
        "user_blocks",
        # 차단 해제에 쓰는 id. 앱에 상대 회원 id를 내보내지 않는다
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("blocked_user_id", sa.Uuid(), nullable=False),
        _created_at(),
        _user_fk("user_blocks"),
        _user_fk("user_blocks", "blocked_user_id"),
        sa.CheckConstraint("user_id <> blocked_user_id", name=op.f("ck_user_blocks_not_self")),
        sa.PrimaryKeyConstraint("id", name="pk_user_blocks"),
        sa.UniqueConstraint(
            "user_id", "blocked_user_id", name="uq_user_blocks_user_id_blocked_user_id"
        ),
        schema="kids",
    )
    op.create_index(
        "ix_kids_user_blocks_blocked_user_id", "user_blocks", ["blocked_user_id"], schema="kids"
    )
    op.execute("GRANT SELECT, INSERT, DELETE ON kids.user_blocks TO api_kids")
    op.execute("ALTER TABLE kids.user_blocks ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY own_rows ON kids.user_blocks"
        f" USING (user_id = {APP_USER}) WITH CHECK (user_id = {APP_USER})"
    )

    # 옛 Supabase `popups`와 같은 컬럼(id uuid, 제목·내용·이미지·링크·사용 여부·만료)
    op.create_table(
        "popups",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("content", sa.Text(), nullable=True),
        sa.Column("image_url", sa.Text(), nullable=True),
        sa.Column("link_url", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        _created_at(),
        sa.PrimaryKeyConstraint("id", name="pk_popups"),
        schema="kids",
    )
    op.execute("GRANT SELECT ON kids.popups TO api_kids")
    op.execute("ALTER TABLE kids.popups ENABLE ROW LEVEL SECURITY")
    op.execute("CREATE POLICY public_read ON kids.popups FOR SELECT USING (true)")

    op.drop_constraint(op.f("ck_user_consents_consent_type"), "user_consents", schema="public")
    op.create_check_constraint(
        op.f("ck_user_consents_consent_type"),
        "user_consents",
        f"consent_type in {NEW_CONSENT_TYPES}",
        schema="public",
    )
    op.execute("GRANT SELECT ON public.user_consents TO api_kids")


def downgrade() -> None:
    op.execute("REVOKE SELECT ON public.user_consents FROM api_kids")
    op.execute("DELETE FROM public.user_consents WHERE consent_type = 'kids_community'")
    op.drop_constraint(op.f("ck_user_consents_consent_type"), "user_consents", schema="public")
    op.create_check_constraint(
        op.f("ck_user_consents_consent_type"),
        "user_consents",
        f"consent_type in {OLD_CONSENT_TYPES}",
        schema="public",
    )

    for table in ("popups", "user_blocks", "post_views", "post_likes"):
        op.drop_table(table, schema="kids")

    op.drop_index("ix_kids_reports_target", table_name="reports", schema="kids")
    for table, policies in (
        ("reports", ("own_rows",)),
        ("comments", ("public_read", "insert_own", "update_own")),
        ("posts", ("public_read", "insert_own", "update_own")),
    ):
        for policy in policies:
            op.execute(f"DROP POLICY {policy} ON kids.{table}")
        op.execute(f"ALTER TABLE kids.{table} DISABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON kids.{table} FROM api_kids")

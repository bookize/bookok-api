"""키즈 관리자 API(#50) 전용 DB 역할 `api_kids_admin`과 권한·RLS

이 마이그레이션은 더하기만 한다. 지금 서버는 테이블 주인으로 접속하고(`DB_ROLE_SWITCH` 꺼짐)
키즈 API는 기본 꺼짐(`KIDS_CLOUDSQL_ENABLED`)이라 운영 동작이 바뀌지 않는다.
- `api_kids_admin`(NOLOGIN): 관리자 API(`/api/v1/kids/admin/*`, `users.is_admin` 회원만)만 건다.
  앱 로그인 사용자를 이 역할의 멤버로 넣는 것은 역할 전환 때 운영 절차로 한다
  (docs/operations.md 'DB 역할 전환')
- 회원: 목록에 필요한 컬럼만 읽고, 관리자 지정(`is_admin`)만 고친다
- 커뮤니티: 지운 글·댓글까지 모두 읽고, 공지 지정·숨김·복구를 한다. 공지 글은 관리자 이름으로 쓴다
- 신고·문의: 모두 읽고 처리 상태·답변만 고친다
- 팝업: 읽고 만들고 고친다(지우지 않는다)
- 통계: 자녀·독서 기록·문해력 진단은 건수와 시각만, 문항 응답은 문항 분석에 필요한 컬럼만 읽는다.
  자녀 이름·생년월일·진단 결과 문장은 읽지 못한다

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-22
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 역할은 클러스터 단위라 다른 DB에 이미 있을 수 있다
    op.execute(
        "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'api_kids_admin') THEN"
        " CREATE ROLE api_kids_admin NOLOGIN; END IF; END $$"
    )
    op.execute("GRANT USAGE ON SCHEMA public, kids TO api_kids_admin")

    # 회원(RLS 없음): 목록 컬럼 읽기, 관리자 지정만 고치기
    op.execute(
        "GRANT SELECT (id, nickname, auth_provider, is_admin, created_at, deleted_at),"
        " UPDATE (is_admin) ON public.users TO api_kids_admin"
    )

    # 통계·회원 목록의 건수. 본인 행 RLS가 있어 관리자 읽기 정책을 더한다. 테이블마다 따로 적는다
    # (projections의 마이그레이션 분석이 반복문 속 문장을 읽지 못한다)
    op.execute("GRANT SELECT (id, parent_id, created_at) ON kids.children TO api_kids_admin")
    op.execute(
        "CREATE POLICY admin_read ON kids.children FOR SELECT TO api_kids_admin USING (true)"
    )
    op.execute("GRANT SELECT (id, created_at) ON kids.read_books TO api_kids_admin")
    op.execute(
        "CREATE POLICY admin_read ON kids.read_books FOR SELECT TO api_kids_admin USING (true)"
    )
    op.execute("GRANT SELECT (id, created_at) ON kids.literacy_assessments TO api_kids_admin")
    op.execute(
        "CREATE POLICY admin_read ON kids.literacy_assessments FOR SELECT TO api_kids_admin"
        " USING (true)"
    )

    # 문항 분석(RLS 없는 내용·익명 통계 테이블, 0009)
    op.execute("GRANT SELECT (id, title, grade_level) ON kids.literacy_passages TO api_kids_admin")
    op.execute(
        "GRANT SELECT (id, passage_id, area, question, question_type, grade_level, is_verified)"
        " ON kids.literacy_questions TO api_kids_admin"
    )
    op.execute(
        "GRANT SELECT (id, question_id, is_correct, unsure, time_spent_sec, total_score)"
        " ON kids.literacy_item_responses TO api_kids_admin"
    )

    # 커뮤니티: 모두 읽기(public_read, 0013), 공지 글 쓰기(insert_own, 0013), 공지·숨김 고치기
    op.execute(
        "GRANT SELECT, INSERT (title, content, category, author_nickname, user_id, is_notice),"
        " UPDATE (is_notice, is_deleted) ON kids.posts TO api_kids_admin"
    )
    op.execute(
        "CREATE POLICY admin_update ON kids.posts FOR UPDATE TO api_kids_admin"
        " USING (true) WITH CHECK (true)"
    )
    op.execute("GRANT SELECT, UPDATE (is_deleted) ON kids.comments TO api_kids_admin")
    op.execute(
        "CREATE POLICY admin_update ON kids.comments FOR UPDATE TO api_kids_admin"
        " USING (true) WITH CHECK (true)"
    )
    op.execute("GRANT SELECT ON kids.post_likes, kids.post_views TO api_kids_admin")

    # 신고·문의: 모두 읽고 처리 상태·답변만 고친다
    op.execute(
        "GRANT SELECT, UPDATE (status, reply_content, updated_at) ON kids.reports TO api_kids_admin"
    )
    op.execute(
        "CREATE POLICY admin_all ON kids.reports TO api_kids_admin USING (true) WITH CHECK (true)"
    )

    # 팝업: 읽기(public_read, 0013)와 만들기·고치기
    op.execute(
        "GRANT SELECT, INSERT (id, title, content, image_url, link_url, is_active, expires_at),"
        " UPDATE (title, content, image_url, link_url, is_active, expires_at)"
        " ON kids.popups TO api_kids_admin"
    )
    op.execute(
        "CREATE POLICY admin_write ON kids.popups FOR INSERT TO api_kids_admin WITH CHECK (true)"
    )
    op.execute(
        "CREATE POLICY admin_update ON kids.popups FOR UPDATE TO api_kids_admin"
        " USING (true) WITH CHECK (true)"
    )


def downgrade() -> None:
    op.execute("DROP POLICY admin_update ON kids.popups")
    op.execute("DROP POLICY admin_write ON kids.popups")
    op.execute("DROP POLICY admin_all ON kids.reports")
    op.execute("DROP POLICY admin_update ON kids.comments")
    op.execute("DROP POLICY admin_update ON kids.posts")
    op.execute("DROP POLICY admin_read ON kids.literacy_assessments")
    op.execute("DROP POLICY admin_read ON kids.read_books")
    op.execute("DROP POLICY admin_read ON kids.children")
    op.execute(
        "REVOKE ALL ON kids.popups, kids.reports, kids.post_likes, kids.post_views,"
        " kids.comments, kids.posts, kids.literacy_item_responses, kids.literacy_questions,"
        " kids.literacy_passages, kids.literacy_assessments, kids.read_books, kids.children,"
        " public.users FROM api_kids_admin"
    )
    op.execute("REVOKE USAGE ON SCHEMA public, kids FROM api_kids_admin")
    # 역할은 클러스터 단위라 다른 DB가 쓰고 있을 수 있어 지우지 않는다(권한만 회수했다)

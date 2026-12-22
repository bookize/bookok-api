"""키즈 관리자 API(#50)를 실제 Postgres(`api_kids_admin` 역할, 컬럼 권한, RLS, 0014)로 확인한다.

메모리 SQLite 테스트가 보지 못하는 것: 관리자 역할이 서비스의 모든 조회·수정을 할 수 있는지,
권한 밖 컬럼(자녀 이름, 회원 Firebase uid, 진단 결과 문장)을 읽지 못하는지, 앱 역할(api_kids)은
관리자 수정을 하지 못하는지. 테스트 데이터는 가짜 uuid만 쓴다.
"""

import asyncio
from collections.abc import Awaitable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import settings
from app.modules.kids.admin import service as admin
from app.modules.kids.admin.schemas import (
    CreateNoticeRequest,
    CreatePopupRequest,
    ListCommentsQuery,
    ListPostsQuery,
    ListReportsQuery,
    ListUsersQuery,
    UpdateCommentRequest,
    UpdatePopupRequest,
    UpdatePostRequest,
    UpdateReportRequest,
    UpdateUserRequest,
)
from app.modules.kids.community import service as community
from app.modules.kids.community.schemas import (
    CreateCommentRequest,
    CreatePostRequest,
    CreateReportRequest,
)
from app.modules.kids.community.schemas import (
    ListPostsQuery as CommunityPostsQuery,
)
from app.modules.kids.popups import service as popups
from tests.postgres.test_roles_rls import app_exec, assert_denied

pytestmark = [pytest.mark.postgres, pytest.mark.usefixtures("app_db", "cloudsql")]


def run(coro: Awaitable[Any]) -> Any:
    return asyncio.run(coro)  # ty: ignore[invalid-argument-type]


async def _owner(engine: AsyncEngine, sql: str, **params: Any) -> None:
    async with engine.begin() as conn:
        await conn.execute(text(sql), params)


@pytest.fixture
def cloudsql(monkeypatch) -> None:
    monkeypatch.setattr(settings, "kids_cloudsql_enabled", True)


@pytest.fixture
def people(owner_engine: AsyncEngine) -> tuple[UUID, UUID]:
    """관리자와 커뮤니티 이용 규약에 동의한 회원(자녀 한 명)."""
    boss, member = uuid4(), uuid4()
    for user_id, nickname, is_admin in ((boss, "운영자", True), (member, "회원", False)):
        nickname += str(user_id)[:8]  # 테스트 DB를 세션 동안 함께 쓰므로 이 테스트의 회원만 찾는다
        run(
            _owner(
                owner_engine,
                "INSERT INTO users (id, auth_provider, nickname, is_admin, firebase_uid)"
                " VALUES (:id, 'google', :n, :a, :uid)",
                id=user_id,
                n=nickname,
                a=is_admin,
                uid=f"fake-{user_id}",
            )
        )
        run(
            _owner(
                owner_engine,
                "INSERT INTO user_consents (user_id, consent_type, version, app)"
                " VALUES (:id, 'kids_community', 'v1', 'kids')",
                id=user_id,
            )
        )
    run(
        _owner(
            owner_engine,
            "INSERT INTO kids.children (parent_id, name) VALUES (:id, '가짜')",
            id=member,
        )
    )
    return boss, member


def test_admin_flow_under_admin_role(people):
    # 테스트 DB를 세션 동안 함께 쓰므로 건수는 전후 차이로, 목록은 이 테스트의 것만 본다
    boss, member = people
    before = run(admin.stats(boss, "7d"))
    title = f"글{uuid4().hex[:8]}"
    post = run(
        community.create_post(
            member, CreatePostRequest(category="자유게시판", title=title, content="본문")
        )
    )
    reply = run(community.create_comment(member, post.id, CreateCommentRequest(content="댓글")))
    report = run(
        community.create_report(
            boss, CreateReportRequest(target_type="post", target_id=post.id, content="사유")
        )
    )

    stats = run(admin.stats(boss, "7d"))
    assert stats.posts.in_period == before.posts.in_period + 1
    assert stats.comments.total == before.comments.total + 1
    assert stats.pending_reports == before.pending_reports + 1
    assert stats.kids_members.total >= 1
    assert run(admin.literacy_items(boss, None)).summary.total_responses >= 0

    users = run(admin.list_users(boss, ListUsersQuery(q=str(member)[:8])))
    assert [(u.id, u.child_count, u.post_count) for u in users.items] == [(member, 1, 1)]
    assert run(admin.update_user(boss, member, UpdateUserRequest(is_admin=True))).is_admin
    run(admin.update_user(boss, member, UpdateUserRequest(is_admin=False)))

    reports = run(admin.list_reports(boss, ListReportsQuery(status="pending")))
    mine = next(r for r in reports.items if str(r.id) == report.id)
    assert mine.target is not None
    assert mine.target.post_title == title
    done = run(
        admin.update_report(
            boss, UUID(report.id), UpdateReportRequest(status="resolved", reply_content="처리")
        )
    )
    assert done.status == "resolved"

    listed = run(admin.list_posts(boss, ListPostsQuery(q=title)))
    assert [(p.id, p.report_count) for p in listed.items] == [(post.id, 1)]
    hidden = run(admin.update_post(boss, post.id, UpdatePostRequest(is_deleted=True)))
    assert hidden.is_deleted
    with pytest.raises(community.NotFound):
        run(community.get_post(member, post.id))
    run(admin.update_post(boss, post.id, UpdatePostRequest(is_deleted=False, is_notice=True)))

    notice = run(
        admin.create_notice(
            boss, CreateNoticeRequest(category="자유게시판", title="공지", content="안내")
        )
    )
    assert notice.author_nickname == "북콕 운영팀"
    shown = run(community.list_posts(member, CommunityPostsQuery())).items
    assert {post.id, notice.id} <= {p.id for p in shown if p.is_notice}

    comments = run(admin.list_comments(boss, ListCommentsQuery(post_id=post.id)))
    assert [c.id for c in comments.items] == [reply.id]
    run(admin.update_comment(boss, reply.id, UpdateCommentRequest(is_deleted=True)))

    expires = datetime.now(UTC) + timedelta(days=1)
    popup = run(admin.create_popup(boss, CreatePopupRequest(title="팝업", expires_at=expires)))
    shown_popup = run(popups.current(member)).popup
    assert shown_popup is not None
    assert shown_popup.id == popup.id
    run(admin.update_popup(boss, popup.id, UpdatePopupRequest(is_active=False)))
    shown_popup = run(popups.current(member)).popup
    assert shown_popup is None or shown_popup.id != popup.id
    assert popup.id in [p.id for p in run(admin.list_popups(boss)).items]


def test_admin_role_reads_only_listed_columns(people):
    boss, member = people
    for sql in (
        "SELECT name FROM kids.children",
        "SELECT birthdate FROM kids.children",
        "SELECT firebase_uid FROM users",
        "SELECT ai_diagnosis_summary FROM kids.literacy_assessments",
        "SELECT observation_data FROM kids.read_books",
        "SELECT * FROM kids.user_blocks",
        "SELECT * FROM user_consents",
        "DELETE FROM kids.posts",
        "DELETE FROM kids.popups",
        "UPDATE users SET nickname = 'x'",
        "UPDATE kids.posts SET title = 'x'",
        "UPDATE kids.reports SET content = 'x'",
    ):
        assert_denied(sql, "api_kids_admin", boss)
    # 관리자 역할도 공지 글은 자기 이름으로만 쓴다(insert_own, 0013)
    assert_denied(
        "INSERT INTO kids.posts (title, content, category, author_nickname, user_id, is_notice)"
        " VALUES ('t', 'c', '자유게시판', 'n', :m, true)",
        "api_kids_admin",
        boss,
        m=member,
    )
    # 자녀 수는 센다
    rows = app_exec(
        "SELECT count(*) FROM kids.children WHERE parent_id = :m", "api_kids_admin", boss, m=member
    )
    assert rows[0][0] == 1


def test_kids_role_cannot_do_admin_work(people):
    boss, member = people
    post = run(
        community.create_post(
            member, CreatePostRequest(category="자유게시판", title="글", content="본문")
        )
    )
    for sql in (
        "UPDATE kids.posts SET is_notice = true",
        "UPDATE kids.reports SET status = 'resolved'",
        "UPDATE users SET is_admin = true",
        "INSERT INTO kids.popups (title) VALUES ('t')",
    ):
        assert_denied(sql, "api_kids", member)
    # 남의 글 숨김은 RLS로 0행이다
    app_exec("UPDATE kids.posts SET is_deleted = true", "api_kids", boss)
    assert run(community.get_post(member, post.id)).id == post.id

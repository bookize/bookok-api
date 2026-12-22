"""키즈 커뮤니티(#50 7번)를 실제 Postgres(`api_kids` 역할, 컬럼 권한, RLS, 0013)로 확인한다.

메모리 SQLite 테스트가 보지 못하는 것: 컬럼 단위 INSERT·UPDATE 권한으로 ORM 쓰기가 되는지,
공지·상태 컬럼을 앱 역할이 못 쓰는지, 남의 글·댓글·신고·차단을 못 건드리는지,
동의 이력 읽기(본인 행).
테스트 데이터는 가짜 uuid만 쓴다.
"""

import asyncio
from collections.abc import Awaitable
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import settings
from app.modules.kids.community import service
from app.modules.kids.community.schemas import (
    CreateBlockRequest,
    CreateCommentRequest,
    CreatePostRequest,
    CreateReportRequest,
    ListCommentsQuery,
    ListPostsQuery,
    ListReportsQuery,
)
from app.modules.kids.popups import service as popups
from tests.postgres.test_roles_rls import app_exec, assert_denied, sqlstate

pytestmark = [pytest.mark.postgres, pytest.mark.usefixtures("app_db", "cloudsql")]

RLS_VIOLATION = "42501"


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
    """커뮤니티 이용 규약에 동의한 회원 둘."""
    a, b = uuid4(), uuid4()
    for user_id, nickname in ((a, "가나"), (b, "다라")):
        run(
            _owner(
                owner_engine,
                "INSERT INTO users (id, auth_provider, nickname) VALUES (:id, 'google', :n)",
                id=user_id,
                n=nickname,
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
    return a, b


def post(user: UUID, title: str = "제목") -> int:
    req = CreatePostRequest(category="자유게시판", title=title, content="본문")
    return run(service.create_post(user, req)).id


def test_full_flow_under_kids_role(people):
    a, b = people
    post_id = post(a)
    detail = run(service.get_post(b, post_id))
    assert (detail.author_nickname, detail.view_count, detail.is_mine) == ("가나", 1, False)
    assert run(service.get_post(b, post_id)).view_count == 1

    assert run(service.set_like(b, post_id, on=True)).like_count == 1
    assert run(service.set_like(b, post_id, on=True)).like_count == 1
    assert run(service.set_like(b, post_id, on=False)).like_count == 0

    top = run(service.create_comment(b, post_id, CreateCommentRequest(content="댓글")))
    reply = run(
        service.create_comment(a, post_id, CreateCommentRequest(content="답", parent_id=top.id))
    )
    comments = run(service.list_comments(a, post_id, ListCommentsQuery()))
    assert [c.id for c in comments.items] == [top.id, reply.id]

    listed = run(service.list_posts(b, ListPostsQuery(q="제목", sort="popular")))
    assert post_id in [p.id for p in listed.items]

    report = run(
        service.create_report(
            b, CreateReportRequest(target_type="post", target_id=post_id, content="광고")
        )
    )
    assert report.status == "pending"
    page = run(service.list_reports(b, ListReportsQuery(limit=1)))
    assert [r.id for r in page.items] == [report.id]

    run(service.create_block(b, CreateBlockRequest(post_id=post_id)))
    assert post_id not in [p.id for p in run(service.list_posts(b, ListPostsQuery())).items]
    blocks = run(service.list_blocks(b)).items
    assert [x.nickname for x in blocks] == ["가나"]
    run(service.delete_block(b, blocks[0].id))

    run(service.delete_comment(b, top.id))
    run(service.delete_post(a, post_id))
    with pytest.raises(service.NotFound):
        run(service.get_post(b, post_id))


def test_cannot_touch_others_rows(people):
    a, b = people
    post_id = post(a)
    comment_id = run(service.create_comment(a, post_id, CreateCommentRequest(content="c"))).id
    with pytest.raises(service.NotFound):
        run(service.delete_post(b, post_id))
    with pytest.raises(service.NotFound):
        run(service.delete_comment(b, comment_id))

    # RLS: 남의 글·댓글은 고쳐도 0행, 남의 이름으로 쓰기·신고·차단은 거부
    app_exec("UPDATE kids.posts SET is_deleted = true WHERE id = :p", "api_kids", b, p=post_id)
    assert run(service.get_post(a, post_id)).id == post_id
    for sql in (
        "INSERT INTO kids.posts (title, content, category, author_nickname, user_id)"
        " VALUES ('t', 'c', '자유게시판', 'n', :a)",
        "INSERT INTO kids.reports (user_id, type, title, content) VALUES (:a, 'inquiry', 't', 'c')",
        "INSERT INTO kids.user_blocks (user_id, blocked_user_id) VALUES (:a, :b)",
        "INSERT INTO kids.post_likes (post_id, user_id) VALUES (:p, :a)",
    ):
        with pytest.raises(DBAPIError) as info:
            app_exec(sql, "api_kids", b, a=a, b=b, p=post_id)
        assert sqlstate(info.value) == RLS_VIOLATION, sql

    # 남의 신고·차단·동의 이력은 보이지 않는다
    run(service.create_report(a, CreateReportRequest(type="inquiry", title="t", content="c")))
    assert run(service.list_reports(b, ListReportsQuery())).items == []
    assert app_exec("SELECT count(*) AS n FROM user_consents", "api_kids", b)[0].n == 1


def test_admin_columns_are_not_writable(people):
    a, _ = people
    post_id = post(a)
    assert_denied("UPDATE kids.posts SET is_notice = true WHERE id = :p", "api_kids", a, p=post_id)
    assert_denied("UPDATE kids.posts SET title = 'x' WHERE id = :p", "api_kids", a, p=post_id)
    assert_denied("UPDATE kids.posts SET views = 999 WHERE id = :p", "api_kids", a, p=post_id)
    assert_denied(
        "INSERT INTO kids.posts (title, content, category, author_nickname, user_id, is_notice)"
        " VALUES ('t', 'c', '자유게시판', 'n', :a, true)",
        "api_kids",
        a,
        a=a,
    )
    assert_denied(
        "INSERT INTO kids.reports (user_id, type, title, content, status)"
        " VALUES (:a, 'inquiry', 't', 'c', 'resolved')",
        "api_kids",
        a,
        a=a,
    )
    assert_denied("UPDATE kids.reports SET status = 'resolved'", "api_kids", a)
    assert_denied("INSERT INTO kids.popups (title) VALUES ('t')", "api_kids", a)
    assert_denied("DELETE FROM kids.post_views", "api_kids", a)


def test_consent_is_required(owner_engine):
    user = uuid4()
    run(
        _owner(
            owner_engine,
            "INSERT INTO users (id, auth_provider) VALUES (:id, 'google')",
            id=user,
        )
    )
    with pytest.raises(service.ConsentRequired):
        post(user)


def test_popup_read(owner_engine, people):
    a, _ = people
    run(_owner(owner_engine, "DELETE FROM kids.popups"))
    run(_owner(owner_engine, "INSERT INTO kids.popups (title) VALUES ('팝업')"))
    popup = run(popups.current(a)).popup
    assert popup is not None
    assert popup.title == "팝업"

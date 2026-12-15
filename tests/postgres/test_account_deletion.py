"""탈퇴 삭제 작업을 실제 Postgres로 확인한다(마이그레이션 0006, jobs/delete_accounts.py).

- 삭제 전용 역할(api_purge)로 회원 행 하나만 지워도 연관 데이터가 연쇄 삭제된다(RLS가 켜진 표 포함)
- api_purge는 회원 데이터를 읽을 수 없고, api_core는 외부 삭제 목록을 읽기만 한다
테스트 데이터는 가짜 uuid만 쓴다.
"""

import asyncio
from collections.abc import Awaitable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core import db
from app.main import app
from jobs import delete_accounts as job
from tests.auth_tokens import firebase_token

pytestmark = [pytest.mark.postgres, pytest.mark.usefixtures("app_db")]

INSUFFICIENT_PRIVILEGE = "42501"
NOW = datetime.now(UTC)
ISBN = "9791100000001"  # test_roles_rls.py와 같은 공유 도서(테스트 DB는 세션 동안 공유)


def run(coro: Awaitable[Any]) -> Any:
    return asyncio.run(coro)  # ty: ignore[invalid-argument-type]


def owner(engine: AsyncEngine, sql: str, **params: Any) -> list[Any]:
    async def go() -> list[Any]:
        async with engine.begin() as conn:
            result = await conn.execute(text(sql), params)
            return list(result.all()) if result.returns_rows else []

    return run(go())


def count(engine: AsyncEngine, sql: str, **params: Any) -> int:
    return owner(engine, sql, **params)[0][0]


def as_role(sql: str, role: db.DbRole, **params: Any) -> None:
    async def go() -> None:
        async with db.transaction(role) as session:
            await session.execute(text(sql), params)

    run(go())


def assert_denied(sql: str, role: db.DbRole, **params: Any) -> None:
    with pytest.raises(DBAPIError) as info:
        as_role(sql, role, **params)
    assert getattr(info.value.orig, "sqlstate", None) == INSUFFICIENT_PRIVILEGE, info.value


def seed_member(engine: AsyncEngine, *, deleted_days_ago: float | None) -> UUID:
    """회원 한 명과 약관 동의, 자녀, 직접 입력 도서, 찜·독서 기록(두 종류 도서), 연간 목표,
    키즈 독서 기록(직접 입력 도서)·목표·문해력 진단·법정대리인 동의."""
    user_id = uuid4()
    deleted_at = None if deleted_days_ago is None else NOW - timedelta(days=deleted_days_ago)
    owner(
        engine,
        "INSERT INTO users (id, firebase_uid, auth_provider, deleted_at)"
        " VALUES (:id, :uid, 'google', :deleted_at)",
        id=user_id,
        uid=f"pgUid{user_id.hex[:12]}",
        deleted_at=deleted_at,
    )
    owner(
        engine,
        "INSERT INTO user_consents (user_id, consent_type, version, app)"
        " VALUES (:id, 'terms', 'v1', 'adult')",
        id=user_id,
    )
    owner(engine, "INSERT INTO kids.children (parent_id, nickname) VALUES (:id, 't')", id=user_id)
    owner(
        engine,
        "INSERT INTO books (id, title, created_by) VALUES (:id, 'manual', :id)",
        id=user_id,
    )
    owner(engine, "INSERT INTO books (isbn13) VALUES (:isbn) ON CONFLICT DO NOTHING", isbn=ISBN)
    owner(
        engine,
        "INSERT INTO book_scraps (user_id, book_id) VALUES (:id, :id),"
        " (:id, (SELECT id FROM books WHERE isbn13 = :isbn))",
        id=user_id,
        isbn=ISBN,
    )
    owner(
        engine,
        "INSERT INTO reading_records (user_id, book_id, read_date, rating) VALUES"
        " (:id, :id, '2026-12-01', 4.5),"
        " (:id, (SELECT id FROM books WHERE isbn13 = :isbn), '2026-12-01', 4)",
        id=user_id,
        isbn=ISBN,
    )
    owner(
        engine,
        "INSERT INTO reading_goals (user_id, year, target_count) VALUES (:id, 2026, 30)",
        id=user_id,
    )
    child = count(engine, "SELECT id FROM kids.children WHERE parent_id = :id", id=user_id)
    # 지문은 회원 데이터가 아니라 탈퇴와 관계없이 남는다
    passage = owner(
        engine,
        "INSERT INTO kids.literacy_passages (title, content, grade_level, genre, word_count,"
        " char_count) VALUES ('t', 'c', 1, '동화', 10, 40) RETURNING id",
    )[0][0]
    for sql in (
        "INSERT INTO kids.read_books (user_id, child_id, book_id) VALUES (:id, :child, :id)",
        "INSERT INTO kids.reading_goals (user_id, child_id, goal_type, target_books, start_date,"
        " end_date) VALUES (:id, :child, 'weekly', 3, '2026-12-01', '2026-12-07')",
        "INSERT INTO kids.guardian_consents (child_id, user_id, version)"
        " VALUES (:child, :id, 'v1')",
        "INSERT INTO kids.literacy_assessments (user_id, child_id, passage_id, grade_level,"
        " reading_time_seconds, raw_wpm, effective_wpm, answers, score_vocabulary, score_factual,"
        " score_inferential, score_critical, total_bli_score, bli_tier, weakest_area,"
        " strength_area, ai_diagnosis_summary) VALUES (:id, :child, :passage, 1, 60, 100, 100,"
        " '[]', 50, 50, 50, 50, 50, 'seed', 'factual', 'vocabulary', 'summary')",
    ):
        owner(engine, sql, id=user_id, child=child, passage=passage)
    return user_id


MEMBER_ROWS = {
    "users": "SELECT count(*) FROM users WHERE id = :id",
    "consents": "SELECT count(*) FROM user_consents WHERE user_id = :id",
    "children": "SELECT count(*) FROM kids.children WHERE parent_id = :id",
    "own books": "SELECT count(*) FROM books WHERE created_by = :id",
    "scraps": "SELECT count(*) FROM book_scraps WHERE user_id = :id",
    "records": "SELECT count(*) FROM reading_records WHERE user_id = :id",
    "goals": "SELECT count(*) FROM reading_goals WHERE user_id = :id",
    "kids records": "SELECT count(*) FROM kids.read_books WHERE user_id = :id",
    "kids goals": "SELECT count(*) FROM kids.reading_goals WHERE user_id = :id",
    "assessments": "SELECT count(*) FROM kids.literacy_assessments WHERE user_id = :id",
    "guardian consents": "SELECT count(*) FROM kids.guardian_consents WHERE user_id = :id",
}


def member_rows(engine: AsyncEngine, user_id: UUID) -> dict[str, int]:
    return {name: count(engine, sql, id=user_id) for name, sql in MEMBER_ROWS.items()}


def test_purge_role_deletes_member_and_cascades(owner_engine):
    gone = seed_member(owner_engine, deleted_days_ago=8)
    in_grace = seed_member(owner_engine, deleted_days_ago=1)
    active = seed_member(owner_engine, deleted_days_ago=None)

    assert run(job.delete_expired_members(NOW)) == (1, 0)

    assert member_rows(owner_engine, gone) == dict.fromkeys(MEMBER_ROWS, 0)
    for kept in (in_grace, active):
        assert member_rows(owner_engine, kept) == {
            "users": 1,
            "consents": 1,
            "children": 1,
            "own books": 1,
            "scraps": 2,
            "records": 2,
            "goals": 1,
            "kids records": 1,
            "kids goals": 1,
            "assessments": 1,
            "guardian consents": 1,
        }
    # 공유 도서 마스터(ISBN 도서)는 남는다
    assert count(owner_engine, "SELECT count(*) FROM books WHERE isbn13 = :isbn", isbn=ISBN) == 1
    assert owner(
        owner_engine,
        "SELECT target FROM account_deletion_tasks WHERE subject = :uid",
        uid=f"pgUid{gone.hex[:12]}",
    ) == [("firebase",)]


def test_purge_role_cannot_read_member_data(owner_engine):
    seed_member(owner_engine, deleted_days_ago=None)
    for sql in (
        "SELECT count(*) FROM user_consents",
        "SELECT count(*) FROM kids.children",
        "SELECT count(*) FROM book_scraps",
        "SELECT count(*) FROM reading_records",
        "SELECT count(*) FROM reading_goals",
        "SELECT count(*) FROM recommendation_request",
    ):
        assert_denied(sql, "api_purge")
    assert_denied("UPDATE users SET nickname = 'x'", "api_purge")


def test_core_role_reads_tasks_but_cannot_change_them(owner_engine):
    as_role("SELECT count(*) FROM account_deletion_tasks", "api_core")
    assert_denied(
        "INSERT INTO account_deletion_tasks (target, subject) VALUES ('firebase', 'x')", "api_core"
    )
    assert_denied("DELETE FROM account_deletion_tasks", "api_core")
    assert_denied("SELECT count(*) FROM account_deletion_tasks", "api_kids")


@pytest.mark.usefixtures("auth_settings")
def test_pending_task_blocks_login_under_core_role(owner_engine):
    owner(
        owner_engine,
        "INSERT INTO account_deletion_tasks (target, subject) VALUES ('firebase', 'pgGoneUid')",
    )
    resp = TestClient(app).get(
        "/api/v1/me", headers={"Authorization": f"Bearer {firebase_token('pgGoneUid')}"}
    )
    assert resp.status_code == 403
    assert resp.json() == {"error": "account_deleted"}
    assert count(owner_engine, "SELECT count(*) FROM users WHERE firebase_uid = 'pgGoneUid'") == 0

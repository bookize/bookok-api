"""나머지 키즈 테이블(마이그레이션 0009·0010)의 권한과 본인 데이터 RLS를 실제 Postgres로 확인한다.

docs/08-shared-db.md 3장. `api_core`는 새 `kids` 테이블을 못 읽고, `api_kids`는 본인 행만 보고 쓴다.
외래 키 검사는 RLS를 거치지 않으므로 다른 회원의 자녀·직접 입력 도서를 참조하는 쓰기는 정책의
`WITH CHECK`가 막는다. 테스트 데이터는 가짜 uuid만 쓴다.
"""

from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.postgres import test_roles_rls as rls
from tests.postgres.test_roles_rls import app_exec, assert_denied, owner_exec, run

pytestmark = [pytest.mark.postgres, pytest.mark.usefixtures("app_db")]

# 회원 두 명과 각자의 자녀·직접 입력 도서(id = 회원 id), ISBN 도서 1권
members = rls.members

KIDS_TABLES = (
    "read_books",
    "reading_goals",
    "literacy_passages",
    "literacy_questions",
    "literacy_assessments",
    "literacy_item_responses",
    "literacy_word_answers",
    "guardian_consents",
)
COMMUNITY_TABLES = ("posts", "comments", "reports", "reviews")


async def _scalar(engine: AsyncEngine, sql: str, **params: Any) -> Any:
    async with engine.begin() as conn:
        return (await conn.execute(text(sql), params)).scalar_one()


def owner_scalar(engine: AsyncEngine, sql: str, **params: Any) -> Any:
    return run(_scalar(engine, sql, **params))


def child_of(engine: AsyncEngine, user_id: UUID) -> int:
    return owner_scalar(engine, "SELECT id FROM kids.children WHERE parent_id = :id", id=user_id)


def isbn_book(engine: AsyncEngine) -> UUID:
    return owner_scalar(engine, "SELECT id FROM books WHERE isbn13 = '9791100000001'")


def passage(engine: AsyncEngine) -> UUID:
    return owner_scalar(
        engine,
        "INSERT INTO kids.literacy_passages (title, content, grade_level, genre, word_count,"
        " char_count) VALUES ('t', 'c', 1, '동화', 10, 40) RETURNING id",
    )


ASSESSMENT_INSERT = (
    "INSERT INTO kids.literacy_assessments (user_id, child_id, passage_id, grade_level,"
    " reading_time_seconds, raw_wpm, effective_wpm, answers, score_vocabulary, score_factual,"
    " score_inferential, score_critical, total_bli_score, bli_tier, weakest_area,"
    " strength_area, ai_diagnosis_summary)"
    " VALUES (:uid, :child, :passage, 1, 60, 100, 100, '[]', 50, 50, 50, 50, 50, 'seed',"
    " 'factual', 'vocabulary', 'summary')"
)


@pytest.mark.parametrize("table", KIDS_TABLES + COMMUNITY_TABLES)
def test_core_role_cannot_read_new_kids_tables(members, table):
    a, _ = members
    assert_denied(f"SELECT 1 FROM kids.{table}", "api_core", a)  # noqa: S608  고정 목록


def test_read_books_visible_only_to_owner(members, owner_engine):
    a, b = members
    for user_id in (a, b):
        owner_exec(
            owner_engine,
            "INSERT INTO kids.read_books (user_id, child_id) VALUES (:id, :child)",
            id=user_id,
            child=child_of(owner_engine, user_id),
        )
    rows = app_exec("SELECT user_id FROM kids.read_books", "api_kids", a)
    assert [r.user_id for r in rows] == [a]
    assert app_exec("SELECT count(*) AS n FROM kids.read_books", "api_kids", None)[0].n == 0


def test_read_books_rejects_other_members_child(members, owner_engine):
    a, b = members
    assert_denied(
        "INSERT INTO kids.read_books (user_id, child_id) VALUES (:a, :child)",
        "api_kids",
        a,
        a=a,
        child=child_of(owner_engine, b),
    )
    # 자녀 없는 기록은 없다: 앱 역할은 정책이, 주인 접속(이관 스크립트)은 NOT NULL이 막는다
    assert_denied("INSERT INTO kids.read_books (user_id) VALUES (:a)", "api_kids", a, a=a)
    with pytest.raises(DBAPIError) as info:
        owner_exec(owner_engine, "INSERT INTO kids.read_books (user_id) VALUES (:a)", a=a)
    assert getattr(info.value.orig, "sqlstate", None) == "23502"
    # 내 자녀 기록은 된다
    app_exec(
        "INSERT INTO kids.read_books (user_id, child_id) VALUES (:a, :child)",
        "api_kids",
        a,
        a=a,
        child=child_of(owner_engine, a),
    )


def test_read_books_rejects_other_members_manual_book_but_allows_null_book(members, owner_engine):
    a, b = members
    insert = "INSERT INTO kids.read_books (user_id, child_id, book_id) VALUES (:a, :child, :book)"
    child = child_of(owner_engine, a)
    assert_denied(insert, "api_kids", a, a=a, child=child, book=b)  # b의 직접 입력 도서 id = b
    app_exec(insert, "api_kids", a, a=a, child=child, book=None)  # 직접 입력 챌린지
    app_exec(insert, "api_kids", a, a=a, child=child, book=isbn_book(owner_engine))
    app_exec(insert, "api_kids", a, a=a, child=child, book=a)  # 내 직접 입력 도서


def test_reading_goals_and_assessments_reject_other_members_child(members, owner_engine):
    a, b = members
    other_child = child_of(owner_engine, b)
    assert_denied(
        "INSERT INTO kids.reading_goals (user_id, child_id, goal_type, target_books, start_date,"
        " end_date) VALUES (:a, :child, 'weekly', 3, '2026-12-01', '2026-12-07')",
        "api_kids",
        a,
        a=a,
        child=other_child,
    )
    assert_denied(
        ASSESSMENT_INSERT,
        "api_kids",
        a,
        uid=a,
        child=other_child,
        passage=passage(owner_engine),
    )
    app_exec(
        ASSESSMENT_INSERT,
        "api_kids",
        a,
        uid=a,
        child=child_of(owner_engine, a),
        passage=passage(owner_engine),
    )


def test_guardian_consents_cannot_be_updated_or_deleted(members, owner_engine):
    a, b = members
    insert = (
        "INSERT INTO kids.guardian_consents (child_id, user_id, version) VALUES (:child, :a, 'v1')"
    )
    app_exec(insert, "api_kids", a, a=a, child=child_of(owner_engine, a))
    assert_denied(insert, "api_kids", a, a=a, child=child_of(owner_engine, b))
    assert_denied("UPDATE kids.guardian_consents SET version = 'v2'", "api_kids", a)
    assert_denied("DELETE FROM kids.guardian_consents", "api_kids", a)
    rows = app_exec("SELECT user_id FROM kids.guardian_consents", "api_kids", a)
    assert [r.user_id for r in rows] == [a]


def test_literacy_content_is_read_only_for_kids_role(members, owner_engine):
    a, _ = members
    passage(owner_engine)
    assert app_exec("SELECT count(*) AS n FROM kids.literacy_passages", "api_kids", a)[0].n >= 1
    assert_denied(
        "INSERT INTO kids.literacy_passages (title, content, grade_level, genre, word_count,"
        " char_count) VALUES ('t', 'c', 1, '동화', 1, 1)",
        "api_kids",
        a,
    )
    assert_denied("DELETE FROM kids.literacy_questions", "api_kids", a)


def test_item_responses_survive_assessment_deletion(members, owner_engine):
    a, _ = members
    passage_id = passage(owner_engine)
    question = owner_scalar(
        owner_engine,
        "INSERT INTO kids.literacy_questions (passage_id, area, question, options, correct_answer,"
        ' evidence, explanation) VALUES (:p, \'factual\', \'q\', \'["1","2","3","4"]\', 0,'
        " 'e', 'x') RETURNING id",
        p=passage_id,
    )
    assessment = owner_scalar(
        owner_engine,
        ASSESSMENT_INSERT + " RETURNING id",
        uid=a,
        child=child_of(owner_engine, a),
        passage=passage_id,
    )
    nonce = uuid4()
    app_exec(
        "INSERT INTO kids.literacy_item_responses (session_nonce, assessment_id, question_id,"
        " grade_level, area, selected, correct_answer, is_correct, total_score)"
        " VALUES (:nonce, :assessment, :question, 1, 'factual', 0, 0, true, 50)",
        "api_kids",
        a,
        nonce=nonce,
        assessment=assessment,
        question=question,
    )
    app_exec("DELETE FROM kids.literacy_assessments WHERE id = :id", "api_kids", a, id=assessment)
    assert (
        owner_scalar(
            owner_engine,
            "SELECT count(*) FROM kids.literacy_item_responses"
            " WHERE session_nonce = :nonce AND assessment_id IS NULL",
            nonce=nonce,
        )
        == 1
    )


@pytest.mark.parametrize("table", ["posts", "comments", "reports"])
def test_community_tables_closed_until_api(members, owner_engine, table):
    """구조만 있고 권한은 커뮤니티 API를 옮길 때(#50) 준다. 그 전까지 두 역할 모두 거부된다.

    서평(`reviews`)은 키즈 API가 열었다(0011, tests/postgres/test_kids_api.py).
    """
    a, _ = members
    owner_scalar(owner_engine, f"SELECT count(*) FROM kids.{table}")  # noqa: S608  고정 목록
    for role in ("api_kids", "api_core"):
        assert_denied(f"SELECT 1 FROM kids.{table}", role, a)  # noqa: S608  고정 목록


def test_item_responses_are_write_only_for_kids_role(members):
    """문항 응답에는 진단 id와 점수가 있어 다른 회원 것을 읽지 못하게 쓰기만 준다."""
    a, _ = members
    assert_denied("SELECT 1 FROM kids.literacy_item_responses", "api_kids", a)


def test_read_books_keeps_source_constraints(members, owner_engine):
    """원본과 같은 제약: 한 자녀가 같은 책을 두 번 기록할 수 없고 값 범위를 지킨다."""
    a, _ = members
    insert = (
        "INSERT INTO kids.read_books (user_id, child_id, book_id, rating, difficulty_rating)"
        " VALUES (:a, :child, :book, :rating, :difficulty)"
    )
    params = {"a": a, "child": child_of(owner_engine, a), "book": isbn_book(owner_engine)}
    app_exec(insert, "api_kids", a, rating=5, difficulty="쉬움", **params)
    for rating, difficulty, code in (
        (5, "쉬움", "23505"),
        (6, None, "23514"),
        (None, "x", "23514"),
    ):
        with pytest.raises(DBAPIError) as info:
            app_exec(insert, "api_kids", a, rating=rating, difficulty=difficulty, **params)
        assert getattr(info.value.orig, "sqlstate", None) == code

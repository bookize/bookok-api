"""키즈 Supabase 이관 스크립트를 실제 Postgres로 끝까지 돌려 본다(#52).

원본 DB(`kids_source_schema.sql`)와 대상 DB(마이그레이션 head)를 이 모듈에서 따로 만든다.
공유 시험 DB에는 다른 시험이 남긴 키즈 자녀가 있어 이관 가드에 걸리기 때문이다.
대상 쓰기는 시험마다 트랜잭션을 열고 되돌린다. 값은 모두 가짜.
"""

import asyncio
import json
import secrets
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncConnection
from sqlalchemy.pool import NullPool

from app.core import db
from app.core.config import settings
from jobs.migrate_kids.run import main, migrate
from jobs.migrate_kids.transform import MigrationError
from tests.postgres.conftest import ADMIN_URL, ROOT, _admin_exec

pytestmark = pytest.mark.postgres

SCHEMA_SQL = Path(__file__).with_name("kids_source_schema.sql")

U1 = UUID("00000000-0000-4000-8000-000000000001")  # 프로필·동의 있음
U2 = UUID("00000000-0000-4000-8000-000000000002")  # 프로필 없음
U3 = UUID("00000000-0000-4000-8000-000000000003")  # 탈퇴
SEED_NICKNAME = "별"
ISBN_BOOK = "9799990000001"
SCRAP_ISBN = "9799990000002"
PRESCRIBED_ISBN = "9799990000003"
BOOK_CODE = "8801234567890"  # ISBN이 아닌 13자리 상품 바코드
MAX_CHILD_ID = 11
PASSAGE = UUID("00000000-0000-4000-8000-0000000000a1")
Q1 = UUID("00000000-0000-4000-8000-0000000000b1")
Q2 = UUID("00000000-0000-4000-8000-0000000000b2")
ASSESSMENT = UUID("00000000-0000-4000-8000-0000000000c1")
T1 = datetime(2025, 1, 1, tzinfo=UTC)
T2 = datetime(2025, 2, 1, tzinfo=UTC)

SEED: list[tuple[str, dict[str, Any]]] = [
    (
        "INSERT INTO auth.users (id, email, created_at) VALUES (:id, 'x@example.com', :t)",
        {"id": U1, "t": T1},
    ),
    ("INSERT INTO auth.users (id, created_at) VALUES (:id, :t)", {"id": U2, "t": T1}),
    ("INSERT INTO auth.users (id, created_at) VALUES (:id, :t)", {"id": U3, "t": T1}),
    (
        "INSERT INTO auth.identities (user_id, provider, created_at) VALUES (:id, 'google', :t)",
        {"id": U1, "t": T1},
    ),
    (
        "INSERT INTO auth.identities (user_id, provider, created_at) VALUES (:id, 'kakao', :t)",
        {"id": U2, "t": T1},
    ),
    (
        "INSERT INTO auth.identities (user_id, provider, created_at) VALUES (:id, 'email', :t)",
        {"id": U3, "t": T1},
    ),
    (
        "INSERT INTO public.profiles (id, nickname, full_name, eula_agreed_at)"
        " VALUES (:id, :nick, '실명', :t)",
        {"id": U1, "nick": SEED_NICKNAME, "t": T1},
    ),
    (
        "INSERT INTO public.profiles (id, nickname, is_active) VALUES (:id, '떠남', false)",
        {"id": U3},
    ),
    (
        "INSERT INTO public.children (id, parent_id, name, type) VALUES"
        " (10, :u1, '아이', '유아'), (11, :u2, '아이2', 'child'), (9, :u3, '아이3', 'child')",
        {"u1": U1, "u2": U2, "u3": U3},
    ),
    (
        "INSERT INTO public.books (id, bookid, category, title, author) VALUES"
        " (1, :isbn, '국내도서>어린이>동화', '예스24 제목', '저자'),"
        " (2, 'M-0001', '국내도서>소설', '우리 책', '홍길동'),"
        " (4, :code, '국내도서>유아>놀이책', '예스24 놀이책 제목', '저자'),"
        " (3, 'A001', '추천', '사서 추천', '사서')",
        {"isbn": ISBN_BOOK, "code": BOOK_CODE},
    ),
    (
        "INSERT INTO public.read_books (user_id, child_id, book_id, observation_data) VALUES"
        " (:u1, 10, 1, CAST(:obs AS jsonb)), (:u1, 10, 2, NULL), (:u2, 11, 2, NULL),"
        " (:u2, 11, 4, NULL),"
        " (:u3, 9, 3, NULL)",
        {
            "u1": U1,
            "u2": U2,
            "u3": U3,
            "obs": json.dumps({"interest": 3, "book_title": "예스24 제목", "book_cover": "c"}),
        },
    ),
    (
        "INSERT INTO public.reading_goals (user_id, child_id, goal_type, target_books, start_date,"
        " end_date) VALUES (:u1, 10, 'weekly', 3, '2025-01-01', '2025-01-07')",
        {"u1": U1},
    ),
    (
        "INSERT INTO public.book_scraps (user_id, book_id, isbn, title, created_at) VALUES"
        " (:u1, 1, :isbn, '제목', :t1), (:u2, NULL, :scrap, '제목', :t2),"
        " (:u2, NULL, 'not-isbn', '제목', :t2)",
        {"u1": U1, "u2": U2, "isbn": ISBN_BOOK, "scrap": SCRAP_ISBN, "t1": T1, "t2": T2},
    ),
    (
        "INSERT INTO public.literacy_passages (id, title, content, grade_level, genre, word_count,"
        " char_count, embedding) VALUES (:p, '지문', '내용', 1, '동화', 10, 40, '[0.1]')",
        {"p": PASSAGE},
    ),
    (
        "INSERT INTO public.literacy_questions (id, passage_id, area, question, options,"
        " correct_answer, evidence, explanation, item_order) VALUES"
        " (:q1, :p, 'factual', '문항1', '[\"a\",\"b\",\"c\",\"d\"]', 0, '근거', '해설', 0),"
        " (:q2, :p, 'critical', '문항2', '[\"a\",\"b\",\"c\",\"d\"]', 1, '근거', '해설', 1)",
        {"q1": Q1, "q2": Q2, "p": PASSAGE},
    ),
    (
        "INSERT INTO public.literacy_assessments (id, user_id, child_id, passage_id, grade_level,"
        " reading_time_seconds, raw_wpm, effective_wpm, answers, score_vocabulary, score_factual,"
        " score_inferential, score_critical, total_bli_score, bli_tier, weakest_area,"
        " strength_area, ai_diagnosis_summary, prescribed_books) VALUES (:a, :u1, 10, :p, 1, 60,"
        " 100.5, 90.25, '[]', 50, 60, 70, 80, 65, '새싹', 'vocabulary', 'critical', '요약',"
        " CAST(:books AS jsonb))",
        {
            "a": ASSESSMENT,
            "u1": U1,
            "p": PASSAGE,
            "books": json.dumps([{"isbn13": PRESCRIBED_ISBN, "title": "t"}, {"isbn": "bad"}]),
        },
    ),
    (
        "INSERT INTO public.literacy_item_responses (session_nonce, assessment_id, question_id,"
        " passage_id, grade_level, area, selected, correct_answer, is_correct, total_score)"
        " VALUES (gen_random_uuid(), :a, :q1, :p, 1, 'factual', 0, 0, true, 65)",
        {"a": ASSESSMENT, "q1": Q1, "p": PASSAGE},
    ),
]


def run(coro: Awaitable[Any]) -> Any:
    return asyncio.run(coro)  # ty: ignore[invalid-argument-type]


async def _seed_source(url: str) -> None:
    engine = db.make_engine(url, poolclass=NullPool)
    async with engine.begin() as conn:
        for stmt in SCHEMA_SQL.read_text().split(";\n"):
            if stmt.strip():
                await conn.execute(text(stmt))
        for sql, params in SEED:
            await conn.execute(text(sql), params)
    await engine.dispose()


@pytest.fixture(scope="module")
def dbs() -> Iterator[tuple[str, str]]:
    """(원본 URL, 대상 주인 URL). 모듈이 끝나면 두 DB를 지운다."""
    if not ADMIN_URL:
        pytest.skip("TEST_DATABASE_URL이 없어 Postgres 테스트를 건너뛴다")
    suffix = secrets.token_hex(4)
    src_name, tgt_name = f"kids_src_{suffix}", f"kids_tgt_{suffix}"
    run(_admin_exec(ADMIN_URL, f"CREATE DATABASE {src_name}", f"CREATE DATABASE {tgt_name}"))
    admin = make_url(db.normalize_database_url(ADMIN_URL))
    src_url = admin.set(database=src_name).render_as_string(hide_password=False)
    tgt_url = admin.set(database=tgt_name).render_as_string(hide_password=False)
    run(_seed_source(src_url))

    saved = settings.database_url
    settings.database_url = tgt_url
    try:
        cfg = Config()
        cfg.set_main_option("script_location", str(ROOT / "migrations"))
        command.upgrade(cfg, "head")
    finally:
        settings.database_url = saved

    yield src_url, tgt_url
    run(
        _admin_exec(
            ADMIN_URL,
            f"DROP DATABASE {src_name} WITH (FORCE)",
            f"DROP DATABASE {tgt_name} WITH (FORCE)",
        )
    )


Body = Callable[[AsyncConnection, AsyncConnection], Awaitable[None]]


def in_rolled_back_target(dbs: tuple[str, str], body: Body) -> None:
    """원본 연결과 대상 트랜잭션을 열어 `body`를 돌리고 대상은 되돌린다."""

    async def go() -> None:
        src_engine = db.make_engine(dbs[0], poolclass=NullPool)
        tgt_engine = db.make_engine(dbs[1], poolclass=NullPool)
        try:
            async with src_engine.connect() as source, tgt_engine.connect() as target:
                tx = await target.begin()
                try:
                    await body(source, target)
                finally:
                    await tx.rollback()
        finally:
            await src_engine.dispose()
            await tgt_engine.dispose()

    run(go())


async def scalar(conn: AsyncConnection, sql: str, **params: Any) -> Any:
    return (await conn.execute(text(sql), params)).scalar_one()


def test_full_migration_moves_every_table_and_reports_counts_only(dbs):
    async def body(source, target):
        report = await migrate(source, target)
        assert report.counts["users"] == (2, 2)
        assert report.counts["user_consents"] == (1, 1)
        assert report.counts["kids.children"] == (2, 2)
        assert report.counts["kids.read_books"] == (4, 4)
        assert report.counts["kids.reading_goals"] == (1, 1)
        assert report.counts["book_scraps"] == (2, 2)
        assert report.counts["kids.literacy_passages"] == (1, 1)
        assert report.counts["kids.literacy_questions"] == (2, 2)
        assert report.counts["kids.literacy_assessments"] == (1, 1)
        assert report.counts["kids.literacy_item_responses"] == (1, 1)
        assert report.notes["books_dropped"] == 1
        # 연령 구분: 키즈 앱의 네 값은 옮기고, 아닌 값은 비운다(API가 생년월일로 계산)
        assert report.notes["children_age_group_dropped"] == 1
        assert (await scalar(target, "SELECT age_group FROM kids.children WHERE id = 10")) == "유아"
        assert await scalar(target, "SELECT age_group FROM kids.children WHERE id = 11") is None
        # ISBN 아닌 13자리 번호 도서는 번호만(예스24 제목 저장 안 함), 기록은 그 도서를 가리킨다
        assert (
            await scalar(
                target,
                "SELECT count(*) FROM kids.read_books r JOIN books b ON b.id = r.book_id"
                " WHERE b.isbn13 = :c AND b.title IS NULL AND b.created_by IS NULL",
                c=BOOK_CODE,
            )
            == 1
        )
        assert report.notes["scraps_dropped"] == 1

        assert await scalar(target, "SELECT count(*) FROM users WHERE firebase_uid IS NULL") == 2
        assert await scalar(target, "SELECT auth_provider FROM users WHERE id = :id", id=U2) == (
            "kakao"
        )
        # 직접 입력 도서는 참조한 회원 2명에게 한 권씩(탈퇴 회원의 사서 추천 도서는 버림)
        assert await scalar(target, "SELECT count(*) FROM books WHERE created_by IS NOT NULL") == 2
        assert (
            await scalar(
                target,
                "SELECT count(*) FROM kids.read_books r JOIN books b ON b.id = r.book_id"
                " WHERE b.created_by IS NOT NULL AND b.created_by <> r.user_id",
            )
            == 0
        )
        assert (
            await scalar(
                target,
                "SELECT count(*) FROM books WHERE isbn13 IN (:a, :b) AND title IS NULL",
                a=ISBN_BOOK,
                b=SCRAP_ISBN,
            )
            == 2
        )
        assert (
            await scalar(target, "SELECT category_code FROM books WHERE isbn13 = :i", i=ISBN_BOOK)
            == "CHILD_YA"
        )
        assert (
            await scalar(
                target,
                "SELECT count(*) FROM kids.read_books WHERE observation_data ?| array['book_title',"
                " 'book_cover']",
            )
            == 0
        )
        assert (
            await scalar(
                target, "SELECT count(*) FROM kids.read_books WHERE observation_data ? 'interest'"
            )
            == 1
        )
        assert await scalar(target, "SELECT prescribed_isbns FROM kids.literacy_assessments") == [
            PRESCRIBED_ISBN
        ]
        assert (
            await scalar(target, "SELECT nextval(pg_get_serial_sequence('kids.children', 'id'))")
            == MAX_CHILD_ID + 1
        )

    in_rolled_back_target(dbs, body)


def test_existing_isbn_book_and_existing_user_are_reused_not_duplicated(dbs):
    async def body(source, target):
        await target.execute(text("INSERT INTO books (isbn13) VALUES (:i)"), {"i": ISBN_BOOK})
        await target.execute(
            text("INSERT INTO users (id, auth_provider, nickname) VALUES (:id, 'google', '기존')"),
            {"id": U1},
        )
        report = await migrate(source, target)
        assert report.counts["users"] == (2, 1)
        assert (
            await scalar(target, "SELECT count(*) FROM books WHERE isbn13 = :i", i=ISBN_BOOK) == 1
        )
        book_id = await scalar(target, "SELECT id FROM books WHERE isbn13 = :i", i=ISBN_BOOK)
        assert (
            await scalar(
                target, "SELECT count(*) FROM kids.read_books WHERE book_id = :b", b=book_id
            )
            == 1
        )

    in_rolled_back_target(dbs, body)


def test_existing_transition_user_row_is_merged_with_migrated_profile(dbs):
    """docs/09 2장: 전환기 행은 이관 값으로 갱신한다(firebase_uid·관리자 권한은 유지)."""

    async def body(source, target):
        await target.execute(
            text(
                "INSERT INTO users (id, auth_provider, nickname, firebase_uid, is_admin)"
                " VALUES (:id, 'google', '기존', 'fb-uid', true)"
            ),
            {"id": U1},
        )
        report = await migrate(source, target)
        assert report.notes["users_existing"] == 1
        row = (
            await target.execute(
                text(
                    "SELECT nickname, firebase_uid, is_admin, created_at FROM users WHERE id = :id"
                ),
                {"id": U1},
            )
        ).one()
        assert row.nickname == SEED_NICKNAME
        assert row.firebase_uid == "fb-uid"
        assert row.is_admin is True
        assert row.created_at == T1

    in_rolled_back_target(dbs, body)


def test_transition_row_of_member_gone_from_supabase_is_deleted(dbs):
    """docs/09 2장: Supabase auth.users에 없는 회원의 전환기 행(firebase_uid 없음)은 지운다."""
    gone, firebase_member = uuid4(), uuid4()

    async def body(source, target):
        await target.execute(
            text(
                "INSERT INTO users (id, auth_provider, firebase_uid) VALUES"
                " (:gone, 'google', NULL), (:fb, 'google', 'adult-uid')"
            ),
            {"gone": gone, "fb": firebase_member},
        )
        report = await migrate(source, target)
        assert report.notes["users_missing_deleted"] == 1
        assert await scalar(target, "SELECT count(*) FROM users WHERE id = :id", id=gone) == 0
        assert (
            await scalar(target, "SELECT count(*) FROM users WHERE id = :id", id=firebase_member)
            == 1
        )

    in_rolled_back_target(dbs, body)


def test_record_whose_member_is_not_the_childs_parent_stops_the_migration(dbs):
    async def body(source, target):
        await source.execute(
            text("INSERT INTO public.read_books (user_id, child_id) VALUES (:u2, 10)"),
            {"u2": U2},
        )
        with pytest.raises(MigrationError, match="자녀 주인과 다른 기록 1건"):
            await migrate(source, target)

    in_rolled_back_target(dbs, body)


def test_withdrawn_member_row_made_during_transition_is_deleted(dbs):
    async def body(source, target):
        await target.execute(
            text("INSERT INTO users (id, auth_provider) VALUES (:id, 'email')"), {"id": U3}
        )
        report = await migrate(source, target)
        assert report.notes["users_withdrawn_deleted"] == 1
        assert await scalar(target, "SELECT count(*) FROM users WHERE id = :id", id=U3) == 0

    in_rolled_back_target(dbs, body)


@pytest.mark.parametrize("target_kind", ["supabase", "firebase"])
def test_member_already_queued_for_deletion_is_not_migrated(dbs, target_kind):
    # 공용 API에서 탈퇴해 회원 행은 지워졌는데 Supabase 계정이 아직 덤프에 남은 경우
    async def body(source, target):
        await target.execute(
            text("INSERT INTO account_deletion_tasks (target, subject) VALUES (:t, :s)"),
            {"t": target_kind, "s": str(U2)},
        )
        report = await migrate(source, target)
        assert report.notes["users_deletion_requested"] == 1
        assert report.counts["users"] == (1, 1)
        for sql in (
            "SELECT count(*) FROM users WHERE id = :id",
            "SELECT count(*) FROM kids.children WHERE parent_id = :id",
            "SELECT count(*) FROM kids.read_books WHERE user_id = :id",
            "SELECT count(*) FROM book_scraps WHERE user_id = :id",
            "SELECT count(*) FROM books WHERE created_by = :id",
        ):
            assert await scalar(target, sql, id=U2) == 0, sql

    in_rolled_back_target(dbs, body)


def test_second_run_stops_without_writing(dbs):
    async def body(source, target):
        await migrate(source, target)
        users = await scalar(target, "SELECT count(*) FROM users")
        with pytest.raises(MigrationError, match="이미 키즈 자녀"):
            await migrate(source, target)
        assert await scalar(target, "SELECT count(*) FROM users") == users

    in_rolled_back_target(dbs, body)


def test_dry_run_leaves_target_empty(dbs, monkeypatch):
    monkeypatch.setattr(settings, "database_url", dbs[1])
    assert run(main(dbs[0], apply=False)) == 0

    async def body(_source, target):
        assert await scalar(target, "SELECT count(*) FROM kids.children") == 0
        assert await scalar(target, "SELECT count(*) FROM users") == 0

    in_rolled_back_target(dbs, body)


def test_output_has_counts_and_no_member_values(dbs, monkeypatch, capsys):
    monkeypatch.setattr(settings, "database_url", dbs[1])
    run(main(dbs[0], apply=False))
    out = capsys.readouterr().out
    assert "kids.children" in out
    assert SEED_NICKNAME not in out
    assert "실명" not in out
    for user_id in (U1, U2, U3):
        assert str(user_id) not in out


def test_apply_commits_and_failure_returns_1(dbs, monkeypatch, capsys):
    monkeypatch.setattr(settings, "database_url", dbs[1])
    try:
        assert run(main(dbs[0], apply=True)) == 0

        async def body(_source, target):
            assert await scalar(target, "SELECT count(*) FROM kids.children") == 2

        in_rolled_back_target(dbs, body)
        # 두 번째 실행은 가드에 걸려 1로 끝난다
        assert run(main(dbs[0], apply=True)) == 1
        assert "이미 키즈 자녀" in capsys.readouterr().out
    finally:
        run(
            _admin_exec(
                dbs[1],
                "TRUNCATE users, books, kids.literacy_passages, kids.literacy_word_answers CASCADE",
            )
        )

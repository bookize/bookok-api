"""성인 독서 기록·연간 목표 테이블 규칙(app/modules/bookok/models.py): 중복 방지, 값 범위."""

import asyncio
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError

from app.core.books import Book, Category
from app.core.users import User
from app.modules.bookok.models import REVIEW_MAX_LENGTH, ReadingGoal, ReadingRecord
from app.modules.bookok.records.schemas import REVIEW_MAX_LENGTH as API_REVIEW_MAX_LENGTH


def _insert(maker, *rows) -> None:
    async def go():
        async with maker() as session, session.begin():
            session.add_all(rows)

    asyncio.run(go())


@pytest.fixture
def seeded(memory_db):
    """회원 두 명과 ISBN 도서 한 권."""
    a, b = User(id=uuid4(), auth_provider="google"), User(id=uuid4(), auth_provider="google")
    book = Book(id=uuid4(), isbn13="9791100000001")
    _insert(memory_db, Category(code="ETC", name="기타", sort_order=15), a, b, book)
    return memory_db, a, b, book


def _record(user: User, book: Book, **fields) -> ReadingRecord:
    values = {"read_date": date(2026, 12, 1), "rating": 4.5, **fields}
    return ReadingRecord(user_id=user.id, book_id=book.id, **values)


def test_review_limit_matches_api_schema():
    assert REVIEW_MAX_LENGTH == API_REVIEW_MAX_LENGTH


def test_record_columns_hold_no_external_book_info():
    """책 정보는 book_id로만 잇는다. 예스24 제목·표지 등 컬럼을 두지 않는다(약관)."""
    assert {c.key for c in inspect(ReadingRecord).columns} == {
        "id",
        "user_id",
        "book_id",
        "read_date",
        "rating",
        "review",
        "category_override",
        "created_at",
        "updated_at",
    }
    assert {c.key for c in inspect(ReadingGoal).columns} == {"user_id", "year", "target_count"}


def test_rating_comes_back_as_float(seeded):
    maker, a, _, book = seeded
    _insert(maker, _record(a, book, rating=4.5))

    async def read() -> object:
        async with maker() as session:
            return (await session.execute(select(ReadingRecord.rating))).scalar_one()

    value = asyncio.run(read())
    assert value == 4.5
    assert isinstance(value, float)


def test_same_book_same_day_is_rejected_but_reread_and_other_member_are_allowed(seeded):
    maker, a, b, book = seeded
    _insert(maker, _record(a, book))
    _insert(maker, _record(a, book, read_date=date(2026, 12, 2)))  # 재독은 다른 날짜
    _insert(maker, _record(b, book))  # 다른 회원은 같은 책·같은 날도 된다
    with pytest.raises(IntegrityError):
        _insert(maker, _record(a, book))


def test_review_over_limit_is_rejected(seeded):
    maker, a, _, book = seeded
    _insert(maker, _record(a, book, review="가" * REVIEW_MAX_LENGTH))
    with pytest.raises(IntegrityError):
        _insert(
            maker,
            _record(a, book, read_date=date(2026, 12, 2), review="가" * (REVIEW_MAX_LENGTH + 1)),
        )


def test_goal_is_one_per_year_with_valid_range(seeded):
    maker, a, _, _ = seeded
    _insert(maker, ReadingGoal(user_id=a.id, year=2026, target_count=30))
    _insert(maker, ReadingGoal(user_id=a.id, year=2027, target_count=1000))
    with pytest.raises(IntegrityError):  # 같은 연도 두 번
        _insert(maker, ReadingGoal(user_id=a.id, year=2026, target_count=10))


@pytest.mark.parametrize(
    "fields",
    [
        {"year": 1899, "target_count": 10},
        {"year": 2101, "target_count": 10},
        {"year": 2026, "target_count": 0},
        {"year": 2026, "target_count": 1001},
    ],
    ids=["year-low", "year-high", "target-zero", "target-over"],
)
def test_goal_checks_reject(seeded, fields):
    maker, a, _, _ = seeded
    with pytest.raises(IntegrityError):
        _insert(maker, ReadingGoal(user_id=a.id, **fields))

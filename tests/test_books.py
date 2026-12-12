"""공통 도서 테이블 규칙(app/core/books.py): 소유 CHECK, 외부 도서 정보 저장 금지, 카테고리 시드."""

import asyncio
import importlib.util
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError

from app.core.books import Book, BookScrap, Category
from app.core.categories import CATEGORIES
from app.core.users import User

ROOT = Path(__file__).resolve().parents[1]


def _migration(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "migrations" / "versions" / name)
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_seeds_same_categories_as_code():
    seeded = _migration("0004_common_tables.py").CATEGORIES
    assert seeded == tuple((c.code, c.name) for c in CATEGORIES)
    assert len(seeded) == 15
    assert seeded[-1] == ("ETC", "기타")  # category_code 기본값


def test_book_columns_hold_no_external_book_info():
    """예스24 제목·소개·목차·표지·출판사 컬럼을 두지 않는다(약관).

    컬럼을 늘리면 이 목록을 검토한다.
    """
    assert {c.key for c in inspect(Book).columns} == {
        "id",
        "isbn13",
        "category_code",
        "title",
        "authors",
        "created_by",
        "created_at",
    }
    assert {c.key for c in inspect(BookScrap).columns} == {"user_id", "book_id", "created_at"}


def _insert(maker, *rows) -> None:
    async def go():
        async with maker() as session, session.begin():
            session.add_all(rows)

    asyncio.run(go())


@pytest.fixture
def seeded(memory_db):
    owner = User(id=uuid4(), auth_provider="google")
    _insert(memory_db, Category(code="ETC", name="기타", sort_order=15), owner)
    return memory_db, owner


def test_isbn_book_and_manual_book_are_allowed(seeded):
    maker, owner = seeded
    _insert(
        maker,
        Book(isbn13="9791100000001"),
        Book(title="우리 동네 그림책", authors=["직접 입력"], created_by=owner.id),
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"isbn13": "9791100000002", "title": "예스24 제목"},  # ISBN 도서에 제목 저장
        {"isbn13": "9791100000003", "authors": ["저자"]},  # ISBN 도서에 저자 저장
        {"isbn13": "9791100000004", "owned": True},  # ISBN 도서에 주인
        {"title": "주인 없는 직접 입력"},  # 직접 입력 도서에 주인 없음
        {"owned": True},  # 직접 입력 도서에 제목 없음
    ],
    ids=["isbn-with-title", "isbn-with-authors", "isbn-with-owner", "manual-no-owner", "no-title"],
)
def test_book_checks_reject(seeded, fields):
    maker, owner = seeded
    owned = fields.pop("owned", False)
    with pytest.raises(IntegrityError):
        _insert(maker, Book(created_by=owner.id if owned else None, **fields))

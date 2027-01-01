"""독서 기록 서비스를 실제 Postgres(api_core 역할, RLS)로 확인한다(#56).

메모리 SQLite 테스트(app/modules/bookok/records/tests/test_service.py)가 보지 못하는 것:
충돌 뒤 savepoint 복구, uuid 키셋 비교, 본인 행만 보이는 RLS 아래의 도서 생성·참조, `updated_at`
갱신. 예스24는 catalog.lookup 대역을 쓴다(실제 호출 없음). 테스트 데이터는 가짜 uuid·ISBN만 쓴다.
"""

import asyncio
import secrets
from collections.abc import Awaitable
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.errors import InvalidField
from app.integrations.llm import client as llm_client
from app.integrations.yes24 import catalog
from app.integrations.yes24.catalog import Yes24Book
from app.modules.bookok.insights import service as insight_service
from app.modules.bookok.records import service
from app.modules.bookok.records.errors import DuplicateRecord, RecordNotFound
from app.modules.bookok.records.schemas import (
    CalendarQuery,
    CreateManualBookRequest,
    CreateRecordRequest,
    ListRecordsQuery,
    UpdateRecordRequest,
)

pytestmark = [pytest.mark.postgres, pytest.mark.usefixtures("app_db")]


def run(coro: Awaitable[Any]) -> Any:
    return asyncio.run(coro)  # ty: ignore[invalid-argument-type]


async def _owner_scalar(engine: AsyncEngine, sql: str, **params: Any) -> Any:
    async with engine.begin() as conn:
        return (await conn.execute(text(sql), params)).scalar_one()


@pytest.fixture
def members(owner_engine: AsyncEngine) -> tuple[UUID, UUID]:
    a, b = uuid4(), uuid4()
    for user_id in (a, b):
        run(
            _owner_scalar(
                owner_engine,
                "INSERT INTO users (id, auth_provider) VALUES (:id, 'google') RETURNING 1",
                id=user_id,
            )
        )
    return a, b


@pytest.fixture
def new_isbn(monkeypatch) -> str:
    """이 테스트에서만 예스24에 있는 ISBN(DB는 세션 동안 공유되므로 테스트마다 새로 만든다)."""
    isbn = f"979{secrets.randbelow(10**10):010d}"

    async def lookup(isbn13: str) -> Yes24Book | None:
        if isbn13 != isbn:
            return None
        return Yes24Book(isbn13=isbn, title="t", source_category="국내도서>소설/시/희곡>한국소설")

    monkeypatch.setattr(catalog, "lookup", lookup)
    return isbn


def make(book: dict[str, Any], day: str = "2026-01-10", **extra: Any) -> CreateRecordRequest:
    return CreateRecordRequest.model_validate({**book, "readDate": day, "rating": 4, **extra})


def manual(user_id: UUID, title: str) -> UUID:
    req = CreateManualBookRequest.model_validate({"title": title})
    return run(service.create_manual_book(user_id, req)).id


def listing(user_id: UUID, **query: Any):
    return run(service.list_records(user_id, ListRecordsQuery.model_validate(query)))


def test_isbn_record_conflict_does_not_break_the_connection(members, new_isbn):
    a, b = members
    book = {"isbn13": new_isbn}
    first = run(service.create_record(a, make(book)))
    assert (first.isbn13, first.book_category, first.title) == (new_isbn, "NOVEL", None)

    with pytest.raises(DuplicateRecord):
        run(service.create_record(a, make(book)))
    run(service.create_record(a, make(book, day="2026-01-11")))  # 재독
    other = run(service.create_record(b, make(book)))  # 다른 회원, 같은 공유 도서
    assert other.book_id == first.book_id

    assert len(listing(a).items) == 2
    assert len(listing(b).items) == 1


def test_manual_book_is_usable_only_by_its_creator(members):
    a, b = members
    book_id = manual(a, "우리 동네 그림책")
    row = run(service.create_record(a, make({"bookId": str(book_id)})))
    assert (row.isbn13, row.title) == (None, "우리 동네 그림책")

    with pytest.raises(InvalidField):  # 남의 직접 입력 도서는 API가 먼저 400으로 막는다
        run(service.create_record(b, make({"bookId": str(book_id)})))
    with pytest.raises(RecordNotFound):  # 남의 기록은 보이지 않는다
        run(service.get_record(b, row.id))


def test_keyset_pagination_is_stable_with_same_day_records(members):
    a, _ = members
    books = [manual(a, f"책 {i}") for i in range(3)]
    for day, book in [
        ("2026-03-05", books[0]),
        ("2026-03-05", books[1]),  # 같은 날: uuid로 순서를 가른다
        ("2026-03-05", books[2]),
        ("2026-04-01", books[0]),
        ("2026-02-01", books[1]),
    ]:
        run(service.create_record(a, make({"bookId": str(book)}, day=day)))

    whole = [r.id for r in listing(a).items]
    assert len(whole) == len(set(whole)) == 5

    seen, cursor = [], None
    for _ in range(10):
        page = listing(a, limit=2, **({"cursor": cursor} if cursor else {}))
        seen += [r.id for r in page.items]
        cursor = page.next_cursor
        if cursor is None:
            break
    assert seen == whole


def test_update_delete_and_date_conflict(members, owner_engine):
    a, b = members
    book_id = manual(a, "수정할 책")
    first = run(service.create_record(a, make({"bookId": str(book_id)}, day="2026-01-10")))
    second = run(service.create_record(a, make({"bookId": str(book_id)}, day="2026-01-11")))

    run(service.update_record(a, first.id, UpdateRecordRequest.model_validate({"rating": 5})))
    refreshed = run(
        _owner_scalar(
            owner_engine,
            "SELECT updated_at > created_at FROM reading_records WHERE id = :id",
            id=first.id,
        )
    )
    assert refreshed is True  # 수정은 새 트랜잭션이라 now()가 만든 시각보다 뒤다

    with pytest.raises(DuplicateRecord):
        run(
            service.update_record(
                a, second.id, UpdateRecordRequest.model_validate({"readDate": "2026-01-10"})
            )
        )
    assert run(service.get_record(a, second.id)).read_date.isoformat() == "2026-01-11"

    with pytest.raises(RecordNotFound):  # 남의 기록은 고치거나 지울 수 없다
        run(service.delete_record(b, first.id))
    run(service.delete_record(a, first.id))
    with pytest.raises(RecordNotFound):
        run(service.get_record(a, first.id))


def test_calendar_export_and_insight_read_only_my_records(members, monkeypatch):
    a, b = members
    first, second = manual(a, "먼저 등록"), manual(a, "나중 등록")
    for book_id in (first, second):
        run(service.create_record(a, make({"bookId": str(book_id)})))
    run(service.create_record(b, make({"bookId": str(manual(b, "남의 책"))})))

    month = run(service.calendar(a, CalendarQuery(year=2026, month=1)))
    (day,) = month.days
    assert [(i.title, i.rating) for i in day.items] == [("먼저 등록", 4.0), ("나중 등록", 4.0)]

    text_ = run(service.export_csv(a)).decode("utf-8-sig")
    assert [line.split(",")[1] for line in text_.splitlines()] == ["제목", "나중 등록", "먼저 등록"]

    prompts: list[str] = []

    async def chat_json(_system: str, user: str, **_: Any) -> dict[str, Any]:
        prompts.append(user)
        return {
            "headline": "h",
            "summary": "s",
            "suggestedCategory": "NOVEL",
            "detailedReport": "d",
            "recommendedPrompt": "p",
        }

    monkeypatch.setattr(llm_client, "chat_json", chat_json)
    run(insight_service.create_insight(a, None))
    assert "최근 독서 기록 2건\n평균 평점: 4.0점" in prompts[0]

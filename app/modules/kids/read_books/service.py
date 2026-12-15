"""자녀 독서 기록 등록·목록·요약.

- 책 기록: ISBN이 `books`에 없을 때만 예스24로 확인하고 ISBN과 카테고리만 저장한다(books.py)
- 챌린지: 책 없이 `observation_data`에 제목·감상을 둔다(옛 앱과 같은 키 `book_title`·`review`·
  `is_challenge`). 자녀마다 한국 날짜로 하루 한 번(#50 결정). 동시 요청은 자녀마다 줄 세운다
- 응답의 책 정보는 DB 트랜잭션이 끝난 뒤 예스24에서 채운다
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from app.core.dates import today_kst
from app.modules.kids import books, store
from app.modules.kids.cursor import decode_cursor, encode_cursor
from app.modules.kids.kst import as_utc, kst_date, kst_day_start

from . import repository
from .repository import ReadBookRow
from .schemas import (
    OBSERVATION_KEYS,
    SUMMARY_DATE_DAYS,
    CategoryCount,
    CreateReadBookRequest,
    ListReadBooksQuery,
    ReadBookItem,
    ReadBookSummary,
)


class ChildNotFound(Exception):
    """자녀가 없거나 내 자녀가 아니다. 404 not_found."""


class ChallengeAlreadyDone(Exception):
    """이 자녀는 오늘(한국 날짜) 챌린지를 이미 기록했다. 409 challenge_already_done."""


@dataclass(frozen=True)
class ReadBookPage:
    items: list[ReadBookRow]
    next_cursor: str | None


async def _require_child(user_id: UUID, child_id: int) -> None:
    async with store.transaction(user_id) as session:
        if not await store.owns_child(session, user_id, child_id):
            raise ChildNotFound


async def create(user_id: UUID, child_id: int, req: CreateReadBookRequest) -> ReadBookRow:
    await _require_child(user_id, child_id)  # 남의 자녀면 예스24를 부르기 전에 끝낸다
    book_id = await books.resolve_isbn_book(user_id, req.isbn13) if req.isbn13 is not None else None
    now = datetime.now(UTC)
    values: dict[str, Any] = {"book_id": book_id, "read_date": now}
    if req.challenge is not None:
        observation: dict[str, Any] = {"is_challenge": True, "book_title": req.challenge.title}
        if req.challenge.review is not None:
            observation["review"] = req.challenge.review
        values["observation_data"] = observation
    else:
        values |= {
            "rating": req.rating,
            "difficulty_rating": req.difficulty_rating,
            "reading_time_minutes": req.reading_time_minutes,
            "observation_data": req.observation_values(),
        }
    async with store.transaction(user_id) as session:
        if not await store.owns_child(session, user_id, child_id):
            raise ChildNotFound  # 예스24 조회 사이에 자녀가 지워졌다
        if req.challenge is not None:
            await store.lock(session, f"kids.read_books.challenge:{child_id}")
            today = kst_day_start(today_kst(now))
            if await repository.has_challenge_since(session, user_id, child_id, today):
                raise ChallengeAlreadyDone
        record_id = await repository.add(session, user_id, child_id, **values)
        row = await repository.get(session, user_id, record_id)
    if row is None:
        raise RuntimeError("방금 만든 기록을 읽지 못했다")
    return row


async def list_page(user_id: UUID, child_id: int, query: ListReadBooksQuery) -> ReadBookPage:
    """잘못된 커서는 InvalidCursor(라우터가 400으로 바꾼다)."""
    after = decode_cursor(query.cursor) if query.cursor is not None else None
    async with store.transaction(user_id) as session:
        if not await store.owns_child(session, user_id, child_id):
            raise ChildNotFound
        items, has_more = await repository.list_page(
            session, user_id, child_id, isbn13=query.isbn13, limit=query.limit, after=after
        )
    last = items[-1] if items else None
    next_cursor = encode_cursor(as_utc(last.read_date), last.id) if has_more and last else None
    return ReadBookPage(items=items, next_cursor=next_cursor)


def _month_start(day: date, months_back: int = 0) -> date:
    year, month = day.year, day.month - months_back
    while month < 1:
        year, month = year - 1, month + 12
    return date(year, month, 1)


async def summary(user_id: UUID, child_id: int, today: date | None = None) -> ReadBookSummary:
    async with store.transaction(user_id) as session:
        if not await store.owns_child(session, user_id, child_id):
            raise ChildNotFound
        rows = await repository.dates_and_categories(session, user_id, child_id)
    today = today or today_kst()
    this_month, last_month = _month_start(today), _month_start(today, 1)
    since = today - timedelta(days=SUMMARY_DATE_DAYS - 1)
    days = [kst_date(read_at) for read_at, _ in rows]
    categories: dict[str, int] = {}
    for _, category in rows:
        if category is not None:
            categories[category] = categories.get(category, 0) + 1
    return ReadBookSummary(
        total_count=len(rows),
        this_month_count=sum(1 for d in days if d >= this_month),
        last_month_count=sum(1 for d in days if last_month <= d < this_month),
        category_counts=[
            CategoryCount(category=c, count=n)
            for c, n in sorted(categories.items(), key=lambda kv: (-kv[1], kv[0]))
        ],
        read_dates=sorted({d for d in days if since <= d <= today}, reverse=True),
    )


# ---- 응답 만들기 ----


def _item(row: ReadBookRow, yes24: Any) -> ReadBookItem:
    data = row.observation_data if isinstance(row.observation_data, dict) else {}
    is_challenge = row.book_id is None  # 책 없는 기록은 모두 챌린지다(옛 앱과 같다)
    observation = {k: v for k in OBSERVATION_KEYS if isinstance(v := data.get(k), str) and v}

    def text(key: str) -> str | None:
        value = data.get(key)
        return value if isinstance(value, str) and value else None

    book = (
        books.kids_book(
            row.book_id,
            row.isbn13,
            row.category_code or "ETC",
            row.title,
            row.authors,
            yes24,
        )
        if row.book_id is not None
        else None
    )
    return ReadBookItem(
        id=row.id,
        read_date=as_utc(row.read_date),
        rating=row.rating,
        difficulty_rating=row.difficulty_rating,
        reading_time_minutes=row.reading_time_minutes,
        observation=observation,
        is_challenge=is_challenge,
        challenge_title=text("book_title") if is_challenge else None,
        challenge_review=text("review") if is_challenge else None,
        book=book,
    )


async def to_items(rows: list[ReadBookRow]) -> list[ReadBookItem]:
    found = await books.lookup_books([r.isbn13 for r in rows if r.isbn13 is not None])
    return [_item(r, found.get(r.isbn13) if r.isbn13 is not None else None) for r in rows]

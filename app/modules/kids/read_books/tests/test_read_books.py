"""자녀 독서 기록 API(/api/v1/kids/children/{id}/read-books). 메모리 SQLite, 가짜 데이터만.

역할·RLS(남의 자녀 기록 금지)는 tests/postgres/test_kids_api.py.
"""

import asyncio
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.modules.kids.conftest import ISBN_A, ISBN_B, ISBN_MISSING, add_child, auth
from app.modules.kids.models import ReadBook
from app.modules.kids.read_books import service

pytestmark = pytest.mark.usefixtures("kids_cloudsql")


def url(child_id: int) -> str:
    return f"/api/v1/kids/children/{child_id}/read-books"


def test_create_book_record_stores_only_isbn_and_category(client, parent, yes24, memory_db):
    child_id = add_child(client, parent)
    resp = client.post(
        url(child_id),
        json={
            "isbn13": ISBN_A,
            "rating": 5,
            "difficultyRating": "적당",
            "readingTimeMinutes": 20,
            "observation": {"fluency": " 술술 읽어요 ", "critical": ""},
        },
        headers=auth(parent),
    )
    assert resp.status_code == 201, resp.text
    item = resp.json()
    assert item["rating"] == 5
    assert item["difficultyRating"] == "적당"
    assert item["readingTimeMinutes"] == 20
    assert item["observation"] == {"fluency": "술술 읽어요"}
    assert item["isChallenge"] is False
    assert item["challengeTitle"] is None
    assert item["book"]["isbn13"] == ISBN_A
    assert item["book"]["title"] == "가짜 그림책"
    assert item["book"]["author"] == "홍길동"
    assert item["book"]["coverUrl"] == "https://image.example/a.jpg"
    assert item["book"]["category"] != "ETC"

    async def stored():
        async with memory_db() as s:
            return (await s.execute(select(ReadBook.observation_data))).scalar_one()

    assert asyncio.run(stored()) == {"fluency": "술술 읽어요"}  # 예스24 정보는 저장하지 않는다


def test_duplicate_and_missing_book(client, parent, yes24):
    child_id = add_child(client, parent)
    assert (
        client.post(url(child_id), json={"isbn13": ISBN_A}, headers=auth(parent)).status_code == 201
    )
    dup = client.post(url(child_id), json={"isbn13": ISBN_A}, headers=auth(parent))
    assert dup.status_code == 409
    assert dup.json() == {"error": "duplicate_record"}
    lookups = len(yes24.lookups)
    other_child = add_child(client, parent, "나")
    assert (
        client.post(url(other_child), json={"isbn13": ISBN_A}, headers=auth(parent)).status_code
        == 201
    )
    # 이미 있는 ISBN은 예스24로 확인하지 않는다(응답의 책 정보 조회만 한다)
    assert yes24.lookups[lookups:] == [ISBN_A]

    missing = client.post(url(child_id), json={"isbn13": ISBN_MISSING}, headers=auth(parent))
    assert missing.status_code == 404
    assert missing.json() == {"error": "book_not_found"}


def test_upstream_down_for_new_isbn_is_503(client, parent, yes24):
    child_id = add_child(client, parent)
    yes24.down = True
    resp = client.post(url(child_id), json={"isbn13": ISBN_A}, headers=auth(parent))
    assert resp.status_code == 503


def test_other_parents_child_is_404_without_calling_yes24(client, parent, yes24):
    child_id = add_child(client, parent)
    other = auth(uuid4())
    for resp in (
        client.post(url(child_id), json={"isbn13": ISBN_A}, headers=other),
        client.get(url(child_id), headers=other),
        client.get(f"{url(child_id)}/summary", headers=other),
    ):
        assert resp.status_code == 404
        assert resp.json() == {"error": "not_found"}
    assert yes24.lookups == []


def test_challenge_once_per_day(client, parent, yes24):
    child_id = add_child(client, parent)
    resp = client.post(
        url(child_id),
        json={"challenge": {"title": " 엄마랑 읽은 책 ", "review": "  "}},
        headers=auth(parent),
    )
    assert resp.status_code == 201
    item = resp.json()
    assert item["isChallenge"] is True
    assert item["challengeTitle"] == "엄마랑 읽은 책"
    assert item["challengeReview"] is None
    assert item["book"] is None
    again = client.post(url(child_id), json={"challenge": {"title": "또"}}, headers=auth(parent))
    assert again.status_code == 409
    assert again.json() == {"error": "challenge_already_done"}
    other_child = add_child(client, parent, "나")
    assert (
        client.post(
            url(other_child), json={"challenge": {"title": "또"}}, headers=auth(parent)
        ).status_code
        == 201
    )
    assert yes24.lookups == []


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"isbn13": ISBN_A, "challenge": {"title": "x"}},
        {"challenge": {"title": "x"}, "rating": 3},
        {"challenge": {"title": " "}},
        {"isbn13": "12345"},
        {"isbn13": ISBN_A, "rating": 6},
        {"isbn13": ISBN_A, "rating": "4"},
        {"isbn13": ISBN_A, "difficultyRating": "보통"},
        {"isbn13": ISBN_A, "readingTimeMinutes": -1},
        {"isbn13": ISBN_A, "observation": {"book_title": "예스24 제목"}},
        {"isbn13": ISBN_A, "observation": {"fluency": "가" * 501}},
    ],
)
def test_create_validation(client, parent, payload):
    child_id = add_child(client, parent)
    resp = client.post(url(child_id), json=payload, headers=auth(parent))
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_input"


def test_list_pages_filter_and_book_info(client, parent, yes24):
    child_id = add_child(client, parent)
    client.post(url(child_id), json={"isbn13": ISBN_A}, headers=auth(parent))
    client.post(url(child_id), json={"isbn13": ISBN_B}, headers=auth(parent))
    client.post(url(child_id), json={"challenge": {"title": "챌린지"}}, headers=auth(parent))

    first = client.get(url(child_id), params={"limit": 2}, headers=auth(parent)).json()
    assert len(first["items"]) == 2
    assert first["items"][0]["isChallenge"] is True  # 최신순
    assert first["nextCursor"]
    second = client.get(
        url(child_id), params={"limit": 2, "cursor": first["nextCursor"]}, headers=auth(parent)
    ).json()
    assert [i["book"]["isbn13"] for i in second["items"]] == [ISBN_A]
    assert second["nextCursor"] is None

    only_b = client.get(url(child_id), params={"isbn13": ISBN_B}, headers=auth(parent)).json()
    assert [i["book"]["isbn13"] for i in only_b["items"]] == [ISBN_B]
    assert only_b["items"][0]["book"]["author"] is None  # 예스24에 저자 없음

    bad = client.get(url(child_id), params={"cursor": "%%%"}, headers=auth(parent))
    assert bad.status_code == 400
    assert bad.json() == {"error": "invalid_input", "field": "cursor"}


def test_list_keeps_record_when_yes24_is_down(client, parent, yes24):
    child_id = add_child(client, parent)
    client.post(url(child_id), json={"isbn13": ISBN_A}, headers=auth(parent))
    yes24.down = True
    items = client.get(url(child_id), headers=auth(parent)).json()["items"]
    assert items[0]["book"]["isbn13"] == ISBN_A
    assert items[0]["book"]["title"] is None


def test_summary(client, parent, yes24, memory_db):
    child_id = add_child(client, parent)
    client.post(url(child_id), json={"isbn13": ISBN_A}, headers=auth(parent))
    client.post(url(child_id), json={"challenge": {"title": "챌린지"}}, headers=auth(parent))
    body = client.get(f"{url(child_id)}/summary", headers=auth(parent)).json()
    assert body["totalCount"] == 2
    assert body["thisMonthCount"] == 2
    assert body["lastMonthCount"] == 0
    assert [c["count"] for c in body["categoryCounts"]] == [1]  # 챌린지는 카테고리 없음
    assert len(body["readDates"]) == 1


def test_summary_counts_by_kst_month(client, parent, memory_db):
    """한국 날짜 기준: 12월 1일 0시 30분(KST)은 UTC로 11월 30일이지만 이번 달이다."""
    child_id = add_child(client, parent)
    kst_dec_1 = datetime(2026, 11, 30, 15, 30, tzinfo=UTC)

    async def seed():
        async with memory_db() as s, s.begin():
            for at in (kst_dec_1, kst_dec_1 - timedelta(hours=1), kst_dec_1 - timedelta(days=200)):
                s.add(ReadBook(user_id=parent, child_id=child_id, read_date=at, created_at=at))

    asyncio.run(seed())
    summary = asyncio.run(_summary(parent, child_id, date(2026, 12, 15)))
    assert (summary.this_month_count, summary.last_month_count) == (1, 1)
    assert summary.read_dates == [date(2026, 12, 1), date(2026, 11, 30)]


async def _summary(parent, child_id, today):
    return await service.summary(parent, child_id, today)

"""독서 통계 API(/api/v1/reading-records/stats): 인증, 기간, 회원 격리, 예스24를 부르지 않음.

메모리 SQLite와 테스트 키를 쓴다. 기록은 기록 API로 만들고, 통계가 그것을 올바르게 읽는지 본다.
"""

from itertools import count
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.integrations.yes24 import catalog
from app.integrations.yes24.catalog import Yes24Book
from app.main import app
from tests.auth_tokens import firebase_token

pytestmark = pytest.mark.usefixtures("auth_settings")

client = TestClient(app)
_uids = count(1)
ISBN = "9791141691370"


def member() -> dict[str, str]:
    return {"Authorization": f"Bearer {firebase_token(f'statsUid{next(_uids):04d}')}"}


def manual_book(headers, category: str = "NOVEL") -> str:
    resp = client.post(
        "/api/v1/manual-books", json={"title": "책", "category": category}, headers=headers
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def add(headers, book_id: str, day: str, rating: float, **extra: Any) -> None:
    body = {"bookId": book_id, "readDate": day, "rating": rating, **extra}
    assert client.post("/api/v1/reading-records", json=body, headers=headers).status_code == 201


def stats(headers, **params: Any):
    return client.get("/api/v1/reading-records/stats", params=params, headers=headers)


@pytest.fixture
def library(memory_db):
    """2026년 3건(직접 지정 카테고리 2건 포함), 2025년 1건, 2024년 1건."""
    h = member()
    novel = manual_book(h, "NOVEL")
    add(h, novel, "2026-01-15", 4)
    add(h, novel, "2026-01-20", 3.5, categoryOverride="SCIENCE")
    add(h, novel, "2026-03-31", 5, categoryOverride="HISTORY")
    add(h, novel, "2025-12-31", 3)
    add(h, novel, "2024-07-01", 4)
    return h


def test_login_is_required(memory_db) -> None:
    resp = client.get("/api/v1/reading-records/stats")
    assert (resp.status_code, resp.json()) == (401, {"error": "unauthorized"})


def test_member_without_records_gets_empty_stats(memory_db) -> None:
    resp = stats(member())
    assert resp.status_code == 200
    body = resp.json()
    assert body["period"] == {"period": "all"}  # year·month는 null이 아니라 생략
    assert (body["totalCount"], body["avgRating"]) == (0, None)
    assert (body["buckets"], body["byCategory"], body["availableYears"]) == ([], [], [])
    assert [r["rating"] for r in body["ratingDistribution"]] == [i / 2 for i in range(1, 11)]
    assert "totalPages" not in body


def test_default_period_is_all_with_yearly_buckets(library) -> None:
    body = stats(library).json()
    assert body["period"] == {"period": "all"}
    assert body["totalCount"] == 5
    assert [(b["key"], b["count"]) for b in body["buckets"]] == [
        ("2024", 1),
        ("2025", 1),
        ("2026", 3),
    ]
    assert body["availableYears"] == [2026, 2025, 2024]


def test_year_period_uses_the_records_own_category_first(library) -> None:
    body = stats(library, period="year", year=2026).json()
    assert body["period"] == {"period": "year", "year": 2026}
    assert body["totalCount"] == 3
    assert body["avgRating"] == 4.2  # (4+3.5+5)/3 = 4.17 → 반올림
    assert [b["key"] for b in body["buckets"]] == [f"{m:02d}" for m in range(1, 13)]
    assert {b["key"]: b["count"] for b in body["buckets"] if b["count"]} == {"01": 2, "03": 1}
    # 직접 지정한 카테고리가 책의 카테고리(NOVEL)보다 우선하고, 동률은 표준 카테고리 순서
    assert [(c["category"], c["count"]) for c in body["byCategory"]] == [
        ("NOVEL", 1),
        ("SCIENCE", 1),
        ("HISTORY", 1),
    ]
    assert body["availableYears"] == [2026, 2025, 2024]  # 기간과 무관


def test_month_period_has_daily_buckets(library) -> None:
    body = stats(library, period="month", year=2026, month=1).json()
    assert body["period"] == {"period": "month", "year": 2026, "month": 1}
    assert body["totalCount"] == 2
    assert len(body["buckets"]) == 31
    assert {b["key"]: b["count"] for b in body["buckets"] if b["count"]} == {"15": 1, "20": 1}


def test_change_is_added_without_touching_existing_fields(library) -> None:
    body = stats(library, period="year", year=2026).json()
    assert (body["previousPeriodCount"], body["deltaCount"]) == (1, 2)
    body = stats(library, period="month", year=2026, month=1).json()
    assert (body["previousPeriodCount"], body["deltaCount"]) == (1, 1)  # 작년 12월 1건
    body = stats(library, period="month", year=2026, month=2).json()
    assert (body["totalCount"], body["previousPeriodCount"], body["deltaCount"]) == (0, 2, -2)

    body = stats(library).json()
    assert (body["previousPeriodCount"], body["deltaCount"]) == (None, None)
    assert set(body) == {
        "period",
        "totalCount",
        "avgRating",
        "buckets",
        "byCategory",
        "ratingDistribution",
        "availableYears",
        "previousPeriodCount",
        "deltaCount",
    }


def test_stats_only_count_my_records(library) -> None:
    other = member()
    add(other, manual_book(other), "2026-01-15", 1)
    assert stats(library).json()["totalCount"] == 5
    assert stats(other).json()["totalCount"] == 1


def test_stats_never_call_yes24(memory_db, monkeypatch) -> None:
    """통계는 DB만 읽는다. 예스24가 죽어도 쪽수 같은 책 정보 때문에 실패하지 않는다."""
    catalog.clear_cache()

    async def working(isbn13: str) -> Yes24Book:
        return Yes24Book(
            isbn13=isbn13, title="책", source_category="국내도서>소설/시/희곡>한국소설"
        )

    monkeypatch.setattr(catalog, "lookup", working)
    h = member()
    body = {"isbn13": ISBN, "readDate": "2026-01-10", "rating": 4}
    assert client.post("/api/v1/reading-records", json=body, headers=h).status_code == 201

    async def forbidden(isbn13: str) -> None:
        raise AssertionError("통계가 예스24를 불렀다")

    monkeypatch.setattr(catalog, "lookup", forbidden)
    resp = stats(h)
    assert resp.status_code == 200
    assert resp.json()["byCategory"] == [{"category": "NOVEL", "count": 1, "ratio": 1.0}]
    catalog.clear_cache()


@pytest.mark.parametrize(
    ("params", "field"),
    [
        ({"period": "bogus"}, "period"),
        ({"period": "year"}, "year"),  # 연도가 없다
        ({"period": "month", "year": 2026}, "month"),  # 월이 없다
        ({"period": "year", "year": 1800}, "year"),
        ({"period": "year", "year": 2101}, "year"),
        ({"period": "month", "year": 2026, "month": 13}, "month"),
        ({"period": "month", "year": 2026, "month": 0}, "month"),
        ({"year": "abc"}, "year"),
    ],
)
def test_invalid_period_is_400_with_field(memory_db, params, field) -> None:
    resp = stats(member(), **params)
    assert (resp.status_code, resp.json()) == (400, {"error": "invalid_input", "field": field})


def test_empty_member_still_gets_full_bucket_axes_for_year_and_month(memory_db) -> None:
    """기록이 없어도 연은 12칸, 월은 그 달의 일수만큼 칸이 있다(옛 앱 테스트와 같다)."""
    h = member()
    assert len(stats(h, period="year", year=2026).json()["buckets"]) == 12
    feb_leap = stats(h, period="month", year=2024, month=2).json()["buckets"]
    assert (len(feb_leap), feb_leap[-1]["key"]) == (29, "29")  # 윤년 2월 29일
    assert len(stats(h, period="month", year=2026, month=2).json()["buckets"]) == 28
    assert len(stats(h, period="month", year=2026, month=4).json()["buckets"]) == 30


def test_stats_precedes_record_id_route_and_legacy_returns_deprecation(library) -> None:
    v1_resp = stats(library)
    assert v1_resp.status_code == 200
    assert v1_resp.json()["totalCount"] == 5

    legacy_resp = client.get("/api/stats", headers=library)
    assert legacy_resp.status_code == 200
    assert legacy_resp.headers["deprecation"] == "true"
    assert legacy_resp.json() == v1_resp.json()

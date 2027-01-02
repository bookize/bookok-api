"""독서 캘린더와 CSV 내보내기(#127): 날짜 묶기, 예스24 장애, 엑셀 호환, 수식 인젝션, 한도.

메모리 SQLite와 테스트 키를 쓴다. 예스24는 catalog.lookup 대역이다(실제 호출 없음).
"""

import csv
import io
import logging
from itertools import count
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.errors import UpstreamUnavailable
from app.integrations.yes24 import catalog
from app.integrations.yes24.catalog import Yes24Book
from app.main import app
from app.modules.bookok.records import service
from tests.auth_tokens import firebase_token

pytestmark = pytest.mark.usefixtures("auth_settings", "memory_db")

client = TestClient(app)
_uids = count(1)
CALENDAR = "/api/v1/reading-records/calendar"
EXPORT = "/api/v1/reading-records/export"
HEADER = ["읽은날짜", "제목", "저자", "출판사", "ISBN13", "카테고리", "평점", "후기"]


def member() -> dict[str, str]:
    return {"Authorization": f"Bearer {firebase_token(f'calendarUid{next(_uids):04d}')}"}


def isbn(n: int) -> str:
    return f"979114170{n:04d}"


@pytest.fixture(autouse=True)
def yes24(monkeypatch):
    """모든 ISBN을 찾는다. `down`이면 장애를 낸다."""
    catalog.clear_cache()
    state = SimpleNamespace(calls=[], down=False, publisher="북콕출판")

    async def lookup(isbn13: str) -> Yes24Book:
        state.calls.append(isbn13)
        if state.down:
            raise UpstreamUnavailable("yes24", "test")
        return Yes24Book(
            isbn13=isbn13,
            title=f"책 {isbn13[-1]} - 부제",
            author="홍길동 지음 / 김철수 옮김",
            publisher=state.publisher,
            cover=f"https://example.com/{isbn13}.jpg",
            source_category="국내도서>소설/시/희곡>한국소설",
        )

    monkeypatch.setattr(catalog, "lookup", lookup)
    yield state
    catalog.clear_cache()


def outage(state) -> None:
    """기록을 만든 뒤 예스24가 멈춘 상황. 등록할 때 채운 캐시도 비운다."""
    catalog.clear_cache()
    state.calls.clear()
    state.down = True


def manual(headers, title: str = "직접 쓴 책", **extra: Any) -> str:
    resp = client.post("/api/v1/manual-books", json={"title": title, **extra}, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def add(headers, day: str, rating: float = 4, **body: Any) -> dict[str, Any]:
    resp = client.post(
        "/api/v1/reading-records",
        json={"readDate": day, "rating": rating, **body},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def calendar(headers, **params: Any):
    return client.get(CALENDAR, params=params, headers=headers)


def export_rows(headers) -> list[list[str]]:
    resp = client.get(EXPORT, headers=headers)
    assert resp.status_code == 200, resp.text
    return list(csv.reader(io.StringIO(resp.content.decode("utf-8-sig"), newline="")))


# ---- 캘린더 ----


def test_calendar_groups_the_month_by_day() -> None:
    h = member()
    same_day = [
        add(h, "2026-02-28", 4.5, isbn13=isbn(1)),
        add(h, "2026-02-28", 3, isbn13=isbn(2)),
    ]
    own = add(h, "2026-02-01", 5, bookId=manual(h))
    add(h, "2026-01-31", isbn13=isbn(1))  # 앞뒤 달은 빠진다
    add(h, "2026-03-01", isbn13=isbn(1))

    resp = calendar(h, year=2026, month=2)
    assert resp.status_code == 200
    body = resp.json()
    # 같은 날의 등록 순서는 tests/postgres가 본다(SQLite의 등록 시각은 초 단위라 같다)
    body["days"][-1]["items"].sort(key=lambda i: i["isbn13"])
    assert body == {
        "year": 2026,
        "month": 2,
        "days": [
            {
                "date": "2026-02-01",
                "items": [
                    {
                        "recordId": own["id"],
                        "bookId": own["book"]["id"],
                        "isbn13": None,
                        "title": "직접 쓴 책",
                        "coverUrl": None,
                        "rating": 5.0,
                    }
                ],
            },
            {
                "date": "2026-02-28",
                "items": [
                    {
                        "recordId": r["id"],
                        "bookId": r["book"]["id"],
                        "isbn13": isbn(n),
                        "title": f"책 {n}",
                        "coverUrl": f"https://example.com/{isbn(n)}.jpg",
                        "rating": r["rating"],
                    }
                    for n, r in enumerate(same_day, 1)
                ],
            },
        ],
    }


def test_calendar_opens_when_yes24_is_down(yes24) -> None:
    h = member()
    add(h, "2026-02-03", isbn13=isbn(1))
    add(h, "2026-02-04", bookId=manual(h))
    outage(yes24)

    resp = calendar(h, year=2026, month=2)
    assert resp.status_code == 200
    items = [i for d in resp.json()["days"] for i in d["items"]]
    assert [(i["isbn13"], i["title"], i["coverUrl"]) for i in items] == [
        (isbn(1), None, None),
        (None, "직접 쓴 책", None),
    ]


def test_calendar_shows_only_my_records() -> None:
    mine, other = member(), member()
    add(other, "2026-02-03", isbn13=isbn(1))
    assert calendar(mine, year=2026, month=2).json()["days"] == []


@pytest.mark.parametrize(
    ("params", "field"),
    [
        ({}, "year"),
        ({"year": 2026}, "month"),
        ({"year": 2026, "month": 13}, "month"),
        ({"year": 1899, "month": 1}, "year"),
    ],
)
def test_calendar_needs_a_valid_month(params, field) -> None:
    resp = calendar(member(), **params)
    assert (resp.status_code, resp.json()) == (400, {"error": "invalid_input", "field": field})


# ---- CSV ----


def test_export_is_a_utf8_bom_csv_file_with_newest_first() -> None:
    h = member()
    add(h, "2026-01-05", 3, isbn13=isbn(1), review="좋았다")
    add(h, "2026-02-05", 4.5, bookId=manual(h, authors=["김하나", "이둘"], category="ART"))

    resp = client.get(EXPORT, headers=h)
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "text/csv; charset=utf-8"
    assert (
        resp.headers["content-disposition"] == 'attachment; filename="bookok-reading-records.csv"'
    )
    assert resp.headers["cache-control"] == "private, no-store"
    assert resp.content.startswith(b"\xef\xbb\xbf")
    assert export_rows(h) == [
        HEADER,
        ["2026-02-05", "직접 쓴 책", "김하나, 이둘", "", "", "예술·대중문화", "4.5", ""],
        ["2026-01-05", "책 1", "홍길동", "북콕출판", isbn(1), "소설", "3.0", "좋았다"],
    ]


def test_export_quotes_commas_quotes_and_line_breaks() -> None:
    h = member()
    review = '첫 줄, "인용"\n둘째 줄\r\n셋째 줄'
    add(h, "2026-01-05", bookId=manual(h, '쉼표, 그리고 "따옴표"'), review=review)
    (_, row) = export_rows(h)
    assert (row[1], row[7]) == ('쉼표, 그리고 "따옴표"', review)


@pytest.mark.parametrize("start", ["=", "+", "-", "@"])
def test_export_neutralizes_formulas(yes24, start) -> None:
    text = f'{start}HYPERLINK("https://example.com")'
    yes24.publisher = text
    h = member()
    add(h, "2026-01-06", bookId=manual(h, text, authors=[text]), review=text)
    add(h, "2026-01-05", isbn13=isbn(1))
    (_, own, yes24_row) = export_rows(h)
    assert (own[1], own[2], own[7]) == (f"'{text}",) * 3
    assert yes24_row[3] == f"'{text}"


def test_export_still_has_my_records_when_yes24_is_down(yes24) -> None:
    h = member()
    add(h, "2026-01-05", 3, isbn13=isbn(1), review="좋았다")
    outage(yes24)
    assert export_rows(h)[1:] == [["2026-01-05", "", "", "", isbn(1), "소설", "3.0", "좋았다"]]


def test_lookup_stops_when_its_time_is_up_and_continues_next_time(yes24, monkeypatch) -> None:
    """책이 많아도 정한 시간 안에 답한다. 조회한 책은 캐시에 남아 다시 부르면 이어서 채워진다."""
    monkeypatch.setattr(service, "_LOOKUP_BATCH", 1)
    h = member()
    for n in (1, 2, 3):
        add(h, f"2026-01-0{n}", isbn13=isbn(n))
    catalog.clear_cache()

    def with_time_for(batches: int) -> list[str]:
        # 시작 시각 한 번, 묶음마다 한 번 읽는다
        ticks = iter([0.0] * (batches + 1))
        clock = SimpleNamespace(monotonic=lambda: next(ticks, 1000.0))
        monkeypatch.setattr(service, "time", clock)
        return [row[1] for row in export_rows(h)[1:]]

    assert with_time_for(2) == ["책 3", "책 2", ""]
    assert with_time_for(3) == ["책 3", "책 2", "책 1"]


def test_export_without_records_has_only_the_header_and_hides_others() -> None:
    other = member()
    add(other, "2026-01-05", isbn13=isbn(1))
    assert export_rows(member()) == [HEADER]


def test_export_is_limited_to_five_a_minute() -> None:
    h = member()
    for _ in range(5):
        assert client.get(EXPORT, headers=h).status_code == 200
    resp = client.get(EXPORT, headers=h)
    assert (resp.status_code, resp.json()) == (429, {"error": "rate_limited", "reason": "minute"})
    assert client.get(EXPORT, headers=member()).status_code == 200


def test_reviews_are_not_logged(yes24, caplog) -> None:
    h = member()
    add(h, "2026-01-05", isbn13=isbn(1), review="아주 은밀한 후기")
    outage(yes24)
    with caplog.at_level(logging.DEBUG):
        export_rows(h)
    assert "은밀한" not in caplog.text


@pytest.mark.parametrize("path", [CALENDAR, EXPORT])
def test_login_is_required(path) -> None:
    resp = client.get(path, params={"year": 2026, "month": 1})
    assert (resp.status_code, resp.json()) == (401, {"error": "unauthorized"})

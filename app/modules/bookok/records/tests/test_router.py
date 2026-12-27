"""독서 기록·직접 입력 도서 API(/api/v1/reading-records, /api/v1/manual-books).

메모리 SQLite와 테스트 키를 쓴다. 예스24는 catalog.lookup 대역(실제 호출 없음).
회원은 토큰만으로 만들어진다(첫 호출 때 생성). 요청 제한 카운터가 섞이지 않게 회원마다
새 uid를 쓴다.
"""

from itertools import count
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.dates import today_kst
from app.core.errors import UpstreamUnavailable
from app.integrations.yes24 import catalog
from app.integrations.yes24.catalog import Yes24Book
from app.main import app
from tests.auth_tokens import firebase_token

pytestmark = pytest.mark.usefixtures("auth_settings")

client = TestClient(app)

ISBN = "9791141691370"
OTHER_ISBN = "9788936434120"
MISSING_ISBN = "9791141699999"
NOVEL = "국내도서>소설/시/희곡>한국소설"
_uids = count(1)


def member() -> dict[str, str]:
    """새 회원의 인증 헤더."""
    return {"Authorization": f"Bearer {firebase_token(f'routerUid{next(_uids):04d}')}"}


@pytest.fixture
def yes24(monkeypatch):
    catalog.clear_cache()
    state = SimpleNamespace(calls=[], down=False)

    async def lookup(isbn13: str) -> Yes24Book | None:
        state.calls.append(isbn13)
        if state.down:
            raise UpstreamUnavailable("yes24", "test")
        if isbn13 == MISSING_ISBN:
            return None
        return Yes24Book(
            isbn13=isbn13,
            title="예스24 제목 - 부제",
            author="홍길동 지음",
            publisher="북콕출판",
            cover="https://example.com/cover.jpg",
            link="https://www.yes24.com/goods/1",
            pages=320,
            source_category=NOVEL,
        )

    monkeypatch.setattr(catalog, "lookup", lookup)
    yield state
    catalog.clear_cache()


def record(headers, day: str = "2026-01-10", **fields: Any):
    """기록 등록. isbn13·bookId가 없으면 기본 ISBN으로 등록한다."""
    if "isbn13" not in fields and "bookId" not in fields:
        fields["isbn13"] = ISBN
    body = {"readDate": day, "rating": 4.5, **fields}
    return client.post("/api/v1/reading-records", json=body, headers=headers)


def manual_book(headers, title: str = "우리 동네 그림책", **extra: Any) -> str:
    resp = client.post("/api/v1/manual-books", json={"title": title, **extra}, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


# ---- 인증 ----


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/v1/reading-records"),
        ("POST", "/api/v1/reading-records"),
        ("GET", "/api/v1/reading-records/6f1c2a3e-8b4d-4e5f-9a7b-1c2d3e4f5a6b"),
        ("PATCH", "/api/v1/reading-records/6f1c2a3e-8b4d-4e5f-9a7b-1c2d3e4f5a6b"),
        ("DELETE", "/api/v1/reading-records/6f1c2a3e-8b4d-4e5f-9a7b-1c2d3e4f5a6b"),
        ("POST", "/api/v1/manual-books"),
    ],
)
def test_login_is_required(memory_db, method, path) -> None:
    resp = client.request(method, path)
    assert resp.status_code == 401
    assert resp.json() == {"error": "unauthorized"}


# ---- 등록: ISBN ----


def test_create_by_isbn_returns_item_with_book_info(memory_db, yes24) -> None:
    resp = record(member(), review="좋았다")
    assert resp.status_code == 201
    body = resp.json()
    assert set(body) == {
        "id",
        "readDate",
        "rating",
        "review",
        "category",
        "categoryOverride",
        "createdAt",
        "book",
    }
    assert (body["readDate"], body["rating"], body["review"]) == ("2026-01-10", 4.5, "좋았다")
    assert (body["category"], body["categoryOverride"]) == ("NOVEL", None)
    assert body["book"] | {"id": None} == {
        "id": None,
        "isbn13": ISBN,
        "title": "예스24 제목",
        "authors": ["홍길동"],
        "publisher": "북콕출판",
        "coverUrl": "https://example.com/cover.jpg",
        "pageCount": 320,
        "buyUrl": "https://www.yes24.com/goods/1",
    }
    assert yes24.calls == [ISBN]  # 카테고리 확인과 응답 조립이 캐시를 공유해 1회만 호출한다


def test_same_book_same_day_is_409_but_another_day_is_allowed(memory_db, yes24) -> None:
    h = member()
    assert record(h).status_code == 201
    dup = record(h)
    assert (dup.status_code, dup.json()) == (409, {"error": "duplicate_record"})
    assert record(h, day="2026-01-11").status_code == 201  # 재독
    assert record(member()).status_code == 201  # 다른 회원


def test_isbn_not_on_yes24_is_404_book_not_found(memory_db, yes24) -> None:
    resp = record(member(), isbn13=MISSING_ISBN)
    assert (resp.status_code, resp.json()) == (404, {"error": "book_not_found"})


def test_yes24_outage_blocks_only_new_isbn_records(memory_db, yes24) -> None:
    h = member()
    assert record(h).status_code == 201  # ISBN이 DB에 들어간다
    yes24.down = True
    catalog.clear_cache()

    new = record(h, isbn13="9791141691387")
    assert (new.status_code, new.json()) == (503, {"error": "upstream_unavailable"})
    known = record(h, day="2026-01-11")  # 이미 있는 ISBN은 예스24 없이 기록된다
    assert known.status_code == 201
    assert known.json()["book"]["title"] is None  # 책 정보만 비어 있다
    assert known.json()["book"]["isbn13"] == ISBN


@pytest.mark.parametrize(
    "book",
    [{}, {"isbn13": ISBN, "bookId": "6f1c2a3e-8b4d-4e5f-9a7b-1c2d3e4f5a6b"}],
    ids=["neither", "both"],
)
def test_book_must_be_given_by_exactly_one_of_isbn_and_book_id(memory_db, yes24, book) -> None:
    resp = client.post(
        "/api/v1/reading-records",
        json={"readDate": "2026-01-10", "rating": 4, **book},
        headers=member(),
    )
    assert (resp.status_code, resp.json()["error"]) == (400, "invalid_input")


@pytest.mark.parametrize(
    ("override", "field"),
    [
        ({"rating": 0}, "rating"),
        ({"rating": 4.25}, "rating"),
        ({"readDate": "2999-01-01"}, "readDate"),
        ({"readDate": "2026-13-01"}, "readDate"),
        ({"isbn13": "123"}, "isbn13"),
        ({"review": "가" * 2001}, "review"),
        ({"categoryOverride": "NOPE"}, "categoryOverride"),
    ],
)
def test_invalid_create_input_is_400_with_field(memory_db, yes24, override, field) -> None:
    body = {"isbn13": ISBN, "readDate": "2026-01-10", "rating": 4, **override}
    resp = client.post("/api/v1/reading-records", json=body, headers=member())
    assert (resp.status_code, resp.json()) == (400, {"error": "invalid_input", "field": field})


# ---- 직접 입력 도서 ----


def test_manual_book_is_created_and_recorded_by_book_id(memory_db, yes24) -> None:
    h = member()
    resp = client.post(
        "/api/v1/manual-books",
        json={"title": "  우리 동네 그림책 ", "authors": [" 홍길동 "], "category": "CHILD_YA"},
        headers=h,
    )
    assert resp.status_code == 201
    created = resp.json()
    assert created | {"id": None} == {
        "id": None,
        "title": "우리 동네 그림책",
        "authors": ["홍길동"],
        "category": "CHILD_YA",
    }

    rec = record(h, bookId=created["id"])
    assert rec.status_code == 201
    book = rec.json()["book"]
    assert (book["id"], book["isbn13"], book["title"], book["authors"]) == (
        created["id"],
        None,
        "우리 동네 그림책",
        ["홍길동"],
    )
    assert (book["publisher"], book["coverUrl"], book["pageCount"], book["buyUrl"]) == (None,) * 4
    assert rec.json()["category"] == "CHILD_YA"
    assert yes24.calls == []  # 직접 입력 도서는 예스24와 관계없다
    assert record(h, day="2026-02-01", bookId=created["id"]).status_code == 201  # 재독


def test_manual_book_defaults_to_etc_without_authors(memory_db) -> None:
    resp = client.post("/api/v1/manual-books", json={"title": "저자 모름"}, headers=member())
    assert resp.status_code == 201
    assert (resp.json()["authors"], resp.json()["category"]) == ([], "ETC")


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"title": ""}, "title"),
        ({"title": "   "}, "title"),
        ({"title": "가" * 301}, "title"),
        ({"title": "책", "authors": [""]}, "authors"),
        ({"title": "책", "authors": ["저자"] * 11}, "authors"),
        ({"title": "책", "category": "NOPE"}, "category"),
        ({}, "title"),
    ],
)
def test_invalid_manual_book_is_400_with_field(memory_db, body, field) -> None:
    resp = client.post("/api/v1/manual-books", json=body, headers=member())
    assert (resp.status_code, resp.json()) == (400, {"error": "invalid_input", "field": field})


def test_other_members_manual_book_or_unknown_book_id_is_400(memory_db, yes24) -> None:
    owner, other = member(), member()
    book_id = manual_book(owner)
    for bad in (book_id, "6f1c2a3e-8b4d-4e5f-9a7b-1c2d3e4f5a6b"):
        resp = record(other, bookId=bad)
        assert (resp.status_code, resp.json()) == (
            400,
            {"error": "invalid_input", "field": "bookId"},
        )


# ---- 목록 ----


def seed_library(headers) -> list[str]:
    book = manual_book(headers)
    ids = []
    for day in ["2026-03-05", "2026-04-01", "2026-03-20", "2025-12-31", "2026-03-05"]:
        # 같은 날 두 번째 기록은 다른 책으로
        target = manual_book(headers, "다른 책") if day == "2026-03-05" and ids else book
        ids.append(record(headers, day, bookId=target).json()["id"])
    return ids


def test_list_is_newest_first_and_paginates_with_cursor(memory_db, yes24) -> None:
    h = member()
    seed_library(h)

    whole = client.get("/api/v1/reading-records", headers=h).json()
    assert whole["nextCursor"] is None
    assert [i["readDate"] for i in whole["items"]] == [
        "2026-04-01",
        "2026-03-20",
        "2026-03-05",
        "2026-03-05",
        "2025-12-31",
    ]

    seen, cursor = [], None
    for _ in range(10):
        params: dict[str, Any] = {"limit": 2, **({"cursor": cursor} if cursor else {})}
        page = client.get("/api/v1/reading-records", params=params, headers=h).json()
        seen += [i["id"] for i in page["items"]]
        cursor = page["nextCursor"]
        if cursor is None:
            break
    assert seen == [i["id"] for i in whole["items"]]


def test_list_filters_and_is_limited_to_my_records(memory_db, yes24) -> None:
    mine, other = member(), member()
    seed_library(mine)
    record(other)  # 남의 기록은 보이지 않는다

    def count_of(**params: Any) -> int:
        res = client.get("/api/v1/reading-records", params=params, headers=mine)
        return len(res.json()["items"])

    assert count_of() == 5
    assert count_of(year=2026) == 4
    assert count_of(year=2026, month=3) == 3
    assert count_of(category="ETC") == 5
    assert count_of(category="NOVEL") == 0
    assert len(client.get("/api/v1/reading-records", headers=other).json()["items"]) == 1


def test_list_filters_by_isbn13(memory_db, yes24) -> None:
    mine, other = member(), member()
    first = record(mine, "2026-01-10").json()["id"]
    reread = record(mine, "2026-03-05", categoryOverride="ETC").json()["id"]
    record(mine, "2026-02-01", isbn13=OTHER_ISBN)
    record(mine, "2026-02-02", bookId=manual_book(mine))  # 직접 입력 도서(isbn13 없음)
    record(other, "2026-01-11")  # 같은 ISBN을 다른 회원이 기록했다

    def ids(headers=mine, **params: Any) -> list[str]:
        res = client.get("/api/v1/reading-records", params=params, headers=headers)
        assert res.status_code == 200, res.text
        return [i["id"] for i in res.json()["items"]]

    assert ids(isbn13=ISBN) == [reread, first]
    assert len(ids(other, isbn13=ISBN)) == 1
    assert ids(isbn13=MISSING_ISBN) == []  # 기록이 없는 ISBN은 빈 목록
    # 다른 필터와는 AND
    assert ids(isbn13=ISBN, year=2026, month=3) == [reread]
    assert ids(isbn13=ISBN, category="NOVEL") == [first]
    assert ids(isbn13=ISBN, year=2025) == []


def test_isbn13_filter_paginates_with_cursor(memory_db, yes24) -> None:
    h = member()
    expected = []
    for day in range(1, 6):
        expected.append(record(h, f"2026-01-{day:02d}").json()["id"])
        record(h, f"2026-01-{day:02d}", isbn13=OTHER_ISBN)  # 사이사이에 다른 책
    expected.reverse()

    pages, cursor = [], None
    for _ in range(10):
        params = {"isbn13": ISBN, "limit": 2, **({"cursor": cursor} if cursor else {})}
        page = client.get("/api/v1/reading-records", params=params, headers=h).json()
        pages.append([i["id"] for i in page["items"]])
        cursor = page["nextCursor"]
        if cursor is None:
            break
    assert pages == [expected[:2], expected[2:4], expected[4:]]


@pytest.mark.parametrize(
    ("params", "field"),
    [
        ({"limit": 0}, "limit"),
        ({"limit": 51}, "limit"),  # 한 번에 최대 50(예스24 조회 한도)
        ({"month": 3}, None),  # 월만 있고 연도가 없다
        ({"month": 13, "year": 2026}, "month"),
        ({"category": "NOPE"}, "category"),
        ({"cursor": "not-a-cursor"}, "cursor"),
        ({"isbn13": "979114169137"}, "isbn13"),  # 12자리
        ({"isbn13": "97911416913700"}, "isbn13"),  # 14자리
        ({"isbn13": "979-11-416-9137-0"}, "isbn13"),  # 하이픈은 받지 않는다(등록과 같다)
        ({"isbn13": "979114169137X"}, "isbn13"),
        ({"isbn13": ""}, "isbn13"),
    ],
)
def test_invalid_list_query_is_400(memory_db, yes24, params, field) -> None:
    resp = client.get("/api/v1/reading-records", params=params, headers=member())
    assert (resp.status_code, resp.json()) == (400, {"error": "invalid_input", "field": field})


def test_list_survives_a_yes24_outage_with_empty_book_info(memory_db, yes24) -> None:
    h = member()
    assert record(h).status_code == 201
    manual = manual_book(h)
    record(h, day="2026-01-11", bookId=manual)
    yes24.down = True
    catalog.clear_cache()

    resp = client.get("/api/v1/reading-records", headers=h)
    assert resp.status_code == 200
    by_isbn = {i["book"]["isbn13"]: i for i in resp.json()["items"]}
    assert by_isbn[ISBN]["book"]["title"] is None
    assert by_isbn[ISBN]["rating"] == 4.5  # 기록은 그대로
    assert by_isbn[None]["book"]["title"] == "우리 동네 그림책"  # 직접 입력 도서는 정상


# ---- 하나 조회·수정·삭제 ----


def test_get_patch_delete_one_record(memory_db, yes24) -> None:
    h = member()
    rid = record(h, review="좋았다", categoryOverride="HISTORY").json()["id"]
    url = f"/api/v1/reading-records/{rid}"

    got = client.get(url, headers=h)
    assert (got.status_code, got.json()["id"], got.json()["category"]) == (200, rid, "HISTORY")

    patched = client.patch(url, json={"rating": 2.5}, headers=h).json()
    assert (patched["rating"], patched["review"], patched["categoryOverride"]) == (
        2.5,
        "좋았다",
        "HISTORY",
    )
    cleared = client.patch(url, json={"review": None, "categoryOverride": None}, headers=h).json()
    assert (cleared["review"], cleared["categoryOverride"], cleared["category"]) == (
        None,
        None,
        "NOVEL",
    )

    deleted = client.delete(url, headers=h)
    assert (deleted.status_code, deleted.content) == (204, b"")
    assert client.get(url, headers=h).status_code == 404


def test_other_members_or_unknown_record_is_404_not_found(memory_db, yes24) -> None:
    owner, other = member(), member()
    rid = record(owner).json()["id"]
    url = f"/api/v1/reading-records/{rid}"

    for resp in (
        client.get(url, headers=other),
        client.patch(url, json={"rating": 1}, headers=other),
        client.delete(url, headers=other),
        client.get("/api/v1/reading-records/6f1c2a3e-8b4d-4e5f-9a7b-1c2d3e4f5a6b", headers=owner),
    ):
        assert (resp.status_code, resp.json()) == (404, {"error": "not_found"})
    assert client.get(url, headers=owner).json()["rating"] == 4.5  # 남의 시도는 바꾸지 못했다


def test_malformed_record_id_is_400(memory_db) -> None:
    resp = client.get("/api/v1/reading-records/not-a-uuid", headers=member())
    assert (resp.status_code, resp.json()) == (
        400,
        {"error": "invalid_input", "field": "record_id"},
    )


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({}, None),  # 바꿀 내용이 없다
        ({"unknown": 1}, None),
        ({"rating": None}, "rating"),  # 지울 수 없는 필드
        ({"readDate": None}, "readDate"),
        ({"rating": 4.25}, "rating"),
        ({"readDate": "2999-01-01"}, "readDate"),
    ],
)
def test_invalid_patch_is_400(memory_db, yes24, body, field) -> None:
    h = member()
    rid = record(h).json()["id"]
    resp = client.patch(f"/api/v1/reading-records/{rid}", json=body, headers=h)
    assert (resp.status_code, resp.json()["error"]) == (400, "invalid_input")
    assert resp.json().get("field") == field


def test_patch_moving_onto_the_same_book_and_day_is_409(memory_db, yes24) -> None:
    h = member()
    record(h, "2026-01-10")
    second = record(h, "2026-01-11").json()["id"]
    resp = client.patch(
        f"/api/v1/reading-records/{second}", json={"readDate": "2026-01-10"}, headers=h
    )
    assert (resp.status_code, resp.json()) == (409, {"error": "duplicate_record"})
    free = client.patch(
        f"/api/v1/reading-records/{second}", json={"readDate": "2026-01-12"}, headers=h
    )
    assert free.json()["readDate"] == "2026-01-12"


# ---- 요청 제한 ----


def test_record_creation_is_limited_to_30_per_minute_per_member(memory_db, yes24) -> None:
    h = member()
    book = manual_book(h)
    days = [f"2026-01-{d:02d}" for d in range(1, 29)] + ["2026-02-01", "2026-02-02"]
    for day in days:
        assert record(h, day, bookId=book).status_code == 201

    limited = record(h, "2026-02-03", bookId=book)
    assert limited.status_code == 429
    assert limited.json()["error"] == "rate_limited"
    assert int(limited.headers["Retry-After"]) >= 1
    assert record(member(), isbn13=ISBN).status_code == 201  # 다른 회원은 영향이 없다
    # 조회는 제한하지 않는다
    assert client.get("/api/v1/reading-records", headers=h).status_code == 200


# ---- 옛 앱(Hono) 테스트에서 옮긴 경계 케이스 ----


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/v1/reading-records"),
        ("POST", "/api/v1/manual-books"),
        ("PATCH", "/api/v1/reading-records/6f1c2a3e-8b4d-4e5f-9a7b-1c2d3e4f5a6b"),
    ],
)
def test_malformed_json_body_is_400(memory_db, method, path) -> None:
    resp = client.request(
        method, path, content="{", headers={**member(), "Content-Type": "application/json"}
    )
    assert (resp.status_code, resp.json()["error"]) == (400, "invalid_input")


@pytest.mark.parametrize("blank", ["", "   ", "\n"])
def test_blank_review_clears_the_review(memory_db, yes24, blank) -> None:
    h = member()
    rid = record(h, review="처음").json()["id"]
    resp = client.patch(f"/api/v1/reading-records/{rid}", json={"review": blank}, headers=h)
    assert resp.status_code == 200
    assert resp.json()["review"] is None
    assert client.get(f"/api/v1/reading-records/{rid}", headers=h).json()["review"] is None


def test_create_trims_the_review_and_blank_review_is_stored_as_none(memory_db, yes24) -> None:
    h = member()
    assert record(h, review="  좋았다  ").json()["review"] == "좋았다"
    assert record(h, "2026-01-11", review="   ").json()["review"] is None


def test_deleting_twice_is_404_the_second_time(memory_db, yes24) -> None:
    h = member()
    rid = record(h).json()["id"]
    url = f"/api/v1/reading-records/{rid}"
    assert client.delete(url, headers=h).status_code == 204
    again = client.delete(url, headers=h)
    assert (again.status_code, again.json()) == (404, {"error": "not_found"})


def test_today_in_kst_can_be_recorded(memory_db, yes24) -> None:
    assert record(member(), today_kst().isoformat()).status_code == 201


def test_legacy_routes_return_deprecation_header_and_share_rate_limit(memory_db, yes24) -> None:
    h = member()
    book = manual_book(h)

    created = client.post(
        "/api/reading-records",
        json={"bookId": book, "readDate": "2026-01-01", "rating": 4},
        headers=h,
    )
    assert created.status_code == 201
    assert created.headers["deprecation"] == "true"
    rid = created.json()["id"]

    listed = client.get("/api/reading-records", headers=h)
    assert listed.status_code == 200
    assert listed.headers["deprecation"] == "true"

    fetched = client.get(f"/api/reading-records/{rid}", headers=h)
    assert fetched.status_code == 200
    assert fetched.headers["deprecation"] == "true"

    patched = client.patch(f"/api/reading-records/{rid}", json={"rating": 5}, headers=h)
    assert patched.status_code == 200
    assert patched.headers["deprecation"] == "true"

    deleted = client.delete(f"/api/reading-records/{rid}", headers=h)
    assert deleted.status_code == 204
    assert deleted.headers["deprecation"] == "true"

    missing = client.delete(f"/api/reading-records/{rid}", headers=h)
    assert missing.status_code == 404
    assert missing.headers["deprecation"] == "true"

    # 구버전 POST 1건을 포함해 총 30회 한도를 v1과 공유한다
    remaining_days = [f"2026-01-{d:02d}" for d in range(2, 31)]
    for day in remaining_days:
        assert record(h, day, bookId=book).status_code == 201

    limited_legacy = client.post(
        "/api/reading-records",
        json={"bookId": book, "readDate": "2026-02-01", "rating": 4},
        headers=h,
    )
    assert limited_legacy.status_code == 429
    assert limited_legacy.json()["error"] == "rate_limited"
    assert record(h, "2026-02-02", bookId=book).status_code == 429

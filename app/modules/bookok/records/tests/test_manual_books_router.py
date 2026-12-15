"""직접 입력 도서 목록·수정·삭제 API(/api/v1/manual-books, #72).

인증, 입력 검증, 회원 격리, 기록과의 관계를 본다.

메모리 SQLite와 테스트 키를 쓴다. 회원은 토큰만으로 만들어진다(첫 호출 때 생성). 등록은 회원당 분당
30회로 제한되어 회원마다 새 uid를 쓴다. 최신순과 100권 한도는 서비스 테스트가 본다(SQLite의 기본
시각이 초 단위라 HTTP로 만든 도서끼리는 순서를 가를 수 없다).
"""

from itertools import count
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.main import app
from tests.auth_tokens import firebase_token

pytestmark = pytest.mark.usefixtures("auth_settings")

client = TestClient(app)
_uids = count(1)
URL = "/api/v1/manual-books"
UNKNOWN = "6f1c2a3e-8b4d-4e5f-9a7b-1c2d3e4f5a6b"


def member() -> dict[str, str]:
    return {"Authorization": f"Bearer {firebase_token(f'manualUid{next(_uids):04d}')}"}


def create(headers, **body: Any) -> dict[str, Any]:
    resp = client.post(URL, json={"title": "우리 동네 그림책", **body}, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


def patch(headers, book_id: str, **body: Any):
    return client.patch(f"{URL}/{book_id}", json=body, headers=headers)


def record(headers, book_id: str, day: str = "2026-01-10") -> str:
    body = {"bookId": book_id, "readDate": day, "rating": 4}
    resp = client.post("/api/v1/reading-records", json=body, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def titles(headers) -> list[str]:
    return sorted(b["title"] for b in client.get(URL, headers=headers).json()["items"])


def test_login_is_required(memory_db) -> None:
    for call in (
        client.get(URL),
        client.patch(f"{URL}/{UNKNOWN}", json={"title": "x"}),
        client.delete(f"{URL}/{UNKNOWN}"),
    ):
        assert (call.status_code, call.json()) == (401, {"error": "unauthorized"})


# ---- 목록 ----


def test_list_is_empty_without_books(memory_db) -> None:
    resp = client.get(URL, headers=member())
    assert (resp.status_code, resp.json()) == (200, {"items": []})


def test_list_shows_my_books_in_the_same_shape_as_the_create_response(memory_db) -> None:
    h = member()
    made = create(h, title="그림책", authors=["홍길동"], category="ART")
    assert made == {"id": made["id"], "title": "그림책", "authors": ["홍길동"], "category": "ART"}
    assert client.get(URL, headers=h).json() == {"items": [made]}


def test_list_is_private_and_keeps_duplicates(memory_db) -> None:
    a, b = member(), member()
    create(a, title="같은 제목")
    create(a, title="같은 제목")  # 중복 등록은 막지 않고 각각 별도 항목이다
    create(b, title="남의 도서")
    assert titles(a) == ["같은 제목", "같은 제목"]
    assert titles(b) == ["남의 도서"]
    ids = [x["id"] for x in client.get(URL, headers=a).json()["items"]]
    assert len(set(ids)) == 2


# ---- 수정 ----


def test_patch_changes_only_sent_fields(memory_db) -> None:
    h = member()
    book = create(h, title="옛 제목", authors=["홍길동"], category="ART")
    resp = patch(h, book["id"], title="새 제목")
    assert (resp.status_code, resp.json()) == (
        200,
        {"id": book["id"], "title": "새 제목", "authors": ["홍길동"], "category": "ART"},
    )
    assert client.get(URL, headers=h).json()["items"][0]["title"] == "새 제목"


def test_patch_can_change_everything_and_clear_authors(memory_db) -> None:
    h = member()
    book = create(h, authors=["홍길동"])
    changed = patch(h, book["id"], title="새 제목", authors=["가", "나"], category="HISTORY")
    assert changed.json()["authors"] == ["가", "나"]
    assert changed.json()["category"] == "HISTORY"
    assert patch(h, book["id"], authors=None).json()["authors"] == []
    assert patch(h, book["id"], authors=["다"]).json()["authors"] == ["다"]
    assert patch(h, book["id"], authors=[]).json()["authors"] == []


def test_patch_of_a_used_book_shows_up_in_the_record(memory_db) -> None:
    h = member()
    book = create(h, title="옛 제목", category="NOVEL")
    record_id = record(h, book["id"])

    assert patch(h, book["id"], title="새 제목", category="SCIENCE").status_code == 200

    shown = client.get(f"/api/v1/reading-records/{record_id}", headers=h).json()
    assert shown["book"]["title"] == "새 제목"
    assert shown["category"] == "SCIENCE"  # 직접 지정이 없는 기록은 책의 카테고리를 따른다


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"title": None}, "title"),
        ({"title": ""}, "title"),
        ({"title": "가" * 301}, "title"),
        ({"category": None}, "category"),
        ({"category": "NOPE"}, "category"),
        ({"authors": ["가"] * 11}, "authors"),
        ({"authors": [""]}, "authors"),
    ],
)
def test_patch_rejects_bad_values_and_changes_nothing(memory_db, body, field) -> None:
    h = member()
    book = create(h, title="그대로")
    resp = patch(h, book["id"], **body)
    assert (resp.status_code, resp.json()) == (400, {"error": "invalid_input", "field": field})
    assert titles(h) == ["그대로"]


@pytest.mark.parametrize("body", [{}, {"unknown": 1}])
def test_patch_without_changes_is_rejected(memory_db, body) -> None:
    h = member()
    book = create(h)
    resp = patch(h, book["id"], **body)
    assert (resp.status_code, resp.json()["error"]) == (400, "invalid_input")


def test_patch_with_a_malformed_id_is_rejected(memory_db) -> None:
    resp = patch(member(), "not-a-uuid", title="x")
    assert (resp.status_code, resp.json()) == (400, {"error": "invalid_input", "field": "book_id"})


def test_patch_of_someone_elses_or_unknown_book_is_not_found(memory_db) -> None:
    a, b = member(), member()
    book = create(a, title="내 도서")
    for target in (book["id"], UNKNOWN):
        resp = patch(b, target, title="가로채기")
        assert (resp.status_code, resp.json()) == (404, {"error": "not_found"})
    assert titles(a) == ["내 도서"]


# ---- 삭제 ----


def test_delete_removes_the_book(memory_db) -> None:
    h = member()
    gone, kept = create(h, title="지울 도서"), create(h, title="남길 도서")
    resp = client.delete(f"{URL}/{gone['id']}", headers=h)
    assert (resp.status_code, resp.content) == (204, b"")
    assert titles(h) == ["남길 도서"]
    assert kept["id"] in [x["id"] for x in client.get(URL, headers=h).json()["items"]]


def test_delete_of_a_book_with_a_record_is_a_conflict_until_the_record_is_gone(memory_db) -> None:
    h = member()
    book = create(h)
    record_id = record(h, book["id"])

    resp = client.delete(f"{URL}/{book['id']}", headers=h)
    assert (resp.status_code, resp.json()) == (409, {"error": "book_in_use"})
    assert titles(h) == ["우리 동네 그림책"]

    assert client.delete(f"/api/v1/reading-records/{record_id}", headers=h).status_code == 204
    assert client.delete(f"{URL}/{book['id']}", headers=h).status_code == 204
    assert titles(h) == []


def test_delete_of_someone_elses_or_unknown_book_is_not_found(memory_db) -> None:
    a, b = member(), member()
    book = create(a)
    record(a, book["id"])  # 쓰는 중이어도 남에게는 409가 아니라 404다
    for target in (book["id"], UNKNOWN):
        resp = client.delete(f"{URL}/{target}", headers=b)
        assert (resp.status_code, resp.json()) == (404, {"error": "not_found"})
    assert titles(a) == ["우리 동네 그림책"]


def test_delete_twice_is_not_found(memory_db) -> None:
    h = member()
    book = create(h)
    assert client.delete(f"{URL}/{book['id']}", headers=h).status_code == 204
    resp = client.delete(f"{URL}/{book['id']}", headers=h)
    assert (resp.status_code, resp.json()) == (404, {"error": "not_found"})


def test_delete_with_a_malformed_id_is_rejected(memory_db) -> None:
    resp = client.delete(f"{URL}/not-a-uuid", headers=member())
    assert (resp.status_code, resp.json()) == (400, {"error": "invalid_input", "field": "book_id"})


def test_legacy_routes_return_deprecation_header_and_share_rate_limit(memory_db) -> None:
    h = member()

    created = client.post("/api/manual-books", json={"title": "구버전 책"}, headers=h)
    assert created.status_code == 201
    assert created.headers["deprecation"] == "true"
    book_id = created.json()["id"]

    listed = client.get("/api/manual-books", headers=h)
    assert listed.status_code == 200
    assert listed.headers["deprecation"] == "true"

    patched = client.patch(f"/api/manual-books/{book_id}", json={"title": "수정한 책"}, headers=h)
    assert patched.status_code == 200
    assert patched.headers["deprecation"] == "true"

    deleted = client.delete(f"/api/manual-books/{book_id}", headers=h)
    assert deleted.status_code == 204
    assert deleted.headers["deprecation"] == "true"

    missing = client.delete(f"/api/manual-books/{book_id}", headers=h)
    assert missing.status_code == 404
    assert missing.headers["deprecation"] == "true"

    # 구버전 POST 1건을 포함해 분당 30회 한도를 v1과 공유한다
    for i in range(29):
        create(h, title=f"도서 {i}")

    limited_legacy = client.post("/api/manual-books", json={"title": "한도 초과"}, headers=h)
    assert limited_legacy.status_code == 429
    assert limited_legacy.json()["error"] == "rate_limited"
    assert client.post(URL, json={"title": "v1도 초과"}, headers=h).status_code == 429

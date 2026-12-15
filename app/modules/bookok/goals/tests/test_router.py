"""연간 독서 목표 API(/api/v1/reading-goals): 인증, 정하기·덮어쓰기, 진행 권수, 격리, 검증.

메모리 SQLite와 테스트 키를 쓴다. 읽은 기록은 기록 API로 만든다(다른 기능을 import하지 않는다).
회원은 토큰만으로 만들어진다(첫 호출 때 생성). 요청 제한 카운터가 섞이지 않게 회원마다 새 uid를
쓴다.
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
URL = "/api/v1/reading-goals"


def member() -> dict[str, str]:
    return {"Authorization": f"Bearer {firebase_token(f'goalsUid{next(_uids):04d}')}"}


def put(headers, year: int | str, target: Any = 12):
    return client.put(f"{URL}/{year}", json={"targetCount": target}, headers=headers)


def goals(headers, **params: Any):
    return client.get(URL, params=params, headers=headers)


def read(headers, *days: str) -> None:
    """그 날짜들에 읽은 기록을 만든다(책 한 권을 날짜만 바꿔 여러 번 읽은 것으로)."""
    book = client.post(
        "/api/v1/manual-books", json={"title": "책", "category": "NOVEL"}, headers=headers
    )
    assert book.status_code == 201, book.text
    for day in days:
        body = {"bookId": book.json()["id"], "readDate": day, "rating": 4}
        assert client.post("/api/v1/reading-records", json=body, headers=headers).status_code == 201


def test_login_is_required(memory_db) -> None:
    for call in (
        client.get(URL),
        client.put(f"{URL}/2026", json={"targetCount": 12}),
        client.delete(f"{URL}/2026"),
    ):
        assert (call.status_code, call.json()) == (401, {"error": "unauthorized"})


def test_no_goals_is_an_empty_list(memory_db) -> None:
    resp = goals(member())
    assert (resp.status_code, resp.json()) == (200, {"items": []})


def test_set_creates_a_goal(memory_db) -> None:
    h = member()
    resp = put(h, 2026, 12)
    assert (resp.status_code, resp.json()) == (
        200,
        {"year": 2026, "targetCount": 12, "readCount": 0},
    )
    assert goals(h).json() == {"items": [{"year": 2026, "targetCount": 12, "readCount": 0}]}


def test_set_again_overwrites_the_same_year(memory_db) -> None:
    h = member()
    put(h, 2026, 12)
    resp = put(h, 2026, 30)
    assert resp.status_code == 200
    assert resp.json()["targetCount"] == 30
    assert goals(h).json()["items"] == [{"year": 2026, "targetCount": 30, "readCount": 0}]
    assert put(h, 2026, 30).json() == resp.json()  # 같은 요청을 다시 보내도 결과가 같다


def test_past_and_far_years_are_allowed_within_the_range(memory_db) -> None:
    h = member()
    for year in (1900, 2020, 2100):
        assert put(h, year, 5).status_code == 200
    assert [g["year"] for g in goals(h).json()["items"]] == [2100, 2020, 1900]


def test_list_is_newest_year_first_and_can_filter_one_year(memory_db) -> None:
    h = member()
    for year in (2024, 2026, 2025):
        put(h, year, year - 2000)
    assert [g["year"] for g in goals(h).json()["items"]] == [2026, 2025, 2024]
    assert goals(h, year=2025).json() == {
        "items": [{"year": 2025, "targetCount": 25, "readCount": 0}]
    }
    assert goals(h, year=2023).json() == {"items": []}


def test_read_count_counts_my_records_in_that_year_only(memory_db) -> None:
    a, b = member(), member()
    # 미래 날짜는 기록할 수 없어 이미 지난 날짜만 쓴다.
    # 경계는 2024-12-31|2025-01-01, 2025-12-31|2026-01-01
    read(a, "2024-12-31", "2025-01-01", "2025-06-15", "2025-12-31", "2026-01-01")
    read(b, "2025-05-05", "2025-05-06")  # 다른 회원의 기록은 세지 않는다
    for year in (2023, 2024, 2025, 2026):
        put(a, year, 10)
    put(b, 2025, 10)

    by_year = {g["year"]: g["readCount"] for g in goals(a).json()["items"]}
    assert by_year == {2026: 1, 2025: 3, 2024: 1, 2023: 0}  # 연말·연초 경계는 읽은 날짜로 가른다
    assert goals(b).json()["items"][0]["readCount"] == 2


def test_set_response_includes_the_current_read_count(memory_db) -> None:
    h = member()
    read(h, "2026-02-01", "2026-02-02")
    assert put(h, 2026, 20).json() == {"year": 2026, "targetCount": 20, "readCount": 2}


def test_read_count_can_exceed_the_target(memory_db) -> None:
    h = member()
    read(h, "2026-02-01", "2026-02-02", "2026-02-03")
    assert put(h, 2026, 1).json()["readCount"] == 3  # 진행률 1 초과는 앱이 표시한다


def test_goals_are_private_to_each_member(memory_db) -> None:
    a, b = member(), member()
    put(a, 2026, 12)

    assert goals(b).json() == {"items": []}
    assert goals(b, year=2026).json() == {"items": []}

    put(b, 2026, 99)  # B가 같은 해를 정해도 A의 목표는 그대로다
    assert goals(a).json()["items"][0]["targetCount"] == 12
    assert goals(b).json()["items"][0]["targetCount"] == 99


def test_delete_removes_only_my_goal(memory_db) -> None:
    a, b = member(), member()
    put(a, 2026, 12)

    other = client.delete(f"{URL}/2026", headers=b)  # 내 목표가 아니면 없는 것과 같다
    assert (other.status_code, other.json()) == (404, {"error": "not_found"})
    assert goals(a).json()["items"][0]["targetCount"] == 12

    resp = client.delete(f"{URL}/2026", headers=a)
    assert (resp.status_code, resp.content) == (204, b"")
    assert goals(a).json() == {"items": []}


def test_delete_without_a_goal_is_not_found(memory_db) -> None:
    resp = client.delete(f"{URL}/2026", headers=member())
    assert (resp.status_code, resp.json()) == (404, {"error": "not_found"})


def test_delete_keeps_other_years(memory_db) -> None:
    h = member()
    put(h, 2025, 10)
    put(h, 2026, 12)
    client.delete(f"{URL}/2025", headers=h)
    assert [g["year"] for g in goals(h).json()["items"]] == [2026]


@pytest.mark.parametrize("year", [1899, 2101, 0, -2026, "abc", "2026.5"])
def test_year_out_of_range_is_rejected_everywhere(memory_db, year) -> None:
    h = member()
    expected = {"error": "invalid_input", "field": "year"}
    for resp in (put(h, year), client.delete(f"{URL}/{year}", headers=h)):
        assert (resp.status_code, resp.json()) == (400, expected)
    assert goals(h, year=year).json() == expected


@pytest.mark.parametrize("target", [0, -1, 1001, 12.5, "12", True, None])
def test_bad_target_is_rejected_and_nothing_is_saved(memory_db, target) -> None:
    h = member()
    resp = put(h, 2026, target)
    assert (resp.status_code, resp.json()) == (
        400,
        {"error": "invalid_input", "field": "targetCount"},
    )
    assert goals(h).json() == {"items": []}


def test_missing_body_is_rejected(memory_db) -> None:
    h = member()
    assert client.put(f"{URL}/2026", json={}, headers=h).json() == {
        "error": "invalid_input",
        "field": "targetCount",
    }
    assert client.put(f"{URL}/2026", headers=h).status_code == 400


def test_target_limits_are_accepted(memory_db) -> None:
    h = member()
    assert put(h, 2025, 1).status_code == 200
    assert put(h, 2026, 1000).status_code == 200


def test_legacy_routes_return_deprecation_header(memory_db) -> None:
    h = member()

    put_res = client.put("/api/reading-goals/2026", json={"targetCount": 12}, headers=h)
    assert put_res.status_code == 200
    assert put_res.headers["deprecation"] == "true"
    assert put_res.json() == {"year": 2026, "targetCount": 12, "readCount": 0}

    get_res = client.get("/api/reading-goals", headers=h)
    assert get_res.status_code == 200
    assert get_res.headers["deprecation"] == "true"
    assert get_res.json() == {"items": [{"year": 2026, "targetCount": 12, "readCount": 0}]}

    del_res = client.delete("/api/reading-goals/2026", headers=h)
    assert del_res.status_code == 204
    assert del_res.headers["deprecation"] == "true"

    missing_res = client.delete("/api/reading-goals/2026", headers=h)
    assert missing_res.status_code == 404
    assert missing_res.headers["deprecation"] == "true"

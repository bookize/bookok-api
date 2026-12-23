"""GET /api/v1/books/{isbn}/libraries: 응답 모양(camelCase), 입력 검증 400."""

from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.modules.common.libraries import router, service
from app.modules.common.libraries.schemas import LibrariesResponse, LibraryItem

client = TestClient(app)
ISBN = "9791162544327"
OK = LibrariesResponse(
    status="ok",
    base_date=date(2026, 11, 23),
    libraries=[
        LibraryItem(
            name="정독도서관",
            address="종로구",
            homepage="http://jdlib.sen.go.kr/",
            latitude=37.58,
            longitude=126.98,
            loan_available=True,
        )
    ],
)


@pytest.fixture(autouse=True)
def _reset_limiter():
    router._limiter._hits.clear()
    yield
    router._limiter._hits.clear()


@pytest.fixture
def calls(monkeypatch):
    """get_libraries를 가짜로 바꾸고 받은 인자를 기록한다."""
    recorded: list[tuple[str, str]] = []
    response = {"value": OK}

    async def fake(isbn13, dtl_region):
        recorded.append((isbn13, dtl_region))
        return response["value"]

    monkeypatch.setattr(service, "get_libraries", fake)
    return recorded, response


def get(isbn=ISBN, params=None):
    return client.get(f"/api/v1/books/{isbn}/libraries", params=params)


def test_ok_response_shape(calls):
    recorded, _ = calls
    r = get(params={"region": "11010"})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["baseDate"] == "2026-11-23"
    assert set(body["libraries"][0]) == {
        "name",
        "address",
        "homepage",
        "latitude",
        "longitude",
        "loanAvailable",
    }
    assert recorded == [(ISBN, "11010")]


def test_unavailable_is_200(calls):
    _, response = calls
    response["value"] = LibrariesResponse(
        status="unavailable", base_date=date(2026, 11, 23), libraries=[]
    )
    r = get(params={"region": "11010"})
    assert r.status_code == 200
    assert r.json() == {"status": "unavailable", "baseDate": "2026-11-23", "libraries": []}


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"region": ""},
        {"region": "1101"},
        {"region": "110100"},
        {"region": "abcde"},
        {"region": "99999"},
        {"region": "36110"},  # 5자리지만 코드표에 없음(정보나루는 오류 없이 빈 목록을 줌)
        {"region": "23030"},  # 매뉴얼에서 삭제된 코드
    ],
)
def test_invalid_region_is_400(calls, params):
    recorded, _ = calls
    r = get(params=params)
    assert r.status_code == 400
    assert r.json() == {"error": "invalid_input", "field": "region"}
    assert recorded == []


@pytest.mark.parametrize("isbn", ["979116254432", "97911625443270", "979116254432X"])
def test_invalid_isbn_is_400(calls, isbn):
    recorded, _ = calls
    r = get(isbn=isbn, params={"region": "11010"})
    assert r.status_code == 400
    assert r.json() == {"error": "invalid_input", "field": "isbn"}
    assert recorded == []


def test_invalid_isbn_checksum_is_400(calls):
    recorded, _ = calls
    r = get(isbn="9791162544328", params={"region": "11010"})
    assert r.status_code == 400
    assert r.json() == {"error": "invalid_input", "field": "isbn"}
    assert recorded == []


def test_placeholder_isbn_is_accepted(calls):
    """9780000000002는 도서관이 쓰는 자리표시 ISBN이지만 체크섬은 맞다(docs/05-roles.md)."""
    assert get(isbn="9780000000002", params={"region": "11010"}).status_code == 200


def test_non_ascii_digit_isbn_is_400(calls):
    recorded, _ = calls
    r = get(isbn="９７９１１６２５４４３２７", params={"region": "11010"})
    assert r.status_code == 400
    assert r.json() == {"error": "invalid_input", "field": "isbn"}
    assert recorded == []


def test_legacy_route_returns_deprecation_header(calls):
    recorded, _ = calls
    r = client.get(f"/api/books/{ISBN}/libraries", params={"region": "11010"})
    assert r.status_code == 200
    assert r.headers["deprecation"] == "true"
    assert r.json()["status"] == "ok"
    assert recorded == [(ISBN, "11010")]


def test_rate_limit_blocks_excess_requests_and_shares_quota_with_legacy(calls):
    recorded, _ = calls
    for _ in range(router.RATE_LIMIT_PER_MINUTE):
        assert get(params={"region": "11010"}).status_code == 200

    limited = get(params={"region": "11010"})
    assert limited.status_code == 429
    assert limited.json() == {"error": "rate_limited"}

    legacy_limited = client.get(f"/api/books/{ISBN}/libraries", params={"region": "11010"})
    assert legacy_limited.status_code == 429
    assert legacy_limited.json() == {"error": "rate_limited"}
    assert len(recorded) == router.RATE_LIMIT_PER_MINUTE

"""추천 → DB 저장 → 소장 도서관 → 피드백 → 클릭 전체 흐름과 핵심 장애 대체 (이슈 #33).

단계 함수를 가짜로 바꾸지 않는다. 가짜는 외부 HTTP 경계와 DB 엔진뿐이다(conftest.py).
"""

import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.auth import GATEWAY_HEADER

from .conftest import REASON, Upstream, rows

RECOMMEND = {
    "ageGroup": "30",
    "kdc": ["1"],
    "pageRange": "any",
    "concern": "이직을 고민 중인데 용기가 나지 않아요",
}


def recommend(client: TestClient):
    return client.post("/api/recommendations", json=RECOMMEND)


def test_happy_journey(client: TestClient, upstream: Upstream, sessionmaker):
    # 1) 추천
    res = recommend(client)
    assert res.status_code == 200
    body = res.json()
    assert body["concernApplied"] is True
    assert body["relaxSuggestions"] == []
    items = body["items"]
    assert len(items) == 3
    assert {i["reasonType"] for i in items} == {"llm"}
    assert {i["reason"] for i in items} == {REASON}
    assert upstream.calls["data4library/loanItemSrch"] == 1
    assert upstream.calls["embedding"] == 1
    assert upstream.calls["llm"] == 1

    # 2) DB 저장: 요청 1행 + 책 3행(순위 순). 예스24 데이터는 저장하지 않는다.
    request_rows = rows(sessionmaker, "recommendation_request")
    assert len(request_rows) == 1
    assert request_rows[0]["selection"] == "embedding"
    assert request_rows[0]["result_count"] == 3
    item_rows = sorted(rows(sessionmaker, "recommendation_item"), key=lambda r: r["rank"])
    assert [r["isbn"] for r in item_rows] == [i["isbn"] for i in items]
    assert all(r["reason_type"] == "llm" for r in item_rows)
    stored_columns = set(item_rows[0])
    assert stored_columns.isdisjoint({"title", "intro", "toc", "cover_url", "embedding"})

    # 3) 소장 도서관: 첫 도서관은 대출 가능, 둘째는 대출 중
    isbn = items[0]["isbn"]
    res = client.get(f"/api/books/{isbn}/libraries", params={"region": "11010"})
    assert res.status_code == 200
    libs = res.json()
    assert libs["status"] == "ok"
    assert [lib["loanAvailable"] for lib in libs["libraries"]] == [True, False]
    assert upstream.calls["data4library/libSrchByBook"] == 1
    assert upstream.calls["data4library/bookExist"] == 2

    # 4) 피드백: 처음 204, 같은 책에 다시 보내면 409
    request_id = body["requestId"]
    feedback = {"requestId": request_id, "isbn": isbn, "vote": "like"}
    assert client.post("/api/feedback", json=feedback).status_code == 204
    again = client.post("/api/feedback", json={**feedback, "vote": "dislike"})
    assert again.status_code == 409
    assert again.json() == {"error": "already_submitted"}
    assert [r["vote"] for r in rows(sessionmaker, "recommendation_feedback")] == ["like"]

    # 5) 클릭: fetch(JSON)와 sendBeacon(text/plain) 둘 다 204
    click = {"requestId": request_id, "isbn": isbn, "target": "buy"}
    assert client.post("/api/clicks", json=click).status_code == 204
    beacon = client.post(
        "/api/clicks",
        content=json.dumps(click),
        headers={"content-type": "text/plain;charset=UTF-8"},
    )
    assert beacon.status_code == 204
    assert len(rows(sessionmaker, "recommendation_click")) == 2


def test_feedback_and_click_reject_unknown_request_or_book(client: TestClient):
    items = recommend(client).json()
    request_id = items["requestId"]
    stranger = "9791100000001"  # 후보 목록에 없는 ISBN
    assert stranger not in {i["isbn"] for i in items["items"]}

    feedback = {"requestId": str(uuid4()), "isbn": items["items"][0]["isbn"], "vote": "like"}
    assert client.post("/api/feedback", json=feedback).status_code == 404
    other_book = {"requestId": request_id, "isbn": stranger, "vote": "like"}
    assert client.post("/api/feedback", json=other_book).status_code == 404
    click = {"requestId": request_id, "isbn": stranger, "target": "buy"}
    assert client.post("/api/clicks", json=click).status_code == 404


def test_embedding_down_falls_back_to_loan_order(
    client: TestClient, upstream: Upstream, sessionmaker
):
    upstream.down.add("embedding")

    res = recommend(client)

    assert res.status_code == 200
    body = res.json()
    assert body["concernApplied"] is False
    assert len(body["items"]) == 3
    assert {i["reasonType"] for i in body["items"]} == {"template"}
    assert upstream.calls["llm"] == 0  # 순위 점수가 없으면 LLM을 부르지 않는다
    saved = rows(sessionmaker, "recommendation_request")[0]
    assert saved["selection"] == "loan_order"
    assert json.loads(saved["degraded"]) == ["embedding"]
    assert saved["llm_model"] is None


def test_llm_down_keeps_picks_with_template_reasons(
    client: TestClient, upstream: Upstream, sessionmaker
):
    upstream.down.add("llm")

    res = recommend(client)

    assert res.status_code == 200
    body = res.json()
    assert body["concernApplied"] is True
    assert len(body["items"]) == 3
    assert {i["reasonType"] for i in body["items"]} == {"template"}
    saved = rows(sessionmaker, "recommendation_request")[0]
    assert saved["selection"] == "embedding"
    assert json.loads(saved["degraded"]) == ["llm"]


@pytest.mark.parametrize("source", ["data4library", "yes24"])
def test_total_upstream_failure_is_503_and_not_saved(
    client: TestClient, upstream: Upstream, sessionmaker, source: str
):
    upstream.down.add(source)

    res = recommend(client)

    assert res.status_code == 503
    assert res.json() == {"error": "upstream_unavailable"}
    assert rows(sessionmaker, "recommendation_request") == []


def test_libraries_unavailable_when_data4library_is_down(client: TestClient, upstream: Upstream):
    upstream.down.add("data4library")

    res = client.get("/api/books/9791162544327/libraries", params={"region": "11010"})

    assert res.status_code == 200  # 정보나루 장애는 오류가 아니라 status로 알린다
    assert res.json()["status"] == "unavailable"
    assert res.json()["libraries"] == []


def test_requests_without_the_gateway_secret_are_rejected_before_any_work(
    client: TestClient, upstream: Upstream, sessionmaker
):
    del client.headers[GATEWAY_HEADER]
    request_id = str(uuid4())
    isbn = "9791162544327"

    responses = [
        client.post("/api/recommendations", json=RECOMMEND),
        client.get(f"/api/books/{isbn}/libraries", params={"region": "11010"}),
        client.post("/api/feedback", json={"requestId": request_id, "isbn": isbn, "vote": "like"}),
        client.post("/api/clicks", json={"requestId": request_id, "isbn": isbn, "target": "buy"}),
    ]

    assert [r.status_code for r in responses] == [401, 401, 401, 401]
    assert {r.json()["error"] for r in responses} == {"unauthorized"}
    assert sum(upstream.calls.values()) == 0  # 외부 API를 한 번도 부르지 않는다
    assert rows(sessionmaker, "recommendation_request") == []

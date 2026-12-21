"""정보나루 후보 선정 규칙(관련도·시리즈 중복·느린 인기대출 조회)."""

import asyncio

from app.integrations.data4library import client as d4l
from app.modules.kids.recommendations import candidates
from app.modules.kids.recommendations.candidates import LibraryBook
from app.modules.kids.recommendations.topics import TOPICS, parse_interests


def book(isbn: str, title: str, loans: int = 0, class_name: str = "") -> LibraryBook:
    return LibraryBook(isbn, title, class_name, loans)


def test_pick_orders_and_dedupes_series():
    topic = TOPICS["insect"]
    ages = [
        book("1", "곤충 탐험 1", 10),
        book("2", "곤충 탐험 2", 99),  # 같은 시리즈는 대출이 많은 한 권만
        book("3", "요리", 500),
        book("4", "숲 이야기", 5, "자연과학 > 곤충"),  # 분류에 키워드
    ]
    searched = [book("4", "숲 이야기"), book("5", "나비 날다"), book("6", "기차")]
    picked = candidates.pick(topic, ages, searched)
    assert [b.isbn13 for b in picked] == ["2", "4", "5", "6"]  # 8권 미만이면 나머지로 채움


def test_parse_skips_bad_docs():
    body = {
        "response": {
            "docs": [
                {"doc": {"isbn13": "9791100000001", "bookname": "곤충", "loan_count": "x"}},
                {"doc": {"isbn13": "123", "bookname": "짧은 번호"}},
                {"doc": {"isbn13": "9791100000002", "bookname": ""}},
                {"isbn13": "9791100000003", "bookname": "감싸지 않은 문서"},
                "문자열",
            ]
        }
    }
    parsed = candidates._parse(body)
    assert [(b.isbn13, b.loan_count) for b in parsed] == [
        ("9791100000001", 0),
        ("9791100000003", 0),
    ]


def test_parse_interests():
    assert parse_interests(["animal", "라벨", "animal", "insect", "family", "career"]) == [
        "animal",
        "insect",
        "family",
    ]
    assert parse_interests(None) == []


def test_slow_age_pool_fills_cache_in_background(monkeypatch):
    monkeypatch.setattr(candidates, "AGE_WAIT_SECONDS", 0.01)
    calls = []

    async def call(endpoint, params):
        calls.append(endpoint)
        await asyncio.sleep(0.05)
        return {"response": {"docs": [{"doc": {"isbn13": "9791100000001", "bookname": "곤충"}}]}}

    monkeypatch.setattr(d4l, "call", call)
    candidates.clear_caches()

    async def run():
        assert await candidates.age_pool("insect", 6) is None  # 기다리지 않고 비워 둔다
        assert await candidates.age_pool("insect", 6) is None  # 진행 중인 조회를 다시 쓴다
        await asyncio.sleep(0.1)
        pool = await candidates.age_pool("insect", 6)
        assert pool is not None
        assert [b.isbn13 for b in pool] == ["9791100000001"]

    asyncio.run(run())
    assert calls == ["loanItemSrch"]
    candidates.clear_caches()

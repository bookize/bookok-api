"""fetch_candidates: 분야별 배분·부족분 채우기, 아동·학습참고서 제외, 시리즈 중복 제거, 동순위."""

import asyncio
import json
from datetime import UTC, date, datetime, timedelta
from itertools import count
from pathlib import Path
from typing import get_args

import pytest

from app.core.errors import UpstreamUnavailable
from app.integrations.data4library import client as data4library
from app.modules.web.recommendations import candidates
from app.modules.web.recommendations.schemas import AgeGroup

_isbn = count(1)


def doc(**kw) -> dict:
    """loanItemSrch doc 1건(정보나루는 숫자도 문자열로 준다고 가정)."""
    n = next(_isbn)
    base = {
        "ranking": str(n),
        "bookname": f"책{n}",
        "authors": f"저자{n}",
        "vol": "",
        "isbn13": f"979110000{n:04d}",
        "addition_symbol": "03810",
        "class_no": "813.7",
        "loan_count": str(1000 - n),
    }
    base.update({key: str(v) for key, v in kw.items()})
    return {"doc": base}


def body(docs: list[dict]) -> dict:
    return {"response": {"resultNum": len(docs), "docs": docs}}


@pytest.fixture(autouse=True)
def clear_cache():
    candidates._cache.clear()
    candidates._inflight.clear()
    yield
    candidates._cache.clear()
    candidates._inflight.clear()


@pytest.fixture
def api(monkeypatch):
    """kdc → docs 로 응답을 정하고, 호출 파라미터를 기록한다."""
    calls: list[tuple[str, dict]] = []

    def install(by_kdc: dict[str, list[dict]]):
        async def fake_call(endpoint, params):
            calls.append((endpoint, params))
            return body(by_kdc[params["kdc"]])

        monkeypatch.setattr(data4library, "call", fake_call)
        return calls

    return install


def run_result(kdc, k=30, age="30"):
    return asyncio.run(candidates.fetch_candidates(age, kdc, k))


def run(kdc, k=30, age="30"):
    return run_result(kdc, k, age).candidates


def test_calls_loan_item_srch_once_per_field(api):
    calls = api({"1": [doc()], "8": [doc()]})
    run(["1", "8"])
    assert [c[0] for c in calls] == ["loanItemSrch", "loanItemSrch"]
    assert [c[1]["kdc"] for c in calls] == ["1", "8"]
    for _, params in calls:
        assert params["age"] == "30"
        assert params["pageSize"] == 60
        assert len(params["startDt"]) == 10  # yyyy-mm-dd


def test_total_is_k_regardless_of_field_count(api):
    api({code: [doc() for _ in range(60)] for code in "189"})
    assert len(run(["1"])) == 30
    assert len(run(["1", "8"])) == 30
    assert len(run(["1", "8", "9"])) == 30


def test_quota_split_remainder_goes_to_front_fields(api):
    by_kdc = {code: [doc(class_no=code) for _ in range(20)] for code in "189"}
    api(by_kdc)
    result = run(["1", "8", "9"], k=10)  # 4, 3, 3
    by_field = [sum(c.class_no == code for c in result) for code in "189"]
    assert by_field == [4, 3, 3]


def test_quota_takes_top_loans_per_field(api):
    docs = [doc(loan_count=c) for c in (5, 50, 30, 10)]
    api({"1": docs})
    result = run(["1"], k=2)
    assert [c.loan_count for c in result] == [50, 30]


def test_short_field_is_filled_from_other_fields(api):
    small = [doc(class_no="1") for _ in range(3)]
    big = [doc(class_no="8") for _ in range(40)]
    api({"1": small, "8": big})
    result = run(["1", "8"], k=30)
    assert len(result) == 30
    assert sum(c.class_no == "1" for c in result) == 3
    assert sum(c.class_no == "8" for c in result) == 27


def test_fewer_than_k_in_total_returns_all(api):
    api({"1": [doc() for _ in range(4)], "8": [doc() for _ in range(5)]})
    assert len(run(["1", "8"])) == 9


@pytest.mark.parametrize("symbol", ["53710", "63000", "77810"])
def test_excludes_study_and_children_books(api, symbol):
    api({"1": [doc(addition_symbol=symbol), doc(addition_symbol="03810")]})
    result = run(["1"])
    assert [c.addition_symbol for c in result] == ["03810"]


def test_every_age_group_has_exclusion_rule():
    # AgeGroup에 연령을 늘리면 제외 기준도 함께 정해야 한다(#15)
    assert set(get_args(AgeGroup)) == set(candidates.EXCLUDED_ADDITION_PREFIXES_BY_AGE)


@pytest.mark.parametrize("age", ["20", "30", "40", "50", "60"])
def test_adult_ages_exclude_study_and_children_books(api, age):
    api({"1": [doc(addition_symbol=s) for s in ("53710", "63000", "77810", "03810")]})
    result = run(["1"], age=age)
    assert [c.addition_symbol for c in result] == ["03810"]


def test_elementary_age_keeps_children_books(api):
    api({"1": [doc(addition_symbol=s) for s in ("53710", "63000", "77810", "03810")]})
    result = run(["1"], age="8")
    assert sorted(c.addition_symbol for c in result) == ["03810", "77810"]


def test_teen_age_excludes_study_and_children_books(api):
    api({"1": [doc(addition_symbol=s) for s in ("53710", "63000", "77810", "03810")]})
    result = run(["1"], age="14")
    assert [c.addition_symbol for c in result] == ["03810"]


@pytest.mark.parametrize("age", ["8", "14"])
def test_keeps_books_without_addition_symbol_for_young_ages(api, age):
    api({"1": [doc(addition_symbol="")]})
    assert len(run(["1"], age=age)) == 1


def test_single_thin_field_returns_fewer_than_k(api):
    # 초등 종교처럼 거른 뒤 후보가 적은 분야 하나만 고르면 k권에 못 미친 채로 돌려준다(#15)
    api({"2": [doc(addition_symbol="77810") for _ in range(4)] + [doc(addition_symbol="63000")]})
    result = run_result(["2"], age="8")
    assert len(result.candidates) == 4
    assert result.failed_kdc == []


def test_keeps_books_without_addition_symbol(api):
    api({"1": [doc(addition_symbol="")]})
    result = run(["1"])
    assert len(result) == 1
    assert result[0].addition_symbol is None


def test_series_keeps_first_volume(api):
    series = [
        doc(bookname="흔한남매", authors="흔한남매", vol=v, loan_count=lc)
        for v, lc in [("3", 900), ("1", 500), ("2", 800)]
    ]
    api({"1": series})
    result = run(["1"])
    assert len(result) == 1
    assert result[0].vol == "1"


def test_series_without_first_volume_keeps_most_loaned(api):
    series = [
        doc(bookname="흔한 남매", authors="흔한남매", vol="2", loan_count=300),
        doc(bookname="흔한남매!", authors="흔한 남매", vol="5", loan_count=700),
    ]
    api({"1": series})
    result = run(["1"])
    assert [c.vol for c in result] == ["5"]


def test_same_title_different_author_is_not_duplicate(api):
    api({"1": [doc(bookname="데미안", authors="헤세"), doc(bookname="데미안", authors="다른")]})
    assert len(run(["1"])) == 2


def test_tied_loan_count_is_ordered_by_isbn(api):
    docs = [
        doc(isbn13="9790000000003", loan_count=10, ranking=1),
        doc(isbn13="9790000000001", loan_count=10, ranking=2),
        doc(isbn13="9790000000002", loan_count=10, ranking=3),
        doc(isbn13="9790000000009", loan_count=99, ranking=4),
    ]
    api({"1": docs})
    assert [c.isbn13 for c in run(["1"])] == [
        "9790000000009",
        "9790000000001",
        "9790000000002",
        "9790000000003",
    ]
    # 응답 순서가 바뀌어도 같은 결과
    candidates._cache.clear()
    api({"1": list(reversed(docs))})
    assert [c.isbn13 for c in run(["1"], k=2)] == ["9790000000009", "9790000000001"]


def test_tied_ranking_is_kept_and_converted_to_int(api):
    api({"1": [doc(ranking="3", loan_count="1,200"), doc(ranking="3", loan_count="1200")]})
    result = run(["1"])
    assert [(c.ranking, c.loan_count) for c in result] == [(3, 1200), (3, 1200)]


def test_skips_docs_without_isbn13(api):
    api({"1": [doc(isbn13=""), doc()]})
    assert len(run(["1"])) == 1


def test_same_book_in_two_fields_is_picked_once(api):
    shared = doc()
    api({"1": [shared], "8": [shared, doc()]})
    result = run(["1", "8"])
    assert len({c.isbn13 for c in result}) == len(result) == 2


def test_all_fields_failing_raises(monkeypatch):
    async def broken(endpoint, params):
        raise UpstreamUnavailable("data4library")

    monkeypatch.setattr(data4library, "call", broken)
    with pytest.raises(UpstreamUnavailable):
        run(["1", "8"])


def test_partial_failure_fills_from_remaining_fields(monkeypatch):
    async def call(endpoint, params):
        if params["kdc"] == "1":
            raise UpstreamUnavailable("data4library")
        return body([doc(class_no=params["kdc"]) for _ in range(40)])

    monkeypatch.setattr(data4library, "call", call)
    result = run_result(["1", "8", "9"])
    assert result.failed_kdc == ["1"]
    assert len(result.candidates) == 30
    assert {c.class_no for c in result.candidates} == {"8", "9"}


def test_non_upstream_error_is_not_swallowed(monkeypatch):
    async def call(endpoint, params):
        if params["kdc"] == "1":
            raise KeyError("bug")
        return body([doc()])

    monkeypatch.setattr(data4library, "call", call)
    with pytest.raises(KeyError):
        run(["1", "8"])


def test_success_has_no_failed_fields(api):
    api({"1": [doc()], "8": [doc()]})
    assert run_result(["1", "8"]).failed_kdc == []


# ---- 하루 캐시 ----


def test_same_day_uses_cache(api):
    calls = api({"1": [doc()], "8": [doc()]})
    first = run(["1"])
    second = run(["1", "8"])
    assert [c[1]["kdc"] for c in calls] == ["1", "8"]  # 1은 두 번째에 캐시
    assert first[0] in second


def test_cache_is_per_age(api):
    calls = api({"1": [doc()]})
    run(["1"], age="30")
    run(["1"], age="40")
    assert [c[1]["age"] for c in calls] == ["30", "40"]


def test_cache_expires_next_day(api, monkeypatch):
    calls = api({"1": [doc()]})
    run(["1"])

    tomorrow = candidates._today() + timedelta(days=1)
    monkeypatch.setattr(candidates, "_today", lambda: tomorrow)
    run(["1"])
    assert len(calls) == 2


def test_cache_day_is_kst(monkeypatch):
    # UTC 2026-12-01 15:30 = KST 2026-12-02 00:30 → 캐시 날짜는 12-02
    class FixedNow(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 1, 15, 30, tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr(candidates, "datetime", FixedNow)
    assert candidates._today() == date(2026, 12, 2)


def test_concurrent_misses_share_one_call(monkeypatch):
    calls = []

    async def slow_call(endpoint, params):
        calls.append(params["kdc"])
        await asyncio.sleep(0.01)
        return body([doc()])

    monkeypatch.setattr(data4library, "call", slow_call)

    async def both():
        return await asyncio.gather(
            candidates.fetch_candidates("30", ["1"]),
            candidates.fetch_candidates("30", ["1"]),
        )

    a, b = asyncio.run(both())
    assert calls == ["1"]
    assert a.candidates == b.candidates
    assert candidates._inflight == {}


def test_concurrent_failure_reaches_all_waiters_and_is_not_cached(monkeypatch):
    calls = []

    async def slow_fail(endpoint, params):
        calls.append(params["kdc"])
        await asyncio.sleep(0.01)
        raise UpstreamUnavailable("data4library")

    monkeypatch.setattr(data4library, "call", slow_fail)

    async def both():
        return await asyncio.gather(
            candidates.fetch_candidates("30", ["1"]),
            candidates.fetch_candidates("30", ["1"]),
            return_exceptions=True,
        )

    results = asyncio.run(both())
    assert calls == ["1"]
    assert all(isinstance(r, UpstreamUnavailable) for r in results)
    assert candidates._cache == {}
    assert candidates._inflight == {}


def test_failure_is_not_cached(monkeypatch):
    attempts = []

    async def flaky(endpoint, params):
        attempts.append(params["kdc"])
        if len(attempts) == 1:
            raise UpstreamUnavailable("data4library")
        return body([doc()])

    monkeypatch.setattr(data4library, "call", flaky)
    with pytest.raises(UpstreamUnavailable):
        run(["1"])
    assert len(run(["1"])) == 1
    assert len(attempts) == 2


# ---- 실제 응답(fixtures/) 기반 ----

FIXTURES = Path(data4library.__file__).parent / "fixtures"


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


@pytest.fixture
def real_api(monkeypatch):
    by_kdc = {
        "1": load("loanItemSrch_age30_kdc1.json"),  # 60권 중 아동 23권
        "8": load("loanItemSrch_age40_kdc8.json"),  # 흔한남매 시리즈 등 아동 40권
    }

    async def fake_call(endpoint, params):
        return by_kdc[params["kdc"]]

    monkeypatch.setattr(data4library, "call", fake_call)


def test_real_response_two_fields(real_api):
    result = run(["1", "8"])
    assert len(result) == 30
    assert len({c.isbn13 for c in result}) == 30
    assert not any(c.addition_symbol and c.addition_symbol[0] in "567" for c in result)
    assert all(c.isbn13 and isinstance(c.loan_count, int) for c in result)
    keys = [candidates._series_key(c) for c in result]
    assert len(set(keys)) == len(keys)
    assert sum(c.class_no is not None and c.class_no.startswith("1") for c in result) == 15


def test_real_response_drops_children_series(real_api):
    result = run(["8"], k=60)
    assert not any("흔한남매" in c.title for c in result)
    assert len(result) < 60  # 아동·중복을 빼면 60권이 안 남는다


def test_real_empty_response_has_no_docs_key(monkeypatch):
    async def fake_call(endpoint, params):
        return load("loanItemSrch_empty.json")

    monkeypatch.setattr(data4library, "call", fake_call)
    assert run(["1"]) == []

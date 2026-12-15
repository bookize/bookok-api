"""get_libraries: 상태(ok/none/unavailable), 기준일(전날), 장애 시 동네를 로그에 남기지 않음."""

import asyncio
import logging
from datetime import date

import pytest

from app.core.errors import UpstreamUnavailable
from app.integrations.data4library import client as data4library
from app.modules.common.libraries import service
from app.modules.common.libraries.schemas import Holding, Library

ISBN = "9791162544327"
REGION = "11010"


def holding(code: str, loan: bool | None) -> Holding:
    return Holding(
        library=Library(lib_code=code, name=f"도서관{code}", address="주소", latitude=37.5),
        loan_available=loan,
    )


@pytest.fixture(autouse=True)
def today(monkeypatch):
    monkeypatch.setattr(service, "_today", lambda: date(2026, 11, 24))
    service._cache.clear()
    yield
    service._cache.clear()


@pytest.fixture
def holdings(monkeypatch):
    def install(result: list[Holding] | Exception):
        async def fake(isbn13, dtl_region, limit=5):
            if isinstance(result, Exception):
                raise result
            return result

        monkeypatch.setattr(service, "find_holdings", fake)

    return install


def run():
    return asyncio.run(service.get_libraries(ISBN, REGION))


def test_ok_when_holdings(holdings):
    holdings([holding("1", True), holding("2", False)])
    res = run()
    assert res.status == "ok"
    assert res.base_date == date(2026, 11, 23)
    assert [lib.loan_available for lib in res.libraries] == [True, False]
    body = res.model_dump(by_alias=True, mode="json")
    assert body["baseDate"] == "2026-11-23"
    assert body["libraries"][0] == {
        "name": "도서관1",
        "address": "주소",
        "homepage": None,
        "latitude": 37.5,
        "longitude": None,
        "loanAvailable": True,
    }


def test_none_when_empty(holdings):
    holdings([])
    res = run()
    assert res.status == "none"
    assert res.libraries == []
    assert res.base_date == date(2026, 11, 23)


def test_unavailable_on_upstream_error(holdings):
    holdings(UpstreamUnavailable("data4library"))
    res = run()
    assert res.status == "unavailable"
    assert res.libraries == []
    assert res.base_date == date(2026, 11, 23)


def test_region_not_logged_on_failure(monkeypatch, caplog):
    async def failing_call(endpoint, params):
        data4library._fail(endpoint, "HTTP 500")

    monkeypatch.setattr(data4library, "call", failing_call)
    caplog.set_level(logging.DEBUG)
    res = run()
    assert res.status == "unavailable"
    assert caplog.records  # 실패 로그는 남지만
    assert REGION not in caplog.text  # 동네는 없다


def test_repeated_request_is_cached_for_the_base_date(monkeypatch):
    """같은 책·동네를 다시 펼쳐도 기준일이 같으면 정보나루를 다시 부르지 않는다."""
    calls = 0

    async def fake(isbn13, dtl_region, limit=5):
        nonlocal calls
        calls += 1
        return [holding("1", True)]

    monkeypatch.setattr(service, "find_holdings", fake)
    first, second = run(), run()
    assert calls == 1
    assert second == first

    monkeypatch.setattr(service, "_today", lambda: date(2026, 11, 25))
    assert run().base_date == date(2026, 11, 24)
    assert calls == 2


@pytest.mark.parametrize("result", [UpstreamUnavailable("data4library"), [holding("1", None)]])
def test_failed_or_partial_result_is_not_cached(holdings, result):
    holdings(result)
    run()
    assert service._cache == {}

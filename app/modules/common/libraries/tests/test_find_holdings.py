"""find_holdings: libSrchByBook 1회 + bookExist 병렬, 소장 여부·대출 여부 해석, 호출 수 상한."""

import asyncio
import copy
import json
from pathlib import Path

import pytest

from app.core.errors import UpstreamUnavailable
from app.integrations.data4library import client as data4library
from app.modules.common.libraries.service import find_holdings

FIXTURES = Path(data4library.__file__).parent / "fixtures"
ISBN = "9791162544327"


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def exist(has_book: object, loan_available: object) -> dict:
    body = fixture("bookExist")
    body["response"]["result"] = {"hasBook": has_book, "loanAvailable": loan_available}
    return body


def libs_body(n: int) -> dict:
    """libSrchByBook.json의 첫 도서관을 n곳으로 늘린 본문(libCode 900000부터)."""
    body = fixture("libSrchByBook")
    template = body["response"]["libs"][0]["lib"]
    body["response"]["libs"] = [
        {"lib": {**copy.deepcopy(template), "libCode": str(900000 + i)}} for i in range(n)
    ]
    return body


@pytest.fixture
def api(monkeypatch):
    """libSrchByBook 본문과 libCode → bookExist 본문(또는 예외)을 정하고 호출을 기록한다."""
    calls: list[tuple[str, dict]] = []

    def install(libs: dict | Exception, exists: dict[str, dict | Exception] | None = None):
        async def fake_call(endpoint, params):
            calls.append((endpoint, params))
            result = libs if endpoint == "libSrchByBook" else (exists or {})[params["libCode"]]
            if isinstance(result, Exception):
                raise result
            return result

        monkeypatch.setattr(data4library, "call", fake_call)
        return calls

    return install


def run(isbn13=ISBN, dtl_region="11010", limit=5):
    return asyncio.run(find_holdings(isbn13, dtl_region, limit))


def two_libs(api, on_021: dict | Exception | None = None):
    return api(
        fixture("libSrchByBook"),
        {
            "111020": fixture("bookExist"),
            "111021": fixture("bookExist_on_loan") if on_021 is None else on_021,
        },
    )


def test_two_holdings_one_available(api):
    two_libs(api)
    holdings = run()
    assert [h.library.lib_code for h in holdings] == ["111020", "111021"]
    assert [h.loan_available for h in holdings] == [True, False]
    lib = holdings[0].library
    assert lib.name == "서울특별시교육청정독도서관"
    assert lib.address == "서울특별시 종로구 북촌로5길 48"
    assert lib.homepage == "http://jdlib.sen.go.kr/"
    assert lib.latitude == 37.5810398
    assert lib.longitude == 126.982952


def test_calls_with_contract_params(api):
    calls = two_libs(api)
    run()
    assert calls[0] == (
        "libSrchByBook",
        {"isbn": ISBN, "region": "11", "dtl_region": "11010", "pageSize": 5},
    )
    assert [c[0] for c in calls[1:]] == ["bookExist", "bookExist"]
    assert {c[1]["libCode"] for c in calls[1:]} == {"111020", "111021"}
    assert all(c[1]["isbn13"] == ISBN for c in calls[1:])


def test_no_holdings_returns_empty(api):
    calls = api(fixture("libSrchByBook_empty"))
    assert run() == []
    assert [c[0] for c in calls] == ["libSrchByBook"]


def test_has_book_n_is_excluded(api):
    two_libs(api, fixture("bookExist_no"))
    assert [h.library.lib_code for h in run()] == ["111020"]


def test_book_exist_failure_keeps_library_with_none(api):
    two_libs(api, UpstreamUnavailable("data4library"))
    holdings = run()
    assert [h.library.lib_code for h in holdings] == ["111020", "111021"]
    assert [h.loan_available for h in holdings] == [True, None]


def test_unknown_flag_values_become_none(api):
    two_libs(api, exist("", "?"))
    holdings = run()
    assert [h.library.lib_code for h in holdings] == ["111020", "111021"]
    assert holdings[1].loan_available is None


def test_lowercase_and_bool_flags(api):
    api(fixture("libSrchByBook"), {"111020": exist("y", True), "111021": exist(True, "n")})
    assert [h.loan_available for h in run()] == [True, False]
    api(fixture("libSrchByBook"), {"111020": exist(False, "Y"), "111021": exist("Y", False)})
    holdings = run()
    assert [h.library.lib_code for h in holdings] == ["111021"]
    assert holdings[0].loan_available is False


def test_lib_srch_failure_raises(api):
    api(UpstreamUnavailable("data4library"))
    with pytest.raises(UpstreamUnavailable):
        run()


def test_caps_calls_at_six_per_book(api):
    body = libs_body(7)
    calls = api(body, {str(900000 + i): fixture("bookExist") for i in range(7)})
    holdings = run()
    assert len(calls) == 6
    assert len(holdings) == 5


def test_blank_coordinates_become_none(api):
    body = fixture("libSrchByBook")
    body["response"]["libs"][0]["lib"].update(latitude="", longitude="abc", homepage="")
    api(body, {"111020": fixture("bookExist"), "111021": fixture("bookExist")})
    lib = run()[0].library
    assert lib.latitude is None
    assert lib.longitude is None
    assert lib.homepage is None


def test_malformed_lib_entries_are_skipped(api):
    body = fixture("libSrchByBook")
    good = body["response"]["libs"][0]
    body["response"]["libs"] = [
        {"notlib": {}},
        {"lib": {"libCode": "1"}},  # libName 없음
        "x",
        {"lib": {**good["lib"], "libCode": 111020}},  # 숫자 libCode는 문자열로
    ]
    api(body, {"111020": fixture("bookExist")})
    holdings = run()
    assert [h.library.lib_code for h in holdings] == ["111020"]


def test_libs_not_a_list_raises_upstream(api):
    body = fixture("libSrchByBook")
    body["response"]["libs"] = {"lib": {}}
    api(body)
    with pytest.raises(UpstreamUnavailable):
        run()


@pytest.mark.parametrize("result", [[], "Y", None])
def test_malformed_book_exist_result_keeps_library_with_none(api, result):
    bad = fixture("bookExist")
    bad["response"]["result"] = result
    two_libs(api, bad)
    holdings = run()
    assert [h.library.lib_code for h in holdings] == ["111020", "111021"]
    assert holdings[1].loan_available is None


def test_non_string_address_and_homepage_do_not_fail(api):
    body = fixture("libSrchByBook")
    body["response"]["libs"][0]["lib"].update(address=123, homepage={})
    api(body, {"111020": fixture("bookExist"), "111021": fixture("bookExist")})
    lib = run()[0].library
    assert lib.address == ""
    assert lib.homepage is None


@pytest.mark.parametrize("value", ["NaN", "inf", "-inf", True, False])
def test_non_finite_or_bool_coordinates_become_none(api, value):
    body = fixture("libSrchByBook")
    body["response"]["libs"][0]["lib"].update(latitude=value, longitude=value)
    api(body, {"111020": fixture("bookExist"), "111021": fixture("bookExist")})
    lib = run()[0].library
    assert lib.latitude is None
    assert lib.longitude is None

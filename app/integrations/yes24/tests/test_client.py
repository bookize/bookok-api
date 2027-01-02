"""get_item(): 요청 형식, 필드 매핑, 오류별 처리, 초당 제한.

실제 예스24 응답(fixtures/)은 약관 확인 전까지 커밋하지 않으므로, 실측한 응답 모양을 따라 만든
합성 응답만 쓴다. 테스트는 실제 API를 부르지 않는다(한도가 계정 전체 공유).
"""

import asyncio

import httpx
import pytest

from app.core.config import settings
from app.core.errors import UpstreamUnavailable
from app.integrations.yes24 import client
from app.integrations.yes24.client import RateLimiter

ISBN = "9780000000001"


def item(**over) -> dict:
    raw = {
        "isbn13": ISBN,
        "title": "테스트 책",
        "author": "홍길동 저",
        "publisher": "테스트출판",
        "pages": 248,
        "cover": "https://image.example/goods/1/L",
        "link": "https://www.example/product/goods/1",
        "addOnLink": "https://addon.example/1",
        "adultYn": "N",
        "itemStatus": "판매중",
        "contentDetail": {
            "bookIntroduction": "<b>소개</b>\r\n본문",
            "bookSummary": None,
            "tableOfContents": "1장\r\n2장",
        },
    }
    raw.update(over)
    return raw


def ok(raw: dict | None = None) -> httpx.Response:
    body = {"success": True, "message": "성공", "data": {"items": [raw or item()]}}
    return httpx.Response(200, json=body)


def err(status: int, code: str, headers: dict | None = None) -> httpx.Response:
    body = {"success": False, "message": "x", "data": None, "errorCode": code}
    return httpx.Response(status, json=body, headers=headers)


@pytest.fixture
def transport(monkeypatch):
    """handler(request, attempt) → Response | Exception. 대기·제한기는 실제로 기다리지 않는다."""
    monkeypatch.setattr(settings, "yes24_key", "test-key")
    sleeps: list[float] = []
    now = [0.0]  # 가짜 시계: 대기하면 그만큼 흐른다(429로 막힌 제한기가 실제로 기다리지 않게)

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(client, "_sleep", fake_sleep)
    monkeypatch.setattr(
        client, "_limiter", RateLimiter(10_000, 1.0, clock=lambda: now[0], sleep=fake_sleep)
    )
    calls: list[httpx.Request] = []

    def install(handler):
        def wrapped(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            result = handler(request, len(calls))
            if isinstance(result, Exception):
                raise result
            return result

        monkeypatch.setattr(client, "_transport", httpx.MockTransport(wrapped))
        return calls

    install.sleeps = sleeps  # ty: ignore[missing-attribute]
    return install


def run(isbn: str = ISBN):
    return asyncio.run(client.get_item(isbn))


# ---- 요청과 매핑 ----


def test_sends_key_header_and_query(transport):
    calls = transport(lambda req, n: ok())
    assert run() is not None
    req = calls[0]
    assert req.url.path == "/v1/goods/itemDetail"
    assert req.headers["x-api-key"] == "test-key"
    assert dict(req.url.params) == {"searchType": "ISBN13", "query": ISBN, "detail": "Y"}


def test_maps_fields_and_keeps_raw_text(transport):
    transport(lambda req, n: ok())
    got = run()
    assert got is not None
    assert (got.isbn13, got.title, got.author, got.publisher) == (
        ISBN,
        "테스트 책",
        "홍길동 저",
        "테스트출판",
    )
    assert got.pages == 248
    assert got.cover == "https://image.example/goods/1/L"
    assert got.link == "https://addon.example/1"  # 일반 링크가 아니라 애드온 링크
    assert got.intro == "<b>소개</b>\r\n본문"  # HTML·개행 원문 그대로
    assert got.toc == "1장\r\n2장"
    assert got.summary is None
    assert (got.adult_yn, got.item_status) == ("N", "판매중")


@pytest.mark.parametrize("addon", [None, "", "  "])
def test_falls_back_to_product_link_without_addon(transport, addon):
    transport(lambda req, n: ok(item(addOnLink=addon)))
    got = run()
    assert got is not None
    assert got.link == "https://www.example/product/goods/1"


@pytest.mark.parametrize("pages", [None, 0, -5, "248", True])
def test_pages_unknown_becomes_none(transport, pages):
    transport(lambda req, n: ok(item(pages=pages)))
    got = run()
    assert got is not None
    assert got.pages is None


def test_missing_content_detail_is_none_fields(transport):
    transport(lambda req, n: ok(item(contentDetail=None)))
    got = run()
    assert got is not None
    assert (got.intro, got.summary, got.toc) == (None, None, None)


def test_blank_intro_becomes_none(transport):
    transport(
        lambda req, n: ok(item(contentDetail={"bookIntroduction": "  ", "tableOfContents": ""}))
    )
    got = run()
    assert got is not None
    assert got.intro is None
    assert got.toc is None


@pytest.mark.parametrize("missing", ["cover", "link", "title", "isbn13"])
def test_item_without_required_field_is_skipped(transport, missing):
    calls = transport(lambda req, n: ok(item(**{missing: None})))
    assert run() is None
    assert len(calls) == 1


def test_empty_items_is_skipped(transport):
    transport(lambda req, n: httpx.Response(200, json={"success": True, "data": {"items": []}}))
    assert run() is None


# ---- 그 책만 건너뛰기(재시도 없음) ----


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (404, "GOODS_001"),
        (404, "GOODS_002"),
        (404, "SEARCH_002"),  # 404지만 서버 쪽 장애: 바로 재시도하지 않는다
        (400, "PARAM_004"),
    ],
)
def test_skips_book_without_retry(transport, status, code):
    calls = transport(lambda req, n: err(status, code))
    assert run() is None
    assert len(calls) == 1
    assert transport.sleeps == []


# ---- 1회 재시도 ----


def test_rate_001_waits_retry_after_then_retries_once(transport):
    calls = transport(lambda req, n: err(429, "RATE_001", {"Retry-After": "2"}) if n == 1 else ok())
    assert run() is not None
    assert len(calls) == 2
    assert transport.sleeps == [2.0]


def _record_blocks(monkeypatch) -> list[float]:
    """transport 픽스처의 가짜 시계 제한기에서 block_for 호출만 기록한다."""
    blocked: list[float] = []
    real_block_for = client._limiter.block_for

    def record(seconds: float) -> None:
        blocked.append(seconds)
        real_block_for(seconds)

    monkeypatch.setattr(client._limiter, "block_for", record)
    return blocked


def test_rate_001_blocks_limiter_for_all_tasks(transport, monkeypatch):
    blocked = _record_blocks(monkeypatch)
    transport(lambda req, n: err(429, "RATE_001", {"Retry-After": "2"}) if n == 1 else ok())
    assert run() is not None
    assert blocked == [2.0]


def test_server_errors_do_not_block_limiter(transport, monkeypatch):
    blocked = _record_blocks(monkeypatch)
    transport(lambda req, n: httpx.Response(502, text="bad") if n == 1 else ok())
    assert run() is not None
    assert blocked == []


def test_rate_001_without_retry_after_uses_default(transport):
    transport(lambda req, n: err(429, "RATE_001") if n == 1 else ok())
    assert run() is not None
    assert transport.sleeps == [client.DEFAULT_RETRY_AFTER_SECONDS]


@pytest.mark.parametrize("value", ["nan", "NaN", "inf", "-inf", "abc"])
def test_rate_001_non_finite_retry_after_uses_default(transport, value):
    transport(lambda req, n: err(429, "RATE_001", {"Retry-After": value}) if n == 1 else ok())
    assert run() is not None
    assert transport.sleeps == [client.DEFAULT_RETRY_AFTER_SECONDS]


def test_rate_001_twice_skips_book(transport):
    calls = transport(lambda req, n: err(429, "RATE_001", {"Retry-After": "1"}))
    assert run() is None
    assert len(calls) == 2


def test_rate_001_too_long_retry_after_skips_without_waiting(transport):
    calls = transport(lambda req, n: err(429, "RATE_001", {"Retry-After": "60"}))
    assert run() is None
    assert len(calls) == 1
    assert transport.sleeps == []


@pytest.mark.parametrize(
    "first",
    [
        httpx.Response(500, json={"success": False, "errorCode": "SERVER_001"}),
        httpx.Response(502, text="Bad Gateway"),
        httpx.Response(503, html="<html>busy</html>"),
        httpx.Response(504, json={"success": False}),
        httpx.Response(200, text="<html>not json</html>"),
        httpx.ReadTimeout("t"),
        httpx.ConnectTimeout("t"),
        httpx.ConnectError("c"),
    ],
)
def test_transient_failure_retries_once_then_succeeds(transport, first):
    calls = transport(lambda req, n: first if n == 1 else ok())
    assert run() is not None
    assert len(calls) == 2


def test_transient_failure_twice_skips_book(transport):
    calls = transport(lambda req, n: httpx.Response(502, text="bad"))
    assert run() is None
    assert len(calls) == 2


def test_unknown_error_is_skipped_without_retry(transport):
    calls = transport(lambda req, n: err(400, "WHATEVER_001"))
    assert run() is None
    assert len(calls) == 1


# ---- 호출 전체를 멈추는 오류 ----


@pytest.mark.parametrize(
    "status_code",
    [
        ("429", "RATE_002"),
        ("401", "AUTH_001"),
        ("401", "AUTH_002"),
        ("403", ""),  # errorCode 없는 403: 게이트웨이·WAF의 키 차단·IP 제한
        ("403", "WHATEVER_001"),
    ],
)
def test_fatal_errors_raise_upstream_unavailable(transport, status_code):
    status, code = status_code
    calls = transport(lambda req, n: err(int(status), code))
    with pytest.raises(UpstreamUnavailable) as exc_info:
        run()
    assert exc_info.value.source == "yes24"
    assert len(calls) == 1  # 재시도하지 않는다


def test_bodyless_403_is_fatal_not_skipped_per_book(transport):
    """본문 없는 403이 '그 책만 제외'가 되면 후보 수만큼 헛호출하고 원인이 가려진다."""
    calls = transport(lambda req, n: httpx.Response(403, text="Forbidden"))
    with pytest.raises(UpstreamUnavailable):
        run()
    assert len(calls) == 1


def test_error_message_has_no_key_or_url(transport):
    transport(lambda req, n: err(401, "AUTH_002"))
    with pytest.raises(UpstreamUnavailable) as exc_info:
        run()
    assert "test-key" not in str(exc_info.value)
    assert "apis.yes24.com" not in str(exc_info.value)


def test_missing_key_raises_before_any_request(monkeypatch):
    monkeypatch.setattr(settings, "yes24_key", None)
    with pytest.raises(UpstreamUnavailable) as exc_info:
        run()
    assert exc_info.value.source == "yes24"


# ---- 클라이언트 공유 ----


def test_shared_client_is_reused_across_books(transport):
    calls = transport(lambda req, n: ok(item(isbn13=req.url.params["query"])))

    async def go():
        async with client.new_client() as shared:
            return await asyncio.gather(
                *(client.get_item(f"97800000000{i}", client=shared) for i in range(5))
            )

    got = asyncio.run(go())
    assert [g.isbn13 for g in got if g] == [f"97800000000{i}" for i in range(5)]
    assert len(calls) == 5


# ---- 초당 제한 ----


def test_limiter_blocks_eleventh_call_until_window_passes():
    now = [0.0]
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    limiter = RateLimiter(10, 1.0, clock=lambda: now[0], sleep=fake_sleep)

    async def go():
        for _ in range(11):
            await limiter.acquire()

    asyncio.run(go())
    assert sleeps == [pytest.approx(1.0)]


def test_limiter_never_exceeds_limit_in_any_window_under_concurrency():
    now = [0.0]
    stamps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        now[0] += seconds

    limiter = RateLimiter(10, 1.0, clock=lambda: now[0], sleep=fake_sleep)

    async def one():
        await limiter.acquire()
        stamps.append(now[0])

    async def go():
        await asyncio.gather(*(one() for _ in range(35)))

    asyncio.run(go())
    stamps.sort()
    assert len(stamps) == 35
    # 연속한 11번째 호출은 첫 호출보다 최소 period 뒤여야 한다
    assert all(stamps[i + 10] - stamps[i] >= 1.0 for i in range(len(stamps) - 10))


def test_blocked_limiter_makes_other_tasks_wait_until_retry_after():
    now = [0.0]
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    limiter = RateLimiter(10, 1.0, clock=lambda: now[0], sleep=fake_sleep)
    limiter.block_for(3.0)

    async def go():
        await asyncio.gather(*(limiter.acquire() for _ in range(5)))

    asyncio.run(go())
    assert now[0] == pytest.approx(3.0)  # 5개 모두 막힌 시간이 지난 뒤에 통과한다


def test_every_attempt_goes_through_limiter(transport, monkeypatch):
    acquired: list[int] = []

    class Counting(RateLimiter):
        async def acquire(self) -> None:
            acquired.append(1)

    monkeypatch.setattr(client, "_limiter", Counting(10, 1.0))
    transport(lambda req, n: httpx.Response(502, text="bad") if n == 1 else ok())
    assert run() is not None
    assert len(acquired) == 2  # 재시도도 한도에 포함

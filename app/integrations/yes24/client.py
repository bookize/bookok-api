"""예스24 Open API 클라이언트 (BE-2). 약관은 docs/design.md '외부 데이터와 약관'.

책 한 권 조회(`get_item`)를 경계로 둔다. 이 모듈은 책을 Book으로 바꾸지 않는다(Book은 modules의
타입이라 import 금지). 웹 추천 후보는 `catalog.search`(itemList, detail=Y)를 쓴다.

오류 처리
- 그 책만 건너뛴다(None): 없는 책(GOODS_001·002), 검색 장애(SEARCH_002), ISBN 형식 오류(PARAM_004),
  재시도 후에도 실패한 일시 오류, 알 수 없는 응답
- 1회 재시도: 429 RATE_001(Retry-After만큼 대기하고, 다른 작업도 같은 시간 동안 제한기로 막는다),
  5xx·타임아웃·연결 오류·JSON이 아닌 응답
- 호출 전체를 중단: 일 한도 소진(RATE_002), 키 오류(AUTH_*, 401·403), 키 미설정
  → UpstreamUnavailable("yes24")
  (전부 건너뛰었을 때 UpstreamUnavailable을 던질지는 부르는 쪽이 정한다)

초당 10회 제한은 프로세스 전역으로 여기서 한 번만 건다. 한도는 계정 단위라 개발·테스트·운영이
함께 쓴다. 워커가 여러 개면 워커마다 제한기가 따로 돌아 한도를 넘길 수 있다(워커 1개 전제).
"""

import asyncio
import logging
import math
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal, NoReturn

import httpx
from pydantic import BaseModel

from app.core.config import settings
from app.core.errors import UpstreamUnavailable

BASE_URL = "https://apis.yes24.com/v1"
ITEM_DETAIL_PATH = "/goods/itemDetail"
TIMEOUT_SECONDS = 3.0
SOURCE = "yes24"

RATE_LIMIT_PER_SECOND = 10
# 서버가 초 단위로 세는 경우의 경계·네트워크 지터에 대비한 여유
RATE_WINDOW_SECONDS = 1.05
MAX_ATTEMPTS = 2  # 첫 호출 + 재시도 1회
DEFAULT_RETRY_AFTER_SECONDS = 1.0
MAX_RETRY_AFTER_SECONDS = 5.0  # 이보다 오래 기다려야 하면 그 책을 건너뛴다

log = logging.getLogger(__name__)

# 테스트에서 httpx.MockTransport로 바꿔 끼운다.
_transport: httpx.AsyncBaseTransport | None = None
# 테스트에서 실제로 기다리지 않도록 바꿔 끼운다.
_sleep: Callable[[float], Awaitable[None]] = asyncio.sleep


class Yes24Item(BaseModel):
    """itemDetail(detail=Y) 응답의 items[0]에서 쓰는 필드. 소개·목차는 원문(HTML 포함) 그대로."""

    isbn13: str
    title: str
    author: str
    publisher: str
    cover: str
    link: str  # 구매 링크. `purchase_link` 참고
    pages: int | None = None  # 없거나 0 이하면 None
    intro: str | None = None  # contentDetail.bookIntroduction
    summary: str | None = None  # contentDetail.bookSummary (대체 여부는 회의 후 결정)
    toc: str | None = None  # contentDetail.tableOfContents
    adult_yn: str | None = None  # adultYn (제외 여부는 회의 후 결정)
    item_status: str | None = None  # 판매중·예약판매·절판 등


class RateLimiter:
    """슬라이딩 윈도우 제한기: 어떤 `period`초 구간에도 `max_calls`회를 넘기지 않는다.

    락 없이 확인과 기록 사이에 await이 없어서 이벤트 루프 안에서는 원자적이다
    (asyncio.Lock은 루프에 묶여 테스트마다 루프가 바뀌면 깨진다).
    """

    def __init__(
        self,
        max_calls: int,
        period: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ):
        self._max_calls = max_calls
        self._period = period
        self._clock = clock
        self._sleep = sleep or asyncio.sleep
        self._stamps: deque[float] = deque()
        self._blocked_until = 0.0

    def block_for(self, seconds: float) -> None:
        """서버가 한도 초과(429)를 알렸을 때, 모든 작업이 `seconds`초 동안 호출을 멈추게 한다."""
        self._blocked_until = max(self._blocked_until, self._clock() + seconds)

    async def acquire(self) -> None:
        while True:
            now = self._clock()
            if now < self._blocked_until:
                await self._sleep(self._blocked_until - now)
                continue
            while self._stamps and now - self._stamps[0] >= self._period:
                self._stamps.popleft()
            if len(self._stamps) < self._max_calls:
                self._stamps.append(now)
                return
            await self._sleep(self._period - (now - self._stamps[0]))


_limiter = RateLimiter(RATE_LIMIT_PER_SECOND, RATE_WINDOW_SECONDS)


def new_client() -> httpx.AsyncClient:
    """인증 헤더와 타임아웃이 붙은 클라이언트. 여러 권을 부를 때 하나를 공유해 연결을 재사용한다."""
    if not settings.yes24_key:
        raise UpstreamUnavailable(SOURCE, "YES24_KEY not set")
    return httpx.AsyncClient(
        base_url=BASE_URL,
        timeout=TIMEOUT_SECONDS,
        headers={"X-Api-Key": settings.yes24_key},
        transport=_transport,
    )


async def get_item(isbn13: str, *, client: httpx.AsyncClient | None = None) -> Yes24Item | None:
    """ISBN13 한 권을 조회한다. 건너뛸 책이면 None, 호출 전체를 멈춰야 하면 UpstreamUnavailable.

    `client`를 주면 그것을 쓰고(여러 권 병렬 조회), 없으면 이 호출 안에서만 만들어 쓴다.
    """
    if client is not None:
        return await _fetch(client, isbn13)
    async with new_client() as own:
        return await _fetch(own, isbn13)


@dataclass(frozen=True)
class _Verdict:
    kind: Literal["ok", "skip", "retry", "fatal"]
    reason: str = ""
    item: Yes24Item | None = None
    delay: float = 0.0
    rate_limited: bool = False  # 429: 다른 작업도 함께 기다리게 제한기를 막는다


async def _fetch(client: httpx.AsyncClient, isbn13: str) -> Yes24Item | None:
    reason = ""
    for attempt in range(MAX_ATTEMPTS):
        await _limiter.acquire()  # 재시도도 한도에 포함된다
        verdict = await _request_once(client, isbn13)
        if verdict.kind == "ok":
            return verdict.item
        if verdict.kind == "fatal":
            _fail(verdict.reason)
        if verdict.kind == "skip":
            log.warning("yes24 itemDetail skipped isbn=%s: %s", isbn13, verdict.reason)
            return None
        reason = verdict.reason
        if verdict.rate_limited:
            # 이 작업만 기다리면 다른 작업이 계속 호출해 한꺼번에 429를 다시 받는다.
            _limiter.block_for(verdict.delay)
        if attempt + 1 < MAX_ATTEMPTS:
            await _sleep(verdict.delay)
    log.warning("yes24 itemDetail gave up isbn=%s after retry: %s", isbn13, reason)
    return None


async def _request_once(client: httpx.AsyncClient, isbn13: str) -> _Verdict:
    params = {"searchType": "ISBN13", "query": isbn13, "detail": "Y"}
    try:
        res = await client.get(ITEM_DETAIL_PATH, params=params)
    except httpx.HTTPError as exc:
        # 예외 메시지에 URL이 들어갈 수 있어 타입만 남긴다.
        return _Verdict("retry", type(exc).__name__)
    return _classify(res)


def _classify(res: httpx.Response) -> _Verdict:
    status = res.status_code
    body = _json_object(res)
    code = body.get("errorCode") if body else None
    code = code if isinstance(code, str) else ""

    if status == 200 and body and body.get("success") is True:
        item = _parse_item(body)
        if item is None:
            return _Verdict("skip", "no usable item in response")
        return _Verdict("ok", item=item)

    if code in ("GOODS_001", "GOODS_002", "SEARCH_002", "PARAM_004"):
        return _Verdict("skip", code)
    if code == "RATE_002":
        return _Verdict("fatal", "RATE_002 daily limit exhausted")
    if code.startswith("AUTH_") or status in (401, 403):
        # 게이트웨이·WAF가 본문 없이 보내는 403(키 차단·IP 제한)도 멈춘다.
        # 그래야 후보 수만큼 헛호출하며 '책을 못 찾음'으로 보이는 일이 없다.
        return _Verdict("fatal", code or f"HTTP {status}")
    if code == "RATE_001" or status == 429:
        delay = _retry_after(res)
        if delay > MAX_RETRY_AFTER_SECONDS:
            return _Verdict("skip", f"RATE_001 retry-after {delay:g}s too long")
        return _Verdict("retry", code or "HTTP 429", delay=delay, rate_limited=True)
    if status >= 500 or body is None:
        # 5xx, HTML 503 같은 JSON이 아닌 응답
        return _Verdict("retry", code or f"HTTP {status}")
    return _Verdict("skip", code or f"HTTP {status}")


def _json_object(res: httpx.Response) -> dict | None:
    try:
        body = res.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def _retry_after(res: httpx.Response) -> float:
    try:
        delay = float(res.headers.get("retry-after", ""))
    except ValueError:
        return DEFAULT_RETRY_AFTER_SECONDS
    if not math.isfinite(delay):
        # nan은 max()·비교를 그대로 통과해 sleep(nan)까지 가고, inf도 의미 있는 대기 시간이 아니다.
        return DEFAULT_RETRY_AFTER_SECONDS
    return max(delay, 0.0)


def _parse_item(body: dict) -> Yes24Item | None:
    """data.items[0]을 Yes24Item으로. 표지·링크 같은 필수 값이 없으면 None(그 책 제외)."""
    data = body.get("data")
    items = data.get("items") if isinstance(data, dict) else None
    raw = items[0] if isinstance(items, list) and items else None
    if not isinstance(raw, dict):
        return None

    isbn13, title, cover, link = (_text(raw.get(k)) for k in ("isbn13", "title", "cover", "link"))
    if not (isbn13 and title and cover and link):
        return None
    detail = raw.get("contentDetail")
    detail = detail if isinstance(detail, dict) else {}
    return Yes24Item(
        isbn13=isbn13,
        title=title,
        author=_text(raw.get("author")) or "",
        publisher=_text(raw.get("publisher")) or "",
        cover=cover,
        link=purchase_link(raw) or link,
        pages=_pages(raw.get("pages")),
        intro=_text(detail.get("bookIntroduction")),
        summary=_text(detail.get("bookSummary")),
        toc=_text(detail.get("tableOfContents")),
        adult_yn=_text(raw.get("adultYn")),
        item_status=_text(raw.get("itemStatus")),
    )


def purchase_link(raw: dict) -> str | None:
    """애드온(제휴) 링크. 애드온을 신청하지 않은 키면 빈 값으로 오므로 일반 상품 링크로 대신한다."""
    return _text(raw.get("addOnLink")) or _text(raw.get("link"))


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _pages(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 0 else None


def _fail(reason: str) -> NoReturn:
    """URL·키가 들어가지 않은 사유만 남기고 UpstreamUnavailable을 던진다."""
    log.warning("yes24 itemDetail failed: %s", reason)
    raise UpstreamUnavailable(SOURCE, reason)

"""비로그인 추천 호출 제한(#55). 값은 처음 값이고 사용량을 보며 조정한다.

- IP·세션마다 하루 10회, 1분에 3회. IP와 세션(`X-Session-Id`, 웹이 만든 익명 ID)을 각각 세고,
  둘 다 한도 안이어야 받는다. 세션은 사용자가 지우면 새로 생기므로 실제로 막는 기준은 IP다.
- IPv6는 /64 대역을 한 사용자로 센다(`ip_bucket`). 대역 안에서 주소를 바꿔 우회하지 못하게.
- 서비스 전체 하루 1,000회(비상 차단).
- 하루는 한국 시간 자정에 초기화한다("내일 다시 이용해 주세요" 안내와 맞춘다).

모든 제한을 먼저 확인하고, 모두 통과했을 때만 한꺼번에 센다.
사이에 await가 없어 요청끼리 섞이지 않는다.
받은 요청만 세므로 하루 기록은 많아야 (전체 한도 × key 종류) 개라 메모리가 늘지 않는다.
key는 메모리에만 두고 저장·로그하지 않는다. 프로세스 단위라 인스턴스 1개를 전제한다(#54).
"""

import time
from collections.abc import Callable
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.core.client_ip import ip_bucket
from app.core.errors import RateLimited
from app.core.ratelimit import RateLimiter

PER_KEY_DAILY = 10
PER_KEY_PER_MINUTE = 3
GLOBAL_DAILY = 1_000
KST = ZoneInfo("Asia/Seoul")


def _now_kst() -> datetime:
    return datetime.now(KST)


class DailyCounter:
    """한국 시간 하루 단위로 key별 횟수를 센다. 날짜가 바뀌면 전부 비운다."""

    def __init__(self, limit: int):
        self._limit = limit
        self._day: date | None = None
        self._counts: dict[str, int] = {}

    def full(self, key: str, today: date) -> bool:
        self._roll(today)
        return self._counts.get(key, 0) >= self._limit

    def record(self, key: str, today: date) -> None:
        self._roll(today)
        self._counts[key] = self._counts.get(key, 0) + 1

    def _roll(self, today: date) -> None:
        if self._day != today:
            self._day = today
            self._counts.clear()


class RecommendQuota:
    def __init__(
        self,
        *,
        per_key_daily: int = PER_KEY_DAILY,
        per_key_per_minute: int = PER_KEY_PER_MINUTE,
        global_daily: int = GLOBAL_DAILY,
        wall: Callable[[], datetime] = _now_kst,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._wall = wall
        self._daily = DailyCounter(per_key_daily)
        self._global = DailyCounter(global_daily)
        self._minute = RateLimiter(per_key_per_minute, 60.0, clock=clock)

    def acquire(self, ip: str, session_id: str | None) -> None:
        """한도 안이면 이 요청을 세고, 넘었으면 RateLimited를 던진다(세지 않음)."""
        now = self._wall().astimezone(KST)
        today = now.date()
        keys = [f"ip:{ip_bucket(ip)}"] + ([f"sid:{session_id}"] if session_id else [])

        if any(self._daily.full(k, today) for k in keys):
            raise RateLimited("daily", _until_midnight(now))
        if self._global.full("all", today):
            raise RateLimited("global", _until_midnight(now))
        wait = max(self._minute.retry_after(k) for k in keys)
        if wait > 0:
            raise RateLimited("minute", wait)

        for k in keys:
            self._daily.record(k, today)
            self._minute.record(k)
        self._global.record("all", today)


def _until_midnight(now: datetime) -> float:
    tomorrow = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), tzinfo=KST)
    return (tomorrow - now).total_seconds()

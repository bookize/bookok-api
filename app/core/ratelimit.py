"""요청 제한. key(IP·세션·회원 id)는 메모리에서 제한 판단에만 쓰고 저장·로그하지 않는다.
(uvicorn access log의 클라이언트 주소는 core/logging.py가 가린다.)

- `RateLimiter`: 슬라이딩 윈도우(1분, 10분 등)
- `DailyCounter`: 한국 시간 하루 단위. 자정에 초기화한다("내일 다시 이용해 주세요" 안내와 맞춘다)
- `user_rate_limit`: 로그인 회원 기준 제한 의존성(docs/09-shared-backend.md 7장)

프로세스 안에서만 센다(워커 1개·인스턴스 1개 전제, #54). 윈도우가 지나거나 날짜가 바뀌면 기록을
지워 메모리가 늘지 않는다.
"""

import time
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import Depends

from app.core.auth import AuthUser, get_current_user
from app.core.errors import RateLimited

KST = ZoneInfo("Asia/Seoul")
DAY_SECONDS = 86_400.0


def now_kst() -> datetime:
    return datetime.now(KST)


def until_midnight(now: datetime) -> float:
    """한국 시간 다음 자정까지 남은 초."""
    now = now.astimezone(KST)
    tomorrow = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), tzinfo=KST)
    return (tomorrow - now).total_seconds()


class RateLimiter:
    def __init__(
        self, max_calls: int, period: float, *, clock: Callable[[], float] = time.monotonic
    ):
        self._max_calls = max_calls
        self._period = period
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}
        self._last_sweep = clock()

    def allow(self, key: str) -> bool:
        """이 key의 요청을 받아도 되면 True(기록함), 한도를 넘었으면 False."""
        if self.retry_after(key) > 0:
            return False
        self.record(key)
        return True

    def retry_after(self, key: str) -> float:
        """기록하지 않고 확인만 한다. 지금 받아도 되면 0, 아니면 다시 받을 수 있을 때까지 남은 초.

        요청마다 그 key의 기록만 정리하고(O(한도)), 다른 key의 기록은 윈도우마다 한 번만 쓸어낸다.
        key가 많아도 요청 하나의 비용이 key 수에 비례해 늘지 않는다.
        """
        now = self._clock()
        if now - self._last_sweep >= self._period:
            self._sweep(now)
        hits = self._hits.get(key)
        if not hits:
            return 0.0
        while hits and now - hits[0] >= self._period:
            hits.popleft()
        if len(hits) < self._max_calls:
            return 0.0
        return self._period - (now - hits[0])

    def record(self, key: str) -> None:
        """요청 하나를 센다. 여러 제한을 함께 확인한 뒤 모두 통과했을 때만 부른다."""
        self._hits.setdefault(key, deque()).append(self._clock())

    def _sweep(self, now: float) -> None:
        """윈도우가 지난 기록을 지워 한 번 왔다 간 key가 메모리에 남지 않게 한다."""
        self._last_sweep = now
        for key in [k for k, h in self._hits.items() if not h or now - h[-1] >= self._period]:
            del self._hits[key]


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


class UserLimit:
    """회원 하나가 한 기능을 부를 수 있는 횟수.

    period가 하루(86400초)면 한국 시간 자정에 초기화하고 429 `reason`은 `daily`.
    그보다 짧으면 슬라이딩 윈도우이고 `reason`은 `minute`(잠시 후 다시).
    한도를 넘은 요청은 세지 않는다.
    """

    def __init__(
        self,
        max_calls: int,
        period: float,
        *,
        wall: Callable[[], datetime] = now_kst,
        clock: Callable[[], float] = time.monotonic,
    ):
        if max_calls < 1 or period <= 0 or period > DAY_SECONDS:
            raise ValueError("max_calls >= 1, 0 < period <= 1 day")
        self.max_calls = max_calls
        self.period = period
        self._wall = wall
        self._daily = DailyCounter(max_calls)
        self._window = RateLimiter(max_calls, period, clock=clock) if period < DAY_SECONDS else None

    def acquire(self, key: str) -> None:
        if self._window is not None:
            wait = self._window.retry_after(key)
            if wait > 0:
                raise RateLimited("minute", wait)
            self._window.record(key)
            return
        now = self._wall().astimezone(KST)
        if self._daily.full(key, now.date()):
            raise RateLimited("daily", until_midnight(now))
        self._daily.record(key, now.date())


_user_limits: dict[str, UserLimit] = {}


def user_rate_limit(name: str, max_calls: int, period: float) -> Callable[..., Awaitable[None]]:
    """로그인 회원 id 기준 호출 제한 의존성. 한도를 넘으면 429 `rate_limited`와 `Retry-After`.

        @router.post("/api/librarian/messages",
                     dependencies=[Depends(user_rate_limit("librarian", 30, 86400))])

    같은 `name`은 같은 카운터를 쓴다(여러 경로가 한 한도를 나눠 쓸 때). 같은 이름을 다른 값으로
    만들면 ValueError. 회원 인증은 `CurrentUser`와 같은 의존성이라 요청마다 한 번만 한다.
    """
    limit = _user_limits.get(name)
    if limit is None:
        limit = _user_limits[name] = UserLimit(max_calls, period)
    elif (limit.max_calls, limit.period) != (max_calls, float(period)):
        raise ValueError(f"user rate limit {name!r} already defined with other values")

    async def check(user: AuthUser = Depends(get_current_user)) -> None:  # noqa: B008
        limit.acquire(user.id.hex)

    return check

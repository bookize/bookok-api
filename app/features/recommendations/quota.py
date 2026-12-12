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
from datetime import datetime

from app.core.client_ip import ip_bucket
from app.core.errors import RateLimited
from app.core.ratelimit import KST, DailyCounter, RateLimiter, now_kst, until_midnight

PER_KEY_DAILY = 10
PER_KEY_PER_MINUTE = 3
GLOBAL_DAILY = 1_000


class RecommendQuota:
    def __init__(
        self,
        *,
        per_key_daily: int = PER_KEY_DAILY,
        per_key_per_minute: int = PER_KEY_PER_MINUTE,
        global_daily: int = GLOBAL_DAILY,
        wall: Callable[[], datetime] = now_kst,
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
            raise RateLimited("daily", until_midnight(now))
        if self._global.full("all", today):
            raise RateLimited("global", until_midnight(now))
        wait = max(self._minute.retry_after(k) for k in keys)
        if wait > 0:
            raise RateLimited("minute", wait)

        for k in keys:
            self._daily.record(k, today)
            self._minute.record(k)
        self._global.record("all", today)
